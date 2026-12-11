"""A fitted magnetic model cannot override its source campaign's decision exclusion, unless the
licence accepted its provisional walking surveys, or its flown survey's flights without each
production check it failed and its incomplete tie-line network, for decision use."""

import json
import re
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.decision_acceptance import (
    CAMPAIGN_RECORD_KEYS,
    PRODUCTION_CHECKS,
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
    "flights_from": "2026-12-04",
    "flights_until": "2026-12-10",
    "basis": FLOWN_BASIS,
}
#: The days of every flight of the campaign the records below were made from, within the
#: acceptance's.
FLIGHT_DATES = {"first": "2026-12-04", "last": "2026-12-10"}
#: How a model's decision basis quotes the acceptance, up to the checks it was accepted without.
ACCEPTED_ON = (
    "accepted for decision use on 2026-12-11 for its flights of 2026-12-04 to 2026-12-10 (UTC)"
)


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
        "tie_line_network_complete": True,
        "terrain_clearance_resolved": True,
        "vertical_reference_validated": True,
    }
    for check in failing:
        key = "vendor_platform_compensation" if check == "platform_compensation" else check
        checks[key] = False
    if measured is not None:
        checks["measured_heading_compensation"] = measured
    return checks


def _flown(
    *failing,
    accepts=None,
    campaign_status="PROVISIONAL_NON_SCORING",
    measured=None,
    flights=FLIGHT_DATES,
):
    """A flown block's record: its campaign failing ``failing`` and flown on the days
    ``flights``, the licence accepting ``accepts`` (the three acceptable production checks
    unless given)."""

    return {
        **_metadata(campaign_status),
        "production_correction_checks": _checks(*failing, measured=measured),
        "campaign_flight_dates": dict(flights),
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


def test_a_scope_whose_bodies_fail_stops_instead_of_sealing_without_them(tmp_path, monkeypatch):
    from shapely.geometry import box

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.products.magnetic_inversion import _write_qgis_products

    def refuse(**_kwargs):
        raise RuntimeError("VTK refused the grid")

    monkeypatch.setattr(bodies, "write_scope_bodies", refuse)
    mesh = SimpleNamespace(h_gridded=np.full((8, 3), 10.0), cell_centers=np.zeros((8, 3)))
    with pytest.raises(RuntimeError, match="VTK refused the grid"):
        _write_qgis_products(
            mesh,
            np.ones(8, dtype=bool),
            np.ones(8),
            np.ones(8),
            None,
            None,
            None,
            box(-100, -100, 100, 100),
            tmp_path,
            "block_LITERAL",
            100.0,
            CampaignSettings(target_epsg=32649, output_profile="essentials"),
            None,
            {},
        )
    assert not list(tmp_path.glob("*SKIPPED*"))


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
    # The network is held after the levelling it qualifies, before the terrain clearance.
    every = [
        "terrain_clearance_resolved",
        "tie_line_network_complete",
        "base_diurnal_coverage_complete",
        "platform_compensation",
    ]
    held = checked_flown_decision_use({**FLOWN_ACCEPTANCE, "accepts": every})
    assert held is not None
    assert held["accepts"] == [
        "platform_compensation",
        "base_diurnal_coverage_complete",
        "tie_line_network_complete",
        "terrain_clearance_resolved",
    ]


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
        ({**FLOWN_ACCEPTANCE, "flights": ["2026-12-04"]}, "unknown fields: flights"),
        ("accepted", "must be an object"),
        (
            {key: value for key, value in FLOWN_ACCEPTANCE.items() if key != "flights_from"},
            "needs flights_from as YYYY-MM-DD, not None",
        ),
        (
            {key: value for key, value in FLOWN_ACCEPTANCE.items() if key != "flights_until"},
            "needs flights_until as YYYY-MM-DD, not None",
        ),
        (
            {**FLOWN_ACCEPTANCE, "flights_from": "2026-12-10", "flights_until": "2026-12-09"},
            "has flights_until 2026-12-09 before flights_from 2026-12-10",
        ),
        (
            {**FLOWN_ACCEPTANCE, "flights_until": "2026-02-30"},
            "needs flights_until as YYYY-MM-DD, not '2026-02-30'",
        ),
        (
            {**FLOWN_ACCEPTANCE, "flights_from": "4 December 2026"},
            "needs flights_from as YYYY-MM-DD",
        ),
        ({**FLOWN_ACCEPTANCE, "flights_from": 20261204}, "needs flights_from as YYYY-MM-DD"),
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
        "unknown-field-flights",
        "not-an-object",
        "no-flights-from",
        "no-flights-until",
        "flights-misordered",
        "flights-until-not-a-day",
        "flights-from-not-iso",
        "flights-from-a-number",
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
        f"The source campaign is PROVISIONAL_NON_SCORING and was {ACCEPTED_ON} without platform "
        "compensation or base-station coverage of every reading. " + FLOWN_BASIS
    ) in result.decision_basis
    assert result.decision_basis.endswith(FLOWN_BASIS)


