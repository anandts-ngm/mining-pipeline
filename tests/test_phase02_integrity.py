"""Terrain source identity and role-driven Phase 02 processing contracts."""

from __future__ import annotations

import json
import logging
import shutil
from contextlib import nullcontext
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import LineString, box

from mining_pipeline.core import lineaments
from mining_pipeline.core.methodology import load_phase02_processing_contract
from mining_pipeline.core.remote_sensing import (
    aster,
    aster_readiness,
    aster_spectral,
    aster_support,
)
from mining_pipeline.core.terrain import hydrology
from mining_pipeline.engine.storage.run_storage import (
    RunLayout,
    generate_run_id,
    seal_and_finalize_phase,
)
from mining_pipeline.phases import phase02_remote_sensing as module
from mining_pipeline.phases.base import PhaseResult


def _context(tmp_path, *, binding="pinned"):
    return SimpleNamespace(
        config=SimpleNamespace(
            input_register=SimpleNamespace(phase_binding=binding),
            data_prefix="Survey",
            register_prefix="Survey",
            target_epsg=32647,
        ),
        logger=logging.getLogger(__name__),
        phase_dir=lambda phase_id: tmp_path / phase_id,
        phase00_input_path=lambda record: tmp_path / "source" / record.filename,
    )


def _record(no, filename, *, role="dem-elevation", profile_id=""):
    return SimpleNamespace(
        no=no,
        filename=filename,
        evidence_group="terrain",
        processing_role=role,
        processing_profile_id=profile_id,
        file_type="raster",
    )


def _plane(path, rise_per_m):
    path.parent.mkdir(parents=True, exist_ok=True)
    rr, cc = np.mgrid[:96, :96]
    values = (1000 + cc * 12.5 * rise_per_m + rr * 0).astype("float32")
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=96,
        height=96,
        count=1,
        dtype="float32",
        crs=32647,
        transform=from_origin(300000, 5100000, 12.5, 12.5),
        nodata=-9999,
    ) as ds:
        ds.write(values, 1)
        ds.update_tags(vertical_datum="unknown", source_role="received elevation support")
    return path


def _produce_dems(tmp_path, monkeypatch, *, records=None, profiles=None):
    ctx = _context(tmp_path)
    phase = module.Phase02RemoteSensing()
    records = records or [_record(9, "ASTER_DEM.tif"), _record(12, "ALOS_DEM.tif")]
    if profiles is not None:
        monkeypatch.setattr(
            module,
            "load_phase02_processing_contract",
            lambda: SimpleNamespace(dem_profiles=profiles),
        )

    def passthrough(ctx, rec, **kwargs):
        destination = kwargs["dest_dir"] / f"{rec.filename[:-4]}_Clip5km_v01.tif"
        destination.parent.mkdir(parents=True, exist_ok=True)
        source = _plane(tmp_path / "source" / rec.filename, 0.0 if rec.no == 9 else 1.0)
        shutil.copyfile(source, destination)
        return {"decision": "Pass", "output": destination.name}

    monkeypatch.setattr(phase, "_do_passthrough", passthrough)
    reprojected, derivatives = tmp_path / "clipped", tmp_path / "derivatives"
    derivatives.mkdir()
    for record in records:
        phase._do_dem_elev(ctx, record, None, reprojected, derivatives, 32647)
    return phase, ctx, reprojected, derivatives


def test_hydrology_selects_the_eligible_dem_profile_instead_of_first_input(tmp_path, monkeypatch):
    phase, _, reprojected, _ = _produce_dems(tmp_path, monkeypatch)
    source = phase._primary_clipped_dem(reprojected)
    assert source is not None and "ALOS" in source.name
    with rasterio.open(source) as ds:
        values = ds.read(1)
        assert values[40, 41] - values[40, 40] == 12.5


