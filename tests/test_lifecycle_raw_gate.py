"""Real runs check the registered raw archive before any phase writes a product."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mining_pipeline.core.datasets import registers
from mining_pipeline.core.datasets.raw_guard import RawIntegrityError
from mining_pipeline.core.datasets.run_records import SourcePhaseBinding
from mining_pipeline.core.execution_policy import (
    AuthorizationAction,
    ExecutionAuthorization,
    ExecutionMode,
    ExecutionPolicyError,
)
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.engine.workflows.operations import OperationPhase
from mining_pipeline.phases.base import PhaseResult
from mining_pipeline.pipeline import MissingRawDataError, run_pipeline
from tests.helpers.runs import passing_report


def _identity(checksums: dict[str, str]) -> str:
    """Canonical archive identity: SHA-256 of the sorted, compact JSON path -> digest map."""

    payload = json.dumps(checksums, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _write_authorization(
    config, name: str, **values: object
) -> tuple[Path, ExecutionAuthorization]:
    record = ExecutionAuthorization.create(
        actor="data-custodian-test",
        authorization_reference=f"TEST-{name.upper()}",
        reason="Synthetic test record for an exact, scoped execution decision.",
        recorded_at=datetime.now(UTC) - timedelta(seconds=5),
        resulting_permitted_mode=ExecutionMode.AUTOMATED,
        **values,
    )
    path = config.base_dir / f"{name}.json"
    path.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return path, record


def _baseline_register(config, run_id: str) -> dict[str, str]:
    return registers.read_checksum_register_csv(
        config.runs_root / run_id / "phases" / "00" / "SHA-256_Checksum_Register.csv"
    )


def _refused_manifest(config, *known: str) -> dict[str, object]:
    candidates = [
        path
        for path in config.runs_root.glob("*/run_manifest.json")
        if path.parent.name not in known
    ]
    assert len(candidates) == 1
    return json.loads(candidates[0].read_text(encoding="utf-8"))


def _tamper_archived_raster(config, raw_root: Path, run_id: str) -> tuple[str, bytes]:
    baseline = _baseline_register(config, run_id)
    relative = next(item for item in sorted(baseline) if item.endswith(".tif"))
    payload = b"TAMPERED CONTENT"
    (raw_root / relative).write_bytes(payload)
    return relative, payload


def test_changed_archived_source_stops_the_next_real_run(raw_archive):
    config, register, raw_root = raw_archive
    baseline = run_pipeline(config, register, only=["00"])
    assert not baseline.error
    _tamper_archived_raster(config, raw_root, baseline.run_id)

    with pytest.raises(RawIntegrityError, match="Raw integrity check failed"):
        run_pipeline(config, register, only=["00"])

    refused = _refused_manifest(config, baseline.run_id)
    assert str(refused["error"]).startswith("RawIntegrityError")
    assert refused["phases"] == []


def test_exact_scoped_identity_transition_admits_the_changed_archive(raw_archive):
    config, register, raw_root = raw_archive
    baseline = run_pipeline(config, register, only=["00"])
    relative, payload = _tamper_archived_raster(config, raw_root, baseline.run_id)
    old = _baseline_register(config, baseline.run_id)
    new = {**old, relative: hashlib.sha256(payload).hexdigest()}
    path, record = _write_authorization(
        config,
        "raw-transition",
        action=AuthorizationAction.RAW_IDENTITY_TRANSITION,
        subject="raw-archive",
        old_identity_sha256=_identity(old),
        new_identity_sha256=_identity(new),
        scope_phase_ids=("00",),
        validity="until-superseded",
    )

    manifest = run_pipeline(config, register, only=["00"], authorization_paths=[path])

    assert not manifest.error
    assert manifest.phases[0].status == "ok"
    assert manifest.used_authorization_ids == [record.authorization_id]
    assert manifest.phases[0].authorization_ids == [record.authorization_id]
    assert [(item.phase_id, item.source_run_id) for item in manifest.source_phases] == [
        ("00", baseline.run_id)
    ]
    reloaded = load_run_manifest(RunLayout(config.runs_root, manifest.run_id))
    assert reloaded.authorizations == [record]
    assert _baseline_register(config, manifest.run_id)[relative] == new[relative]


def test_transition_for_another_identity_does_not_admit_the_archive(raw_archive):
    config, register, raw_root = raw_archive
    baseline = run_pipeline(config, register, only=["00"])
    _tamper_archived_raster(config, raw_root, baseline.run_id)
    old = _baseline_register(config, baseline.run_id)
    path, _record = _write_authorization(
        config,
        "wrong-transition",
        action=AuthorizationAction.RAW_IDENTITY_TRANSITION,
        subject="raw-archive",
        old_identity_sha256=_identity(old),
        new_identity_sha256="0" * 64,
        scope_phase_ids=("00",),
        validity="until-superseded",
    )

    with pytest.raises(RawIntegrityError):
        run_pipeline(config, register, only=["00"], authorization_paths=[path])


def test_inapplicable_authorization_is_refused_before_processing(raw_archive):
    config, register, _raw = raw_archive
    path, record = _write_authorization(
        config,
        "unused-transition",
        action=AuthorizationAction.RAW_IDENTITY_TRANSITION,
        subject="raw-archive",
        old_identity_sha256="1" * 64,
        new_identity_sha256="2" * 64,
        scope_phase_ids=("00",),
        validity="until-superseded",
    )

    with pytest.raises(ExecutionPolicyError, match="not applicable"):
        run_pipeline(config, register, only=["00"], authorization_paths=[path])

    refused = _refused_manifest(config)
    assert record.authorization_id in str(refused["error"])
    assert refused["phases"] == []


def test_unregistered_raw_files_do_not_change_the_archive_identity(raw_archive):
    config, register, raw_root = raw_archive
    baseline = run_pipeline(config, register, only=["00"])
    export = raw_root / "processed_exports" / "derived_grid.bin"
    export.parent.mkdir()
    export.write_bytes(b"a processed export is not a registered observation")

    manifest = run_pipeline(config, register, only=["00"])

    assert not manifest.error
    assert manifest.source_phases[0].source_run_id == baseline.run_id


def test_unacknowledged_missing_raw_input_stops_the_real_run(raw_archive):
    config, register, raw_root = raw_archive
    boundary = next(item for item in register if item.no == config.boundary.input_no)
    (raw_root / boundary.evidence_group / boundary.filename).unlink()

    with pytest.raises(MissingRawDataError, match=re.escape(boundary.filename)):
        run_pipeline(config, register, only=["00"])

    refused = _refused_manifest(config)
    assert str(refused["error"]).startswith("MissingRawDataError")
    assert refused["finished_at"]
    assert refused["phases"] == []


def test_data_gap_acknowledgement_records_the_gap_and_its_basis(raw_archive):
    config, register, raw_root = raw_archive
    boundary = next(item for item in register if item.no == config.boundary.input_no)
    (raw_root / boundary.evidence_group / boundary.filename).unlink()
    recorded = datetime.now(UTC) - timedelta(seconds=5)
    path, record = _write_authorization(
        config,
        "boundary-gap",
        action=AuthorizationAction.DATA_GAP_ACKNOWLEDGEMENT,
        subject=f"raw-input:{boundary.filename}",
        scope_phase_ids=("00",),
        validity="until-expiry",
        expires_at=recorded + timedelta(days=1),
    )

    manifest = run_pipeline(config, register, only=["00"], authorization_paths=[path])

    assert not manifest.error
    phase = manifest.phases[0]
    assert phase.status == "ok"
    assert phase.authorization_ids == [record.authorization_id]
    assert manifest.used_authorization_ids == [record.authorization_id]
    documented = phase.facts["documented_gaps"]
    assert isinstance(documented, list) and boundary.filename in documented
    missing = phase.facts["missing_inputs"]
    assert isinstance(missing, list) and boundary.filename not in missing
    assert any(
        boundary.filename in warning and "acknowledged raw input gap" in warning
        for warning in manifest.warnings
    )


def test_manifest_acknowledged_gap_is_reported_as_a_run_warning(raw_archive):
    config, register, raw_root = raw_archive
    eula = next(item for item in register if item.filename == "KOMPSATEULAForm_3.1.pdf")
    (raw_root / eula.evidence_group / eula.filename).unlink()

    manifest = run_pipeline(config, register, only=["00"])

    assert not manifest.error
    assert any(
        "acknowledged data gap" in warning and eula.filename in warning
        for warning in manifest.warnings
    )


def _operation_spec(config, source, workflow):
    spec = config.base_dir / "archive-operation.json"
    if workflow == "drilling.calculate":
        native = config.base_dir / "drill-inputs.json"
        native.write_text(
            json.dumps(
                {
                    "terrain": str(source),
                    "grid": {"extent": str(source)},
                    "holes": {
                        "historical": {
                            "register_workbook": str(source),
                            "map_positions": [],
                            "field_controls": {"path": str(source)},
                        }
                    },
                    "geology": {"map": {"path": str(source)}},
                }
            ),
            encoding="utf8",
        )
        invocation = {"source_spec": str(native)}
    else:
        invocation = {"inputs": {"samples": str(source)}}
    spec.write_text(json.dumps(invocation), encoding="utf8")
    return spec


@pytest.fixture
def scientific_calls(monkeypatch):
    calls = []

    def run(self, ctx):
        calls.append(self.operation.id)
        output = ctx.phase_dir(self.id) / "result.csv"
        output.write_text("validated lifecycle\n", encoding="utf8")
        return PhaseResult(self.id, status="ok", outputs=[output])

    monkeypatch.setattr(OperationPhase, "run", run)
    monkeypatch.setattr(OperationPhase, "qaqc", lambda self, ctx: passing_report(self))
    return calls


@pytest.mark.parametrize("workflow", ["interpretation.fractionation", "drilling.calculate"])
def test_operation_refuses_changed_raw_before_scientific_processing(
    raw_archive, scientific_calls, workflow
):
    config, register, raw_root = raw_archive
    baseline = run_pipeline(config, register, only=["00"])
    relative, _ = _tamper_archived_raster(config, raw_root, baseline.run_id)
    spec = _operation_spec(config, raw_root / relative, workflow)

    with pytest.raises(RawIntegrityError, match="Raw integrity check failed"):
        run_pipeline(config, register, workflow=workflow, spec=spec)

    assert scientific_calls == []
    refused = _refused_manifest(config, baseline.run_id)
    assert refused["phases"] == []
    source_phases = refused["source_phases"]
    assert isinstance(source_phases, list)
    source_phase = SourcePhaseBinding.model_validate(source_phases[0])
    assert source_phase.source_run_id == baseline.run_id


@pytest.mark.parametrize(
    ("workflow", "phase_id"), [("interpretation.fractionation", "07"), ("drilling.calculate", "11")]
)
def test_operation_accepts_only_exact_transition_scoped_to_its_owning_phase(
    raw_archive, scientific_calls, workflow, phase_id
):
    config, register, raw_root = raw_archive
    baseline = run_pipeline(config, register, only=["00"])
    relative, payload = _tamper_archived_raster(config, raw_root, baseline.run_id)
    old = _baseline_register(config, baseline.run_id)
    new = {**old, relative: hashlib.sha256(payload).hexdigest()}
    authorization, record = _write_authorization(
        config,
        "operation-transition",
        action=AuthorizationAction.RAW_IDENTITY_TRANSITION,
        subject="raw-archive",
        old_identity_sha256=_identity(old),
        new_identity_sha256=_identity(new),
        scope_phase_ids=(phase_id,),
        validity="until-superseded",
    )
    spec = _operation_spec(config, raw_root / relative, workflow)
    manifest = run_pipeline(
        config,
        register,
        workflow=workflow,
        spec=spec,
        input_phase_runs={"00": baseline.run_id},
        authorization_paths=[authorization],
    )

    assert not manifest.error
    assert scientific_calls == [workflow]
    assert manifest.used_authorization_ids == [record.authorization_id]
    assert manifest.phases[0].authorization_ids == [record.authorization_id]
    assert manifest.source_phases[0].source_run_id == baseline.run_id
    assert _baseline_register(config, baseline.run_id) == old
    load_run_manifest(RunLayout(config.runs_root, manifest.run_id))
    resumed = run_pipeline(
        config,
        register,
        workflow=workflow,
        spec=spec,
        run_id=manifest.run_id,
        resume=True,
        authorization_paths=[authorization],
    )
    assert resumed.as_dict() == manifest.as_dict()
    assert scientific_calls == [workflow]


@pytest.mark.parametrize("workflow", ["interpretation.fractionation", "drilling.calculate"])
def test_new_project_operation_without_an_archive_baseline_can_run(
    raw_archive, scientific_calls, workflow
):
    config, register, raw_root = raw_archive
    record = next(item for item in register if item.file_type == "raster")
    source = raw_root / record.evidence_group / record.filename
    spec = _operation_spec(config, source, workflow)

    manifest = run_pipeline(config, register, workflow=workflow, spec=spec)

    assert not manifest.error
    assert scientific_calls == [workflow]
    assert not manifest.source_phases


def test_derived_only_operation_does_not_depend_on_archive_integrity(raw_archive, scientific_calls):
    config, register, raw_root = raw_archive
    baseline = run_pipeline(config, register, only=["00"])
    relative, _ = _tamper_archived_raster(config, raw_root, baseline.run_id)
    source = config.base_dir / "derived.tif"
    source.write_bytes((raw_root / relative).read_bytes())
    spec = _operation_spec(config, source, "interpretation.fractionation")

    manifest = run_pipeline(config, register, workflow="interpretation.fractionation", spec=spec)

    assert not manifest.error
    assert scientific_calls == ["interpretation.fractionation"]
    assert not manifest.source_phases


def test_missing_raw_operation_input_keeps_its_baseline_guard(raw_archive, scientific_calls):
    config, register, raw_root = raw_archive
    baseline = run_pipeline(config, register, only=["00"])
    relative = next(
        path for path in _baseline_register(config, baseline.run_id) if path.endswith(".tif")
    )
    source = raw_root / relative
    source.unlink()
    spec = _operation_spec(config, source, "interpretation.fractionation")

    with pytest.raises(RawIntegrityError, match="Raw integrity check failed"):
        run_pipeline(config, register, workflow="interpretation.fractionation", spec=spec)

    assert scientific_calls == []