def test_the_decision_basis_names_only_the_checks_that_failed():
    one = magnetic_model_support(_flown("base_diurnal_coverage_complete"), "scalar")
    assert one.eligible
    assert f"{ACCEPTED_ON} without base-station coverage of every reading. " in one.decision_basis
    assert "platform compensation" not in one.decision_basis
    three = magnetic_model_support(
        _flown(
            "base_diurnal_coverage_complete", "platform_compensation", "terrain_clearance_resolved"
        ),
        "scalar",
    )
    assert three.eligible
    assert (
        f"{ACCEPTED_ON} without platform compensation, base-station coverage of every reading or "
        "a validated terrain clearance. "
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


def test_an_incomplete_tie_network_must_be_named_by_the_acceptance():
    """The levelling passed, partly accepted, while lines no tie crosses or parts nothing joins
    left the network incomplete: an acceptance that does not name the network covers nothing,
    and one that names it says so in the model's decision basis."""

    unnamed = _flown("base_diurnal_coverage_complete", "tie_line_network_complete")
    assert accepted_provisional_use(unnamed) is None
    result = magnetic_model_support(unnamed, "scalar")
    assert not result.eligible
    assert "source campaign PROVISIONAL_NON_SCORING excludes decision use" in result.decision_basis
    assert "accepted" not in result.decision_basis

    named = _flown(
        "base_diurnal_coverage_complete",
        "tie_line_network_complete",
        accepts=["base_diurnal_coverage_complete", "tie_line_network_complete"],
    )
    accepted = accepted_provisional_use(named)
    assert accepted is not None
    assert accepted["accepted_checks"] == [
        "base_diurnal_coverage_complete",
        "tie_line_network_complete",
    ]
    result = magnetic_model_support(named, "scalar")
    assert result.eligible
    assert (
        f"{ACCEPTED_ON} without base-station coverage of every reading or a complete tie-line "
        "network. " + FLOWN_BASIS
    ) in result.decision_basis


def test_the_tie_network_is_not_a_production_check():
    """An incomplete network fails no production check, so it neither changes the campaign's
    status nor, alone, lets an acceptance cover a provisional campaign whose production checks
    all passed. Naming a complete network, like naming a passed check, does no harm."""

    assert "tie_line_network_complete" not in PRODUCTION_CHECKS
    passed = production_checks(_checks("tie_line_network_complete"))
    assert passed is not None and all(passed.values())
    alone = _flown("tie_line_network_complete", accepts=["tie_line_network_complete"])
    assert accepted_provisional_use(alone) is None
    assert not magnetic_model_support(alone, "scalar").eligible
    production = _flown("tie_line_network_complete", campaign_status="PRODUCTION")
    assert (
        magnetic_model_support(production, "scalar").decision_basis
        == magnetic_model_support(_metadata("PRODUCTION"), "scalar").decision_basis
    )
    complete = _flown(
        "base_diurnal_coverage_complete",
        accepts=["base_diurnal_coverage_complete", "tie_line_network_complete"],
    )
    accepted = accepted_provisional_use(complete)
    assert accepted is not None
    assert accepted["accepted_checks"] == ["base_diurnal_coverage_complete"]


def test_a_record_without_the_network_s_completeness_is_never_accepted():
    """A record made before the network was recorded with the checks says nothing of it, which
    no acceptance can stand in for, even one that names the network."""

    record = _flown(
        "base_diurnal_coverage_complete",
        accepts=["base_diurnal_coverage_complete", "tie_line_network_complete"],
    )
    del record["production_correction_checks"]["tie_line_network_complete"]
    assert accepted_provisional_use(record) is None
    assert not magnetic_model_support(record, "scalar").eligible


@pytest.mark.parametrize(
    "flights",
    [
        None,
        {},
        {"first": "2026-12-04"},
        {"first": "2026-12-04", "last": "2026-12-32"},
        {"first": "2026-12-10", "last": "2026-12-04"},
        "2026-12-04/2026-12-10",
    ],
    ids=["absent", "empty", "no-last", "not-a-day", "misordered", "not-an-object"],
)
def test_a_record_without_the_campaign_s_flight_days_is_never_accepted(flights):
    record = _flown("base_diurnal_coverage_complete")
    if flights is None:
        del record["campaign_flight_dates"]
    else:
        record["campaign_flight_dates"] = flights
    assert accepted_provisional_use(record) is None
    result = magnetic_model_support(record, "scalar")
    assert not result.eligible
    assert "source campaign PROVISIONAL_NON_SCORING excludes decision use" in result.decision_basis


@pytest.mark.parametrize(
    "first,last,covered",
    [
        ("2026-12-04", "2026-12-10", True),
        ("2026-12-04", "2026-12-04", True),
        ("2026-12-10", "2026-12-10", True),
        ("2026-12-03", "2026-12-10", False),
        ("2026-12-04", "2026-12-11", False),
        ("2026-11-01", "2027-01-01", False),
        ("2026-12-11", "2026-12-12", False),
    ],
    ids=["both-ends", "first-day", "last-day", "day-early", "day-late", "around", "after"],
)
def test_an_acceptance_covers_a_campaign_only_if_every_flight_is_within_its_days(
    first, last, covered
):
    """The acceptance covers the flights it was made for: a campaign with a flight a day before
    or after its days is not covered, and its first and last days are its own."""

    record = _flown("base_diurnal_coverage_complete", flights={"first": first, "last": last})
    assert (accepted_provisional_use(record) is not None) is covered
    assert magnetic_model_support(record, "scalar").eligible is covered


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
        "campaign_flight_dates": FLIGHT_DATES,
        "flown_decision_use": base_only,
    }
    declared = _rendered_support(tmp_path, monkeypatch, current, _metadata(None))
    assert all(support.eligible for support in declared.values())
    assert all(
        f"{ACCEPTED_ON} without base-station coverage of every reading. " in support.decision_basis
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
    # Nor do the recorded flight days: the campaign now holds a flight after the acceptance's
    # days, or its days are not declared.
    later = {**current, "campaign_flight_dates": {**FLIGHT_DATES, "last": "2026-12-11"}}
    rendered = _rendered_support(tmp_path, monkeypatch, later, recorded)
    assert all(not support.eligible for support in rendered.values())
    undated = {key: value for key, value in current.items() if key != "campaign_flight_dates"}
    rendered = _rendered_support(tmp_path, monkeypatch, undated, recorded)
    assert all(not support.eligible for support in rendered.values())
    assert "campaign_flight_dates" in CAMPAIGN_RECORD_KEYS


#: What ``invert_campaign`` hands a flown campaign's walked blocks (``walking_context``): the
#: walking campaign's own status and gaps.
WALKING_CONTEXT = {"campaign_status": "PROVISIONAL_NON_SCORING", "data_gaps": ["walking gap"]}


def _scope_records(tmp_path, monkeypatch, settings, context, ground_context=WALKING_CONTEXT):
    """The records, rendering contexts and fitted inputs of a flown scope (``regional``) and a
    walked one inverted in one campaign under ``settings``, the flown campaign's ``context`` and
    the walking campaign's ``ground_context``, the fit itself stubbed."""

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
        ground_context=ground_context,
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
    campaign's walked blocks carry neither its production checks nor its flown acceptance."""

    context = {
        "campaign_status": "PROVISIONAL_NON_SCORING",
        "production_correction_checks": _checks("base_diurnal_coverage_complete"),
        "campaign_flight_dates": FLIGHT_DATES,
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
    for key in ("production_correction_checks", "campaign_flight_dates"):
        assert key not in records[walked] and key not in rendered[walked]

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
    # The base fits' schedule records the peak memory the test process has held so far, which
    # grows with whatever it ran before; it is how the fits ran, not what they found.
    before, after = (
        {
            scope: {key: value for key, value in record.items() if key != "base_fit_schedule"}
            for scope, record in records.items()
        }
        for records in (before, after)
    )
    assert after[walked] == before[walked]
    flown = dict(after["regional"])
    assert flown.pop("flown_decision_use") == FLOWN_ACCEPTANCE
    assert flown == before["regional"]


def test_a_walked_block_is_recorded_under_the_walking_campaign_not_the_flown_one(
    tmp_path, monkeypatch
):
    """A flown campaign that passed every production check is ``PRODUCTION``; the walking
    campaign inverted beside it never is. Its walked block's record and products carry the
    walking campaign's status and gaps, so the model stays diagnostic with no acceptance
    declared, and none of the flown survey's checks, days, uncertainty basis or gaps."""

    flown = {
        "campaign_status": "PRODUCTION",
        "production_correction_checks": _checks(),
        "campaign_flight_dates": FLIGHT_DATES,
        "inversion_uncertainty_basis": "explicit inversion noise floor",
        "data_gaps": ["flown gap"],
    }
    records, rendered, _fitted, walked = _scope_records(
        tmp_path, monkeypatch, CampaignSettings(target_epsg=32649), flown
    )
    assert records["regional"]["campaign_status"] == "PRODUCTION"
    assert records["regional"]["interpretation_status"].startswith("PRODUCTION_CORRECTED")
    walking = records[walked]
    assert walking["campaign_status"] == rendered[walked]["campaign_status"]
    assert walking["campaign_status"] == "PROVISIONAL_NON_SCORING"
    assert walking["interpretation_status"].startswith("PROVISIONAL")
    assert walking["data_gaps"] == ["walking gap"]
    for key in ("production_correction_checks", "campaign_flight_dates"):
        assert key not in walking and key not in rendered[walked]
    assert "explicit inversion noise floor" not in json.dumps(walking)
    assert not magnetic_model_support({**_metadata(None), **walking}, "scalar").eligible


def test_a_flown_campaign_s_walked_blocks_need_the_walking_campaign_s_context(tmp_path):
    """Inverting a flown and a walked survey together without the walking campaign's own context
    would record the walked blocks under the flown campaign's status, so it is refused."""

    from mining_pipeline.core.magnetics import numerical_inversion as driver
    from tests.test_magnetic_field_basis import _frame

    frame = _frame()
    with pytest.raises(ValueError, match="walking campaign's context"):
        driver.run_inversions(
            frame,
            None,
            tmp_path,
            CampaignSettings(target_epsg=32649),
            mode="scalar",
            render_products=lambda *_a, **_kw: (),
            context={"campaign_status": "PRODUCTION"},
            ground_observations=frame,
        )


def test_invert_campaign_hands_the_walked_blocks_the_walking_campaign_s_context(
    tmp_path, monkeypatch
):
    """``invert_campaign`` gives a flown campaign's walked blocks the walking campaign's status
    and gaps, as the manifest's ``ground_campaign`` records them, and the walked readings' error
    model; the flown blocks keep the flown campaign's."""

    from mining_pipeline.core.magnetics.contracts import CampaignStatus, ProcessingState
    from mining_pipeline.engine.workflows import magnetic_inversions

    captured = {}

    def run(_observations, _targets, _output_dir, _settings, **kwargs):
        captured.update(kwargs)
        return (), {}

    monkeypatch.setattr(magnetic_inversions, "run_inversions", run)
    state = ProcessingState()
    state.status = CampaignStatus.PRODUCTION
    state.gaps.append("flown gap")
    walked = SimpleNamespace(
        observations=pd.DataFrame({"line_id": ["W1"]}),
        coverage=None,
        metrics={"status": "PROVISIONAL_NON_SCORING"},
        gaps=("walking gap",),
    )
    survey = SimpleNamespace(
        airborne=True,
        state=state,
        ground_campaign=walked,
        terrain_samples_complete=True,
        production=True,
        observations=pd.DataFrame(
            {"line_id": ["L1"], "timestamp_utc": [READING_TIMES[0]], "uncertainty_nt": [1.0]}
        ),
        ties=pd.DataFrame(TIES),
        coverage=None,
        dem_path=None,
    )
    magnetic_inversions.invert_campaign(
        survey,
        (),
        targets=None,
        output_dir=tmp_path,
        settings=CampaignSettings(target_epsg=32649, inversion_mode="scalar"),
    )
    assert captured["context"]["campaign_status"] == "PRODUCTION"
    assert captured["context"]["data_gaps"] == ["flown gap"]
    assert captured["ground_context"] == {
        "campaign_status": "PROVISIONAL_NON_SCORING",
        "inversion_uncertainty_basis": magnetic_inversions.ERROR_MODEL,
        "data_gaps": ["walking gap"],
    }


#: The times of a flown campaign's production-line readings and of its tie lines, all within the
#: acceptance's days.
READING_TIMES = ("2026-12-04T03:00:00+00:00", "2026-12-07T05:00:00+00:00", "2026-12-10T09:00:00Z")
TIES = {"start_utc": ["2026-12-05T02:00:00+00:00"], "end_utc": ["2026-12-05T02:20:00+00:00"]}


def _inverted_flown_campaign(
    tmp_path, monkeypatch, settings, checks, *, times=READING_TIMES, ties=TIES
):
    """What ``invert_campaign`` hands the inversions of a flown campaign whose checks are
    ``checks``, whose production lines' readings were taken at ``times`` and whose tie lines
    are ``ties``: the readings and the context, with the campaign's state after it."""

    from mining_pipeline.core.magnetics.contracts import ProcessingState
    from mining_pipeline.engine.workflows import magnetic_inversions

    captured = []

    def run(observations, _targets, _output_dir, _settings, **kwargs):
        captured.append((observations.copy(), kwargs["context"]))
        return (), {}

    monkeypatch.setattr(magnetic_inversions, "run_inversions", run)
    state = ProcessingState()
    state.checks.update(checks)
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
                "timestamp_utc": list(times),
                "levelled_nt": [1.0, 2.0, 3.0],
                "uncertainty_nt": [0.5, 1.0, 6.0],
            }
        ),
        ties=pd.DataFrame(ties),
        coverage=None,
        dem_path=None,
    )
    magnetic_inversions.invert_campaign(
        survey, (), targets=None, output_dir=tmp_path, settings=settings
    )
    ((readings, context),) = captured
    return readings, context, state


