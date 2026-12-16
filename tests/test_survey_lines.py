"""Survey-line geometry and levelling on generic line frames and plain record tracks."""

from __future__ import annotations

import math

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString

from mining_pipeline.core import survey_lines


def _line(name, block, start, end, *, cross=0.0):
    (x0, y0), (x1, y1) = start, end
    return {
        "name": name,
        "block_id": block,
        "azimuth_deg": math.degrees(math.atan2(x1 - x0, y1 - y0)) % 360.0,
        "length_m": math.hypot(x1 - x0, y1 - y0),
        "cross_coordinate_m": cross,
        "geometry": LineString([start, end]),
    }


def test_roles_come_from_each_blocks_own_directions():
    rows = [_line(f"N{x}", "north", (x, 0), (x, 1000), cross=x) for x in (0, 50, 100, 150)]
    rows[1] = _line("N50", "north", (50, 1000), (50, 0), cross=50)
    rows += [_line("NX", "north", (-20, 400), (170, 410), cross=75)]
    rows += [_line(f"S{y}", "south", (0, -y), (800, -y), cross=y) for y in (500, 600, 700)]
    lines = gpd.GeoDataFrame(rows, crs=32647)  # ty: ignore[no-matching-overload]

    roles = survey_lines.classify_line_roles(lines, 25.0)

    by_name = roles.set_index("name")
    # A line flown the other way along the axis is still a production line, and a block whose
    # lines all run one way keeps them all as production lines.
    assert by_name.loc["NX", "line_role"] == "tie"
    assert (by_name.drop(index="NX").line_role == "production").all()
    # The tie sits between N50 and N100 across the axis and does not count as a step.
    assert np.isnan(by_name.loc[["N0", "NX", "S500"], "spacing_from_previous_m"]).all()
    assert by_name.loc[["N50", "N100", "N150"], "spacing_from_previous_m"].tolist() == [50.0] * 3
    assert by_name.loc[["S600", "S700"], "spacing_from_previous_m"].tolist() == [100.0, 100.0]
    assert "line_role" not in lines


def _old_dominant_axis(azimuths, lengths):
    angles = np.radians(azimuths % 180.0) * 2.0
    value = math.atan2(
        float(np.sum(lengths * np.sin(angles))), float(np.sum(lengths * np.cos(angles)))
    )
    return float(math.degrees(value) / 2.0 % 180.0)


def _old_heading_axis(azimuths, weights):
    doubled = np.radians(2.0 * azimuths)
    angle = math.degrees(
        math.atan2(
            float(np.sum(weights * np.sin(doubled))), float(np.sum(weights * np.cos(doubled)))
        )
    )
    return (angle / 2.0) % 180.0


def _old_survey_axis(radians, weights):
    doubled = 2.0 * radians
    axis = (
        math.atan2(
            float(np.sum(weights * np.sin(doubled))), float(np.sum(weights * np.cos(doubled)))
        )
        / 2.0
    )
    return float(math.degrees(axis) % 180.0)


def _old_table_axis(bearings):
    doubled = np.radians(2.0 * np.asarray(bearings, float))
    return float(np.degrees(np.arctan2(np.sin(doubled).sum(), np.cos(doubled).sum())) / 2 % 180)


def test_every_line_axis_is_the_one_axial_mean_and_unchanged_bit_for_bit():
    """GEO-08: the survey lines', the heading compensation's, the flight axis's and the table's
    axial means were four copies of the doubled-angle mean. They now call
    ``orientation_statistics.axial_mean`` and give the same bits as before on any lines; where
    the directions cancel exactly there is no axis, and each refuses to make one up."""

    from mining_pipeline.core.magnetics import heading_compensation, processing
    from mining_pipeline.products import table1

    rng = np.random.default_rng(11)
    for _ in range(3000):
        n = int(rng.integers(1, 40))
        azimuths = rng.uniform(0.0, 360.0, n)
        lengths = rng.uniform(1.0, 5000.0, n)
        lines = pd.DataFrame({"azimuth_deg": azimuths, "length_m": lengths})
        assert survey_lines.dominant_axis(lines) == _old_dominant_axis(azimuths, lengths)
        assert heading_compensation._axis_deg(azimuths, lengths) == _old_heading_axis(
            azimuths, lengths
        )
        radians = np.radians(azimuths) - np.pi
        assert processing._flight_axis(radians, lengths) == _old_survey_axis(radians, lengths)
        assert table1._mean_axis(list(azimuths)) == _old_table_axis(azimuths)
    crossed = pd.DataFrame({"azimuth_deg": [0.0, 90.0, 180.0], "length_m": [100.0, 200.0, 100.0]})
    with pytest.raises(ValueError, match="cancel"):
        survey_lines.dominant_axis(crossed)
    with pytest.raises(ValueError, match="cancel"):
        heading_compensation._axis_deg(np.array([45.0, 135.0]), np.array([3.0, 3.0]))
    with pytest.raises(processing.MagneticProcessingError, match="cancel"):
        processing._flight_axis(np.array([0.0, np.pi / 2]), np.array([1.0, 1.0]))
    assert table1._axis_words(table1._mean_axis([10.0, 100.0])) == "no common axis"


