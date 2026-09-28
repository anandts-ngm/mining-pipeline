"""Pipeline runner: selection, dry-run tree build, gates, manifest."""

from __future__ import annotations

import json
import shutil
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.paths import PHASE_DIRS, phase_dir
from mining_pipeline.core.gates import GateDecision, GateStatus, evaluate_gate
from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.pipeline import (
    MissingRawDataError,
    build_registry,
    run_pipeline,
    select_phases,
    validate_raw_inputs,
)


def test_later_phase_requires_exact_predecessor_run_binding(raw_archive):
    config, register, _raw = raw_archive

    with pytest.raises(RuntimeError, match=r"predecessor-run selectors.*missing=\['00'\]"):
        run_pipeline(config, register, only=["01"], dry_run=False)


def test_predecessor_rejects_forged_execution_policy_binding(raw_archive):
    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00"], dry_run=False)
    path = config.runs_root / source.run_id / "run_manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["execution_policy"]["policy_sha256"] = "f" * 64
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="execution-policy binding is unauthorized"):
        run_pipeline(
            config,
            register,
            only=["01"],
            dry_run=False,
            input_phase_runs={"00": source.run_id},
        )


def test_predecessor_rejects_forged_execution_environment(raw_archive):
    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00"], dry_run=False)
    path = config.runs_root / source.run_id / "run_manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["execution_environment"]["package:rasterio"] = "forged"
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="execution-environment identity is inconsistent"):
        run_pipeline(
            config,
            register,
            only=["01"],
            dry_run=False,
            input_phase_runs={"00": source.run_id},
        )


def test_predecessor_rejects_forged_phase_input_identity(raw_archive):
    from mining_pipeline.engine.storage.run_storage import resolve_source_phase

    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00"], dry_run=False)
    path = config.runs_root / source.run_id / "run_manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["execution_identity"]["phase_inputs_sha256"] = "f" * 64
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="phase-input identity is inconsistent"):
        resolve_source_phase(
            config.runs_root,
            "00",
            source.run_id,
            require_advance=True,
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("execution_status", "failed"),
        ("evidence_status", "complete"),
        ("advance_allowed", False),
        ("ingest_failures", [{"source": "broken.xlsx"}]),
    ],
)
def test_predecessor_rejects_incoherent_v3_phase_state(raw_archive, field, value):
    from mining_pipeline.engine.storage.run_storage import resolve_source_phase

    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00"], dry_run=False)
    path = config.runs_root / source.run_id / "run_manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["phases"][0][field] = value
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="v3 phase state is inconsistent"):
        resolve_source_phase(
            config.runs_root,
            "00",
            source.run_id,
            require_advance=True,
        )


def test_resume_rejects_incoherent_v3_phase_state(raw_archive):
    from mining_pipeline.pipeline import ResumeError

    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00"], dry_run=False)
    path = config.runs_root / source.run_id / "run_manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["phases"][0]["advance_allowed"] = False
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(ResumeError, match="v3 phase state is inconsistent"):
        run_pipeline(
            config,
            register,
            only=["00"],
            dry_run=False,
            run_id=source.run_id,
            resume=True,
        )


def test_later_phase_reads_sealed_predecessor_not_raw_or_compatibility_view(raw_archive):
    config, register, raw_root = raw_archive
    source = run_pipeline(config, register, only=["00"], dry_run=False)
    shutil.rmtree(phase_dir(config.output_root, "00"))
    shutil.rmtree(raw_root)

    result = run_pipeline(
        config,
        register,
        only=["01"],
        dry_run=False,
        input_phase_runs={"00": source.run_id},
    )

    assert [item.phase_id for item in result.source_phases] == ["00"]
    assert result.source_phases[0].source_run_id == source.run_id
    assert result.phases[0].phase_id == "01"
    assert result.phases[0].status == "ok"
    from mining_pipeline.engine.workflows.boundary_validation import load_boundary_validation_record

    validation_path = next(
        config.runs_root / result.run_id / artifact.path
        for artifact in result.phases[0].output_artifacts
        if artifact.path.endswith("_Licence_Boundary_Validation_Record.json")
    )
    validation = load_boundary_validation_record(validation_path)
    assert validation.processing_run_id == result.run_id
    assert validation.source_run_id == source.run_id
    resumed = run_pipeline(
        config,
        register,
        only=["01"],
        dry_run=False,
        run_id=result.run_id,
        resume=True,
        input_phase_runs={"00": source.run_id},
    )
    assert resumed.as_dict() == result.as_dict()


def test_predecessor_mutation_during_phase_execution_is_detected(raw_archive, monkeypatch):
    from mining_pipeline.pipeline import PHASE_CLASSES

    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00"], dry_run=False)
    source_artifact = config.runs_root / source.run_id / source.phases[0].sealed_files[0].path
    phase_class = next(item for item in PHASE_CLASSES if item.id == "01")
    original_run = phase_class.run

    def run_then_mutate(self, ctx):
        result = original_run(self, ctx)
        with source_artifact.open("ab") as stream:
            stream.write(b"changed-during-dependent-phase")
        return result

    monkeypatch.setattr(phase_class, "run", run_then_mutate)

    result = run_pipeline(
        config,
        register,
        only=["01"],
        dry_run=False,
        input_phase_runs={"00": source.run_id},
    )

    assert "sealed run artifact changed" in result.error
    assert result.phases[0].status == "error"
    assert not result.phases[0].sealed_files


def test_registry_is_ordered_and_complete():
    reg = build_registry()
    assert [p.id for p in reg] == list(PHASE_DIRS.keys())
    assert reg[0].id == "00"
    assert reg[-1].id == "99"


def test_select_phases_range_and_only():
    reg = build_registry()
    assert [p.id for p in select_phases(reg, from_="00", to="01")] == ["00", "01"]
    assert [p.id for p in select_phases(reg, only=["01", "03"])] == ["01", "03"]
    with pytest.raises(ValueError):
        select_phases(reg, only=["77"])
    with pytest.raises(ValueError):
        select_phases(reg, from_="05", to="02")


def test_only_ignores_empty_trailing_token():
    # A trailing comma in --only yields an empty id; it must be dropped, NOT resolved to Phase 00.
    reg = build_registry()
    assert [p.id for p in select_phases(reg, only=["02", ""])] == ["02"]
    # an all-empty selection is a hard error rather than a silent no-op / full run
    with pytest.raises(ValueError):
        select_phases(reg, only=[""])
    with pytest.raises(ValueError):
        select_phases(reg, only=[])  # e.g. `--only ,` -> [] must NOT leak into a full run