def test_a_flown_record_holds_every_production_check_and_the_acceptance_changes_no_reading(
    tmp_path, monkeypatch
):
    """The context every scope of a flown campaign is recorded with holds all six production
    checks, the network's completeness and the days of its flights; the campaign's status, the
    readings' uncertainty floor and the context are the same whether or not the licence accepts
    the flown survey."""

    checks = _checks(
        "base_diurnal_coverage_complete", "platform_compensation", "tie_line_network_complete"
    )
    runs = [
        _inverted_flown_campaign(tmp_path, monkeypatch, settings, checks)
        for settings in (
            CampaignSettings(target_epsg=32649, inversion_mode="scalar"),
            CampaignSettings(
                target_epsg=32649, inversion_mode="scalar", flown_decision_use=FLOWN_ACCEPTANCE
            ),
        )
    ]
    (plain_readings, plain_context, plain), (accepted_readings, accepted_context, accepted) = runs
    pd.testing.assert_frame_equal(plain_readings, accepted_readings)
    assert plain_readings["uncertainty_nt"].tolist() == [4.0, 4.0, 6.0]
    assert plain_context == accepted_context
    assert "flown_decision_use" not in plain_context
    assert [state.status.value for state in (plain, accepted)] == ["PROVISIONAL_NON_SCORING"] * 2
    assert plain.metrics == accepted.metrics
    assert plain_context["campaign_flight_dates"] == FLIGHT_DATES
    recorded = plain_context["production_correction_checks"]
    assert {"geometry_valid", "sensor_qaqc_valid"} <= set(recorded)
    assert recorded["tie_line_network_complete"] is False
    assert production_checks(recorded) == {
        "geometry_valid": True,
        "sensor_qaqc_valid": True,
        "platform_compensation": False,
        "base_diurnal_coverage_complete": False,
        "tie_line_leveling_passed": True,
        "terrain_clearance_resolved": True,
    }
    # The acceptance leaves the incomplete network out, so it covers nothing; naming it covers.
    assert (
        accepted_provisional_use({**plain_context, "flown_decision_use": FLOWN_ACCEPTANCE}) is None
    )
    with_network = {
        **FLOWN_ACCEPTANCE,
        "accepts": [*FLOWN_ACCEPTANCE["accepts"], "tie_line_network_complete"],
    }
    covered = accepted_provisional_use({**plain_context, "flown_decision_use": with_network})
    assert covered is not None
    assert covered["accepted_checks"] == [
        "platform_compensation",
        "base_diurnal_coverage_complete",
        "tie_line_network_complete",
    ]


