from __future__ import annotations

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.remote_sensing import aster_readiness as readiness


@pytest.fixture
def inspected_source(tmp_path, monkeypatch):
    source_root = tmp_path / "raw"
    output = tmp_path / "processed"
    source_root.mkdir()
    output.mkdir()
    source = source_root / "aster.hdf"
    source.write_bytes(b"synthetic source")
    inspections = tuple(
        readiness.AsterSubdatasetInspection(
            logical_name=name,
            description=name,
            width=4,
            height=4,
            band_types=("UInt16",),
            geolocation_evidence=("gcps",),
        )
        for name in sorted(
            f"{swath}:{dataset}" for swath, dataset in readiness.BAND_SUBDATASETS.values()
        )
    )
    monkeypatch.setattr(readiness, "_gdalinfo_path", lambda _: tmp_path / "gdalinfo.exe")
    monkeypatch.setattr(readiness, "_gdal_version", lambda _: "synthetic GDAL")
    monkeypatch.setattr(readiness, "_inspect_hdf", lambda *_: inspections)
    valid = output / "valid.tif"
    with rasterio.open(
        valid,
        "w",
        driver="GTiff",
        width=4,
        height=4,
        count=1,
        dtype="float32",
        crs="EPSG:32647",
        transform=from_origin(300000, 5100000, 30, 30),
        nodata=-9999,
    ) as dataset:
        dataset.write(np.ones((4, 4), dtype="float32"), 1)
    arguments = {
        "source_run_id": "raw",
        "processing_run_id": "processed",
        "source_phase_root": source_root,
        "source_path": source,
        "phase_root": output,
        "target_epsg": 32647,
        "gdalwarp": tmp_path / "gdalwarp.exe",
    }
    return arguments, valid, inspections


def test_one_invalid_requested_output_prevents_ready_status(inspected_source):
    arguments, valid, _ = inspected_source
    bad = valid.with_name("corrupt.tif")
    bad.write_bytes(b"not a raster")
    result = readiness.validate_aster_readiness(**arguments, output_rasters=(valid, bad))
    assert result.status is readiness.AsterReadinessStatus.UNAVAILABLE
    assert not result.reprojection_test_passed


def test_ready_record_identifies_actual_registered_source_and_consumed_bands(
    inspected_source, monkeypatch
):
    arguments, valid, inspections = inspected_source
    consumed = tuple(item for item in inspections if item.logical_name.startswith("VNIR"))
    monkeypatch.setattr(readiness, "_inspect_hdf", lambda *_: consumed)
    expected = tuple(item.logical_name for item in consumed)
    result = readiness.validate_aster_readiness(
        **arguments,
        output_rasters=(valid,),
        source_input_no=18,
        required_logical_subdatasets=expected,
    )
    assert result.status is readiness.AsterReadinessStatus.READY
    assert result.source_input_no == 18
    assert result.required_logical_subdatasets == expected


def test_legacy_readiness_seal_remains_loadable(inspected_source, tmp_path):
    import json

    from mining_pipeline.core.datasets.fingerprints import sha256_value

    arguments, valid, _ = inspected_source
    record = readiness.validate_aster_readiness(**arguments, output_rasters=(valid,))
    original = record.model_dump(mode="python", exclude={"expected_output_count", "readiness_id"})
    original["format_version"] = "1.0.0"
    payload = record.model_dump(mode="json", exclude={"expected_output_count"})
    payload["format_version"] = "1.0.0"
    payload["readiness_id"] = sha256_value(original)
    path = tmp_path / "legacy-readiness.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    restored = readiness.load_aster_readiness_record(path)
    assert restored.status is readiness.AsterReadinessStatus.READY
    assert restored.format_version == "1.0.0"
