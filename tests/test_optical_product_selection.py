"""Requested optical products determine reads, QA dependencies and native AOI support."""

from __future__ import annotations

import json
from functools import partial

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from shapely.geometry import box

from mining_pipeline.core.remote_sensing import (
    aster_spectral,
    aster_support,
    gpu,
    landsat,
    sentinel,
)
from mining_pipeline.core.remote_sensing.satellite_common import NoUsableData
from mining_pipeline.core.remote_sensing.spectral_contract import require_spectral_processing
from tests.helpers.aster import synthetic_scene
from tests.helpers.landsat import _scene
from tests.helpers.sentinel import _safe_zip


def _area(geometry, epsg):
    frame = gpd.GeoDataFrame({"geometry": [geometry]})
    frame.set_crs(epsg=epsg, inplace=True)
    return frame


def test_selected_sentinel_products_do_not_open_unused_spectral_bands(tmp_path, monkeypatch):
    source = _safe_zip(tmp_path, omit="B05")
    aoi = _area(box(300000, 5099880, 300120, 5100000), 32647)
    opened = []
    original = rasterio.open

    def capture(path, *args, **kwargs):
        opened.append(str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(rasterio, "open", capture)
    requested = sentinel.select_products()
    assert requested is not None
    output = tmp_path / "selected"
    result = sentinel.process_safe_archive(
        source,
        aoi,
        {name: output / f"{name}.tif" for name in requested},
        output / "Processing.json",
        products=requested,
        source_run_id="original",
        processing_run_id="selection",
        target_epsg=32647,
    )
    assert {item.product for item in result.record.outputs} == set(requested)
    assert set(result.record.band_members) == {"B02", "B03", "B04", "B08", "B11", "B12", "SCL"}
    assert not any(
        any(f"_{band}_" in path for band in ("B05", "B06", "B07", "B8A")) for path in opened
    )
    assert not (output / "NDVI.tif").exists()
    for item in result.record.outputs:
        require_spectral_processing(
            item.scientific_contract,
            input_quantities=("surface_reflectance",),
            screened=item.product in sentinel.GEOLOGICAL_INDEX_PRODUCTS
            or item.product == "UsablePixelMask",
        )


def test_landsat_requested_optical_bands_bind_only_required_assets_and_clip_geographic_aoi(
    tmp_path, monkeypatch
):
    metadata, _ = _scene(tmp_path)
    requested = landsat.select_products(metadata)
    assert requested == ("SR_B4", "SR_B5")
    dependencies = landsat.scene_files(metadata, products=requested)
    assert not any("_ST_" in path.name for path in dependencies)
    aoi = _area(box(600001, 5099971, 600029, 5099999), 32649).to_crs(4326)
    opened = []
    original = rasterio.open

    def capture(path, *args, **kwargs):
        opened.append(str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(rasterio, "open", capture)
    output = tmp_path / "selected"
    result = landsat.normalize_scene(metadata, output, products=requested, aoi=aoi)
    assert set(result.manifest["products"]) == {
        "SR_B4",
        "SR_B5",
        "QA_PIXEL",
        "QA_RADSAT",
        "SR_QA_AEROSOL",
    }
    assert not any("_ST_" in path for path in opened)
    with original(output / "SR_B4.tif") as dataset:
        assert dataset.shape == (1, 1)
        assert dataset.read(1)[0, 0] == pytest.approx(18639 * 0.0000275 - 0.2)
    assert landsat.normalize_scene(metadata, output, products=requested, aoi=aoi).cache_reused
    other = _area(box(600001, 5099941, 600059, 5099999), 32649)
    changed = landsat.normalize_scene(metadata, output, products=requested, aoi=other)
    assert not changed.cache_reused
    assert changed.manifest["fingerprint"] != result.manifest["fingerprint"]


def test_landsat_selection_retains_southern_hemisphere_source_grid_and_no_overlap_abstains(
    tmp_path,
):
    metadata, document = _scene(tmp_path)
    document["LANDSAT_METADATA_FILE"]["PROJECTION_ATTRIBUTES"]["UTM_ZONE"] = 21
    metadata.write_text(json.dumps(document))
    for path in metadata.parent.glob("*.TIF"):
        with rasterio.open(path, "r+") as dataset:
            dataset.crs = "EPSG:32721"
    aoi = _area(box(600001, 5099971, 600029, 5099999), 32721).to_crs(4326)
    output = tmp_path / "south"
    landsat.normalize_scene(metadata, output, products=("SR_B4",), aoi=aoi)
    with rasterio.open(output / "SR_B4.tif") as dataset:
        assert dataset.crs.to_epsg() == 32721
    outside = _area(box(700000, 5100000, 701000, 5101000), 32721)
    with pytest.raises(NoUsableData, match="overlap"):
        landsat.normalize_scene(metadata, tmp_path / "outside", products=("SR_B4",), aoi=outside)


def test_aster_essentials_never_extract_thermal_or_unrequested_swir(tmp_path, monkeypatch):
    source, geometry = synthetic_scene(tmp_path, monkeypatch)
    original = aster_spectral.subprocess.run
    extracted = []

    def capture(command, **kwargs):
        if command[1] != "-json":
            extracted.append(str(command[-2]))
        return original(command, **kwargs)

    monkeypatch.setattr(aster_spectral.subprocess, "run", capture)
    requested = aster_support.select_products()
    result = aster_support.process_support_scene(
        source,
        tmp_path / "out",
        _area(geometry, 32649),
        target_epsg=32649,
        data_prefix="Example",
        source_run_id="input",
        processing_run_id="selected",
        products=requested,
    )
    assert len(extracted) == 3
    assert all("VNIR_Swath" in name for name in extracted)
    names = {path.stem for path in result.raster_outputs}
    assert set(requested) <= names
    assert not any(
        name.startswith(("TIR_", "SWIR_")) or name.endswith("_Radiance") for name in names
    )
    assert "ASTER_Coincident_Spectral_Groups" not in names
    assert names == {
        *requested,
        "ASTER_B1_TOA_Reflectance",
        "ASTER_B2_TOA_Reflectance",
        "ASTER_B3N_TOA_Reflectance",
    }


def test_selected_aster_formula_keeps_exact_values_with_partial_telescope_on_cpu():
    bands = {
        "5": np.full((2, 3), 0.4, dtype="float32"),
        "6": np.full((2, 3), 0.2, dtype="float32"),
        "7": np.full((2, 3), 0.4, dtype="float32"),
    }
    selected = ("SWIR_AlOH_Proxy",)
    result, identity = gpu.compute_spectral_indices(
        bands,
        evaluator=partial(aster_spectral.spectral_indices, products=selected),
        backend="cpu",
        required_bands=tuple(bands),
    )
    np.testing.assert_array_equal(result["SWIR_AlOH_Proxy"][0], np.full((2, 3), 2.0))
    assert identity["cpu_telescopes"] == ["SWIR"]
