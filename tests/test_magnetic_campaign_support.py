"""A fitted magnetic model cannot override its source campaign's decision exclusion, unless the
licence accepted its provisional walking surveys, or its flown survey without each production
check it failed, for decision use."""

import json
import re
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.decision_acceptance import (
    accepted_provisional_use,
    checked_flown_decision_use,
    production_checks,
)
from mining_pipeline.core.magnetics.model_quality import magnetic_model_support

ACCEPTANCE = {
    "accepted_on": "2026-11-05",
    "basis": "Owner decision of 5 November 2026: the licence's magnetic data are walking surveys.",
}
FLOWN_BASIS = (
    "Owner decision of 11 December 2026: a drone survey is accepted without a base station."
)
#: Its checks are in production-check order, as its checker returns them.
FLOWN_ACCEPTANCE = {
    "accepted_on": "2026-12-11",
    "accepts": [
        "platform_compensation",
        "base_diurnal_coverage_complete",
        "terrain_clearance_resolved",
    ],
    "basis": FLOWN_BASIS,
}


def _metadata(campaign_status="PROVISIONAL_NON_SCORING"):
    result = {
        "fit": {"scalar_normalized_rmse": 0.9, "mvi_normalized_rmse": 0.8},
        "model_quality": {
            "scalar": {"status": "FIT_TARGET_REACHED"},
            "mvi": {"status": "FIT_TARGET_REACHED"},
        },
        "depth_of_investigation": {"status": "ESTIMATED", "threshold": 0.2},
    }
    if campaign_status is not None:
        result["campaign_status"] = campaign_status
    return result


def _accepted(campaign_status="PROVISIONAL_NON_SCORING"):
    return {**_metadata(campaign_status), "provisional_decision_use": dict(ACCEPTANCE)}


def _checks(*failing, measured=None):
    """A flown campaign's recorded production checks with ``failing`` failed; ``measured`` is
    the measured heading correction's check, where the licence declares one."""

    checks = {
        "geometry_valid": True,
        "sensor_qaqc_valid": True,
        "vendor_platform_compensation": True,
        "base_diurnal_coverage_complete": True,
        "tie_line_leveling_passed": True,
        "terrain_clearance_resolved": True,
        "vertical_reference_validated": True,
    }
    for check in failing:
        key = "vendor_platform_compensation" if check == "platform_compensation" else check
        checks[key] = False
    if measured is not None:
        checks["measured_heading_compensation"] = measured
    return checks


def _flown(*failing, accepts=None, campaign_status="PROVISIONAL_NON_SCORING", measured=None):
    """A flown block's record: its campaign failing ``failing``, the licence accepting
    ``accepts`` (all three acceptable checks unless given)."""

    return {
        **_metadata(campaign_status),
        "production_correction_checks": _checks(*failing, measured=measured),
        "flown_decision_use": {
            **FLOWN_ACCEPTANCE,
            "accepts": list(FLOWN_ACCEPTANCE["accepts"] if accepts is None else accepts),
        },
    }


def _rendered_support(tmp_path, monkeypatch, context, model_metadata):
    """The decision support the body writer is given for each quantity of one rendered scope."""

    from shapely.geometry import box

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.products.magnetic_inversion import _write_qgis_products

    captured = {}

    def capture(**kwargs):
        captured.update(kwargs["model_support"])
        return ()

    monkeypatch.setattr(bodies, "write_scope_bodies", capture)
    mesh = SimpleNamespace(h_gridded=np.full((8, 3), 10.0), cell_centers=np.zeros((8, 3)))
    _write_qgis_products(
        mesh,
        np.ones(8, dtype=bool),
        np.ones(8),
        np.ones(8),
        np.ones((8, 3)),
        np.ones(8),
        None,
        box(-100, -100, 100, 100),
        tmp_path,
        "block_LITERAL",
        100.0,
        CampaignSettings(target_epsg=32649, output_profile="essentials"),
        None,
        context,
        model_metadata=model_metadata,
    )
    assert set(captured) == {"susceptibility", "mvi_amplitude"}
    return captured


@pytest.mark.parametrize("campaign_status", ["PROVISIONAL_NON_SCORING", "DATA_GAP"])
@pytest.mark.parametrize("kind,doi_state", [("scalar", "computed"), ("mvi", "not_estimated")])
def test_campaign_exclusion_preserves_successful_fit_and_real_doi(campaign_status, kind, doi_state):
    result = magnetic_model_support(_metadata(campaign_status), kind)
    assert not result.eligible
    assert result.decision_use == "diagnostic_only"
    assert result.fit_status.endswith("FIT_TARGET_REACHED")
    assert result.doi_state == doi_state
    assert campaign_status in result.decision_basis