def test_a_block_of_isolated_points_has_no_axis_and_the_block_steps_pass_it_by():
    """A block made only of isolated points (paths with no length) has no line axis. GEO-08
    rightly stopped making one up, but the block-by-block steps then stopped at such a block;
    they now leave it without ties, spacing or line ends, and read the other blocks as before."""

    from shapely.geometry import Point

    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "block_id": ["A", "A", "A", "A", "B", "B"],
            "azimuth_deg": [0.0, 0.0, 0.0, 90.0, 0.0, 0.0],
            "length_m": [1000.0, 1000.0, 1000.0, 300.0, 0.0, 0.0],
            "cross_coordinate_m": [0.0, 100.0, 200.0, 500.0, np.nan, np.nan],
        },
        geometry=gpd.GeoSeries(
            [
                LineString([(0, 0), (0, 1000)]),
                LineString([(100, 0), (100, 1000)]),
                LineString([(200, 0), (200, 1000)]),
                LineString([(-50, 500), (250, 500)]),
                Point(5000, 0),
                Point(5100, 0),
            ]
        ),
        crs=32646,
    )
    points = lines[lines.block_id.eq("B")]
    assert math.isnan(survey_lines.line_axis(points))
    with pytest.raises(ValueError, match="cancel"):
        survey_lines.dominant_axis(points)
    assert survey_lines.line_axis(lines[lines.block_id.eq("A")]) == pytest.approx(0.0)

    roles = survey_lines.classify_line_roles(lines, 15.0)
    assert roles.line_role.tolist() == ["production"] * 3 + ["tie"] + ["production"] * 2
    assert roles.loc[roles.block_id.eq("B"), "spacing_from_previous_m"].isna().all()
    spacings = survey_lines.line_spacings(roles)
    assert np.isfinite(spacings[:3]).all() and np.isnan(spacings[4:]).all()


def test_axial_angles_cluster_by_gap_and_join_across_north():
    clusters = survey_lines.cluster_axial_angles(np.array([8.0, 12.0, 190.0, 98.0, 102.0, 280.0]))
    np.testing.assert_allclose(clusters, [10.0, 100.0])

    wrapped = survey_lines.cluster_axial_angles(np.array([178.0, 179.5, 1.0, 2.5, 90.0]))
    assert len(wrapped) == 2
    assert wrapped[0] == pytest.approx(0.25)
    assert wrapped[1] == pytest.approx(90.0)

    assert survey_lines.cluster_axial_angles([0.0, 20.0, 40.0]) == pytest.approx((10.0, 40.0))
    assert survey_lines.cluster_axial_angles([0.0, 20.0, 40.0], gap_deg=35.0) == pytest.approx(
        (20.0,)
    )


def _parallel_block(offsets, *, block="A"):
    rows = [_line(f"{block}{x:g}", block, (x, 0), (x, 1000)) for x in offsets]
    return gpd.GeoDataFrame(rows, crs=32647).assign(line_role="production")  # ty: ignore[no-matching-overload]


