"""Target geometry, pinned against bodies whose answers are known by construction."""

from __future__ import annotations

import math
from functools import partial

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.datasets.scientific_contract import SpatialDeclaration
from mining_pipeline.core.interpretation import section_geometry as sg
from mining_pipeline.core.interpretation import target_geometry as tg

CELL = 10.0
ORIGIN = (1000.0, 2000.0, 0.0)
SHAPE = (20, 30, 40)  # (nz, ny, nx)


_volume_targets = partial(
    tg.volume_targets,
    origin=ORIGIN,
    cell=CELL,
    level=0.5,
    quantity="susceptibility",
    unit="SI",
    source="test",
    level_basis="constructed",
)


def _empty() -> np.ndarray:
    return np.full(SHAPE, np.nan)


def _terrain(elevation: float):
    def sampler(xs, ys):
        return np.full(np.asarray(xs, dtype=float).shape, elevation)

    return sampler


@pytest.mark.parametrize("volume_ratio", [9, 10, 20, None])
def test_threshold_extent_qualification_is_recorded_on_canonical_body(volume_ratio):
    grid = np.full((5, 5, 24), np.nan)
    grid[2, 2, 2 : 2 + (volume_ratio or 1)] = 0.5
    grid[2, 2, 2] = 1.0
    target = _volume_targets(
        grid,
        level=0.9,
        source="Analytical connected-cell fixture",
        level_basis="Independent constructed levels",
        bracket=() if volume_ratio is None else (0.1, 0.95),
        min_cells=1,
    )[0]
    assert target.volume_m3 == CELL**3
    assert target.threshold_volume_ratio == volume_ratio
    if volume_ratio is None:
        assert target.threshold_extent_status == "unassessed"
        assert "no bracketing threshold" in target.threshold_extent_qualification
    elif volume_ratio >= 10:
        assert target.threshold_extent_status == "unresolved"
        assert f"{volume_ratio}x" in target.threshold_extent_qualification
        assert "centroid and peak" in target.threshold_extent_qualification
        assert "length, width, thickness and volume" in target.threshold_extent_qualification
        assert "unresolved rather than as a range" in target.threshold_extent_qualification
    else:
        assert target.threshold_extent_status == "below_large_change_criterion"
        assert "does not establish geological resolution" in target.threshold_extent_qualification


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
    assert orientation.strike_status.startswith("undefined for a horizontal")
    assert orientation.strike_deg is None and orientation.dip_azimuth_deg is None
    assert orientation.upward_normal() == pytest.approx([0.0, 0.0, 1.0])


def test_a_vertical_sheet_striking_north_dips_ninety_and_faces_east():
    grid = _empty()
    # One cell thick in easting, long in northing, tall in elevation.
    grid[2:18, 5:25, 20] = 1.0
    targets = _volume_targets(grid)

    assert len(targets) == 1
    orientation = targets[0].orientation
    assert orientation is not None
    assert orientation.dip_deg == pytest.approx(90.0, abs=1e-6)
    # Its two faces are one plane: it dips to neither side, and strikes as a line, 0 not 180.
    assert orientation.dip_azimuth_deg is None
    assert orientation.strike_deg == pytest.approx(0.0, abs=1e-6)
    assert abs(orientation.upward_normal() @ np.array([1.0, 0.0, 0.0])) == pytest.approx(1.0)


@pytest.mark.parametrize("sense", [1.0, -1.0])
def test_a_plane_s_attitude_comes_from_its_normal_whichever_way_it_points(sense):
    """GEO-02: rounding leaves a level normal a horizontal part of about 1e-16, and a vertical
    one a vertical part, whose signs chose a bearing and a side."""

    for tilt in (1e-17, -3e-16, 0.0):
        assert tg.attitude_of(sense * np.array([tilt, -tilt, 1.0])) == (None, 0.0, None)
        strike, dip, towards = tg.attitude_of(sense * np.array([0.6, 0.8, tilt]))
        assert (strike, dip, towards) == pytest.approx((126.869898, 90.0, None))
    east = np.array([math.sin(math.radians(30.0)), 0.0, math.cos(math.radians(30.0))])
    assert tg.attitude_of(sense * east) == pytest.approx((0.0, 30.0, 90.0))


def test_a_sheet_dipping_forty_five_to_the_east_reports_forty_five_and_east():
    """The one case where getting the sign wrong is invisible unless the dip direction is checked."""

    grid = _empty()
    # Step one cell east for every cell down: a 45-degree plane facing east. Two cells wide
    # at each step so consecutive steps share a face - a one-cell staircase touches only at
    # its edges, and face connectivity correctly sees twelve separate ribbons instead.
    for step in range(12):
        grid[14 - step, 5:25, 10 + step : 12 + step] = 1.0

    targets = _volume_targets(grid)

    orientation = targets[0].orientation
    assert orientation is not None
    assert orientation.dip_deg == pytest.approx(45.0, abs=2.0)
    # Descending eastwards, so the steepest descent bears east.
    assert orientation.dip_azimuth_deg == pytest.approx(90.0, abs=2.0)
    assert orientation.strike_deg == pytest.approx(0.0, abs=2.0)