def test_unknown_from_to_raises():
    reg = build_registry()
    with pytest.raises(ValueError):
        select_phases(reg, from_="77")
    with pytest.raises(ValueError):
        select_phases(reg, to="88")


def test_bad_selection_creates_no_run_dir(project):
    # An invalid selection must fail before the run dir/logger are created (no orphan dir).
    config, register, _tmp = project
    with pytest.raises(ValueError):
        run_pipeline(config, register, only=["77"], dry_run=True)
    assert not list(config.runs_root.glob("*")), "orphan run dir created on bad selection"


def test_manifest_written_on_startup_abort(project):
    # A real run with no data aborts, but must still leave a machine-readable manifest.
    import json as _json

    config, register, _tmp = project  # raw_root empty
    with pytest.raises(MissingRawDataError):
        run_pipeline(config, register, only=["00"], dry_run=False)
    manifests = list(config.runs_root.glob("*/run_manifest.json"))
    assert manifests, "no run_manifest.json written on aborted run"
    data = _json.loads(manifests[-1].read_text(encoding="utf-8"))
    assert data["error"], "startup error not recorded in manifest"


def test_input_snapshot_startup_failure_closes_logger_and_records_manifest(project, monkeypatch):
    import mining_pipeline.pipeline as pipeline_module
    from mining_pipeline.engine.input_snapshot import InputSnapshotError

    config, register, _tmp = project
    run_id = "snapshot-startup-failure"

    def fail_snapshot(*args, **kwargs):  # noqa: ARG001
        raise InputSnapshotError("synthetic snapshot failure")

    monkeypatch.setattr(pipeline_module, "_build_phase_input_snapshots", fail_snapshot)
    with pytest.raises(InputSnapshotError, match="synthetic snapshot failure"):
        run_pipeline(
            config,
            register,
            only=["00"],
            dry_run=True,
            run_id=run_id,
        )

    manifest_path = config.runs_root / run_id / "run_manifest.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["error"] == "InputSnapshotError: synthetic snapshot failure"
    assert data["finished_at"]
    assert data["phases"] == []
    assert data["input_snapshots"] == []
    assert pipeline_module.logging.getLogger("mining_pipeline").handlers == []
    (config.runs_root / run_id / "logs" / "run.log").unlink()


def test_code_identity_startup_failure_closes_logger_and_records_snapshots(project, monkeypatch):
    import mining_pipeline.pipeline as pipeline_module
    from mining_pipeline.core.datasets.code_identity import CodeIdentityError

    config, register, _tmp = project
    run_id = "identity-startup-failure"

    def fail_identity(*args, **kwargs):  # noqa: ARG001
        raise CodeIdentityError("synthetic code identity failure")

    monkeypatch.setattr(pipeline_module, "_code_identity", fail_identity)
    with pytest.raises(CodeIdentityError, match="synthetic code identity failure"):
        run_pipeline(
            config,
            register,
            only=["00"],
            dry_run=True,
            run_id=run_id,
        )

    manifest_path = config.runs_root / run_id / "run_manifest.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["error"] == "CodeIdentityError: synthetic code identity failure"
    assert [item["phase_id"] for item in data["input_snapshots"]] == ["00"]
    assert data["execution_identity"] == {}
    assert pipeline_module.logging.getLogger("mining_pipeline").handlers == []
    (config.runs_root / run_id / "logs" / "run.log").unlink()


def test_unrecordable_new_startup_failure_removes_empty_run(project, monkeypatch):
    import mining_pipeline.pipeline as pipeline_module
    from mining_pipeline.engine.input_snapshot import InputSnapshotError

    config, register, _tmp = project
    run_id = "unrecordable-startup-failure"

    def fail_snapshot(*args, **kwargs):  # noqa: ARG001
        raise InputSnapshotError("synthetic snapshot failure")

    def fail_manifest(*args, **kwargs):  # noqa: ARG001
        raise OSError("synthetic manifest write failure")

    monkeypatch.setattr(pipeline_module, "_build_phase_input_snapshots", fail_snapshot)
    monkeypatch.setattr(pipeline_module, "_write_manifest", fail_manifest)
    with pytest.raises(InputSnapshotError, match="synthetic snapshot failure"):
        run_pipeline(
            config,
            register,
            only=["00"],
            dry_run=True,
            run_id=run_id,
        )

    assert not (config.runs_root / run_id).exists()
    assert pipeline_module.logging.getLogger("mining_pipeline").handlers == []


def test_resume_startup_validation_failure_preserves_manifest_and_closes_logger(
    project, monkeypatch
):
    import mining_pipeline.pipeline as pipeline_module
    from mining_pipeline.pipeline import ResumeError

    config, register, _tmp = project
    original = run_pipeline(config, register, only=["00"], dry_run=True)
    manifest_path = config.runs_root / original.run_id / "run_manifest.json"
    recorded_manifest = manifest_path.read_bytes()

    def fail_resume_validation(*args, **kwargs):  # noqa: ARG001
        raise ResumeError("synthetic resume validation failure")

    monkeypatch.setattr(pipeline_module, "_load_resume_manifest", fail_resume_validation)
    with pytest.raises(ResumeError, match="synthetic resume validation failure"):
        run_pipeline(
            config,
            register,
            only=["00"],
            dry_run=True,
            run_id=original.run_id,
            resume=True,
        )

    assert manifest_path.read_bytes() == recorded_manifest
    assert pipeline_module.logging.getLogger("mining_pipeline").handlers == []
    (config.runs_root / original.run_id / "logs" / "run.log").unlink()


def test_gate_provisional_on_pending():
    report = new_report("03", "Test")
    report.add("done", "ok", decision=Decision.PASS)
    report.add("todo", "human completes", decision=Decision.PENDING)
    decision = evaluate_gate(report)
    assert decision.status is GateStatus.GO
    assert decision.provisional
    assert "PENDING" in decision.reason


def test_gate_can_require_pending_human_items_to_block() -> None:
    report = new_report("03", "Test")
    report.add("done", "ok", decision=Decision.PASS)
    report.add("todo", "human completes", decision=Decision.PENDING)

    blocked = evaluate_gate(report, pending_blocks=True)
    assert blocked.status is GateStatus.BLOCKED
    assert not blocked.provisional
    assert not blocked.can_advance

    overridden = evaluate_gate(report, pending_blocks=True, override=True)
    assert overridden.status is GateStatus.GO
    assert overridden.overridden
    assert "OVERRIDDEN" in overridden.reason

    strict = evaluate_gate(
        report,
        pending_blocks=True,
        override=True,
        pending_override_allowed=False,
    )
    assert strict.status is GateStatus.BLOCKED
    assert not strict.overridden


