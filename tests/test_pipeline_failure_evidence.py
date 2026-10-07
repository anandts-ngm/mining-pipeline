"""Execution failures preserve coherent authority for completed predecessor phases."""

import json

import pytest

from mining_pipeline.core.gates import GateDecision, GateStatus
from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.engine.storage.run_storage import (
    RunStorageError,
    resolve_source_phase,
    validate_v3_phase_outcome_record,
)
from mining_pipeline.phases.base import Phase, PhaseResult


def _run_with_failure(raw_archive, monkeypatch, failure):
    import mining_pipeline.pipeline as pipeline

    config, register, _raw = raw_archive

    class LaterPhase(Phase):
        id = "02"
        name = "Literal later-phase execution"
        mode = "build"
        consumes_raw_archive = False

        def run(self, ctx):
            if failure == "run_error":
                raise RuntimeError("literal phase execution failure")
            if failure == "run_not_implemented":
                raise NotImplementedError("literal phase implementation unavailable")
            output = ctx.phase_dir(self.id) / "literal.csv"
            output.write_text("measurement,unit\n42,m\n", encoding="utf-8")
            return PhaseResult(self.id, outputs=[output])

        def qaqc(self, ctx):
            del ctx
            report = new_report(self.id, self.name)
            report.add(
                "Literal output acceptance",
                "The declared output must be accepted before sealing.",
                decision=Decision.FAIL if failure == "qaqc_rejected" else Decision.PASS,
            )
            return report

        def gate(self, qaqc, ctx):
            del qaqc, ctx
            # A plugin's optimistic gate cannot override the runner's own failed QA/QC.
            return GateDecision(self.id, GateStatus.GO, "Literal pre-seal GO", provisional=True)

    original_registry = pipeline.build_registry

    def registry(phase_ids):
        phases = original_registry([phase_id for phase_id in phase_ids if phase_id != "02"])
        return [*phases, LaterPhase()]

    monkeypatch.setattr(pipeline, "build_registry", registry)
    original_seal = pipeline.seal_and_finalize_phase

    def seal(layout, phase_id, *args, **kwargs):
        if phase_id == "02" and failure == "seal_error":
            raise RuntimeError("literal artifact sealing failure")
        if phase_id == "02" and failure == "seal_not_implemented":
            raise NotImplementedError("literal sealing implementation unavailable")
        return original_seal(layout, phase_id, *args, **kwargs)

    monkeypatch.setattr(pipeline, "seal_and_finalize_phase", seal)
    original_promotion = pipeline._promote_phase_compatibility

    def promote(layout, phase_id, *args, **kwargs):
        if phase_id == "02" and failure.startswith("post_seal"):
            if failure == "post_seal_not_implemented":
                raise NotImplementedError("literal post-seal compatibility unavailable")
            raise RuntimeError("literal post-seal bookkeeping failure")
        return original_promotion(layout, phase_id, *args, **kwargs)

    monkeypatch.setattr(pipeline, "_promote_phase_compatibility", promote)
    result = pipeline.run_pipeline(config, register, only=["00", "01", "02"], dry_run=False)
    stored = json.loads((config.runs_root / result.run_id / "run_manifest.json").read_text())
    assert stored == result.as_dict()
    return config, result, stored


@pytest.mark.parametrize(
    "failure",
    ["run_error", "run_not_implemented", "seal_error", "seal_not_implemented", "qaqc_rejected"],
)
def test_failed_phase_keeps_completed_predecessors_resolvable(raw_archive, monkeypatch, failure):
    config, result, stored = _run_with_failure(raw_archive, monkeypatch, failure)
    resolved = resolve_source_phase(config.runs_root, "01", result.run_id, require_advance=True)
    assert resolved.binding.phase_id == "01"
    assert resolved.binding.source_run_id == result.run_id
    assert resolved.output_artifacts and resolved.sealed_files
    assert result.stopped_at == "02" and result.error
    for phase in stored["phases"]:
        validate_v3_phase_outcome_record(phase)
    failed = stored["phases"][-1]
    assert failed["execution_status"] == "failed"
    assert failed["evidence_status"] == "invalid"
    assert failed["advance_allowed"] is False
    assert failed["gate"]["status"] == "blocked"
    assert failed["gate"]["overridden"] is False
    assert failed["gate"]["provisional"] is False
    assert not failed["outputs"] and not failed["output_artifacts"] and not failed["sealed_files"]
    assert not (config.runs_root / result.run_id / "phases" / "02").exists()
    if failure.startswith("seal"):
        assert failed["qaqc_passed"] is True
        assert (config.runs_root / result.run_id / "staging" / "02" / "literal.csv").is_file()
    with pytest.raises(RunStorageError, match="Phase 02 did not complete successfully"):
        resolve_source_phase(config.runs_root, "02", result.run_id, require_advance=False)


@pytest.mark.parametrize("failure", ["post_seal_error", "post_seal_not_implemented"])
def test_post_seal_problem_is_a_warning_and_preserves_evidence_authority(
    raw_archive, monkeypatch, failure
):
    config, result, stored = _run_with_failure(raw_archive, monkeypatch, failure)
    assert result.error == "" and result.stopped_at == ""
    assert any("02" in warning and "post-seal" in warning for warning in result.warnings)
    for phase in stored["phases"]:
        validate_v3_phase_outcome_record(phase)
    completed = stored["phases"][-1]
    assert completed["status"] == "ok" and completed["execution_status"] == "complete"
    assert completed["evidence_status"] == "complete" and completed["advance_allowed"] is True
    assert completed["error"] == ""
    assert completed["gate"]["status"] == "go"
    assert completed["outputs"] and completed["output_artifacts"] and completed["sealed_files"]
    for phase_id in ("01", "02"):
        resolved = resolve_source_phase(
            config.runs_root, phase_id, result.run_id, require_advance=True
        )
        assert resolved.binding.phase_id == phase_id
        assert resolved.binding.source_run_id == result.run_id
    assert not (config.runs_root / result.run_id / "staging" / "02").exists()
