"""Hole directions, straight and drawn paths, and rig envelopes keep their meaning."""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from mining_pipeline.core.drilling.contracts import Rig
from mining_pipeline.core.drilling.trajectories import directions


def test_rig_envelope_uses_rope_and_downhole_length():
    rig = Rig("rig", {"HQ": 800, "NQ": 1300}, 1200)
    assert rig.limit("NQ") == 1200
    assert rig.accepts("HQ", 60, 800)
    assert not rig.accepts("NQ", 60, 1250)
    # The rig takes the processing standard's flattest hole, 60 degrees, where its file says none.
    assert not rig.accepts("HQ", 45, 200)
    assert not rig.accepts("UNKNOWN", 60, 200)
    np.testing.assert_allclose(directions(90, 60) * 200, [100, 0, -np.sqrt(3) * 100], atol=1e-9)


@pytest.mark.parametrize(
    ("inclination", "azimuth", "expected"),
    [
        (90.0, 0.0, (0.0, 0.0, -100.0)),
        (45.0, 90.0, (100 / math.sqrt(2), 0.0, -100 / math.sqrt(2))),
        (math.degrees(math.atan2(4, 3)), 0.0, (0.0, 60.0, -80.0)),
        (0.0, 180.0, (0.0, -100.0, 0.0)),
        (60.0, 270.0, (-50.0, 0.0, -100 * math.sqrt(3) / 2)),
    ],
)
def test_hole_directions_match_analytical_geometry(inclination, azimuth, expected):
    np.testing.assert_allclose(directions(azimuth, inclination) * 100.0, expected, atol=1e-9)


def test_one_straight_path_is_the_single_station_desurvey_bit_for_bit():
    """``trace_points`` is the straight path every reader of a hole uses; it gives the very
    points minimum curvature gives a hole surveyed once at its collar."""

    from mining_pipeline.core.drilling.trajectories import desurvey, trace_points

    rng = np.random.default_rng(3)
    depths = np.r_[0.0, rng.uniform(0.0, 800.0, 40), -2.0]
    for azimuth, dip in zip(rng.uniform(0, 360, 50), rng.uniform(-90, 90, 50), strict=True):
        collar = rng.uniform([-1e6, 4e6, 200.0], [1e6, 6e6, 3000.0])
        surveyed = desurvey(
            collar[None, :], np.zeros(1), np.full((1, 1), azimuth), np.full((1, 1), dip), depths
        )[0]
        assert trace_points(collar, azimuth, dip, depths).tobytes() == surveyed.tobytes()


def test_the_packages_straight_trace_is_the_same_path_with_either_dip_sign():
    """The packages' trace keeps its own order of arithmetic (bit for bit what sealed packages
    drew) but is the same path as ``trace_points``; a design row's dip, negative down, and a
    hole record's, positive down, both run the hole downwards."""

    from mining_pipeline.core.drilling.trajectories import straight_trace, trace_points, vertical

    for dip in (-60.0, 60.0, -90.0, 45.0):
        md, east, north, rl = straight_trace(1000.0, 2000.0, 900.0, 225.0, dip, 300.0)
        assert md[0] == 0.0 and md[-1] == 300.0 and np.all(np.diff(md) > 0)
        points = trace_points((1000.0, 2000.0, 900.0), 225.0, abs(dip), md)
        np.testing.assert_allclose(np.c_[east, north, rl], points, atol=1e-9)
        assert np.all(np.diff(rl) < 0)
        np.testing.assert_allclose(900.0 - rl, vertical(md, dip), atol=1e-9)


def _scene(search: dict) -> Any:
    """A package scene of a run whose specification declares ``search``."""

    return SimpleNamespace(spec={"designs": {"search": search}})


