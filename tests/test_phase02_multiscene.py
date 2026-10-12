"""Independent acquisition footprints and quality remain distinct in Phase 02."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import cast

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.core.interpretation import anomaly_stack
from mining_pipeline.core.remote_sensing import aster_spectral, aster_support, sentinel
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.phases.phase02_remote_sensing import (
    Phase02RemoteSensing,
    _SentinelSceneProducts,
)
from tests.helpers.aster import synthetic_scene
from tests.helpers.rasters import write_raster as _write_test_raster
from tests.helpers.sentinel import declared_product


def _context():
    return SimpleNamespace(
        dry_run=False,
        config=SimpleNamespace(
            target_epsg=32649,
            data_prefix="Test",
            input_register=SimpleNamespace(phase_binding="primary_phase"),
        ),
        records_for_phase=lambda _: [],
    )


def test_core_assembly_accepts_source_bindings_without_phase_context(tmp_path, monkeypatch):
    phase = Phase02RemoteSensing()
    source, _, source_id = _scene(phase, tmp_path, monkeypatch, 1, peak=5)
    assembled = anomaly_stack.assemble_remote_sensing_anomalies(
        tmp_path,
        target_epsg=32649,
        sentinel_masks=phase._sentinel_usable_masks,
        sentinel_scenes=phase._sentinel_scene_products,
    )
    assert assembled.failures == []
    assert len(assembled.frame) == 1
    assert assembled.frame.geometry.iloc[0].equals(box(600360, 5099520, 600480, 5099640))
    assert assembled.frame.source_product.tolist() == [source.name]
    assert assembled.frame.source_sha256.tolist() == [source_id]
    assert assembled.frame.sentinel_b11_b12_mean.tolist() == [5]
    assert assembled.frame.evidence_line_count.tolist() == [1]


def test_core_assembly_keeps_valid_empty_acquisition_metadata(tmp_path, monkeypatch):
    phase = Phase02RemoteSensing()
    _scene(phase, tmp_path, monkeypatch, 1)
    assembled = anomaly_stack.assemble_remote_sensing_anomalies(
        tmp_path,
        target_epsg=32649,
        sentinel_masks=phase._sentinel_usable_masks,
        sentinel_scenes=phase._sentinel_scene_products,
    )
    assert assembled.frame.empty
    assert assembled.failures == []
    assert assembled.acquisitions[0]["status"] == "empty_valid_result"
    raw_processing = assembled.acquisitions[0]["processing"]
    assert isinstance(raw_processing, dict)
    processing = cast(dict[str, object], raw_processing)
    assert processing["threshold_values"] == {
        "B11/B12": 1,
        "B08/B11": 1,
        "B04/B03": 1,
    }


def test_core_assembly_dissolves_received_mapping_and_keeps_all_source_paths(tmp_path):
    paths = []
    for index, footprint in enumerate(
        (
            box(600000, 5099800, 600200, 5100000),
            box(600200, 5099800, 600400, 5100000),
        )
    ):
        path = tmp_path / f"received{index}.gpkg"
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"alteration_type": ["argillic"], "source_file": [path.name]},
            geometry=[footprint],
            crs=32649,
        )
        vector_io.write_layer(frame, path, layer="received_alteration")
        paths.append(path)
    assembled = anomaly_stack.assemble_remote_sensing_anomalies(
        tmp_path, target_epsg=32649, received_polygons=tuple(paths)
    )
    assert assembled.failures == []
    assert len(assembled.frame) == 1
    assert assembled.frame.geometry.iloc[0].equals(box(600000, 5099800, 600400, 5100000))
    assert assembled.frame.area_m2.tolist() == [80000]
    assert assembled.frame.evidence_line_count.tolist() == [1]
    assert json.loads(assembled.frame.source_products_json.iloc[0]) == [path.name for path in paths]


def _write(path, values, *, x=600000, nodata=None, crs=32649):
    if values.ndim == 2:
        values = values[None]
    _write_test_raster(
        path,
        width=32,
        height=32,
        count=values.shape[0],
        dtype=values.dtype,
        crs=crs,
        transform=from_origin(x, 5100000, 30, 30),
        nodata=nodata,
        values=values,
        tags={"native_sensor_resolution_m": "20", "acquisition_id": f"scene-{x}"},
    )


def _scene(
    phase,
    directory,
    monkeypatch,
    number,
    *,
    x=600000,
    peak=None,
    background=1,
    source_resolution_m=30,
):
    source = directory / f"Input{number}_Sentinel2_LithologyIndex.tif"
    mask = directory / f"Input{number}_Sentinel2_UsablePixelMask.tif"
    clay = directory / f"Input{number}_Sentinel2_ClaySWIRIndex.tif"
    ferric = directory / f"Input{number}_Sentinel2_FerricIndex.tif"
    values = np.full((3, 32, 32), background, "float32")
    if peak is not None:
        values[:, 12:16, 12:16] = peak
    _write(source, values, x=x)
    _write(mask, np.ones((32, 32), "uint8"), x=x)
    _write(clay, values[0], x=x)
    _write(ferric, np.full((32, 32), number + 6, "float32"), x=x)
    phase._sentinel_usable_masks[source] = mask
    phase._outputs.extend((source, mask, clay, ferric))
    identity = hashlib.sha256(f"independent-acquisition-{number}".encode()).hexdigest()
    scenes = dict(getattr(phase, "_sentinel_scene_products", {}))
    scenes[source] = _SentinelSceneProducts(
        products={
            "LithologyIndex_B11B12_B08B11_B04B03": source,
            "UsablePixelMask": mask,
            "ClaySWIRIndex_B11B12": clay,
            "FerricIndex_B11B08": ferric,
        },
        record_path=directory / f"Input{number}_Processing.json",
        source_sha256=identity,
        metadata_member=f"S2A_acquisition{number}.SAFE/MTD_MSIL2A.xml",
        band_members={
            band: f"acquisition{number}/R{'10' if band in {'B02', 'B03', 'B04', 'B08'} else '20'}m/{band}.jp2"
            for band in sentinel.REQUIRED_BANDS
        },
        record_sha256="",
    )
    monkeypatch.setattr(phase, "_sentinel_scene_products", scenes, raising=False)
    _reseal_scene(phase, source, source_resolution_m=source_resolution_m)
    return source, mask, identity


def _reseal_scene(phase, source, *, source_resolution_m=30):
    scene = phase._sentinel_scene_products[source]
    with rasterio.open(source) as reader:
        grids = {
            band: {
                "crs_wkt": reader.crs.to_wkt(),
                "delivered_resolution": [float(source_resolution_m)] * 2,
            }
            for band in sentinel.REQUIRED_BANDS
        }
    acquisition = sentinel.SentinelSafeSource(
        archive=scene.record_path.parent / "synthetic.SAFE.zip",
        metadata_member=scene.metadata_member,
        band_members=scene.band_members,
        quantification_value=10000,
        additive_offsets=dict.fromkeys(sentinel.SPECTRAL_BANDS, 0.0),
    )
    identities = tuple(
        declared_product(
            product, path, acquisition, scene.source_sha256, epsg=32649, resolution=30, grids=grids
        )
        for product, path in scene.products.items()
    )
    record = sentinel.SentinelProcessingRecord(
        source_run_id="synthetic-source",
        processing_run_id="synthetic-processing",
        source_path="synthetic.SAFE.zip",
        source_sha256=scene.source_sha256,
        source_size_bytes=1,
        metadata_member=scene.metadata_member,
        band_members=scene.band_members,
        quantification_value=10000,
        additive_offsets=dict.fromkeys(sentinel.SPECTRAL_BANDS, 0.0),
        target_epsg=32649,
        target_resolution_m=30,
        clip_buffer_m=1000,
        valid_pixel_count=1024,
        source_grid_metadata=grids,
        outputs=tuple(identities),
    )
    scene.record_path.write_text(record.model_dump_json(), encoding="utf8")
    phase._sentinel_scene_products[source] = replace(
        scene, record_sha256=hashlib.sha256(scene.record_path.read_bytes()).hexdigest()
    )


def test_coarse_source_cannot_promote_sub_support_candidate_area(tmp_path, monkeypatch):
    phase = Phase02RemoteSensing()
    source, mask, _ = _scene(phase, tmp_path, monkeypatch, 1, peak=5, source_resolution_m=300)
    diagnostic = anomaly_stack.spectral_contrast_candidates(
        source,
        target_epsg=32649,
        band_names=("B11/B12", "B08/B11", "B04/B03"),
        usable_mask=mask,
        require_usable_support=True,
    )
    assert diagnostic.geometry.area.tolist() == [14400]
    assembled = anomaly_stack.assemble_remote_sensing_anomalies(
        tmp_path,
        target_epsg=32649,
        sentinel_masks=phase._sentinel_usable_masks,
        sentinel_scenes=phase._sentinel_scene_products,
    )
    assert assembled.failures == []
    assert assembled.frame.empty
    acquisition = assembled.acquisitions[0]
    assert acquisition["native_sensor_resolution_m"] == "20"
    assert acquisition["effective_support_resolution_m"] == 300
    assert acquisition["status"] == "empty_valid_result"
    processing = acquisition["processing"]
    assert isinstance(processing, dict)
    parameters = cast(dict[str, dict], processing)["parameters"]
    assert parameters["requested_min_area_m2"] == 10000
    assert parameters["min_area_m2"] == 90000
    assert parameters["effective_pixel_area_m2"] == 90000


def _read(phase):
    assert phase._vector_outputs, phase._anomaly_note
    return vector_io.read_layer(phase._vector_outputs[-1], "remote_sensing_anomaly_polygon")


def test_later_scene_candidates_survive_an_earlier_constant_scene(tmp_path, monkeypatch):
    phase = Phase02RemoteSensing()
    _scene(phase, tmp_path, monkeypatch, 1)
    second, _, identity = _scene(phase, tmp_path, monkeypatch, 2, x=602000, peak=9)
    phase._do_anomaly_stack(_context(), tmp_path)
    result = _read(phase)
    assert len(result) == 1
    assert result.geometry.area.iloc[0] == pytest.approx(14400)
    assert result.geometry.iloc[0].equals(box(602360, 5099520, 602480, 5099640))
    assert result["source_product"].tolist() == [second.name]
    assert result["source_sha256"].tolist() == [identity]


def test_auxiliary_indices_from_one_scene_do_not_count_as_independent_evidence(
    tmp_path, monkeypatch
):
    phase = Phase02RemoteSensing()
    _scene(phase, tmp_path, monkeypatch, 1, peak=5)
    phase._do_anomaly_stack(_context(), tmp_path)
    result = _read(phase)
    assert result["evidence_line_count"].tolist() == [1]
    assert result["sentinel_clay_index_mean"].tolist() == [5]


@pytest.mark.parametrize("overlap", [False, True])
def test_all_scenes_keep_their_own_measurements_thresholds_and_one_evidence_family(
    tmp_path, monkeypatch, overlap
):
    phase = Phase02RemoteSensing()
    first, _, first_id = _scene(phase, tmp_path, monkeypatch, 1, peak=5)
    second, _, second_id = _scene(
        phase, tmp_path, monkeypatch, 2, x=600000 if overlap else 602000, peak=9, background=2
    )
    phase._do_anomaly_stack(_context(), tmp_path)
    result = _read(phase)
    assert len(result) == 2
    assert result["anomaly_id"].is_unique
    assert set(result["source_product"]) == {first.name, second.name}
    rows = result.set_index("source_sha256")
    assert rows.loc[first_id, "sentinel_clay_index_mean"] == 5
    assert rows.loc[second_id, "sentinel_clay_index_mean"] == 9
    assert rows.loc[first_id, "sentinel_ferric_index_mean"] == 7
    assert rows.loc[second_id, "sentinel_ferric_index_mean"] == 8
    assert "B11/B12=1" in rows.loc[first_id, "threshold_values"]
    assert "B11/B12=2" in rows.loc[second_id, "threshold_values"]
    assert result["evidence_line_count"].tolist() == [1, 1]
    assert result["source_grid_resolution_m"].tolist() == [30, 30]
    assert result["source_native_sensor_resolution_m"].tolist() == ["20", "20"]
    for members in result["source_band_members_json"]:
        assert json.loads(members)["B11"].endswith("/R20m/B11.jp2")


def test_each_scene_uses_its_own_usable_mask_without_suppressing_other_acquisitions(
    tmp_path, monkeypatch
):
    phase = Phase02RemoteSensing()
    first, first_mask, _ = _scene(phase, tmp_path, monkeypatch, 1, peak=5)
    second, _, _ = _scene(phase, tmp_path, monkeypatch, 2, x=602000, peak=9)
    mask = np.ones((32, 32), "uint8")
    mask[12:16, 12:16] = 0
    _write(first_mask, mask)
    _reseal_scene(phase, first)
    phase._do_anomaly_stack(_context(), tmp_path)
    result = _read(phase)
    assert result["source_product"].tolist() == [second.name]
    assert first.name not in result["source_product"].tolist()


def test_sentinel_and_aster_spines_both_survive_without_cross_acquisition_values(
    tmp_path, monkeypatch
):
    phase = Phase02RemoteSensing()
    sentinel, _, _ = _scene(phase, tmp_path, monkeypatch, 1, peak=5)
    produced = _native_aster_scene(phase, tmp_path, monkeypatch)
    aster = produced.polygon_file
    aster_product = aster.relative_to(tmp_path).as_posix()
    phase._do_anomaly_stack(_context(), tmp_path)
    result = _read(phase)
    assert set(result["source_product"]) == {aster_product, sentinel.name}
    assert result["anomaly_id"].is_unique
    aster_row = result[result["source_product"] == aster_product].iloc[0]
    assert aster_row.geometry.equals(box(604000, 5099800, 604200, 5100000))
    assert np.isnan(aster_row["sentinel_clay_index_mean"])
    assert aster_row["evidence_line_count"] == 1
    assert "source-specific" in aster_row["spectral_acquisition_qualification"]
    assert aster_row["source_sha256"] == produced.metadata["dependencies"]["source_sha256"]
    assert aster_row["source_acquisition_date"] == "2003-01-04"
    assert produced.record_path.is_file()


def test_legacy_aster_polygon_cannot_vote_but_qualified_sentinel_survives(tmp_path, monkeypatch):
    phase = Phase02RemoteSensing()
    sentinel, _, _ = _scene(phase, tmp_path, monkeypatch, 1, peak=5)
    aster = tmp_path / "ASTER_High_Alteration_Support_Polygons.gpkg"
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "candidate_basis": ["independent ASTER support"],
            "source_ids": ["delivered-aster-001"],
            "acquisition_date": ["2003-06-01"],
        },
        geometry=[box(604000, 5099800, 604200, 5100000)],
        crs=32649,
    )
    vector_io.write_layer(frame, aster, layer="aster_high_alteration_support")
    phase._qualified_aster_polygons = [aster]
    phase._do_anomaly_stack(_context(), tmp_path)
    result = _read(phase)
    assert result["source_product"].tolist() == [sentinel.name]
    assert result["sentinel_clay_index_mean"].tolist() == [5]
    assert phase._anomaly_failed_qualified == (aster,)
    assert "source-bound spectral contract" in phase._anomaly_note
    assert aster.is_file()
    assert not (aster.parent / aster_support.RECORD).exists()


def _native_aster_scene(phase, directory, monkeypatch):
    source, _ = synthetic_scene(directory, monkeypatch, origin=(604000, 5100000))
    footprint = box(604000, 5099800, 604200, 5100000)
    aoi = gpd.GeoDataFrame(geometry=[footprint], crs=32649)  # ty: ignore[no-matching-overload]

    process_scene = aster_spectral.process_scene

    def synthetic_spectral_result(*args, **kwargs):
        products, _, scene = process_scene(*args, **kwargs)
        candidates = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"candidate_basis": ["synthetic ASTER support"]},
            geometry=[footprint],
            crs=32649,
        )
        return products, candidates, scene

    monkeypatch.setattr(aster_spectral, "process_scene", synthetic_spectral_result)
    produced = aster_support.process_support_scene(
        source,
        directory / "native-aster",
        aoi,
        target_epsg=32649,
        data_prefix="Test",
        source_run_id="synthetic-raw",
        processing_run_id="synthetic-processed",
    )
    phase._qualified_aster_polygons = [produced.polygon_file]
    phase._aster_scene_products = {produced.polygon_file: produced}
    return produced


@pytest.mark.parametrize("mutation", ["before_read", "after_sampling", "resealed_record"])
def test_native_aster_consumer_rechecks_captured_generation_and_preserves_other_scene(
    tmp_path, monkeypatch, mutation
):
    phase = Phase02RemoteSensing()
    sentinel_source, _, _ = _scene(phase, tmp_path, monkeypatch, 1, peak=5)
    produced = _native_aster_scene(phase, tmp_path, monkeypatch)

    def change_polygon():
        candidates = vector_io.read_layer(produced.polygon_file, "aster_high_alteration_support")
        candidates.geometry = candidates.geometry.translate(xoff=100)
        vector_io.write_layer(
            candidates, produced.polygon_file, layer="aster_high_alteration_support"
        )

    if mutation == "before_read":
        change_polygon()
    elif mutation == "resealed_record":
        from mining_pipeline.core.datasets.fingerprints import sha256_value

        record = json.loads(produced.record_path.read_text(encoding="utf-8"))
        record["scene"]["acquisition_date"] = "2003-01-05"
        record["generation_sha256"] = sha256_value(
            {key: value for key, value in record.items() if key != "generation_sha256"}
        )
        produced.record_path.write_text(json.dumps(record), encoding="utf-8")
    else:
        original = anomaly_stack.stack_remote_sensing_anomalies

        def change_after_sampling(*args, **kwargs):
            result = original(*args, **kwargs)
            if kwargs["spine_line"] == "aster-alteration":
                change_polygon()
            return result

        monkeypatch.setattr(anomaly_stack, "stack_remote_sensing_anomalies", change_after_sampling)

    phase._do_anomaly_stack(_context(), tmp_path)
    assert _read(phase).source_product.tolist() == [sentinel_source.name]
    record = json.loads(phase._vector_outputs[-1].with_suffix(".json").read_text())
    assert any(produced.polygon_file.name in failure for failure in record["unavailable"])
    assert len(record["acquisitions"]) == 1
    assert phase._anomaly_failed_qualified == (produced.polygon_file,)
    report = phase.qaqc(_context())
    item = next(item for item in report.items if "Spectral anomaly acquisition" in item.item)
    assert item.decision.value == "Fail"


def test_native_aster_consumer_accepts_unchanged_captured_source(tmp_path, monkeypatch):
    phase = Phase02RemoteSensing()
    produced = _native_aster_scene(phase, tmp_path, monkeypatch)
    phase._do_anomaly_stack(_context(), tmp_path)
    result = _read(phase)
    assert result.geometry.iloc[0].equals(box(604000, 5099800, 604200, 5100000))
    assert result.source_sha256.tolist() == [produced.metadata["dependencies"]["source_sha256"]]
    assert result.source_acquisition_date.tolist() == ["2003-01-04"]


def test_no_actual_candidates_still_writes_an_inspectable_empty_result(tmp_path, monkeypatch):
    phase = Phase02RemoteSensing()
    _, _, first_id = _scene(phase, tmp_path, monkeypatch, 1)
    _, _, second_id = _scene(phase, tmp_path, monkeypatch, 2, x=602000)
    phase._do_anomaly_stack(_context(), tmp_path)
    result = _read(phase)
    assert result.empty
    assert "2 acquisition(s) evaluated" in phase._anomaly_note
    record = json.loads(phase._vector_outputs[-1].with_suffix(".json").read_text())
    assert {item["source_sha256"] for item in record["acquisitions"]} == {first_id, second_id}
    assert all(item["status"] == "empty_valid_result" for item in record["acquisitions"])
    assert all(item["source_usable_mask_sha256"] for item in record["acquisitions"])
    assert phase._anomaly_candidate_count == 0
    report = phase.qaqc(_context())
    item = next(item for item in report.items if "Spectral anomaly acquisition" in item.item)
    assert item.decision.value == "Pass"
    assert not any(
        product.label == "Integrated remote-sensing anomalies"
        for product in phase.required_products
    )


def test_fully_screened_acquisition_records_a_processed_empty_result(tmp_path, monkeypatch):
    phase = Phase02RemoteSensing()
    source, mask, _ = _scene(phase, tmp_path, monkeypatch, 1, peak=5)
    _write(mask, np.zeros((32, 32), "uint8"))
    _reseal_scene(phase, source)
    phase._do_anomaly_stack(_context(), tmp_path)
    assert _read(phase).empty
    summary = json.loads(phase._vector_outputs[-1].with_suffix(".json").read_text())
    acquisition = summary["acquisitions"][0]
    assert acquisition["processing"]["jointly_valid_pixel_count"] == 0
    assert acquisition["processing"]["status"] == "processed"
    assert "No jointly valid pixels" in acquisition["processing"]["empty_reason"]
    assert summary["unavailable"] == []


def test_misaligned_quality_mask_stays_a_failure_and_other_scene_still_processes(
    tmp_path, monkeypatch
):
    phase = Phase02RemoteSensing()
    first, mask, _ = _scene(phase, tmp_path, monkeypatch, 1, peak=5)
    second, _, _ = _scene(phase, tmp_path, monkeypatch, 2, x=602000, peak=9)
    _write(mask, np.ones((32, 32), "uint8"), x=600030)
    _reseal_scene(phase, first)
    phase._do_anomaly_stack(_context(), tmp_path)
    assert _read(phase)["source_product"].tolist() == [second.name]
    summary = json.loads(phase._vector_outputs[-1].with_suffix(".json").read_text())
    assert len(summary["acquisitions"]) == 1
    assert any(first.name in item and "same grid" in item for item in summary["unavailable"])


def test_empty_support_does_not_hide_a_missing_source_crs(tmp_path):
    source, mask = tmp_path / "undeclared_crs.tif", tmp_path / "mask.tif"
    _write(source, np.ones((3, 32, 32), "float32"), crs=None)
    _write(mask, np.zeros((32, 32), "uint8"))
    with pytest.raises(ValueError, match="no CRS"):
        anomaly_stack.spectral_contrast_candidates(
            source,
            target_epsg=32649,
            band_names=("B11/B12", "B08/B11", "B04/B03"),
            usable_mask=mask,
            require_usable_support=True,
        )
