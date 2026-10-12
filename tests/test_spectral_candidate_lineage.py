"""Independent decision metadata and native processing identity at the anomaly boundary."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from zipfile import ZipFile

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.core.interpretation import anomaly_stack
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase02_remote_sensing import Phase02RemoteSensing
from tests.helpers.rasters import write_raster as _write_test_raster

_NAMES = ("Index-A", "Index-B", "Index-C")
_INDEX = "LithologyIndex_B11B12_B08B11_B04B03"


def _indices(path, values):
    _write_test_raster(
        path,
        width=32,
        height=32,
        count=values.shape[0],
        dtype=values.dtype,
        crs=32649,
        transform=from_origin(600000, 5100000, 30, 30),
        values=values,
    )


@pytest.mark.parametrize("case", ["constant", "screened", "below_area", "candidate"])
def test_every_evaluated_result_retains_literal_method_and_thresholds(tmp_path, case):
    values = np.full((3, 32, 32), 3 if case in {"constant", "screened"} else 1, "float32")
    if case == "below_area":
        values[:, 12, 12] = 5
    elif case == "candidate":
        values[:, 12:16, 12:16] = 5
    source, mask = tmp_path / "indices.tif", tmp_path / "mask.tif"
    _indices(source, values)
    _indices(mask, np.full((1, 32, 32), 0 if case == "screened" else 1, "uint8"))
    result = anomaly_stack.spectral_contrast_candidates(
        source,
        target_epsg=32649,
        band_names=_NAMES,
        usable_mask=mask,
        require_usable_support=True,
    )
    record = result.attrs["candidate_processing"]
    assert record["method"] == "multi-index-high-tail-spectral-contrast-v1"
    assert record["parameters"] == {
        "target_epsg": 32649,
        "band_names": list(_NAMES),
        "percentile": 95.0,
        "percentile_method": "linear",
        "minimum_indices": 2,
        "min_area_m2": 10000.0,
        "requested_min_area_m2": 10000.0,
        "effective_support_m": None,
        "effective_pixel_area_m2": None,
        "require_usable_support": True,
        "usable_mask_supplied": True,
    }
    assert record["jointly_valid_pixel_count"] == (0 if case == "screened" else 1024)
    assert record["threshold_values"] == (
        None if case == "screened" else dict.fromkeys(_NAMES, 3.0 if case == "constant" else 1.0)
    )
    assert record["threshold_evaluation"] == (
        "not_evaluated_no_valid_pixels" if case == "screened" else "evaluated"
    )
    assert (
        record["processing_code_sha256"]["anomaly_stack.py"]
        == hashlib.sha256(Path(anomaly_stack.__file__).read_bytes()).hexdigest()
    )
    assert record["software_versions"] == {
        **{name: version(name) for name in ("numpy", "rasterio", "geopandas", "shapely", "pyproj")},
        "GDAL": rasterio.__gdal_version__,
    }
    assert len(result) == (1 if case == "candidate" else 0)
    if case == "candidate":
        assert result.geometry.area.tolist() == [14400.0]


def test_empty_method_fingerprint_changes_with_parameters_not_filename(tmp_path):
    first, second = tmp_path / "one.tif", tmp_path / "two.tif"
    _indices(first, np.full((3, 32, 32), 3, "float32"))
    second.write_bytes(first.read_bytes())

    def run(source, percentile):
        return anomaly_stack.spectral_contrast_candidates(
            source,
            target_epsg=32649,
            band_names=_NAMES,
            percentile=percentile,
        ).attrs["candidate_processing"]

    initial, relocated, changed = run(first, 95), run(second, 95), run(first, 90)
    assert initial["method_fingerprint"] == relocated["method_fingerprint"]
    assert initial["method_fingerprint"] != changed["method_fingerprint"]
    assert changed["parameters"]["percentile"] == 90


def _safe(folder, number):
    folder.mkdir()
    archive = folder / "source.SAFE.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr(
            f"SOURCE{number}.SAFE/MTD_MSIL2A.xml",
            "<Level2A_User_Product><BOA_QUANTIFICATION_VALUE>10000</BOA_QUANTIFICATION_VALUE>"
            f"<PRODUCT_START_TIME>2026-07-0{number}T03:00:00Z</PRODUCT_START_TIME>"
            "<SPACECRAFT_NAME>Sentinel-2C</SPACECRAFT_NAME>"
            f"<PRODUCT_URI>LITERAL_ACQUISITION_{number}.SAFE</PRODUCT_URI>"
            "</Level2A_User_Product>",
        )
        bands = ("B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12", "SCL")
        for band in bands:
            resolution = 10 if band in {"B02", "B03", "B04", "B08"} else 20
            size = 320 // resolution
            values = np.full(
                (size, size), 5 if band == "SCL" else 2000, "uint8" if band == "SCL" else "uint16"
            )
            if band in {"B11", "B08", "B04"}:
                values[
                    80 // resolution : 200 // resolution, 80 // resolution : 200 // resolution
                ] = 4000 if band == "B11" else 6000
            path = folder / f"{band}.tif"
            _write_test_raster(
                path,
                count=1,
                width=size,
                height=size,
                dtype=values.dtype,
                crs=32649,
                transform=from_origin(600000 + 400 * (number - 1), 5100000, resolution, resolution),
                nodata=0,
                values=values,
                indexes=1,
            )
            bundle.write(
                path,
                f"SOURCE{number}.SAFE/GRANULE/G/IMG_DATA/R{resolution}m/BAND_{band}_{resolution}m.tif",
            )
    return archive


def _processed_phase(tmp_path):
    sources = {number: _safe(tmp_path / f"source{number}", number) for number in (1, 2)}
    ctx = SimpleNamespace(
        config=SimpleNamespace(
            target_epsg=32649,
            data_prefix="Test",
            register_prefix="Test",
            input_register=SimpleNamespace(phase_binding="primary_phase"),
        ),
        run_id="test",
        source_run_id_for=lambda _: "source",
        phase00_input_path=lambda record: sources[record.no],
        logger=logging.getLogger("test"),
    )
    phase = Phase02RemoteSensing()
    aoi = gpd.GeoDataFrame(geometry=[box(600000, 5099680, 600720, 5100000)], crs=32649)  # ty: ignore[no-matching-overload]
    directory = tmp_path / "phase02"
    for number in (1, 2):
        phase._do_sentinel_safe(
            cast(RunContext, ctx),
            directory,
            aoi,
            rec=SimpleNamespace(
                no=number, evidence_group="Sentinel", filename=sources[number].name
            ),
        )
    assert phase._failed == 0, phase._rows
    return phase, ctx, directory


@pytest.mark.parametrize(
    "changed",
    [
        "index",
        "mask",
        "clay",
        "ferric",
        "record_missing",
        "record_changed",
        "path",
        "source_identity",
    ],
)
def test_actual_native_handoff_rejects_changed_identity_and_retains_other_scene(tmp_path, changed):
    phase, ctx, directory = _processed_phase(tmp_path)
    first, second = list(phase._sentinel_scene_products)
    scene, other = phase._sentinel_scene_products[first], phase._sentinel_scene_products[second]
    targets = {
        "index": first,
        "mask": phase._sentinel_usable_masks[first],
        "clay": scene.products["ClaySWIRIndex_B11B12"],
        "ferric": scene.products["FerricIndex_B11B08"],
        "record_changed": scene.record_path,
    }
    if changed in targets:
        with targets[changed].open("ab") as output:
            output.write(b"changed bytes")
    elif changed == "record_missing":
        scene.record_path.unlink()
    elif changed == "path":
        scene.products["ClaySWIRIndex_B11B12"] = other.products["ClaySWIRIndex_B11B12"]
    else:
        phase._sentinel_scene_products[first] = replace(scene, source_sha256="b" * 64)
    phase._do_anomaly_stack(ctx, directory)
    result = vector_io.read_layer(phase._vector_outputs[-1], "remote_sensing_anomaly_polygon")
    assert result.source_sha256.tolist() == [other.source_sha256]
    summary = json.loads(phase._vector_outputs[-1].with_suffix(".json").read_text())
    assert len(summary["acquisitions"]) == 1
    assert len(summary["unavailable"]) == 1
    assert first.name in summary["unavailable"][0]
    assert not any(item["source_sha256"] == scene.source_sha256 for item in summary["acquisitions"])


def test_known_native_identity_is_rechecked_after_sampling(tmp_path, monkeypatch):
    phase, ctx, directory = _processed_phase(tmp_path)
    first, second = list(phase._sentinel_scene_products)
    scene = phase._sentinel_scene_products[first]
    original = anomaly_stack.stack_remote_sensing_anomalies

    def change_after_read(anomalies, **kwargs):
        result = original(anomalies, **kwargs)
        if anomalies.source_sha256.iloc[0] == scene.source_sha256:
            with scene.products["ClaySWIRIndex_B11B12"].open("ab") as output:
                output.write(b"changed after mean sampling")
        return result

    monkeypatch.setattr(anomaly_stack, "stack_remote_sensing_anomalies", change_after_read)
    phase._do_anomaly_stack(ctx, directory)
    result = vector_io.read_layer(phase._vector_outputs[-1], "remote_sensing_anomaly_polygon")
    assert result.source_sha256.tolist() == [phase._sentinel_scene_products[second].source_sha256]
    summary = json.loads(phase._vector_outputs[-1].with_suffix(".json").read_text())
    assert len(summary["unavailable"]) == 1


def test_canonical_anomaly_metadata_preserves_native_processing_and_mask_qualification(tmp_path):
    phase, ctx, directory = _processed_phase(tmp_path)
    phase._do_anomaly_stack(ctx, directory)
    metadata_path = phase._vector_outputs[-1].with_suffix(".json")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert len(metadata["acquisitions"]) == 2
    for acquisition in metadata["acquisitions"]:
        assert acquisition["source_sha256"]
        assert acquisition["processing"]["parameters"]["require_usable_support"]
        assert acquisition["processing"]["parameters"]["usable_mask_supplied"]
        assert acquisition["processing"]["parameters"]["target_epsg"] == 32649
    assert not list(directory.rglob("*.md"))
