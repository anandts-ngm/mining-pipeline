"""Levelling beyond the crossovers: overlap ties between network parts, and microlevelling."""

from __future__ import annotations

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from affine import Affine
from shapely.geometry import LineString, Point

from mining_pipeline.core import survey_lines
from mining_pipeline.core.magnetics import corrections
from mining_pipeline.core.magnetics.contracts import CampaignSettings, ProcessingState

EPSG = 32649
X0, Y0 = 500_000.0, 5_500_000.0
SPACING = 100.0


def _field(x, y):
    return 0.004 * (x - X0) + 0.01 * (y - Y0) + 3.0 * np.sin((x - X0) / 200.0)


def _two_halves(*, offset=6.0, untied_stripe=0.0, late_spike=0.0):
    """A block flown in two halves end to end, each tied by its own tie and by no crossover.

    The western lines end at 1000 m and the eastern ones start 6 m further on and 12 m to the
    south, the way the two halves of Khargant 1 abut. The eastern half reads ``offset`` higher.
    With ``untied_stripe``, a fifth western line no tie crosses reads that much higher. With
    ``late_spike``, E3 starts 18 m on instead, so only two of its readings come within 25 m of
    W3, and both read ``late_spike`` higher, as beside an anomaly.
    """

    rows, lines = [], []

    def line(line_id, role, xs, ys, bias):
        biases = np.broadcast_to(np.asarray(bias, dtype=float), np.shape(xs))
        for x, y, reading_bias in zip(xs, ys, biases, strict=True):
            rows.append(
                {
                    "line_id": line_id,
                    "block_id": "MAG-B01",
                    "easting_m": x,
                    "northing_m": y,
                    "gps_altitude_m": 1030.0,
                    "sensor_noise_nt": 0.1,
                    "tmi_anomaly_nt": _field(x, y) + reading_bias,
                }
            )
        lines.append(
            {
                "line_id": line_id,
                "block_id": "MAG-B01",
                "line_role": role,
                "azimuth_deg": 90.0 if role == "production" else 0.0,
                "length_m": float(np.hypot(xs[-1] - xs[0], ys[-1] - ys[0])),
                "geometry": LineString([(xs[0], ys[0]), (xs[-1], ys[-1])]),
            }
        )

    west = np.arange(X0, X0 + 1000.0 + 1e-6, 2.0)
    east = np.arange(X0 + 1006.0, X0 + 2000.0 + 1e-6, 2.0)
    for index in range(4):
        y = Y0 + SPACING * index
        line(f"W{index}", "production", west, np.full(west.size, y), 0.0)
        if late_spike and index == 3:
            late = east[east >= X0 + 1018.0]
            spike = np.where(late <= X0 + 1020.0, late_spike, 0.0)
            line("E3", "production", late, np.full(late.size, y - 12.0), offset + spike)
        else:
            line(f"E{index}", "production", east, np.full(east.size, y - 12.0), offset)
    if untied_stripe:
        line("W4", "production", west, np.full(west.size, Y0 + 4 * SPACING), untied_stripe)
    ys = np.arange(Y0 - 50.0, Y0 + 350.0 + 1e-6, 2.0)
    line("TW", "tie", np.full(ys.size, X0 + 500.0), ys, 0.0)
    line("TE", "tie", np.full(ys.size, X0 + 1500.0), ys, offset)
    frame = pd.DataFrame(rows)
    observations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame, geometry=gpd.points_from_xy(frame.easting_m, frame.northing_m), crs=EPSG
    )
    crossings = [
        (f"{half}{index}", f"T{half}", Point(X0 + (500.0 if half == "W" else 1500.0), y))
        for half in "WE"
        for index in range(4)
        for y in [Y0 + SPACING * index - (12.0 if half == "E" else 0.0)]
    ]
    crossovers = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "crossover_id": [f"MAG-X{index:03d}" for index in range(len(crossings))],
            "line_a": [line for line, _tie, _point in crossings],
            "line_b": [tie for _line, tie, _point in crossings],
            "residual_nt": 0.0,
            "uncertainty_nt": 0.1,
            "noise_uncertainty_nt": 0.1,
            "height_separation_m": 0.0,
            "qa_only": False,
        },
        geometry=[point for _line, _tie, point in crossings],
        crs=EPSG,
    )
    return observations, gpd.GeoDataFrame(lines, crs=EPSG), crossovers  # ty: ignore[no-matching-overload]


