"""Shared geochemical statistics.

The fence itself is exercised through ``tests/test_pxrf.py`` (pxrf delegates here); these pin
the shared machinery the lab-assay phases will inherit.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import geochem


def test_reverse_km_retains_censored_mass_and_handles_tied_detection_limits():
    # Risk sets at 8, 4, <3, 2 give masses 1/4, 1/4, 0, 1/2.
    np.testing.assert_allclose(
        geochem.reverse_km_quantiles([2, 4, 8], [3], [0.25, 0.5, 0.75, 1]), [2, 2, 4, 8]
    )
    # The two <5 records leave half the population unresolved below the first detection.
    result = geochem.reverse_km_quantiles([10, 20], [5, 5], [0.25, 0.5, 0.75, 1])
    assert np.isnan(result[:2]).all()
    np.testing.assert_allclose(result[2:], [10, 20])
    np.testing.assert_allclose(geochem.reverse_km_quantiles([2, 3], [3], [0.5, 1]), [2, 3])


def test_the_reverse_km_distribution_gives_each_detection_its_share_and_takes_weights():
    """The estimate of the first case above, as shares: half the population at 2, a quarter at
    4 and at 8. A weight counts as that many equal observations, and unit weights reproduce
    scipy's Kaplan-Meier estimate of the reflected data."""

    from scipy.stats import CensoredData, ecdf

    distribution = geochem.reverse_km_distribution([2, 4, 8], [3])
    np.testing.assert_allclose(distribution.values, [2, 4, 8])
    np.testing.assert_allclose(distribution.below, [0, 0.5, 0.75])
    np.testing.assert_allclose(distribution.at_or_below, [0.5, 0.75, 1])
    # Two <5 records under two detections: half the population lies below the first detection.
    assert geochem.reverse_km_distribution([10, 20], [5, 5]).below[0] == pytest.approx(0.5)
    weighted = geochem.reverse_km_distribution(
        [2, 4, 8], [3, 5], detected_weights=[2, 1, 3], limit_weights=[1, 2]
    )
    repeated = geochem.reverse_km_distribution([2, 2, 4, 8, 8, 8], [3, 5, 5])
    np.testing.assert_allclose(weighted.at_or_below, repeated.at_or_below)
    np.testing.assert_allclose(weighted.below, repeated.below)
    rng = np.random.default_rng(2)
    detected, limits = rng.lognormal(3, 1, 80).round(1), rng.lognormal(2.5, 0.5, 40).round(1)
    survival = ecdf(CensoredData(uncensored=-detected, right=-limits)).sf
    at_detections = np.isin(-survival.quantiles, detected)
    np.testing.assert_allclose(
        geochem.reverse_km_distribution(detected, limits).below,
        survival.probabilities[at_detections][::-1],
    )
    with pytest.raises(ValueError, match="one positive weight"):
        geochem.reverse_km_distribution([2, 4], [3], detected_weights=[1, 0])


def test_censor_aware_fence_reports_unidentified_quartiles_without_substitution():
    detected = np.arange(10.0, 20.0)
    fence, reason = geochem.background_fence(detected, detection_limits=np.ones(10) * 5)
    assert fence is None and "below detection" in reason
    assert np.isnan(geochem.reverse_km_quantiles([], [1, 2], [0.5, 0.9])).all()


def test_population_statistics_record_unknown_limits_and_use_known_limits():
    values = [float(v) for v in (*range(10, 20), 200)]
    table = _tidy("Cu", values, censored=2)
    table["detection_limit_ppm"] = np.where(table.censored, 5.0, np.nan)
    result = geochem.element_thresholds(table).iloc[0]
    assert result.population_method == "REVERSE_KAPLAN_MEIER"
    assert result.censored_readings == 2 and result.unknown_detection_limits == 0
    table.loc[table.censored, "detection_limit_ppm"] = np.nan
    result = geochem.element_thresholds(table).iloc[0]
    assert result.population_method == "DETECTED_ONLY_UNKNOWN_LIMITS"
    assert result.unknown_detection_limits == 2


def _tidy(element: str, detected: list[float], censored: int = 0) -> pd.DataFrame:
    rows: list[dict[str, object]] = [
        {"element": element, "value_ppm": v, "censored": False} for v in detected
    ]
    rows += [{"element": element, "value_ppm": None, "censored": True}] * censored
    return pd.DataFrame(rows)


def test_element_thresholds_reports_unusable_with_the_reason():
    background = list(np.random.default_rng(3).normal(100, 10, size=40))
    tidy = pd.concat(
        [
            _tidy("Cu", [*background, 40_000.0], censored=5),
            _tidy("Ag", [5.0, 6.0], censored=60),  # too few detections
        ]
    )
    table = geochem.element_thresholds(tidy, elements=("Cu", "Ag", "W")).set_index("element")

    assert bool(table.loc["Cu", "usable"])
    assert table.loc["Cu", "fence_ppm"] < 40_000.0
    assert table.loc["Cu", "detections"] == 41 and table.loc["Cu", "readings"] == 46

    assert not table.loc["Ag", "usable"]
    assert "too few" in table.loc["Ag", "reason"]
    # Unmeasured is a third state again, reported rather than dropped.
    assert not table.loc["W", "usable"]
    assert table.loc["W", "reason"] == "element not measured"


def test_flag_anomalies_writes_null_not_false_where_no_threshold_exists():
    thresholds = pd.DataFrame(
        [
            {"element": "Cu", "usable": True, "fence_ppm": 500.0},
            {"element": "Ag", "usable": False, "fence_ppm": None},
        ]
    )
    wide = pd.DataFrame({"Cu_ppm": [100.0, 900.0], "Ag_ppm": [1.0, 2.0]})
    flagged = geochem.flag_anomalies(wide, thresholds)

    assert flagged["Cu_anomalous"].tolist() == [False, True]
    # "Not screened" must not read as "not anomalous".
    assert flagged["Ag_anomalous"].isna().all()


def test_a_median_ratio_conversion_ignores_a_few_far_readings_and_keeps_their_scatter():
    reading = np.array([10.0, 20.0, 40.0, 80.0, 160.0, 320.0, 50.0])
    # Six readings are half the reference; one read a grain and is ten times too high.
    reference = np.r_[reading[:6] * 2.0, 50.0 / 10.0]
    conversion = geochem.median_ratio_conversion(reference, reading)
    assert conversion.pairs == 7
    assert conversion.factor == pytest.approx(2.0)
    # Six of seven agree exactly, so the median absolute deviation, and the scatter, is zero.
    assert conversion.log_sd == pytest.approx(0.0)
    assert conversion.scatter_factor == pytest.approx(1.0)
    with pytest.raises(ValueError, match="detected, positive"):
        geochem.median_ratio_conversion([1.0, 0.0], [1.0, 1.0])
