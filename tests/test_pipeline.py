"""Pipeline runner: selection, dry-run tree build, gates, manifest."""

from __future__ import annotations

import json
import shutil
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import mining_pipeline.pipeline as pipeline_module
from mining_pipeline.core.datasets.paths import PHASE_DIRS, phase_dir
from mining_pipeline.core.execution_policy import (
    AuthorizationAction,
    ExecutionAuthorization,
    ExecutionMode,
)
from mining_pipeline.core.gates import GateDecision, GateStatus, evaluate_gate
from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.engine.storage.run_storage import resolve_source_phase
from mining_pipeline.phases.base import Phase, PhaseResult
from mining_pipeline.phases.phase03_geology_synthesis import Phase03GeologySynthesis
from mining_pipeline.pipeline import (
    MissingRawDataError,
    ResumeError,
    build_registry,
    run_pipeline,
    select_phase_ids,
)


def _run(config, register, *phases, **options):
    return run_pipeline(config, register, only=list(phases), **options)


def _resume(config, register, run_id, *phases, **options):
    return _run(config, register, *(phases or ("00",)), run_id=run_id, resume=True, **options)


def _edit_manifest(config, run_id, edit):
    path = config.runs_root / run_id / "run_manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    edit(data)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _set_nested(data, keys, value):
    *parents, last = keys
    for key in parents:
        data = data[key]
    data[last] = value


def _qaqc_with(decision):
    def qaqc(self, ctx):  # noqa: ARG001
        report = new_report(self.id, self.name)
        report.add("Synthetic deterministic check", "Must pass", decision=decision)
        return report

    return qaqc


def _gap_acknowledgement(subject, reference, recorded_at, phase_id):
    return ExecutionAuthorization.create(
        action=AuthorizationAction.DATA_GAP_ACKNOWLEDGEMENT,
        actor="data-custodian-test",
        authorization_reference=reference,
        reason="Synthetic test acknowledges this registered input as absent.",
        subject=subject,
        recorded_at=recorded_at,
        scope_phase_ids=(phase_id,),
        validity="until-expiry",
        expires_at=recorded_at + timedelta(days=1),
        resulting_permitted_mode=ExecutionMode.AUTOMATED,
    )


class _LiteralPhase(Phase):
    """A phase with one known output and passing QA/QC, so only the runner is under test."""

    id = "00"
    name = "Literal synthetic phase"
    mode = "build"

    def run(self, ctx):
        output = ctx.phase_dir(self.id) / "result.csv"
        output.write_text("complete", encoding="utf-8")
        return PhaseResult(self.id, status="ok", outputs=[output])

    qaqc = _qaqc_with(Decision.PASS)


def _register_only(monkeypatch, phase):
    monkeypatch.setattr("mining_pipeline.pipeline.build_registry", lambda *_args: [phase])


def test_later_phase_records_missing_exact_predecessor_as_a_gap(raw_archive):
    config, register, _raw = raw_archive
    result = _run(config, register, "01")
    assert result.phases[0].status == "error"
    assert "prerequisite evidence is unavailable: phases 00" in result.phases[0].error
    assert not result.phases[0].outputs
    assert not result.phases[0].sealed_files


_INCOHERENT_V3 = "v3 phase state is inconsistent"


@pytest.mark.parametrize(
    ("keys", "value", "message"),
    [
        (
            ("execution_policy", "policy_sha256"),
            "f" * 64,
            "execution-policy binding does not match",
        ),
        (
            ("execution_environment", "package:rasterio"),
            "forged",
            "execution-environment identity is inconsistent",
        ),
        (
            ("execution_identity", "phase_inputs_sha256"),
            "f" * 64,
            "phase-input identity is inconsistent",
        ),
        (("phases", 0, "execution_status"), "failed", _INCOHERENT_V3),
        (("phases", 0, "evidence_status"), "complete", _INCOHERENT_V3),
        (("phases", 0, "advance_allowed"), False, _INCOHERENT_V3),
        (("phases", 0, "ingest_failures"), [{"source": "broken.xlsx"}], _INCOHERENT_V3),
    ],
    ids=[
        "policy-binding",
        "environment",
        "phase-inputs",
        "execution-status",
        "evidence-status",
        "advance-allowed",
        "ingest-failures",
    ],
)
def test_predecessor_rejects_forged_source_manifest(raw_archive, keys, value, message):
    config, register, _raw = raw_archive
    source = _run(config, register, "00")
    _edit_manifest(config, source.run_id, lambda data: _set_nested(data, keys, value))

    with pytest.raises(RuntimeError, match=message):
        _run(config, register, "01", input_phase_runs={"00": source.run_id})


def test_resume_rejects_incoherent_v3_phase_state(raw_archive):
    config, register, _raw = raw_archive
    source = _run(config, register, "00")
    _edit_manifest(
        config,
        source.run_id,
        lambda data: _set_nested(data, ("phases", 0, "advance_allowed"), False),
    )

    with pytest.raises(ResumeError, match=_INCOHERENT_V3):
        _resume(config, register, source.run_id)