def _seam_difference(observations):
    """The median level of the western line ends less that of the eastern starts beside them."""

    west = observations.loc[
        observations.line_id.str.match(r"W[0-3]") & observations.easting_m.ge(X0 + 990)
    ]
    east = observations.loc[
        observations.line_id.str.startswith("E") & observations.easting_m.le(X0 + 1016)
    ]
    return float(
        np.median(west.levelled_nt - _field(west.easting_m, west.northing_m))
        - np.median(east.levelled_nt - _field(east.easting_m, east.northing_m))
    )


def _overlap(observations, lines, crossovers, *, min_line_pairs=3, min_reading_pairs=5):
    return corrections.overlap_ties(
        observations,
        crossovers,
        lines,
        radius_m=25.0,
        height_tolerance_m=5.0,
        min_line_pairs=min_line_pairs,
        min_reading_pairs=min_reading_pairs,
    )


def test_two_networks_no_crossover_joins_are_tied_through_their_overlap():
    observations, lines, crossovers = _two_halves(offset=6.0)
    levelled, offsets = corrections.level_lines(observations, crossovers)
    # Each half is levelled about its own mean, so the 6 nT between them survives the crossovers.
    assert _seam_difference(levelled) == pytest.approx(-6.0, abs=0.3)

    overlap = _overlap(levelled, lines, crossovers)

    # Parts of equal size are numbered by their first line, so the eastern half comes first.
    assert overlap.parts == [["E0", "E1", "E2", "E3", "TE"], ["TW", "W0", "W1", "W2", "W3"]]
    [join] = overlap.joins
    assert join["line_pairs"] == 4 and join["pairs"] >= corrections.MIN_OVERLAP_READING_PAIRS
    assert join["sufficient"] and not join["prefers_gain"]
    assert join["offset_nt"] == pytest.approx(6.0, abs=0.3)
    assert set(overlap.ties.line_a) == {"E0", "E1", "E2", "E3"}
    # The closest readings of two abutting lines are 6 m along and 12 m across apart.
    assert overlap.ties.distance_m.between(np.hypot(6.0, 12.0), 25.0).all()

    joined, joined_offsets, overlap = corrections.join_parts(
        levelled, offsets, overlap, accepted_only=False
    )

    assert _seam_difference(joined) == pytest.approx(0.0, abs=0.3)
    # Equal parts share the shift, so the joined network keeps the survey's mean level.
    assert overlap.shifts[1] == pytest.approx(-overlap.shifts[2])
    assert overlap.shifts[1] + overlap.shifts[2] == pytest.approx(0.0, abs=1e-9)
    assert joined_offsets["E0"] - joined_offsets["W0"] == pytest.approx(-6.0, abs=0.3)
    np.testing.assert_allclose(
        joined.levelled_nt - levelled.levelled_nt,
        joined.line_level_offset_nt - levelled.line_level_offset_nt,
    )

    ties = overlap.ties
    accepted = corrections.accept_overlap_ties(
        overlap,
        vertical_gradient_nt_per_m=np.full(len(ties), -0.1),
        horizontal_gradient_nt_per_m=np.full(len(ties), 0.02),
        uncertainty_factor=3.0,
        block_tolerance_nt={"MAG-B01": 1.0},
    )

    [verdict] = accepted.joins
    assert verdict["accepted"]
    np.testing.assert_allclose(
        accepted.ties.uncertainty_nt,
        np.sqrt(
            ties.noise_uncertainty_nt**2
            + (0.1 * ties.height_separation_m) ** 2
            + (0.02 * ties.distance_m) ** 2
        ),
    )
    assert verdict["rms_after_nt"] <= verdict["tolerance_nt"]
    status, [block] = survey_lines.levelling_verdicts(
        crossovers.assign(residual_after_nt=0.0, height_uncertainty_nt=0.0),
        lines,
        unit="nt",
        uncertainty_factor=3.0,
        joins=accepted.accepted_ties(),
    )
    assert block["network_parts"] == 1 and block["verdict"] == survey_lines.LEVEL_ACCEPTED
    assert status.level_network_part.eq(1).all()


