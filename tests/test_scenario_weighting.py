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


def test_a_set_that_reads_the_geology_beats_the_structure_free_forecast():
    from mining_pipeline.core.geology.scenario_weighting import held_out_scores

    logs = _logs()
    right = logs.observed[None, None, :]
    wrong = (1 - logs.observed)[None, None, :]
    predicted = np.concatenate([right, wrong, wrong], axis=0)
    ll = drill_log_likelihood(
        predicted, logs, categories=2, error_by_hole=0.1, correlation_length_m=10.0
    )
    table = leave_one_hole_out(predicted, logs, ll, categories=2).set_index("hole_id")
    # A is forecast by B's logged shares, 3 of 10 class 0: every sample of A gets (0.3, 0.7).
    expected = (4 * (0.7**2 + 0.7**2) + 6 * (0.3**2 + 0.3**2)) / 10
    assert table.loc["A", "brier_null"] == pytest.approx(expected)
    assert table.loc["A", "log_score_null"] == pytest.approx(
        -(4 * np.log(0.3) + 6 * np.log(0.7)) / 10
    )
    scores = held_out_scores(table.reset_index())
    assert scores["weighted"] == pytest.approx(table["brier_posterior"].mean())
    assert scores["equal"] == pytest.approx(table["brier_prior"].mean())
    assert scores["structure_free"] == pytest.approx(table["brier_null"].mean())
    assert scores["weighted"] < scores["structure_free"]
    assert scores["beats"] is True and scores["finding"] is None


def test_a_set_that_misses_the_geology_does_not_beat_the_structure_free_forecast():
    from mining_pipeline.core.geology.scenario_weighting import held_out_scores

    # Both holes log much the same proportions, but every realisation puts the classes where
    # the holes did not find them: knowing only the proportions forecasts the holes better.
    logs = _logs()
    shifted = np.roll(logs.observed, 5)[None, None, :]
    wrong = (1 - logs.observed)[None, None, :]
    predicted = np.concatenate([shifted, wrong], axis=0)
    ll = drill_log_likelihood(
        predicted, logs, categories=2, error_by_hole=0.1, correlation_length_m=10.0
    )
    table = leave_one_hole_out(predicted, logs, ll, categories=2)
    scores = held_out_scores(table)
    assert min(scores["weighted"], scores["equal"]) > scores["structure_free"]
    assert scores["beats"] is False
    assert "does not beat a structure-free forecast" in scores["finding"]
    assert f"{scores['structure_free']:.2f}" in scores["finding"]


def test_the_structure_free_forecast_weighs_length_and_gives_an_unlogged_class_nothing():
    # B logs class 0 over 1 m and class 1 over 3 m and never class 2, which A logs.
    logs = LoggedClasses(
        hole=np.array(["A", "A", "B", "B"]),
        observed=np.array([0, 2, 0, 1]),
        length_m=np.array([2.0, 2.0, 1.0, 3.0]),
    )
    predicted = np.full((2, 1, 4), OUTSIDE)
    ll = drill_log_likelihood(
        predicted, logs, categories=3, error_by_hole=0.1, correlation_length_m=10.0
    )
    table = leave_one_hole_out(predicted, logs, ll, categories=3).set_index("hole_id")
    # A's samples are forecast (0.25, 0.75, 0): its class 0 scores 0.75^2 + 0.75^2 and its
    # class 2, at probability zero, 0.25^2 + 0.75^2 + 1, finite with no floor.
    assert table.loc["A", "brier_null"] == pytest.approx((1.125 + 1.625) / 2)
    assert np.isfinite(table.loc["A", "log_score_null"])
    # B's are forecast from A's two equal lengths, (0.5, 0, 0.5): its class 0 scores 0.5 and
    # its class 1, which A never logged, 0.25 + 1 + 0.25.
    assert table.loc["B", "brier_null"] == pytest.approx((0.5 + 1.5) / 2)


def test_a_single_logged_hole_has_no_structure_free_forecast():
    from mining_pipeline.core.geology.scenario_weighting import held_out_scores

    logs = LoggedClasses(
        hole=np.array(["A"] * 4), observed=np.array([0, 0, 1, 1]), length_m=np.full(4, 5.0)
    )
    predicted = logs.observed[None, None, :].repeat(2, axis=0)
    ll = drill_log_likelihood(
        predicted, logs, categories=2, error_by_hole=0.1, correlation_length_m=10.0
    )
    table = leave_one_hole_out(predicted, logs, ll, categories=2)
    assert table["brier_null"].isna().all() and table["log_score_null"].isna().all()
    scores = held_out_scores(table)
    assert scores["weighted"] is not None and scores["structure_free"] is None
    assert scores["beats"] is None and scores["finding"] is None
    assert held_out_scores(table.iloc[:0]) == dict.fromkeys(
        ("weighted", "equal", "structure_free", "beats", "finding")
    )


def test_weights_that_beat_equal_weights_but_not_the_proportions_claim_no_skill():
    """STR-07: the log weights may forecast held-out holes better than equal weights and still
    worse than the other holes' logged proportions. The weights are then applied, but the
    negative result stands beside them: no beat is claimed and the finding says why."""

    import pandas as pd

    from mining_pipeline.core.geology.scenario_weighting import held_out_scores

    scored = pd.DataFrame(
        {
            "hole_id": ["A", "B", "C"],
            "brier_posterior": [0.60, 0.70, 0.65],
            "brier_prior": [0.80, 0.85, 0.75],
            "brier_null": [0.40, 0.45, 0.50],
        }
    )
    scores = held_out_scores(scored)
    assert scores["weighted"] < scores["equal"]
    assert scores["beats"] is False
    assert "does not beat a structure-free forecast" in scores["finding"]
    assert "over 3 held-out holes" in scores["finding"]