@pytest.mark.parametrize("kind", ["scalar", "mvi"])
def test_current_production_state_is_not_deduced_from_historical_gap_text(kind):
    record = _metadata("PRODUCTION")
    record["data_gaps"] = ["A previous inversion refresh was stopped by its operator."]
    assert magnetic_model_support(record, kind).eligible


@pytest.mark.parametrize("kind", ["scalar", "mvi"])
def test_legacy_numerical_support_does_not_claim_campaign_production_readiness(kind):
    result = magnetic_model_support(_metadata(None), kind)
    assert result.eligible
    assert "campaign" in result.decision_basis.lower()
    assert "unrecorded" in result.decision_basis.lower()


@pytest.mark.parametrize("kind,doi_state", [("scalar", "computed"), ("mvi", "not_estimated")])
def test_an_accepted_provisional_campaign_lets_a_fitted_model_support_decisions(kind, doi_state):
    result = magnetic_model_support(_accepted(), kind)
    assert result.eligible
    assert result.fit_status.endswith("FIT_TARGET_REACHED")
    assert result.doi_state == doi_state
    assert "excludes decision use" not in result.decision_basis
    assert (
        "The source campaign is PROVISIONAL_NON_SCORING and was accepted for decision use on "
        "2026-11-05." in result.decision_basis
    )
    assert result.decision_basis.endswith(ACCEPTANCE["basis"])


@pytest.mark.parametrize("kind", ["scalar", "mvi"])
def test_a_data_gap_campaign_is_never_accepted(kind):
    result = magnetic_model_support(_accepted("DATA_GAP"), kind)
    assert not result.eligible
    assert "source campaign DATA_GAP excludes decision use" in result.decision_basis
    assert "accepted" not in result.decision_basis


def test_an_accepted_campaign_s_models_still_answer_for_their_fit_and_doi():
    unfitted = _accepted()
    unfitted["model_quality"]["scalar"]["status"] = "MISFIT_ABOVE_TARGET"
    result = magnetic_model_support(unfitted, "scalar")
    assert not result.eligible
    assert result.decision_basis.startswith("scalar susceptibility fit MISFIT_ABOVE_TARGET.")

    failed_doi = _accepted()
    failed_doi["depth_of_investigation"] = {"status": "FAILED", "reason": "the pair diverged"}
    result = magnetic_model_support(failed_doi, "scalar")
    assert not result.eligible
    assert result.doi_state == "failed"
    assert "excludes decision use" not in result.decision_basis


@pytest.mark.parametrize(
    "recorded",
    [
        {"accepted_on": "2026-11-05"},
        {"accepted_on": "5 November 2026", "basis": "owner decision"},
        {"accepted_on": "2026-11-05", "basis": "  "},
        "accepted",
    ],
)
def test_an_incomplete_recorded_acceptance_accepts_nothing(recorded):
    record = {**_metadata(), "provisional_decision_use": recorded}
    result = magnetic_model_support(record, "scalar")
    assert not result.eligible
    assert "source campaign PROVISIONAL_NON_SCORING excludes decision use" in result.decision_basis


def test_an_acceptance_adds_nothing_to_a_production_campaign():
    result = magnetic_model_support(_accepted("PRODUCTION"), "scalar")
    assert result.eligible
    assert (
        result.decision_basis
        == magnetic_model_support(_metadata("PRODUCTION"), "scalar").decision_basis
    )


@pytest.mark.parametrize(
    "acceptance",
    [
        {"accepted_on": "2026-11-05"},
        {"basis": "owner decision"},
        {"accepted_on": "2026-13-05", "basis": "owner decision"},
        {"accepted_on": "2026-11-05", "basis": "owner decision", "scope": "walking"},
    ],
)
def test_campaign_settings_refuse_an_incomplete_acceptance(acceptance):
    with pytest.raises(MagneticCampaignError, match="provisional_decision_use"):
        CampaignSettings(target_epsg=32649, provisional_decision_use=acceptance)


def test_a_flown_acceptance_is_held_with_its_checks_in_production_check_order():
    shuffled = {**FLOWN_ACCEPTANCE, "accepts": list(reversed(FLOWN_ACCEPTANCE["accepts"]))}
    assert checked_flown_decision_use(shuffled) == FLOWN_ACCEPTANCE
    assert checked_flown_decision_use(None) is None
    settings = CampaignSettings(target_epsg=32649, flown_decision_use=shuffled)
    assert settings.flown_decision_use == FLOWN_ACCEPTANCE
    # The flown blocks are laid out from the campaign's settings and keep the acceptance.
    assert settings.for_kind("airborne").flown_decision_use == FLOWN_ACCEPTANCE


