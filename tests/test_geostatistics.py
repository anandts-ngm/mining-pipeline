import numpy as np
import pytest

from mining_pipeline.core.geostatistics import (
    CovarianceModel,
    censored_indicator,
    cross_validate,
    experimental_variogram,
    fit_variogram,
    krige,
)


def _field(model, points, seed):
    from scipy.spatial.distance import cdist

    covariance = model.covariance(cdist(points, points))
    lower = np.linalg.cholesky(covariance + 1e-9 * np.eye(len(points)))
    return lower @ np.random.default_rng(seed).standard_normal(len(points))


def test_variogram_is_zero_at_origin_and_reaches_the_total_sill_at_the_range():
    model = CovarianceModel("spherical", sill=2.0, range_m=100.0, nugget=0.5)
    assert model.variogram(0.0) == 0.0
    assert model.variogram(1e-6) == pytest.approx(0.5, abs=1e-4)
    assert model.variogram(100.0) == pytest.approx(2.5)
    assert model.variogram(1000.0) == pytest.approx(2.5)


def test_kriging_without_nugget_honours_the_data_with_zero_variance():
    points = np.array([[0.0, 0.0], [50.0, 0.0], [0.0, 70.0], [80.0, 90.0]])
    values = np.array([1.0, 3.0, -2.0, 0.5])
    model = CovarianceModel("exponential", sill=1.0, range_m=200.0)
    result = krige(points, values, points, model)
    assert np.allclose(result.estimate, values, atol=1e-8)
    assert np.allclose(result.variance, 0.0, atol=1e-8)


def test_filtered_nugget_does_not_force_the_estimate_through_a_noisy_reading():
    points = np.array([[0.0, 0.0], [10.0, 0.0], [0.0, 10.0]])
    values = np.array([5.0, 0.0, 0.0])
    model = CovarianceModel("spherical", sill=1.0, range_m=100.0, nugget=1.0)
    filtered = krige(points, values, points[:1], model, filter_nugget=True)
    raw = krige(points, values, points[:1], model, filter_nugget=False)
    assert raw.estimate[0] == pytest.approx(5.0)
    assert 0.0 < filtered.estimate[0] < 5.0
    assert filtered.variance[0] > 0.0


def test_far_from_every_observation_the_data_say_nothing_more_than_the_sill():
    points = np.array([[0.0, 0.0], [20.0, 0.0], [0.0, 20.0]])
    model = CovarianceModel("spherical", sill=1.0, range_m=50.0, nugget=0.2)
    values = np.array([1.0, 2.0, 3.0])
    result = krige(points, values, [[5000.0, 5000.0]], model)
    from scipy.spatial.distance import cdist

    inverse = np.linalg.inv(model.covariance(cdist(points, points)))
    generalised_mean = inverse.sum(axis=0) @ values / inverse.sum()
    assert result.estimate[0] == pytest.approx(generalised_mean)
    assert result.relative_variance[0] >= 0.99


def test_simple_kriging_returns_to_the_supplied_mean_far_away():
    points = np.array([[0.0, 0.0], [20.0, 0.0]])
    model = CovarianceModel("spherical", sill=1.0, range_m=50.0)
    result = krige(points, [4.0, 6.0], [[0.0, 0.0], [900.0, 0.0]], model, ordinary=False, mean=1.0)
    assert result.estimate[0] == pytest.approx(4.0)
    assert result.estimate[1] == pytest.approx(1.0)
    assert result.variance[1] == pytest.approx(1.0)


def test_dubrule_leave_one_out_matches_refitting_without_each_point():
    rng = np.random.default_rng(3)
    points = rng.uniform(0, 300, size=(25, 2))
    model = CovarianceModel("spherical", sill=1.0, range_m=150.0, nugget=0.3)
    values = _field(model, points, seed=4)
    fast = cross_validate(points, values, model)
    for index in range(len(values)):
        others = np.delete(np.arange(len(values)), index)
        slow = krige(
            points[others], values[others], points[index : index + 1], model, filter_nugget=False
        )
        assert fast["predicted"][index] == pytest.approx(slow.estimate[0], abs=1e-8)
        assert fast["kriging_variance"][index] == pytest.approx(slow.variance[0], abs=1e-8)


def test_co_located_readings_share_structure_but_not_noise():
    points = np.array([[0.0, 0.0], [0.0, 0.0], [100.0, 0.0], [0.0, 120.0]])
    values = np.array([1.0, 3.0, 0.0, 0.5])
    model = CovarianceModel("spherical", sill=1.0, range_m=300.0, nugget=0.5)
    result = krige(points, values, [[0.0, 0.0]], model)
    assert np.isfinite(result.estimate).all()
    table = cross_validate(points, values, model)
    assert np.isfinite(table.to_numpy()).all()
    assert (table.kriging_variance > 0).all()


def test_weighted_fit_recovers_a_known_structure_and_respects_the_nugget_floor():
    rng = np.random.default_rng(11)
    points = rng.uniform(0, 1000, size=(500, 2))
    truth = CovarianceModel("spherical", sill=1.0, range_m=250.0, nugget=0.2)
    values = _field(truth, points, seed=12)
    experimental = experimental_variogram(points, values, lag_m=40.0, max_distance_m=600.0)
    fitted = fit_variogram(experimental, kind="spherical", nugget_floor=0.15)
    assert fitted.nugget >= 0.15
    assert 150.0 < fitted.range_m < 400.0
    assert 0.6 < fitted.total < 1.8


def test_censored_readings_are_zero_only_when_their_limit_rules_out_exceeding():
    values = np.array([500.0, 20.0, np.nan, np.nan, np.nan])
    censored = np.array([False, False, True, True, False])
    limits = np.array([np.nan, np.nan, 30.0, 300.0, np.nan])
    indicator = censored_indicator(values, 100.0, detection_limits=limits, censored=censored)
    assert indicator[0] == 1.0
    assert indicator[1] == 0.0
    assert indicator[2] == 0.0
    assert np.isnan(indicator[3])
    assert np.isnan(indicator[4])
