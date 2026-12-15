"""A run's results carry the qualifications of every run they rest on, recorded beside its own
local completion, and gate nothing unless the invocation asks for dispositions (REP-10)."""

from __future__ import annotations

import json

import pytest

from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.engine.run_context import PhaseResult
from mining_pipeline.engine.workflows.qualifications import disposition_item
from mining_pipeline.pipeline import run_pipeline
from tests.helpers.runs import (
    LITERAL_WORKFLOW,
    literal_operation,
    passing_report,
    write_literal_output_with_bindings,
)


def _provisional(phase, _ctx):
    report = QAQCReport(phase.id, phase.name)
    report.add("Literal fixture", "Known output.", decision=Decision.PASS)
    report.add("Survey acceptance", "Accepted by the field.", note="awaiting the field log")
    return report


def _diagnostic(operation, ctx):
    output = ctx.phase_dir(operation.id) / "scientific" / "result.csv"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("value\n1\n", encoding="utf-8")
    return PhaseResult(
        operation.id,
        outputs=[output],
        facts={
            "sealed_run_inputs": operation.sealed_run_inputs,
            "result": {"model": {"decision_use": "diagnostic_only"}},
        },
    )


def _run(monkeypatch, cfg, register, work, run_id, *, inputs=None, qaqc=None, run=None, **extra):
    # Every operation records the runs it binds in its facts, which is how a reader of it finds
    # them in turn.
    run = run or write_literal_output_with_bindings
    spec = literal_operation(monkeypatch, work, run, qaqc=qaqc, inputs=inputs, name=run_id)
    if extra:
        spec.write_text(
            json.dumps({**json.loads(spec.read_text("utf-8")), **extra}), encoding="utf-8"
        )
    manifest = run_pipeline(cfg, register, workflow=LITERAL_WORKFLOW, spec=spec, run_id=run_id)
    return manifest.as_dict()


def _inherited(manifest):
    (phase,) = manifest["phases"]
    return phase["facts"]["inherited_qualifications"]


def test_a_provisional_parent_stays_visible_to_every_reader_down_the_line(project, monkeypatch):
    cfg, register, work = project
    parent = _run(monkeypatch, cfg, register, work, "parent", qaqc=_provisional)
    assert parent["phases"][0]["gate"]["provisional"]

    child = _run(monkeypatch, cfg, register, work, "child", inputs={"terrain_run": "parent"})
    grandchild = _run(
        monkeypatch,
        cfg,
        register,
        work,
        "grandchild",
        inputs={"satellite_run": "child"},
        run=_diagnostic,
    )
    # A file of the parent's sealed phase named by its path alone counts as reading it.
    (sealed,) = (cfg.runs_root / "parent" / "phases").glob("*/literal.csv")
    by_path = _run(monkeypatch, cfg, register, work, "by-path", inputs={"boundary": str(sealed)})

    # Each reader is locally complete and passes its own gate; the parent's limit rides along.
    for reader in (child, grandchild, by_path):
        assert reader["phases"][0]["status"] == "ok"
    (direct,) = _inherited(child)
    assert direct["run_id"] == "parent" and direct["via"] == []
    assert direct["evidence_status"] == "data_gap" and direct["gate"]["provisional"]
    assert direct["pending"] == [{"item": "Survey acceptance", "note": "awaiting the field log"}]
    (through,) = _inherited(grandchild)
    assert through["run_id"] == "parent" and through["via"] == ["child"]
    assert [item["run_id"] for item in _inherited(by_path)] == ["parent"]
    # A diagnostic-only result is listed for whoever reads it, not relabelled eligible.
    reader = _run(monkeypatch, cfg, register, work, "reader", inputs={"geology_run": "grandchild"})
    listed = {item["run_id"]: item for item in _inherited(reader)}
    assert listed["grandchild"]["domain"] == ["model.decision_use = diagnostic_only"]
    assert listed["parent"]["via"] == ["grandchild", "child"]


def test_a_complete_parent_passes_nothing_on(project, monkeypatch):
    cfg, register, work = project
    _run(monkeypatch, cfg, register, work, "parent", qaqc=lambda phase, _ctx: passing_report(phase))
    child = _run(monkeypatch, cfg, register, work, "child", inputs={"terrain_run": "parent"})
    assert _inherited(child) == []


def test_a_parent_whose_record_is_gone_is_listed_not_dropped(project, monkeypatch):
    cfg, register, work = project
    _run(monkeypatch, cfg, register, work, "parent", qaqc=_provisional)
    _run(monkeypatch, cfg, register, work, "child", inputs={"terrain_run": "parent"})
    (cfg.runs_root / "parent" / "run_manifest.json").rename(cfg.runs_root / "parent" / "gone")

    reader = _run(monkeypatch, cfg, register, work, "reader", inputs={"terrain_run": "child"})

    (missing,) = _inherited(reader)
    assert missing["run_id"] == "parent" and "cannot be read" in missing["unread"]


def test_dispositions_are_asked_for_only_by_an_invocation_that_gives_them(project, monkeypatch):
    cfg, register, work = project
    _run(monkeypatch, cfg, register, work, "parent", qaqc=_provisional)
    (key,) = {"parent/" + path.name for path in (cfg.runs_root / "parent" / "phases").iterdir()}

    refused = _run(
        monkeypatch,
        cfg,
        register,
        work,
        "undisposed",
        inputs={"terrain_run": "parent"},
        inherited_dispositions={},
    )
    accepted = _run(
        monkeypatch,
        cfg,
        register,
        work,
        "disposed",
        inputs={"terrain_run": "parent"},
        inherited_dispositions={key: "accepted for this comparison by the owner"},
    )

    assert "Inherited qualification dispositions" in refused["error"]
    assert accepted["phases"][0]["status"] == "ok" and not accepted["error"]


@pytest.mark.parametrize(
    ("dispositions", "decision"),
    [({"a/02": "kept as a comparison"}, Decision.PASS), ({}, Decision.FAIL)],
)
def test_a_disposition_check_names_what_lacks_one_and_what_names_none(dispositions, decision):
    inherited = [{"run_id": "a", "phase_id": "02"}]
    assert disposition_item(inherited, dispositions).decision is decision
    stale = disposition_item(inherited, {**dispositions, "b/02": "x", "a/02": "y"})
    assert stale.decision is Decision.FAIL and "b/02 names no inherited" in stale.note
