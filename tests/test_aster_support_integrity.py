from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.affinity import translate
from shapely.geometry import box

from mining_pipeline.core.datasets.fingerprints import sha256_value
from mining_pipeline.core.remote_sensing import aster_spectral, aster_support
from tests.helpers.rasters import write_raster as _write_test_raster


@pytest.fixture
def scene(tmp_path, monkeypatch):
    def process(source, output, geometry, **kwargs):
        raster = output / "Index.tif"
        _write_test_raster(
            raster,
            height=2,
            width=2,
            count=1,
            dtype="float32",
            crs="EPSG:32649",
            transform=from_origin(600000, 5100000, 90, 90),
            nodata=-9999,
            values=np.ones((2, 2), dtype="float32"),
            indexes=1,
        )
        frame = gpd.GeoDataFrame({"area_ha": [3.24]}, geometry=[geometry], crs="EPSG:32649")  # ty: ignore[no-matching-overload]
        return (
            [{"path": str(raster), "pixel_m": 90, "units": "ratio"}],
            frame,
            {"statistics": [], "calibration": {}, "canonical_source_manifest": "fixture-only"},
        )

    monkeypatch.setattr(aster_spectral, "process_scene", process)
    monkeypatch.setattr(aster_spectral, "verify_scientific_contracts", lambda *args: None)
    source = tmp_path / "source.hdf"
    source.write_bytes(b"observation")
    aoi = gpd.GeoDataFrame(geometry=[box(600000, 5099820, 600180, 5100000)], crs="EPSG:32649")  # ty: ignore[no-matching-overload]
    return source, aoi


def _run(source: Path, output: Path, aoi, *, source_run="source-one", run="producer"):
    return aster_support.process_support_scene(
        source,
        output,
        aoi,
        target_epsg=32649,
        data_prefix="Test",
        source_run_id=source_run,
        processing_run_id=run,
    )


def test_destination_containing_any_raw_input_is_rejected_without_changes(scene, tmp_path):
    source, aoi = scene
    with pytest.raises(ValueError, match="input"):
        _run(source, tmp_path, aoi)
    assert source.read_bytes() == b"observation"


def test_unowned_directory_and_untracked_files_are_preserved(scene, tmp_path):
    source, aoi = scene
    output = tmp_path / "operator"
    output.mkdir()
    note = output / "operator.txt"
    note.write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="unrelated|unowned"):
        _run(source, output, aoi)
    assert note.read_text(encoding="utf-8") == "keep"
    owned = tmp_path / "owned"
    _run(source, owned, aoi)
    extra = owned / "operator.txt"
    extra.write_text("also keep", encoding="utf-8")
    source.write_bytes(b"updated observation")
    with pytest.raises(ValueError, match="unrelated|untracked"):
        _run(source, owned, aoi)
    assert extra.read_text(encoding="utf-8") == "also keep"


def test_cache_seal_detects_modified_scientific_claims(scene, tmp_path):
    source, aoi = scene
    first = _run(source, tmp_path / "output", aoi)
    record = json.loads(first.record_path.read_text(encoding="utf-8"))
    record["polygons"] = 999
    first.record_path.write_text(json.dumps(record), encoding="utf-8")
    again = _run(source, tmp_path / "output", aoi)
    assert not again.cache_reused
    assert again.n_targets == 1


def test_missing_owned_payload_is_regenerated_without_losing_source(scene, tmp_path):
    source, aoi = scene
    first = _run(source, tmp_path / "output", aoi)
    first.raster_outputs[0].unlink()
    again = _run(source, tmp_path / "output", aoi)
    assert not again.cache_reused
    assert again.raster_outputs[0].is_file()
    assert source.read_bytes() == b"observation"


def test_source_custody_change_invalidates_cache_and_consumer_run_is_explicit(scene, tmp_path):
    source, aoi = scene
    output = tmp_path / "output"
    _run(source, output, aoi)
    same = _run(source, output, aoi, run="consumer")
    assert same.cache_reused
    assert same.metadata["processing_run_id"] == "producer"
    assert same.consuming_processing_run_id == "consumer"
    changed = _run(source, output, aoi, source_run="source-two", run="producer-two")
    assert not changed.cache_reused
    assert changed.metadata["source_run_id"] == "source-two"


def test_consumer_verification_preserves_the_actual_producer_and_consuming_run(scene, tmp_path):
    source, aoi = scene
    _run(source, tmp_path / "output", aoi)
    reused = _run(source, tmp_path / "output", aoi, run="consumer")
    verified = aster_support.verify_result(reused)
    assert verified.metadata == reused.metadata
    assert verified.metadata["processing_run_id"] == "producer"
    assert verified.consuming_processing_run_id == "consumer"
    assert verified.cache_reused is True
    assert verified.polygon_file == reused.polygon_file
    assert verified.raster_outputs == reused.raster_outputs


@pytest.mark.parametrize("payload", ["polygon", "raster"])
def test_consumer_verification_rejects_changed_valid_native_payload(scene, tmp_path, payload):
    source, aoi = scene
    produced = _run(source, tmp_path / "output", aoi)
    if payload == "polygon":
        frame = gpd.read_file(produced.polygon_file, layer="aster_high_alteration_support")
        frame.geometry = frame.geometry.map(lambda geometry: translate(geometry, xoff=30))
        frame.to_file(produced.polygon_file, layer="aster_high_alteration_support", driver="GPKG")
        assert frame.geometry.is_valid.all()
    else:
        with rasterio.open(produced.raster_outputs[0], "r+") as dataset:
            dataset.write(np.full((2, 2), 3, dtype="float32"), 1)
    with pytest.raises(ValueError, match="payload changed"):
        aster_support.verify_result(produced)


@pytest.mark.parametrize(
    "reseal,replace_captured_metadata", [(False, False), (True, False), (True, True)]
)
def test_consumer_verification_cannot_authorize_a_rewritten_record(
    scene, tmp_path, reseal, replace_captured_metadata
):
    source, aoi = scene
    produced = _run(source, tmp_path / "output", aoi)
    record = json.loads(produced.record_path.read_text(encoding="utf8"))
    record["scene"]["acquisition_date"] = "2004-01-01"
    if reseal:
        record.pop("generation_sha256")
        record["generation_sha256"] = sha256_value(record)
    produced.record_path.write_text(json.dumps(record), encoding="utf8")
    if replace_captured_metadata:
        produced.metadata.clear()
        produced.metadata.update(record)
    with pytest.raises(ValueError, match="record.*changed|generation.*changed"):
        aster_support.verify_result(produced)


def test_consumer_verification_rejects_a_different_native_product_descriptor(scene, tmp_path):
    source, aoi = scene
    produced = _run(source, tmp_path / "output", aoi)
    substituted = replace(produced, polygon_file=produced.record_path.parent / "other.gpkg")
    with pytest.raises(ValueError, match="paths.*changed|descriptor"):
        aster_support.verify_result(substituted)
