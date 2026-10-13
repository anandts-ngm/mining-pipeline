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
        _invocation(work, "drilling.calculate", {}, cfg, register)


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


def test_geology_reuse_reads_only_a_verified_copy_of_the_previous_run(project, monkeypatch):
    from mining_pipeline.engine.workflows import drill_targeting

    cfg, register, work = project
    previous = work / "previous-targeting"
    geology = previous / "02_geology"
    geology.mkdir(parents=True)
    ensemble = geology / "Geology_Ensemble.bin"
    ensemble.write_bytes(b"frozen geological ensemble")
    (geology / "Delivery_Manifest.json").write_text(
        json.dumps({"files": [{"path": ensemble.name, "sha256": sha256_file(ensemble)}]})
    )
    (previous / "Targeting_Run.json").write_text("{}")
    native = work / "design.json"
    native.write_text("{}")
    before = {path: path.read_bytes() for path in previous.rglob("*") if path.is_file()}

    def execute(spec, output, *, reuse, seed):
        assert reuse == ("geology",) and seed == 7
        copied = output / "02_geology" / ensemble.name
        assert copied != ensemble and copied.read_bytes() == b"frozen geological ensemble"
        assert not (output / "Targeting_Run.json").exists()
        (output / "Targeting_Run.json").write_text(json.dumps({"designs": 1}))
        return {"designs": 1}

    monkeypatch.setattr(drill_targeting, "execute", execute)
    monkeypatch.setattr(drill_targeting, "source_paths", lambda spec, base: [])
    operation = _invocation(
        work,
        "drilling.calculate",
        {
            "source_spec": native.name,
            "inputs": {"previous": str(previous)},
            "parameters": {"seed": 7},
        },
        cfg,
        register,
    )
    assert ensemble in {item.path for item in operation.input_candidates()}
    result = operation.run(_context(cfg, register, operation))
    assert result.facts["copied_input_files"] == 1
    assert {path: path.read_bytes() for path in previous.rglob("*") if path.is_file()} == before
    ensemble.write_bytes(b"externally changed ensemble")
    second = _context(cfg, register, operation)
    second.run_id = "checksum-failure"
    with pytest.raises(ValueError, match="checksum mismatch"):
        operation.run(second)


def test_design_facts_preserve_qualified_rows_and_explicit_omissions(project, monkeypatch):
    from mining_pipeline.engine.workflows import drill_targeting

    cfg, register, work = project
    native = work / "design.json"
    native.write_text("{}")
    columns = {
        "drill_hole_id": [f"TEST-{index:03}" for index in range(205)],
        "planned_depth_m": [100.0] * 205,
        "decision_use": ["diagnostic_only"] * 205,
    }

    def execute(spec, output, **parameters):
        (output / "06_designs").mkdir(parents=True)
        (output / "05_targets").mkdir()
        pd.DataFrame(columns).to_csv(output / "06_designs" / "Drill_Programme.csv", index=False)
        pd.DataFrame(
            {
                "region_id": ["R01"],
                "kind": ["model_prediction"],
                "uncertainty_basis": ["persistence over realisations"],
            }
        ).to_csv(output / "05_targets" / "Target_Regions.csv", index=False)
        (output / "Targeting_Run.json").write_text(
            json.dumps({"qualification": "Proposed holes; model support is diagnostic only."})
        )
        return {"designs": columns["drill_hole_id"]}

    monkeypatch.setattr(drill_targeting, "execute", execute)
    operation = _invocation(
        work, "drilling.calculate", {"source_spec": "design.json"}, cfg, register
    )
    result = operation.run(_context(cfg, register, operation))
    artifacts = {
        row["path"].rsplit("/", 1)[-1]: row for row in result.facts["result"]["qualified_artifacts"]
    }
    collars = artifacts["Drill_Programme.csv"]["data"]
    assert collars["total_rows"] == 205 and collars["omitted_rows"] == 5
    assert len(collars["rows"]) == 200
    assert collars["rows"][0]["decision_use"] == "diagnostic_only"
    assert artifacts["Target_Regions.csv"]["data"]["rows"][0]["kind"] == "model_prediction"
    output = _context(cfg, register, operation).phase_dir(operation.id) / "scientific"
    assert (output / "Operation_Native_Spec.json").read_bytes() == native.read_bytes()
    recorded = json.loads((output / "Operation_Spec.json").read_text())
    assert recorded["spec_sha256"] == sha256_file(operation.spec_path)
    assert recorded["native_source"]["sha256"] == sha256_file(native)