_WITHOUT_ACCEPTS = {key: value for key, value in FLOWN_ACCEPTANCE.items() if key != "accepts"}


@pytest.mark.parametrize(
    "declared,reason",
    [
        (
            {**FLOWN_ACCEPTANCE, "accepts": ["tie_line_leveling_passed"]},
            "cannot accept tie_line_leveling_passed: without a base record, levelling by tie "
            "lines is what removes the diurnal drift",
        ),
        (
            {**FLOWN_ACCEPTANCE, "accepts": ["base_diurnal_coverage_complete", "geometry_valid"]},
            "cannot accept geometry_valid: lines shorter than the production rule are accepted "
            "by its own declaration, short_line_acceptance",
        ),
        (
            {**FLOWN_ACCEPTANCE, "accepts": ["sensor_qaqc_valid"]},
            "cannot accept sensor_qaqc_valid: a validated sensor QA/QC is declared by its own "
            "declaration, sensor_qaqc_acceptance",
        ),
        (
            {**FLOWN_ACCEPTANCE, "accepts": ["vertical_reference_validated"]},
            "accepts an unknown check 'vertical_reference_validated'",
        ),
        ({**FLOWN_ACCEPTANCE, "accepts": ["vendor_platform_compensation"]}, "unknown check"),
        ({**FLOWN_ACCEPTANCE, "accepts": []}, "needs accepts as a list"),
        ({**FLOWN_ACCEPTANCE, "accepts": "platform_compensation"}, "needs accepts as a list"),
        ({**FLOWN_ACCEPTANCE, "accepts": [True]}, "needs accepts as a list"),
        (_WITHOUT_ACCEPTS, "needs accepts as a list"),
        (
            {**FLOWN_ACCEPTANCE, "accepts": ["platform_compensation", "platform_compensation"]},
            "accepts platform_compensation more than once",
        ),
        ({**FLOWN_ACCEPTANCE, "accepted_on": "11 December 2026"}, "accepted_on as YYYY-MM-DD"),
        ({**FLOWN_ACCEPTANCE, "accepted_on": None}, "accepted_on as YYYY-MM-DD"),
        ({**FLOWN_ACCEPTANCE, "basis": "  "}, "needs the basis of the acceptance"),
        ({**FLOWN_ACCEPTANCE, "scope": "drone"}, "unknown fields: scope"),
        ("accepted", "must be an object"),
    ],
    ids=[
        "levelling",
        "geometry",
        "sensor",
        "vertical-reference-flag",
        "vendor-flag",
        "empty",
        "string",
        "not-names",
        "no-accepts",
        "repeated",
        "day-not-iso",
        "no-day",
        "blank-basis",
        "unknown-field",
        "not-an-object",
    ],
)
def test_a_flown_acceptance_names_only_the_failing_checks_it_may_accept(declared, reason):
    with pytest.raises(ValueError, match=re.escape(reason)):
        checked_flown_decision_use(declared)
    with pytest.raises(MagneticCampaignError, match="flown_decision_use"):
        CampaignSettings(target_epsg=32649, flown_decision_use=declared)


def test_the_production_checks_are_read_with_measured_compensation_as_compensation():
    assert production_checks(_checks()) == dict.fromkeys(
        (
            "geometry_valid",
            "sensor_qaqc_valid",
            "platform_compensation",
            "base_diurnal_coverage_complete",
            "tie_line_leveling_passed",
            "terrain_clearance_resolved",
        ),
        True,
    )
    compensation = production_checks(_checks("platform_compensation"))
    assert compensation is not None and compensation["platform_compensation"] is False
    measured = production_checks(_checks("platform_compensation", measured=True))
    assert measured is not None and measured["platform_compensation"] is True
    failed = production_checks(_checks("platform_compensation", measured=False))
    assert failed is not None and failed["platform_compensation"] is False
    for missing in ("geometry_valid", "sensor_qaqc_valid", "vendor_platform_compensation"):
        record = _checks()
        del record[missing]
        assert production_checks(record) is None
    assert production_checks(None) is None


