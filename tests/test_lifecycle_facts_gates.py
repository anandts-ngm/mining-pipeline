"""Run records stay readable, whatever the facts hold and wherever bookkeeping fails."""

from __future__ import annotations

import logging

from mining_pipeline.engine.run_context import PhaseResult
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.pipeline import run_pipeline
from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation


def _measurement(operation, ctx):
    """Records one measurement that was attempted but has no value."""

    output = ctx.phase_dir(operation.id) / "measurement.csv"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("quantity,unit\n,m\n", encoding="utf-8")
    return PhaseResult(
        operation.id,
        outputs=[output],
        facts={"depth_m": float("nan"), "spread_m": [1.5, float("inf")], "count": 1},
    )


def test_non_finite_facts_are_recorded_as_null_and_the_run_stays_readable(project, monkeypatch):
    config, register, work = project
    spec = literal_operation(monkeypatch, work, _measurement)

    manifest = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)

    assert not manifest.error, manifest.error
    reloaded = load_run_manifest(RunLayout(config.runs_root, manifest.run_id))
    facts = reloaded.phases[0].facts
    assert facts["depth_m"] is None
    assert facts["spread_m"] == [1.5, None]
    assert facts["count"] == 1


def test_failure_after_sealing_keeps_the_seal_and_a_readable_record(project, monkeypatch):
    def measured_with_a_message(operation, ctx):
        result = _measurement(operation, ctx)
        result.messages.append("measurement sealed")
        return result

    def fail_on_the_sealed_message(message, *args, **kwargs):  # noqa: ARG001
        if args[-1:] == ("measurement sealed",):
            raise RuntimeError("synthetic failure while recording the sealed run")

    config, register, work = project
    spec = literal_operation(monkeypatch, work, measured_with_a_message)
    monkeypatch.setattr(logging.getLogger("mining_pipeline"), "info", fail_on_the_sealed_message)

    manifest = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)

    reloaded = load_run_manifest(RunLayout(config.runs_root, manifest.run_id))
    assert reloaded.phases[0].status == "ok"
    assert reloaded.phases[0].sealed_files
    phase = reloaded.phases[0].phase_id
    assert (config.runs_root / manifest.run_id / "phases" / phase / "measurement.csv").is_file()
    assert any("post-seal bookkeeping failed" in warning for warning in reloaded.warnings)