def test_spacing_is_measured_along_plain_lines_and_a_gap_is_not_a_spacing():
    lines = _parallel_block((0.0, 50.0, 100.0, 150.0, 300.0))

    spacing = dict(zip(lines["name"], survey_lines.line_spacings(lines), strict=True))

    assert spacing["A0"] == pytest.approx(50.0)
    assert spacing["A100"] == pytest.approx(50.0)
    # The line beyond the 150 m gap is held to 1.5 times the spacing of the line beside it.
    assert spacing["A300"] == pytest.approx(survey_lines.SPACING_NEIGHBOUR_LIMIT * 50.0)
    assert survey_lines.measured_line_spacing(lines) == {"A": pytest.approx(50.0)}
    assert survey_lines.dominant_axis(lines) == pytest.approx(0.0)


def _spacings(offsets):
    lines = _parallel_block(offsets)
    return dict(zip(offsets, survey_lines.line_spacings(lines), strict=True))


def test_a_neighbour_before_a_gap_is_not_taken_for_a_repeat():
    # The 50 m line's neighbour at 100 m is closer than half its gap to the line beyond the
    # gap, at 250 m, but it lies at the spacing the lines around it are flown at.
    spacing = _spacings((0.0, 50.0, 100.0, 250.0))
    assert [spacing[x] for x in (0.0, 50.0, 100.0)] == pytest.approx([50.0] * 3)
    assert spacing[250.0] == pytest.approx(survey_lines.SPACING_NEIGHBOUR_LIMIT * 50.0)

    # At a block's edge the lone neighbour on the other side is not a repeat either.
    edge = _spacings((0.0, 50.0, 200.0, 250.0, 300.0))
    assert list(edge.values()) == pytest.approx([50.0] * 5)


def test_a_line_flown_again_a_few_metres_off_is_still_a_repeat():
    spacing = _spacings((0.0, 50.0, 53.0, 100.0, 150.0))
    assert spacing[50.0] == pytest.approx(50.0)
    assert spacing[53.0] == pytest.approx(47.0)

    # Every line flown twice, by two flights 6 m apart: no line takes 6 m as its spacing.
    twice = _spacings(tuple(x + shift for x in (0.0, 100.0, 200.0, 300.0) for shift in (0.0, 6.0)))
    assert min(twice.values()) == pytest.approx(94.0)


def test_an_infill_beside_wider_lines_keeps_its_own_spacing():
    # The infill's edge line sees the first 100 m line 100 m beyond its neighbour, and that
    # 100 m line has the infill's edge line beside it; neither takes the other's spacing.
    offsets = (0.0, 25.0, 50.0, 150.0, 250.0, 350.0)
    for order in (offsets, offsets[::-1]):
        spacing = _spacings(order)
        assert [spacing[x] for x in (0.0, 25.0, 50.0)] == pytest.approx([25.0] * 3)
        assert [spacing[x] for x in (150.0, 250.0, 350.0)] == pytest.approx([100.0] * 3)

    # A line alone in a gap between areas is still held to its neighbours' spacing.
    alone = _spacings((0.0, 50.0, 100.0, 300.0, 500.0, 550.0, 600.0))
    assert alone[300.0] == pytest.approx(survey_lines.SPACING_NEIGHBOUR_LIMIT * 50.0)


def test_an_edge_line_beside_a_gap_is_held_to_its_neighbours_spacing():
    spacing = _spacings((0.0, 150.0, 200.0, 250.0))
    assert spacing[0.0] == pytest.approx(survey_lines.SPACING_NEIGHBOUR_LIMIT * 50.0)
    assert [spacing[x] for x in (150.0, 200.0, 250.0)] == pytest.approx([50.0] * 3)


def test_blanking_follows_each_lines_spacing_and_ties_take_their_blocks():
    lines = pd.concat(
        [
            _parallel_block((0.0, 50.0, 100.0, 150.0, 300.0)),
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                [_line("T", "A", (-20, 500), (320, 500))], crs=32647
            ).assign(line_role="tie"),
        ],
        ignore_index=True,
    )

    blanked, blanking = survey_lines.assign_blanking(lines, configured_m=None, floor_m=20.0)

    distance = dict(zip(blanked["name"], blanked["blanking_distance_m"], strict=True))
    fraction = survey_lines.GRID_BLANKING_SPACING_FRACTION
    assert distance["A0"] == pytest.approx(fraction * 50.0)
    assert distance["A300"] == pytest.approx(fraction * 75.0)
    assert np.isnan(blanked.loc[blanked["name"].eq("T"), "line_spacing_m"]).all()
    assert distance["T"] == pytest.approx(blanking["A"]["blanking_distance_m"])
    assert blanking["A"]["line_spacing_max_m"] == pytest.approx(75.0)
    assert blanking["A"]["blanking_distance_max_m"] == pytest.approx(fraction * 75.0)

    configured, _ = survey_lines.assign_blanking(lines, configured_m=45.0, floor_m=20.0)
    assert (configured["blanking_distance_m"] == 45.0).all()
    unmeasured, record = survey_lines.assign_blanking(
        lines, configured_m=None, floor_m=20.0, measure=False
    )
    assert (unmeasured["blanking_distance_m"] == 20.0).all()
    assert "no line spacing" in record["A"]["blanking_basis"]