def test_an_overlap_too_thin_or_too_uncertain_leaves_each_part_its_own_level():
    observations, lines, crossovers = _two_halves(offset=6.0)
    levelled, offsets = corrections.level_lines(observations, crossovers)

    thin = _overlap(levelled, lines, crossovers, min_line_pairs=5)
    unchanged, _offsets, thin = corrections.join_parts(levelled, offsets, thin, accepted_only=False)

    assert not thin.joins[0]["sufficient"] and not thin.joins[0]["applied"]
    assert thin.shifts == {}
    pd.testing.assert_series_equal(unchanged.levelled_nt, levelled.levelled_nt)

    overlap = _overlap(levelled, lines, crossovers)
    joined, joined_offsets, overlap = corrections.join_parts(
        levelled, offsets, overlap, accepted_only=False
    )
    # The join's standard error cannot meet a block tolerance far below the overlap's own
    # uncertainty, so the join is undone and each half keeps the level it was flown at.
    judged = corrections.accept_overlap_ties(
        overlap,
        vertical_gradient_nt_per_m=np.full(len(overlap.ties), 0.1),
        horizontal_gradient_nt_per_m=np.full(len(overlap.ties), 0.02),
        uncertainty_factor=3.0,
        block_tolerance_nt={"MAG-B01": 0.01},
    )
    assert not judged.joins[0]["accepted"]
    restored, restored_offsets, judged = corrections.join_parts(
        joined, joined_offsets, judged, accepted_only=True
    )
    assert judged.shifts == {}
    np.testing.assert_allclose(restored.levelled_nt, levelled.levelled_nt, atol=1e-9)
    assert restored_offsets == pytest.approx(offsets)
    assert judged.accepted_ties().empty


def test_a_line_pair_that_touches_at_two_readings_does_not_count_as_a_tie():
    observations, lines, crossovers = _two_halves(offset=6.0, late_spike=-30.0)
    levelled, _offsets = corrections.level_lines(observations, crossovers)

    every = _overlap(levelled, lines, crossovers, min_reading_pairs=1)
    counted = _overlap(levelled, lines, crossovers)

    [loose] = every.joins
    [strict] = counted.joins
    assert loose["line_pairs"] == 4 and loose["line_pairs_set_aside"] == 0
    assert every.ties.set_index("line_a").loc["E3", "pairs"] == 2
    # Two readings beside an anomaly would make one of four ties 30 nT out.
    assert every.ties.set_index("line_a").loc["E3", "residual_nt"] == pytest.approx(-24.0, abs=0.5)
    assert strict["line_pairs"] == 3 and "E3" not in set(counted.ties.line_a)
    assert strict["line_pairs_set_aside"] == 1 and strict["pairs_set_aside"] == 2
    assert strict["pairs"] == loose["pairs"] - 2
    assert strict["offset_nt"] == pytest.approx(6.0, abs=0.3)


