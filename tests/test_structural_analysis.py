"""The structural analysis of a licence and its areas on synthetic structures with known answers."""

from __future__ import annotations

import math

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString, Point, box

from mining_pipeline.core.geology import orientation_statistics as stats
from mining_pipeline.core.geology import structural_analysis as sa
from mining_pipeline.core.geology.structures import MEASUREMENT_COLUMNS

EPSG = 32647
X0, Y0 = 274_000.0, 5_013_000.0


def _measurements(rows: list[tuple[str, float, float, float, float]]):
    """(type, dip direction, dip, easting, northing) as ``structures.read_measurements`` keeps
    them."""

    frame = pd.DataFrame(
        [
            {
                "type": kind, "dip_direction_deg": direction, "dip_deg": dip,
                "strike_deg": (direction - 90.0) % 360.0, "easting": x, "northing": y,
                "measurement_id": f"M{n:04d}",
            }
            for n, (kind, direction, dip, x, y) in enumerate(rows, start=1)
        ],
        columns=list(MEASUREMENT_COLUMNS),
    )  # fmt: skip
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame, geometry=[Point(x, y) for _, _, _, x, y in rows], crs=EPSG
    )


def _traces(rows: list[tuple[str, LineString]]):
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "type": [kind for kind, _ in rows],
            "source_type": [kind for kind, _ in rows],
            "source_title": "map",
            "source_file": "map.gpkg",
            "source_row": list(range(1, len(rows) + 1)),
        },
        geometry=[line for _, line in rows],
        crs=EPSG,
    )


def _folded_bedding(count: int, *, x: float) -> list:
    """Bedding on the limbs of a fold whose axis plunges 15 towards 030."""

    axis = stats.line_vectors(30.0, 15.0)[0]
    helper = np.cross(axis, [0.0, 0.0, 1.0])
    helper /= np.linalg.norm(helper)
    other = np.cross(axis, helper)
    rows = []
    for angle in np.linspace(-1.0, 1.0, count):
        pole = math.cos(angle) * other + math.sin(angle) * helper
        direction, dip = stats.plane_from_pole(pole)
        rows.append(("bedding", direction, dip, x + 10.0 * len(rows), Y0))
    return rows


def test_each_area_gets_its_own_means_fold_axis_and_roses():
    west = box(X0 - 1000, Y0 - 1000, X0 + 500, Y0 + 1000)
    measurements = _measurements(
        _folded_bedding(12, x=X0)
        + [("fault", 120.0, 80.0, X0 + 3000, Y0), ("fault", 122.0, 78.0, X0 + 3010, Y0),
           ("fault", 300.0, 85.0, X0 + 3020, Y0)]
    )  # fmt: skip
    lineament = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[LineString([(X0 - 900, Y0), (X0 + 400, Y0)])], crs=EPSG
    )
    lines = sa.line_sets(
        _traces([("fault", LineString([(X0, Y0 - 900), (X0, Y0 + 900)]))]),
        [("terrain lineament", lineament)],
    )

    result = sa.analyse(
        measurements,
        lines,
        areas=[("West", west)],
        frame=(X0 - 1000, Y0 - 1000, X0 + 4000, Y0 + 1000),
        settings=sa.AnalysisSettings(bootstrap_samples=200),
    )

    assert result.areas == ["Licence", "West"]
    folds = _rows(result.fold_axes, "fabric")
    axis = folds[("West", "bedding")]
    assert (axis["trend_deg"], axis["plunge_deg"]) == pytest.approx((30.0, 15.0), abs=1.0)
    assert axis["status"] == "fitted"
    assert ("West", "foliation") not in folds
    orientations = _rows(result.orientations, "type")
    faults = orientations[("Licence", "fault")]
    # Two planes dipping south-east and one steeply north-west are one steep set.
    assert faults["count"] == 3 and faults["mean_dip_deg"] > 75.0
    assert faults["mean_strike_deg"] % 180.0 == pytest.approx(31.0, abs=3.0)
    assert ("West", "fault") not in orientations
    # Three faults are too few to contour; twelve bedding planes are enough.
    assert ("Licence", "fault") not in result.densities
    assert ("West", "bedding") in result.densities
    roses = _rows(result.rose_summary, "set")
    assert roses[("West", "mapped fault")]["axial_mean_strike_deg"] == pytest.approx(0.0, abs=1e-6)
    assert roses[("West", "terrain lineament")]["length_km"] == pytest.approx(1.3)
    assert roses[("Licence", "measured fault")]["count"] == 3
    bins = result.roses[(result.roses.area == "West") & (result.roses.set == "terrain lineament")]
    assert bins.loc[bins.bin_from_deg == 90.0, "length_m"].item() == pytest.approx(1300.0)


def _rows(frame: pd.DataFrame, key: str) -> dict[tuple[str, str], dict]:
    return {(row["area"], row[key]): row for row in frame.to_dict("records")}


