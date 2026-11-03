"""Requested optical products determine reads, QA dependencies and native AOI support."""

from __future__ import annotations

from functools import partial

import geopandas as gpd
import numpy as np
import rasterio
from shapely.geometry import box

from mining_pipeline.core.remote_sensing import aster_spectral, aster_support, gpu, sentinel
from mining_pipeline.core.remote_sensing.spectral_contract import require_spectral_processing
from tests.helpers.aster import synthetic_scene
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
