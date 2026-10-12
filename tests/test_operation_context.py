"""Standalone workflows bind the same configured scientific context as numbered phases."""

import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.config import InputRecord, TargetReportsConfig
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.paths import logical_path
from mining_pipeline.engine.input_snapshot import InputHashCache, build_input_snapshot
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.engine.workflows.operations import resolve_operation
from mining_pipeline.phases.base import RunContext
from mining_pipeline.products import magnetic_maps


def _operation(work, identifier, document, cfg, register):
    work.mkdir(parents=True, exist_ok=True)
    invocation = work / "operation.json"
    invocation.write_text(json.dumps(document), encoding="utf8")
    operation = resolve_operation(identifier, invocation)
    operation.bind_context(cfg, register)
    return operation


def _snapshot(operation, work):
    with InputHashCache(work / "hashes.sqlite") as cache:
        return build_input_snapshot(operation.id, operation.input_candidates(), cache=cache)


def _native_bundles(root, epsg):
    root.mkdir()
    terrain = root / "terrain.tif"
    with rasterio.open(
        terrain,
        "w",
        driver="GTiff",
        width=2,
        height=2,
        count=1,
        dtype="float32",
        crs=epsg,
        transform=from_origin(314000, 5096000, 10, 10),
    ) as raster:
        raster.write(np.ones((1, 2, 2), dtype="float32"))
        crs = raster.crs
        assert crs is not None
        wkt = crs.to_wkt()
    terrain.with_suffix(".tfw").write_text("10\n0\n0\n-10\n314005\n5095995\n")
    terrain.with_suffix(".prj").write_text(wkt)
    boundary = root / "licence.shp"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"source_id": ["surveyed-boundary"]},
        geometry=[box(314000, 5095980, 314020, 5096000)],
        crs=epsg,
    ).to_file(boundary)
    return terrain, boundary


def _airborne_source(root):
    source = root / "survey.csv"
    pd.DataFrame(
        {
            "Counter": np.arange(4),
            "Date": "2026/09/27",
            "Time": ["08:00:00.0", "08:00:00.1", "08:00:00.2", "08:00:00.3"],
            "Latitude": 49.2,
            "Longitude": 113.5,
            "Mag": [58000.1, 58000.2, 58000.3, 58000.4],
            "MagValid": [1, 0, 1, 1],
            "Altitude": 1100.0,
            "LocationSource": "G",
        }
    ).to_csv(source, index=False)
    return source


def test_reciprocal_native_sidecars_preserve_source_roles_and_snapshot_closure(project):
    cfg, register, work = project
    root = work / "native"
    terrain, boundary = _native_bundles(root, cfg.target_epsg)
    _airborne_source(root)
    original = {path: path.read_bytes() for path in root.iterdir()}
    operation = _operation(
        work,
        "magnetics.process",
        {"inputs": {"source_roots": [str(root)], "boundary": str(boundary), "dem": str(terrain)}},
        cfg,
        register,
    )
    candidates = operation.input_candidates()
    assert {item.path for item in candidates} == {operation.spec_path, *original}
    for source in original:
        assert any(item.path == source and item.source_key == "source_roots" for item in candidates)
    assert any(item.path == boundary and item.source_key == "boundary" for item in candidates)
    assert any(item.path == terrain and item.source_key == "dem" for item in candidates)
    assert not any("component component" in item.source_key for item in candidates)
    snapshot = _snapshot(operation, work)
    entries = {logical_path(Path(item.resolved_path or ".")): item for item in snapshot.entries}
    assert {"boundary", "source_roots"} <= set(entries[boundary].source_keys)
    assert {"dem", "source_roots"} <= set(entries[terrain].source_keys)
    assert "boundary component" in entries[boundary.with_suffix(".prj")].source_keys
    assert "dem component" in entries[terrain.with_suffix(".tfw")].source_keys
    assert all(entries[path].sha256 == sha256_file(path) for path in original)
    assert {path: path.read_bytes() for path in original} == original
    terrain.with_suffix(".tfw").write_bytes(original[terrain.with_suffix(".tfw")] + b"\n")
    assert _snapshot(operation, work).snapshot_sha256 != snapshot.snapshot_sha256


