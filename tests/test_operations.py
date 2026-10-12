"""Standalone scientific operations share sealed inputs and phase execution semantics."""

import json
from importlib import import_module

import numpy as np
import pandas as pd
import pytest
import rasterio
from pydantic import ValidationError
from rasterio.enums import ColorInterp
from rasterio.transform import from_origin

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.engine.phase_registry import SCIENTIFIC_OPERATIONS, phase_spec
from mining_pipeline.engine.workflows.operations import resolve_operation
from mining_pipeline.phases.base import RunContext
from mining_pipeline.products.scene_assets import write_scene_document
from tests.helpers.rasters import write_raster as _write_test_raster


def _invocation(work, identifier, document, cfg, register):
    path = work / "operation.json"
    path.write_text(json.dumps(document), encoding="utf8")
    operation = resolve_operation(identifier, path)
    operation.bind_context(cfg, register)
    return operation


def _context(cfg, register, operation, *, dry_run=False):
    return RunContext(
        cfg,
        register,
        run_id="operation-test",
        dry_run=dry_run,
        run_isolated=True,
        active_phase_id=operation.id,
    )


@pytest.mark.parametrize("specification", SCIENTIFIC_OPERATIONS, ids=lambda item: item.id)
def test_registered_scientific_entrypoints_exist(specification):
    assert phase_spec(specification.phase_id).implementation == "automated"
    assert len(specification.input_keys) == len(set(specification.input_keys))
    module = import_module("mining_pipeline." + specification.module)
    assert callable(getattr(module, specification.function))


def test_operation_invocation_rejects_ignored_inputs_and_fields(project):
    cfg, register, work = project
    with pytest.raises(ValidationError, match="Extra inputs"):
        _invocation(work, "terrain.previews", {"render": True}, cfg, register)
    with pytest.raises(ValueError, match="unknown inputs"):
        _invocation(work, "terrain.previews", {"inputs": {"source": "wrong"}}, cfg, register)
    with pytest.raises(ValueError, match="unknown scientific workflow"):
        _invocation(work, "magnetics.retired-report", {}, cfg, register)
    with pytest.raises(ValueError, match="requires source_spec"):
        _invocation(work, "drilling.plan", {}, cfg, register)
    with pytest.raises(ValueError, match="requires an explicit inputs.previous_delivery"):
        _invocation(work, "drilling.plan", {"parameters": {"reuse_search": True}}, cfg, register)


def test_real_preview_operation_preserves_pixels_and_records_resolved_spec(project):
    cfg, register, work = project
    source = work / "camera" / "overview.tif"
    source.parent.mkdir()
    data = np.full((4, 24, 24), 255, dtype="uint8")
    data[:3, 12:] = 0
    data[3, :6, :6] = 0
    _write_test_raster(
        source,
        width=24,
        height=24,
        count=4,
        dtype="uint8",
        crs=f"EPSG:{cfg.target_epsg}",
        transform=from_origin(314000, 5096000, 0.5, 0.5),
        photometric="RGB",
        alpha="YES",
        values=data,
        colorinterp=(
            ColorInterp.red,
            ColorInterp.green,
            ColorInterp.blue,
            ColorInterp.alpha,
        ),
    )
    original = sha256_file(source)
    operation = _invocation(
        work,
        "terrain.previews",
        {
            "inputs": {"sources": {"L": "camera/overview.tif"}},
            "parameters": {"compress": "DEFLATE"},
        },
        cfg,
        register,
    )
    assert {item.path for item in operation.input_candidates()} == {operation.spec_path, source}
    assert operation.required_predecessors == operation.optional_predecessors == frozenset()
    ctx = _context(cfg, register, operation)
    result = operation.run(ctx)
    assert operation.qaqc(ctx).passed
    output = ctx.phase_dir(operation.id) / "scientific"
    product = next(output.glob("*.tif"))
    with rasterio.open(source) as original_raster, rasterio.open(product) as delivered:
        np.testing.assert_array_equal(original_raster.read(), delivered.read())
        np.testing.assert_array_equal(original_raster.dataset_mask(), delivered.dataset_mask())
        assert original_raster.transform == delivered.transform
        assert original_raster.crs == delivered.crs
    assert sha256_file(source) == original
    recorded = json.loads((output / "Operation_Spec.json").read_text())
    assert recorded["resolved_inputs"]["sources"] == {"L": str(source)}
    assert recorded["parameters"] == {"compress": "DEFLATE"}
    assert (output / "Operation_Invocation.json").read_bytes() == operation.spec_path.read_bytes()
    assert recorded["spec_sha256"] == sha256_file(operation.spec_path)
    assert set(result.outputs) == {path for path in output.rglob("*") if path.is_file()}
    assert result.facts["result"]["sources"] == ["L"]


