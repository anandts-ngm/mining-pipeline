"""The runner: identity, staging, gates, sealing, resume and the run manifest."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

import mining_pipeline.pipeline as pipeline_module
from mining_pipeline.core.datasets.run_records import RunStorageError
from mining_pipeline.core.gates import GateDecision, GateStatus, evaluate_gate
from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.engine.run_context import PhaseResult
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.engine.workflows.operations import OperationPhase
from mining_pipeline.pipeline import ResumeError, run_pipeline
from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation, write_literal_output


@pytest.fixture
def literal(project, monkeypatch):
    """The project and the invocation of a literal operation with one known output."""

    config, register, work = project
    return config, register, literal_operation(monkeypatch, work)


def _run(config, register, spec, **options):
    return run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec, **options)


def _resume(config, register, spec, run_id, **options):
    return _run(config, register, spec, run_id=run_id, resume=True, **options)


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


def _qaqc_with(*decisions):
    def qaqc(self, ctx):  # noqa: ARG001
        report = QAQCReport(self.id, self.name)
        for index, decision in enumerate(decisions):
            report.add(f"Synthetic check {index}", "Must pass", decision=decision)
        return report

    return qaqc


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
def test_the_reader_rejects_a_forged_run_manifest(project, monkeypatch, keys, value, message):
    config, register, work = project
    spec = literal_operation(monkeypatch, work, qaqc=_qaqc_with(Decision.PASS, Decision.PENDING))
    source = _run(config, register, spec)
    _edit_manifest(config, source.run_id, lambda data: _set_nested(data, keys, value))

    with pytest.raises(RunStorageError, match=message):
        load_run_manifest(RunLayout(config.runs_root, source.run_id))


def test_resume_rejects_incoherent_v3_phase_state(literal):
    config, register, spec = literal
    source = _run(config, register, spec)
    _edit_manifest(
        config,
        source.run_id,
        lambda data: _set_nested(data, ("phases", 0, "advance_allowed"), False),
    )

    with pytest.raises(ResumeError, match=_INCOHERENT_V3):
        _resume(config, register, spec, source.run_id)


def test_an_unknown_operation_creates_no_run_dir(literal):
    # An unknown operation must fail before the run dir and logger are created.
    config, register, spec = literal
    with pytest.raises(ValueError, match="unknown scientific workflow"):
        run_pipeline(config, register, workflow="phase.00", spec=spec, dry_run=True)
    assert not list(config.runs_root.glob("*")), "orphan run dir created for an unknown operation"


@pytest.mark.parametrize("edited", ["invocation", "native_spec"])
def test_a_declaration_edited_after_its_read_is_refused_before_the_run(
    project, monkeypatch, edited
):
    """The operation read one file and the snapshot hashed another, so the run computed with
    bytes it never sealed (REP-07): an edit between the two reads is refused."""

    config, register, work = project
    native = work / "native.json"
    native.write_text(json.dumps({"cutoff": 1}), encoding="utf-8")
    spec = literal_operation(monkeypatch, work)
    document = {**json.loads(spec.read_text("utf-8")), "source_spec": native.name}
    spec.write_text(json.dumps(document), encoding="utf-8")
    assert not _run(config, register, spec).as_dict()["error"]
    environment = pipeline_module.execution_environment

    def edit_then_describe(*args, **kwargs):
        if edited == "invocation":
            # Formatting alone: the meaning is the same, the sealed bytes would not be.
            spec.write_text(json.dumps(document, indent=2), encoding="utf-8")
        else:
            native.write_text(json.dumps({"cutoff": 2}), encoding="utf-8")
        return environment(*args, **kwargs)

    monkeypatch.setattr(pipeline_module, "execution_environment", edit_then_describe)
    result = _run(config, register, spec, run_id="edited-declaration")

    stored = result.as_dict()
    assert "changed after the operation read it" in stored["error"]
    assert stored["phases"][0]["status"] == "error"
    assert not (config.runs_root / "edited-declaration" / "phases" / "02").exists()


def test_uninventoried_inputs_leave_a_complete_inspectable_failure_record(literal, monkeypatch):
    def unreadable(self):  # noqa: ARG001
        raise OSError("synthetic unreadable input folder")

    monkeypatch.setattr(OperationPhase, "input_candidates", unreadable)
    config, register, spec = literal

    result = _run(config, register, spec)

    (path,) = config.runs_root.glob("*/run_manifest.json")
    assert not (path.parent / "phases" / "02").exists()
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["finished_at"] and "could not be inventoried" in stored["error"]
    assert stored == result.as_dict()
    assert stored["phases"][0]["status"] == "error"
    (entry,) = stored["input_snapshots"][0]["entries"]
    assert entry["status"] == "failed" and "synthetic unreadable input folder" in entry["reason"]


def _startup_failures():
    from mining_pipeline.core.datasets.code_identity import CodeIdentityError
    from mining_pipeline.engine.input_snapshot import InputSnapshotError

    return [
        pytest.param(
            "_input_snapshot",
            InputSnapshotError("synthetic snapshot failure"),
            [],
            id="input-snapshot",
        ),
        pytest.param(
            "_code_identity",
            CodeIdentityError("synthetic code identity failure"),
            ["02"],
            id="code-identity",
        ),
    ]


@pytest.mark.parametrize(("target", "error", "snapshot_phases"), _startup_failures())
def test_startup_failure_closes_logger_and_records_manifest(
    literal, monkeypatch, target, error, snapshot_phases
):
    config, register, spec = literal
    run_id = "startup-failure"

    def fail(*args, **kwargs):  # noqa: ARG001
        raise error

    monkeypatch.setattr(pipeline_module, target, fail)
    with pytest.raises(type(error), match=str(error)):
        _run(config, register, spec, dry_run=True, run_id=run_id)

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
def test_unrecordable_startup_cleanup_preserves_unrelated_files(literal, monkeypatch, unrelated):
    from mining_pipeline.engine.input_snapshot import InputSnapshotError

    config, register, spec = literal
    run_id = "unrecordable-startup-failure"

    def fail_snapshot(*args, **kwargs):  # noqa: ARG001
        if unrelated:
            (config.runs_root / run_id / "preserve.txt").write_text("unrelated", encoding="utf-8")
        raise InputSnapshotError("synthetic snapshot failure")

    def fail_manifest(*args, **kwargs):  # noqa: ARG001
        raise OSError("synthetic manifest write failure")

    monkeypatch.setattr(pipeline_module, "_input_snapshot", fail_snapshot)
    monkeypatch.setattr(pipeline_module, "_write_manifest", fail_manifest)
    with pytest.raises(InputSnapshotError, match="synthetic snapshot failure"):
        _run(config, register, spec, dry_run=True, run_id=run_id)

    if unrelated:
        assert (config.runs_root / run_id / "preserve.txt").read_text("utf-8") == "unrelated"
    else:
        assert not (config.runs_root / run_id).exists()
    assert pipeline_module.logging.getLogger("mining_pipeline").handlers == []


def test_an_interrupted_manifest_write_leaves_the_previous_manifest_whole(literal, monkeypatch):
    from mining_pipeline.core.datasets import atomic

    config, register, spec = literal
    manifest = _run(config, register, spec)
    layout = RunLayout(config.runs_root, manifest.run_id)
    before = layout.manifest_path.read_bytes()
    manifest.warnings.append("a change the interrupted write would have recorded")

    def interrupted(source, target):  # noqa: ARG001
        raise OSError("synthetic interruption before the replacement")

    with monkeypatch.context() as interruption:
        interruption.setattr(atomic.os, "replace", interrupted)
        with pytest.raises(OSError, match="synthetic interruption"):
            pipeline_module._write_manifest(layout, manifest)

    assert layout.manifest_path.read_bytes() == before
    assert sorted(path.name for path in layout.run_dir.iterdir() if path.is_file()) == [
        "run_manifest.json"
    ]
    pipeline_module._write_manifest(layout, manifest)
    assert load_run_manifest(layout).warnings == manifest.warnings


def test_resume_startup_validation_failure_preserves_manifest_and_closes_logger(
    literal, monkeypatch
):
    config, register, spec = literal
    original = _run(config, register, spec, dry_run=True)
    manifest_path = config.runs_root / original.run_id / "run_manifest.json"
    recorded_manifest = manifest_path.read_bytes()

    def fail_resume_validation(*args, **kwargs):  # noqa: ARG001
        raise ResumeError("synthetic resume validation failure")

    monkeypatch.setattr(pipeline_module, "load_run_manifest", fail_resume_validation)
    with pytest.raises(ResumeError, match="synthetic resume validation failure"):
        _resume(config, register, spec, original.run_id, dry_run=True)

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
    report = QAQCReport("02", "Test")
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


def test_dry_run_snapshots_inputs_and_writes_no_scientific_products(project, monkeypatch):
    config, register, work = project
    spec = literal_operation(monkeypatch, work, inputs={"boundary": str(work / "absent.gpkg")})
    manifest = _run(config, register, spec, dry_run=True)
    run_dir = config.runs_root / manifest.run_id
    data = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    assert data["dry_run"] is True
    assert data["manifest_format_version"] == "4.0.0"
    assert data["selected_phases"] == ["02"]
    assert data["workflow"]["id"] == LITERAL_WORKFLOW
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
    assert any("absent.gpkg" in warning for warning in manifest.warnings)


def test_a_sealed_run_records_every_output_and_review_items_as_data_gaps(project, monkeypatch):
    from mining_pipeline.core.datasets.run_artifacts import sha256_file

    config, register, work = project
    spec = literal_operation(monkeypatch, work, qaqc=_qaqc_with(Decision.PASS, Decision.PENDING))
    manifest = _run(config, register, spec)
    phase = manifest.phases[0]
    assert not manifest.error and manifest.stopped_at == ""
    assert phase.qaqc_passed is True
    assert phase.qaqc_pending is True
    assert phase.gate_status == "go"
    assert phase.gate_provisional is True
    assert phase.evidence_status == "data_gap"
    assert phase.advance_allowed is True

    qaqc_outputs = [path for path in phase.outputs if path.endswith("_Phase02_QAQC_Log.xlsx")]
    assert len(qaqc_outputs) == 1
    artifacts = {artifact.path: artifact for artifact in phase.output_artifacts}
    assert qaqc_outputs[0] in artifacts
    assert "phases/02/literal.csv" in artifacts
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
    assert written["ingest_failures"] == []
    assert written["outputs"] == phase.outputs
    assert written["output_artifacts"] == [
        artifact.model_dump(mode="json") for artifact in phase.output_artifacts
    ]
    assert written["sealed_files"] == [
        artifact.model_dump(mode="json") for artifact in phase.sealed_files
    ]
    assert set(artifacts) <= {artifact.path for artifact in phase.sealed_files}
    assert manifest.source_phases == [] and manifest.authorizations == []
    assert set(manifest.execution_identity) == {
        "input_register_sha256",
        "project_configuration_sha256",
        "methodology_contract_sha256",
        "code_version",
        "environment_sha256",
        "parameters_sha256",
        "execution_policy_sha256",
        "phase_inputs_sha256",
        "workflow_sha256",
        "workflow_code_sha256",
    }


def test_historical_run_manifest_is_readable_but_execution_requires_a_new_run(literal):
    config, register, spec = literal
    original = _run(config, register, spec)

    def downgrade(data):
        data["manifest_format_version"] = "2.0.0"
        data["execution_identity"].pop("environment_sha256")
        for key in (
            "execution_environment",
            "execution_policy",
            "authorizations",
            "used_authorization_ids",
            "input_snapshots",
            "workflow",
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
        _resume(config, register, spec, original.run_id)


def test_public_runner_takes_one_operation_and_no_generic_scientific_override():
    from inspect import signature

    parameters = signature(run_pipeline).parameters
    assert "override" not in parameters
    assert {"workflow", "spec"} <= set(parameters)
    assert not {"only", "from_", "to", "input_phase_runs", "authorization_paths"} & set(parameters)


def test_automated_mode_does_not_hide_deterministic_qaqc_failures(project, monkeypatch):
    config, register, work = project
    spec = literal_operation(monkeypatch, work, qaqc=_qaqc_with(Decision.FAIL))
    manifest = _run(config, register, spec)

    assert manifest.stopped_at == "02"
    assert "deterministic QA/QC failed" in manifest.error
    assert manifest.phases[0].gate_status == GateStatus.BLOCKED.value
    assert manifest.phases[0].gate_overridden is False
    assert not manifest.phases[0].outputs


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


def test_default_run_ids_are_uuidv7_and_distinct_in_the_same_second():
    from mining_pipeline.engine.storage.run_storage import generate_run_id

    instant = datetime(2026, 7, 22, 8, 0, tzinfo=UTC)
    first = generate_run_id(now=instant, entropy="0" * 32)
    second = generate_run_id(now=instant, entropy="0" * 31 + "1")

    assert first != second
    assert uuid.UUID(first).version == 7
    assert uuid.UUID(second).version == 7


def test_project_execution_lock_rejects_a_second_writer(literal):
    from mining_pipeline.engine.storage.run_storage import ExecutionLockError, ProjectExecutionLock

    config, register, spec = literal
    with ProjectExecutionLock(config.runs_root, "first-run"):
        with pytest.raises(ExecutionLockError, match="first-run .* is still running") as caught:
            _run(config, register, spec, dry_run=True, run_id="second-run")
        assert str(config.runs_root / ".pipeline.lock") in str(caught.value)
    assert not (config.runs_root / "second-run").exists()


def test_resume_of_completed_run_verifies_and_does_not_repeat_outputs(literal):
    config, register, spec = literal
    original = _run(config, register, spec)
    run_dir = config.runs_root / original.run_id
    artifact = run_dir / original.phases[0].output_artifacts[0].path
    before_bytes = artifact.read_bytes()
    before_manifest = (run_dir / "run_manifest.json").read_bytes()

    resumed = _resume(config, register, spec, original.run_id)

    assert resumed.as_dict() == original.as_dict()
    assert artifact.read_bytes() == before_bytes
    assert (run_dir / "run_manifest.json").read_bytes() == before_manifest


def test_resume_repairs_completed_bookkeeping_without_repeating_the_operation(literal, monkeypatch):
    config, register, spec = literal
    original = _run(config, register, spec)
    _edit_manifest(
        config,
        original.run_id,
        lambda data: data.update(
            error="Previous post-seal bookkeeping was interrupted", stopped_at="02"
        ),
    )

    def never_repeat(*args, **kwargs):  # noqa: ARG001
        raise AssertionError("The completed operation must not execute again")

    monkeypatch.setattr(OperationPhase, "run", never_repeat)
    resumed = _resume(config, register, spec, original.run_id)

    assert resumed.error == ""
    assert resumed.stopped_at == ""
    assert datetime.fromisoformat(resumed.finished_at) > datetime.fromisoformat(
        original.finished_at
    )
    assert [phase.as_dict() for phase in resumed.phases] == [
        phase.as_dict() for phase in original.phases
    ]
    assert resumed.execution_identity == original.execution_identity
    assert "Resume verified a completed run; no work repeated." in (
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
            lambda run_dir, phase: (run_dir / "phases" / "02" / "unexpected.bin").write_bytes(
                b"not sealed"
            ),
            "file inventory changed",
            id="file-added",
        ),
    ],
)
def test_resume_rejects_changes_after_sealing(literal, tamper, message):
    config, register, spec = literal
    original = _run(config, register, spec)
    tamper(config.runs_root / original.run_id, original.phases[0])

    with pytest.raises(ResumeError, match=message):
        _resume(config, register, spec, original.run_id)


def test_resume_discards_partial_stage_and_restarts_the_operation(project, monkeypatch):
    attempts: list[int] = []

    def interrupted_once(operation, ctx):
        attempts.append(1)
        output = ctx.phase_dir(operation.id) / "result.csv"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("partial" if len(attempts) == 1 else "complete", encoding="utf-8")
        if len(attempts) == 1:
            raise RuntimeError("interrupted")
        return PhaseResult(operation.id, outputs=[output])

    config, register, work = project
    spec = literal_operation(monkeypatch, work, interrupted_once)
    first = _run(config, register, spec, run_id="interrupted-run")
    run_dir = config.runs_root / first.run_id
    assert first.phases[0].status == "error"
    assert not first.phases[0].output_artifacts
    assert not (run_dir / "phases" / "02").exists()
    assert (run_dir / "staging" / "02" / "result.csv").read_text() == "partial"

    resumed = _resume(config, register, spec, first.run_id)

    assert len(attempts) == 2
    assert len(resumed.phases) == 1
    assert resumed.phases[0].status == "ok"
    assert (run_dir / "phases" / "02" / "result.csv").read_text() == "complete"
    assert not (run_dir / "staging" / "02").exists()


@pytest.mark.parametrize(
    "relative",
    ["config/methodology/execution_policy.json", "operator-notes/notes.txt"],
    ids=["methodology-shadow", "operator-notes"],
)
def test_resume_ignores_project_files_the_runner_does_not_load(literal, relative):
    config, register, spec = literal
    path = config.base_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("version: 1\n", encoding="utf-8")
    original = _run(config, register, spec, dry_run=True)
    path.write_text("version: 2\n", encoding="utf-8")

    resumed = _resume(config, register, spec, original.run_id, dry_run=True)
    assert resumed.run_id == original.run_id


@pytest.mark.parametrize("drift", ["methodology-bytes", "execution-environment"])
def test_resume_rejects_identity_drift(literal, monkeypatch, drift):
    config, register, spec = literal
    original = _run(config, register, spec, dry_run=True)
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
        _resume(config, register, spec, original.run_id, dry_run=True)


def test_initial_manifest_exists_before_the_operations_first_side_effect(project, monkeypatch):
    def observe_manifest(operation, ctx):
        data = json.loads((ctx.run_dir / "run_manifest.json").read_text(encoding="utf-8"))
        assert data["run_id"] == ctx.run_id
        assert data["phases"] == []
        return write_literal_output(operation, ctx)

    config, register, work = project
    spec = literal_operation(monkeypatch, work, observe_manifest)

    assert _run(config, register, spec).phases[0].status == "ok"
