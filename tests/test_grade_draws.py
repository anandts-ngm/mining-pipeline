import dataclasses
import math

import numpy as np
import pytest
from scipy import stats

from mining_pipeline.core.drilling.grade_draws import (
    SamplingSettings,
    sample_latent,
    sample_ranges,
)
from mining_pipeline.core.geostatistics import Anisotropy, CovarianceModel

#: A spherical model with a 0.3 nugget, its major axis vertical (down a vertical hole).
MODEL = CovarianceModel("spherical", 0.7, 60.0, 0.3, Anisotropy(90.0, 90.0, 90.0, 1.0, 1.0))


def _conditional(points, errors, known, values, wanted):
    """Mean and covariance of the scores at ``wanted`` given the scores at ``known``."""

    covariance = MODEL.covariance(MODEL.lags(points, points))
    covariance[np.diag_indices_from(covariance)] = MODEL.sill + errors
    k = covariance[np.ix_(wanted, known)]
    weights = np.linalg.solve(covariance[np.ix_(known, known)], k.T).T
    return weights @ values, covariance[np.ix_(wanted, wanted)] - weights @ k.T


def _line(depths):
    return np.column_stack([np.zeros(len(depths)), np.zeros(len(depths)), -np.asarray(depths)])


def test_a_censored_score_is_drawn_from_its_truncated_normal_conditional():
    points = _line([0.0, 10.0, 20.0, 30.0])
    errors = np.full(4, 0.3)
    scores = np.array([1.2, 0.8, 0.0, 1.5])
    bounds = np.column_stack([scores, scores])
    bounds[2] = [-1.0, 0.2]
    settings = SamplingSettings(range_draws=0, censored_draws=3000)
    latent, structure, record = sample_latent(
        points, scores, bounds, errors, [MODEL], settings, np.random.default_rng(5), moves=60
    )
    draws = latent[0, :, 2]
    assert ((draws >= -1.0) & (draws <= 0.2)).all()
    assert (latent[0][:, [0, 1, 3]] == scores[[0, 1, 3]]).all()
    assert np.isfinite(structure[0, :, 2]).all() and np.isnan(structure[0, :, 0]).all()
    mean, covariance = _conditional(points, errors, [0, 1, 3], scores[[0, 1, 3]], [2])
    sd = math.sqrt(covariance[0, 0])
    exact = stats.truncnorm((-1.0 - mean[0]) / sd, (0.2 - mean[0]) / sd, mean[0], sd)
    assert draws.mean() == pytest.approx(exact.mean(), abs=4 * exact.std() / math.sqrt(len(draws)))
    assert draws.std() == pytest.approx(exact.std(), rel=0.08)
    assert stats.kstest(draws, exact.cdf).pvalue > 0.001
    assert record["moves"] == 60 and record["composites"] == 1


def test_two_correlated_censored_scores_match_brute_force_rejection():
    points = _line([0.0, 6.0, 12.0, 40.0])
    errors = np.array([0.3, 0.2, 0.4, 0.3])
    scores = np.array([1.0, 0.0, 0.0, -0.5])
    box = np.array([[-0.5, 0.4], [0.3, 3.0]])
    bounds = np.column_stack([scores, scores])
    bounds[1:3] = box
    settings = SamplingSettings(range_draws=0, censored_draws=3000)
    latent, _, _ = sample_latent(
        points, scores, bounds, errors, [MODEL], settings, np.random.default_rng(6), moves=80
    )
    drawn = latent[0][:, 1:3]
    mean, covariance = _conditional(points, errors, [0, 3], scores[[0, 3]], [1, 2])
    proposals = np.random.default_rng(7).multivariate_normal(mean, covariance, 400_000)
    inside = ((proposals >= box[:, 0]) & (proposals <= box[:, 1])).all(axis=1)
    reference = proposals[inside]
    assert ((drawn >= box[:, 0]) & (drawn <= box[:, 1])).all()
    assert drawn.mean(axis=0) == pytest.approx(reference.mean(axis=0), abs=0.03)
    assert np.cov(drawn.T) == pytest.approx(np.cov(reference.T), abs=0.02)


def _field(points, model, seed):
    covariance = model.covariance(model.lags(points, points))
    lower = np.linalg.cholesky(covariance + 1e-9 * np.eye(len(points)))
    return lower @ np.random.default_rng(seed).standard_normal(len(points))