def test_later_phase_reads_sealed_predecessor_not_raw_or_compatibility_view(raw_archive):
    from mining_pipeline.engine.workflows.boundary_validation import BoundaryValidationRecord

    config, register, raw_root = raw_archive
    source = _run(config, register, "00")
    assert not phase_dir(config.output_root, "00").exists()
    shutil.rmtree(raw_root)

    result = _run(config, register, "01", input_phase_runs={"00": source.run_id})

    assert [item.phase_id for item in result.source_phases] == ["00"]
    assert result.source_phases[0].source_run_id == source.run_id
    assert result.phases[0].phase_id == "01"
    assert result.phases[0].status == "ok"
    validation_path = next(
        config.runs_root / result.run_id / artifact.path
        for artifact in result.phases[0].output_artifacts
        if artifact.path.endswith("_Licence_Boundary_Validation_Record.json")
    )
    validation = BoundaryValidationRecord.model_validate_json(
        validation_path.read_text(encoding="utf-8")
    )
    assert validation.processing_run_id == result.run_id
    assert validation.source_run_id == source.run_id
    resumed = _resume(config, register, result.run_id, "01", input_phase_runs={"00": source.run_id})
    assert resumed.as_dict() == result.as_dict()


def test_predecessor_mutation_during_phase_execution_is_detected(raw_archive, monkeypatch):
    from mining_pipeline.engine.phase_registry import phase_spec

    config, register, _raw = raw_archive
    source = _run(config, register, "00")
    source_artifact = config.runs_root / source.run_id / source.phases[0].sealed_files[0].path
    phase_class = phase_spec("01").load_class()
    original_run = phase_class.run

    def run_then_mutate(self, ctx):
        result = original_run(self, ctx)
        with source_artifact.open("ab") as stream:
            stream.write(b"changed-during-dependent-phase")
        return result

    monkeypatch.setattr(phase_class, "run", run_then_mutate)

    result = _run(config, register, "01", input_phase_runs={"00": source.run_id})

    assert "sealed run artifact changed" in result.error
    assert result.phases[0].status == "error"
    assert not result.phases[0].sealed_files


def test_registry_order_and_phase_selection():
    ids = [phase.id for phase in build_registry()]
    assert ids == [phase_id for phase_id in PHASE_DIRS if phase_id not in ("02", "11")]
    assert ids[0] == "00" and ids[-1] == "99"
    assert select_phase_ids(from_="00", to="01") == ["00", "01"]
    assert select_phase_ids(only=["01", "03"]) == ["01", "03"]
    # A trailing comma in --only yields an empty id; it must be dropped, NOT resolved to Phase 00.
    assert select_phase_ids(only=["03", ""]) == ["03"]


def test_phase_11_runs_only_its_registered_operations():
    from mining_pipeline.engine.phase_registry import (
        PHASE_ORDER,
        SCIENTIFIC_OPERATIONS,
        PhaseImplementation,
        phase_spec,
    )

    spec = phase_spec("11")
    assert spec.implementation is PhaseImplementation.OPERATIONS and not spec.executable
    # The id still owns run storage, predecessor selectors and delivery for its operations.
    assert "11" in PHASE_ORDER
    assert {item.id for item in SCIENTIFIC_OPERATIONS if item.phase_id == "11"} >= {
        "drilling.calculate",
        "magnetics.process",
        "ip.process",
    }
    assert "magnetics.followup" not in {item.id for item in SCIENTIFIC_OPERATIONS}
    assert select_phase_ids(from_="10", to="99") == ["10", "99"]
    with pytest.raises(ValueError, match="--workflow"):
        select_phase_ids(only=["11"])
    with pytest.raises(ValueError, match="--workflow"):
        select_phase_ids(only=["10", "11"])
    with pytest.raises(ValueError, match="--workflow"):
        select_phase_ids(from_="11", to="11")
    with pytest.raises(ValueError, match="--workflow"):
        build_registry(["11"])
    with pytest.raises(ValueError, match="--workflow"):
        spec.load_class()


@pytest.mark.parametrize(
    "selection",
    [
        {"only": ["77"]},
        # An all-empty selection (`--only ,`) must be an error, not a silent full run.
        {"only": [""]},
        {"only": []},
        {"from_": "05", "to": "02"},
        {"from_": "77"},
        {"to": "88"},
    ],
)
def test_invalid_phase_selection_is_rejected(selection):
    with pytest.raises(ValueError):
        select_phase_ids(**selection)


def test_bad_selection_creates_no_run_dir(project):
    # An invalid selection must fail before the run dir/logger are created (no orphan dir).
    config, register, _tmp = project
    with pytest.raises(ValueError):
        _run(config, register, "77", dry_run=True)
    assert not list(config.runs_root.glob("*")), "orphan run dir created on bad selection"