@pytest.mark.parametrize("kind,doi_state", [("scalar", "computed"), ("mvi", "not_estimated")])
def test_a_flown_acceptance_covering_every_failing_check_lets_a_fitted_model_support_decisions(
    kind, doi_state
):
    record = _flown(
        "base_diurnal_coverage_complete",
        "platform_compensation",
        accepts=["base_diurnal_coverage_complete", "platform_compensation"],
    )
    result = magnetic_model_support(record, kind)
    assert result.eligible
    assert result.doi_state == doi_state
    assert "excludes decision use" not in result.decision_basis
    assert (
        "The source campaign is PROVISIONAL_NON_SCORING and was accepted for decision use on "
        "2026-12-11 without platform compensation or base-station coverage of every reading. "
        + FLOWN_BASIS
    ) in result.decision_basis
    assert result.decision_basis.endswith(FLOWN_BASIS)


def test_the_decision_basis_names_only_the_checks_that_failed():
    one = magnetic_model_support(_flown("base_diurnal_coverage_complete"), "scalar")
    assert one.eligible
    assert "on 2026-12-11 without base-station coverage of every reading. " in one.decision_basis
    assert "platform compensation" not in one.decision_basis
    three = magnetic_model_support(
        _flown(
            "base_diurnal_coverage_complete", "platform_compensation", "terrain_clearance_resolved"
        ),
        "scalar",
    )
    assert three.eligible
    assert (
        "without platform compensation, base-station coverage of every reading or a validated "
        "terrain clearance. "
    ) in three.decision_basis


def test_a_measured_heading_correction_that_passed_counts_as_compensation():
    accepts_base = ["base_diurnal_coverage_complete"]
    passed = _flown(
        "base_diurnal_coverage_complete",
        "platform_compensation",
        accepts=accepts_base,
        measured=True,
    )
    assert magnetic_model_support(passed, "scalar").eligible
    failed = _flown(
        "base_diurnal_coverage_complete",
        "platform_compensation",
        accepts=accepts_base,
        measured=False,
    )
    assert not magnetic_model_support(failed, "scalar").eligible


@pytest.mark.parametrize(
    "record",
    [
        _flown(
            "base_diurnal_coverage_complete",
            "terrain_clearance_resolved",
            accepts=["base_diurnal_coverage_complete"],
        ),
        _flown("base_diurnal_coverage_complete", "tie_line_leveling_passed"),
        _flown("tie_line_leveling_passed"),
        _flown("geometry_valid"),
        _flown("sensor_qaqc_valid", "base_diurnal_coverage_complete"),
        # A complete acceptance that covers a check the campaign passed, not the one it failed.
        _flown("terrain_clearance_resolved", accepts=["base_diurnal_coverage_complete"]),
    ],
    ids=[
        "unnamed-failing-check",
        "failed-levelling",
        "failed-levelling-alone",
        "geometry",
        "sensor",
        "non-covering",
    ],
)
def test_a_flown_acceptance_that_leaves_a_failing_check_uncovered_accepts_nothing(record):
    assert accepted_provisional_use(record) is None
    result = magnetic_model_support(record, "scalar")
    assert not result.eligible
    assert "source campaign PROVISIONAL_NON_SCORING excludes decision use" in result.decision_basis
    assert "accepted" not in result.decision_basis


@pytest.mark.parametrize("missing", ["geometry_valid", "sensor_qaqc_valid"])
def test_a_record_made_before_every_production_check_was_recorded_is_never_accepted(missing):
    record = _flown("base_diurnal_coverage_complete")
    del record["production_correction_checks"][missing]
    assert accepted_provisional_use(record) is None
    assert not magnetic_model_support(record, "scalar").eligible
    without_checks = _flown("base_diurnal_coverage_complete")
    del without_checks["production_correction_checks"]
    assert not magnetic_model_support(without_checks, "scalar").eligible


def test_a_flown_acceptance_never_covers_a_data_gap_campaign_and_adds_nothing_to_production():
    gap = magnetic_model_support(
        _flown("base_diurnal_coverage_complete", campaign_status="DATA_GAP"), "scalar"
    )
    assert not gap.eligible
    assert "source campaign DATA_GAP excludes decision use" in gap.decision_basis
    production = magnetic_model_support(_flown(campaign_status="PRODUCTION"), "scalar")
    assert production.eligible
    assert (
        production.decision_basis
        == magnetic_model_support(_metadata("PRODUCTION"), "scalar").decision_basis
    )


def test_a_provisional_record_whose_checks_all_passed_is_not_accepted():
    """A provisional campaign none of whose recorded checks failed is provisional for a reason
    the record does not state, which no acceptance of named checks can cover."""

    record = _flown()
    assert accepted_provisional_use(record) is None
    assert not magnetic_model_support(record, "scalar").eligible