def test_lineament_consensus_never_combines_different_dem_surfaces_or_stale_files(
    tmp_path, monkeypatch
):
    phase, ctx, _, derivatives = _produce_dems(tmp_path, monkeypatch)
    _plane(derivatives / "Stale_Hillshade_Az000_v01.tif", 9)
    calls = []

    def extract(shades):
        calls.append(tuple(shades))
        return gpd.GeoDataFrame(geometry=[], crs=32647)  # ty: ignore[no-matching-overload]

    monkeypatch.setattr(lineaments, "extract_lineaments", extract)
    phase._do_lineaments(ctx, derivatives)
    assert len(calls) == 2
    for paths in calls:
        assert len(paths) == 4
        assert len({"ASTER" if "ASTER" in path.name else "ALOS" for path in paths}) == 1
        assert not any("Stale" in path.name for path in paths)
    for path in phase._outputs:
        if "SlopeDeg" in path.name:
            with rasterio.open(path) as ds:
                expected = 0.0 if "ASTER" in path.name else 45.0
                assert ds.read(1)[40, 40] == pytest.approx(expected, abs=0.01)


def test_hydrology_uses_the_selected_profile_parameters_and_records_its_source(
    tmp_path, monkeypatch
):
    contract = load_phase02_processing_contract()
    profiles = tuple(
        profile.model_copy(
            update={
                "contour_interval_m": 40.0,
                "stream_threshold_cells": 7,
                "minimum_basin_area_ha": 0.2,
            }
        )
        if profile.input_number == 12
        else profile
        for profile in contract.dem_profiles
    )
    phase, ctx, reprojected, _ = _produce_dems(tmp_path, monkeypatch, profiles=profiles)
    captured = []
    monkeypatch.setattr(hydrology, "find_whitebox", lambda: object())

    def build(source, _scratch, *, wbt, params):
        captured.append((source, params))
        return (
            gpd.GeoDataFrame(
                {"elev_m": [1040.0]},
                geometry=[LineString([(300040, 5099900), (300040, 5099800)])],
                crs=32647,
            ),  # ty: ignore[no-matching-overload]
            gpd.GeoDataFrame(geometry=[], crs=32647),  # ty: ignore[no-matching-overload]
            gpd.GeoDataFrame(geometry=[], crs=32647),  # ty: ignore[no-matching-overload]
        )

    monkeypatch.setattr(hydrology, "build_hydrology", build)
    phase._do_hydrology(ctx, reprojected, tmp_path)
    assert len(captured) == 1 and "ALOS" in captured[0][0].name
    params = captured[0][1]
    assert (params.contour_interval_m, params.stream_threshold_cells, params.min_basin_area_ha) == (
        40,
        7,
        0.2,
    )
    contours = gpd.read_file(phase._vector_outputs[0])
    assert contours["dem_source_no"].tolist() == [12]
    assert contours["dem_source_file"].tolist() == ["ALOS_DEM.tif"]
    assert contours["processing_profile_id"].tolist() == [profiles[0].profile_id]


def test_dem_profile_can_disable_raster_derivatives(tmp_path, monkeypatch):
    contract = load_phase02_processing_contract()
    profiles = tuple(
        profile.model_copy(update={"raster_derivatives": False})
        if profile.input_number == 9
        else profile
        for profile in contract.dem_profiles
    )
    phase, _, _, _ = _produce_dems(tmp_path, monkeypatch, profiles=profiles)
    assert not any("ASTER" in path.name for path in phase._outputs)
    assert any("ALOS" in path.name and "SlopeDeg" in path.name for path in phase._outputs)


def test_current_run_never_reuses_an_unregistered_dem_by_filename(tmp_path):
    phase = module.Phase02RemoteSensing()
    _plane(tmp_path / "Stale_DEM_Clip5km_v01.tif", 1)
    assert phase._primary_clipped_dem(tmp_path) is None


@pytest.mark.parametrize("number", [9, 12, 73])
def test_role_driven_rasters_do_not_inherit_another_areas_aster_identity(number):
    record = _record(number, "unrelated.tif", role="remote-sensing-composite")
    assert module._is_aster_primary_source(record) is False


