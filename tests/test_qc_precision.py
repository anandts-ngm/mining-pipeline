import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.geochemistry.qc_controls import crm_drift, repeat_precision


def _pairs(s0, k, concentrations, seed):
    rng = np.random.default_rng(seed)
    sd = s0 + k * concentrations
    frame = pd.DataFrame(
        {
            "first": concentrations + rng.normal(0, sd),
            "second": concentrations + rng.normal(0, sd),
        }
    )
    frame.attrs["element"] = "Cu"
    return frame


def test_thompson_howarth_recovers_a_known_precision_line():
    concentrations = np.exp(np.random.default_rng(1).uniform(np.log(50), np.log(5000), 4000))
    model = repeat_precision(_pairs(10.0, 0.05, concentrations, seed=2))
    assert model is not None
    assert model.element == "Cu"
    assert model.s0_ppm == pytest.approx(10.0, abs=4.0)
    assert model.k == pytest.approx(0.05, abs=0.01)
    assert model.sd_ppm(1000.0) == pytest.approx(60.0, rel=0.15)


def test_too_few_pairs_give_no_precision_model():
    assert repeat_precision(_pairs(5.0, 0.1, np.full(15, 100.0), seed=3)) is None


def test_misclassification_is_one_half_at_the_threshold_and_vanishes_far_from_it():
    concentrations = np.exp(np.random.default_rng(4).uniform(np.log(50), np.log(5000), 2000))
    model = repeat_precision(_pairs(10.0, 0.05, concentrations, seed=5))
    assert model is not None
    q = model.misclassification(np.array([300.0, 3000.0]), 300.0)
    assert q[0] == pytest.approx(0.5)
    assert q[1] < 1e-6


def test_crm_drift_separates_constant_bias_from_a_trend():
    start = pd.Timestamp("2026-08-01")
    days = np.arange(20)
    biased = pd.DataFrame(
        {
            "code": "OREAS 502d",
            "element": "Cu",
            "value_ppm": 1100.0 + np.random.default_rng(6).normal(0, 5, 20),
            "certified_ppm": 1000.0,
            "measured_at": start + pd.to_timedelta(days, unit="D"),
        }
    )
    drifting = biased.assign(
        code="OREAS 24d",
        value_ppm=1000.0 + 5.0 * days + np.random.default_rng(7).normal(0, 2, 20),
    )
    result = crm_drift(pd.concat([biased, drifting])).set_index("code")
    assert result.loc["OREAS 502d", "verdict"] == "BIAS"
    assert result.loc["OREAS 502d", "mean_bias_pct"] == pytest.approx(10.0, abs=1.0)
    assert result.loc["OREAS 24d", "verdict"] in {"DRIFT", "BIAS_AND_DRIFT"}
    assert result.loc["OREAS 24d", "drift_pct_per_30_days"] == pytest.approx(15.0, abs=2.0)
