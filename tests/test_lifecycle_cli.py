"""The public CLI reports raw coverage truthfully and passes scoped authorizations through."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.execution_policy import (
    AuthorizationAction,
    ExecutionAuthorization,
    ExecutionMode,
)

runner = CliRunner()


def _config_path(config):
    return str(config.base_dir / "config" / "areas" / "buduunkhad.json")


def _validate(config):
    result = runner.invoke(app, ["validate", "--config", _config_path(config)])
    return result, json.loads(result.stdout)


def test_validate_accepts_manifest_acknowledged_gaps(raw_archive):
    config, register, raw_root = raw_archive
    eula = next(item for item in register if item.filename == "KOMPSATEULAForm_3.1.pdf")
    (raw_root / eula.evidence_group / eula.filename).unlink()

    result, report = _validate(config)

    assert result.exit_code == 0, result.output
    assert report["acknowledged_absent_inputs"] == [eula.filename]
    assert report["missing_registered_inputs"] == []


def test_validate_fails_on_unexpected_missing_inputs(raw_archive):
    config, register, raw_root = raw_archive
    boundary = next(item for item in register if item.no == config.boundary.input_no)
    (raw_root / boundary.evidence_group / boundary.filename).unlink()

    result, report = _validate(config)

    assert result.exit_code == 1
    assert report["missing_registered_inputs"] == [boundary.filename]


def test_validate_reports_manifest_size_mismatches(raw_archive):
    config, _register, _raw = raw_archive

    _result, report = _validate(config)

    coverage = report["manifest_coverage"]
    assert coverage["entries"] > 0
    assert coverage["present"] > 0
    mismatch = coverage["size_mismatch"]
    assert mismatch, "synthetic placeholders differ in size from the recorded archive"
    first = mismatch[0]
    assert set(first) == {"filename", "manifest_size_bytes", "local_size_bytes"}
    assert first["manifest_size_bytes"] != first["local_size_bytes"]


def test_run_loads_scoped_authorization_records(raw_archive):
    config, _register, _raw = raw_archive
    record = ExecutionAuthorization.create(
        action=AuthorizationAction.RAW_IDENTITY_TRANSITION,
        actor="data-custodian-test",
        authorization_reference="TEST-CLI-001",
        reason="Synthetic record that no archive change requires.",
        subject="raw-archive",
        old_identity_sha256="1" * 64,
        new_identity_sha256="2" * 64,
        recorded_at=datetime.now(UTC) - timedelta(seconds=5),
        scope_phase_ids=("00",),
        validity="until-superseded",
        resulting_permitted_mode=ExecutionMode.AUTOMATED,
    )
    path = config.base_dir / "authorization.json"
    path.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")

    result = runner.invoke(
        app,
        ["run", "--config", _config_path(config), "--only", "00", "--authorization", str(path)],
    )

    assert result.exit_code == 2
    assert "not applicable" in result.output
    assert record.authorization_id in result.output
