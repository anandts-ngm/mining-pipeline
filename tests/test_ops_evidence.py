"""Evidence registration runs as sealed operations with an explicit, attributed actor."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Polygon
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.datasets.evidence import EvidenceRole, EvidenceSourceKind
from mining_pipeline.core.datasets.paths import logical_path
from mining_pipeline.core.datasets.run_artifacts import RunOutputArtifact, sha256_file
from mining_pipeline.engine.storage.evidence_manifest import EvidenceAuthorityResolver
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.engine.workflows.operations import resolve_operation


def _run(work, workflow, document, run_id):
    spec = work / f"{run_id}.json"
    spec.write_text(json.dumps(document), encoding="utf8")
    return CliRunner().invoke(
        app,
        [
            "run",
            "--config",
            str(work / "config/areas/buduunkhad.json"),
            "--workflow",
            workflow,
            "--spec",
            str(spec),
            "--run-id",
            run_id,
        ],
    )


def _resolver(cfg):
    return EvidenceAuthorityResolver(
        runs_root=cfg.runs_root, evidence_root=cfg.evidence_root, target_epsg=cfg.target_epsg
    )


def _registration(**overrides):
    parameters = {
        "layer": "faults",
        "role": "structure",
        "phases": ["03"],
        "modes": ["support-evidence"],
        "target_layer": "faults_structures_line",
        "actor": "Automated validation (no human review)",
        "reason": "Register the digitised fault layer for Phase 03 support.",
        "limitations": ["Digitised from a 1:50,000 sheet; positions carry map-scale error."],
    }
    parameters.update(overrides)
    return parameters


def test_local_layer_registration_is_a_sealed_operation_with_attributed_actor(project):
    cfg, _register, work = project
    source = work / "manual.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"geometry": [LineString([(314000, 5096000), (314100, 5096100)])]},
        crs=f"EPSG:{cfg.target_epsg}",
    ).to_file(source, layer="faults", driver="GPKG")
    before = source.read_bytes()

    result = _run(
        work,
        "evidence.import-local-layer",
        {"inputs": {"source": str(source)}, "parameters": _registration()},
        "local-evidence",
    )

    assert result.exit_code == 0, result.output
    manifest = load_run_manifest(RunLayout(cfg.runs_root, "local-evidence"))
    phase = manifest.phases[0]
    assert phase.status == "ok" and phase.evidence_status == "complete"
    facts = cast(dict, phase.facts["result"])
    selected = _resolver(cfg).resolve_selected([facts["manifest_id"]])
    assert selected[0].record.source_kind is EvidenceSourceKind.LOCAL_INTAKE
    assert selected[0].record.evidence_role is EvidenceRole.STRUCTURE
    assert facts["intake_id"] == selected[0].record.source_run_id
    assert facts["registered_by"] == "Automated validation (no human review)"
    assert facts["evidence_ids"] == [selected[0].record.evidence_id]
    assert selected[0].artifact.read_bytes() == before == source.read_bytes()
    sealed = RunLayout(cfg.runs_root, "local-evidence").sealed_phase(phase.phase_id)
    recorded = json.loads((sealed / "scientific/Evidence_Registration.json").read_text())
    assert recorded["manifest_id"] == facts["manifest_id"]
    catalog = (cfg.evidence_root / "evidence_catalog.jsonl").read_text(encoding="utf-8")
    assert "Automated validation (no human review)" in catalog


@pytest.mark.parametrize("missing", ["actor", "reason"])
def test_registration_requires_actor_and_reason_without_default_identity(project, missing):
    cfg, register, work = project
    parameters = _registration()
    parameters.pop(missing)
    spec = work / "registration.json"
    spec.write_text(
        json.dumps({"inputs": {"source": "manual.gpkg"}, "parameters": parameters}),
        encoding="utf8",
    )
    with pytest.raises(ValueError, match=missing):
        resolve_operation("evidence.import-local-layer", spec)
    assert not (cfg.evidence_root / "evidence_catalog.jsonl").exists()


def _sealed_source_run(cfg):
    run_directory = cfg.runs_root / "source-run"
    phase_directory = run_directory / "phases" / "03"
    phase_directory.mkdir(parents=True)
    artifact = phase_directory / "support.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"class": ["unit"], "geometry": [Polygon([(0, 0), (10, 0), (10, 10), (0, 0)])]},
        crs=f"EPSG:{cfg.target_epsg}",
    ).to_file(artifact, layer="support_polygon", driver="GPKG")
    seal = RunOutputArtifact(
        path="phases/03/support.gpkg",
        sha256=sha256_file(artifact),
        size_bytes=artifact.stat().st_size,
    ).model_dump(mode="json")
    now = datetime(2026, 7, 23, tzinfo=UTC).isoformat()
    (run_directory / "run_manifest.json").write_text(
        json.dumps(
            {
                "manifest_format_version": "2.1.0",
                "run_layout_version": "run-isolated-v1",
                "run_id": "source-run",
                "started_at": now,
                "finished_at": now,
                "dry_run": False,
                "override": False,
                "selected_phases": ["03"],
                "stopped_at": "03",
                "error": "",
                "warnings": [],
                "execution_identity": {},
                "evidence_manifests": [],
                "phases": [
                    {
                        "phase_id": "03",
                        "name": "synthetic source",
                        "mode": "orchestrate",
                        "status": "ok",
                        "outputs": [seal["path"]],
                        "output_artifacts": [seal],
                        "sealed_files": [seal],
                        "qaqc_passed": True,
                        "qaqc_pending": False,
                        "pending_human_review_or_qaqc_count": 0,
                        "gate": {
                            "status": "blocked",
                            "reason": "scientific handoff remains pending",
                            "overridden": False,
                            "provisional": False,
                        },
                        "error": "",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return artifact


def test_run_layer_registration_binds_the_exact_sealed_artifact(project):
    cfg, _register, work = project
    artifact = _sealed_source_run(cfg)
    result = _run(
        work,
        "evidence.register-run-layer",
        {
            "parameters": _registration(
                source_run="source-run",
                artifact_path="phases/03/support.gpkg",
                layer="support_polygon",
                role="geology",
                target_layer="geology_units_50k_polygon",
            )
        },
        "run-layer-evidence",
    )

    assert result.exit_code == 0, result.output
    manifest = load_run_manifest(RunLayout(cfg.runs_root, "run-layer-evidence"))
    facts = cast(dict, manifest.phases[0].facts["result"])
    selected = _resolver(cfg).resolve_selected([facts["manifest_id"]])
    assert selected[0].record.source_kind is EvidenceSourceKind.PIPELINE_RUN
    assert selected[0].artifact == artifact.resolve()
    entries = {
        logical_path(Path(entry.resolved_path or ".")): entry.sha256
        for snapshot in manifest.input_snapshots
        for entry in snapshot.entries
    }
    assert entries[logical_path(artifact)] == sha256_file(artifact)