def test_a_package_draws_its_paths_by_the_run_s_declared_search():
    """A package's deviation envelope is drawn by the calculation's own function from the run's
    declared search, so a search without deviation or set-out error draws every path on the
    planned trace, and one leaving the count out draws the search's own default count."""

    from mining_pipeline.core.drilling.contracts import TrajectorySearch
    from mining_pipeline.core.drilling.package_scene import deviation_paths
    from mining_pipeline.core.drilling.trajectories import trace_points

    hole = {"collar": [500.0, 600.0, 1200.0], "azimuth_grid": 135.0, "dip": -60.0, "length": 212.0}
    still = {"deviation_draws": 5, "setout_sd_m": 0.0, "sd_azimuth_deg_per_100m": 0.0,
             "sd_dip_deg_per_100m": 0.0}  # fmt: skip
    paths, depths = deviation_paths(_scene(still), hole, 1)
    assert paths.shape == (5, len(depths), 3) and depths[0] == 0.0 and depths[-1] == 212.0
    planned = trace_points(hole["collar"], 135.0, 60.0, depths)
    for path in paths:
        np.testing.assert_allclose(path, planned, atol=1e-6)
    paths, _ = deviation_paths(_scene({}), hole, 1)
    assert len(paths) == TrajectorySearch().deviation_draws
    # Drawn again from the same seed, the paths repeat; from another, they differ.
    again, _ = deviation_paths(_scene({}), hole, 1)
    other, _ = deviation_paths(_scene({}), hole, 2)
    assert again.tobytes() == paths.tobytes() and not np.allclose(other, paths)


def test_the_interval_probability_is_read_one_way():
    from mining_pipeline.core.drilling.grade_model import INTERVAL_PROBABILITY, interval_probability

    assert interval_probability({}) == INTERVAL_PROBABILITY == 0.5
    assert interval_probability({"interval_probability": 0.8}) == 0.8


def test_a_design_row_samples_as_the_collar_record_of_the_same_hole():
    import pandas as pd

    from mining_pipeline.core.drilling.crossings import design_collars, hole_samples

    rows = pd.DataFrame(
        {
            "design_id": ["D1", "D2"],
            "easting": [1000.0, 1200.0],
            "northing": [5000.0, 5100.0],
            "rl_m": [1500.0, 1480.0],
            "azimuth_deg": [240.0, 90.0],
            "dip_deg": [-60.0, -90.0],
            "planned_depth_m": [101.0, 40.0],
        }
    )
    record = pd.DataFrame(
        {
            "hole_id": ["D1", "D2"],
            "easting": [1000.0, 1200.0],
            "northing": [5000.0, 5100.0],
            "elevation_m": [1500.0, 1480.0],
            "azimuth_deg": [240.0, 90.0],
            "dip_deg": [60.0, 90.0],
            "length_m": [101.0, 40.0],
        }
    )
    samples = hole_samples(design_collars(rows), 2.0)
    pd.testing.assert_frame_equal(samples, hole_samples(record, 2.0))
    assert samples.groupby("hole_id")["to_m"].max().to_dict() == {"D1": 101.0, "D2": 40.0}
    assert (samples["elevation_m"] < samples["hole_id"].map({"D1": 1500.0, "D2": 1480.0})).all()

    shorter = design_collars(rows, lengths=[10.0, 4.0])
    assert shorter["length_m"].tolist() == [10.0, 4.0]


def test_declustering_weights_share_each_cell_s_weight_among_its_points():
    from mining_pipeline.core.drilling import grade_model
    from mining_pipeline.core.geochemistry import zonation
    from mining_pipeline.core.geostatistics import declustering_weights

    plane = np.array([[1.0, 1.0], [2.0, 9.0], [9.0, 2.0], [15.0, 5.0], [-1.0, 5.0]])
    np.testing.assert_array_equal(declustering_weights(plane, 10.0), [1 / 3, 1 / 3, 1 / 3, 1, 1])
    space = np.array([[1.0, 1.0, 1.0], [1.0, 1.0, 11.0], [2.0, 2.0, 2.0]])
    np.testing.assert_array_equal(declustering_weights(space, 10.0), [0.5, 1.0, 0.5])
    np.testing.assert_array_equal(declustering_weights(plane, None), np.ones(5))
    # Each cell weighs one, however many points it holds.
    assert declustering_weights(plane, 10.0).sum() == pytest.approx(3.0)
    assert grade_model.declustering_weights is zonation.declustering_weights is declustering_weights