def test_dry_operation_creates_no_scientific_outputs(project):
    cfg, register, work = project
    operation = _invocation(work, "terrain.previews", {}, cfg, register)
    ctx = _context(cfg, register, operation, dry_run=True)
    assert operation.run(ctx).status == "dry-run"
    assert not ctx.phase_dir(operation.id).exists()
    assert operation.qaqc(ctx).items[0].decision is Decision.NA


def test_native_ip_path_resolution_and_cached_evidence_closure(project):
    cfg, register, work = project
    native_dir = work / "native"
    native_dir.mkdir()
    boundary, terrain = native_dir / "boundary.gpkg", work / "dem.tif"
    boundary.write_bytes(b"declared vector input")
    terrain.write_bytes(b"declared terrain input")
    cached = work / "previous" / "evidence" / "Static_Evidence.json"
    cached.parent.mkdir(parents=True)
    original = work / "source.hdf"
    original.write_bytes(b"ASTER original")
    payload = cached.parent / "derived.tif"
    payload.write_bytes(b"cached scientific raster")
    cached.write_text(
        json.dumps(
            {
                "sources": [{"path": str(original), "sha256": sha256_file(original)}],
                "files": [{"path": "evidence/derived.tif", "sha256": sha256_file(payload)}],
            }
        )
    )
    native = native_dir / "plan.json"
    native.write_text(
        json.dumps(
            {
                "boundary": {"path": "boundary.gpkg"},
                "terrain": "{work}/dem.tif",
                "planning_evidence": {"reuse_static_evidence": str(cached)},
            }
        )
    )
    operation = _invocation(
        work,
        "ip.plan",
        {
            "source_spec": "native/plan.json",
            "inputs": {"work_root": "."},
        },
        cfg,
        register,
    )
    assert {item.path for item in operation.input_candidates()} == {
        operation.spec_path,
        native,
        boundary,
        terrain,
        cached,
        original,
        payload,
    }


def test_scene_snapshots_include_external_native_and_verified_display_assets(project):
    cfg, register, work = project
    native = work / "outside" / "source.vtu"
    native.parent.mkdir()
    native.write_bytes(b"authoritative model source")
    canonical = native.parent / "dataset.json"
    canonical.write_text("{}")
    scene = {
        "epsg": cfg.target_epsg,
        "origin": [314000, 5096000, 110],
        "bounds": {
            "emin": 314000,
            "emax": 314010,
            "nmin": 5096000,
            "nmax": 5096010,
            "zmin": 100,
            "zmax": 120,
        },
        "bodies": [
            {
                **encode_display_surface(
                    np.array(
                        [[314000, 5096000, 100], [314001, 5096000, 101], [314000, 5096001, 100]]
                    ),
                    [[0, 1, 2]],
                ),
                "quantity": "susceptibility",
                "unit": "SI",
                "authoritative_vtu": {"path": str(native), "sha256": sha256_file(native)},
                "dataset_manifest": str(canonical),
            }
        ],
        "surfaces": [
            {
                "name": "preview",
                "extent": [314000, 5096000, 314010, 5096010],
                "image": "data:image/png;base64,aGVsbG8=",
            }
        ],
    }
    scene_path = write_scene_document(
        work / "scene" / "source.html", scene, asset_threshold_bytes=0
    )
    assets = list((scene_path.parent / "Scene_Assets").glob("*.js"))
    operation = _invocation(
        work,
        "drilling.log-scene",
        {
            "inputs": {"scene_path": str(scene_path)},
        },
        cfg,
        register,
    )
    assert {item.path for item in operation.input_candidates()} == {
        operation.spec_path,
        scene_path,
        native,
        canonical,
        *assets,
    }
    assets[0].write_bytes(assets[0].read_bytes() + b"tampered")
    with pytest.raises(ValueError, match="hash"):
        operation.input_candidates()