def _stripe_grid(*, azimuth_deg, amplitude, spacing=10.0, line_spacing=50.0):
    """A smooth field with one line-parallel stripe through the grid's centre, south row first."""

    size = 120
    axis = (np.arange(size) + 0.5) * spacing
    xx, yy = np.meshgrid(axis, axis)
    centre = axis[size // 2]
    azimuth = np.radians(azimuth_deg)
    across = (xx - centre) * np.cos(azimuth) - (yy - centre) * np.sin(azimuth)
    smooth = 40.0 * np.exp(-((xx - 300.0) ** 2 + (yy - 900.0) ** 2) / (2 * 250.0**2))
    stripe = amplitude * np.exp(-(across**2) / (2 * (0.35 * line_spacing) ** 2))
    transform = Affine(spacing, 0.0, 0.0, 0.0, -spacing, size * spacing)
    return smooth + stripe, transform, centre


def test_decorrugation_keeps_a_line_parallel_stripe_and_little_else():
    grid, _transform, centre = _stripe_grid(azimuth_deg=30.0, amplitude=8.0)
    index = int(centre // 10.0)

    along = corrections.decorrugation_noise(grid, 10.0, azimuth_deg=30.0, line_spacing_m=50.0)
    across = corrections.decorrugation_noise(grid, 10.0, azimuth_deg=120.0, line_spacing_m=50.0)
    plain = corrections.decorrugation_noise(
        _stripe_grid(azimuth_deg=30.0, amplitude=0.0)[0],
        10.0,
        azimuth_deg=30.0,
        line_spacing_m=50.0,
    )

    assert along[index, index] == pytest.approx(8.0 * 0.6, rel=0.25)
    assert abs(across[index, index]) < 1.0
    # The smooth field alone leaves next to nothing to remove.
    assert np.percentile(np.abs(plain), 95) < 0.5
    blank = grid.copy()
    blank[:5, :] = np.nan
    assert np.isnan(
        corrections.decorrugation_noise(blank, 10.0, azimuth_deg=30.0, line_spacing_m=50.0)[:5]
    ).all()


def test_microlevelling_accumulates_over_passes_within_its_limit_on_the_lines_named():
    observations, _lines, _crossovers = _two_halves(offset=0.0, untied_stripe=5.0)
    observations["levelled_nt"] = observations["tmi_anomaly_nt"]
    noise = np.full((50, 220), 12.0)
    transform = Affine(10.0, 0.0, X0 - 50.0, 0.0, -10.0, Y0 + 450.0)

    once, first = corrections.microlevel_pass(
        observations, noise, transform, line_ids=["W4"], limit_nt=20.0, min_change_nt=0.1
    )
    twice, second = corrections.microlevel_pass(
        once, noise, transform, line_ids=["W4"], limit_nt=20.0, min_change_nt=0.1
    )
    held, third = corrections.microlevel_pass(
        twice, noise, transform, line_ids=["W4"], limit_nt=20.0, min_change_nt=0.1
    )

    # 12 nT, then the 8 nT the limit leaves, then nothing: the line has converged.
    assert first == {"W4": pytest.approx(12.0)} and second == {"W4": pytest.approx(8.0)}
    assert third == {}
    others = ~held.line_id.eq("W4")
    pd.testing.assert_series_equal(held.levelled_nt[others], observations.levelled_nt[others])
    assert (held.microlevel_nt[others] == 0.0).all()
    np.testing.assert_allclose(held.levelled_nt[~others], observations.levelled_nt[~others] - 20.0)
    [record] = corrections.microlevel_summary(held, ["W4"], limit_nt=20.0)
    assert record["line_id"] == "W4" and record["microlevel_nt"] == pytest.approx(20.0)
    assert record["microlevel_limited_fraction"] == pytest.approx(1.0)


def test_campaign_joins_halves_microlevels_the_untied_line_and_reports_both():
    from mining_pipeline.engine.workflows.magnetics import (
        _accept_levelling,
        _join_network_parts,
        _refine_levelling,
    )

    observations, lines, crossovers = _two_halves(offset=6.0, untied_stripe=5.0)
    levelled, offsets = corrections.level_lines(observations, crossovers)
    settings = CampaignSettings(target_epsg=EPSG)
    joined, offsets, overlap = _join_network_parts(levelled, crossovers, offsets, lines, settings)
    assert overlap is not None and overlap.joins[0]["applied"]

    spacing = settings.grid_spacing_m
    transform = Affine(spacing, 0.0, X0 - 100.0, 0.0, -spacing, Y0 + 900.0)
    rows, columns = 110, 230
    eastings = transform.c + (np.arange(columns) + 0.5) * spacing
    northings = transform.f - rows * spacing + (np.arange(rows) + 0.5) * spacing
    xx, yy = np.meshgrid(eastings, northings)
    profile = np.exp(-((yy - (Y0 + 4 * SPACING)) ** 2) / (2 * 35.0**2)) * (xx <= X0 + 1000)
    regrids = []

    def grid(readings):
        """A stand-in gridder: W4's remaining offset as a stripe 0.8 of it at the line."""

        regrids.append(readings)
        own = readings.loc[readings.line_id.eq("W4")]
        left = float(np.median(own.levelled_nt - _field(own.easting_m, own.northing_m)))
        grids = {
            "residual_tmi": _field(xx, yy) + 0.8 * left * profile,
            "first_vertical_derivative": np.full((rows, columns), 0.1),
            "horizontal_gradient": np.full((rows, columns), 0.02),
        }
        return grids, transform, [], {}, None

    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["MAG-B01"], "line_spacing_m": [SPACING]},
        geometry=[lines.union_all().buffer(70.0)],
        crs=EPSG,
    )

    refined, offsets, overlap, gridded, microlevelled, metrics = _refine_levelling(
        joined,
        crossovers,
        offsets,
        overlap,
        lines,
        coverage,
        gridded=grid(joined),
        settings=settings,
        regrid=grid,
    )

    assert overlap.joins[0]["accepted"]
    [record] = microlevelled
    assert record["line_id"] == "W4" and record["scope"] == "untied"
    # Each pass finds part of what is left, so the passes shrink and the total approaches 5 nT.
    assert record["microlevel_passes"] == 3 and len(regrids) == 4
    steps = record["microlevel_pass_nt"]
    assert steps[0] > steps[1] > steps[2] > 0
    assert record["microlevel_nt"] == pytest.approx(sum(steps), abs=0.05)
    assert 3.5 < record["microlevel_nt"] < 5.0
    assert abs(record["microlevel_remaining_nt"]) < steps[2]
    tied = ~refined.line_id.eq("W4")
    np.testing.assert_array_equal(refined.levelled_nt[tied], joined.levelled_nt[tied])
    np.testing.assert_allclose(
        refined.levelled_nt[~tied], joined.levelled_nt[~tied] - refined.microlevel_nt[~tied]
    )
    # Under the untouched readings the grid moves only where W4's stripe reached: the end of
    # the western tie 50 m from it.
    assert metrics["regrid_change_untouched_median_nt"] < 0.01
    assert 0.0 < metrics["regrid_change_untouched_max_nt"] < 0.8 * record["microlevel_nt"]

    state = ProcessingState()
    _crossovers, lines, coverage, notes = _accept_levelling(
        state,
        crossovers,
        offsets,
        lines,
        coverage,
        vertical_gradient=gridded[0]["first_vertical_derivative"],
        transform=transform,
        settings=settings,
        reason="",
        overlap=overlap,
        microlevelled=microlevelled,
    )

    by_line = lines.set_index("line_id")
    assert by_line.loc["E0", "level_part_offset_nt"] == pytest.approx(
        -by_line.loc["W0", "level_part_offset_nt"]
    )
    assert by_line.loc["W4", "microlevelled"] and not by_line.loc["W0", "microlevelled"]
    assert by_line.loc["W4", "microlevel_nt"] == pytest.approx(record["microlevel_nt"])
    assert by_line.loc["W4", "microlevel_passes"] == 3
    assert by_line.loc["W4", "microlevel_pass_nt"].count(",") == 2
    assert by_line.loc["W4", "microlevel_scope"] == "untied"
    assert np.isnan(by_line.loc["W0", "microlevel_nt"])
    assert by_line.loc["W4", "level_status"] == survey_lines.LEVEL_UNTIED
    assert coverage.level_network_parts.tolist() == [1]
    assert coverage.level_overlap_joins.iloc[0].startswith(
        "the parts tied by TE and by TW are joined through their overlap"
    )
    assert coverage.level_microlevelled_lines.iloc[0].startswith("W4 +")
    assert not coverage.level_microlevelled_all_lines.iloc[0]
    assert state.metrics["level_overlap_joined"] == 1
    assert state.metrics["level_microlevelled_lines"] == "W4"
    assert state.metrics["microlevel_scope"] == "untied lines"
    assert state.metrics["microlevel_passes"] == 3
    assert "microlevel_warning" not in state.metrics
    assert state.metrics["level_verdict"] == survey_lines.LEVEL_PARTLY_ACCEPTED
    assert state.checks["tie_line_leveling_passed"]
    assert "joined through their overlap" in notes["MAG-B01"]
    assert "microlevelled in up to 3 pass(es)" in notes["MAG-B01"]
    assert "nT from W4" in notes["MAG-B01"]
    assert "microlevelled: W4" in notes[""]