def test_missing_inputs_leave_a_complete_inspectable_failure_record(project):
    config, register, _tmp = project
    with pytest.raises(MissingRawDataError):
        _run(config, register, "00")
    (path,) = config.runs_root.glob("*/run_manifest.json")
    assert not (path.parent / "phases" / "00").exists()
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["finished_at"] and stored["error"].startswith("MissingRawDataError")
    assert stored["phases"] == []
    missing = {
        key
        for entry in stored["input_snapshots"][0]["entries"]
        if entry["status"] == "missing"
        for key in entry["source_keys"]
    }
    assert {f"raw:{record.no:03d}" for record in register} <= missing


def _startup_failures():
    from mining_pipeline.core.datasets.code_identity import CodeIdentityError
    from mining_pipeline.engine.input_snapshot import InputSnapshotError

    return [
        pytest.param(
            "_build_phase_input_snapshots",
            InputSnapshotError("synthetic snapshot failure"),
            [],
            id="input-snapshot",
        ),
        pytest.param(
            "_code_identity",
            CodeIdentityError("synthetic code identity failure"),
            ["00"],
            id="code-identity",
        ),
    ]


@pytest.mark.parametrize(("target", "error", "snapshot_phases"), _startup_failures())
def test_startup_failure_closes_logger_and_records_manifest(
    project, monkeypatch, target, error, snapshot_phases
):
    config, register, _tmp = project
    run_id = "startup-failure"

    def fail(*args, **kwargs):  # noqa: ARG001
        raise error

    monkeypatch.setattr(pipeline_module, target, fail)
    with pytest.raises(type(error), match=str(error)):
        _run(config, register, "00", dry_run=True, run_id=run_id)

    data = json.loads((config.runs_root / run_id / "run_manifest.json").read_text("utf-8"))
    assert data["error"] == f"{type(error).__name__}: {error}"
    assert data["finished_at"]
    assert data["phases"] == []
    assert [item["phase_id"] for item in data["input_snapshots"]] == snapshot_phases
    assert data["execution_identity"] == {}
    assert pipeline_module.logging.getLogger("mining_pipeline").handlers == []
    # Windows refuses to delete an open file, so this also proves the log handle was released.
    (config.runs_root / run_id / "logs" / "run.log").unlink()


@pytest.mark.parametrize("unrelated", [False, True])
def test_unrecordable_startup_cleanup_preserves_unrelated_files(project, monkeypatch, unrelated):
    from mining_pipeline.engine.input_snapshot import InputSnapshotError

    config, register, _tmp = project
    run_id = "unrecordable-startup-failure"

    def fail_snapshot(*args, **kwargs):  # noqa: ARG001
        if unrelated:
            (config.runs_root / run_id / "preserve.txt").write_text("unrelated", encoding="utf-8")
        raise InputSnapshotError("synthetic snapshot failure")

    def fail_manifest(*args, **kwargs):  # noqa: ARG001
        raise OSError("synthetic manifest write failure")

    monkeypatch.setattr(pipeline_module, "_build_phase_input_snapshots", fail_snapshot)
    monkeypatch.setattr(pipeline_module, "_write_manifest", fail_manifest)
    with pytest.raises(InputSnapshotError, match="synthetic snapshot failure"):
        _run(config, register, "00", dry_run=True, run_id=run_id)

    if unrelated:
        assert (config.runs_root / run_id / "preserve.txt").read_text("utf-8") == "unrelated"
    else:
        assert not (config.runs_root / run_id).exists()
    assert pipeline_module.logging.getLogger("mining_pipeline").handlers == []


def test_resume_startup_validation_failure_preserves_manifest_and_closes_logger(
    project, monkeypatch
):
    config, register, _tmp = project
    original = _run(config, register, "00", dry_run=True)
    manifest_path = config.runs_root / original.run_id / "run_manifest.json"
    recorded_manifest = manifest_path.read_bytes()

    def fail_resume_validation(*args, **kwargs):  # noqa: ARG001
        raise ResumeError("synthetic resume validation failure")

    monkeypatch.setattr(pipeline_module, "load_run_manifest", fail_resume_validation)
    with pytest.raises(ResumeError, match="synthetic resume validation failure"):
        _resume(config, register, original.run_id, dry_run=True)

    assert manifest_path.read_bytes() == recorded_manifest
    assert pipeline_module.logging.getLogger("mining_pipeline").handlers == []
    (config.runs_root / original.run_id / "logs" / "run.log").unlink()


