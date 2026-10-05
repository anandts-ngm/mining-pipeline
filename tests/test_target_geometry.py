"""Target geometry, pinned against bodies whose answers are known by construction."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.interpretation import target_geometry as tg

CELL = 10.0
ORIGIN = (1000.0, 2000.0, 0.0)
SHAPE = (20, 30, 40)  # (nz, ny, nx)


def _empty() -> np.ndarray:
    return np.full(SHAPE, np.nan)


def _terrain(elevation: float):
    def sampler(xs, ys):
        return np.full(np.asarray(xs, dtype=float).shape, elevation)

    return sampler


def test_a_horizontal_sheet_dips_zero_and_strikes_along_itself():
    """A flat slab: dip 0 by construction, and the normal is straight up."""

    grid = _empty()
    grid[10, 5:25, 5:35] = 1.0

    axes, extents, _centroid = tg.principal_frame(
        np.column_stack(
            [
                ORIGIN[0] + (np.nonzero(grid > 0)[2] + 0.5) * CELL,
                ORIGIN[1] + (np.nonzero(grid > 0)[1] + 0.5) * CELL,
                ORIGIN[2] + (np.nonzero(grid > 0)[0] + 0.5) * CELL,
            ]
        )
    )
    orientation = tg.orientation_of(axes, extents, cell=CELL)

    assert orientation.dip_deg == pytest.approx(0.0, abs=1e-6)
    # Longest axis is east-west, so the long-axis azimuth is 90 or 270 - either is the same line.
    assert min(
        abs(orientation.long_axis_azimuth_deg - 90.0),
        abs(orientation.long_axis_azimuth_deg - 270.0),
    ) == pytest.approx(0.0, abs=1e-6)
    assert orientation.shape_class.startswith("tabular")


def test_a_vertical_sheet_striking_north_dips_ninety_and_faces_east():
    grid = _empty()
    # One cell thick in easting, long in northing, tall in elevation.
    grid[2:18, 5:25, 20] = 1.0
    targets = tg.volume_targets(
        grid,
        origin=ORIGIN,
        cell=CELL,
        level=0.5,
        quantity="susceptibility",
        unit="SI",
        source="test",
        level_basis="constructed",
    )

    assert len(targets) == 1
    orientation = targets[0].orientation
    assert orientation is not None
    assert orientation.dip_deg == pytest.approx(90.0, abs=1e-6)
    # A north-striking vertical sheet has an east-west normal, so the dip azimuth is 90 or 270.
    assert min(
        abs(orientation.dip_azimuth_deg - 90.0), abs(orientation.dip_azimuth_deg - 270.0)
    ) == pytest.approx(0.0, abs=1e-6)
    assert min(abs(orientation.strike_deg - 0.0), abs(orientation.strike_deg - 180.0)) == (
        pytest.approx(0.0, abs=1e-6)
    )


def test_a_sheet_dipping_forty_five_to_the_east_reports_forty_five_and_east():
    """The one case where getting the sign wrong is invisible unless the dip direction is checked."""

    grid = _empty()
    # Step one cell east for every cell down: a 45-degree plane facing east. Two cells wide
    # at each step so consecutive steps share a face - a one-cell staircase touches only at
    # its edges, and face connectivity correctly sees twelve separate ribbons instead.
    for step in range(12):
        grid[14 - step, 5:25, 10 + step : 12 + step] = 1.0

    targets = tg.volume_targets(
        grid,
        origin=ORIGIN,
        cell=CELL,
        level=0.5,
        quantity="susceptibility",
        unit="SI",
        source="test",
        level_basis="constructed",
    )

    orientation = targets[0].orientation
    assert orientation is not None
    assert orientation.dip_deg == pytest.approx(45.0, abs=2.0)
    # Descending eastwards, so the steepest descent bears east.
    assert orientation.dip_azimuth_deg == pytest.approx(90.0, abs=2.0)
    assert orientation.strike_deg == pytest.approx(0.0, abs=2.0)


def test_volume_and_extents_come_back_in_metres_and_cubic_metres():
    grid = _empty()
    grid[5:9, 10:16, 20:30] = 1.0  # 4 x 6 x 10 cells of 10 m

    target = tg.volume_targets(
        grid,
        origin=ORIGIN,
        cell=CELL,
        level=0.5,
        quantity="susceptibility",
        unit="SI",
        source="test",
        level_basis="constructed",
        terrain_of=_terrain(150.0),
    )[0]

    assert target.cell_count == 4 * 6 * 10
    assert target.volume_m3 == pytest.approx(4 * 6 * 10 * CELL**3)
    assert target.length_m == pytest.approx(100.0)
    assert target.width_m == pytest.approx(60.0)
    assert target.true_thickness_m == pytest.approx(40.0)
    assert target.vertical_extent_m == pytest.approx(40.0)
    # Cell centres run 55..85 m; the top face is 90 m, so 60 m below a 150 m ground.
    assert target.elevation_top_m == pytest.approx(90.0)
    assert target.depth_to_top_m == pytest.approx(60.0)
    assert target.depth_to_bottom_m == pytest.approx(100.0)


def test_without_a_dem_depth_below_ground_is_absent_rather_than_guessed():
    """The top of a padded inversion mesh is air; using it as ground is a 600 m error."""

    grid = _empty()
    grid[5:9, 10:16, 20:30] = 1.0

    target = tg.volume_targets(
        grid,
        origin=ORIGIN,
        cell=CELL,
        level=0.5,
        quantity="susceptibility",
        unit="SI",
        source="test",
        level_basis="constructed",
    )[0]

    assert math.isnan(target.depth_to_top_m)
    assert math.isnan(target.depth_to_bottom_m)
    # The elevations are still known - it is only the ground reference that is missing.
    assert math.isfinite(target.elevation_top_m)


def test_two_lobes_touching_at_a_corner_are_two_targets_not_one():
    """Corner connectivity would merge them and report one body with a doubled volume."""

    grid = _empty()
    grid[5:8, 5:8, 5:8] = 1.0
    grid[8:11, 8:11, 8:11] = 1.0

    targets = tg.volume_targets(
        grid,
        origin=ORIGIN,
        cell=CELL,
        level=0.5,
        quantity="susceptibility",
        unit="SI",
        source="test",
        level_basis="constructed",
        min_cells=1,
    )

    assert len(targets) == 2
    assert {target.cell_count for target in targets} == {27}


def test_the_threshold_band_is_the_estimate_and_it_widens_as_the_body_softens():
    """Every dimension moves when the boundary moves, so the band is what gets reported."""

    grid = _empty()
    # A core surrounded by a weaker halo: a lower threshold takes in the halo.
    grid[6:14, 10:20, 15:25] = 0.6
    grid[8:12, 12:18, 17:23] = 1.0

    target = tg.volume_targets(
        grid,
        origin=ORIGIN,
        cell=CELL,
        level=0.9,
        quantity="susceptibility",
        unit="SI",
        source="test",
        level_basis="p97 of the block",
        terrain_of=_terrain(200.0),
        bracket=(0.5,),
    )[0]

    volume = target.band("volume_m3")
    assert volume is not None
    low, high = volume
    assert low == pytest.approx(4 * 6 * 6 * CELL**3)
    assert high == pytest.approx(8 * 10 * 10 * CELL**3)
    assert low < high
    # The shallower boundary is shallower, so depth-to-top spans a real range.
    depth = target.band("depth_to_top_m")
    assert depth is not None and depth[0] < depth[1]
    assert "dominant uncertainty" in target.band_basis


def test_no_bracket_says_so_rather_than_passing_silence_off_as_confidence():
    grid = _empty()
    grid[5:9, 10:16, 20:30] = 1.0

    target = tg.volume_targets(
        grid,
        origin=ORIGIN,
        cell=CELL,
        level=0.5,
        quantity="susceptibility",
        unit="SI",
        source="test",
        level_basis="constructed",
    )[0]

    assert target.bands == {}
    assert "no bracketing threshold" in target.band_basis


def test_the_data_constrained_share_of_a_body_travels_with_it():
    grid = _empty()
    grid[5:9, 10:16, 20:30] = 1.0
    doi = np.full(SHAPE, np.nan)
    doi[5:7, 10:16, 20:30] = 0.1  # half the body is inside the DOI
    doi[7:9, 10:16, 20:30] = 0.9

    target = tg.volume_targets(
        grid,
        origin=ORIGIN,
        cell=CELL,
        level=0.5,
        quantity="susceptibility",
        unit="SI",
        source="test",
        level_basis="constructed",
        doi=doi,
        doi_threshold=0.2,
    )[0]

    assert target.doi_constrained_fraction == pytest.approx(0.5)
    assert "non-unique" in target.depth_caveat


def _section(values) -> pd.DataFrame:
    """A 2.5-D model table: one line running east, cells every 10 m along and down."""

    rows = []
    for j, along in enumerate(np.arange(0.0, 200.0, 10.0)):
        for i, elevation in enumerate(np.arange(100.0, 200.0, 10.0)):
            rows.append(
                {
                    "line_id": "L1",
                    "along_m": along,
                    "elevation_m": elevation,
                    "cell_m": 10.0,
                    "easting": 500000.0 + along,
                    "northing": 5000000.0,
                    "chargeability_mv_v": values(i, j),
                    "resistivity_ohm_m": 500.0,
                    "doi_index": 0.1,
                }
            )
    return pd.DataFrame(rows)


def test_a_section_zone_reports_its_plane_and_refuses_the_rest():
    """Length, strike and volume are not estimable from one line, and must not be numbers."""

    def values(i, j):
        return 20.0 if 5 <= i <= 7 and 4 <= j <= 9 else 2.0

    zones = tg.section_targets(
        _section(values),
        line_id="L1",
        level=10.0,
        quantity="chargeability_mv_v",
        unit="mV/V",
        source="IP 2.5-D inversion",
        level_basis="constructed",
        terrain_of=_terrain(220.0),
        # The floor is an area in ground units, so a 10 m test mesh needs it lowered.
        min_area_m2=1000.0,
    )

    assert len(zones) == 1
    zone = zones[0]
    assert zone.dimensionality.startswith("2.5-D")
    assert zone.apparent_width_m == pytest.approx(60.0)
    # Elevations 150..170, so the top face is 175 -> 45 m below a 220 m ground.
    assert zone.depth_to_top_m == pytest.approx(45.0)
    assert zone.depth_to_bottom_m == pytest.approx(75.0)
    assert zone.cross_section_area_m2 == pytest.approx(3 * 6 * 100.0)
    assert set(zone.not_estimable) == {"length_m", "strike_deg", "volume_m3"}
    assert "perpendicular to itself" in zone.not_estimable_reason
    assert "electrode geometry" in zone.depth_caveat
    # And the 3-D fields are genuinely not on the record at all.
    assert not hasattr(zone, "volume_m3")
    assert not hasattr(zone, "strike_deg")


def test_a_section_zone_that_steps_down_along_the_line_has_an_apparent_dip():
    def values(i, j):
        return 20.0 if abs((9 - i) - (j - 4)) <= 1 and 4 <= j <= 12 else 2.0

    zone = tg.section_targets(
        _section(values),
        line_id="L1",
        level=10.0,
        quantity="chargeability_mv_v",
        unit="mV/V",
        source="IP 2.5-D inversion",
        level_basis="constructed",
        min_area_m2=1000.0,
    )[0]

    # One cell down per cell along is 45 degrees in the section plane.
    assert zone.apparent_dip_deg == pytest.approx(45.0, abs=5.0)


def test_where_a_line_crosses_a_body_is_reported_as_section_cells_never_a_shared_volume():
    """A 2.5-D section has no width, so an intersection volume would be manufactured."""

    from shapely.geometry import LineString

    grid = _empty()
    grid[5:9, 10:16, 20:30] = 1.0
    body = tg.volume_targets(
        grid,
        origin=ORIGIN,
        cell=CELL,
        level=0.5,
        quantity="susceptibility",
        unit="SI",
        source="test",
        level_basis="constructed",
        terrain_of=_terrain(200.0),
    )[0]
    masks = {body.target_id: np.isfinite(grid) & (grid >= 0.5)}

    xs, ys, zs = tg._axis_centres(ORIGIN, CELL, SHAPE)
    cells = pd.DataFrame(
        {
            "easting": xs[20:30],
            "northing": np.full(10, ys[12]),
            "elevation_m": np.full(10, zs[6]),
            "along_m": np.arange(10.0) * CELL,
        }
    )
    zone = tg.SectionTarget(
        target_id="S01",
        source="IP",
        line_id="L1",
        quantity="chargeability_mv_v",
        unit="mV/V",
        ground_elevation_m=200.0,
    )

    found = tg.overlaps_with_sections(
        [body],
        [zone],
        masks=masks,
        origin=ORIGIN,
        cell=CELL,
        shape=SHAPE,
        section_cells={"S01": cells},
        line_geometry={"L1": LineString([(xs[20], ys[12]), (xs[29], ys[12])])},
    )

    assert len(found) == 1
    overlap = found[0]
    assert overlap.shared_cells == 10
    assert overlap.section_fraction_inside_body == pytest.approx(1.0)
    assert "no shared volume" in overlap.basis
    assert math.isfinite(overlap.body_centroid_distance_to_line_m)
    assert math.isfinite(overlap.depth_from_m)


def test_a_line_that_misses_the_body_reports_no_overlap_at_all():
    grid = _empty()
    grid[5:9, 10:16, 20:30] = 1.0
    body = tg.volume_targets(
        grid,
        origin=ORIGIN,
        cell=CELL,
        level=0.5,
        quantity="susceptibility",
        unit="SI",
        source="test",
        level_basis="constructed",
    )[0]
    xs, ys, zs = tg._axis_centres(ORIGIN, CELL, SHAPE)
    cells = pd.DataFrame(
        {
            "easting": xs[0:5],
            "northing": np.full(5, ys[0]),
            "elevation_m": np.full(5, zs[0]),
            "along_m": np.arange(5.0) * CELL,
        }
    )
    zone = tg.SectionTarget(
        target_id="S01", source="IP", line_id="L1", quantity="chargeability_mv_v", unit="mV/V"
    )
    assert (
        tg.overlaps_with_sections(
            [body],
            [zone],
            masks={body.target_id: np.isfinite(grid) & (grid >= 0.5)},
            origin=ORIGIN,
            cell=CELL,
            shape=SHAPE,
            section_cells={"S01": cells},
        )
        == []
    )


@pytest.mark.parametrize("section_use", ["diagnostic_only", "eligible", ""])
def test_overlap_preserves_source_qualification_and_shared_acquisition(section_use):
    import pandas as pd

    body = tg.VolumeTarget(
        target_id="IP3D-01",
        source="joint 3-D DC/IP inversion",
        quantity="chargeability",
        unit="mV/V",
        decision_use="eligible",
        fit_status="DC and IP reached target",
        doi_state="computed",
        decision_basis="Fits reached target and IP DOI computed.",
        acquisition_ids=("IP:campaign:L1",),
    )
    zone = tg.SectionTarget(
        target_id="L1-IP01",
        source="L1 2.5-D DC/IP inversion",
        line_id="L1",
        quantity="chargeability_mv_v",
        unit="mV/V",
        decision_use=section_use,
        fit_status="IP ITERATION_LIMIT"
        if section_use == "diagnostic_only"
        else "IP reached target",
        doi_state="computed",
        decision_basis="Recorded IP qualification.",
        acquisition_ids=("IP:campaign:L1",),
    )
    cells = pd.DataFrame(
        {
            "easting": [0.5],
            "northing": [0.5],
            "elevation_m": [0.5],
            "along_m": [0.5],
            "decision_supported": [True],
        }
    )
    overlap = tg.overlaps_with_sections(
        [body],
        [zone],
        masks={body.target_id: np.ones((1, 1, 1), dtype=bool)},
        origin=(0, 0, 0),
        cell=1.0,
        shape=(1, 1, 1),
        section_cells={zone.target_id: cells},
    )[0]
    assert overlap.shared_cells == 1
    assert overlap.section_decision_use == (section_use or "not_assessed")
    assert overlap.volume_decision_use == "eligible"
    assert overlap.acquisition_relationship == "same_acquisition_consistency"
    assert overlap.independent_corroboration is False
    assert overlap.decision_use == (section_use or "diagnostic_only")
    assert overlap.qualified_shared_cells == (1 if section_use == "eligible" else 0)


def test_a_blob_is_told_apart_from_a_sheet_so_its_dip_is_not_quoted():
    grid = _empty()
    grid[8:12, 12:16, 20:24] = 1.0  # near-equant

    target = tg.volume_targets(
        grid,
        origin=ORIGIN,
        cell=CELL,
        level=0.5,
        quantity="susceptibility",
        unit="SI",
        source="test",
        level_basis="constructed",
    )[0]

    assert target.orientation is not None
    assert target.orientation.shape_class == "blob-like (no reliable attitude)"


@pytest.mark.parametrize(
    ("step_sign", "expected_azimuth"),
    [(1, 90.0), (-1, 270.0)],
    ids=["dips-east", "dips-west"],
)
def test_the_dip_direction_is_pinned_both_ways(step_sign, expected_azimuth):
    """The sign was inverted once and the east-only case would have let an abs() hide it."""

    grid = _empty()
    start = 10 if step_sign > 0 else 28
    for step in range(12):
        east = start + step_sign * step
        grid[14 - step, 5:25, east : east + 2] = 1.0

    orientation = tg.volume_targets(
        grid,
        origin=ORIGIN,
        cell=CELL,
        level=0.5,
        quantity="susceptibility",
        unit="SI",
        source="test",
        level_basis="constructed",
    )[0].orientation

    assert orientation is not None
    assert orientation.dip_deg == pytest.approx(45.0, abs=2.0)
    assert orientation.dip_azimuth_deg == pytest.approx(expected_azimuth, abs=2.0)


def test_a_refined_mesh_does_not_shatter_one_zone_into_fragments():
    """A DC/IP mesh refines near the electrodes, so its cells are three sizes in one file.

    Laid out on a lattice of distinct coordinate values it is four-fifths holes, and labelling
    that shattered a single chargeable zone into dozens of two-cell fragments - each of which
    then reported its own depth, width and dip as though it were a target.
    """

    rows = []
    for along in np.arange(0.0, 200.0, 50.0):  # coarse 50 m cells
        for elevation in np.arange(100.0, 300.0, 50.0):
            rows.append(
                {
                    "along_m": along,
                    "elevation_m": elevation,
                    "cell_m": 50.0,
                    "chargeability_mv_v": 20.0,
                    "depth_m": 300.0 - elevation,
                }
            )
    for along in np.arange(0.0, 200.0, 12.5):  # refined 12.5 m cells over the same ground
        for elevation in np.arange(250.0, 300.0, 12.5):
            rows.append(
                {
                    "along_m": along,
                    "elevation_m": elevation,
                    "cell_m": 12.5,
                    "chargeability_mv_v": 20.0,
                    "depth_m": 300.0 - elevation,
                }
            )
    model = pd.DataFrame(rows)

    zones = tg.section_targets(
        model,
        line_id="L1",
        level=10.0,
        quantity="chargeability_mv_v",
        unit="mV/V",
        source="IP",
        level_basis="constructed",
        min_area_m2=1000.0,
    )

    # One body of chargeable ground, however many mesh resolutions describe it.
    assert len(zones) == 1
    # And the depth comes off the model's own per-cell depth, not a guess at the surface.
    assert zones[0].depth_to_top_m == pytest.approx(0.0, abs=13.0)


def test_a_body_reaching_the_surface_reports_zero_depth_not_a_negative_one():
    """A cell centred less than half a cell down has its top face in the air.

    The mesh allows that and the half-cell adjustment is right in principle, but a depth
    column showing -9 m reads as a body floating above the ground.
    """

    grid = _empty()
    grid[5:9, 10:16, 20:30] = 1.0
    depth = np.full(SHAPE, np.nan)
    # The shallowest cell sits 2 m below ground, less than the 5 m half-cell.
    depth[8, 10:16, 20:30] = 2.0
    depth[5:8, 10:16, 20:30] = 30.0

    target = tg.volume_targets(
        grid,
        origin=ORIGIN,
        cell=CELL,
        level=0.5,
        quantity="susceptibility",
        unit="SI",
        source="test",
        level_basis="constructed",
        depth_below_surface=depth,
    )[0]

    assert target.depth_to_top_m == 0.0
    assert target.depth_to_bottom_m == pytest.approx(35.0)
    # The ground reference is still the cell's own depth, not the clamped one.
    assert target.ground_elevation_m == pytest.approx(target.elevation_top_m + 2.0)
