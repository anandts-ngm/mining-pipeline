import numpy as np
import pytest

from mining_pipeline.core.drilling.positions import (
    HolePosition,
    control_matched_positions,
    position_draws,
)
from mining_pipeline.core.drilling.trajectories import DeviationModel
from mining_pipeline.core.spatial.control_correction import fit_planar_correction


def _flat(x, y):
    return np.full(np.shape(x), 900.0)


def test_field_fixes_win_and_other_holes_take_the_corrected_map_position():
    map_positions = {f"H{i}": (1000.0 * i, 2000.0) for i in range(6)}
    field = {f"H{i}": (1000.0 * i + 50.0, 2068.0 + i, 3.0) for i in range(5)}
    correction = fit_planar_correction(
        np.array([map_positions[h] for h in field]),
        np.array([field[h][:2] for h in field]),
    )
    positions = control_matched_positions(map_positions, field, correction, identification_sd_m=4.0)
    assert positions["H0"][:2] == (50.0, 2068.0)
    assert positions["H0"][2] == pytest.approx(5.0)
    assert positions["H5"][0] == pytest.approx(5050.0)
    assert positions["H5"][1] == pytest.approx(2070.0, abs=1.0)
    assert "corrected" in positions["H5"][4]


def test_draws_spread_like_the_declared_errors_and_widen_with_depth():
    hole = HolePosition(
        "DH-1",
        easting=0.0,
        northing=0.0,
        sd_easting_m=4.0,
        sd_northing_m=16.0,
        sd_elevation_m=2.0,
        azimuth_deg=0.0,
        dip_deg=90.0,
        length_m=300.0,
        deviation=DeviationModel(3.0, 3.0),
        basis="test",
    )
    paths = position_draws(
        hole, [0.0, 300.0], terrain=_flat, draws=4000, rng=np.random.default_rng(0)
    )
    collar, toe = paths[:, 0], paths[:, 1]
    assert collar[:, 0].std() == pytest.approx(4.0, rel=0.1)
    assert collar[:, 1].std() == pytest.approx(16.0, rel=0.1)
    assert collar[:, 2].mean() == pytest.approx(900.0, abs=0.2)
    assert toe[:, 0].std() > collar[:, 0].std() * 1.5
    assert toe[:, 2].mean() == pytest.approx(600.0, abs=2.0)


def test_a_hole_without_a_deviation_model_follows_its_nominal_line():
    hole = HolePosition("DD-1", 100.0, 200.0, 0.0, 0.0, 0.0, 225.0, 60.0, 200.0, None, "set out")
    paths = position_draws(hole, [200.0], terrain=_flat, draws=3, rng=np.random.default_rng(1))
    expected = np.array(
        [
            100.0 + 200 * np.cos(np.radians(60)) * np.sin(np.radians(225)),
            200.0 + 200 * np.cos(np.radians(60)) * np.cos(np.radians(225)),
            900.0 - 200 * np.sin(np.radians(60)),
        ]
    )
    assert np.allclose(paths[:, 0], expected)