@pytest.mark.parametrize(
    ("decisions", "status", "provisional"),
    [
        ([Decision.PASS], GateStatus.GO, False),
        ([Decision.PASS, Decision.PENDING], GateStatus.GO, True),
        ([Decision.FAIL], GateStatus.BLOCKED, False),
        ([Decision.PENDING, Decision.FAIL], GateStatus.BLOCKED, False),
        ([], GateStatus.BLOCKED, False),
    ],
    ids=["pass", "pending", "fail", "pending-does-not-bypass-fail", "nothing-checked"],
)
def test_gate_follows_qaqc_decisions_without_a_bypass(decisions, status, provisional):
    report = new_report("03", "Test")
    for index, decision in enumerate(decisions):
        report.add(f"check {index}", "synthetic", decision=decision)
    gate = evaluate_gate(report)
    assert gate.status is status
    assert gate.provisional is provisional
    assert gate.can_advance is (status is GateStatus.GO)
    assert not gate.overridden
    if provisional:
        assert "PENDING" in gate.reason


def test_historical_override_is_metadata_and_cannot_advance_a_blocked_gate():
    historical = GateDecision("01", GateStatus.BLOCKED, "source failure", overridden=True)
    assert historical.as_row()["overridden"]
    assert not historical.can_advance


def test_dry_run_snapshots_inputs_and_writes_no_scientific_products(project):
    config, register, _tmp = project
    manifest = run_pipeline(config, register, dry_run=True)
    run_dir = config.runs_root / manifest.run_id
    data = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    assert data["dry_run"] is True
    assert data["manifest_format_version"] == "4.0.0"
    assert data["selected_phases"] == [
        phase_id for phase_id in PHASE_DIRS if phase_id not in ("02", "11")
    ]
    assert data["phases"] == []
    assert [item["phase_id"] for item in data["input_snapshots"]] == data["selected_phases"]
    assert data["execution_environment"]["python_version"]
    assert data["execution_environment"]["operating_system"]
    assert data["execution_environment"]["gdal"]
    assert not {"hostname", "username", "path"} & set(data["execution_environment"])
    assert all(
        item["execution_mode"] == "scaffold" for item in data["execution_policy"]["phase_modes"]
    )
    assert not list((run_dir / "phases").rglob("*"))
    assert not list((run_dir / "staging").rglob("*"))
    assert not any((config.output_root / name).exists() for name in PHASE_DIRS.values())
    assert manifest.warnings


def test_phase00_manifest_seals_every_output_and_records_review_items_as_data_gaps(raw_archive):
    from mining_pipeline.core.datasets.run_artifacts import sha256_file

    config, register, _raw = raw_archive
    manifest = _run(config, register, "00")
    phase = manifest.phases[0]
    assert phase.qaqc_passed is True
    assert phase.qaqc_pending is True
    assert phase.gate_provisional is True
    assert phase.evidence_status == "data_gap"
    assert phase.advance_allowed is True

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

    written = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))["phases"][0]
    assert written["qaqc_passed"] is True
    assert written["qaqc_pending"] is True
    assert written["pending_human_review_or_qaqc_count"] == 1
    assert written["evidence_status"] == "data_gap"
    assert written["outputs"] == phase.outputs
    assert written["output_artifacts"] == [
        artifact.model_dump(mode="json") for artifact in phase.output_artifacts
    ]
    assert written["sealed_files"] == [
        artifact.model_dump(mode="json") for artifact in phase.sealed_files
    ]
    assert set(artifacts) <= {artifact.path for artifact in phase.sealed_files}
    assert not (config.output_root / PHASE_DIRS["00"]).exists()
    assert not (config.output_root / ".mining_pipeline-current-view.json").exists()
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


def test_historical_run_manifest_is_readable_but_execution_requires_a_new_run(raw_archive):
    from mining_pipeline.engine.storage.run_manifest import load_run_manifest
    from mining_pipeline.engine.storage.run_storage import RunLayout

    config, register, _raw = raw_archive
    original = _run(config, register, "00")

    def downgrade(data):
        data["manifest_format_version"] = "2.0.0"
        data["execution_identity"].pop("environment_sha256")
        for key in (
            "execution_environment",
            "execution_policy",
            "authorizations",
            "used_authorization_ids",
            "input_snapshots",
        ):
            data.pop(key)
        data.pop("evidence_manifests", None)
        data.pop("source_phases", None)
        for phase in data["phases"]:
            phase.pop("execution_mode")
            phase.pop("authorization_ids")

    _edit_manifest(config, original.run_id, downgrade)

    historical = load_run_manifest(RunLayout(config.runs_root, original.run_id))
    assert historical.manifest_format_version == "2.0.0"
    assert historical.phases[0].outputs == original.phases[0].outputs
    assert historical.source_phases == []
    with pytest.raises(ResumeError, match="historical manifests are read-only"):
        _resume(config, register, original.run_id)