def _gridded_survey(offset=8.0, spacing=50.0, count=9):
    """Nine 50 m-spaced lines over a smooth anomaly; L4 alone reads ``offset`` higher."""

    xs = np.arange(X0, X0 + 900.0, 6.0)
    rows, lines = [], []
    for index in range(count):
        y = Y0 + index * spacing
        rows.extend(
            {
                "line_id": f"L{index}",
                "block_id": "MAG-B01",
                "easting_m": x,
                "northing_m": y,
                "gps_altitude_m": 1030.0,
                "levelled_nt": 50.0 * np.exp(-((x - X0 - 400.0) ** 2 + (y - Y0 - 150.0) ** 2) / 2e4)
                + _field(x, y)
                + (offset if index == 4 else 0.0),
                "igrf_inclination_deg": 20.0,
                "igrf_declination_deg": 0.0,
            }
            for x in xs
        )
        lines.append(
            {
                "line_id": f"L{index}",
                "block_id": "MAG-B01",
                "line_role": "production",
                "azimuth_deg": 90.0,
                "length_m": float(xs[-1] - xs[0]),
                "geometry": LineString([(X0, y), (xs[-1], y)]),
            }
        )
    frame = pd.DataFrame(rows)
    observations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame, geometry=gpd.points_from_xy(frame.easting_m, frame.northing_m), crs=EPSG
    )
    lines = gpd.GeoDataFrame(lines, crs=EPSG)  # ty: ignore[no-matching-overload]
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["MAG-B01"], "line_spacing_m": [spacing], "buffer_m": [35.0]},
        geometry=[lines.union_all().buffer(35.0)],
        crs=EPSG,
    )
    return observations, lines, coverage


