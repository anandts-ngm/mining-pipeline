"""Operation QA counts only what the operation wrote and keeps domain qualifications."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.engine.run_context import RunContext
from mining_pipeline.engine.workflows.operations import resolve_operation
from tests.helpers.terrain_operation import terrain_operation


def _previous_run(work):
    geology = work / "previous-targeting" / "02_geology"
    geology.mkdir(parents=True)
    ensemble = geology / "Geology_Ensemble.bin"
    ensemble.write_bytes(b"frozen geological ensemble")
    contacts = geology / "Logged_Contacts.csv"
    contacts.write_text("hole_id,depth_m\nH1,12.5\n")
    (geology / "Delivery_Manifest.json").write_text(
        json.dumps(
            {
                "files": [
                    {"path": ensemble.name, "sha256": sha256_file(ensemble)},
                    {"path": contacts.name, "sha256": sha256_file(contacts)},
                ]
            }
        )
    )
    return geology.parent


def _calculation(cfg, register, work, previous, monkeypatch, execute):
    from mining_pipeline.engine.workflows import drill_calculation

    monkeypatch.setattr(drill_calculation, "execute", execute)
    (work / "design.json").write_text("{}")
    path = work / "operation.json"
    # A run of the trenches stage alone copies every stage folder of the earlier run as input.
    path.write_text(
        json.dumps(
            {
                "source_spec": "design.json",
                "inputs": {"previous": str(previous)},
                "parameters": {"stages": ["trenches"]},
            }
        )
    )
    operation = resolve_operation("drilling.calculate", path)
    operation.bind_context(cfg, register)
    return operation


def _context(cfg, register, operation, run_id="quality"):
    return RunContext(cfg, register, run_id)


def _decisions(report):
    return {item.item: item for item in report.items}


def test_copied_input_delivery_alone_does_not_pass_as_operation_output(project, monkeypatch):
    cfg, register, work = project
    previous = _previous_run(work)
    operation = _calculation(
        cfg, register, work, previous, monkeypatch, lambda spec, output, **_kwargs: {}
    )
    ctx = _context(cfg, register, operation)
    result = operation.run(ctx)

    report = operation.qaqc(ctx)
    completed = _decisions(report)["Scientific operation completed"]
    assert completed.decision is Decision.FAIL
    assert "2 copied input file(s) excluded" in completed.note
    assert result.facts["written_outputs"] == 0
    assert result.facts["copied_input_files"] == 2


def test_operation_writes_pass_and_domain_qualifications_stay_pending(project, monkeypatch):
    cfg, register, work = project
    previous = _previous_run(work)

    def execute(spec, output, **_kwargs):
        (output / "calculated.json").write_text("{}")
        return {
            "status": "PROVISIONAL_NON_SCORING",
            "fit_status": {"L1": {"dc": "FIT_TARGET_REACHED", "ip": "MISFIT_ABOVE_TARGET"}},
            "bodies": [{"target_id": "B01-01", "decision_use": "diagnostic_only"}],
        }

    operation = _calculation(cfg, register, work, previous, monkeypatch, execute)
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
    ("pattern", "expected"), [("*.tif", Decision.PASS), ("*.gpkg", Decision.FAIL)]
)
def test_required_operation_outputs_must_be_written_by_the_operation(
    project, monkeypatch, pattern, expected
):
    from mining_pipeline.core.terrain import processing

    cfg, register, work = project

    def process(_spec, output, **_kwargs):
        output.mkdir(parents=True, exist_ok=True)
        (output / "elevation.tif").write_bytes(b"elevation")
        return {"products": [], "sources": [], "comparisons": [], "limitations": []}

    monkeypatch.setattr(processing, "process", process)
    path = terrain_operation(work, cfg.target_epsg)
    operation = resolve_operation("terrain.process", path)
    operation.bind_context(cfg, register)
    operation.operation = replace(operation.operation, required_outputs=(pattern,))
    ctx = _context(cfg, register, operation)
    operation.run(ctx)

    assert _decisions(operation.qaqc(ctx))[f"Required operation output: {pattern}"].decision is (
        expected
    )