_LATE_TIE = {"start_utc": ["2026-12-10T23:50:00Z"], "end_utc": ["2026-12-11T00:10:00Z"]}


@pytest.mark.parametrize(
    "times,ties,dates",
    [
        (
            ("2026-12-04T00:00:00+00:00", "2026-12-07T05:00:00Z", "2026-12-10T23:59:59.900Z"),
            TIES,
            FLIGHT_DATES,
        ),
        (
            ("2026-12-04T03:00:00Z", "2026-12-07T05:00:00Z", "2026-12-11T07:30:00+08:00"),
            TIES,
            FLIGHT_DATES,
        ),
        (
            ("2026-12-04T03:00:00Z", "2026-12-07T05:00:00Z", "2026-12-11T00:00:00.100Z"),
            TIES,
            {"first": "2026-12-04", "last": "2026-12-11"},
        ),
        (
            ("2026-12-03T23:59:59Z", "2026-12-07T05:00:00Z", "2026-12-10T09:00:00Z"),
            TIES,
            {"first": "2026-12-03", "last": "2026-12-10"},
        ),
        (READING_TIMES, _LATE_TIE, {"first": "2026-12-04", "last": "2026-12-11"}),
        (READING_TIMES, {"geometry": []}, FLIGHT_DATES),
    ],
    ids=[
        "boundary-instants",
        "local-time-same-utc-day",
        "one-reading-a-day-late",
        "one-reading-a-day-early",
        "tie-flown-a-day-late",
        "no-tie-lines",
    ],
)
def test_the_campaign_s_flight_days_are_the_utc_days_of_every_flown_reading(
    tmp_path, monkeypatch, times, ties, dates
):
    """The days a run records are those of every production-line reading and tie line of the
    campaign, counted in UTC; one reading or tie a day outside the acceptance's days leaves the
    campaign's models diagnostic."""

    settings = CampaignSettings(
        target_epsg=32649, inversion_mode="scalar", flown_decision_use=FLOWN_ACCEPTANCE
    )
    checks = _checks("base_diurnal_coverage_complete")
    _readings, context, _state = _inverted_flown_campaign(
        tmp_path, monkeypatch, settings, checks, times=times, ties=ties
    )
    assert context["campaign_flight_dates"] == dates
    record = {**_metadata(), **context, "flown_decision_use": settings.flown_decision_use}
    assert magnetic_model_support(record, "scalar").eligible is (dates == FLIGHT_DATES)