def test_arbitrary_hdf_container_is_not_an_aster_sensor_identity():
    record = _record(91, "MODIS.hdf", role="remote-sensing-composite")
    record.file_type = "hdf"
    assert module._is_aster_primary_source(record) is False


def test_role_driven_kompsat_bundle_never_looks_up_legacy_input_numbers(tmp_path):
    phase = module.Phase02RemoteSensing()
    record = _record(120, "customPAN.tif", role="kompsat-band")
    ctx = _context(tmp_path, binding="primary_phase")
    ctx.records_for_phase = lambda _: [record]
    called = []

    def forbidden_lookup(number):
        called.append(number)
        raise AssertionError("unrelated legacy input was accessed")

    ctx.record_by_no = forbidden_lookup
    phase._do_kompsat_inventory(ctx, tmp_path)
    assert called == []
    assert "unresolved" in phase._kompsat_inventory_note


def test_each_dem_profile_supplies_its_own_clip_boundary(tmp_path, monkeypatch):
    phase = module.Phase02RemoteSensing()
    ctx = _context(tmp_path)
    profile = next(
        p for p in load_phase02_processing_contract().dem_profiles if p.input_number == 12
    )
    profile = profile.model_copy(update={"clip_buffer_m": 1300, "raster_derivatives": False})
    monkeypatch.setattr(
        module, "load_phase02_processing_contract", lambda: SimpleNamespace(dem_profiles=(profile,))
    )
    requested = []
    specific = gpd.GeoDataFrame(geometry=[box(300000, 5099000, 300500, 5100000)], crs=32647)  # ty: ignore[no-matching-overload]
    monkeypatch.setattr(
        phase, "_load_buffer_aoi", lambda ctx, distance: requested.append(distance) or specific
    )
    captured = []
    monkeypatch.setattr(
        phase,
        "_do_passthrough",
        lambda ctx, rec, **kwargs: captured.append(kwargs) or {"decision": "Skip"},
    )
    phase._do_dem_elev(ctx, _record(12, "elevation.tif"), None, tmp_path, tmp_path, 32647)
    assert requested == [1300]
    assert captured[0]["aoi"] is specific
    assert captured[0]["clip_label"] == "1300m"


def test_identically_named_dem_sources_keep_independent_outputs(tmp_path):
    phase = module.Phase02RemoteSensing()
    ctx = _context(tmp_path, binding="primary_phase")
    ctx.phase00_input_path = lambda record: (
        tmp_path / "00" / record.evidence_group / record.filename
    )
    records = [_record(17, "dem.tif"), _record(22, "dem.tif")]
    records[0].evidence_group, records[1].evidence_group = "raw", "delivered"
    for index, record in enumerate(records):
        _plane(ctx.phase00_input_path(record), float(index))
    aoi = gpd.GeoDataFrame(geometry=[box(300050, 5098900, 301100, 5099950)], crs=32647)  # ty: ignore[no-matching-overload]
    for record in records:
        phase._do_dem_elev(ctx, record, aoi, tmp_path / "clipped", tmp_path / "derived", 32647)
    slopes = [row for row in phase._terrain_rows if row["derivative"] == "slope"]
    assert len({row["output_filename"] for row in slopes}) == 2
    for row in slopes:
        with rasterio.open(tmp_path / "derived" / row["output_filename"]) as ds:
            assert ds.read(1)[40, 40] == pytest.approx(
                0 if row["dem_source_no"] == 17 else 45, abs=0.01
            )


