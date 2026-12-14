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
    assert axis["status"] == "determined" and axis["determined"]
    # The licence's bedding is all West's, which girdles about its own axis: one domain.
    assert folds[("Licence", "bedding")]["determined"]
    assert ("West", "foliation") not in folds
    orientations = _rows(result.orientations, "type")
    faults = orientations[("Licence", "fault")]
    # Two planes dipping south-east and one steeply north-west are one steep set, but three
    # poles are too few to tell a cluster from a girdle: no mean, the principal axis instead.
    assert faults["form"] == "too few" and math.isnan(faults["mean_dip_deg"])
    assert faults["count"] == 3 and faults["e1_plunge_deg"] < 15.0
    assert (faults["e1_trend_deg"] + 90.0) % 180.0 == pytest.approx(31.0, abs=3.0)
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


def test_a_girdle_has_no_mean_but_its_eigenvectors_and_a_cluster_its_fisher_mean():
    """Nudengiin Khar's joints lie on a girdle (K 0.41): their Fisher mean, 093/71, sits between
    the girdle's arms on no joint. A girdle keeps its eigenvectors, the third its pole; uniform
    poles and two poles are named so and given no mean either."""

    rng = np.random.default_rng(3)
    uniform = rng.normal(size=(40, 3))
    uniform /= np.linalg.norm(uniform, axis=1)[:, None]
    scattered = [stats.plane_from_pole(v) for v in uniform]
    measurements = _measurements(
        _folded_bedding(12, x=X0)
        + [("joint", d, dip, X0, Y0) for d, dip in scattered]
        + [("vein", 40.0 + i, 60.0 + i % 3, X0, Y0) for i in range(6)]
        + [("dyke", 10.0, 80.0, X0, Y0), ("dyke", 12.0, 82.0, X0, Y0), ("dyke", 9.0, 81.0, X0, Y0)]
    )  # fmt: skip

    result = sa.analyse(
        measurements, sa.line_sets(_traces([])), areas=[], frame=(X0, Y0, X0 + 100, Y0 + 100),
        settings=sa.AnalysisSettings(bootstrap_samples=50),
    )  # fmt: skip

    rows = {row["type"]: row for row in result.orientations.to_dict("records")}
    girdle = rows["bedding"]
    assert girdle["form"] == "girdle" and girdle["bingham_p"] < 0.05
    assert math.isnan(girdle["mean_dip_deg"]) and math.isnan(girdle["k"])
    axis = stats.line_vectors(girdle["e3_trend_deg"], girdle["e3_plunge_deg"])[0]
    assert abs(float(axis @ stats.line_vectors(30.0, 15.0)[0])) > math.cos(math.radians(2.0))
    assert rows["joint"]["form"] == "uniform" and math.isnan(rows["joint"]["mean_dip_deg"])
    assert rows["vein"]["form"] == "cluster"
    assert rows["vein"]["mean_dip_direction_deg"] == pytest.approx(42.5, abs=1.0)
    assert rows["dyke"]["form"] == "too few" and math.isnan(rows["dyke"]["k"])
    assert set(result.orientations.columns) == set(sa.ORIENTATION_COLUMNS)


def _cluster(trend: float, plunge: float, count: int, rng, spread_deg: float = 5.0):
    centre = stats.line_vectors(trend, plunge)[0]
    vectors = centre + rng.normal(0.0, math.radians(spread_deg), (count, 3))
    return [stats.plane_from_pole(v / np.linalg.norm(v)) for v in vectors]


def test_joints_of_two_sets_are_separated_and_one_set_is_left_whole():
    rng = np.random.default_rng(0)
    two = _cluster(90.0, 5.0, 14, rng) + _cluster(0.0, 10.0, 10, rng)
    one = _cluster(45.0, 20.0, 24, rng)
    measurements = _measurements(
        [("joint", d, dip, X0, Y0) for d, dip in two]
        + [("vein", d, dip, X0, Y0) for d, dip in one]
        + [("fault", d, dip, X0, Y0) for d, dip in two[:12]]
    )  # fmt: skip

    result = sa.analyse(
        measurements, sa.line_sets(_traces([])), areas=[], frame=(X0, Y0, X0 + 100, Y0 + 100),
        settings=sa.AnalysisSettings(bootstrap_samples=0),
    )  # fmt: skip

    counts = result.orientations.set_index("type")["sets"].to_dict()
    # Twelve faults are fewer than the 20 poles sets are sought in.
    assert counts == {"fault": 0, "joint": 2, "vein": 0}
    joints = result.sets[result.sets["type"] == "joint"].set_index("set")
    assert list(joints["count"]) == [14, 10] and (joints["silhouette"] >= 0.5).all()
    first = stats.line_vectors(joints.loc[1, "pole_trend_deg"], joints.loc[1, "pole_plunge_deg"])
    assert abs(float(first[0] @ stats.line_vectors(90.0, 5.0)[0])) > math.cos(math.radians(5))