def test_iterated_microlevelling_of_a_gridded_survey_approaches_the_true_offset():
    """Through the equivalent-source gridder, passes remove nearly all of an 8 nT offset.

    A single line's offset reaches the grid as a stripe about as wide as two line spacings, and
    the across-line high-pass keeps only its narrow part, so one pass removes about half of
    the offset. Each further pass finds part of what is left; what is removed comes off that
    line alone.
    """

    from mining_pipeline.core.magnetics.interpretation import build_interpretation_grids
    from mining_pipeline.engine.workflows.magnetics import _microlevel

    offset = 8.0
    observations, lines, coverage = _gridded_survey(offset)
    blocks = [{"block_id": "MAG-B01", "untied_lines": ["L4"], "verdict": "partly_accepted"}]

    def run(passes):
        settings = CampaignSettings(
            target_epsg=EPSG, lolo_max_lines=3, microlevel_max_passes=passes
        )

        def grid(readings):
            return build_interpretation_grids(
                readings, lines, coverage, settings, induced_magnetization_supported=False
            )

        return _microlevel(
            observations.assign(microlevel_nt=0.0),
            lines,
            coverage,
            blocks,
            grid(observations),
            settings=settings,
            regrid=grid,
        )

    single, _gridded, [once] = run(1)
    iterated, _gridded, [record] = run(3)

    assert 0.35 * offset < once["microlevel_nt"] < 0.7 * offset
    assert record["microlevel_passes"] == 3
    steps = record["microlevel_pass_nt"]
    assert steps[0] == pytest.approx(once["microlevel_nt"], rel=1e-6)
    assert steps[0] > steps[1] > steps[2] > 0
    assert record["microlevel_nt"] > 0.85 * offset
    assert abs(record["microlevel_remaining_nt"]) < abs(once["microlevel_remaining_nt"])
    others = ~iterated.line_id.eq("L4")
    np.testing.assert_array_equal(iterated.levelled_nt[others], observations.levelled_nt[others])