def test_phase02_aster_uses_calibrated_band_availability_contract(tmp_path, monkeypatch):
    phase = module.Phase02RemoteSensing()
    ctx = _context(tmp_path, binding="primary_phase")
    ctx.run_id = "current"
    ctx.source_run_id_for = lambda _: "source"
    source = tmp_path / "00" / "terrain" / "ASTER.hdf"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"synthetic source identity")
    record = _record(90, source.name, role="aster-granule")
    record.file_type = "hdf"
    raster, metadata = tmp_path / "calibrated.tif", tmp_path / "processing.json"
    raster.write_bytes(b"sentinel")
    metadata.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(aster, "find_hdf4_gdalwarp", lambda: tmp_path / "gdalwarp.exe")
    monkeypatch.setattr(
        phase,
        "_write_aster_readiness",
        lambda *a, **k: SimpleNamespace(status=aster_readiness.AsterReadinessStatus.READY),
    )
    called = []

    def process(hdf, output, aoi, **kwargs):
        called.append(hdf)
        assert kwargs["target_epsg"] == 32647
        assert kwargs["source_run_id"] == "source"
        assert aoi.crs.to_epsg() == 32647
        return aster_support.AsterSupportResult(
            raster_outputs=(raster,),
            polygon_file=tmp_path / "support.gpkg",
            record_path=metadata,
            n_targets=0,
            stats_rows=(),
            metadata={
                "payloads": [],
                "scene": {
                    "calibration": {"1": {}},
                    "swir_available": False,
                    "data_gaps": ["SWIR unavailable"],
                    "statistics": [],
                },
            },
            cache_reused=False,
        )

    monkeypatch.setattr(aster_support, "process_support_scene", process)
    monkeypatch.setattr(
        aster, "extract_bands", lambda *a, **k: pytest.fail("raw-DN chain must not run")
    )
    aoi = gpd.GeoDataFrame(geometry=[box(300000, 5099000, 300500, 5100000)], crs=32647)  # ty: ignore[no-matching-overload]
    row = phase._do_aster(ctx, record, tmp_path / "02", aoi)
    assert called == [source]
    assert row["decision"] == "Pass"
    assert "SWIR unavailable" in str(row["note"])
    assert "11 bands" not in str(row["note"])
    assert phase._outputs == [raster]
    assert metadata in phase._aster_extras


@pytest.mark.parametrize(
    "calibration_name", ["ASTER_Processing.json", "calibration/band_scales.json"]
)
def test_phase02_publishes_owned_aster_calibration_records(tmp_path, monkeypatch, calibration_name):
    layout = RunLayout(tmp_path / "runs", generate_run_id())
    stage = layout.staging_phase("02")
    stage.mkdir(parents=True)
    source = tmp_path / "source.hdf"
    source.write_bytes(b"captured native ASTER fixture")
    aoi = gpd.GeoDataFrame(geometry=[box(300000, 5099000, 300500, 5100000)], crs=32647)  # ty: ignore[no-matching-overload]
    calibration = {"source_band": "1", "radiance_units": "W m-2 sr-1 um-1", "gain": 1.2345}

    def spectral_result(_source, output, _aoi, **_kwargs):
        calibration_path = output / calibration_name
        calibration_path.parent.mkdir(parents=True, exist_ok=True)
        calibration_path.write_text(json.dumps(calibration), encoding="utf-8")
        return [], aoi.copy(), {"statistics": []}

    monkeypatch.setattr(aster_spectral, "process_scene", spectral_result)
    monkeypatch.setattr(aster, "find_hdf4_gdalwarp", lambda: None)
    ctx = _context(tmp_path, binding="primary_phase")
    ctx.run_id = layout.run_id
    ctx.source_run_id_for = lambda _phase: "native-source-fixture"
    phase = module.Phase02RemoteSensing()
    produced = phase._run_aster_chain(ctx, source, stage / "ASTER", aoi)
    outputs = tuple(phase._outputs + phase._aster_extras)
    finalized, artifacts, _sealed = seal_and_finalize_phase(layout, "02", outputs)
    sealed_calibration = layout.sealed_phase("02") / "ASTER/Calibrated_Support" / calibration_name
    assert json.loads(sealed_calibration.read_text(encoding="utf-8")) == calibration
    assert sealed_calibration in finalized
    assert f"phases/02/ASTER/Calibrated_Support/{calibration_name}" in {p.path for p in artifacts}
    assert produced.record_path.name == "ASTER_Support_Processing.json"