def test_runner_blocks_automated_phase04_when_resolved_evidence_ranks_nothing(raw_archive):
    config, register, _raw = raw_archive
    run_id = "automated-phase03-phase04"
    manifest = _run(config, register, "00", "01", "03", "04", run_id=run_id)

    assert manifest.selected_phases == ["00", "01", "03", "04"]
    assert [phase.phase_id for phase in manifest.phases] == ["00", "01", "03", "04"]
    assert manifest.stopped_at == "04"
    assert "deterministic QA/QC failed" in manifest.error
    phase03 = manifest.phases[-2]
    phase04 = manifest.phases[-1]
    assert phase03.gate_status == GateStatus.GO.value
    assert not phase03.gate_overridden
    assert phase03.qaqc_pending
    assert phase03.gate_provisional
    assert phase03.evidence_status == "data_gap"
    assert phase03.pending_human_review_or_qaqc_count == 6
    assert phase04.execution_mode.value == "automated"
    assert phase04.status == "error"
    assert phase04.gate_status == GateStatus.BLOCKED.value
    assert phase04.evidence_status == "invalid"
    assert not phase04.outputs
    assert len([path for path in phase03.outputs if path.endswith("_Phase03_QAQC_Log.xlsx")]) == 1
    assert not any("Phase3_Technical_Processing_Log" in path for path in phase03.outputs)
    assert phase03.facts["deposit_model_scores"]

    run_log = (config.runs_root / run_id / "logs" / "run.log").read_text(encoding="utf-8")
    assert "Phase 03" in run_log
    assert "scientific gate remains blocked" not in run_log
    assert "use --override" not in run_log


def test_public_runner_signature_has_no_generic_scientific_override():
    from inspect import signature

    assert "override" not in signature(run_pipeline).parameters


def test_automated_mode_does_not_hide_deterministic_qaqc_failures(raw_archive, monkeypatch):
    from mining_pipeline.phases.phase01_data_audit import Phase01DataAudit

    config, register, _raw = raw_archive
    monkeypatch.setattr(Phase01DataAudit, "qaqc", _qaqc_with(Decision.FAIL))
    manifest = _run(config, register, "00", "01")

    assert manifest.stopped_at == "01"
    assert "deterministic QA/QC failed" in manifest.error
    assert manifest.phases[1].gate_status == GateStatus.BLOCKED.value
    assert manifest.phases[1].gate_overridden is False
    assert not manifest.phases[1].outputs


def test_failed_phase03_cannot_feed_phase04_but_completed_phase01_remains_a_source(
    raw_archive, monkeypatch
):
    config, register, _raw = raw_archive
    monkeypatch.setattr(Phase03GeologySynthesis, "qaqc", _qaqc_with(Decision.FAIL))
    source = _run(config, register, "00", "01", "03")
    assert source.stopped_at == "03"
    assert source.error

    with pytest.raises(RuntimeError, match="source Phase 03 did not complete successfully"):
        _run(config, register, "04", input_phase_runs={"01": source.run_id, "03": source.run_id})

    unused_later_authorization = _gap_acknowledgement(
        "raw-input:not-reached.tif", "UNUSED-LATER-PHASE", datetime.now(UTC), "03"
    )
    _edit_manifest(
        config,
        source.run_id,
        lambda data: data["authorizations"].append(
            unused_later_authorization.model_dump(mode="json")
        ),
    )
    resolved = resolve_source_phase(config.runs_root, "01", source.run_id, require_advance=True)
    assert resolved.binding.phase_id == "01"
    assert resolved.binding.source_run_id == source.run_id


def test_historical_gate_remains_attributed_while_science_is_validated_directly(
    raw_archive,
    monkeypatch,
):
    config, register, _raw = raw_archive

    def blocked_gate(self, qaqc, ctx):  # noqa: ARG001
        return GateDecision("03", GateStatus.BLOCKED, "Synthetic non-pending block")

    monkeypatch.setattr(Phase03GeologySynthesis, "qaqc", _qaqc_with(Decision.PASS))
    monkeypatch.setattr(Phase03GeologySynthesis, "gate", blocked_gate)
    source = _run(config, register, "00", "01", "03")
    # The sealed block stays attributed to Phase 03 and stops the run there without an error.
    assert source.stopped_at == "03"
    assert not source.error
    assert source.phases[-1].qaqc_pending is False
    assert source.phases[-1].gate_status == "blocked"
    assert not source.phases[-1].advance_allowed

    with pytest.raises(RuntimeError, match="source Phase 03 gate did not permit advancement"):
        resolve_source_phase(config.runs_root, "03", source.run_id, require_advance=True)
    # Downstream phases consume only predecessors whose gate allows advance.
    with pytest.raises(RuntimeError, match="source Phase 03 gate did not permit advancement"):
        _run(config, register, "04", input_phase_runs={"01": source.run_id, "03": source.run_id})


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


def test_real_run_reconciles_byte_identical_supplementary_duplicate(raw_archive):
    config, register, raw_root = raw_archive
    source = next(path for path in raw_root.rglob(register[0].filename))
    duplicate = raw_root / "duplicate-group" / source.name
    duplicate.parent.mkdir()
    duplicate.write_bytes(source.read_bytes())

    manifest = _run(config, register, "00")

    phase00 = next(phase for phase in manifest.phases if phase.phase_id == "00")
    assert phase00.gate_status == "go"
    assert config.runs_root.joinpath(manifest.run_id).is_dir()