def test_public_normalization_runs_with_reciprocal_bundles_in_native_directory(project):
    cfg, _register, work = project
    root = work / "airborne-with-support"
    _native_bundles(root, cfg.target_epsg)
    _airborne_source(root)
    original = {path: sha256_file(path) for path in root.iterdir()}
    invocation = work / "normalization.json"
    invocation.write_text(json.dumps({"inputs": {"source_roots": [str(root)]}}))
    result = CliRunner().invoke(
        app,
        [
            "run",
            "--config",
            str(work / "config/areas/buduunkhad.json"),
            "--workflow",
            "magnetics.normalize",
            "--spec",
            str(invocation),
            "--run-id",
            "reciprocal-native-inputs",
        ],
    )
    assert result.exit_code == 0, result.output
    layout = RunLayout(cfg.runs_root, "reciprocal-native-inputs")
    manifest = load_run_manifest(layout)
    assert not manifest.error
    assert manifest.phases[0].status == "ok"
    entries = {
        logical_path(Path(item.resolved_path or ".")): item
        for snapshot in manifest.input_snapshots
        for item in snapshot.entries
    }
    assert all(entries[path].sha256 == digest for path, digest in original.items())
    assert {path: sha256_file(path) for path in original} == original
    normalized = json.loads(
        (layout.sealed_phase("11") / "scientific/Normalized_Magnetics.json").read_text()
    )
    assert normalized["sources"][0]["new_rows"] == 4


@pytest.mark.parametrize("identifier", ["magnetics.process", "magnetics.followup"])
def test_registered_magnetic_context_is_consumed_and_content_bound(
    project, monkeypatch, identifier
):
    cfg, _register, work = project
    raw = work / "raw-context"
    raw.mkdir()
    geology = raw / "geology.gpkg"
    expected = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"utga_code": ["D2"]},
        geometry=[box(314000, 5096000, 314100, 5096100)],
        crs=cfg.target_epsg,
    )
    expected.to_file(geology, layer="units", driver="GPKG")
    record = InputRecord(
        no=1,
        filename=geology.name,
        relative_path=geology.name,
        evidence_group="geology",
        file_type="vector",
        primary_phase="02",
    )
    cfg = cfg.model_copy(update={"paths": cfg.paths.model_copy(update={"raw_archive": raw})})
    boundary = work / "boundary.gpkg"
    expected.to_file(boundary, layer="licence", driver="GPKG")
    campaign = work / "campaign"
    campaign.mkdir()
    (campaign / "source.json").write_text("{}")
    seen = []
    resolver = magnetic_maps.resolve_atlas_context_for_config

    def resolve(config, records):
        context = resolver(config, records)
        seen.append(context)
        return context

    def consume(*args, **kwargs):
        context = kwargs["atlas_context" if identifier.endswith("process") else "context"]
        frame = magnetic_maps.geology_frame(context)
        assert frame is not None and frame.utga_code.tolist() == ["D2"]
        output = kwargs.get("output_dir") or args[0]
        output.mkdir(parents=True, exist_ok=True)
        (output / "Geological_Model.json").write_text('{"unit":"D2"}')
        if identifier.endswith("followup"):

            class Proposal:
                def summary(self):
                    return {"geological_units": 1}

            return Proposal(), ()
        return {"geological_units": 1}

    monkeypatch.setattr(magnetic_maps, "resolve_atlas_context_for_config", resolve)
    module = (
        "mining_pipeline.engine.workflows.magnetics.process_campaign"
        if identifier.endswith("process")
        else "mining_pipeline.engine.workflows.magnetic_followup.run_followup"
    )
    monkeypatch.setattr(module, consume)
    operation = _operation(
        work / "requests",
        identifier,
        {"inputs": {"campaign": str(campaign), "boundary": str(boundary), "dem": None}}
        if identifier.endswith("followup")
        else {"inputs": {"source_roots": [], "boundary": str(boundary), "dem": None}},
        cfg,
        [record],
    )
    snapshot = _snapshot(operation, work)
    entry = next(
        item
        for item in snapshot.entries
        if logical_path(Path(item.resolved_path or ".")) == geology
    )
    assert entry.sha256 == sha256_file(geology)
    ctx = RunContext(cfg, [record], "context-test", run_isolated=True, active_phase_id=operation.id)
    operation.run(ctx)
    assert len(seen) >= 2
    assert seen[-1] is not seen[-2]
    assert (ctx.phase_dir(operation.id) / "scientific" / "Geological_Model.json").is_file()
    expected.utga_code = ["P1"]
    expected.to_file(geology, layer="units", driver="GPKG")
    assert _snapshot(operation, work).snapshot_sha256 != snapshot.snapshot_sha256


