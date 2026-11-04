"""Runtime execution-policy contract tests and the authorization records older runs carry."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from mining_pipeline.core.execution_policy import (
    AuthorizationAction,
    ExecutionAuthorization,
    ExecutionMode,
    ExecutionPolicyError,
    OperationalExceptionControl,
    load_execution_policy,
    resolve_execution_policy,
    validate_execution_policy_binding,
)


def _authorization(**updates: object) -> ExecutionAuthorization:
    values: dict[str, object] = {
        "action": AuthorizationAction.OPERATIONAL_EXCEPTION,
        "actor": "pipeline-operator-test",
        "authorization_reference": "TEST-OPS-001",
        "reason": "Synthetic bounded operational exception.",
        "subject": "phase-gate:01:OPERATIONAL-EXCEPTION-01-HANDOFF-PACKAGE",
        "recorded_at": datetime(2026, 7, 24, tzinfo=UTC),
        "scope_phase_ids": ("01",),
        "validity": "until-expiry",
        "expires_at": datetime(2026, 7, 25, tzinfo=UTC),
        "resulting_permitted_mode": ExecutionMode.AUTOMATED,
    }
    values.update(updates)
    return ExecutionAuthorization.create(**values)


def test_execution_policy_covers_every_registered_phase_and_current_boundaries() -> None:
    registry = load_execution_policy()
    by_phase = {item.phase_id: item for item in registry.phase_policies}

    assert tuple(by_phase) == tuple(f"{value:02d}" for value in range(12)) + ("99",)
    assert all(
        by_phase[phase].default_real_mode is ExecutionMode.AUTOMATED
        for phase in ("00", "01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "99")
    )
    assert all(not policy.blocked_modes for policy in by_phase.values())
    assert not registry.operational_exception_controls
    assert not registry.pending_source_gate_rules
    assert set(registry.publication_policy.approved_source_modes) == {
        ExecutionMode.AUTOMATED,
        ExecutionMode.AUTHORITATIVE,
    }


def test_known_predecessor_policy_hash_remains_usable_when_modes_still_match() -> None:
    registry = load_execution_policy()
    current = resolve_execution_policy(["00", "01"], dry_run=False)
    historical = current.model_copy(
        update={"policy_sha256": registry.compatible_predecessor_policy_sha256s[0]}
    )

    validate_execution_policy_binding(historical, ["00", "01"], dry_run=False)


def test_policy_rejects_unimplemented_authoritative_modes() -> None:
    with pytest.raises(ExecutionPolicyError, match="does not implement authoritative"):
        resolve_execution_policy(
            ["03"],
            dry_run=False,
            requested_modes={"03": ExecutionMode.AUTHORITATIVE},
        )
    with pytest.raises(ExecutionPolicyError, match="does not implement authoritative"):
        resolve_execution_policy(
            ["05"],
            dry_run=False,
            requested_modes={"05": ExecutionMode.AUTHORITATIVE},
        )


def test_dry_run_is_scaffold_only() -> None:
    binding = resolve_execution_policy(["00", "04", "99"], dry_run=True)
    assert {item.execution_mode for item in binding.phase_modes} == {ExecutionMode.SCAFFOLD}
    with pytest.raises(ExecutionPolicyError, match="dry runs permit scaffold mode only"):
        resolve_execution_policy(
            ["04"],
            dry_run=True,
            requested_modes={"04": ExecutionMode.LEGACY_COMPARATOR},
        )


def test_a_recorded_authorization_is_bound_to_its_identity() -> None:
    record = _authorization()
    tampered = record.model_dump(mode="json") | {"reason": "changed"}
    with pytest.raises(ValueError, match="does not match its identity fields"):
        ExecutionAuthorization.model_validate(tampered)
    assert ExecutionAuthorization.model_validate(record.model_dump(mode="json")) == record


def test_operational_exception_must_expire() -> None:
    with pytest.raises(ValueError, match="must expire"):
        _authorization(validity="until-superseded", expires_at=None)


@pytest.mark.parametrize("phase_id", ["00", "03", "04", "05"])
def test_raw_scientific_comparator_and_flight_gates_cannot_be_waived(phase_id) -> None:
    """Their phases are retired, but a policy control or an authorization may still name them."""

    with pytest.raises(ValueError, match="non-overridable"):
        OperationalExceptionControl(
            control_id=f"OPERATIONAL-EXCEPTION-{phase_id}-SYNTHETIC",
            phase_id=phase_id,
            qaqc_items=("Synthetic item",),
            permitted_modes=(ExecutionMode.AUTOMATED,),
        )
    with pytest.raises(ValueError, match="non-overridable"):
        _authorization(
            subject=f"phase-gate:{phase_id}:OPERATIONAL-EXCEPTION-{phase_id}-SYNTHETIC",
            scope_phase_ids=(phase_id,),
        )
    with pytest.raises(ValueError, match="non-overridable"):
        _authorization(scope_phase_ids=("01", phase_id))
    with pytest.raises(ValueError, match="non-overridable"):
        _authorization(subject=f"phase-gate:{phase_id}:OPERATIONAL-EXCEPTION-{phase_id}-SYNTHETIC")


def test_an_ordinary_gate_may_still_be_waived() -> None:
    OperationalExceptionControl(
        control_id="OPERATIONAL-EXCEPTION-01-SYNTHETIC",
        phase_id="01",
        qaqc_items=("Synthetic item",),
        permitted_modes=(ExecutionMode.AUTOMATED,),
    )
    assert _authorization().scope_phase_ids == ("01",)