def test_failed_aster_readiness_cannot_register_its_diagnostic_polygons(tmp_path):
    phase = module.Phase02RemoteSensing()
    diagnostic = tmp_path / "Survey_ASTER_High_Alteration_Support_Polygons_v01.gpkg"
    diagnostic.write_bytes(b"inspectable diagnostic")
    phase._aster_extras.append(diagnostic)
    phase._aster_processed = False
    result = PhaseResult("02")
    phase._declare_alteration_evidence(tmp_path, result)
    assert not result.evidence_products


def test_all_qualified_aster_acquisitions_retain_their_distinct_evidence_paths(tmp_path):
    phase = module.Phase02RemoteSensing()
    sources = []
    for number in (11, 12):
        source = (
            tmp_path / f"Input{number}" / "Survey_ASTER_High_Alteration_Support_Polygons_v01.gpkg"
        )
        source.parent.mkdir()
        source.write_bytes(b"qualified synthetic artifact")
        sources.append(source)
    phase._qualified_aster_polygons = sources
    result = PhaseResult("02")
    phase._declare_alteration_evidence(tmp_path, result)
    assert {product.relative_path for product in result.evidence_products} == {
        source.relative_to(tmp_path).as_posix() for source in sources
    }


def _run_routing_only(phase, ctx, record, tmp_path, monkeypatch, *, aoi=None):
    ctx.dry_run = False
    ctx.run_id = "route"
    ctx.source_run_id_for = lambda _: "source"
    ctx.step = lambda _: nullcontext()
    ctx.records_for_phase = lambda _: [record]
    ctx.config.phase02_geological_deliverables_root = None
    ctx.config.project = SimpleNamespace(name="Survey", project_code="Survey")
    monkeypatch.setattr(phase, "_load_buffer_aoi", lambda *a: aoi)
    monkeypatch.setattr(phase, "_write_method_notes", lambda *a: ())
    monkeypatch.setattr(phase, "_write_handover", lambda *a: None)
    monkeypatch.setattr(phase, "_write_geology_project", lambda *a: 0)
    monkeypatch.setattr(phase, "_do_kompsat_inventory", lambda *a: None)
    monkeypatch.setattr(phase, "_do_kompsat_processing", lambda *a: None)
    monkeypatch.setattr(phase, "_do_anomaly_stack", lambda *a: None)
    return phase.run(ctx)


def test_phase02_routes_registered_landsat_metadata_without_altering_its_native_grid(
    tmp_path, monkeypatch
):
    from tests.test_landsat import _scene

    phase = module.Phase02RemoteSensing()
    ctx = _context(tmp_path, binding="primary_phase")
    source, _ = _scene(tmp_path)
    ctx.phase00_input_path = lambda _: source
    record = _record(73, source.name, role="landsat-scene")
    record.file_type = "metadata"
    result = _run_routing_only(phase, ctx, record, tmp_path, monkeypatch)
    reflectance = [path for path in phase._outputs if "SR_B4" in path.name]
    assert len(reflectance) == 1
    with rasterio.open(reflectance[0]) as ds:
        assert ds.crs.to_epsg() == 32649
        assert ds.res == (30, 30)
        assert ds.read(1)[0, 0] == pytest.approx(0.3125725)
    manifests = [path for path in result.outputs if path.name == "Landsat_Scene.json"]
    assert manifests
    assert phase._rows[0]["decision"] == "Pass"
    assert "native" in str(phase._rows[0]["note"]).casefold()


def test_phase02_routes_registered_safe_for_a_role_driven_area(tmp_path, monkeypatch):
    from tests.test_sentinel import _safe_zip

    phase = module.Phase02RemoteSensing()
    ctx = _context(tmp_path, binding="primary_phase")
    source = _safe_zip(tmp_path)
    ctx.phase00_input_path = lambda _: source
    record = _record(73, source.name, role="sentinel-safe")
    record.file_type = "archive"
    aoi = gpd.GeoDataFrame(geometry=[box(300000, 5099880, 300120, 5100000)], crs=32647)  # ty: ignore[no-matching-overload]
    _run_routing_only(phase, ctx, record, tmp_path, monkeypatch, aoi=aoi)
    ndvi = [path for path in phase._outputs if "NDVI" in path.name]
    assert len(ndvi) == 1
    assert "Input73" in ndvi[0].name
    with rasterio.open(ndvi[0]) as ds:
        assert ds.crs.to_epsg() == 32647
        assert ds.read(1)[0, 0] == pytest.approx(0.5)
    assert phase._sentinel_safe_processed
    assert phase._rows[0]["no"] == 73
    assert "8c1134" not in phase._sentinel_safe_note