def test_acknowledged_gap_does_not_block(raw_archive):
    # the manifest flags the KOMPSAT EULA as absent from the canonical archive;
    # removing it locally should be tolerated (recorded, not a hard failure).
    config, register, raw_root = raw_archive
    eula = next(r for r in register if r.filename == "KOMPSATEULAForm_3.1.pdf")
    (raw_root / eula.evidence_group / eula.filename).unlink()

    manifest = _run(config, register, "00")

    p00 = next(p for p in manifest.phases if p.phase_id == "00")
    assert p00.gate_status == "go"
    assert p00.facts["documented_gaps"] == [eula.filename]
    missing = p00.facts["missing_inputs"]
    assert isinstance(missing, list)
    assert eula.filename not in missing


def test_unexpected_missing_source_stops_the_real_run_before_any_phase(raw_archive):
    config, register, raw_root = raw_archive
    boundary = next(record for record in register if record.no == config.boundary.input_no)
    (raw_root / boundary.evidence_group / boundary.filename).unlink()
    with pytest.raises(MissingRawDataError, match="registered raw input"):
        _run(config, register, "00", "01")
    (path,) = config.runs_root.glob("*/run_manifest.json")
    assert json.loads(path.read_text(encoding="utf-8"))["phases"] == []


def test_missing_data_message_flags_an_incomplete_directory_walk(raw_archive):
    # When the walk finds some inputs yet misses several the manifest records as PRESENT (the
    # cloud virtual-filesystem under-enumeration trap), the error must say so and advise a real
    # local copy rather than only reporting "missing".
    config, register, raw_root = raw_archive
    for record in [record for record in register if record.file_type == "raster"][:4]:
        (raw_root / record.evidence_group / record.filename).unlink()
    with pytest.raises(MissingRawDataError) as caught:
        _run(config, register, "00")
    text = str(caught.value).lower()
    assert "manifest" in text and "local" in text and "found" in text


def test_phase01_does_not_require_raw_gap_or_identity_authorizations(raw_archive):
    config, register, raw_root = raw_archive
    source = _run(config, register, "00")
    boundary = next(r for r in register if r.no == config.boundary.input_no)
    (raw_root / boundary.evidence_group / boundary.filename).unlink()

    manifest = _run(config, register, "01", input_phase_runs={"00": source.run_id})

    assert manifest.phases[0].status == "ok"
    assert manifest.used_authorization_ids == []
    assert not any("raw input gap" in warning for warning in manifest.warnings)


def test_missing_registered_sources_remain_explicit_in_snapshot_and_phase_facts(raw_archive):
    config, register, raw_root = raw_archive
    removed = [record for record in register if record.file_type == "raster"][:4]
    authorization_paths = []
    recorded_at = datetime.now(UTC) - timedelta(seconds=5)
    for record in removed:
        (raw_root / record.evidence_group / record.filename).unlink()
        acknowledgement = _gap_acknowledgement(
            f"raw-input:{record.filename}", f"GAP-{record.no}", recorded_at, "00"
        )
        path = config.base_dir / f"gap-{record.no}.json"
        path.write_text(acknowledgement.model_dump_json(), encoding="utf-8")
        authorization_paths.append(path)
    result = _run(config, register, "00", authorization_paths=authorization_paths)
    documented = result.phases[0].facts["documented_gaps"]
    assert isinstance(documented, list)
    assert {record.filename for record in removed} <= set(documented)
    missing = [
        entry.configured_path
        for entry in result.input_snapshots[0].entries
        if entry.status == "missing"
    ]
    assert all(any(record.filename in path for path in missing) for record in removed)
    checksummed = result.phases[0].facts["checksummed_files"]
    assert isinstance(checksummed, int)
    assert checksummed > 0
    assert result.phases[0].status == "ok"
    assert result.used_authorization_ids == sorted(
        item.authorization_id for item in result.authorizations
    )


def test_phase05_binds_phase04_exactly_when_one_is_offered(raw_archive):
    # Phase 04 is an optional predecessor: its prospects are an overlay on the field-planning
    # package, so an exploration area whose campaign is processed before any desktop ranking still
    # runs. What must not happen is a *supplied* binding being accepted loosely.
    config, register, _raw = raw_archive
    with pytest.raises(RuntimeError):
        _run(
            config, register, "05", input_phase_runs={"04": "019f0000-0000-7000-8000-000000000000"}
        )