def test_two_drafts_of_one_source_cross_as_different_lines():
    """A terrain run may hold a draft per file under one source; a line of one draft crossing a
    line of the other is a crossing, which equal ids would hide."""

    def draft(line):
        return gpd.GeoDataFrame(geometry=[line], crs=EPSG)  # ty: ignore[no-matching-overload]

    lines = sa.line_sets(
        _traces([]),
        [
            ("terrain lineament", draft(LineString([(X0 - 200, Y0), (X0 + 200, Y0)]))),
            ("terrain lineament", draft(LineString([(X0, Y0 - 200), (X0, Y0 + 200)]))),
        ],
    )
    assert list(lines.line) == ["terrain lineament#1", "terrain lineament#2"]
    result = sa.analyse(
        _measurements([]), lines, areas=[], frame=(X0 - 500, Y0 - 500, X0 + 500, Y0 + 500),
        settings=sa.AnalysisSettings(bootstrap_samples=0),
    )  # fmt: skip
    assert len(result.intersections) == 1


def test_crossings_are_counted_per_square_kilometre_around_each_cell():
    grid = [
        ("fault", LineString([(X0 + 100 * i, Y0 - 500), (X0 + 100 * i, Y0 + 500)]))
        for i in range(3)
    ]
    shallow = math.radians(10.0)
    lineament = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[
            LineString([(X0 - 100, Y0), (X0 + 300, Y0)]),
            # Crosses the first fault 10 degrees off its strike: one break drawn twice.
            LineString([(X0 - 300 * math.sin(shallow), Y0 + 400 - 300 * math.cos(shallow)),
                        (X0 + 300 * math.sin(shallow), Y0 + 400 + 300 * math.cos(shallow))]),
        ],
        crs=EPSG,
    )  # fmt: skip
    lines = sa.line_sets(_traces(grid), [("magnetic edge", lineament)])
    settings = sa.AnalysisSettings(density_cell_m=50.0, density_radius_m=200.0, bootstrap_samples=0)

    result = sa.analyse(
        _measurements([]), lines, areas=[], frame=(X0 - 500, Y0 - 500, X0 + 500, Y0 + 500),
        settings=settings,
    )  # fmt: skip

    # Parallel faults never cross; the first lineament crosses each of them once, square on.
    assert len(result.intersections) == 3
    assert result.intersections.angle_deg.to_numpy() == pytest.approx([90.0] * 3)
    loose = sa.analyse(
        _measurements([]), lines, areas=[], frame=(X0 - 500, Y0 - 500, X0 + 500, Y0 + 500),
        settings=settings.model_copy(update={"crossing_minimum_angle_deg": 5.0}),
    )  # fmt: skip
    assert len(loose.intersections) == 4
    pairs = zip(result.intersections.source_a, result.intersections.source_b, strict=True)
    assert set(pairs) == {("magnetic edge", "mapped fault")}
    density = result.density
    assert density is not None
    array, transform = density["array"], density["transform"]
    column, row = ~transform * (X0 + 100.0, Y0)
    peak = array[int(row), int(column)]
    assert peak == pytest.approx(3 / (math.pi * 0.2**2), rel=1e-6)
    assert array[0, 0] == 0.0


def test_a_fault_bend_turned_clockwise_opens_under_dextral_slip():
    """A north-striking fault with a 40-degree clockwise jog in its middle: the jog is a bend
    that would open under dextral slip, the straight stretches are not bends."""

    fault = LineString(
        [(X0, Y0), (X0, Y0 + 1000), (X0 + 1000 * math.sin(math.radians(40)), Y0 + 1000 + 1000 * math.cos(math.radians(40))),
         (X0 + 1000 * math.sin(math.radians(40)), Y0 + 2766.0 + 1000)]
    )  # fmt: skip
    lines = sa.line_sets(_traces([("fault", fault)]))
    result = sa.analyse(
        _measurements([]), lines, areas=[], frame=(X0 - 100, Y0 - 100, X0 + 1000, Y0 + 4000),
        settings=sa.AnalysisSettings(piece_m=250.0, bend_threshold_deg=15.0, bootstrap_samples=0),
    )  # fmt: skip

    bends = result.bends
    assert len(bends) and bool(bends.bend.any())
    jog = bends[bends.strike_deg.round() == 40.0]
    assert jog.bend.all() and set(jog.opens_under) == {"dextral"}
    straight = bends[bends.strike_deg.round() == 0.0]
    assert set(straight.opens_under) <= {"", "sinistral"}
    assert bends.turn_per_100m_deg.abs().max() == pytest.approx(16.0, abs=0.5)


def test_few_poles_fit_no_fold_axis_and_say_so():
    measurements = _measurements(
        [("foliation", 40.0, 30.0, X0, Y0), ("foliation", 50.0, 35.0, X0, Y0)]
    )

    result = sa.analyse(
        measurements, sa.line_sets(_traces([])), areas=[], frame=(X0, Y0, X0 + 100, Y0 + 100),
        settings=sa.AnalysisSettings(),
    )  # fmt: skip

    (row,) = result.fold_axes.to_dict("records")[:1]
    assert row["fabric"] == "foliation" and "fewer than 5" in row["status"]
    assert len(result.intersections) == 0 and not len(result.bends)
    assert "0 of them are present" in result.notes[0]