def test_gate_not_provisional_when_all_pass():
    report = new_report("00", "Test")
    report.add("done", "ok", decision=Decision.PASS)
    decision = evaluate_gate(report)
    assert decision.status is GateStatus.GO
    assert not decision.provisional


def test_dry_run_builds_full_tree_and_manifest(project):
    config, register, _tmp = project
    manifest = run_pipeline(config, register, dry_run=True)

    # every phase folder is finalized inside the run; dry-run never mutates the current view
    run_dir = config.runs_root / manifest.run_id
    for phase_id in PHASE_DIRS:
        assert (run_dir / "phases" / phase_id).is_dir()
    assert not any((config.output_root / name).exists() for name in PHASE_DIRS.values())

    # all 13 phases attempted in dry-run (stubs participate)
    assert len(manifest.phases) == 13
    assert manifest.stopped_at == ""

    # manifest written to disk
    man_path = config.runs_root / manifest.run_id / "run_manifest.json"
    assert man_path.exists()
    data = json.loads(man_path.read_text())
    assert data["dry_run"] is True
    assert data["manifest_format_version"] == "3.0.0"
    assert data["execution_environment"]["python_version"]
    assert data["execution_environment"]["operating_system"]
    assert data["execution_environment"]["gdal"]
    assert not {"hostname", "username", "path"} & set(data["execution_environment"])
    assert [item["execution_mode"] for item in data["execution_policy"]["phase_modes"]] == [
        "scaffold"
    ] * 13
    assert all(phase["execution_mode"] == "scaffold" for phase in data["phases"])
    assert data["evidence_manifests"] == []
    assert [item["phase_id"] for item in data["input_snapshots"]] == data["selected_phases"]
    assert data["run_layout_version"] == "run-isolated-v1"
    assert len(data["phases"]) == 13
    assert all(not phase["output_artifacts"] for phase in data["phases"])
    assert all(phase["sealed_files"] for phase in data["phases"])


def test_automated_manifest_records_review_only_pending_items_as_data_gaps(raw_archive):
    config, register, _raw = raw_archive
    manifest = run_pipeline(config, register, only=["00"], dry_run=False)

    p00 = next(p for p in manifest.phases if p.phase_id == "00")
    assert p00.qaqc_passed is True
    assert p00.qaqc_pending is True
    assert p00.gate_provisional is True
    assert p00.evidence_status == "data_gap"
    assert p00.advance_allowed is True

    # the field is machine-readable in the written manifest, not just on the dataclass
    man_path = config.runs_root / manifest.run_id / "run_manifest.json"
    data = json.loads(man_path.read_text(encoding="utf-8"))
    d00 = next(p for p in data["phases"] if p["phase_id"] == "00")
    assert d00["qaqc_passed"] is True
    assert d00["qaqc_pending"] is True
    assert d00["pending_human_review_or_qaqc_count"] == 1
    assert d00["evidence_status"] == "data_gap"


def test_resume_keeps_run_manifest_v2_0_compatibility(raw_archive):
    config, register, _raw = raw_archive
    original = run_pipeline(config, register, only=["00"], dry_run=False)
    path = config.runs_root / original.run_id / "run_manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["manifest_format_version"] = "2.0.0"
    data["execution_identity"].pop("environment_sha256")
    data.pop("execution_environment")
    data.pop("evidence_manifests", None)
    data.pop("source_phases", None)
    data.pop("execution_policy")
    data.pop("authorizations")
    data.pop("used_authorization_ids")
    data.pop("input_snapshots")
    for phase in data["phases"]:
        phase.pop("execution_mode")
        phase.pop("authorization_ids")
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    resumed = run_pipeline(
        config,
        register,
        only=["00"],
        dry_run=False,
        run_id=original.run_id,
        resume=True,
    )

    assert resumed.manifest_format_version == "2.0.0"
    assert resumed.source_phases == []
    assert resumed.evidence_manifests == []


def test_runner_blocks_automated_phase04_when_resolved_evidence_ranks_nothing(raw_archive):

    config, register, _raw = raw_archive
    run_id = "automated-phase03-phase04"
    manifest = run_pipeline(
        config,
        register,
        only=["00", "01", "03", "04"],
        dry_run=False,
        run_id=run_id,
    )

    assert manifest.selected_phases == ["00", "01", "03", "04"]
    assert [phase.phase_id for phase in manifest.phases] == ["00", "01", "03", "04"]
    assert manifest.stopped_at == "04"
    assert manifest.error == "Phase 04 QA/QC failed before artifact sealing"
    phase03 = manifest.phases[-2]
    phase04 = manifest.phases[-1]
    assert phase03.gate_status == GateStatus.GO.value
    assert not phase03.gate_overridden
    assert phase03.qaqc_pending
    assert phase03.gate_provisional
    assert phase03.evidence_status == "data_gap"
    assert phase03.pending_human_review_or_qaqc_count == 6
    assert phase04.execution_mode.value == "automated"
    assert phase04.status == "qaqc-failed"
    assert phase04.gate_status == GateStatus.BLOCKED.value
    assert phase04.evidence_status == "invalid"
    assert not phase04.outputs
    assert len([path for path in phase03.outputs if path.endswith("_Phase03_QAQC_Log.xlsx")]) == 1
    assert len([path for path in phase03.outputs if "Phase3_Technical_Processing_Log" in path]) == 1

    run_log = (config.runs_root / run_id / "logs" / "run.log").read_text(encoding="utf-8")
    assert "Phase 03 gate: go" in run_log
    assert "scientific gate remains blocked" not in run_log
    assert "use --override" not in run_log


def test_retired_override_fails_before_creating_a_run(raw_archive):
    from mining_pipeline.core.execution_policy import ExecutionPolicyError

    config, register, _raw = raw_archive
    run_id = "retired-override"
    with pytest.raises(ExecutionPolicyError, match="--override is retired"):
        run_pipeline(
            config,
            register,
            only=["00"],
            dry_run=False,
            override=True,
            run_id=run_id,
        )
    assert not (config.runs_root / run_id).exists()


def test_automated_mode_does_not_hide_deterministic_qaqc_failures(raw_archive, monkeypatch):
    from mining_pipeline.phases.phase01_data_audit import Phase01DataAudit

    config, register, _raw = raw_archive
    failure_item = "Phase 1 handoff scaffold emitted"

    def failed_qaqc(self, ctx):  # noqa: ARG001
        report = new_report("01", "Data audit")
        report.add(failure_item, "Synthetic acceptance", decision=Decision.FAIL)
        return report

    monkeypatch.setattr(Phase01DataAudit, "qaqc", failed_qaqc)
    manifest = run_pipeline(
        config,
        register,
        only=["00", "01"],
        dry_run=False,
    )

    assert manifest.stopped_at == "01"
    assert manifest.error == "Phase 01 QA/QC failed before artifact sealing"
    assert manifest.phases[1].gate_status == GateStatus.BLOCKED.value
    assert manifest.phases[1].gate_overridden is False
    assert not manifest.phases[1].outputs