def test_phase05_without_phase04_fails_on_data_not_on_the_binding(raw_archive):
    # Without a Phase 04 binding the run must get past dependency resolution and fail only because
    # the synthetic fixture configures no drone campaign. A phase failure is recorded on the
    # manifest rather than raised, so the distinction is visible there.
    config, register, _raw = raw_archive
    manifest = _run(config, register, "05")
    assert "predecessor-run selectors" not in manifest.error
    assert manifest.phases[0].phase_id == "05"
    assert manifest.phases[0].status == "error"
    assert "MINING_PIPELINE_PHASE05_SOURCE_ROOT" in str(manifest.phases[0].error)


def test_optional_source_mutation_during_execution_prevents_the_dependent_seal(
    raw_archive, monkeypatch
):
    from mining_pipeline.phases.phase05_drone_lidar import Phase05DroneLidar

    class LiteralProspectFixture(_LiteralPhase):
        id = "04"
        consumes_raw_archive = False

    original_registry = pipeline_module.build_registry
    monkeypatch.setattr(
        pipeline_module,
        "build_registry",
        lambda ids: [
            LiteralProspectFixture() if phase.id == "04" else phase
            for phase in original_registry(ids)
        ],
    )
    config, register, _raw = raw_archive
    source = _run(config, register, "00", "01", "03", "04")
    assert not source.error
    artifact = config.runs_root / source.run_id / source.phases[-1].output_artifacts[0].path

    def run_then_mutate(self, ctx):
        output = ctx.phase_dir(self.id) / "dependent.csv"
        output.write_text("value,unit\n1,count\n", encoding="utf-8")
        with artifact.open("ab") as stream:
            stream.write(b"changed optional predecessor")
        return PhaseResult(self.id, outputs=[output])

    monkeypatch.setattr(Phase05DroneLidar, "run", run_then_mutate)
    result = _run(config, register, "05", input_phase_runs={"04": source.run_id})
    assert "sealed run artifact changed" in result.error
    assert result.phases[0].execution_status == "failed"
    assert not result.phases[0].outputs and not result.phases[0].sealed_files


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
            _run(config, register, "00", dry_run=True, run_id="second-run")
        assert str(config.runs_root / ".pipeline.lock") in str(caught.value)
    assert not (config.runs_root / "second-run").exists()


def test_resume_of_completed_run_verifies_and_does_not_repeat_outputs(raw_archive):
    config, register, _raw = raw_archive
    original = _run(config, register, "00")
    run_dir = config.runs_root / original.run_id
    artifact = run_dir / original.phases[0].output_artifacts[0].path
    before_bytes = artifact.read_bytes()
    before_manifest = (run_dir / "run_manifest.json").read_bytes()

    resumed = _resume(config, register, original.run_id)

    assert resumed.as_dict() == original.as_dict()
    assert artifact.read_bytes() == before_bytes
    assert (run_dir / "run_manifest.json").read_bytes() == before_manifest


@pytest.mark.parametrize("blocked", [False, True], ids=["complete", "gate-blocked"])
def test_resume_repairs_completed_bookkeeping_without_repeating_a_phase(
    raw_archive, monkeypatch, blocked
):
    from mining_pipeline.phases.phase00_archive import Phase00Archive

    config, register, _raw = raw_archive
    if blocked:
        monkeypatch.setattr(
            Phase00Archive,
            "gate",
            lambda self, report, ctx: GateDecision("00", GateStatus.BLOCKED, "Review pending"),
        )
    original = _run(config, register, "00")
    _edit_manifest(
        config,
        original.run_id,
        lambda data: data.update(
            error="Previous post-seal bookkeeping was interrupted", stopped_at="00"
        ),
    )

    def never_repeat(*args, **kwargs):  # noqa: ARG001
        raise AssertionError("The completed phase must not execute again")

    monkeypatch.setattr(Phase00Archive, "run", never_repeat)
    resumed = _resume(config, register, original.run_id)

    assert resumed.error == ""
    assert resumed.stopped_at == ("00" if blocked else "")
    assert datetime.fromisoformat(resumed.finished_at) > datetime.fromisoformat(
        original.finished_at
    )
    assert [phase.as_dict() for phase in resumed.phases] == [
        phase.as_dict() for phase in original.phases
    ]
    assert resumed.execution_identity == original.execution_identity
    assert resumed.source_phases == original.source_phases
    expected = "gate-blocked " if blocked else ""
    assert f"Resume verified a {expected}completed run; no work repeated." in (
        config.runs_root / original.run_id / "logs" / "run.log"
    ).read_text(encoding="utf-8")


def _append_tamper(path):
    path.write_bytes(path.read_bytes() + b"tampered")


