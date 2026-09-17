"""The airborne/ground overlap, modelled as an offset and as a gain."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics.interpretation import (
    _overlap_difference,
    overlap_agreement,
)


def _pair(gain: float, intercept: float, *, noise: float = 0.0, count: int = 400):
    rng = np.random.default_rng(11)
    easting = np.linspace(0.0, 4_000.0, count)
    northing = np.full(count, 500.0)
    air = rng.normal(0.0, 300.0, count)
    gnd = gain * air + intercept + rng.normal(0.0, noise, count)
    airborne = pd.DataFrame({"easting_m": easting, "northing_m": northing, "tmi_anomaly_nt": air})
    ground = pd.DataFrame({"easting_m": easting, "northing_m": northing, "tmi_anomaly_nt": gnd})
    return airborne, ground


def test_pure_offset_is_reported_as_an_offset():
    airborne, ground = _pair(1.0, 120.0)
    agreement = overlap_agreement(airborne, ground)
    assert agreement is not None
    assert agreement.median_difference_nt == pytest.approx(120.0, abs=1.0)
    assert agreement.gain == pytest.approx(1.0, abs=0.01)
    # a constant offset is already perfect, so the gain must not claim to beat it
    assert not agreement.prefers_gain


def test_a_gain_is_not_mistaken_for_an_offset():
    airborne, ground = _pair(1.234, 8.4, noise=40.0)
    agreement = overlap_agreement(airborne, ground)
    assert agreement is not None
    assert agreement.gain == pytest.approx(1.234, abs=0.02)
    assert agreement.intercept_nt == pytest.approx(8.4, abs=15.0)
    assert agreement.correlation > 0.95
    # the whole point: a constant cannot absorb an amplitude difference
    assert agreement.residual_sigma_gain_nt < agreement.residual_sigma_offset_nt
    assert agreement.prefers_gain


def test_metrics_keep_the_name_the_campaign_already_published():
    airborne, ground = _pair(1.2, 0.0, noise=20.0)
    metrics = overlap_agreement(airborne, ground).as_metrics()
    assert "merged_overlap_median_difference_nt" in metrics
    assert metrics["merged_overlap_prefers_gain"] == 1
    assert metrics["merged_overlap_pairs"] > 0


def test_legacy_helper_still_returns_the_median_alone():
    airborne, ground = _pair(1.0, -75.0)
    assert _overlap_difference(airborne, ground) == pytest.approx(-75.0, abs=1.0)


def test_too_few_pairs_reports_nothing_rather_than_a_number():
    airborne, ground = _pair(1.1, 0.0, count=5)
    assert overlap_agreement(airborne, ground) is None
    assert _overlap_difference(airborne, ground) is None


def test_surveys_that_never_meet_report_nothing():
    airborne, ground = _pair(1.1, 0.0)
    ground = ground.assign(northing_m=ground["northing_m"] + 10_000.0)
    assert overlap_agreement(airborne, ground) is None


def test_flat_airborne_field_does_not_invent_a_gain():
    airborne, ground = _pair(1.0, 50.0)
    airborne = airborne.assign(tmi_anomaly_nt=0.0)
    ground = ground.assign(tmi_anomaly_nt=50.0)
    agreement = overlap_agreement(airborne, ground)
    assert agreement is not None
    assert agreement.gain == pytest.approx(1.0)
    assert not agreement.prefers_gain


def _noisy_pair(gain: float, noise: float, count: int = 3000):
    """Both surveys noisy - which is the case least squares gets wrong."""

    rng = np.random.default_rng(19)
    truth = rng.normal(0.0, 300.0, count)
    easting = np.linspace(0.0, 30_000.0, count)
    northing = np.full(count, 100.0)
    airborne = pd.DataFrame(
        {
            "easting_m": easting,
            "northing_m": northing,
            "tmi_anomaly_nt": truth + rng.normal(0.0, noise, count),
        }
    )
    ground = pd.DataFrame(
        {
            "easting_m": easting,
            "northing_m": northing,
            "tmi_anomaly_nt": gain * truth + rng.normal(0.0, noise, count),
        }
    )
    return airborne, ground


def test_noise_in_both_surveys_does_not_flatten_the_gain():
    """Least squares charges all the error to one axis and reports a gain that is too small.

    With equal noise on both, ordinary least squares attenuates 1.234 toward 1.0 as the noise
    grows - so a real amplitude difference between instruments reads as agreement, and the
    merged sheet keeps a mismatch nobody was told about.
    """

    airborne, ground = _noisy_pair(1.234, noise=150.0)
    agreement = overlap_agreement(airborne, ground)
    assert agreement is not None
    ols = float(
        np.polyfit(airborne["tmi_anomaly_nt"].to_numpy(), ground["tmi_anomaly_nt"].to_numpy(), 1)[0]
    )
    assert ols < 1.15, "the premise: least squares should be badly attenuated here"
    assert agreement.gain == pytest.approx(1.234, abs=0.06)
    assert agreement.gain > ols


def test_the_fit_does_not_depend_on_which_survey_is_called_x():
    """Two instruments measuring one field have no privileged axis, so neither should the fit."""

    airborne, ground = _noisy_pair(1.25, noise=120.0)
    forward = overlap_agreement(airborne, ground)
    reverse = overlap_agreement(ground, airborne)
    assert forward is not None and reverse is not None
    assert forward.gain == pytest.approx(1.0 / reverse.gain, rel=0.02)
