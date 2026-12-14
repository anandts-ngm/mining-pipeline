"""A licence's declarations behind a flown campaign's checks say which flights they cover
(audit of 13cc647d, MAG-10): a declaration limited to the days of its flights leaves a later
flight unaccepted, a deliberate licence-wide one covers every flight, and one naming neither,
as every declaration made before 14 December 2026, keeps covering every flight but the run
names the flights flown after the day it was made."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics import flown_checks
from mining_pipeline.core.magnetics.contracts import (
    CampaignSettings,
    MagneticCampaignError,
    ProcessingState,
)
from mining_pipeline.core.magnetics.decision_acceptance import (
    checked_acceptance,
    declaration_coverage,
)

BASIS = "line noise p95 0.145 nT against 0.5 nT on the flights of 4-10 December"
LEGACY = {"accepted_on": "2026-12-11", "basis": BASIS}
SCOPED = {**LEGACY, "flights_from": "2026-12-04", "flights_until": "2026-12-10"}
LICENCE = {**LEGACY, "licence_wide": True}


def _declared(declaration):
    checked = checked_acceptance(declaration, "x")
    assert checked is not None
    return checked


def _lines(days, *, short=()):
    return pd.DataFrame(
        {
            "line_id": [f"MAG-L{index:03d}" for index in range(len(days))],
            "start_utc": [f"{day}T03:00:00+00:00" for day in days],
            "length_m": 600.0,
            "line_acceptance": [
                "PROVISIONAL_SHORT_LINE" if index in short else "PRODUCTION"
                for index in range(len(days))
            ],
            "noise_100hz_nt": 0.1,
            "noise_10hz_nt": 0.1,
        }
    )


def test_a_declaration_states_its_scope_or_none():
    assert checked_acceptance(LEGACY, "x") == LEGACY
    assert checked_acceptance(SCOPED, "x") == SCOPED
    assert checked_acceptance(LICENCE, "x") == LICENCE
    for wrong, reason in (
        ({**LEGACY, "flights_from": "2026-12-04"}, "both flights_from and flights_until"),
        ({**SCOPED, "flights_until": "2026-12-01"}, "before flights_from"),
        ({**SCOPED, "licence_wide": True}, "either"),
        ({**LEGACY, "licence_wide": False}, "licence_wide"),
        ({**LEGACY, "licence_wide": "yes"}, "licence_wide"),
    ):
        with pytest.raises(ValueError, match=reason):
            checked_acceptance(wrong, "x")


@pytest.mark.parametrize(
    ("declaration", "scope", "uncovered", "after"),
    [
        (SCOPED, "flights", ["2026-12-11", "2026-12-12"], []),
        (LICENCE, "licence_wide", [], []),
        (LEGACY, "unscoped", [], ["2026-12-12"]),
    ],
)
def test_coverage_of_a_later_flight(declaration, scope, uncovered, after):
    days = ["2026-12-04", "2026-12-10", "2026-12-11", "2026-12-12", "2026-12-04"]
    coverage = declaration_coverage(_declared(declaration), days)
    assert coverage["scope"] == scope
    assert coverage["uncovered_days"] == uncovered
    assert coverage["days_after_declaration"] == after
    assert coverage["covers"] is (not uncovered)
    # The order and repetition of the flights change nothing.
    again = declaration_coverage(_declared(declaration), sorted(days)[::-1])
    assert again == coverage


@pytest.mark.parametrize(
    ("declaration", "passes"), [(SCOPED, False), (LICENCE, True), (LEGACY, True)]
)
def test_each_flown_check_applies_its_declaration_s_scope(declaration, passes):
    """A later flight, flown on 12 December, joins flights the declarations were made for."""

    days = ["2026-12-04", "2026-12-08", "2026-12-12"]
    settings = CampaignSettings(
        target_epsg=32649,
        short_line_acceptance=declaration,
        sensor_qaqc_acceptance=declaration,
        vertical_reference_acceptance=declaration,
    )
    state = ProcessingState()
    flown_checks.line_geometry(state, _lines(days, short=(0, 2)), settings, None)
    flown_checks.sensor_noise(state, _lines(days), settings)
    assert state.checks["geometry_valid"] is passes
    assert state.checks["sensor_qaqc_valid"] is passes
    readings = pd.DataFrame(
        {"timestamp_utc": [f"{day}T03:00:00Z" for day in days], "agl_m": [40.0, 41.0, 39.0]}
    )
    flown_checks.vertical_reference(state, readings, None, settings)
    assert state.checks["vertical_reference_validated"] is passes
    for name in (
        "short_line_acceptance",
        "sensor_qaqc_acceptance",
        "vertical_reference_acceptance",
    ):
        coverage = json.loads(str(state.metrics[f"{name}_coverage"]))
        assert coverage["covers"] is passes
    notes = " ".join(state.gaps)
    if declaration is LEGACY:
        assert "names no flights" in notes and "2026-12-12" in notes
    if declaration is SCOPED:
        assert "2026-12-12" in notes and "not covered" in notes


def test_without_a_declaration_nothing_is_accepted():
    state = ProcessingState()
    settings = CampaignSettings(target_epsg=32649)
    flown_checks.line_geometry(state, _lines(["2026-12-04"], short=(0,)), settings, None)
    flown_checks.sensor_noise(state, _lines(["2026-12-04"]), settings)
    assert state.checks["geometry_valid"] is False
    assert state.checks["sensor_qaqc_valid"] is False
    assert not any(name.endswith("_coverage") for name in state.metrics)
    clean = ProcessingState()
    flown_checks.line_geometry(clean, _lines(["2026-12-04"]), settings, None)
    assert clean.checks["geometry_valid"] is True


def test_a_later_flight_outside_a_scoped_declaration_keeps_the_sensor_qaqc_unvalidated():
    settings = CampaignSettings(target_epsg=32649, sensor_qaqc_acceptance=SCOPED)
    state = ProcessingState()
    flown_checks.sensor_noise(state, _lines(["2026-12-04", "2026-12-12"]), settings)
    assert state.checks["sensor_noise_within_limit"] is True
    assert state.checks["sensor_qaqc_valid"] is False
    inside = ProcessingState()
    flown_checks.sensor_noise(inside, _lines(["2026-12-04", "2026-12-10"]), settings)
    assert inside.checks["sensor_qaqc_valid"] is True
    noisy = _lines(["2026-12-04", "2026-12-10"]).assign(noise_100hz_nt=np.full(2, 9.0))
    loud = ProcessingState()
    flown_checks.sensor_noise(loud, noisy, settings)
    # A declaration never makes noisy readings pass.
    assert loud.checks["sensor_qaqc_valid"] is False


def test_the_licence_configuration_takes_a_scope():
    from mining_pipeline.config import Acceptance

    assert Acceptance.model_validate(SCOPED).model_dump(exclude_none=True) == SCOPED
    assert Acceptance.model_validate(LICENCE).model_dump(exclude_none=True) == LICENCE
    assert Acceptance.model_validate(LEGACY).model_dump(exclude_none=True) == LEGACY
    with pytest.raises(MagneticCampaignError, match="flights_from"):
        CampaignSettings(
            target_epsg=32649, short_line_acceptance={**LEGACY, "flights_from": "2026-12-04"}
        )