def test_phase04_binds_completed_phase03_but_blocks_an_empty_ranking(raw_archive):
    config, register, _raw = raw_archive
    source = run_pipeline(
        config,
        register,
        only=["00", "01", "03"],
        dry_run=False,
    )
    assert source.stopped_at == ""

    result = run_pipeline(
        config,
        register,
        only=["04"],
        dry_run=False,
        input_phase_runs={"01": source.run_id, "03": source.run_id},
    )

    assert result.stopped_at == "04"
    assert result.error == "Phase 04 QA/QC failed before artifact sealing"
    assert [phase.phase_id for phase in result.phases] == ["04"]
    assert result.phases[0].execution_mode.value == "automated"
    assert result.phases[0].gate_status == GateStatus.BLOCKED.value
    bindings = {item.phase_id: item for item in result.source_phases}
    assert bindings["03"].source_run_id == source.run_id


def test_phase04_rejects_a_failed_phase03_source(raw_archive, monkeypatch):
    from mining_pipeline.phases.phase03_geology_synthesis import Phase03GeologySynthesis

    config, register, _raw = raw_archive

    def failed_qaqc(self, ctx):  # noqa: ARG001
        report = new_report("03", "Geological synthesis")
        report.add("Synthetic deterministic failure", "Must pass", decision=Decision.FAIL)
        return report

    monkeypatch.setattr(Phase03GeologySynthesis, "qaqc", failed_qaqc)
    source = run_pipeline(
        config,
        register,
        only=["00", "01", "03"],
        dry_run=False,
    )
    assert source.stopped_at == "03"
    assert source.error

    with pytest.raises(RuntimeError, match="source Phase 03 did not complete successfully"):
        run_pipeline(
            config,
            register,
            only=["04"],
            dry_run=False,
            input_phase_runs={"01": source.run_id, "03": source.run_id},
        )


def test_v3_completed_phase_remains_a_source_when_later_phase_fails(raw_archive, monkeypatch):
    from mining_pipeline.core.execution_policy import (
        AuthorizationAction,
        ExecutionAuthorization,
        ExecutionMode,
    )
    from mining_pipeline.engine.storage.run_storage import resolve_source_phase
    from mining_pipeline.phases.phase03_geology_synthesis import Phase03GeologySynthesis

    config, register, _raw = raw_archive

    def failed_qaqc(self, ctx):  # noqa: ARG001
        report = new_report("03", "Geological synthesis")
        report.add("Synthetic deterministic failure", "Must pass", decision=Decision.FAIL)
        return report

    monkeypatch.setattr(Phase03GeologySynthesis, "qaqc", failed_qaqc)
    source = run_pipeline(config, register, only=["00", "01", "03"], dry_run=False)
    unused_later_authorization = ExecutionAuthorization.create(
        action=AuthorizationAction.DATA_GAP_ACKNOWLEDGEMENT,
        actor="data-custodian-test",
        authorization_reference="UNUSED-LATER-PHASE",
        reason="Declared for the failed later phase and never reached.",
        subject="raw-input:not-reached.tif",
        recorded_at=datetime.now(UTC),
        scope_phase_ids=("03",),
        validity="until-expiry",
        expires_at=datetime.now(UTC) + timedelta(days=1),
        resulting_permitted_mode=ExecutionMode.AUTOMATED,
    )
    manifest_path = config.runs_root / source.run_id / "run_manifest.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    data["authorizations"].append(unused_later_authorization.model_dump(mode="json"))
    manifest_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    resolved = resolve_source_phase(
        config.runs_root,
        "01",
        source.run_id,
        require_advance=True,
    )
    assert resolved.binding.phase_id == "01"
    assert resolved.binding.source_run_id == source.run_id


def test_phase04_rejects_a_blocked_phase03_source_without_pending_items(
    raw_archive,
    monkeypatch,
):
    from mining_pipeline.phases.phase03_geology_synthesis import Phase03GeologySynthesis

    config, register, _raw = raw_archive

    def passed_qaqc(self, ctx):  # noqa: ARG001
        report = new_report("03", "Geological synthesis")
        report.add("Synthetic deterministic check", "Must pass", decision=Decision.PASS)
        return report

    def blocked_gate(self, qaqc, ctx):  # noqa: ARG001
        return GateDecision("03", GateStatus.BLOCKED, "Synthetic non-pending block")

    monkeypatch.setattr(Phase03GeologySynthesis, "qaqc", passed_qaqc)
    monkeypatch.setattr(Phase03GeologySynthesis, "gate", blocked_gate)
    source = run_pipeline(
        config,
        register,
        only=["00", "01", "03"],
        dry_run=False,
    )
    assert source.stopped_at == "03"
    assert not source.error
    assert source.phases[-1].qaqc_pending is False

    with pytest.raises(RuntimeError, match="source Phase 03 gate did not permit advancement"):
        run_pipeline(
            config,
            register,
            only=["04"],
            dry_run=False,
            input_phase_runs={"01": source.run_id, "03": source.run_id},
        )


def test_successful_run_manifest_seals_every_publishable_output_and_runner_qaqc(raw_archive):
    from mining_pipeline.core.datasets.run_artifacts import sha256_file

    config, register, _raw = raw_archive
    manifest = run_pipeline(config, register, only=["00"], dry_run=False)
    phase = manifest.phases[0]

    qaqc_outputs = [path for path in phase.outputs if path.endswith("_Phase00_QAQC_Log.xlsx")]
    assert len(qaqc_outputs) == 1
    artifacts = {artifact.path: artifact for artifact in phase.output_artifacts}
    assert qaqc_outputs[0] in artifacts
    assert len(artifacts) == len(phase.output_artifacts)
    run_dir = config.runs_root / manifest.run_id
    for relative, artifact in artifacts.items():
        output = run_dir / Path(relative)
        assert artifact.sha256 == sha256_file(output)
        assert artifact.sha256 == artifact.sha256.lower()
        assert artifact.size_bytes == output.stat().st_size

    written = json.loads(
        (config.runs_root / manifest.run_id / "run_manifest.json").read_text(encoding="utf-8")
    )["phases"][0]
    assert written["outputs"] == phase.outputs
    assert written["output_artifacts"] == [
        artifact.model_dump(mode="json") for artifact in phase.output_artifacts
    ]
    assert written["sealed_files"] == [
        artifact.model_dump(mode="json") for artifact in phase.sealed_files
    ]
    assert set(artifacts) <= {artifact.path for artifact in phase.sealed_files}
    assert (config.output_root / PHASE_DIRS["00"]).is_dir()
    assert (config.output_root / ".mining_pipeline-current-view.json").is_file()
    assert set(manifest.execution_identity) == {
        "source_inventory_sha256",
        "input_register_sha256",
        "project_configuration_sha256",
        "methodology_contract_sha256",
        "code_version",
        "environment_sha256",
        "parameters_sha256",
        "execution_policy_sha256",
        "phase_inputs_sha256",
    }