@pytest.mark.parametrize(
    "recorded",
    [
        {
            **FLOWN_ACCEPTANCE,
            "accepts": ["base_diurnal_coverage_complete", "tie_line_leveling_passed"],
        },
        {key: value for key, value in FLOWN_ACCEPTANCE.items() if key != "basis"},
        {**FLOWN_ACCEPTANCE, "accepted_on": "11 December 2026"},
        "accepted",
    ],
    ids=["refused-check", "no-basis", "day-not-iso", "not-an-object"],
)
def test_an_invalid_recorded_flown_acceptance_accepts_nothing(recorded):
    record = {**_flown("base_diurnal_coverage_complete"), "flown_decision_use": recorded}
    assert not magnetic_model_support(record, "scalar").eligible


def test_an_accepted_flown_survey_s_models_still_answer_for_their_fit():
    unfitted = _flown("base_diurnal_coverage_complete")
    unfitted["model_quality"]["scalar"]["status"] = "MISFIT_ABOVE_TARGET"
    result = magnetic_model_support(unfitted, "scalar")
    assert not result.eligible
    assert result.decision_basis.startswith("scalar susceptibility fit MISFIT_ABOVE_TARGET.")
    assert "excludes decision use" not in result.decision_basis


@pytest.mark.parametrize("campaign_status", ["PROVISIONAL_NON_SCORING", "DATA_GAP"])
@pytest.mark.parametrize("previous_status", [None, "PRODUCTION"])
def test_body_rendering_preserves_current_campaign_context(
    tmp_path, monkeypatch, campaign_status, previous_status
):
    captured = _rendered_support(
        tmp_path, monkeypatch, {"campaign_status": campaign_status}, _metadata(previous_status)
    )
    assert all(not support.eligible for support in captured.values())
    assert all(campaign_status in support.decision_basis for support in captured.values())


def test_body_rendering_takes_the_acceptance_from_the_current_campaign(tmp_path, monkeypatch):
    """The acceptance the run declares qualifies its bodies; one recorded with the numerical
    model but no longer declared does not."""

    current = {"campaign_status": "PROVISIONAL_NON_SCORING", "provisional_decision_use": ACCEPTANCE}
    declared = _rendered_support(tmp_path, monkeypatch, current, _metadata(None))
    assert all(support.eligible for support in declared.values())
    assert all(ACCEPTANCE["basis"] in support.decision_basis for support in declared.values())

    withdrawn = _rendered_support(
        tmp_path, monkeypatch, {"campaign_status": "PROVISIONAL_NON_SCORING"}, _accepted()
    )
    assert all(not support.eligible for support in withdrawn.values())


def test_body_rendering_takes_the_flown_acceptance_and_checks_from_the_current_campaign(
    tmp_path, monkeypatch
):
    """The flown acceptance and the production checks the run declares qualify its bodies; an
    acceptance, or checks, recorded with the numerical model do not."""

    base_only = {**FLOWN_ACCEPTANCE, "accepts": ["base_diurnal_coverage_complete"]}
    current = {
        "campaign_status": "PROVISIONAL_NON_SCORING",
        "production_correction_checks": _checks("base_diurnal_coverage_complete"),
        "flown_decision_use": base_only,
    }
    declared = _rendered_support(tmp_path, monkeypatch, current, _metadata(None))
    assert all(support.eligible for support in declared.values())
    assert all(
        "without base-station coverage of every reading. " in support.decision_basis
        for support in declared.values()
    )

    recorded = _flown("base_diurnal_coverage_complete", accepts=base_only["accepts"])
    withdrawn = _rendered_support(
        tmp_path,
        monkeypatch,
        {key: value for key, value in current.items() if key != "flown_decision_use"},
        recorded,
    )
    assert all(not support.eligible for support in withdrawn.values())

    # The campaign now also fails a check the acceptance leaves out; the model's record, made
    # when only the base coverage failed, does not stand in for the campaign's checks.
    now_failing = {
        **current,
        "production_correction_checks": _checks(
            "base_diurnal_coverage_complete", "terrain_clearance_resolved"
        ),
    }
    rendered = _rendered_support(tmp_path, monkeypatch, now_failing, recorded)
    assert all(not support.eligible for support in rendered.values())
    # Nor do the recorded checks stand in where the run declares none.
    undeclared = {
        key: value for key, value in current.items() if key != "production_correction_checks"
    }
    rendered = _rendered_support(tmp_path, monkeypatch, undeclared, recorded)
    assert all(not support.eligible for support in rendered.values())


