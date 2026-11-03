"""Resume never rewrites a run that other records depend on, and repeats nothing it verified."""

from __future__ import annotations

import pytest

from mining_pipeline.phases.base import Phase, PhaseResult
from mining_pipeline.pipeline import ResumeError, run_pipeline
from tests.helpers.runs import LiteralSuccessor, passing_report, register_literal_phases


class InterruptedPhase(Phase):
    """Fails on the first attempt only, as an interrupted execution would."""

    id = "03"
    name = "Literal interrupted fixture"
    mode = "build"
    consumes_raw_archive = False
    attempts = 0

    def run(self, ctx):
        type(self).attempts += 1
        if type(self).attempts == 1:
            raise RuntimeError("synthetic interruption")
        output = ctx.phase_dir(self.id) / "completed.csv"
        output.write_text(f"attempt\n{type(self).attempts}\n", encoding="utf-8")
        return PhaseResult(self.id, outputs=[output])

    def qaqc(self, ctx):
        return passing_report(self, detail="Independent known output.")


def test_resume_is_refused_for_a_run_bound_by_another_run(raw_archive, monkeypatch):
    config, register, _raw = raw_archive
    register_literal_phases(monkeypatch, LiteralSuccessor())
    source = run_pipeline(config, register, only=["00"])
    run_pipeline(config, register, only=["01"], input_phase_runs={"00": source.run_id})
    manifest_path = config.runs_root / source.run_id / "run_manifest.json"
    recorded = manifest_path.read_bytes()

    with pytest.raises(ResumeError, match="start a new run"):
        run_pipeline(config, register, only=["00"], run_id=source.run_id, resume=True)

    assert manifest_path.read_bytes() == recorded


def test_resume_completes_an_interrupted_phase(raw_archive, monkeypatch):
    config, register, _raw = raw_archive
    register_literal_phases(monkeypatch, LiteralSuccessor(), InterruptedPhase())
    source = run_pipeline(config, register, only=["00", "01"])
    InterruptedPhase.attempts = 0
    inputs = {"00": source.run_id, "01": source.run_id}
    interrupted = run_pipeline(config, register, only=["03"], input_phase_runs=inputs)
    assert interrupted.phases[0].status == "error"

    resumed = run_pipeline(
        config,
        register,
        only=["03"],
        input_phase_runs=inputs,
        run_id=interrupted.run_id,
        resume=True,
    )

    assert not resumed.error, resumed.error
    assert resumed.phases[0].status == "ok"
    assert InterruptedPhase.attempts == 2