@pytest.mark.parametrize(
    ("tamper", "message"),
    [
        pytest.param(
            lambda run_dir, phase: _append_tamper(run_dir / phase.output_artifacts[0].path),
            "sealed run artifact changed",
            id="sealed-output",
        ),
        pytest.param(
            lambda run_dir, phase: _append_tamper(
                run_dir
                / next(
                    artifact.path
                    for artifact in phase.sealed_files
                    if "01_Tectonic_Terrane_KMZ" in Path(artifact.path).parts
                )
            ),
            "sealed run artifact changed",
            id="run-local-working-copy",
        ),
        pytest.param(
            lambda run_dir, phase: (run_dir / "phases" / "00" / "unexpected.bin").write_bytes(
                b"not sealed"
            ),
            "file inventory changed",
            id="file-added",
        ),
    ],
)
def test_resume_rejects_changes_after_sealing(raw_archive, tamper, message):
    config, register, _raw = raw_archive
    original = _run(config, register, "00")
    tamper(config.runs_root / original.run_id, original.phases[0])

    with pytest.raises(ResumeError, match=message):
        _resume(config, register, original.run_id)


def test_resume_discards_partial_stage_and_restarts_only_incomplete_phase(raw_archive, monkeypatch):
    class InterruptedPhase(_LiteralPhase):
        attempts = 0

        def run(self, ctx):
            type(self).attempts += 1
            output = ctx.phase_dir("00") / "result.csv"
            output.write_text(
                "partial" if type(self).attempts == 1 else "complete", encoding="utf-8"
            )
            if type(self).attempts == 1:
                raise RuntimeError("interrupted")
            return PhaseResult("00", status="ok", outputs=[output])

    _register_only(monkeypatch, InterruptedPhase())
    config, register, _tmp = raw_archive
    first = _run(config, register, "00", run_id="interrupted-run")
    run_dir = config.runs_root / first.run_id
    assert first.phases[0].status == "error"
    assert not first.phases[0].output_artifacts
    assert not (run_dir / "phases" / "00").exists()
    assert (run_dir / "staging" / "00" / "result.csv").read_text() == "partial"

    resumed = _resume(config, register, first.run_id)

    assert InterruptedPhase.attempts == 2
    assert len(resumed.phases) == 1
    assert resumed.phases[0].status == "ok"
    assert (run_dir / "phases" / "00" / "result.csv").read_text() == "complete"
    assert not (run_dir / "staging" / "00").exists()


def test_phase_ingest_failures_are_preserved_in_manifest_and_resume(raw_archive, monkeypatch):
    from mining_pipeline.core.datasets.ingestion import IngestFailure

    class AccountingPhase(_LiteralPhase):
        def ingest_failures(self):
            return (
                IngestFailure(
                    source=Path("broken.xlsx"),
                    input_kind="workbook",
                    stage="parse",
                    error="invalid workbook",
                ),
            )

    _register_only(monkeypatch, AccountingPhase())
    config, register, _tmp = raw_archive
    result = _run(config, register, "00")

    assert result.phases[0].ingest_failures == [
        {
            "source": "broken.xlsx",
            "input_kind": "workbook",
            "stage": "parse",
            "layer": None,
            "error": "invalid workbook",
        }
    ]
    assert _resume(config, register, result.run_id).as_dict() == result.as_dict()


@pytest.mark.parametrize(
    "relative",
    ["config/methodology/execution_policy.json", "operator-notes/notes.txt"],
    ids=["methodology-shadow", "operator-notes"],
)
def test_resume_ignores_project_files_the_runner_does_not_load(project, relative):
    config, register, _tmp = project
    path = config.base_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("version: 1\n", encoding="utf-8")
    original = _run(config, register, "00", dry_run=True)
    path.write_text("version: 2\n", encoding="utf-8")

    resumed = _resume(config, register, original.run_id, dry_run=True)
    assert resumed.run_id == original.run_id


@pytest.mark.parametrize("drift", ["methodology-bytes", "execution-environment"])
def test_resume_rejects_identity_drift(project, monkeypatch, drift):
    config, register, _tmp = project
    original = _run(config, register, "00", dry_run=True)
    if drift == "methodology-bytes":
        read = pipeline_module.methodology_resource_bytes
        monkeypatch.setattr(
            pipeline_module,
            "methodology_resource_bytes",
            lambda name: read(name) + (b"\n# changed" if name == "execution_policy.json" else b""),
        )
    else:
        changed = dict(original.execution_environment) | {"package:rasterio": "changed"}
        monkeypatch.setattr(pipeline_module, "execution_environment", lambda: changed)

    with pytest.raises(ResumeError, match="resume identity differs"):
        _resume(config, register, original.run_id, dry_run=True)


def test_initial_manifest_exists_before_first_phase_side_effect(raw_archive, monkeypatch):
    class ManifestObservingPhase(_LiteralPhase):
        def run(self, ctx):
            data = json.loads((ctx.run_dir / "run_manifest.json").read_text(encoding="utf-8"))
            assert data["run_id"] == ctx.run_id
            assert data["phases"] == []
            return super().run(ctx)

    _register_only(monkeypatch, ManifestObservingPhase())
    config, register, _tmp = raw_archive

    assert _run(config, register, "00").phases[0].status == "ok"