def _scope_records(tmp_path, monkeypatch, settings, context):
    """The records, rendering contexts and fitted inputs of a flown scope (``regional``) and a
    walked one inverted in one campaign under ``settings``, the fit itself stubbed."""

    from discretize import TensorMesh

    from mining_pipeline.core.magnetics import base_fits
    from mining_pipeline.core.magnetics import numerical_inversion as driver
    from mining_pipeline.core.magnetics.inversion_scopes import GROUND_SCOPE_PREFIX
    from tests.test_magnetic_field_basis import _frame

    frame = _frame()
    walked = f"{GROUND_SCOPE_PREFIX}B01"
    monkeypatch.setattr(
        "mining_pipeline.core.magnetics.inversion_scopes._regional_inversion_scopes",
        lambda *_a: ([("regional", frame, 100, True, None), (walked, frame, 100, False, None)], ()),
    )
    mesh = TensorMesh([[40.0], [40.0], [40.0]], x0=(685_504, 5_452_360.7, -60))
    monkeypatch.setattr(driver, "_mesh", lambda *_a: (mesh, np.ones(1, dtype=bool)))
    monkeypatch.setattr(driver.constraint_models, "build_for_scope", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        base_fits, "estimate_scalar_doi", lambda *_a, **_kw: ({}, {"status": "DISABLED"})
    )
    fitted = []

    def fit(_mesh, _active, prepared, **_kw):
        fitted.append(
            {
                key: np.array(value, copy=True)
                for key, value in prepared.items()
                if isinstance(value, np.ndarray)
            }
        )
        return np.array([0.03]), prepared["observed"].copy(), np.ones(1)

    monkeypatch.setattr(base_fits, "_scalar_inversion", fit)
    rendered = {}

    def render(*args, **_kw):
        rendered[args[9]] = args[13]
        return ()

    outputs, _metrics = driver.run_inversions(
        frame,
        None,
        tmp_path,
        settings,
        mode="scalar",
        render_products=render,
        context=context,
    )
    records = {
        path.name.removesuffix("_Inversion_Metadata_v01.json"): json.loads(path.read_text())
        for path in outputs
        if path.name.endswith("_Inversion_Metadata_v01.json")
    }
    assert set(records) == {"regional", walked}
    return records, rendered, fitted, walked


def test_only_a_walked_block_s_record_carries_the_acceptance(tmp_path, monkeypatch):
    """The licence accepts its walking surveys. A flown block inverted in the same campaign,
    provisional for reasons of its own, is judged on the campaign's status alone."""

    records, rendered, _fitted, walked = _scope_records(
        tmp_path,
        monkeypatch,
        CampaignSettings(target_epsg=32649, provisional_decision_use=ACCEPTANCE),
        {"campaign_status": "PROVISIONAL_NON_SCORING"},
    )
    assert records[walked]["provisional_decision_use"] == ACCEPTANCE
    assert "provisional_decision_use" not in records["regional"]
    assert records["regional"]["campaign_status"] == "PROVISIONAL_NON_SCORING"
    assert rendered[walked].get("provisional_decision_use") == ACCEPTANCE
    assert "provisional_decision_use" not in rendered["regional"]


def test_each_acceptance_is_recorded_only_for_its_own_kind_of_survey(tmp_path, monkeypatch):
    """The flown survey's acceptance goes into the flown block's record and the walking
    surveys' into the walked block's, so neither covers a block of the other kind: a flown
    campaign's walked blocks carry its production checks but not its flown acceptance."""

    context = {
        "campaign_status": "PROVISIONAL_NON_SCORING",
        "production_correction_checks": _checks("base_diurnal_coverage_complete"),
    }
    both = CampaignSettings(
        target_epsg=32649, provisional_decision_use=ACCEPTANCE, flown_decision_use=FLOWN_ACCEPTANCE
    )
    records, rendered, _fitted, walked = _scope_records(
        tmp_path / "both", monkeypatch, both, context
    )
    flown = records["regional"]
    assert flown["flown_decision_use"] == FLOWN_ACCEPTANCE
    assert rendered["regional"]["flown_decision_use"] == FLOWN_ACCEPTANCE
    assert "provisional_decision_use" not in flown
    assert records[walked]["provisional_decision_use"] == ACCEPTANCE
    assert "flown_decision_use" not in records[walked]
    assert "flown_decision_use" not in rendered[walked]
    flown_accepted = accepted_provisional_use(flown)
    assert flown_accepted is not None
    assert flown_accepted["accepted_checks"] == ["base_diurnal_coverage_complete"]
    walking_accepted = accepted_provisional_use(records[walked])
    assert walking_accepted is not None and "accepted_checks" not in walking_accepted

    only_flown, _rendered, _fitted, _walked = _scope_records(
        tmp_path / "flown",
        monkeypatch,
        CampaignSettings(target_epsg=32649, flown_decision_use=FLOWN_ACCEPTANCE),
        context,
    )
    assert accepted_provisional_use(only_flown["regional"]) is not None
    assert accepted_provisional_use(only_flown[walked]) is None
    only_walking, _rendered, _fitted, _walked = _scope_records(
        tmp_path / "walking",
        monkeypatch,
        CampaignSettings(target_epsg=32649, provisional_decision_use=ACCEPTANCE),
        context,
    )
    assert accepted_provisional_use(only_walking["regional"]) is None
    assert accepted_provisional_use(only_walking[walked]) is not None


