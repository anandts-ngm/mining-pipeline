import numpy as np
import pytest

from mining_pipeline.core.drilling.validation import brier_score, interval_iou, log_score, roc_auc
from mining_pipeline.core.geology.scenario_weighting import (
    OUTSIDE,
    LoggedClasses,
    drill_log_likelihood,
    leave_one_hole_out,
    posterior_weights,
)


def _logs():
    hole = np.array(["A"] * 10 + ["B"] * 10)
    observed = np.array([0] * 4 + [1] * 6 + [0] * 3 + [1] * 7)
    return LoggedClasses(hole=hole, observed=observed, length_m=np.full(20, 5.0))


def test_the_model_that_predicts_the_logs_takes_the_weight():
    logs = _logs()
    right = logs.observed[None, None, :].repeat(3, axis=1)
    wrong = (1 - logs.observed)[None, None, :].repeat(3, axis=1)
    predicted = np.concatenate([right, wrong], axis=0)
    ll = drill_log_likelihood(
        predicted, logs, categories=2, error_by_hole=0.1, correlation_length_m=10.0
    )
    weights, ess, alpha = posterior_weights(ll)
    assert weights[0] > 0.999
    assert ess == pytest.approx(1.0, abs=0.01)
    assert alpha == 1.0


def test_tempering_keeps_the_declared_effective_sample_size_and_records_its_power():
    rng = np.random.default_rng(0)
    ll = rng.normal(0, 40, size=(50, 3))
    weights, ess, alpha = posterior_weights(ll, minimum_ess_fraction=0.3)
    assert 0.0 < alpha < 1.0
    assert ess == pytest.approx(15.0, rel=0.02)
    assert weights.sum() == pytest.approx(1.0)
    untempered = posterior_weights(ll)
    assert untempered[1] < ess
    assert np.argmax(weights) == np.argmax(untempered[0])


def test_tempering_by_correlation_length_softens_the_likelihood():
    logs = _logs()
    right = logs.observed[None, None, :]
    shifted = np.roll(logs.observed, 1)[None, None, :]
    predicted = np.concatenate([right, shifted], axis=0)
    sharp = drill_log_likelihood(
        predicted, logs, categories=2, error_by_hole=0.1, correlation_length_m=5.0
    )
    soft = drill_log_likelihood(
        predicted, logs, categories=2, error_by_hole=0.1, correlation_length_m=50.0
    )
    assert posterior_weights(sharp)[0][0] > posterior_weights(soft)[0][0] > 0.5


def test_positions_outside_the_model_are_uninformative_for_every_realisation():
    logs = _logs()
    blind = np.full((2, 1, 20), OUTSIDE)
    ll = drill_log_likelihood(
        blind, logs, categories=2, error_by_hole=0.1, correlation_length_m=10.0
    )
    weights, _, _ = posterior_weights(ll)
    assert weights == pytest.approx([0.5, 0.5])


def test_position_draws_are_averaged_not_maximised():
    logs = _logs()
    right = logs.observed
    wrong = 1 - logs.observed
    always = np.stack([right, right])[None]
    half = np.stack([right, wrong])[None]
    ll = drill_log_likelihood(
        np.concatenate([always, half]),
        logs,
        categories=2,
        error_by_hole=0.1,
        correlation_length_m=10.0,
    )
    assert ll[0, 0] - ll[1, 0] == pytest.approx(np.log(2.0), abs=1e-3)


def test_a_withheld_hole_is_forecast_better_after_learning_from_the_other():
    logs = _logs()
    right = logs.observed[None, None, :]
    wrong = (1 - logs.observed)[None, None, :]
    predicted = np.concatenate([right, wrong, wrong], axis=0)
    ll = drill_log_likelihood(
        predicted, logs, categories=2, error_by_hole=0.1, correlation_length_m=10.0
    )
    table = leave_one_hole_out(predicted, logs, ll, categories=2).set_index("hole_id")
    assert (table["brier_skill"] > 0.5).all()
    assert (table["log_score_posterior"] < table["log_score_prior"]).all()


def test_scoring_rules_match_hand_values():
    assert brier_score([[1.0, 0.0], [0.5, 0.5]], [0, 1]) == pytest.approx(0.25)
    assert log_score([[0.25, 0.75]], [1]) == pytest.approx(-np.log(0.75))
    assert interval_iou([(10, 30)], [(20, 40)]) == pytest.approx(10 / 30)
    assert interval_iou([], []) == 1.0
    assert interval_iou([(0, 5)], []) == 0.0
    assert roc_auc([0.9, 0.8, 0.1, 0.8], [True, True, False, False]) == pytest.approx(0.875)
    assert roc_auc([0.5], [True]) is None


def test_several_withheld_holes_leave_the_weights_together():
    ll = np.array([[-1.0, -5.0, -2.0], [-4.0, -1.0, -2.5], [-2.0, -2.0, -0.5]])
    alone, _, _ = posterior_weights(ll, exclude=1)
    assert np.allclose(alone, posterior_weights(ll[:, [0, 2]])[0])
    both, _, _ = posterior_weights(ll, exclude=[0, 1])
    assert np.allclose(both, posterior_weights(ll[:, [2]])[0])


def test_a_blind_hole_never_pins_the_cover_of_the_model_it_is_tested_against():
    import pandas as pd

    from mining_pipeline.core.drilling.hole_evidence import HoleEvidence
    from mining_pipeline.core.geology.drill_ensemble import model_drill_logs

    evidence = HoleEvidence(
        records=[],
        holes=pd.DataFrame(
            {"hole_id": ["A", "B"], "easting": [500.0, 600.0], "northing": [100.0, 100.0]}
        ),
        classes=pd.DataFrame(
            {"hole_id": ["A", "B"], "from_m": [0.0, 0.0], "to_m": [10.0, 12.0], "text": ["q", "q"]}
        ),
        analyses=pd.DataFrame(),
        composites=pd.DataFrame(),
        rules=(),
    )

    def ground(easting, northing):
        return np.full(len(easting), 900.0)

    logs = model_drill_logs(evidence, terrain=ground, epsg=32649, exclude=["B"])
    assert logs is not None
    assert list(logs.collars.hole_id) == ["A"] and list(logs.lithology.hole_id) == ["A"]
    assert model_drill_logs(evidence, terrain=ground, epsg=32649, exclude=["A", "B"]) is None