def test_run_artifact_sealing_rejects_duplicate_portable_paths(tmp_path):
    from mining_pipeline.core.datasets.run_artifacts import ArtifactSealError, seal_output_artifacts

    output = tmp_path / "01_Phase" / "master.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"master")

    with pytest.raises(ArtifactSealError, match="duplicated"):
        seal_output_artifacts(tmp_path, [output, output])


def test_run_artifact_sealing_classifies_portable_vrt(tmp_path):
    from mining_pipeline.core.datasets.run_artifacts import seal_output_artifacts

    output = tmp_path / "03_Raster_Products" / "portable.vrt"
    output.parent.mkdir(parents=True)
    output.write_text('<VRTDataset rasterXSize="1" rasterYSize="1"/>', encoding="utf-8")

    artifacts = seal_output_artifacts(tmp_path, [output])

    assert [artifact.path for artifact in artifacts] == ["03_Raster_Products/portable.vrt"]


def test_artifact_reconciliation_keeps_legacy_recovery_narrow():
    from mining_pipeline.core.datasets.run_artifacts import (
        ArtifactSealError,
        RunOutputArtifact,
        reconcile_declared_output_artifacts,
    )

    pdf = RunOutputArtifact(path="phases/05/report.pdf", sha256="a" * 64, size_bytes=1)
    vrt = RunOutputArtifact(path="phases/05/portable.vrt", sha256="b" * 64, size_bytes=1)
    text = RunOutputArtifact(path="phases/99/checksums.txt", sha256="c" * 64, size_bytes=1)
    archive = RunOutputArtifact(path="phases/99/package.zip", sha256="d" * 64, size_bytes=1)

    with pytest.raises(ArtifactSealError, match="inconsistent"):
        reconcile_declared_output_artifacts([pdf.path], (), (pdf,))
    with pytest.raises(ArtifactSealError, match="inconsistent"):
        reconcile_declared_output_artifacts([vrt.path], (), ())
    recovered = reconcile_declared_output_artifacts(
        [vrt.path, text.path, archive.path], (), (vrt, text, archive)
    )
    assert recovered == tuple(sorted((vrt, text, archive), key=lambda item: item.path))


def test_real_run_without_data_fails_loudly(project):
    config, register, _tmp = project  # raw_root empty
    missing = validate_raw_inputs(register, config.raw_root)
    assert len(missing) == len(register)
    with pytest.raises(MissingRawDataError):
        run_pipeline(config, register, only=["00"], dry_run=False)


def test_real_run_reconciles_byte_identical_supplementary_duplicate(raw_archive):
    config, register, raw_root = raw_archive
    source = next(path for path in raw_root.rglob(register[0].filename))
    duplicate = raw_root / "duplicate-group" / source.name
    duplicate.parent.mkdir()
    duplicate.write_bytes(source.read_bytes())

    manifest = run_pipeline(config, register, only=["00"], dry_run=False)

    phase00 = next(phase for phase in manifest.phases if phase.phase_id == "00")
    assert phase00.gate_status == "go"
    assert config.runs_root.joinpath(manifest.run_id).is_dir()


def test_acknowledged_gap_does_not_block(raw_archive):
    # the manifest flags the KOMPSAT EULA as absent from the canonical archive;
    # removing it locally should be tolerated (recorded, not a hard failure).
    config, register, raw_root = raw_archive
    eula = next(r for r in register if r.filename == "KOMPSATEULAForm_3.1.pdf")
    (raw_root / eula.evidence_group / eula.filename).unlink()

    manifest = run_pipeline(config, register, only=["00"], dry_run=False)

    p00 = next(p for p in manifest.phases if p.phase_id == "00")
    assert p00.gate_status == "go"
    assert any("acknowledged" in w.lower() for w in manifest.warnings)


def test_unexpected_missing_still_fails(raw_archive):
    # a file NOT flagged absent in the manifest is a real gap and must stop the run.
    config, register, raw_root = raw_archive
    boundary = next(r for r in register if r.no == config.boundary.input_no)
    (raw_root / boundary.evidence_group / boundary.filename).unlink()
    with pytest.raises(MissingRawDataError):
        run_pipeline(config, register, only=["00"], dry_run=False)


def test_phase01_does_not_require_raw_gap_or_identity_authorizations(raw_archive):
    config, register, raw_root = raw_archive
    source = run_pipeline(config, register, only=["00"], dry_run=False)
    boundary = next(r for r in register if r.no == config.boundary.input_no)
    (raw_root / boundary.evidence_group / boundary.filename).unlink()

    manifest = run_pipeline(
        config,
        register,
        only=["01"],
        dry_run=False,
        input_phase_runs={"00": source.run_id},
    )

    assert manifest.phases[0].status == "ok"
    assert manifest.used_authorization_ids == []
    assert not any("raw input gap" in warning for warning in manifest.warnings)


def test_missing_data_message_flags_incomplete_walk(raw_archive):
    # When the walk finds some inputs yet is missing several the manifest records as PRESENT
    # (the cloud virtual-FS under-enumeration failure mode, e.g. Drive for Desktop), the error
    # must diagnose that — advise a real local copy + show the walk-vs-manifest count — not just
    # report "missing".
    config, register, raw_root = raw_archive
    for r in [r for r in register if r.file_type == "raster"][:4]:
        (raw_root / r.evidence_group / r.filename).unlink()
    with pytest.raises(MissingRawDataError) as exc:
        run_pipeline(config, register, only=["00"], dry_run=False)
    text = str(exc.value).lower()
    assert "manifest" in text  # names the manifest cross-check
    assert "local" in text  # advises a real local copy
    assert "found" in text  # surfaces the walk-vs-manifest count