def test_the_licence_axis_is_undetermined_where_an_area_does_not_girdle_on_its_own():
    """Nudengiin Khar: the licence's 19 bedding poles girdle about 328/40, but Nogoon Tolgoi's
    eight cluster (K 1.84) and no other area holds five, so the girdle joins differently dipping
    beds of separate areas; it is not shown to be one fold."""

    west = box(X0 - 1000, Y0 - 1000, X0 + 500, Y0 + 1000)
    east = box(X0 + 2000, Y0 - 1000, X0 + 4000, Y0 + 1000)
    rng = np.random.default_rng(1)
    # East's beds all dip one way: their poles cluster at one point of West's girdle, so the
    # licence's poles together still girdle about West's axis.
    (_, direction, dip, _, _) = _folded_bedding(1, x=X0)[0]
    east_beds = _cluster((direction + 180.0) % 360.0, 90.0 - dip, 6, rng, spread_deg=3.0)
    measurements = _measurements(
        _folded_bedding(12, x=X0) + [("bedding", d, b, X0 + 3000, Y0) for d, b in east_beds]
    )  # fmt: skip
    settings = sa.AnalysisSettings(bootstrap_samples=200)
    frame = (X0 - 1000, Y0 - 1000, X0 + 4000, Y0 + 1000)

    result = sa.analyse(
        measurements, sa.line_sets(_traces([])), areas=[("West", west), ("East", east)],
        frame=frame, settings=settings,
    )  # fmt: skip

    folds = _rows(result.fold_axes, "fabric")
    assert folds[("West", "bedding")]["determined"]
    assert not folds[("East", "bedding")]["determined"]
    assert folds[("East", "bedding")]["status"].startswith("undetermined: the poles cluster")
    licence = folds[("Licence", "bedding")]
    assert not licence["determined"] and "the bedding of East gives no axis" in licence["status"]
    # Without areas the licence is one domain, its own test the only one.
    alone = sa.analyse(
        measurements[measurements["easting"] < X0 + 1000], sa.line_sets(_traces([])), areas=[],
        frame=frame, settings=settings,
    )  # fmt: skip
    assert _rows(alone.fold_axes, "fabric")[("Licence", "bedding")]["determined"]
    # Areas declared but none holding five poles: nothing shows the girdle is one fold.
    few = sa.analyse(
        measurements, sa.line_sets(_traces([])), areas=[("Elsewhere", box(0, 0, 1, 1))],
        frame=frame, settings=settings,
    )  # fmt: skip
    assert (
        "no area holds the 5 poles"
        in _rows(few.fold_axes, "fabric")[("Licence", "bedding")]["status"]
    )


def test_a_fold_axis_with_a_wide_cone_is_undetermined():
    """Poles spread evenly in every direction (a cube's faces and corners) girdle about no axis:
    the resampled axes scatter over a cone wider than 45 degrees, which holds axes at right
    angles to each other."""

    corners = [(x, y, 1.0) for x in (-1.0, 1.0) for y in (-1.0, 1.0)]
    poles = np.array([(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), *corners])
    poles /= np.linalg.norm(poles, axis=1)[:, None]
    axis = stats.fold_axis(poles, samples=300, confidence=0.95, seed=0)
    assert axis.cone > 45.0
    # These poles are exactly isotropic, which the doubt names before the cone (STR-03).
    assert stats.fold_axis_doubt(axis).startswith("the poles fit every axis equally")
    assert stats.fold_axis_doubt(axis, cone_limit_deg=45.0) != ""
    # Flattened a little, they girdle weakly about the vertical, and the cone is what doubts it.
    near = poles * np.array([1.0, 1.0, 0.9])
    near /= np.linalg.norm(near, axis=1)[:, None]
    axis = stats.fold_axis(near, samples=300, confidence=0.95, seed=0)
    assert axis.cone > 45.0
    assert stats.fold_axis_doubt(axis).startswith(f"its cone of {axis.cone:.0f} degrees")


