"""Qualification flags cannot override explicitly recorded model failures."""

import pytest

from mining_pipeline.core.model_support import ModelSupport


def _fields(**updates):
    return {
        "fit_status": "MVI FIT_TARGET_REACHED",
        "doi_state": "not_estimated",
        "decision_use": "eligible",
        "decision_basis": "Fitted model; vector depth support is unassessed.",
        **updates,
    }


@pytest.mark.parametrize(
    "status",
    [
        "MVI MISFIT_ABOVE_TARGET",
        "scalar susceptibility ITERATION_LIMIT (derived from the recorded misfit and iteration count)",
        "DC FIT_TARGET_REACHED; IP INVALID_NUMERICS",
        "DC INVALID_NUMERICS; IP FIT_TARGET_REACHED",
        "MVI FIT_REJECTED",
        "MVI misfit_above_target",
    ],
)
def test_eligible_flag_cannot_override_known_failed_fit(status):
    original = _fields(fit_status=status)
    result = ModelSupport.from_fields(original)
    assert not result.eligible
    assert result.decision_use == "diagnostic_only"
    assert result.fit_status == status
    assert result.doi_state == "not_estimated"
    assert original["decision_basis"] in result.decision_basis
    assert "contradict" in result.decision_basis.lower()
    assert "fit" in result.decision_basis.lower()


@pytest.mark.parametrize("doi", ["failed", "FAILED", "unrecorded", "unknown", "unavailable"])
def test_eligible_flag_cannot_override_failed_or_unknown_doi(doi):
    result = ModelSupport.from_fields(_fields(doi_state=doi))
    assert not result.eligible
    assert result.doi_state == doi
    assert "doi" in result.decision_basis.lower()
    assert "contradict" in result.decision_basis.lower()


@pytest.mark.parametrize("status", ["UNRECORDED", "MVI UNRECORDED", "FIT_UNKNOWN"])
def test_unrecorded_fit_does_not_establish_eligible_model_support(status):
    result = ModelSupport.from_fields(_fields(fit_status=status))
    assert not result.eligible
    assert result.fit_status == status
    assert "fit" in result.decision_basis.lower()


@pytest.mark.parametrize(
    ("fit", "doi"),
    [
        ("MVI FIT_TARGET_REACHED", "not_estimated"),
        ("scalar susceptibility FIT_TARGET_REACHED", "computed"),
        ("scalar susceptibility FIT_TARGET_REACHED", "disabled"),
        ("DC FIT_TARGET_REACHED; IP FIT_TARGET_REACHED", "resistivity_only"),
        (
            "DC FIT_TARGET_REACHED (derived from the recorded misfit and target); IP FIT_TARGET_REACHED",
            "disabled",
        ),
        ("Validated by an independent domain benchmark", "independent_resolution_assessed"),
        ("FIT_TARGET_REACHED_WITH_QUALIFICATION", "disabled"),
    ],
)
def test_explicit_valid_provisional_and_domain_conventions_are_preserved(fit, doi):
    original = _fields(fit_status=fit, doi_state=doi)
    result = ModelSupport.from_fields(original)
    assert result.eligible
    assert result.fields() == original


def test_known_failure_tokens_are_not_inferred_from_unrelated_status_substrings():
    original = _fields(fit_status="NOT_MISFIT_ABOVE_TARGET_IN_THIS_DOMAIN")
    assert ModelSupport.from_fields(original).fields() == original


def test_explicit_diagnostic_support_is_not_rewritten_or_promoted():
    original = _fields(
        fit_status="MVI INVALID_NUMERICS", doi_state="failed", decision_use="diagnostic_only"
    )
    assert ModelSupport.from_fields(original).fields() == original


def test_conflicting_fit_and_doi_are_both_reported():
    original = _fields(fit_status="MVI ITERATION_LIMIT", doi_state="failed")
    result = ModelSupport.from_fields(original)
    assert not result.eligible
    assert "ITERATION_LIMIT" in result.decision_basis
    assert "failed" in result.decision_basis
    assert original["decision_basis"] in result.decision_basis


@pytest.mark.parametrize("missing", ["fit_status", "doi_state", "decision_use", "decision_basis"])
def test_missing_qualification_remains_explicitly_unrecorded(missing):
    original = _fields()
    del original[missing]
    result = ModelSupport.from_fields(original)
    assert not result.eligible
    assert result.fit_status == "UNRECORDED"
    assert result.doi_state == "unrecorded"


def test_unknown_decision_use_is_not_promoted_by_valid_numeric_status():
    result = ModelSupport.from_fields(_fields(decision_use="approved"))
    assert not result.eligible
    assert "unknown" in result.decision_basis.lower()


def test_real_domain_generated_support_survives_shared_round_trip():
    from mining_pipeline.core.ip.model_support import electrical_model_support
    from mining_pipeline.core.magnetics.model_quality import magnetic_model_support

    electrical = electrical_model_support(
        {
            "dc": {"status": "FIT_TARGET_REACHED"},
            "ip": {"status": "FIT_TARGET_REACHED"},
            "settings": {"doi": False},
            "depth_of_investigation": {"ip": {"method": "not computed"}},
        }
    )
    magnetic = magnetic_model_support(
        {"model_quality": {"mvi": {"status": "FIT_TARGET_REACHED"}}}, "mvi"
    )
    assert electrical.eligible and magnetic.eligible
    assert ModelSupport.from_fields(electrical.fields()) == electrical
    assert ModelSupport.from_fields(magnetic.fields()) == magnetic
