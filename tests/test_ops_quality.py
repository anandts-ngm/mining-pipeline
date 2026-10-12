"""Operation QA counts only what the operation wrote and keeps domain qualifications."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.engine.workflows.operations import resolve_operation
from mining_pipeline.phases.base import RunContext


def _campaign(work):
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
    return source, dem


def _inversions(cfg, register, work, source, dem):
    path = work / "operation.json"
    path.write_text(json.dumps({"inputs": {"campaign": str(source), "dem": str(dem)}}))
    operation = resolve_operation("magnetics.inversions", path)
    operation.bind_context(cfg, register)
    return operation


def _context(cfg, register, operation, run_id="quality"):
    return RunContext(cfg, register, run_id, run_isolated=True, active_phase_id=operation.id)


def _decisions(report):
    return {item.item: item for item in report.items}


def test_copied_campaign_alone_does_not_pass_as_operation_output(project, monkeypatch):
    from mining_pipeline.engine.workflows import magnetic_refresh

    cfg, register, work = project
    source, dem = _campaign(work)
    monkeypatch.setattr(magnetic_refresh, "refresh", lambda campaign, **_kwargs: {"scopes": 0})
    operation = _inversions(cfg, register, work, source, dem)
    ctx = _context(cfg, register, operation)
    result = operation.run(ctx)

    report = operation.qaqc(ctx)
    completed = _decisions(report)["Scientific operation completed"]
    assert completed.decision is Decision.FAIL
    assert "2 copied input file(s) excluded" in completed.note
    assert result.facts["written_outputs"] == 0
    assert result.facts["copied_input_files"] == 2


def test_operation_writes_pass_and_domain_qualifications_stay_pending(project, monkeypatch):
    from mining_pipeline.engine.workflows import magnetic_refresh

    cfg, register, work = project
    source, dem = _campaign(work)

    def refresh(campaign, **_kwargs):
        (campaign / "refreshed.json").write_text("{}")
        return {
            "status": "PROVISIONAL_NON_SCORING",
            "fit_status": {"L1": {"dc": "FIT_TARGET_REACHED", "ip": "MISFIT_ABOVE_TARGET"}},
            "bodies": [{"target_id": "B01-01", "decision_use": "diagnostic_only"}],
        }

    monkeypatch.setattr(magnetic_refresh, "refresh", refresh)
    operation = _inversions(cfg, register, work, source, dem)
    ctx = _context(cfg, register, operation)
    result = operation.run(ctx)

    decisions = _decisions(operation.qaqc(ctx))
    assert decisions["Scientific operation completed"].decision is Decision.PASS
    assert result.facts["written_outputs"] == 1
    qualification = decisions["Domain result qualification"]
    assert qualification.decision is Decision.PENDING
    assert "PROVISIONAL_NON_SCORING" in qualification.note
    assert "MISFIT_ABOVE_TARGET" in qualification.note
    assert "FIT_TARGET_REACHED" not in qualification.note
    assert "diagnostic_only" in qualification.note


@pytest.mark.parametrize(
    ("pattern", "expected"), [("*.tif", Decision.PASS), ("*.qgz", Decision.FAIL)]
)
def test_required_operation_outputs_must_be_written_by_the_operation(
    project, monkeypatch, pattern, expected
):
    from mining_pipeline.products import ortho_previews

    cfg, register, work = project

    def write_package(sources, output, **_kwargs):
        output.mkdir(parents=True)
        (output / "preview.tif").write_bytes(b"preview")
        return [str(output / "preview.tif")]

    monkeypatch.setattr(ortho_previews, "write_package", write_package)
    path = work / "operation.json"
    path.write_text(json.dumps({"inputs": {"sources": {}}}))
    operation = resolve_operation("terrain.previews", path)
    operation.bind_context(cfg, register)
    operation.operation = replace(operation.operation, required_outputs=(pattern,))
    ctx = _context(cfg, register, operation)
    operation.run(ctx)

    assert _decisions(operation.qaqc(ctx))[f"Required operation output: {pattern}"].decision is (
        expected
    )