def test_bingham_tells_uniform_axes_from_a_cluster():
    rng = np.random.default_rng(4)
    uniform = rng.normal(size=(200, 3))
    uniform /= np.linalg.norm(uniform, axis=1)[:, None]
    assert stats.bingham_uniformity(uniform)[1] > 0.05
    clustered = stats.line_vectors(40.0 + rng.normal(0, 5, 20), 30.0 + rng.normal(0, 5, 20))
    statistic, chance = stats.bingham_uniformity(clustered)
    assert chance < 1e-6 and statistic > 30.0


def test_the_segments_of_one_draft_never_cross_each_other_but_accepted_lineaments_do():
    """Nudengiin Khar's crossing density was 5,849 crossings of the terrain draft's own segments
    and 6,545 of the draft with magnetic edges, against 141 of mapped faults with the draft: the
    picture was of the draft. A draft's segments, from one pass of edge detection, are not
    counted crossing each other; lineaments a geologist accepted are; each pair of sets has its
    count, share and peak density."""

    def frame_of(*lines):
        return gpd.GeoDataFrame(geometry=list(lines), crs=EPSG)  # ty: ignore[no-matching-overload]

    across = LineString([(X0 - 200, Y0), (X0 + 200, Y0)])
    along = LineString([(X0, Y0 - 200), (X0, Y0 + 200)])
    lines = sa.line_sets(
        _traces([("fault", LineString([(X0 + 100, Y0 - 300), (X0 + 100, Y0 + 300)]))]),
        [
            ("terrain lineament", frame_of(across)),
            ("terrain lineament", frame_of(along)),
            ("accepted lineament", frame_of(across, along)),
        ],
    )
    sources = ("mapped fault", "terrain lineament", "accepted lineament")
    result = sa.analyse(
        _measurements([]), lines, areas=[], frame=(X0 - 500, Y0 - 500, X0 + 500, Y0 + 500),
        settings=sa.AnalysisSettings(bootstrap_samples=0, density_sources=sources),
    )  # fmt: skip

    pairs = result.crossing_pairs.set_index(["source_a", "source_b"])
    assert ("terrain lineament", "terrain lineament") not in pairs.index
    assert pairs.loc[("accepted lineament", "accepted lineament"), "crossings"] == 1
    assert pairs.loc[("mapped fault", "terrain lineament"), "draft"]
    assert not pairs.loc[("accepted lineament", "mapped fault"), "draft"]
    assert pairs["crossings"].sum() == len(result.intersections)
    assert pairs["share"].sum() == pytest.approx(1.0)
    assert (pairs["peak_per_km2"] > 0).all()
    # By default only reviewed lineaments are counted.
    assert sa.AnalysisSettings().density_sources == (
        "mapped fault", "accepted lineament", "magnetic edge"
    )  # fmt: skip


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


def test_a_horizontal_axis_plunges_zero_not_minus_zero():
    """Nudengiin Khar's single undifferentiated pole read "052/-0" on the summary: a horizontal
    axis has a plunge of exactly zero, unsigned."""

    for vector in ((1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, -1.0, -0.0)):
        trend, plunge = stats.line_from_vector(vector)
        assert plunge == 0.0 and math.copysign(1.0, plunge) == 1.0 and f"{plunge:.0f}" == "0"
        assert 0.0 <= trend < 180.0


def test_a_crossing_names_each_line_with_its_own_source():
    """STR-02: the two sources of a crossing were sorted by name and the two lines were not, so
    a magnetic edge crossing a terrain line listed the terrain line as the magnetic edge's."""

    def frame_of(*lines):
        return gpd.GeoDataFrame(geometry=list(lines), crs=EPSG)  # ty: ignore[no-matching-overload]

    terrain = LineString([(X0, Y0), (X0 + 10, Y0)])
    edge = LineString([(X0 + 5, Y0 - 5), (X0 + 5, Y0 + 5)])
    sources = ("terrain lineament", "magnetic edge")
    rows = []
    for order in ((0, 1), (1, 0)):
        sets = [(sources[0], frame_of(terrain)), (sources[1], frame_of(edge))]
        lines = sa.line_sets(_traces([]), [sets[k] for k in order], crs=EPSG)
        crossings = sa._crossings(lines, sources, 30.0)
        assert len(crossings) == 1
        row = crossings.iloc[0]
        owner = dict(zip(lines["line"], lines["source"], strict=True))
        assert owner[row["line_a"]] == row["source_a"]
        assert owner[row["line_b"]] == row["source_b"]
        rows.append((row["source_a"], row["line_a"], row["source_b"], row["line_b"]))
        assert (row.geometry.x, row.geometry.y) == (X0 + 5, Y0)
    assert rows[0] == rows[1]


