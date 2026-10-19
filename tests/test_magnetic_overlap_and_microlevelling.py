"""Levelling beyond the crossovers: overlap ties between network parts, and microlevelling."""

from __future__ import annotations

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from affine import Affine
from shapely.geometry import LineString, Point

from mining_pipeline.core.magnetics import corrections
from mining_pipeline.core.magnetics.anomalies import grid_values_at
from mining_pipeline.core.magnetics.contracts import CampaignSettings, ProcessingState

EPSG = 32649
X0, Y0 = 500_000.0, 5_500_000.0
SPACING = 100.0


def _field(x, y):
    return 0.004 * (x - X0) + 0.01 * (y - Y0) + 3.0 * np.sin((x - X0) / 200.0)


def _two_halves(*, offset=6.0, untied_stripe=0.0):
    """A block flown in two halves end to end, each tied by its own tie and by no crossover.

    The western lines end at 1000 m and the eastern ones start 6 m further on and 12 m to the
    south, the way the two halves of Khargant 1 abut. The eastern half reads ``offset`` higher.
    With ``untied_stripe``, a fifth western line no tie crosses reads that much higher.
    """

    rows, lines = [], []

    def line(line_id, role, xs, ys, bias):
        for x, y in zip(xs, ys, strict=True):
            rows.append(
                {
                    "line_id": line_id,
                    "block_id": "MAG-B01",
                    "easting_m": x,
                    "northing_m": y,
                    "gps_altitude_m": 1030.0,
                    "sensor_noise_nt": 0.1,
                    "tmi_anomaly_nt": _field(x, y) + bias,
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


def _overlap(observations, lines, crossovers, *, min_line_pairs=3):
    return corrections.overlap_ties(
        observations,
        crossovers,
        lines,
        radius_m=25.0,
        height_tolerance_m=5.0,
        min_line_pairs=min_line_pairs,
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
    status, [block] = corrections.levelling_verdicts(
        crossovers.assign(residual_after_nt=0.0, height_uncertainty_nt=0.0),
        lines,
        uncertainty_factor=3.0,
        joins=accepted.accepted_ties(),
    )
    assert block["network_parts"] == 1 and block["verdict"] == corrections.LEVEL_ACCEPTED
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


def test_microlevelling_corrects_only_the_lines_named_and_within_its_limit():
    observations, _lines, _crossovers = _two_halves(offset=0.0, untied_stripe=5.0)
    observations["levelled_nt"] = observations["tmi_anomaly_nt"]
    noise = np.full((50, 220), 30.0)
    transform = Affine(10.0, 0.0, X0 - 50.0, 0.0, -10.0, Y0 + 450.0)

    result, [record] = corrections.microlevel_lines(
        observations, noise, transform, line_ids=["W4"], limit_nt=20.0
    )

    others = ~result.line_id.eq("W4")
    pd.testing.assert_series_equal(result.levelled_nt[others], observations.levelled_nt[others])
    assert (result.microlevel_nt[others] == 0.0).all()
    np.testing.assert_allclose(result.microlevel_nt[~others], 20.0)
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
    stripe = (
        5.0 * 0.8 * np.exp(-((yy - (Y0 + 4 * SPACING)) ** 2) / (2 * 35.0**2)) * (xx <= X0 + 1000)
    )
    grids = {
        "residual_tmi": _field(xx, yy) + stripe,
        "first_vertical_derivative": np.full((rows, columns), 0.1),
        "horizontal_gradient": np.full((rows, columns), 0.02),
    }
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["MAG-B01"], "line_spacing_m": [SPACING]},
        geometry=[lines.union_all().buffer(70.0)],
        crs=EPSG,
    )

    refined, offsets, overlap, microlevelled, regrid = _refine_levelling(
        joined,
        crossovers,
        offsets,
        overlap,
        lines,
        coverage,
        grids=grids,
        transform=transform,
        settings=settings,
    )

    assert regrid and overlap.joins[0]["accepted"]
    [record] = microlevelled
    assert record["line_id"] == "W4" and record["block_id"] == "MAG-B01"
    assert 1.0 < record["microlevel_nt"] < 5.0
    tied = ~refined.line_id.eq("W4")
    np.testing.assert_array_equal(refined.levelled_nt[tied], joined.levelled_nt[tied])
    np.testing.assert_allclose(
        refined.levelled_nt[~tied], joined.levelled_nt[~tied] - refined.microlevel_nt[~tied]
    )

    state = ProcessingState()
    _crossovers, lines, coverage, notes = _accept_levelling(
        state,
        crossovers,
        offsets,
        lines,
        coverage,
        vertical_gradient=grids["first_vertical_derivative"],
        transform=transform,
        settings=settings,
        comparable=True,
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
    assert np.isnan(by_line.loc["W0", "microlevel_nt"])
    assert by_line.loc["W4", "level_status"] == corrections.LEVEL_UNTIED
    assert coverage.level_network_parts.tolist() == [1]
    assert coverage.level_overlap_joins.iloc[0].startswith(
        "the parts tied by TE and by TW are joined through their overlap"
    )
    assert coverage.level_microlevelled_lines.iloc[0].startswith("W4 +")
    assert state.metrics["level_overlap_joined"] == 1
    assert state.metrics["level_microlevelled_lines"] == "W4"
    assert state.metrics["level_verdict"] == corrections.LEVEL_PARTLY_ACCEPTED
    assert state.checks["tie_line_leveling_passed"]
    assert "joined through their overlap" in notes["MAG-B01"]
    assert "are microlevelled" in notes["MAG-B01"] and "nT from W4" in notes["MAG-B01"]
    assert "microlevelled: W4" in notes[""]


def test_microlevelling_a_gridded_survey_reduces_an_untied_lines_stripe():
    """Through the equivalent-source gridder: one pass removes much of an 8 nT line offset.

    A single line's offset reaches the grid as a stripe about as wide as the line spacing,
    and the across-line high-pass keeps only part of it, so one pass removes part of the
    offset rather than all of it; what is removed comes off that line alone.
    """

    from mining_pipeline.core.magnetics.interpretation import build_interpretation_grids

    spacing, count, offset = 50.0, 9, 8.0
    xs = np.arange(X0, X0 + 900.0, 6.0)
    rows, lines = [], []
    for index in range(count):
        y = Y0 + index * spacing
        bias = offset if index == 4 else 0.0
        rows.extend(
            {
                "line_id": f"L{index}",
                "block_id": "MAG-B01",
                "easting_m": x,
                "northing_m": y,
                "gps_altitude_m": 1030.0,
                "levelled_nt": 50.0 * np.exp(-((x - X0 - 400.0) ** 2 + (y - Y0 - 150.0) ** 2) / 2e4)
                + _field(x, y)
                + bias,
                "igrf_inclination_deg": 20.0,
                "igrf_declination_deg": 0.0,
            }
            for x in xs
        )
        lines.append(
            {
                "line_id": f"L{index}",
                "block_id": "MAG-B01",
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
    settings = CampaignSettings(target_epsg=EPSG, lolo_max_lines=3)

    def stripe(readings):
        grids, transform, *_ = build_interpretation_grids(
            readings, lines, coverage, settings, induced_magnetization_supported=False
        )
        noise = corrections.decorrugation_noise(
            grids["residual_tmi"], settings.grid_spacing_m, azimuth_deg=90.0, line_spacing_m=spacing
        )
        return noise, transform

    noise, transform = stripe(observations)
    microlevelled, [record] = corrections.microlevel_lines(
        observations, noise, transform, line_ids=["L4"], limit_nt=settings.microlevel_limit_nt
    )
    after, _transform = stripe(microlevelled)

    assert 0.35 * offset < record["microlevel_nt"] < offset
    others = ~microlevelled.line_id.eq("L4")
    np.testing.assert_array_equal(
        microlevelled.levelled_nt[others], observations.levelled_nt[others]
    )

    def on_line(grid, line_id):
        own = observations.loc[observations.line_id.eq(line_id)]
        return float(np.median(grid_values_at(grid, transform, own.easting_m, own.northing_m)))

    assert abs(on_line(after, "L4")) < 0.6 * abs(on_line(noise, "L4"))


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