def test_microlevelling_every_line_is_opt_in_and_flagged():
    from mining_pipeline.engine.workflows.magnetics import _accept_levelling, _microlevel

    observations, lines, coverage = _gridded_survey()
    observations = observations.assign(microlevel_nt=0.0)
    blocks = [{"block_id": "MAG-B01", "untied_lines": [], "verdict": "accepted"}]
    grids = {
        "residual_tmi": np.zeros((60, 100)),
        "first_vertical_derivative": np.zeros((60, 100)),
    }
    transform = Affine(10.0, 0.0, X0 - 50.0, 0.0, -10.0, Y0 + 550.0)
    grids["residual_tmi"][23:27, :] = 3.0
    gridded = (grids, transform, [], {}, None)

    def grid(readings):
        return ({**grids, "residual_tmi": np.zeros((60, 100))}, *gridded[1:])

    default = CampaignSettings(target_epsg=EPSG)
    _same, _gridded, none = _microlevel(
        observations, lines, coverage, blocks, gridded, settings=default, regrid=grid
    )
    assert none == []

    everything = CampaignSettings(target_epsg=EPSG, microlevel_all_lines=True)
    result, _gridded, records = _microlevel(
        observations, lines, coverage, blocks, gridded, settings=everything, regrid=grid
    )

    assert records and {record["scope"] for record in records} == {"all"}
    assert "L4" in {record["line_id"] for record in records}
    state = ProcessingState()
    _crossovers, lines, coverage, notes = _accept_levelling(
        state,
        pd.DataFrame(columns=["line_a", "line_b"]),
        {},
        lines,
        coverage,
        vertical_gradient=grids["first_vertical_derivative"],
        transform=transform,
        settings=everything,
        reason="",
        microlevelled=records,
    )

    assert state.metrics["microlevel_scope"] == "all lines (opt-in)"
    assert "geology parallel" in str(state.metrics["microlevel_warning"])
    assert any("geology parallel" in gap for gap in state.gaps)
    assert "geology parallel" in notes["MAG-B01"] and "geology parallel" in notes[""]
    assert coverage.level_microlevelled_all_lines.tolist() == [True]
    assert lines.set_index("line_id").loc["L4", "microlevel_scope"] == "all"

    from mining_pipeline.products.magnetics import microlevel_tags

    tags = microlevel_tags(state.metrics)
    assert tags["microlevelling"] == "all lines (opt-in)"
    assert "geology parallel" in tags["microlevel_warning"]
    assert microlevel_tags({}) == {"microlevelling": "none", "microlevelled_lines": ""}


def test_a_join_not_accepted_is_reported_with_its_reason_and_the_settings_are_checked():
    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
    from mining_pipeline.engine.workflows.magnetics import _overlap_clause

    join = {
        "ties_a": ["TW"],
        "ties_b": ["TE"],
        "offset_nt": -3.5,
        "standard_error_nt": 2.0,
        "line_pairs": 4,
        "pairs": 40,
        "sufficient": True,
        "accepted": False,
        "rms_after_nt": 1.0,
        "tolerance_nt": 3.0,
        "block_tolerance_nt": 0.5,
    }

    assert _overlap_clause(join) == (
        "the parts tied by TW and by TE overlap but are not joined (standard error beyond the "
        "0.50 nT levelling tolerance): the first reads 3.50 ± 2.00 nT lower on 4 line pairs "
        "(40 reading pairs)"
    )
    assert "too few line or reading pairs" in _overlap_clause({**join, "sufficient": False})
    for setting in (
        {"overlap_tie_radius_m": 0.0},
        {"overlap_tie_min_line_pairs": 0},
        {"microlevel_limit_nt": float("nan")},
        {"microlevel_untied_lines": "yes"},
    ):
        with pytest.raises(MagneticCampaignError):
            CampaignSettings(target_epsg=EPSG, **setting)  # ty: ignore[invalid-argument-type]