def test_a_campaign_with_a_reading_or_tie_without_a_time_has_no_flight_days():
    from mining_pipeline.engine.workflows.magnetic_inversions import campaign_flight_dates

    readings = pd.DataFrame({"timestamp_utc": list(READING_TIMES)})
    assert campaign_flight_dates(readings, pd.DataFrame(TIES)) == FLIGHT_DATES
    untimed = pd.DataFrame({"timestamp_utc": [*READING_TIMES, None]})
    assert campaign_flight_dates(untimed, pd.DataFrame(TIES)) is None
    untimed_tie = pd.DataFrame({"start_utc": [None], "end_utc": ["2026-12-05T02:20:00Z"]})
    assert campaign_flight_dates(readings, untimed_tie) is None
    nothing = pd.DataFrame({"timestamp_utc": pd.Series([], dtype=object)})
    assert campaign_flight_dates(nothing, pd.DataFrame({"geometry": []})) is None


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
    context = {key: record[key] for key in CAMPAIGN_RECORD_KEYS if key in record}
    document, scene_records, parts = _real_bodies(tmp_path, monkeypatch, context, record)
    quoted = f"{ACCEPTED_ON} without base-station coverage of every reading. " + FLOWN_BASIS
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


def test_the_status_an_acceptance_covers_is_the_campaign_status_word():
    from mining_pipeline.core.magnetics.contracts import CampaignStatus
    from mining_pipeline.core.magnetics.decision_acceptance import ACCEPTED_CAMPAIGN_STATUS

    assert CampaignStatus.PROVISIONAL_NON_SCORING.value == ACCEPTED_CAMPAIGN_STATUS


def test_a_reading_stands_on_its_terrain_in_the_readings_frame_or_on_none():
    import pandas as pd

    from mining_pipeline.core.magnetics.qaqc import stand_on_terrain

    readings = pd.DataFrame({"gps_altitude_m": [1030.0, 1041.5]})
    stand_on_terrain(readings, np.array([1000.0, np.nan]), -2.5)
    assert readings["terrain_m"].tolist()[0] == 997.5 and np.isnan(readings["terrain_m"][1])
    assert readings["agl_m"].tolist()[0] == 32.5 and np.isnan(readings["agl_m"][1])
    assert readings["terrain_vertical_offset_m"].tolist() == [-2.5, -2.5]
    without = pd.DataFrame({"gps_altitude_m": [1030.0]})
    stand_on_terrain(without, np.nan, 0.0)
    assert without[["terrain_raw_m", "terrain_m", "agl_m"]].isna().all().all()