@pytest.mark.parametrize("explicit", [False, True])
def test_target_facts_configured_campaigns_keep_project_root_semantics(
    project, monkeypatch, explicit
):
    cfg, register, work = project
    declared = TargetReportsConfig(
        areas=[("area", "Area")], block_area={}, own_campaigns={"area": Path("owned")}
    )
    cfg = cfg.model_copy(update={"target_reports": declared})
    request_dir = work / "requests"
    request_dir.mkdir()
    owned = (request_dir if explicit else cfg.project_root or cfg.output_root) / "owned"
    owned.mkdir(parents=True)
    payload = owned / "Native_Bodies.json"
    payload.write_text('{"source":"own campaign"}')
    campaign, geometry = work / "campaign", work / "geometry.json"
    campaign.mkdir()
    geometry.write_text("{}")

    def consume(_geometry, _campaign, output, *, facts, **kwargs):
        assert facts.own_campaigns == {"area": owned.resolve()}
        output.mkdir(parents=True)
        result = output / "Target_Facts.json"
        result.write_text('{"attributed_campaigns":1}')
        return result

    monkeypatch.setattr(
        "mining_pipeline.engine.workflows.target_reports.write_target_facts", consume
    )
    inputs = {"campaign": str(campaign), "geometry_document": str(geometry)}
    if explicit:
        inputs["own_campaigns"] = {"area": "owned"}
    operation = _operation(
        request_dir, "interpretation.target-facts", {"inputs": inputs}, cfg, register
    )
    assert payload in {candidate.path for candidate in operation.input_candidates()}
    operation.run(
        RunContext(cfg, register, "facts-context", run_isolated=True, active_phase_id="10")
    )


@pytest.mark.parametrize(
    ("identifier", "key", "configured"),
    [
        ("interpretation.evidence-stack", "soil", "soil_geochemistry_source"),
        ("interpretation.drilling-3d", "halos", "historical_geochemistry_source"),
    ],
)
def test_configured_scientific_support_is_snapshotted_with_explicit_null_exclusion(
    project, identifier, key, configured
):
    cfg, register, work = project
    source = work / "configured.csv"
    source.write_text("easting,northing,value\n314000,5096000,2.5\n")
    cfg = cfg.model_copy(update={"paths": cfg.paths.model_copy(update={configured: source})})
    operation = _operation(work, identifier, {"inputs": {"campaign": "campaign"}}, cfg, register)
    assert operation.path(key) == source
    assert source in {candidate.path for candidate in operation.input_candidates()}
    excluded = _operation(
        work, identifier, {"inputs": {"campaign": "campaign", key: None}}, cfg, register
    )
    assert excluded.path(key, optional=True) is None
    assert source not in {candidate.path for candidate in excluded.input_candidates()}