def test_inversion_refresh_writes_only_verified_campaign_copy(project, monkeypatch):
    from mining_pipeline.engine.workflows import magnetic_refresh

    cfg, register, work = project
    source = work / "sealed-campaign"
    source.mkdir()
    manifest = source / "Test_Magnetic_Campaign_Manifest_v01.json"
    manifest.write_text(json.dumps({"source_roots": []}))
    values = source / "scientific-values.bin"
    values.write_bytes(b"frozen observations")
    (source / "Delivery_Manifest.json").write_text(
        json.dumps(
            {
                "files": [
                    {"path": values.name, "sha256": sha256_file(values)},
                    {"path": manifest.name, "sha256": sha256_file(manifest)},
                ]
            }
        )
    )
    dem = work / "dem.tif"
    dem.write_bytes(b"terrain")
    before = {path.name: path.read_bytes() for path in source.iterdir()}

    def refresh(campaign, *, previous, dem, maximum_observations):
        assert campaign != source and not campaign.is_relative_to(source)
        assert (campaign / values.name).read_bytes() == b"frozen observations"
        assert previous is None and maximum_observations == 371
        assert dem.is_file()
        (campaign / "refreshed.txt").write_text("qualified fit retained")
        return {"reused_scopes": 1, "fit_status": "FIT_TARGET_REACHED"}

    monkeypatch.setattr(magnetic_refresh, "refresh", refresh)
    operation = _invocation(
        work,
        "magnetics.inversions",
        {
            "inputs": {"campaign": str(source), "dem": str(dem)},
            "parameters": {"maximum_observations": 371},
        },
        cfg,
        register,
    )
    assert values in {item.path for item in operation.input_candidates()}
    result = operation.run(_context(cfg, register, operation))
    assert result.facts["result"]["reused_scopes"] == 1
    assert {path.name: path.read_bytes() for path in source.iterdir()} == before
    values.write_bytes(b"externally changed observations")
    second = _context(cfg, register, operation)
    second.run_id = "checksum-failure"
    with pytest.raises(ValueError, match="checksum mismatch"):
        operation.run(second)


def test_design_facts_preserve_qualified_rows_and_explicit_omissions(project, monkeypatch):
    from mining_pipeline.engine.workflows import drill_programme

    cfg, register, work = project
    native = work / "design.json"
    native.write_text("{}")
    columns = {
        "drill_hole_id": [f"TEST-{index:03}" for index in range(205)],
        "planned_depth_m": [100.0] * 205,
        "decision_use": ["diagnostic_only"] * 205,
    }

    def execute(spec, output, **parameters):
        output.mkdir(parents=True)
        pd.DataFrame(columns).to_csv(output / "Drill_Collars.csv", index=False)
        pd.DataFrame(
            {
                "from_m": [20.0],
                "to_m": [30.0],
                "kind": ["model_prediction"],
                "uncertainty_basis": ["bracketed threshold"],
                "unit": ["SI"],
            }
        ).to_csv(
            output / "Model_Prognosis.csv",
            index=False,
        )
        (output / "Drill_Programme.json").write_text(
            json.dumps(
                {
                    "qualification": "Proposed holes; model support is diagnostic only.",
                }
            )
        )
        return pd.DataFrame(columns)

    monkeypatch.setattr(drill_programme, "execute", execute)
    operation = _invocation(work, "drilling.plan", {"source_spec": "design.json"}, cfg, register)
    result = operation.run(_context(cfg, register, operation))
    artifacts = {
        row["path"].rsplit("/", 1)[-1]: row for row in result.facts["result"]["qualified_artifacts"]
    }
    collars = artifacts["Drill_Collars.csv"]["data"]
    assert collars["total_rows"] == 205 and collars["omitted_rows"] == 5
    assert len(collars["rows"]) == 200
    assert collars["rows"][0]["decision_use"] == "diagnostic_only"
    assert artifacts["Model_Prognosis.csv"]["data"]["rows"][0]["kind"] == "model_prediction"
    output = _context(cfg, register, operation).phase_dir(operation.id) / "scientific"
    assert (output / "Operation_Native_Spec.json").read_bytes() == native.read_bytes()
    recorded = json.loads((output / "Operation_Spec.json").read_text())
    assert recorded["spec_sha256"] == sha256_file(operation.spec_path)
    assert recorded["native_source"]["sha256"] == sha256_file(native)
