import numpy as np
import pytest

from mining_pipeline.core.drilling.trajectories import (
    DeviationModel,
    collar_draws,
    desurvey,
    deviation_draws,
    minimum_curvature,
)


def test_zero_spread_draws_reproduce_the_straight_planned_hole():
    model = DeviationModel(0.0, 0.0, station_m=10.0)
    md, azimuth, dip = deviation_draws(
        225.0, 60.0, 300.0, model, draws=4, rng=np.random.default_rng(0)
    )
    depths = np.array([0.0, 55.0, 300.0, 320.0])
    paths = desurvey(np.tile([1000.0, 2000.0, 900.0], (4, 1)), md, azimuth, dip, depths)
    straight = minimum_curvature(
        [1000.0, 2000.0, 900.0],
        [{"depth_m": 0.0, "azimuth_deg": 225.0, "dip_deg_below_horizontal": 60.0}],
        depths,
    )
    assert np.allclose(paths, straight[None], atol=1e-9)
    assert straight[2, 2] == pytest.approx(900.0 - 300.0 * np.sin(np.radians(60.0)))


def test_vectorised_desurvey_matches_the_single_path_routine_for_every_draw():
    rng = np.random.default_rng(1)
    md = np.array([0.0, 30.0, 75.0, 140.0])
    azimuth = rng.uniform(10, 80, (5, 4))
    dip = rng.uniform(40, 85, (5, 4))
    collars = rng.uniform(0, 100, (5, 3))
    depths = np.array([0.0, 12.0, 30.0, 61.0, 140.0, 190.0])
    together = desurvey(collars, md, azimuth, dip, depths)
    for d in range(5):
        stations = [
            {"depth_m": md[i], "azimuth_deg": azimuth[d, i], "dip_deg_below_horizontal": dip[d, i]}
            for i in range(4)
        ]
        assert np.allclose(together[d], minimum_curvature(collars[d], stations, depths), atol=1e-9)


def test_position_spread_grows_with_depth_and_is_centred_on_the_plan():
    model = DeviationModel(3.0, 1.5)
    md, azimuth, dip = deviation_draws(
        90.0, 60.0, 400.0, model, draws=4000, rng=np.random.default_rng(2)
    )
    paths = desurvey(np.zeros((4000, 3)), md, azimuth, dip, [100.0, 400.0])
    spread = paths.std(axis=0)
    assert (spread[1] > 2.5 * spread[0]).all()
    planned = np.array([400 * np.cos(np.radians(60)), 0.0, -400 * np.sin(np.radians(60))])
    assert np.allclose(paths[:, 1].mean(axis=0), planned, atol=2.0)


def test_an_unsurveyed_vertical_hole_has_no_preferred_azimuth():
    model = DeviationModel(2.0, 2.0)
    md, azimuth, dip = deviation_draws(
        0.0, 90.0, 200.0, model, draws=3000, rng=np.random.default_rng(3)
    )
    assert (dip <= 90.0).all()
    paths = desurvey(np.zeros((3000, 3)), md, azimuth, dip, [200.0])[:, 0]
    bearing = np.arctan2(paths[:, 0], paths[:, 1])
    resultant = np.hypot(np.cos(bearing).mean(), np.sin(bearing).mean())
    assert resultant < 0.1


def test_conflicting_collar_positions_stay_two_clusters_and_are_never_averaged():
    draws = collar_draws(
        0.0,
        0.0,
        5.0,
        draws=2000,
        rng=np.random.default_rng(4),
        alternatives=[(0.0, 0.0, 0.5), (2500.0, 0.0, 0.5)],
    )
    near_first = np.hypot(draws[:, 0], draws[:, 1]) < 30
    near_second = np.hypot(draws[:, 0] - 2500.0, draws[:, 1]) < 30
    assert (near_first | near_second).all()
    assert 0.4 < near_first.mean() < 0.6