@pytest.mark.parametrize("override", [None, 12.5])
def test_followup_retains_configured_sources_and_mesh_resolution_default(
    project, monkeypatch, override
):
    cfg, register, work = project
    roots = work / "observations"
    roots.mkdir()
    observations = roots / "survey.csv"
    observations.write_text("original observations")
    cfg = cfg.model_copy(
        update={"paths": cfg.paths.model_copy(update={"phase11_magnetic_source": roots})}
    )
    campaign = work / "campaign"
    inversion = campaign / "inversion" / "block"
    inversion.mkdir(parents=True)
    (inversion / "B01_Inversion_Metadata_v01.json").write_text('{"base_cell_m":40.0}')
    boundary = work / "boundary.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(314000, 5096000, 314100, 5096100)], crs=cfg.target_epsg
    ).to_file(boundary, layer="licence", driver="GPKG")
    settings = {} if override is None else {"surface_tolerance_m": override}

    def consume(_campaign, *, settings, source_root, **kwargs):
        assert source_root == (roots,)
        assert settings.surface_tolerance_m == (40.0 if override is None else override)

        class Proposal:
            def summary(self):
                return {"surface_tolerance_m": settings.surface_tolerance_m}

        return Proposal(), ()

    monkeypatch.setattr("mining_pipeline.engine.workflows.magnetic_followup.run_followup", consume)
    operation = _operation(
        work,
        "magnetics.followup",
        {
            "inputs": {"campaign": str(campaign), "boundary": str(boundary), "dem": None},
            "parameters": {"settings": settings},
        },
        cfg,
        register,
    )
    assert observations in {candidate.path for candidate in operation.input_candidates()}
    operation.run(
        RunContext(cfg, register, "followup-default", run_isolated=True, active_phase_id="11")
    )


def test_native_magnetic_converter_tool_is_content_bound(project, monkeypatch):
    cfg, register, work = project
    roots = work / "native"
    roots.mkdir()
    (roots / "flight.magdata").write_bytes(b"native sensor file")
    converter = work / "MagArrowConverter.exe"
    converter.write_bytes(b"converter version 1")
    boundary = work / "boundary.gpkg"
    boundary.write_bytes(b"declared boundary")
    monkeypatch.setenv("MINING_PIPELINE_MAGARROW_CONVERTER", str(converter))
    operation = _operation(
        work,
        "magnetics.diagnostic",
        {"inputs": {"source_roots": [str(roots)], "boundary": str(boundary), "dem": None}},
        cfg,
        register,
    )
    snapshot = _snapshot(operation, work)
    assert converter in {candidate.path for candidate in operation.input_candidates()}
    assert operation.path("converter") == converter
    converter.write_bytes(b"converter version 2")
    assert _snapshot(operation, work).snapshot_sha256 != snapshot.snapshot_sha256


def test_airborne_normalization_is_independent_and_delivers_portable_canonical_tables(project):
    from mining_pipeline.core.datasets.normalized_data import load_dataset

    cfg, register, work = project
    roots = work / "airborne"
    roots.mkdir()
    source = roots / "survey.csv"
    values = pd.DataFrame(
        {
            "Counter": np.arange(4),
            "Date": "2026/09/27",
            "Time": ["08:00:00.0", "08:00:00.1", "08:00:00.2", "08:00:00.3"],
            "Latitude": 49.2,
            "Longitude": 113.5,
            "Mag": [58000.1, 58000.2, 58000.3, 58000.4],
            "MagValid": [1, 0, 1, 1],
            "Altitude": 1100.0,
            "LocationSource": "G",
        }
    )
    values.to_csv(source, index=False)
    original = source.read_bytes()
    operation = _operation(
        work, "magnetics.normalize", {"inputs": {"source_roots": [str(roots)]}}, cfg, register
    )
    assert {candidate.path for candidate in operation.input_candidates()} == {
        operation.spec_path,
        source,
    }
    ctx = RunContext(
        cfg, register, "airborne-normalize", run_isolated=True, active_phase_id=operation.id
    )
    result = operation.run(ctx)
    output = ctx.phase_dir(operation.id) / "scientific"
    manifest = json.loads((output / "Normalized_Magnetics.json").read_text())
    assert manifest["sources"][0]["new_rows"] == 4
    artifact = output / manifest["sources"][0]["artifact"]
    assert artifact.is_relative_to(output)
    payload = load_dataset(artifact.parent, family="magnetic_observations")
    frame = payload.frame("observations")
    np.testing.assert_array_equal(frame.mag_nt, values.Mag)
    np.testing.assert_array_equal(frame.mag_valid, values.MagValid)
    assert frame.source_record.tolist() == [":0", ":1", ":2", ":3"]
    assert payload.metadata["units"]["mag_nt"] == "nT"
    assert payload.metadata["vertical_reference"] == "unspecified"
    assert artifact in result.outputs and artifact.parent / "dataset.json" in result.outputs
    assert source.read_bytes() == original