def test_lines_of_one_title_in_two_files_keep_distinct_ids():
    """STR-02: a declared title may glob several files, whose row numbers repeat; the line id
    names the file, so two files' first lines are two lines and their crossing is counted."""

    traces = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "type": ["fault", "fault"],
            "source_type": ["fault", "fault"],
            "source_title": ["map", "map"],
            "source_file": ["west.gpkg", "east.gpkg"],
            "source_row": [1, 1],
        },
        geometry=[
            LineString([(X0 - 100, Y0), (X0 + 100, Y0)]),
            LineString([(X0, Y0 - 100), (X0, Y0 + 100)]),
        ],
        crs=EPSG,
    )
    lines = sa.line_sets(traces)
    assert lines["line"].is_unique
    assert len(sa._crossings(lines, ("mapped fault",), 30.0)) == 1
    # One file under its title keeps the short id.
    assert list(sa.line_sets(traces.iloc[:1])["line"]) == ["map#1"]


@pytest.mark.parametrize("turn", [0.0, 17.0, 45.0, 90.0, 133.0])
def test_repeated_parallel_planes_determine_no_fold_axis(turn):
    """STR-03: ten copies of one plane (or of its pole and the pole's antipode) fit every axis
    perpendicular to that pole equally well: the two smallest eigenvalues tie, so the axis is
    undetermined whatever way the plane faces, however tight its resampled cone."""

    pole = stats.pole_vectors([turn], [70.0])[0]
    for poles in (np.tile(pole, (10, 1)), np.array([pole, -pole] * 5)):
        axis = stats.fold_axis(poles, samples=50, confidence=0.95, seed=0)
        assert stats.fold_axis_doubt(axis).startswith("the poles fit every axis")
        assert stats.shape(poles).form == stats.CLUSTER


def test_a_noise_free_girdle_still_gives_its_axis():
    axis = stats.line_vectors(30.0, 15.0)[0]
    across = np.cross(axis, [0.0, 0.0, 1.0])
    across /= np.linalg.norm(across)
    other = np.cross(axis, across)
    angles = np.radians(np.arange(0.0, 180.0, 20.0))
    poles = np.outer(np.cos(angles), across) + np.outer(np.sin(angles), other)
    fitted = stats.fold_axis(poles, samples=100, confidence=0.95, seed=0)
    assert stats.fold_axis_doubt(fitted) == ""
    assert abs(float(stats.line_vectors(fitted.trend, fitted.plunge)[0] @ axis)) > 1 - 1e-9
    assert stats.shape(poles).form == stats.GIRDLE


@pytest.mark.parametrize("turn", [0.0, 20.0, 45.0, 71.0, 135.0])
def test_an_equal_armed_corner_has_no_axial_mean_or_bend_sense(turn):
    """STR-04: equal lengths at right angles cancel on doubled angles; their mean is withheld,
    not set by rounding. An unequal pair keeps the longer arm's side."""

    trend, resultant = stats.axial_mean([turn, turn + 90.0], [500.0, 500.0])
    assert math.isnan(trend) and resultant < 1e-9
    trend, _ = stats.axial_mean([turn, turn + 90.0], [600.0, 400.0])
    assert abs(stats.signed_axial_difference(trend, turn)) < 1e-9

    corner = (X0 + 1000 * math.sin(math.radians(turn)), Y0 + 1000 * math.cos(math.radians(turn)))
    end = (
        corner[0] + 1000 * math.sin(math.radians(turn + 90.0)),
        corner[1] + 1000 * math.cos(math.radians(turn + 90.0)),
    )
    lines = sa.line_sets(_traces([("fault", LineString([(X0, Y0), corner, end]))]))
    result = sa.analyse(
        _measurements([]), lines, areas=[], frame=(X0 - 2000, Y0 - 2000, X0 + 2000, Y0 + 2000),
        settings=sa.AnalysisSettings(piece_m=250.0, bend_threshold_deg=15.0, bootstrap_samples=0),
    )  # fmt: skip
    assert len(result.bends)
    assert result.bends.fault_trend_deg.isna().all()
    assert not result.bends.bend.any() and set(result.bends.opens_under) == {""}