def _along_x():
    x = np.arange(0.0, 101.0, 10.0)
    return survey_lines.Track(x, np.zeros_like(x), 100.0 + 0.1 * x)


def test_a_crossing_is_located_on_each_track_with_its_height_difference():
    y = np.array([-48.0, -28.0, -8.0, 12.0, 32.0, 52.0])
    across = survey_lines.Track(np.full(y.size, 37.0), y, np.full(y.size, 103.0))

    [crossing] = survey_lines.track_crossings(_along_x(), across)

    assert (crossing.x, crossing.y) == pytest.approx((37.0, 0.0))
    first, second = crossing.first, crossing.second
    assert (first.segment, first.nearest) == (3, 4)
    assert first.fraction == pytest.approx(0.7) and first.position == pytest.approx(3.7)
    assert first.distance_m == pytest.approx(3.0)
    assert (second.segment, second.nearest) == (2, 2)
    assert second.position == pytest.approx(2.4) and second.distance_m == pytest.approx(8.0)
    assert crossing.height_difference_m == pytest.approx(103.7 - 103.0)

    [reverse] = survey_lines.track_crossings(across, _along_x())
    assert reverse.first == second and reverse.second == first
    assert reverse.height_difference_m == pytest.approx(-0.7)


def test_tracks_that_do_not_cross_or_cross_themselves_give_no_crossing():
    y = np.linspace(-50.0, 50.0, 6)
    assert survey_lines.track_crossings(_along_x(), survey_lines.Track(np.full(6, 150.0), y)) == []

    loop = survey_lines.Track([20.0, 60.0, 40.0, 40.0], [-20.0, -20.0, -40.0, 30.0])
    assert loop.path is None
    assert survey_lines.track_crossings(_along_x(), loop) == []
    still = survey_lines.Track([40.0, 40.0, 40.0], [0.0, 0.0, 0.0])
    assert still.path is None
    assert survey_lines.Track([1.0], [2.0]).path is None
    assert survey_lines.Track([0.0, np.nan], [0.0, 1.0]).path is None


def test_a_track_crossing_twice_gives_both_crossings_and_no_height_without_heights():
    turn = survey_lines.Track([20.0, 20.0, 60.0, 60.0], [-30.0, 30.0, 30.0, -30.0])

    crossings = sorted(survey_lines.track_crossings(_along_x(), turn), key=lambda item: item.x)

    assert [(item.x, item.y) for item in crossings] == pytest.approx([(20.0, 0.0), (60.0, 0.0)])
    assert [item.first.position for item in crossings] == pytest.approx([2.0, 6.0])
    assert [item.first.distance_m for item in crossings] == pytest.approx([0.0, 0.0])
    assert [item.second.position for item in crossings] == pytest.approx([0.5, 2.5])
    assert [item.second.nearest for item in crossings] == [0, 2]
    assert all(np.isnan(item.height_difference_m) for item in crossings)


def test_a_crossing_at_a_record_takes_that_records_height_alone():
    heights = np.full(11, np.nan)
    heights[4] = 104.0
    x = np.arange(0.0, 101.0, 10.0)
    line = survey_lines.Track(x, np.zeros_like(x), heights)
    tie = survey_lines.Track([40.0, 40.0], [-10.0, 10.0], [100.0, 102.0])

    [crossing] = survey_lines.track_crossings(line, tie)

    assert crossing.first.fraction in (0.0, 1.0)
    assert crossing.first.nearest == 4 and crossing.first.distance_m == pytest.approx(0.0)
    assert crossing.height_difference_m == pytest.approx(104.0 - 101.0)