def test_phase05_binds_phase04_exactly_when_one_is_offered(raw_archive):
    # Phase 04 is an optional predecessor: its prospects are an overlay on the field-planning
    # package, so an exploration area whose campaign is processed before any desktop ranking still
    # runs. What must not happen is a *supplied* binding being accepted loosely.
    config, register, _raw = raw_archive
    with pytest.raises(RuntimeError):
        run_pipeline(
            config,
            register,
            only=["05"],
            dry_run=False,
            input_phase_runs={"04": "019f0000-0000-7000-8000-000000000000"},
        )


def test_phase05_without_phase04_fails_on_data_not_on_the_binding(raw_archive):
    # Without a Phase 04 binding the run must get past dependency resolution and fail only because
    # the synthetic fixture configures no drone campaign. A phase failure is recorded on the
    # manifest rather than raised, so the distinction is visible there.
    config, register, _raw = raw_archive
    manifest = run_pipeline(config, register, only=["05"], dry_run=False)
    assert "predecessor-run selectors" not in manifest.error
    assert manifest.phases[0].phase_id == "05"
    assert manifest.phases[0].status == "error"
    assert "MINING_PIPELINE_PHASE05_SOURCE_ROOT" in str(manifest.phases[0].error)


def test_optional_source_binding_is_rechecked_after_phase_run(project, monkeypatch):
    import mining_pipeline.pipeline as pipeline_module
    from mining_pipeline.core.execution_policy import ExecutionMode
    from mining_pipeline.core.qaqc import Decision, new_report
    from mining_pipeline.engine.storage.run_storage import ResolvedSourcePhase, SourcePhaseBinding
    from mining_pipeline.phases.base import PhaseResult
    from mining_pipeline.phases.phase05_drone_lidar import Phase05DroneLidar

    config, register, tmp_path = project
    source_run_id = "019f0000-0000-7000-8000-000000000000"
    source = ResolvedSourcePhase(
        binding=SourcePhaseBinding(
            phase_id="04",
            source_run_id=source_run_id,
            source_manifest_sha256="a" * 64,
            source_phase_sha256="b" * 64,
        ),
        phase_dir=tmp_path / "sealed-phase04",
        output_artifacts=(),
        sealed_files=(),
        gate_status="go",
        gate_provisional=False,
        execution_mode=ExecutionMode.AUTOMATED,
    )
    source.phase_dir.mkdir()
    calls = []

    def resolve_sources(_runs_root, required, selectors, *, optional=None):
        calls.append(optional)
        assert required == {}
        assert selectors == {"04": source_run_id}
        assert optional == {"04": None}
        return (source,)

    def run(self, ctx):
        result = PhaseResult(self.id, status="ok")
        output = ctx.phase_dir(self.id) / "proof.txt"
        output.write_text("completed", encoding="utf-8")
        result.add_output(output)
        return result

    def qaqc(self, _ctx):
        report = new_report(self.id, self.name)
        report.add("Execution", "Phase completed.", decision=Decision.PASS)
        return report

    monkeypatch.setattr(pipeline_module, "_resolve_source_phases", resolve_sources)
    monkeypatch.setattr(Phase05DroneLidar, "run", run)
    monkeypatch.setattr(Phase05DroneLidar, "qaqc", qaqc)
    monkeypatch.setattr(Phase05DroneLidar, "required_products", ())

    manifest = run_pipeline(
        config,
        register,
        only=["05"],
        dry_run=False,
        input_phase_runs={"04": source_run_id},
    )

    assert manifest.phases[0].status == "ok"
    assert len(calls) >= 3
    assert all(call == {"04": None} for call in calls)


def test_default_run_ids_are_uuidv7_and_distinct_in_the_same_second():
    from mining_pipeline.engine.storage.run_storage import generate_run_id

    instant = datetime(2026, 7, 22, 8, 0, tzinfo=UTC)
    first = generate_run_id(now=instant, entropy="0" * 32)
    second = generate_run_id(now=instant, entropy="0" * 31 + "1")

    assert first != second
    assert uuid.UUID(first).version == 7
    assert uuid.UUID(second).version == 7


def test_project_execution_lock_rejects_a_second_writer(project):
    from mining_pipeline.engine.storage.run_storage import ExecutionLockError, ProjectExecutionLock

    config, register, _tmp = project
    with ProjectExecutionLock(config.runs_root, "first-run"):
        with pytest.raises(ExecutionLockError, match="verify its recorded PID") as caught:
            run_pipeline(config, register, only=["00"], dry_run=True, run_id="second-run")
        assert str(config.runs_root / ".pipeline.lock") in str(caught.value)
    assert not (config.runs_root / "second-run").exists()


def test_pipeline_rejects_overlapping_execution_and_compatibility_roots(project):
    from mining_pipeline.engine.storage.run_storage import RunStorageError

    config, register, _tmp = project
    unsafe_paths = config.paths.model_copy(update={"runs_root": config.paths.output_root})
    unsafe = config.model_copy(update={"paths": unsafe_paths})

    with pytest.raises(RunStorageError, match="must not overlap"):
        run_pipeline(unsafe, register, only=["00"], dry_run=True)


def test_resume_of_completed_run_verifies_and_does_not_repeat_outputs(raw_archive):
    config, register, _raw = raw_archive
    original = run_pipeline(config, register, only=["00"], dry_run=False)
    run_dir = config.runs_root / original.run_id
    artifact = run_dir / original.phases[0].output_artifacts[0].path
    before_bytes = artifact.read_bytes()
    before_manifest = (run_dir / "run_manifest.json").read_bytes()

    resumed = run_pipeline(
        config,
        register,
        only=["00"],
        dry_run=False,
        run_id=original.run_id,
        resume=True,
    )

    assert resumed.as_dict() == original.as_dict()
    assert artifact.read_bytes() == before_bytes
    assert (run_dir / "run_manifest.json").read_bytes() == before_manifest


def test_resume_rejects_mutation_after_sealing(raw_archive):
    from mining_pipeline.pipeline import ResumeError

    config, register, _raw = raw_archive
    original = run_pipeline(config, register, only=["00"], dry_run=False)
    artifact = config.runs_root / original.run_id / original.phases[0].output_artifacts[0].path
    artifact.write_bytes(artifact.read_bytes() + b"tampered")

    with pytest.raises(ResumeError, match="sealed run artifact changed"):
        run_pipeline(
            config,
            register,
            only=["00"],
            dry_run=False,
            run_id=original.run_id,
            resume=True,
        )


