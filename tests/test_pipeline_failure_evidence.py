"""A failed operation leaves a coherent, inspectable record and no seal."""

import json

import pytest

from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.engine.storage.run_storage import validate_v3_phase_outcome_record
from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation, write_literal_output


def _run_with_failure(project, monkeypatch, failure):
    import mining_pipeline.pipeline as pipeline

    config, register, work = project

    def run(operation, ctx):
        if failure == "run_error":
            raise RuntimeError("literal operation execution failure")
        return write_literal_output(operation, ctx)

    def qaqc(operation, _ctx):
        report = QAQCReport(operation.id, operation.name)
        report.add(
            "Literal output acceptance",
            "The declared output must be accepted before sealing.",
            decision=Decision.FAIL if failure == "qaqc_rejected" else Decision.PASS,
        )
        return report

    spec = literal_operation(monkeypatch, work, run, qaqc=qaqc)
    original_seal = pipeline.seal_and_finalize_phase

    def seal(layout, phase_id, *args, **kwargs):
        if failure == "seal_error":
            raise RuntimeError("literal artifact sealing failure")
        return original_seal(layout, phase_id, *args, **kwargs)

    monkeypatch.setattr(pipeline, "seal_and_finalize_phase", seal)
    result = pipeline.run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)
    stored = json.loads((config.runs_root / result.run_id / "run_manifest.json").read_text())
    assert stored == result.as_dict()
    return config, result, stored


@pytest.mark.parametrize("failure", ["run_error", "seal_error", "qaqc_rejected"])
def test_a_failed_operation_records_a_coherent_failure(project, monkeypatch, failure):
    config, result, stored = _run_with_failure(project, monkeypatch, failure)
    phase_id = result.selected_phases[0]
    assert result.stopped_at == phase_id and result.error
    for phase in stored["phases"]:
        validate_v3_phase_outcome_record(phase)
    failed = stored["phases"][-1]
    assert failed["status"] == "error"
    assert failed["execution_status"] == "failed"
    assert failed["evidence_status"] == "invalid"
    assert failed["advance_allowed"] is False
    assert failed["gate"]["status"] == "blocked"
    assert failed["gate"]["overridden"] is False
    assert failed["gate"]["provisional"] is False
    assert not failed["outputs"] and not failed["output_artifacts"] and not failed["sealed_files"]
    assert not (config.runs_root / result.run_id / "phases" / phase_id).exists()
    if failure == "seal_error":
        assert failed["qaqc_passed"] is True
        assert (config.runs_root / result.run_id / "staging" / phase_id / "literal.csv").is_file()