def test_volume_and_extents_come_back_in_metres_and_cubic_metres():
    grid = _empty()
    grid[5:9, 10:16, 20:30] = 1.0  # 4 x 6 x 10 cells of 10 m

    target = _volume_targets(grid, terrain_of=_terrain(150.0))[0]

    assert target.cell_count == 4 * 6 * 10
    assert target.volume_m3 == pytest.approx(4 * 6 * 10 * CELL**3)
    assert target.length_m == pytest.approx(100.0)
    assert target.width_m == pytest.approx(60.0)
    assert target.geometric_minor_axis_extent_m == pytest.approx(40.0)
    assert target.true_thickness_m is None
    assert target.vertical_extent_m == pytest.approx(40.0)
    # Cell centres run 55..85 m; the top face is 90 m, so 60 m below a 150 m ground.
    assert target.elevation_top_m == pytest.approx(90.0)
    assert target.depth_to_top_m == pytest.approx(60.0)
    assert target.depth_to_bottom_m == pytest.approx(100.0)


def test_without_a_dem_depth_below_ground_is_absent_rather_than_guessed():
    """The top of a padded inversion mesh is air; using it as ground is a 600 m error."""

    grid = _empty()
    grid[5:9, 10:16, 20:30] = 1.0

    target = _volume_targets(grid)[0]

    assert math.isnan(target.depth_to_top_m)
    assert math.isnan(target.depth_to_bottom_m)
    # The elevations are still known - it is only the ground reference that is missing.
    assert math.isfinite(target.elevation_top_m)


def test_two_lobes_touching_at_a_corner_are_two_targets_not_one():
    """Corner connectivity would merge them and report one body with a doubled volume."""

    grid = _empty()
    grid[5:8, 5:8, 5:8] = 1.0
    grid[8:11, 8:11, 8:11] = 1.0

    targets = _volume_targets(grid, min_cells=1)

    assert len(targets) == 2
    assert {target.cell_count for target in targets} == {27}