def test_resume_detects_mutated_run_local_working_copy(raw_archive):
    from mining_pipeline.pipeline import ResumeError

    config, register, _raw = raw_archive
    original = run_pipeline(config, register, only=["00"], dry_run=False)
    working_copy = next(
        artifact
        for artifact in original.phases[0].sealed_files
        if "01_Tectonic_Terrane_KMZ" in Path(artifact.path).parts
    )
    path = config.runs_root / original.run_id / working_copy.path
    path.write_bytes(path.read_bytes() + b"tampered")

    with pytest.raises(ResumeError, match="sealed run artifact changed"):
        run_pipeline(
            config,
            register,
            only=["00"],
            dry_run=False,
            run_id=original.run_id,
            resume=True,
        )


def test_resume_rejects_file_added_after_phase_sealing(raw_archive):
    from mining_pipeline.pipeline import ResumeError

    config, register, _raw = raw_archive
    original = run_pipeline(config, register, only=["00"], dry_run=False)
    phase_dir = config.runs_root / original.run_id / "phases" / "00"
    (phase_dir / "unexpected.bin").write_bytes(b"not sealed")

    with pytest.raises(ResumeError, match="file inventory changed"):
        run_pipeline(
            config,
            register,
            only=["00"],
            dry_run=False,
            run_id=original.run_id,
            resume=True,
        )


def test_resume_discards_partial_stage_and_restarts_only_incomplete_phase(project, monkeypatch):
    from mining_pipeline.phases.base import Phase, PhaseResult

    class InterruptedPhase(Phase):
        id = "00"
        name = "Interrupted synthetic phase"
        mode = "build"
        attempts = 0

        def run(self, ctx):
            type(self).attempts += 1
            output = ctx.phase_dir("00") / "result.csv"
            output.write_text(
                "partial" if type(self).attempts == 1 else "complete", encoding="utf-8"
            )
            if type(self).attempts == 1:
                raise RuntimeError("interrupted")
            return PhaseResult("00", status="dry-run", outputs=[output])

        def qaqc(self, ctx):
            del ctx
            report = new_report("00", self.name)
            report.add("complete", "fresh output", decision=Decision.PASS)
            return report

    monkeypatch.setattr(
        "mining_pipeline.pipeline.build_registry", lambda *_args: [InterruptedPhase()]
    )
    config, register, _tmp = project
    first = run_pipeline(config, register, only=["00"], dry_run=True, run_id="interrupted-run")
    run_dir = config.runs_root / first.run_id
    assert first.phases[0].status == "error"
    assert not first.phases[0].output_artifacts
    assert not (run_dir / "phases" / "00").exists()
    assert (run_dir / "staging" / "00" / "result.csv").read_text() == "partial"

    resumed = run_pipeline(
        config,
        register,
        only=["00"],
        dry_run=True,
        run_id=first.run_id,
        resume=True,
    )

    assert InterruptedPhase.attempts == 2
    assert len(resumed.phases) == 1
    assert resumed.phases[0].status == "dry-run"
    assert (run_dir / "phases" / "00" / "result.csv").read_text() == "complete"
    assert not (run_dir / "staging" / "00").exists()


def test_phase_ingest_failures_are_preserved_in_manifest_and_resume(project, monkeypatch):
    from mining_pipeline.core.datasets.ingestion import IngestFailure
    from mining_pipeline.phases.base import Phase, PhaseResult

    class AccountingPhase(Phase):
        id = "00"
        name = "Input-accounting synthetic phase"
        mode = "build"

        def run(self, ctx):
            output = ctx.phase_dir("00") / "result.csv"
            output.write_text("complete", encoding="utf-8")
            return PhaseResult("00", status="dry-run", outputs=[output])

        def qaqc(self, ctx):
            del ctx
            report = new_report("00", self.name)
            report.add("complete", "fresh output", decision=Decision.PASS)
            return report

        def ingest_failures(self):
            return (
                IngestFailure(
                    source=Path("broken.xlsx"),
                    input_kind="workbook",
                    stage="parse",
                    error="invalid workbook",
                ),
            )

    monkeypatch.setattr(
        "mining_pipeline.pipeline.build_registry", lambda *_args: [AccountingPhase()]
    )
    config, register, _tmp = project
    result = run_pipeline(config, register, only=["00"], dry_run=True)

    assert result.phases[0].ingest_failures == [
        {
            "source": "broken.xlsx",
            "input_kind": "workbook",
            "stage": "parse",
            "layer": None,
            "error": "invalid workbook",
        }
    ]
    resumed = run_pipeline(
        config,
        register,
        only=["00"],
        dry_run=True,
        run_id=result.run_id,
        resume=True,
    )
    assert resumed.as_dict() == result.as_dict()


def test_resume_ignores_project_local_methodology_shadow(project):
    config, register, _tmp = project
    original = run_pipeline(config, register, only=["00"], dry_run=True)
    methodology = config.base_dir / "config" / "methodology"
    methodology.mkdir()
    (methodology / "execution_policy.json").write_text("version: 1\n", encoding="utf-8")

    resumed = run_pipeline(
        config,
        register,
        only=["00"],
        dry_run=True,
        run_id=original.run_id,
        resume=True,
    )
    assert resumed.run_id == original.run_id


def test_resume_rejects_runtime_methodology_byte_drift(project, monkeypatch):
    import mining_pipeline.pipeline as pipeline_module
    from mining_pipeline.pipeline import ResumeError

    config, register, _tmp = project
    original = run_pipeline(config, register, only=["00"], dry_run=True)
    original_reader = pipeline_module.methodology_resource_bytes

    def changed_resource(filename):
        payload = original_reader(filename)
        return payload + (b"\n# changed" if filename == "execution_policy.json" else b"")

    monkeypatch.setattr(pipeline_module, "methodology_resource_bytes", changed_resource)
    with pytest.raises(ResumeError, match="resume identity differs"):
        run_pipeline(
            config,
            register,
            only=["00"],
            dry_run=True,
            run_id=original.run_id,
            resume=True,
        )


def test_resume_rejects_execution_environment_drift(project, monkeypatch):
    from mining_pipeline.pipeline import ResumeError

    config, register, _tmp = project
    original = run_pipeline(config, register, only=["00"], dry_run=True)
    changed_environment = dict(original.execution_environment)
    changed_environment["package:rasterio"] = "changed-after-run"
    monkeypatch.setattr(
        "mining_pipeline.pipeline.execution_environment", lambda: changed_environment
    )

    with pytest.raises(ResumeError, match="resume identity differs"):
        run_pipeline(
            config,
            register,
            only=["00"],
            dry_run=True,
            run_id=original.run_id,
            resume=True,
        )