def test_each_tie_is_crossed_with_the_production_lines_of_its_own_block():
    rows = []
    for block, x0 in (("A", 0.0), ("B", 0.0)):
        for x in (x0, x0 + 50.0):
            rows += [
                {"line": f"{block}{x:g}", "east": x, "north": y, "alt": 100.0, "t": y}
                for y in np.arange(0.0, 101.0, 10.0)
            ]
        rows += [
            {"line": f"{block}T", "east": e, "north": 45.0, "alt": 101.0, "t": e}
            for e in np.arange(-25.0, 71.0, 10.0)
        ]
    records = pd.DataFrame(rows).sample(frac=1.0, random_state=3)
    records.index = [f"r{index}" for index in range(len(records))]
    lines = pd.DataFrame(
        {
            "line_id": ["A0", "A50", "AT", "B0", "B50", "BT"],
            "block_id": ["A", "A", "A", "B", "B", "B"],
            "line_role": ["production", "production", "tie"] * 2,
        }
    )

    crossings = survey_lines.tie_crossings(
        records,
        lines,
        x_column="east",
        y_column="north",
        z_column="alt",
        time_column="t",
        line_column="line",
    )

    assert sorted(zip(crossings.line_id, crossings.tie_id, strict=True)) == [
        ("A0", "AT"),
        ("A50", "AT"),
        ("B0", "BT"),
        ("B50", "BT"),
    ]
    np.testing.assert_allclose(crossings.y, 45.0)
    np.testing.assert_allclose(crossings.line_position, 4.5)
    np.testing.assert_allclose(crossings.line_distance_m, 5.0)
    np.testing.assert_allclose(crossings.height_difference_m, -1.0)
    first = crossings.loc[crossings.line_id.eq("A50")].iloc[0]
    nearest = records.loc[first.line_record]
    assert (nearest.line, nearest.north) == ("A50", 40.0)
    # Half way between two tie records, the earlier one is the nearest.
    assert records.loc[first.tie_record, "east"] == 45.0
    assert first.tie_distance_m == pytest.approx(5.0)


def test_offsets_are_unit_free_and_hold_each_network_part_to_its_mean():
    offsets = survey_lines.solve_offsets(
        ["P1", "P2", "Q1"], ["T", "T", "U"], [0.2, -0.1, 0.05], [0.01, 0.01, 0.01]
    )

    assert offsets["P1"] - offsets["T"] == pytest.approx(-0.2, abs=1e-6)
    assert offsets["P2"] - offsets["T"] == pytest.approx(0.1, abs=1e-6)
    assert offsets["P1"] + offsets["P2"] + offsets["T"] == pytest.approx(0.0, abs=1e-6)
    assert offsets["Q1"] + offsets["U"] == pytest.approx(0.0, abs=1e-6)
    weighted = survey_lines.solve_offsets(["P"], ["T"], [1.0], [0.01], sizes={"P": 3.0})
    assert 3.0 * weighted["P"] + weighted["T"] == pytest.approx(0.0, abs=1e-6)
    assert survey_lines.network_parts(
        {"line_a": ["P1", "P2", "Q1"], "line_b": ["T", "T", "U"]}
    ) == [
        ["P1", "P2", "T"],
        ["Q1", "U"],
    ]


def test_offsets_with_a_prior_spread_are_the_best_linear_unbiased_prediction():
    first, second = ["A", "A", "B", "C", "C"], ["B", "C", "D", "D", "B"]
    residuals = np.array([0.04, -0.02, 0.05, 0.01, -0.03])
    uncertainties = np.array([0.03, 0.05, 0.04, 0.02, 0.06])
    spreads = {"A": 0.02, "B": 0.03, "C": 0.025, "D": 0.02}

    offsets = survey_lines.solve_offsets(
        first, second, residuals, uncertainties, prior_sigma=spreads
    )

    # Residual = (o[first] - o[second]) + error, so the offsets that remove it are minus the
    # random effects' prediction: -(D' W D + P)^-1 D' W r.
    members = ["A", "B", "C", "D"]
    design = np.zeros((len(first), len(members)))
    for row, (left, right) in enumerate(zip(first, second, strict=True)):
        design[row, members.index(left)] += 1.0
        design[row, members.index(right)] -= 1.0
    weight = np.diag(1 / uncertainties**2)
    prior = np.diag([1 / spreads[member] ** 2 for member in members])
    expected = -np.linalg.solve(design.T @ weight @ design + prior, design.T @ weight @ residuals)
    assert [offsets[member] for member in members] == pytest.approx(expected.tolist(), abs=1e-12)
    # The same spread for every member may be given once.
    common = survey_lines.solve_offsets(first, second, residuals, uncertainties, prior_sigma=0.02)
    assert common == survey_lines.solve_offsets(
        first, second, residuals, uncertainties, prior_sigma=dict.fromkeys(members, 0.02)
    )


