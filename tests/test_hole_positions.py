import numpy as np
import pytest

from mining_pipeline.core.drilling.positions import (
    HolePosition,
    control_matched_positions,
    position_draws,
    require_terrain_margin,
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
    (paths,) = position_draws(
        [(hole, [0.0, 300.0])], terrain=_flat, draws=4000, rng=np.random.default_rng(0)
    )
    collar, toe = paths[:, 0], paths[:, 1]
    assert collar[:, 0].std() == pytest.approx(4.0, rel=0.1)
    assert collar[:, 1].std() == pytest.approx(16.0, rel=0.1)
    assert collar[:, 2].mean() == pytest.approx(900.0, abs=0.2)
    assert toe[:, 0].std() > collar[:, 0].std() * 1.5
    assert toe[:, 2].mean() == pytest.approx(600.0, abs=2.0)


def test_holes_without_a_share_of_the_map_offset_are_drawn_exactly_as_alone():
    one = HolePosition("DH-2", 100.0, 200.0, 8.0, 13.0, 3.0, 0.0, 90.0, 50.0, None, "map")
    other = HolePosition("DH-4", 300.0, 400.0, 5.0, 6.0, 2.0, 0.0, 90.0, 50.0, None, "fix")
    paths = position_draws(
        [(one, [0.0]), (other, [0.0])], terrain=_flat, draws=16, rng=np.random.default_rng(7)
    )
    # Nothing is drawn for a map offset no hole shares, so the generator gives each hole in
    # turn the collar draws it would give that hole alone.
    expected = np.random.default_rng(7)
    for hole, path in zip((one, other), paths, strict=True):
        sds = [hole.sd_easting_m, hole.sd_northing_m]
        xy = np.array([hole.easting, hole.northing]) + expected.normal(0.0, sds, (16, 2))
        z = 900.0 + expected.normal(0.0, hole.sd_elevation_m, 16)
        assert np.array_equal(path[:, 0], np.column_stack((xy, z)))


def test_a_map_offset_share_larger_than_the_error_is_refused():
    with pytest.raises(ValueError, match="map offset's share"):
        HolePosition("DH-3", 0.0, 0.0, 5.0, 5.0, 1.0, 0.0, 90.0, 10.0, None, "map", (6.0, 1.0))


def test_collar_draws_that_could_leave_the_terrain_are_refused_before_any_draw():
    def ends_at_1000_m(eastings, northings):
        return np.where(np.asarray(eastings) <= 1000.0, 900.0, np.nan)

    # 61.4 m on each axis, as an uncorrected map position with a 60 m offset and 13 m scatter.
    near = HolePosition("DH-40", 900.0, 0.0, 61.4, 61.4, 3.0, 0.0, 90.0, 100.0, None, "map")
    inside = HolePosition("DH-1", 500.0, 0.0, 61.4, 61.4, 3.0, 0.0, 90.0, 100.0, None, "map")
    require_terrain_margin([inside], ends_at_1000_m)
    with pytest.raises(ValueError, match="DH-40 needs 307 m east-west and 307 m north-south"):
        require_terrain_margin([inside, near], ends_at_1000_m)
    # Without the check the run would fail only when a draw happened to land off the terrain.
    with pytest.raises(ValueError, match=r"DH-40: terrain does not cover every collar draw; one"):
        position_draws(
            [(near, [0.0])], terrain=ends_at_1000_m, draws=2000, rng=np.random.default_rng(0)
        )


class _TerrainWithGap:
    """A flat 5 m terrain that has no elevation in one 10 m square 110-120 m east of DH-41."""

    resolution_m = 5.0

    def __call__(self, eastings, northings):
        eastings, northings = np.broadcast_arrays(np.asarray(eastings), np.asarray(northings))
        gap = (eastings >= 610.0) & (eastings < 620.0) & (np.abs(northings) < 5.0)
        return np.where(gap, np.nan, 900.0)


def test_a_gap_anywhere_inside_the_margin_is_found_before_any_draw():
    # At Khargant's 63.6 m the margin reaches 318 m, and a gap between 76 and 154 m out, the
    # radii of two sampled rings, is still within it.
    hole = HolePosition("DH-41", 500.0, 0.0, 61.4, 61.4, 3.0, 0.0, 90.0, 100.0, None, "map")
    with pytest.raises(ValueError, match="DH-41 needs 307 m east-west and 307 m north-south"):
        require_terrain_margin([hole], _TerrainWithGap())
    with pytest.raises(ValueError, match=r"terrain has no elevation 11\d m from it"):
        require_terrain_margin([hole], _TerrainWithGap())
    # A plain function declares no cell size and is checked every metre, so a 2 m gap shows.
    with pytest.raises(ValueError, match="DH-41 needs 307 m"):
        require_terrain_margin(
            [hole], lambda x, y: np.where(np.hypot(np.asarray(x) - 700.0, y) < 1.0, np.nan, 0.0)
        )
    # Beyond the margin a gap does not matter.
    far = HolePosition("DH-42", 0.0, 0.0, 61.4, 61.4, 3.0, 0.0, 90.0, 100.0, None, "map")
    require_terrain_margin([far], _TerrainWithGap())


def test_a_hole_without_a_deviation_model_follows_its_nominal_line():
    hole = HolePosition("DD-1", 100.0, 200.0, 0.0, 0.0, 0.0, 225.0, 60.0, 200.0, None, "set out")
    (paths,) = position_draws(
        [(hole, [200.0])], terrain=_flat, draws=3, rng=np.random.default_rng(1)
    )
    expected = np.array(
        [
            100.0 + 200 * np.cos(np.radians(60)) * np.sin(np.radians(225)),
            200.0 + 200 * np.cos(np.radians(60)) * np.cos(np.radians(225)),
            900.0 - 200 * np.sin(np.radians(60)),
        ]
    )
    assert np.allclose(paths[:, 0], expected)