def test_the_threshold_band_is_the_estimate_and_it_widens_as_the_body_softens():
    """Every dimension moves when the boundary moves, so the band is what gets reported."""

    grid = _empty()
    # A core surrounded by a weaker halo: a lower threshold takes in the halo.
    grid[6:14, 10:20, 15:25] = 0.6
    grid[8:12, 12:18, 17:23] = 1.0

    target = _volume_targets(
        grid, level=0.9, level_basis="p97 of the block", terrain_of=_terrain(200.0), bracket=(0.5,)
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


def _bands_by_relabelling(grid, level, bracket) -> list[dict]:
    """Each body's bands as they were measured while every body relabelled the whole grid at
    every bracket level: the first region, largest first, that holds the body's peak cell."""

    measure = partial(
        tg.measure_body,
        grid=grid,
        origin=ORIGIN,
        cell=CELL,
        terrain_of=None,
        doi=None,
        doi_threshold=0.2,
        depth_below_surface=None,
    )
    xs, ys, zs = tg._axis_centres(ORIGIN, CELL, grid.shape)
    found = []
    for mask in tg.connected_bodies(grid, level, min_cells=8):
        measured = measure(mask)
        peak = (
            int(np.argmin(np.abs(zs - measured["peak_elevation_m"]))),
            int(np.argmin(np.abs(ys - measured["peak_northing_m"]))),
            int(np.argmin(np.abs(xs - measured["peak_easting_m"]))),
        )
        alternates = []
        for other in bracket:
            for candidate in tg.connected_bodies(grid, other, min_cells=1):
                if candidate[peak]:
                    alternates.append(measure(candidate))
                    break
        bands = {}
        for name in tg._BANDED:
            spread = [measured[name]] + [item[name] for item in alternates]
            finite = [value for value in spread if value is not None and math.isfinite(value)]
            if finite and not (name == "true_thickness_m" and len(finite) != len(spread)):
                bands[name] = (min(finite), max(finite))
        found.append(bands)
    return found


def test_labelling_each_bracket_level_once_measures_the_same_bands(monkeypatch):
    from scipy import ndimage

    # A smooth field with bodies that merge at the looser level and split or vanish at the
    # tighter one, so the same body is a different region at each level.
    noise = np.random.default_rng(7).normal(size=SHAPE)
    grid = ndimage.gaussian_filter(noise, sigma=2.0)
    level, *bracket = (float(np.percentile(grid, q)) for q in (90, 80, 95))
    expected = _bands_by_relabelling(grid, level, bracket)
    assert len(expected) >= 4

    calls = []
    label = ndimage.label
    monkeypatch.setattr(ndimage, "label", lambda *a, **k: calls.append(1) or label(*a, **k))
    targets = _volume_targets(grid, level=level, bracket=bracket)
    assert [target.bands for target in targets] == expected
    # Once for the bodies and once for each bracket level, however many bodies there are.
    assert len(calls) == 1 + len(bracket)
    spans = [target.bands["volume_m3"] for target in targets]
    assert any(high > low for low, high in spans)


def test_no_bracket_says_so_rather_than_passing_silence_off_as_confidence():
    grid = _empty()
    grid[5:9, 10:16, 20:30] = 1.0

    target = _volume_targets(grid)[0]

    assert target.bands == {}
    assert "no bracketing threshold" in target.band_basis


def test_the_data_constrained_share_of_a_body_travels_with_it():
    grid = _empty()
    grid[5:9, 10:16, 20:30] = 1.0
    doi = np.full(SHAPE, np.nan)
    doi[5:7, 10:16, 20:30] = 0.1  # half the body is inside the DOI
    doi[7:9, 10:16, 20:30] = 0.9

    target = _volume_targets(grid, doi=doi, doi_threshold=0.2)[0]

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

    zones = sg.section_targets(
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

    zone = sg.section_targets(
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
    body = _volume_targets(grid, terrain_of=_terrain(200.0))[0]
    masks = {body.target_id: np.isfinite(grid) & (grid >= 0.5)}

    xs, ys, zs = tg._axis_centres(ORIGIN, CELL, SHAPE)
    cells = pd.DataFrame(
        {
            "easting": xs[20:30],
            "northing": np.full(10, ys[12]),
            "elevation_m": np.full(10, zs[6]),
            "along_m": np.arange(10.0) * CELL,
            "depth_m": np.full(10, 200.0 - zs[6]),
        }
    )
    zone = sg.SectionTarget(
        target_id="S01",
        source="IP",
        line_id="L1",
        quantity="chargeability_mv_v",
        unit="mV/V",
        ground_elevation_m=200.0,
    )

    found = sg.overlaps_with_sections(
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
    body = _volume_targets(grid)[0]
    xs, ys, zs = tg._axis_centres(ORIGIN, CELL, SHAPE)
    cells = pd.DataFrame(
        {
            "easting": xs[0:5],
            "northing": np.full(5, ys[0]),
            "elevation_m": np.full(5, zs[0]),
            "along_m": np.arange(5.0) * CELL,
        }
    )
    zone = sg.SectionTarget(
        target_id="S01", source="IP", line_id="L1", quantity="chargeability_mv_v", unit="mV/V"
    )
    assert (
        sg.overlaps_with_sections(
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
    zone = sg.SectionTarget(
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
    overlap = sg.overlaps_with_sections(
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

    target = _volume_targets(grid)[0]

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

    orientation = _volume_targets(grid)[0].orientation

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

    zones = sg.section_targets(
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

    target = _volume_targets(grid, depth_below_surface=depth)[0]

    assert target.depth_to_top_m == 0.0
    assert target.depth_to_bottom_m == pytest.approx(35.0)
    # Each centre and its recorded depth reconstruct local ground before summarising it.
    expected_ground = np.mean([55.0 + 30.0, 65.0 + 30.0, 75.0 + 30.0, 85.0 + 2.0])
    assert target.ground_elevation_m == pytest.approx(expected_ground)
    assert "volume-weighted mean" in target.ground_elevation_basis
    assert target.depth_to_top_ground_elevation_m == pytest.approx(87.0)
    assert target.depth_to_top_elevation_m == pytest.approx(90.0)


def _cube_target(**kwargs):
    return tg.volume_targets(
        np.ones((2, 2, 2)),
        origin=(0.0, 0.0, 0.0),
        cell=10.0,
        level=0.5,
        quantity="chargeability",
        unit="mV/V",
        source="analytical fixture",
        level_basis="constructed",
        **kwargs,
    )[0]


def test_equant_body_minor_axis_extent_is_not_geological_true_thickness():
    target = _cube_target()
    assert target.true_thickness_m is None
    assert target.geometric_minor_axis_extent_m == pytest.approx(20.0)
    assert "independent" in target.thickness_basis
    assert "electrode geometry" in target.depth_caveat
    assert "potential-field" not in target.depth_caveat


def test_centre_depth_reconstructs_flat_ground_without_half_cell_bias():
    elevations = np.broadcast_to(np.array([5.0, 15.0])[:, None, None], (2, 2, 2))
    target = _cube_target(depth_below_surface=100.0 - elevations)
    assert target.ground_elevation_m == pytest.approx(100.0)
    assert target.depth_to_top_m == pytest.approx(80.0)
    assert target.depth_to_bottom_m == pytest.approx(100.0)


def test_sloping_terrain_depths_use_each_voxel_horizontal_location():
    target = _cube_target(terrain_of=lambda xs, ys: 100.0 + 2.0 * xs)
    assert target.depth_to_top_m == pytest.approx(90.0)
    assert target.depth_to_bottom_m == pytest.approx(130.0)
    assert target.ground_elevation_m == pytest.approx(120.0)


def test_section_centre_depth_reconstructs_local_ground_without_half_cell_bias():
    model = _section(lambda i, j: 20.0 if 5 <= i <= 7 and 4 <= j <= 9 else 2.0)
    model["depth_m"] = 220.0 - model.elevation_m
    target = sg.section_targets(
        model,
        line_id="L1",
        level=10.0,
        quantity="chargeability_mv_v",
        unit="mV/V",
        source="analytical fixture",
        level_basis="constructed",
        min_area_m2=1000.0,
    )[0]
    assert target.ground_elevation_m == pytest.approx(220.0)


def test_rotated_voxel_spans_match_an_independent_eight_corner_projection():
    grid = _empty()
    for step in range(12):
        grid[14 - step, 5:25, 10 + step : 12 + step] = 1.0
    target = _volume_targets(grid)[0]
    iz, iy, ix = np.nonzero(grid > 0)
    centres = np.column_stack(
        (
            ORIGIN[0] + (ix + 0.5) * CELL,
            ORIGIN[1] + (iy + 0.5) * CELL,
            ORIGIN[2] + (iz + 0.5) * CELL,
        )
    )
    covariance = np.cov(centres.T, bias=True)
    eigenvalues, vectors = np.linalg.eigh(covariance)
    axes = vectors[:, np.argsort(-eigenvalues)].T
    corners = np.array([(x, y, z) for x in (-5.0, 5.0) for y in (-5.0, 5.0) for z in (-5.0, 5.0)])
    projected = (centres[:, None, :] + corners).reshape(-1, 3) @ axes.T
    expected = np.ptp(projected, axis=0)
    np.testing.assert_allclose(
        [target.length_m, target.width_m, target.geometric_minor_axis_extent_m],
        expected,
        atol=1e-11,
    )
    assert target.true_thickness_m is None


def test_tabular_pca_fit_does_not_replace_independent_plane_support():
    grid = _empty()
    grid[10, 5:25, 5:35] = 1.0
    geometric = _volume_targets(grid)[0]
    interpreted = _volume_targets(
        grid,
        interpreted_plane_normal=(0.0, 0.0, 1.0),
        interpreted_plane_basis="independent horizontal geological-contact fixture",
    )[0]
    assert geometric.plane_fit_status.startswith("tabular geometric")
    assert geometric.true_thickness_m is None
    assert interpreted.true_thickness_m == pytest.approx(CELL)
    assert "independently supported plane" in interpreted.thickness_basis
    assert interpreted.plane_fit_rms_m == pytest.approx(0.0)


def test_nonplanar_shape_with_declared_plane_does_not_create_true_thickness():
    target = _cube_target(
        interpreted_plane_normal=(0.0, 0.0, 1.0),
        interpreted_plane_basis="independent planar hypothesis",
    )
    assert target.true_thickness_m is None
    assert "does not support" in target.thickness_basis


@pytest.mark.parametrize("normal", [(0, 0, 0), (1, 2), (np.nan, 0, 1)])
def test_invalid_independently_interpreted_plane_fails_explicitly(normal):
    with pytest.raises(ValueError, match="finite non-zero"):
        _cube_target(interpreted_plane_normal=normal, interpreted_plane_basis="test")


def test_interpreted_plane_requires_a_recorded_independent_basis():
    with pytest.raises(ValueError, match="independent geological support"):
        _cube_target(interpreted_plane_normal=(0, 0, 1))


def test_partial_terrain_does_not_publish_complete_body_depths():
    target = _cube_target(terrain_of=lambda xs, ys: np.where(xs > 10, np.nan, 100.0))
    assert target.terrain_supported_fraction == pytest.approx(0.5)
    assert math.isnan(target.depth_to_top_m)
    assert math.isnan(target.depth_to_bottom_m)
    assert "incomplete" in target.depth_basis


def test_depth_extrema_retain_their_own_surface_coordinates():
    target = _cube_target(terrain_of=lambda xs, ys: 100.0 + 2.0 * xs)
    assert target.depth_to_top_easting_m == pytest.approx(5.0)
    assert target.depth_to_top_elevation_m == pytest.approx(20.0)
    assert target.depth_to_bottom_easting_m == pytest.approx(15.0)
    assert target.depth_to_bottom_elevation_m == pytest.approx(0.0)
    assert target.depth_to_top_ground_elevation_m == pytest.approx(110.0)
    assert target.depth_to_bottom_ground_elevation_m == pytest.approx(130.0)


def test_variable_cell_volumes_weight_centroid_and_axes_without_property_weighting():
    axes, extents, centroid = tg.principal_frame(
        np.array([[0, 0, 0], [100, 0, 0]], dtype=float), weights=np.array([1.0, 8.0])
    )
    np.testing.assert_allclose(centroid, [800.0 / 9.0, 0.0, 0.0])
    assert abs(axes[0, 0]) == pytest.approx(1.0)
    assert extents[0] == pytest.approx(100.0)


@pytest.mark.parametrize("weights", [[-1, 2], [np.nan, 1], [np.inf, 1], [0, 0]])
def test_invalid_cell_volume_weights_fail_explicitly(weights):
    with pytest.raises(ValueError, match="finite non-negative"):
        tg.principal_frame(np.array([[0, 0, 0], [100, 0, 0]]), weights=np.array(weights))


@pytest.mark.parametrize("cell", [0.0, -10.0, np.nan, np.inf])
def test_nonphysical_voxel_sizes_fail_before_extracting_geometry(cell):
    with pytest.raises(ValueError, match="finite positive"):
        _volume_targets(
            np.ones((2, 2, 2)), origin=(0, 0, 0), cell=cell, quantity="chargeability", unit="mV/V"
        )


@pytest.mark.parametrize("name", ["depth_below_surface", "doi"])
def test_voxel_support_arrays_must_share_the_model_geometry(name):
    with pytest.raises(ValueError, match="share the model grid shape"):
        _cube_target(**{name: np.ones((1, 2, 2))})


def test_multi_resolution_section_painting_preserves_ground_at_new_cell_centres():
    model = pd.DataFrame(
        {
            "along_m": [25.0, 62.5],
            "elevation_m": [25.0, 12.5],
            "cell_m": [50.0, 25.0],
            "depth_m": [175.0, 187.5],
            "chargeability_mv_v": [20.0, 20.0],
        }
    )
    target = sg.section_targets(
        model,
        line_id="L1",
        level=10.0,
        quantity="chargeability_mv_v",
        unit="mV/V",
        source="analytical multi-resolution section",
        level_basis="constructed",
        min_area_m2=1.0,
    )[0]
    assert target.ground_elevation_m == pytest.approx(200.0)
    assert target.depth_to_top_m == pytest.approx(150.0)
    assert target.depth_to_bottom_m == pytest.approx(200.0)
    assert target.cross_section_area_m2 == pytest.approx(3125.0)


def test_multi_resolution_volume_painting_preserves_ground_at_new_cell_centres():
    from mining_pipeline.core.interpretation import target_table

    centres = np.array([[25.0, 25.0, 25.0], [62.5, 12.5, 12.5]])
    targets, _masks, _lattice, _facts = target_table._targets_for_model(
        centres=centres,
        widths=np.array([[50.0] * 3, [25.0] * 3]),
        values=np.array([20.0, 20.0]),
        depth=200.0 - centres[:, 2],
        sensitivity=None,
        doi=None,
        doi_threshold=0.2,
        core_depth=200.0,
        scope="test",
        tag="IP",
        quantity="chargeability",
        unit="mV/V",
        source="analytical multi-resolution volume",
        prefix="T",
        depth_caveat=tg.ELECTRICAL_DEPTH_CAVEAT,
    )
    assert len(targets) == 1
    target = targets[0]
    assert target.ground_elevation_m == pytest.approx(200.0)
    assert target.depth_to_top_m == pytest.approx(150.0)
    assert target.depth_to_bottom_m == pytest.approx(200.0)
    assert "common-grid approximation" in target.geometry_basis


def test_known_model_spatial_reference_is_preserved_without_inventing_vertical_datum():
    target = _cube_target(
        spatial=SpatialDeclaration(
            processing_crs="EPSG:32649", horizontal_unit="m", vertical_unit="m"
        )
    )
    assert target.horizontal_crs == "EPSG:32649"
    assert target.vertical_datum is None
    assert "not declared" in target.depth_reference_status


@pytest.mark.parametrize("crs", ["EPSG:4326", "EPSG:2263"])
def test_body_metres_require_a_projected_metric_coordinate_reference(crs):
    with pytest.raises(ValueError, match="projected CRS with metre axes"):
        _cube_target(spatial=SpatialDeclaration(processing_crs=crs))


def test_declared_coordinate_units_are_enforced_before_geometric_measurement():
    with pytest.raises(ValueError, match="in metres"):
        _cube_target(spatial=SpatialDeclaration(horizontal_unit="ft"))


@pytest.mark.parametrize("mismatch", ["horizontal", "vertical"])
def test_declared_model_terrain_reference_mismatch_withholds_depths(mismatch):
    model = SpatialDeclaration(processing_crs="EPSG:32649", processing_vertical_datum="EGM2008")
    terrain = SpatialDeclaration(
        processing_crs="EPSG:32648" if mismatch == "horizontal" else "EPSG:32649",
        processing_vertical_datum="ellipsoidal" if mismatch == "vertical" else "EGM2008",
    )
    target = _cube_target(spatial=model, terrain_spatial=terrain, terrain_of=_terrain(100.0))
    assert math.isnan(target.depth_to_top_m)
    assert math.isnan(target.depth_to_bottom_m)
    assert "differ" in target.depth_basis
    assert target.volume_m3 == pytest.approx(8000.0)


def test_model_relative_source_depth_does_not_use_an_incompatible_external_dem():
    model = SpatialDeclaration(processing_crs="EPSG:32649", processing_vertical_datum="EGM2008")
    terrain = SpatialDeclaration(
        processing_crs="EPSG:32648", processing_vertical_datum="ellipsoidal"
    )
    elevations = np.broadcast_to(np.array([5.0, 15.0])[:, None, None], (2, 2, 2))
    target = _cube_target(
        spatial=model,
        terrain_spatial=terrain,
        terrain_of=_terrain(200.0),
        depth_below_surface=100.0 - elevations,
    )
    assert target.depth_to_top_m == pytest.approx(80.0)
    assert target.ground_elevation_m == pytest.approx(100.0)


def test_base_touching_model_lower_boundary_is_explicitly_unresolved():
    target = _cube_target(terrain_of=_terrain(100.0))
    assert "unresolved" in target.base_status
    assert "elevation_min" in target.model_extent_status


def test_degenerate_one_cell_does_not_support_interpreted_true_thickness():
    target = _volume_targets(
        np.ones((1, 1, 1)),
        origin=(0, 0, 0),
        cell=10.0,
        quantity="chargeability",
        unit="mV/V",
        min_cells=1,
    )[0]
    assert target.true_thickness_m is None
    assert "degenerate" in target.plane_fit_status
    assert target.orientation is not None
    assert target.orientation.shape_class == "blob-like (no reliable attitude)"


def test_published_target_row_uses_json_null_for_unavailable_geometry():
    import json

    from mining_pipeline.core.interpretation import target_table

    row = target_table.target_row(_cube_target())
    assert row["true_thickness_m"] is None
    assert row["depth_to_top_m"] is None
    assert row["vertical_datum"] is None
    json.dumps(row, allow_nan=False)


def test_section_overlap_depths_use_source_cell_ground_instead_of_body_mean():
    body = _cube_target(terrain_of=lambda xs, ys: 100.0 + 2.0 * xs)
    zone = sg.SectionTarget("S1", "IP", "L1", "chargeability", "mV/V", ground_elevation_m=120.0)
    cells = pd.DataFrame(
        {
            "easting": [5.0, 15.0],
            "northing": [5.0, 5.0],
            "elevation_m": [5.0, 5.0],
            "along_m": [5.0, 15.0],
            "depth_m": [105.0, 125.0],
        }
    )
    overlap = sg.overlaps_with_sections(
        [body],
        [zone],
        masks={body.target_id: np.ones((2, 2, 2), dtype=bool)},
        origin=(0, 0, 0),
        cell=10.0,
        shape=(2, 2, 2),
        section_cells={"S1": cells},
    )[0]
    assert overlap.depth_from_m == pytest.approx(105.0)
    assert overlap.depth_to_m == pytest.approx(125.0)
    assert "original section-cell centres" in overlap.depth_basis


def test_section_overlap_without_local_depth_does_not_invent_depth_from_mean_ground():
    body = _cube_target(terrain_of=lambda xs, ys: 100.0 + 2.0 * xs)
    zone = sg.SectionTarget("S1", "IP", "L1", "chargeability", "mV/V", ground_elevation_m=120.0)
    cells = pd.DataFrame(
        {"easting": [5.0], "northing": [5.0], "elevation_m": [5.0], "along_m": [5.0]}
    )
    overlap = sg.overlaps_with_sections(
        [body],
        [zone],
        masks={body.target_id: np.ones((2, 2, 2), dtype=bool)},
        origin=(0, 0, 0),
        cell=10.0,
        shape=(2, 2, 2),
        section_cells={"S1": cells},
    )[0]
    assert math.isnan(overlap.depth_from_m)
    assert math.isnan(overlap.depth_to_m)
    assert "unavailable" in overlap.depth_basis


def test_a_walked_block_gets_its_own_target_prefix():
    from mining_pipeline.core.interpretation.target_table import block_prefix

    assert block_prefix("MAG_B02") == "B02"
    assert block_prefix("block_MAG_B01") == "B01"
    assert block_prefix("GROUND_B02") == "G02"
    assert block_prefix("block_GROUND_B01") == "G01"


def _rod(trend_deg: float, plunge_deg: float, *, length: float = 400.0, radius: float = 15.0):
    """The cells of a straight rod ``length`` m long, plunging ``plunge_deg`` down towards
    ``trend_deg``, on a 10 m lattice."""

    trend, plunge = math.radians(trend_deg), math.radians(plunge_deg)
    axis = np.array(
        (math.sin(trend) * math.cos(plunge), math.cos(trend) * math.cos(plunge), -math.sin(plunge))
    )
    half = length / 2 + radius
    grid = np.arange(-half, half + CELL / 2, CELL)
    x, y, z = np.meshgrid(grid, grid, grid, indexing="ij")
    points = np.column_stack((x.ravel(), y.ravel(), z.ravel()))
    along = points @ axis
    across = np.linalg.norm(points - np.outer(along, axis), axis=1)
    return points[(np.abs(along) <= length / 2) & (across <= radius)]


@pytest.mark.parametrize(
    ("trend", "plunge"),
    [(90.0, 30.0), (270.0, 30.0), (0.0, 30.0), (180.0, 30.0), (135.0, 60.0), (315.0, 10.0)],
)
def test_a_plunging_rod_trends_towards_the_end_that_goes_down(trend, plunge):
    """The review of 10 December 2026 found a rod descending east at 30 degrees reported as
    trending 270: the long axis was turned up before its bearing was read."""

    axes, extents, _centroid = tg.principal_frame(_rod(trend, plunge))
    orientation = tg.orientation_of(axes, extents, cell=CELL)
    assert orientation.long_axis_plunge_deg == pytest.approx(plunge, abs=1.0)
    assert (orientation.long_axis_azimuth_deg - trend + 180.0) % 360.0 - 180.0 == pytest.approx(
        0.0, abs=1.0
    )
    # An eigenvector's sign is arbitrary, and the long axis's attitude does not depend on it.
    flipped = tg.orientation_of(-axes, extents, cell=CELL)
    assert (flipped.long_axis_azimuth_deg, flipped.long_axis_plunge_deg) == pytest.approx(
        (orientation.long_axis_azimuth_deg, orientation.long_axis_plunge_deg)
    )


@pytest.mark.parametrize(
    ("vector", "trend", "plunge"),
    [
        ((1.0, 0.0, -1.0), 90.0, 45.0),
        ((-1.0, 0.0, 1.0), 90.0, 45.0),
        ((-1.0, 0.0, -1.0), 270.0, 45.0),
        ((0.0, 1.0, -0.5), 0.0, math.degrees(math.atan(0.5))),
        ((0.0, -1.0, -0.5), 180.0, math.degrees(math.atan(0.5))),
        # A level axis is axial: east-west is 090 whichever end the vector names.
        ((1.0, 0.0, 0.0), 90.0, 0.0),
        ((-1.0, 0.0, 0.0), 90.0, 0.0),
        ((-1.0, 0.0, 1e-6), 90.0, 0.0),
        ((0.0, 1.0, 0.0), 0.0, 0.0),
    ],
)
def test_a_long_axis_trend_and_plunge_are_those_of_its_lower_end(vector, trend, plunge):
    found = tg.line_attitude(np.asarray(vector))
    assert found == pytest.approx((trend, plunge), abs=1e-4)


def test_a_vertical_long_axis_has_no_trend():
    for vector in ((0.0, 0.0, 1.0), (0.0, 0.0, -1.0), (1e-4, 0.0, -1.0)):
        trend, plunge = tg.line_attitude(np.asarray(vector))
        assert math.isnan(trend) and plunge == pytest.approx(90.0, abs=0.01)
    axes, extents, _centroid = tg.principal_frame(_rod(0.0, 90.0))
    orientation = tg.orientation_of(axes, extents, cell=CELL)
    assert math.isnan(orientation.long_axis_azimuth_deg)
    assert orientation.long_axis_plunge_deg == pytest.approx(90.0, abs=0.5)


def _centre_square_thickness(points: np.ndarray, normal: np.ndarray, cell: float) -> float:
    """The thickness the method before 15 December 2026 gave: the volume over the squares one
    cell wide, fixed to the plane's axes, that the cells' centres fall in (audit GEO-01)."""

    unit = normal / np.linalg.norm(normal)
    helper = np.array([1.0, 0.0, 0.0]) if abs(unit[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    first = np.cross(unit, helper)
    first /= np.linalg.norm(first)
    second = np.cross(unit, first)
    squares = np.floor(np.column_stack((points @ first, points @ second)) / cell)
    return float(len(points) * cell / len(np.unique(squares, axis=0)))


def test_the_thickness_is_the_analytic_one_wherever_the_cells_lie():
    """GEO-01: the thickness is the volume over the union of the cubes' own shadows on the
    plane, so a unit cube under an oblique plane, whose shadow is a hexagon of area sqrt(3), is
    1/sqrt(3) thick, and a sheet keeps its thickness wherever it is moved. Counting the squares
    the cells' centres fall in, the counterexample, gives the cube 1 and moves with the cells."""

    oblique = np.ones(3) / math.sqrt(3.0)
    one = np.zeros((1, 3))
    assert _centre_square_thickness(one, oblique, 1.0) == pytest.approx(1.0)
    exact = tg.mean_thickness_across(one, oblique, 1.0)
    assert exact == pytest.approx(1.0 / math.sqrt(3.0), rel=1e-9)
    level = tg.mean_thickness_across(one, np.array([0.0, 0.0, 1.0]), 1.0)
    assert level == pytest.approx(1.0, rel=1e-9)
    # A staircase sheet of 432 cells: the centre squares move with the cells, the union does not.
    sheet = np.array(
        [(x, y, z - (x // 2)) for x in range(12) for y in range(18) for z in range(2)], float
    )
    axes, _, _ = tg.principal_frame(sheet)
    normal = axes[2]
    shifts = [(0, 0, 0), (0.5, 0.5, 0.5), (0.25, 0.5, 0.75), (0, 0, 0.25), (1000, 1000, 0)]
    squares = {_centre_square_thickness(sheet + s, normal, 1.0) for s in shifts}
    union = [tg.mean_thickness_across(sheet + s, normal, 1.0) for s in shifts]
    assert len(squares) > 1
    assert max(union) - min(union) <= 1e-9 * max(union)


def test_a_tabular_body_s_plane_and_the_view_s_characteristics_give_one_thickness():
    """GEO-01 threaded through: the inventory's plane (``body_inventory.plane_of``) and the 3-D
    view's characteristics read a sheet's true thickness from its cubes' shadows, so both give
    the analytic thickness of a sheet two cells thick lying oblique to the axes."""

    from mining_pipeline.core.interpretation import body_characteristics, body_inventory

    cell = 25.0
    sheet = np.array(
        [
            (x * cell, y * cell, (z - x) * cell)
            for x in range(16)
            for y in range(16)
            for z in range(2)
        ],
        float,
    )
    axes, extents, _ = tg.principal_frame(sheet)
    orientation = tg.orientation_of(axes, extents, cell=cell)
    plane = body_inventory.plane_of(orientation, sheet, cell)
    expected = tg.mean_thickness_across(sheet, orientation.upward_normal(), cell)
    assert plane["true_thickness_m"] == pytest.approx(expected)
    assert plane["true_thickness_m"] != pytest.approx(
        _centre_square_thickness(sheet, orientation.upward_normal(), cell)
    )
    record = body_characteristics.of_cells(sheet, cell)
    assert record["plane"] == "defined"
    assert record["true_thickness_m"] == pytest.approx(expected, abs=0.5)


def test_a_bracket_that_does_not_move_from_the_level_tests_nothing():
    """A volume ratio of one from levels that all coincide with the body's own says nothing of
    the body: no ratio is given and the body is called neither separable nor stable."""

    same = tg.threshold_extent_record({"volume_m3": (8.0, 8.0)}, levels=(0.01, 0.01, 0.01))
    assert same["threshold_extent_status"] == "not_tested"
    assert same["threshold_volume_ratio"] is None
    assert "No meaningful threshold variation tested" in same["threshold_extent_qualification"]
    lower = tg.threshold_extent_record({"volume_m3": (8.0, 12.0)}, levels=(0.05, 0.02, 0.05))
    assert lower["threshold_extent_status"] == "one_sided"
    assert lower["threshold_volume_ratio"] == pytest.approx(1.5)
    assert "was not tested" in lower["threshold_extent_qualification"]
    moved = tg.threshold_extent_record({"volume_m3": (8.0, 12.0)}, levels=(0.05, 0.02, 0.08))
    assert moved["threshold_extent_status"] == "below_large_change_criterion"
    wide = tg.threshold_extent_record({"volume_m3": (8.0, 800.0)}, levels=(0.05, 0.02, 0.05))
    assert wide["threshold_extent_status"] == "unresolved"


def test_a_bracket_on_one_side_of_the_level_or_a_body_that_vanishes_gives_no_two_sided_span():
    """GEO-05: both tested levels below the body's own (the floor lifting its own above them)
    tested one side of its edge only, and a body absent at a tested level has no volume span
    across its edge at all; both were reported as a span below the large-change criterion."""

    below = tg.threshold_extent_record({"volume_m3": (8.0, 12.0)}, levels=(8.29863, 8.0, 8.26685))
    assert below["threshold_extent_status"] == "one_sided"
    assert below["threshold_volume_ratio"] == pytest.approx(1.5)
    assert "below its own level of 8.2986" in below["threshold_extent_qualification"]
    assert "above it was not tested" in below["threshold_extent_qualification"]
    above = tg.threshold_extent_record({"volume_m3": (4.0, 8.0)}, levels=(0.05, 0.07, 0.09))
    assert above["threshold_extent_status"] == "one_sided"
    assert "below it was not tested" in above["threshold_extent_qualification"]
    # Found at the lower cutoff, gone at the higher: no ratio, and it says where it vanished.
    gone = tg.threshold_extent_record(
        {"volume_m3": (8.0, 58.64)}, levels=(0.05, 0.02, 0.08), absent=(0.08,)
    )
    assert gone["threshold_extent_status"] == "disappears"
    assert gone["threshold_volume_ratio"] is None
    assert "Absent at 0.08 (above its own level)" in gone["threshold_extent_qualification"]
    assert "conditional on its being found" in gone["threshold_extent_qualification"]
    assert "merges" not in gone["threshold_extent_qualification"]
    # Gone above and merging with the ground below: both are said, and no ratio is given.
    merging = tg.threshold_extent_record(
        {"volume_m3": (8.0, 800.0)}, levels=(0.05, 0.02, 0.08), absent=(0.08,)
    )
    assert merging["threshold_extent_status"] == "disappears"
    assert merging["threshold_volume_ratio"] is None
    assert (
        "spans 100x, so at the looser level it merges" in merging["threshold_extent_qualification"]
    )
    # Exchanging which side vanished says the other side.
    lost = tg.threshold_extent_record(
        {"volume_m3": (8.0, 8.0)}, levels=(0.05, 0.02, 0.08), absent=(0.02,)
    )
    assert "Absent at 0.02 (below its own level)" in lost["threshold_extent_qualification"]


def test_a_body_gone_at_a_bracketing_level_is_said_to_vanish_in_the_volume_targets():
    grid = np.full((5, 5, 24), np.nan)
    grid[2, 2, 2:12] = 0.5
    grid[2, 2, 2] = 1.0
    (target,) = _volume_targets(
        grid, level=0.4, source="fixture", level_basis="levels", bracket=(0.1, 2.0), min_cells=1
    )
    assert target.threshold_extent_status == "disappears"
    assert target.threshold_volume_ratio is None
    assert "Absent at 2 (above its own level)" in target.threshold_extent_qualification