def test_registered_safe_failure_is_recorded_and_cannot_hide_behind_other_outputs(
    tmp_path, monkeypatch
):
    phase = module.Phase02RemoteSensing()
    ctx = _context(tmp_path, binding="primary_phase")
    record = _record(90, "missing.SAFE.zip", role="sentinel-safe")
    record.file_type = "archive"

    def missing(_):
        raise FileNotFoundError("declared scene missing")

    ctx.phase00_input_path = missing
    _run_routing_only(phase, ctx, record, tmp_path, monkeypatch)
    phase._reprojected = 1
    report = phase.qaqc(ctx)
    normalization = next(item for item in report.items if "Rasters normalized" in item.item)
    assert normalization.decision.value == "Fail"
    assert any(row["no"] == 90 and row["decision"] == "Fail" for row in phase._rows)


@pytest.mark.parametrize("paired", [True, False])
def test_spectral_candidates_use_only_their_own_source_quality_mask(tmp_path, monkeypatch, paired):
    from mining_pipeline.core.interpretation import anomaly_stack

    phase = module.Phase02RemoteSensing()
    ctx = _context(tmp_path, binding="primary_phase")
    received = tmp_path / "Received_Sentinel2_LithologyIndex.tif"
    unrelated_mask = tmp_path / "Unrelated_Sentinel2_UsablePixelMask.tif"
    own_source = tmp_path / "Input99_Sentinel2_LithologyIndex.tif"
    own_mask = tmp_path / "Input99_Sentinel2_UsablePixelMask.tif"
    phase._outputs.extend((received, unrelated_mask))
    if paired:
        phase._sentinel_usable_masks[own_source] = own_mask
    captured = []

    def candidates(source, **kwargs):
        captured.append((source, kwargs))
        return gpd.GeoDataFrame(geometry=[], crs=32647)  # ty: ignore[no-matching-overload]

    monkeypatch.setattr(anomaly_stack, "spectral_contrast_candidates", candidates)
    phase._do_anomaly_stack(ctx, tmp_path)
    assert captured[0][0] == (own_source if paired else received)
    assert captured[0][1]["usable_mask"] == (own_mask if paired else None)
    assert captured[0][1]["require_usable_support"] is True


def test_role_driven_dem_number_never_inherits_aster_profile(tmp_path):
    ctx = _context(tmp_path, binding="primary_phase")
    record = _record(9, "received.tif")
    profile = module._dem_processing_profile(ctx, record)
    assert profile.profile_id == "generic-dem-support-v1"
    assert profile.native_resolution_m is None
    assert profile.vertical_datum == "unknown"
    assert profile.vector_hydrology is True
    record.processing_profile_id = "aster-gdem-30m-support-v1"
    assert module._dem_processing_profile(ctx, record).vector_hydrology is False


def test_qgis_terrain_source_uses_registered_dem_identity_not_an_alos_filename(
    tmp_path, monkeypatch
):
    from mining_pipeline.products import qgis_project

    phase, ctx, clipped, _ = _produce_dems(
        tmp_path, monkeypatch, records=[_record(12, "received_height.tif")]
    )
    ctx.config.project = SimpleNamespace(name="Survey")
    captured = []
    monkeypatch.setattr(
        qgis_project, "write_layered_qgz", lambda path, **kwargs: captured.append(kwargs)
    )
    selected = phase._primary_clipped_dem(clipped)
    assert selected is not None
    phase._outputs.append(selected)
    phase._write_geology_project(ctx, tmp_path, PhaseResult("02"))
    terrain = captured[0]["terrain_layer_name"]
    assert terrain is not None and "received_height" in terrain