def test_resume_ignores_unloaded_operator_notes(project):
    config, register, _tmp = project
    methodology = config.base_dir / "operator-notes"
    methodology.mkdir(parents=True)
    mirror = methodology / "notes.txt"
    mirror.write_bytes(b"byte-bound methodology")
    original = run_pipeline(config, register, only=["00"], dry_run=True)
    mirror.write_bytes(b"changed methodology")

    resumed = run_pipeline(
        config,
        register,
        only=["00"],
        dry_run=True,
        run_id=original.run_id,
        resume=True,
    )
    assert resumed.run_id == original.run_id


def test_initial_manifest_exists_before_first_phase_side_effect(project, monkeypatch):
    from mining_pipeline.phases.base import Phase, PhaseResult

    class ManifestObservingPhase(Phase):
        id = "00"
        name = "Manifest observing phase"
        mode = "build"

        def run(self, ctx):
            data = json.loads((ctx.run_dir / "run_manifest.json").read_text(encoding="utf-8"))
            assert data["run_id"] == ctx.run_id
            assert data["phases"] == []
            output = ctx.phase_dir("00") / "result.csv"
            output.write_text("complete", encoding="utf-8")
            return PhaseResult("00", status="dry-run", outputs=[output])

        def qaqc(self, ctx):
            del ctx
            report = new_report("00", self.name)
            report.add("complete", "fresh output", decision=Decision.PASS)
            return report

    monkeypatch.setattr(
        "mining_pipeline.pipeline.build_registry", lambda *_args: [ManifestObservingPhase()]
    )
    config, register, _tmp = project

    result = run_pipeline(config, register, only=["00"], dry_run=True)

    assert result.phases[0].status == "dry-run"


def test_compatibility_promotion_is_idempotent_for_one_sealed_phase(raw_archive):
    from mining_pipeline.engine.storage.run_storage import RunLayout, promote_phase_to_current

    config, register, _raw = raw_archive
    manifest = run_pipeline(config, register, only=["00"], dry_run=False)
    phase = manifest.phases[0]
    layout = RunLayout(config.runs_root, manifest.run_id)
    current_record = config.output_root / ".mining_pipeline-current-view.json"
    before = current_record.read_bytes()

    promoted = promote_phase_to_current(
        layout,
        "00",
        config.output_root,
        phase.sealed_files,
    )

    assert promoted == config.output_root / PHASE_DIRS["00"]
    assert current_record.read_bytes() == before
    for artifact in phase.output_artifacts:
        relative = Path(artifact.path).relative_to("phases", "00")
        assert (promoted / relative).is_file()


def test_compatibility_promotion_ignores_short_lived_unsealed_files(raw_archive, monkeypatch):
    from mining_pipeline.engine.storage import run_storage
    from mining_pipeline.engine.storage.run_storage import RunLayout, promote_phase_to_current

    config, register, _raw = raw_archive
    manifest = run_pipeline(config, register, only=["00"], dry_run=False)
    phase = manifest.phases[0]
    layout = RunLayout(config.runs_root, manifest.run_id)
    transient = layout.sealed_phase("00") / "overview.tif.ovr.tmp"
    original_verify = run_storage.verify_sealed_artifacts
    original_copy = run_storage.shutil.copy2
    verification_count = 0

    def verify_with_transient(*args, **kwargs):
        nonlocal verification_count
        verification_count += 1
        if verification_count == 1:
            original_verify(*args, **kwargs)
            transient.write_bytes(b"temporary GDAL overview")
            return None
        transient.unlink(missing_ok=True)
        return original_verify(*args, **kwargs)

    def copy_with_disappearing_transient(source, destination, *args, **kwargs):
        source_path = Path(source)
        if source_path.name.endswith(".tmp"):
            source_path.unlink(missing_ok=True)
        return original_copy(source, destination, *args, **kwargs)

    monkeypatch.setattr(run_storage, "verify_sealed_artifacts", verify_with_transient)
    monkeypatch.setattr(run_storage.shutil, "copy2", copy_with_disappearing_transient)

    promoted = promote_phase_to_current(
        layout,
        "00",
        config.output_root,
        phase.sealed_files,
    )

    assert verification_count == 2
    assert not transient.exists()
    assert not (promoted / transient.name).exists()
    assert {
        path.relative_to(promoted).as_posix() for path in promoted.rglob("*") if path.is_file()
    } == {
        Path(artifact.path).relative_to("phases", "00").as_posix()
        for artifact in phase.sealed_files
    }


def test_compatibility_promotion_restores_previous_view_on_metadata_failure(
    raw_archive, monkeypatch
):
    from mining_pipeline.engine.storage import run_storage
    from mining_pipeline.engine.storage.run_storage import RunLayout, promote_phase_to_current

    config, register, _raw = raw_archive
    manifest = run_pipeline(config, register, only=["00"], dry_run=False)
    phase = manifest.phases[0]
    layout = RunLayout(config.runs_root, manifest.run_id)
    destination = config.output_root / PHASE_DIRS["00"]
    current_record = config.output_root / ".mining_pipeline-current-view.json"
    previous_files = {
        path.relative_to(destination).as_posix(): path.read_bytes()
        for path in destination.rglob("*")
        if path.is_file()
    }
    previous_record = current_record.read_bytes()

    def fail_current_view(*_args, **_kwargs):
        raise OSError("injected metadata failure")

    monkeypatch.setattr(run_storage, "_record_current_view", fail_current_view)

    with pytest.raises(OSError, match="injected metadata failure"):
        promote_phase_to_current(
            layout,
            "00",
            config.output_root,
            phase.sealed_files,
        )

    restored_files = {
        path.relative_to(destination).as_posix(): path.read_bytes()
        for path in destination.rglob("*")
        if path.is_file()
    }
    assert restored_files == previous_files
    assert current_record.read_bytes() == previous_record
    assert not list(config.output_root.glob(".promote-*"))
    assert not list(config.output_root.glob(".previous-*"))


def test_gate_blocks_then_override():
    report = new_report("01", "Test")
    report.add("check", "must pass", decision=Decision.FAIL)
    blocked = evaluate_gate(report, override=False)
    assert blocked.status is GateStatus.BLOCKED
    assert not blocked.can_advance

    overridden = evaluate_gate(report, override=True)
    assert overridden.status is GateStatus.GO
    assert overridden.overridden
    assert overridden.can_advance


def test_gate_go_on_clean_report():
    report = new_report("00", "Test")
    report.add("check", "ok", decision=Decision.PASS)
    decision = evaluate_gate(report)
    assert decision.status is GateStatus.GO


def test_empty_report_is_blocked():
    report = new_report("00", "Test")
    decision = evaluate_gate(report)
    assert decision.status is GateStatus.BLOCKED