def test_the_flown_acceptance_changes_no_input_or_number_of_a_fit(tmp_path, monkeypatch):
    """Declared or not, each scope's solver is handed the same prepared readings, uncertainties
    and positions under the same solver settings, which key its cache; the records differ only
    by the acceptance itself."""

    from mining_pipeline.core.magnetics import cache

    context = {
        "campaign_status": "PROVISIONAL_NON_SCORING",
        "production_correction_checks": _checks("base_diurnal_coverage_complete"),
    }
    plain = CampaignSettings(target_epsg=32649)
    accepted = CampaignSettings(target_epsg=32649, flown_decision_use=FLOWN_ACCEPTANCE)
    before, _rendered, fitted_before, walked = _scope_records(
        tmp_path / "plain", monkeypatch, plain, context
    )
    after, _rendered, fitted_after, _walked = _scope_records(
        tmp_path / "accepted", monkeypatch, accepted, context
    )
    assert len(fitted_before) == len(fitted_after) == 2
    for first, second in zip(fitted_before, fitted_after, strict=True):
        assert first.keys() == second.keys()
        for key in first:
            np.testing.assert_array_equal(first[key], second[key])
    for kind in ("airborne", "ground"):
        assert cache.solver_settings(plain.for_kind(kind)) == cache.solver_settings(
            accepted.for_kind(kind)
        )
    assert after[walked] == before[walked]
    flown = dict(after["regional"])
    assert flown.pop("flown_decision_use") == FLOWN_ACCEPTANCE
    assert flown == before["regional"]


def test_a_flown_record_holds_every_production_check_and_the_acceptance_changes_no_reading(
    tmp_path, monkeypatch
):
    """The context every scope of a flown campaign is recorded with holds all six production
    checks; the campaign's status, the readings' uncertainty floor and the context are the same
    whether or not the licence accepts the flown survey."""

    from mining_pipeline.core.magnetics.contracts import ProcessingState
    from mining_pipeline.engine.workflows import magnetic_inversions

    captured = []

    def run(observations, _targets, _output_dir, _settings, **kwargs):
        captured.append((observations.copy(), kwargs["context"]))
        return (), {}

    monkeypatch.setattr(magnetic_inversions, "run_inversions", run)
    states = []
    for settings in (
        CampaignSettings(target_epsg=32649, inversion_mode="scalar"),
        CampaignSettings(
            target_epsg=32649, inversion_mode="scalar", flown_decision_use=FLOWN_ACCEPTANCE
        ),
    ):
        state = ProcessingState()
        state.checks.update(_checks("base_diurnal_coverage_complete", "platform_compensation"))
        state.metrics["lolo_rmse_nt"] = 4.0
        survey = SimpleNamespace(
            airborne=True,
            state=state,
            ground_campaign=None,
            terrain_samples_complete=True,
            production=False,
            observations=pd.DataFrame(
                {
                    "line_id": ["L1", "L2", "L3"],
                    "levelled_nt": [1.0, 2.0, 3.0],
                    "uncertainty_nt": [0.5, 1.0, 6.0],
                }
            ),
            coverage=None,
            dem_path=None,
        )
        magnetic_inversions.invert_campaign(
            survey, (), targets=None, output_dir=tmp_path, settings=settings
        )
        states.append(state)
    (plain_readings, plain_context), (accepted_readings, accepted_context) = captured
    pd.testing.assert_frame_equal(plain_readings, accepted_readings)
    assert plain_readings["uncertainty_nt"].tolist() == [4.0, 4.0, 6.0]
    assert plain_context == accepted_context
    assert "flown_decision_use" not in plain_context
    assert [state.status.value for state in states] == ["PROVISIONAL_NON_SCORING"] * 2
    assert states[0].metrics == states[1].metrics
    checks = plain_context["production_correction_checks"]
    assert {"geometry_valid", "sensor_qaqc_valid"} <= set(checks)
    assert production_checks(checks) == {
        "geometry_valid": True,
        "sensor_qaqc_valid": True,
        "platform_compensation": False,
        "base_diurnal_coverage_complete": False,
        "tie_line_leveling_passed": True,
        "terrain_clearance_resolved": True,
    }
    accepted = accepted_provisional_use({**plain_context, "flown_decision_use": FLOWN_ACCEPTANCE})
    assert accepted is not None
    assert accepted["accepted_checks"] == [
        "platform_compensation",
        "base_diurnal_coverage_complete",
    ]