def test_range_draws_find_the_true_range_from_many_pairs_and_keep_the_prior_with_few():
    truth = dataclasses.replace(MODEL, range_m=60.0)
    # Twelve vertical holes 15 m apart, sampled every 3 m to 120 m: thousands of pairs inside
    # the 60 m range along every axis.
    holes = [(x, y) for x in (0.0, 15.0, 30.0, 45.0) for y in (0.0, 15.0, 30.0)]
    depths = np.arange(0.0, 120.0, 3.0)
    points = np.vstack(
        [np.column_stack([np.full(40, x), np.full(40, y), -depths]) for x, y in holes]
    )
    scores = _field(points, truth, 8)
    errors = np.full(len(points), truth.nugget)
    wrong = dataclasses.replace(truth, range_m=180.0)
    models, weights, record = sample_ranges(
        points, scores, errors, wrong, SamplingSettings(), np.random.default_rng(9)
    )
    assert len(models) == len(weights) == record["draws"] == 64
    assert weights.sum() == pytest.approx(1.0) and (weights >= 0).all()
    assert 40.0 < record["ranges_m"]["major"]["median"] < 90.0
    assert record["ranges_m"]["major"]["log_sd"] < 0.3
    # The proposal was shaped on the posterior, so no few nodes carry the weight.
    assert record["weights"]["effective_sample_size"] > 0.4 * 64
    # Five composites 500 m apart share no pair within any plausible range: the likelihood
    # cannot tell ranges apart, and the weighted nodes spread as the prior does.
    lonely = np.column_stack([500.0 * np.arange(5), np.zeros(5), np.zeros(5)])
    models, weights, record = sample_ranges(
        lonely,
        np.random.default_rng(3).standard_normal(5),
        np.full(5, 0.3),
        wrong,
        SamplingSettings(range_draws=64),
        np.random.default_rng(10),
    )
    logs = np.log([m.ranges_m for m in models])
    middle = weights @ logs
    assert np.abs(middle - np.log(180.0)).max() < 0.3
    assert np.sqrt(weights @ (logs - middle) ** 2) == pytest.approx(
        np.full(3, np.log(2.0)), abs=0.2
    )


def _vertical_hole_case():
    points = _line(np.arange(0.0, 120.0, 4.0))
    return points, _field(points, MODEL, 11), np.full(len(points), MODEL.nugget)


def test_range_nodes_without_a_kriging_system_weigh_nothing(monkeypatch):
    import mining_pipeline.core.drilling.grade_draws as grade_draws

    points, scores, errors = _vertical_hole_case()
    build = grade_draws.KrigingSystem.build

    def refusing_long_ranges(at, model, error_variance=None):
        if model.range_m > 75.0:
            raise np.linalg.LinAlgError("Matrix is not positive definite")
        return build(at, model, error_variance)

    monkeypatch.setattr(grade_draws.KrigingSystem, "build", staticmethod(refusing_long_ranges))
    models, weights, record = sample_ranges(
        points, scores, errors, MODEL, SamplingSettings(), np.random.default_rng(12)
    )
    majors = np.array([m.range_m for m in models])
    assert np.isfinite(weights).all() and weights.sum() == pytest.approx(1.0)
    assert (majors > 75.0).any() and (weights[majors > 75.0] == 0.0).all()
    assert record["ranges_without_likelihood"] > 0


def test_range_sampling_names_the_step_no_kriging_system_could_be_built_in(monkeypatch):
    # The Khargant hold-out of 24 November 2026: the pilot found finite likelihoods, then not
    # one proposal point had a kriging system; the NaN weights that followed surfaced only as
    # a non-finite anisotropy several steps later.
    import mining_pipeline.core.drilling.grade_draws as grade_draws

    points, scores, errors = _vertical_hole_case()
    settings = SamplingSettings(range_draws=8, range_proposal_points=16)
    _, _, record = sample_ranges(points, scores, errors, MODEL, settings, np.random.default_rng(4))
    pilot = record["density_evaluations"] - 16 - 8
    build = grade_draws.KrigingSystem.build
    calls = []

    def failing_after_the_pilot(at, model, error_variance=None):
        calls.append(1)
        if len(calls) > pilot:
            raise np.linalg.LinAlgError("Matrix is not positive definite")
        return build(at, model, error_variance)

    monkeypatch.setattr(grade_draws.KrigingSystem, "build", staticmethod(failing_after_the_pilot))
    with pytest.raises(ValueError, match="proposal points: none of the 16 ranges") as raised:
        sample_ranges(points, scores, errors, MODEL, settings, np.random.default_rng(4))
    assert "LinAlgError: Matrix is not positive definite (16 times)" in str(raised.value)


def test_range_sampling_refuses_ranges_whose_start_has_no_likelihood():
    # A negative error variance leaves every range without a kriging system; the slice pilot
    # started there would search for a better density forever.
    points, scores, errors = _vertical_hole_case()
    errors[3] = -0.1
    with pytest.raises(ValueError, match="at the fitted-or-declared ranges"):
        sample_ranges(points, scores, errors, MODEL, SamplingSettings(), np.random.default_rng(1))
    scores[0] = np.nan
    with pytest.raises(ValueError, match="has no score"):
        sample_ranges(
            points, scores, np.abs(errors), MODEL, SamplingSettings(), np.random.default_rng(1)
        )


def test_sampling_settings_are_whole_positive_counts_and_known_names():
    assert SamplingSettings.read({"range_draws": 0, "basis": "why"}).range_draws == 0
    for bad in (
        {"chains": 4},
        {"range_draws": 2.5},
        {"range_draws": 12},
        {"range_proposal_points": 1},
        {"censored_draws": 0},
        {"censored_burn_in": 0},
        {"range_draws": -1},
        {"range_prior_log_sd": 0.0},
        {"censored_draws": True},
    ):
        with pytest.raises(ValueError):
            SamplingSettings.read(bad)