def test_offsets_without_a_prior_spread_are_unchanged():
    # Inconsistent, unequally weighted differences in two parts, one member counted twice. The
    # expected offsets are those the solve gave before the prior spread existed.
    first, second = ["A", "B", "C", "A", "D"], ["B", "C", "A", "C", "E"]
    residuals = [0.1, 0.05, -0.12, 0.03, 0.2]
    uncertainties = [0.02, 0.05, 0.03, 0.04, 0.03]

    offsets = survey_lines.solve_offsets(
        first, second, residuals, uncertainties, sizes={"B": 2.0}, prior_sigma=None
    )

    assert offsets == pytest.approx(
        {
            "A": -0.07089470655926353,
            "B": 0.021924626006904473,
            "C": 0.027045454545454522,
            "D": -0.09999999999999996,
            "E": 0.09999999999999998,
        },
        abs=1e-12,
    )


def test_levelling_verdicts_in_a_log_unit_report_that_units_figures():
    crossovers = pd.DataFrame(
        {
            "line_a": ["L1", "L2", "L1", "L2", "M1"],
            "line_b": ["T1", "T1", "T2", "T2", "U1"],
            "residual_ln": [0.20, -0.10, 0.18, -0.12, 0.30],
            "uncertainty_ln": [0.02, 0.02, 0.02, 0.02, 0.02],
            "counting_uncertainty_ln": [0.015] * 5,
        }
    )
    lines = pd.DataFrame(
        {
            "line_id": ["L1", "L2", "L3", "T1", "T2", "M1", "U1"],
            "block_id": ["A", "A", "A", "A", "A", "B", "B"],
        }
    )
    offsets = survey_lines.solve_offsets(
        crossovers.line_a, crossovers.line_b, crossovers.residual_ln, crossovers.uncertainty_ln
    )
    crossovers["residual_after_ln"] = survey_lines.crossover_residuals_after(
        crossovers, offsets, residual_column="residual_ln"
    )
    crossovers.loc[crossovers.line_a.eq("M1"), "residual_after_ln"] = 0.5

    status, (first, second) = survey_lines.levelling_verdicts(
        crossovers,
        lines,
        unit="ln",
        uncertainty_factor=3.0,
        uncertainty_terms=("counting",),
    )

    assert first["verdict"] == survey_lines.LEVEL_PARTLY_ACCEPTED
    assert first["untied_lines"] == ["L3"] and first["crossovers"] == 4
    assert first["rms_after_ln"] < first["rms_before_ln"]
    assert first["tolerance_ln"] == pytest.approx(3.0 * 0.02)
    assert first["counting_uncertainty_rms_ln"] == pytest.approx(0.015)
    assert second["verdict"] == survey_lines.LEVEL_REJECTED
    assert not [key for key in first if key.endswith("_nt")]
    assert status.loc["L3", "level_status"] == survey_lines.LEVEL_UNTIED
    assert status.loc["M1", "level_status"] == survey_lines.LEVEL_REJECTED
    assert survey_lines.campaign_level_verdict([first, second]) == survey_lines.LEVEL_REJECTED

    _status, [plain, _rejected] = survey_lines.levelling_verdicts(
        crossovers, lines, unit="ln", uncertainty_factor=3.0
    )
    assert not [key for key in plain if "counting" in key or "noise" in key or "height" in key]
    _status, [none, _other] = survey_lines.levelling_verdicts(
        crossovers.iloc[:0], lines, unit="ln", uncertainty_factor=3.0
    )
    assert none["verdict"] == survey_lines.LEVEL_NOT_LEVELLED and np.isnan(none["tolerance_ln"])