def _real_bodies(tmp_path, monkeypatch, context, record):
    """The bodies drawn from one scope's model in a run whose campaign is ``context`` and whose
    inversion record is ``record``: the body document, the scene's bodies and the parts."""

    from shapely.geometry import box

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.products import magnetic_inversion

    axis = np.arange(10.0, 110.0, 20.0)
    x, y, z = np.meshgrid(axis, axis, -axis, indexing="ij")
    centres = np.column_stack((x.ravel(), y.ravel(), z.ravel()))
    amplitude = 0.001 + 0.02 * np.exp(-np.sum(((centres - [50, 50, -50]) / 30) ** 2, axis=1))
    mesh = SimpleNamespace(h_gridded=np.full_like(centres, 20.0), cell_centers=centres)
    monkeypatch.setattr(magnetic_inversion, "_terrain_values", lambda x, y, *args: np.zeros_like(x))
    output = tmp_path / "inversion" / "block_LITERAL"
    output.mkdir(parents=True)
    (output / "block_LITERAL_Inversion_Metadata_v01.json").write_text(
        json.dumps(record), encoding="utf-8"
    )
    magnetic_inversion._write_qgis_products(
        mesh,
        np.ones(len(centres), dtype=bool),
        amplitude,
        np.ones(len(centres)),
        np.column_stack((amplitude, np.zeros((len(centres), 2)))),
        np.ones(len(centres)),
        None,
        box(0, 0, 100, 100),
        output,
        "block_LITERAL",
        120.0,
        CampaignSettings(target_epsg=32649, output_profile="essentials"),
        None,
        context,
        doi_index=np.full(len(centres), 0.1),
        model_metadata=_metadata(None),
    )
    document = json.loads((output / "block_LITERAL_Inversion_Bodies_v01.json").read_text())
    assert document["bodies"]
    scene_records = bodies.load_bodies(tmp_path / "inversion")
    assert scene_records
    parts = bodies.load_parts(tmp_path)
    assert not parts.empty
    return document, scene_records, parts


def test_real_body_exports_and_loaded_parts_keep_campaign_exclusion(tmp_path, monkeypatch):
    document, scene_records, parts = _real_bodies(
        tmp_path, monkeypatch, {"campaign_status": "PROVISIONAL_NON_SCORING"}, _metadata()
    )
    assert all(body["decision_use"] == "diagnostic_only" for body in document["bodies"])
    assert all(
        part["decision_use"] == "diagnostic_only"
        for body in document["bodies"]
        for part in body["parts"]
    )
    assert all(body["decision_use"] == "diagnostic_only" for body in scene_records)
    assert set(parts.decision_use) == {"diagnostic_only"}
    assert all("PROVISIONAL_NON_SCORING" in basis for basis in parts.decision_basis)


def test_bodies_and_parts_of_an_accepted_flown_survey_quote_its_acceptance(tmp_path, monkeypatch):
    """A flown block's bodies, their parts and the bodies the scene loads carry the model's
    decision use and basis, which name the acceptance and the check it covers."""

    record = _flown("base_diurnal_coverage_complete")
    context = {
        key: record[key]
        for key in ("campaign_status", "production_correction_checks", "flown_decision_use")
    }
    document, scene_records, parts = _real_bodies(tmp_path, monkeypatch, context, record)
    quoted = (
        "accepted for decision use on 2026-12-11 without base-station coverage of every reading. "
        + FLOWN_BASIS
    )
    assert all(body["decision_use"] == "eligible" for body in document["bodies"])
    assert all(quoted in body["decision_basis"] for body in document["bodies"])
    assert all(
        part["decision_use"] == "eligible" and quoted in part["decision_basis"]
        for body in document["bodies"]
        for part in body["parts"]
    )
    assert all(body["decision_use"] == "eligible" for body in scene_records)
    assert set(parts.decision_use) == {"eligible"}
    assert all(quoted in basis for basis in parts.decision_basis)
