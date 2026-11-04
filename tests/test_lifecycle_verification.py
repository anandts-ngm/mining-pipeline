"""A run's execution-policy binding is verified against the repository's contract."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from mining_pipeline.core.datasets.fingerprints import sha256_value
from mining_pipeline.core.datasets.run_records import RunStorageError
from mining_pipeline.core.execution_policy import (
    AuthorizationAction,
    ExecutionAuthorizationIdentity,
    ExecutionMode,
)
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.pipeline import run_pipeline
from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation


def test_policy_contract_errors_surface_as_storage_errors(project, monkeypatch):
    config, register, work = project
    spec = literal_operation(monkeypatch, work)
    source = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)
    path = config.runs_root / source.run_id / "run_manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["execution_policy"]["policy_sha256"] = "f" * 64
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(RunStorageError, match="execution-policy binding"):
        load_run_manifest(RunLayout(config.runs_root, source.run_id))


def _recorded_exception(*scope: str) -> dict[str, object]:
    """An operational exception as an older run recorded it, built without validation."""

    identity = ExecutionAuthorizationIdentity.model_construct(
        action=AuthorizationAction.OPERATIONAL_EXCEPTION,
        actor="pipeline-operator-test",
        authorization_reference="TEST-OPS-001",
        reason="Synthetic bounded operational exception.",
        subject="phase-gate:02:OPERATIONAL-EXCEPTION-02-SYNTHETIC",
        recorded_at=datetime(2026, 7, 24, tzinfo=UTC),
        scope_phase_ids=scope,
        validity="until-expiry",
        expires_at=datetime(2026, 7, 25, tzinfo=UTC),
        resulting_permitted_mode=ExecutionMode.AUTOMATED,
    )
    return {
        **identity.model_dump(mode="json"),
        "authorization_id": "exec-auth-" + sha256_value(identity),
    }


def test_a_recorded_exception_that_waives_a_non_overridable_gate_is_refused(project, monkeypatch):
    config, register, work = project
    spec = literal_operation(monkeypatch, work)
    source = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)
    layout = RunLayout(config.runs_root, source.run_id)
    original = json.loads(layout.manifest_path.read_text(encoding="utf-8"))

    def record(authorization: dict[str, object]) -> None:
        data = json.loads(json.dumps(original))
        data["authorizations"] = [authorization]
        data["used_authorization_ids"] = [authorization["authorization_id"]]
        data["phases"][0]["authorization_ids"] = [authorization["authorization_id"]]
        layout.manifest_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    record(_recorded_exception("02"))
    assert [item.scope_phase_ids for item in load_run_manifest(layout).authorizations] == [("02",)]

    record(_recorded_exception("02", "03"))
    with pytest.raises(RunStorageError, match="invalid execution authorization") as refused:
        load_run_manifest(layout)
    assert "non-overridable" in str(refused.value.__cause__)
