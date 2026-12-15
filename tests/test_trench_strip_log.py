"""Each proposed trench's strip log, plan and sampling sheet (``core.drilling.trench_strip``,
``products.trench_strip_log``, ``products.trench_field_pages``): every track on the trench's own
chainage, a deposit-body trench drawing its body's columns, a track with nothing along the trench
saying so, the sheet's coordinates and channel samples as the run counts them, and plain words on
the pages a field crew takes."""

from __future__ import annotations

import itertools
import json

import matplotlib
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.package_scene import PackageSettings, load_scene
from mining_pipeline.core.drilling.package_trenches import trench_view
from tests.test_drill_package import (
    CELL,
    DUG,
    ORIGIN,
    SHAPE,
    _synthetic_run,
    _trench,
    _with_trenches,
)

AREA, DATE = "Test Area", "2026-10-28"
# The pages are drawn and read here, never shown.
matplotlib.use("Agg")
#: The words the pages a field crew takes never carry: the calculation's measures and its
#: limitations are stated on the Methods sheet.
NEGATIVE = ("NOT A TARGET", "not a target", "not worth", "nats", "NOT TARGET")
#: The body DB01: two grid columns east of the middle of the grid, on the row the body trench
#: runs along.
BODY_COLUMNS = [(10, 11), (11, 11)]
BODY = {
    "body_target": "run1 IP3D-04", "body_id": "IP3D-04", "body_area": "Area",
    "body_area_rank": 1, "body_area_ranked": 20, "body_model": "greisen",
    "body_model_label": "Greisen Sn-W", "body_support_ratio": 22.5, "body_band": "strong",
    "body_hole": "",
}  # fmt: skip


def _layer(run) -> None:
    """The trench layer the run stored with its designs: every plan column of the grid, TV01's
    block in reach, and the body DB01's two columns."""

    from mining_pipeline.core.drilling.information import LoggingChannel
    from mining_pipeline.core.drilling.trench_grounds import (
        DEPOSIT_BODY_GROUND,
        TARGET_GROUND,
        TrenchGround,
        TrenchLayer,
        save_trench_inputs,
    )

    nx, ny, _ = SHAPE
    columns = np.arange(nx * ny, dtype=np.int64)
    i, j = np.unravel_index(columns, (nx, ny))
    persistence = np.where((i >= 8) & (i < 12) & (j >= 8) & (j < 12), 0.8, 0.0)
    layer = TrenchLayer(
        origin=np.asarray(ORIGIN, float), cell=CELL, shape=SHAPE, reach_m=3.0, columns=columns,
        target=np.zeros((2, (len(columns) + 7) // 8), np.uint8), weights=np.array([0.5, 0.5]),
        groups=np.array([0, 1]), group_names=("a", "b"), geology_index=np.array([0, 0]),
        classes=np.ones((1, len(columns)), np.int8), class_names=("cover", "volcanic"),
        persistence=persistence, belief=0.2 + 0.5 * persistence,
        support={"ip": np.zeros(len(columns))}, top_depth_m=np.zeros(len(columns)),
    )  # fmt: skip
    block = columns[(persistence > 0)]
    body = np.array([a * ny + b for a, b in BODY_COLUMNS], np.int64)
    grounds = [
        TrenchGround("TV01", TARGET_GROUND, block, persistence[block]),
        TrenchGround("DB01", DEPOSIT_BODY_GROUND, body, np.ones(len(body)), record=dict(BODY)),
    ]
    save_trench_inputs(run / "06_designs" / "Trench_Layer.npz", layer, grounds, LoggingChannel())


def _body_trench(run) -> None:
    """The run's trenches: TR-01 across TV01 and TR-DB01 across the body DB01, 120 m east along
    the body's row from 25 m west of the grown footprint, with the run's settings and grounds."""

    _with_trenches(run, dug=DUG)
    designs = run / "06_designs"
    table = pd.read_csv(designs / "Trench_Designs.csv")
    row = _trench(
        "TR-DB01", "DB01-TR01", (600200.0, 5400287.5), (600320.0, 5400287.5), programme=True,
        rank=2, expected=0.0,
        dug={**DUG, "ground_kind": "deposit body", "slope_handling": "trench", "trench_m": 120.0,
             "stepped_m": 0.0, "pits": 0, "pieces": json.dumps([[0.0, 120.0, "trench"]]),
             "pit_chainages_m": "[]", "samples": 108, "trench_samples": 108, "pit_samples": 0,
             "purpose": "Tests deposit-hypothesis body IP3D-04, NOT A TARGET; 0.4 nats."},
    )  # fmt: skip
    row.update(region_id="DB01", line_length_m=120.0)
    table = pd.concat([table, pd.DataFrame([{**row, **BODY, "body_m": 50.0}])], ignore_index=True)
    table.to_csv(designs / "Trench_Designs.csv", index=False)
    settings = {"reach_m": 3.0, "step_m": 1.0, "sample_in_ground_m": 1.0,
                "sample_background_m": 2.0, "pit_width_m": 1.0, "pit_depth_m": 1.5}  # fmt: skip
    record = {
        "programme": [], "settings": settings, "region_dilation_cells": 1,
        "regions": [
            {"region_id": "TV01", "ground_kind": "target", "cells_in_reach": 16,
             "footprint_columns": 16, "status": "trenched", "programme_trench": "TR-01"},
            {"region_id": "DB01", "ground_kind": "deposit body", "cells_in_reach": 2,
             "footprint_columns": 2, "status": "trenched", "programme_trench": "TR-DB01",
             **BODY},
        ],
    }  # fmt: skip
    (designs / "Designs_Summary.json").write_text(
        json.dumps({"trenches": record}), encoding="utf-8"
    )
    _layer(run)


def _scene(tmp_path):
    spec, run = _synthetic_run(tmp_path)
    _body_trench(run)
    settings = PackageSettings(area=AREA, declination_date=DATE)
    return trench_view(load_scene(spec, run, settings, tmp_path / "cache"))


def _texts(figure) -> list[str]:
    found = [text.get_text() for text in figure.texts]
    for axes in figure.axes:
        found += [text.get_text() for text in axes.texts]
        found += [axes.get_title(loc="left"), axes.get_xlabel(), axes.get_ylabel()]
        legend = axes.get_legend()
        if legend is not None:
            found += [text.get_text() for text in legend.get_texts()]
    for legend in figure.legends:
        found += [text.get_text() for text in legend.get_texts()]
    return found


def test_every_track_lies_on_the_trench_s_own_chainage(tmp_path):
    from mining_pipeline.products.drill_package_sections import prepare_drawing
    from mining_pipeline.products.trench_field_pages import plain_summary
    from mining_pipeline.products.trench_package import read_field
    from mining_pipeline.products.trench_strip_log import TRACKS, strip_log_figure

    S = _scene(tmp_path)
    field = read_field(S)
    log = field.logs["TR-DB01"]
    # The run's own sampling: 120 samples of 1 m from the trench's first metre dug.
    assert log.spacing == pytest.approx(1.0) and len(log.chainage) == 120
    assert log.edges[0] == 0.0 and log.edges[-1] == pytest.approx(120.0)
    # Each sample lies in the grid column beneath it: the body's row, column by column east.
    nx, ny, _ = SHAPE
    i = np.floor((log.e - ORIGIN[0]) / CELL).astype(int)
    assert (log.positions == i * ny + 11).all()
    # Persistence and belief step at the grid's column edges: TV01's block is x 600200-600300.
    inside = (log.chainage > 0.0) & (log.chainage < 100.0)
    assert (log.persistence[inside] == 0.8).all() and (log.persistence[~inside] == 0.0).all()
    D = prepare_drawing(S)
    t = next(t for t in S.trench_designs if t["name"] == "TR-DB01")
    figure = strip_log_figure(D, t, log, plain_summary(S, t, log))
    try:
        tracks = {axes.get_gid(): axes for axes in figure.axes if axes.get_gid()}
        assert set(tracks) == {"profile", *(f"track:{name}" for name, _ in TRACKS)}
        limits = {tuple(np.round(axes.get_xlim(), 6)) for axes in tracks.values()}
        assert len(limits) == 1
        boxes = {
            (round(a.get_position().x0, 6), round(a.get_position().x1, 6)) for a in tracks.values()
        }
        assert len(boxes) == 1
        # The ground profile is at one scale along and up, and keeps its slot.
        profile = tracks["profile"]
        figure.canvas.draw()
        box = profile.get_position()
        x0, x1 = profile.get_xlim()
        z0, z1 = profile.get_ylim()
        across = box.width * figure.get_figwidth() / (x1 - x0)
        up = box.height * figure.get_figheight() / (z1 - z0)
        assert across == pytest.approx(up, rel=1e-3)
    finally:
        plt.close(figure)


def test_a_body_trench_draws_its_body_s_columns(tmp_path):
    from matplotlib.patches import Rectangle

    from mining_pipeline.products.drill_package_sections import prepare_drawing
    from mining_pipeline.products.trench_field_pages import plain_summary
    from mining_pipeline.products.trench_package import read_field
    from mining_pipeline.products.trench_strip_log import strip_log_figure

    S = _scene(tmp_path)
    field = read_field(S)
    log = field.logs["TR-DB01"]
    # The body's two columns, x 600250-600300, from 50 m to 100 m along the trench.
    (body,) = log.bodies
    assert (body["ground_id"], body["id"], body["own"]) == ("DB01", "IP3D-04", True)
    assert (body["from_m"], body["to_m"]) == pytest.approx((50.0, 100.0))
    # The target trench TR-01 crosses no body.
    assert field.logs["TR-01"].bodies == []
    t = next(t for t in S.trench_designs if t["name"] == "TR-DB01")
    figure = strip_log_figure(prepare_drawing(S), t, log, plain_summary(S, t, log))
    try:
        (track,) = [axes for axes in figure.axes if axes.get_gid() == "track:body"]
        drawn = [
            (patch.get_x(), patch.get_x() + patch.get_width())
            for patch in track.patches
            if isinstance(patch, Rectangle)
        ]
        assert drawn == [pytest.approx((50.0, 100.0))]
        words = " ".join(" ".join(_texts(figure)).split())
        assert "IP3D-04: Greisen Sn-W, 22 times likelier than barren ground" in words
    finally:
        plt.close(figure)
    # What its logging should look for: its leading model's minerals and alteration, from the
    # deposit catalogue.
    (model,) = field.models["TR-DB01"]
    assert model["label"] == "Greisen Sn-W"
    assert "cassiterite (Sn)" in model["minerals"] and "scheelite (W)" in model["minerals"]
    assert "White mica, sericite, illite" in model["alteration"]


def test_a_track_with_nothing_along_the_trench_says_so(tmp_path):
    from mining_pipeline.products.drill_package_sections import prepare_drawing
    from mining_pipeline.products.trench_field_pages import plain_summary
    from mining_pipeline.products.trench_package import read_field
    from mining_pipeline.products.trench_strip_log import NONE, strip_log_figure

    S = _scene(tmp_path)
    field = read_field(S)
    t = next(t for t in S.trench_designs if t["name"] == "TR-01")
    log = field.logs["TR-01"]
    figure = strip_log_figure(prepare_drawing(S), t, log, plain_summary(S, t, log))
    try:
        tracks = {axes.get_gid(): axes for axes in figure.axes if axes.get_gid()}
        # No IP line, magnetic model, geological map or mapped trace in the synthetic run.
        for name in ("ip", "magnetics", "geology", "crossings", "body"):
            words = [text.get_text() for text in tracks[f"track:{name}"].texts]
            assert words == [NONE], name
        # The soil track reads the run's stations within 25 m: one row, Cu.
        assert NONE not in [text.get_text() for text in tracks["track:soil"].texts]
    finally:
        plt.close(figure)


def test_the_sheet_gives_the_trench_s_coordinates_and_its_samples_as_the_run_counts_them(
    tmp_path,
):
    from mining_pipeline.core.drilling.trench_strip import chainage_points
    from mining_pipeline.products.trench_field_pages import sample_runs, sheet_lines
    from mining_pipeline.products.trench_package import read_field

    S = _scene(tmp_path)
    field = read_field(S)
    log = field.logs["TR-DB01"]
    points = chainage_points(S, log)
    # The start, every 25 m and the end, along the trench's line.
    assert points.chainage_m.tolist() == [0.0, 25.0, 50.0, 75.0, 100.0, 120.0]
    assert points.easting.tolist() == pytest.approx(
        [600200, 600225, 600250, 600275, 600300, 600320]
    )
    assert (points.northing == 5400287.5).all()
    assert points.longitude.between(112, 113).all() and points.latitude.between(48, 49).all()
    # 25 m of background in 2 m samples, the last shorter, then 95 m in the ground tested (its
    # footprint grown by a column) in 1 m samples: the run's 108.
    samples = log.samples
    assert len(samples) == 108 == log.run_samples[0]
    background = samples[samples.ground == "background"]
    assert len(background) == 13 and background.to_m.max() == pytest.approx(25.0)
    assert background.length_m.tolist() == [2.0] * 12 + [1.0]
    inside = samples[samples.ground == "in the ground tested"]
    assert (inside.length_m == 1.0).all() and inside.from_m.min() == pytest.approx(25.0)
    assert samples.sample_id.tolist()[:2] == ["TR-DB01-001", "TR-DB01-002"]
    runs = sample_runs(samples)
    assert [(r["first"], r["last"], r["count"]) for r in runs] == [
        ("TR-DB01-001", "TR-DB01-013", 13),
        ("TR-DB01-014", "TR-DB01-108", 95),
    ]
    t = next(t for t in S.trench_designs if t["name"] == "TR-DB01")
    lines = sheet_lines(S, t, log, field.models["TR-DB01"], points, S.stem)
    text = "\n".join(lines)
    rows = [line.split() for line in lines if line.split()[:1] in (["0.0"], ["120.0"])]
    assert [row[1:3] for row in rows] == [
        ["600200.00", "5400287.50"],
        ["600320.00", "5400287.50"],
    ]
    assert "TR-DB01-014 to TR-DB01-108" in text
    assert "Access: not declared in the specification." in text
    assert "Minerals: cassiterite (Sn)" in text
    assert "Where along it: the body's top at 50-100 m" in text
    # The target trench's pits are one sample each, at their chainage.
    pits = field.logs["TR-01"].samples
    assert pits[pits.dug_as == "pit"].from_m.tolist() == pytest.approx([55.0, 65.0])


def test_the_pages_a_field_crew_takes_carry_no_negative_words(tmp_path):
    from mining_pipeline.products.drill_package_sections import prepare_drawing
    from mining_pipeline.products.trench_field_pages import (
        plain_summary,
        sheet_lines,
        trench_plan_figure,
    )
    from mining_pipeline.products.trench_package import methods, read_field, summary_lines
    from mining_pipeline.products.trench_strip_log import strip_log_figure

    S = _scene(tmp_path)
    field = read_field(S)
    D = prepare_drawing(S)
    words = list(summary_lines(S, None, ["AR-01"], {"AR-01": "deposit body"}, field.logs))
    for t in S.trench_designs:
        if not t["programme"]:
            continue
        log = field.logs[t["name"]]
        summary = plain_summary(S, t, log)
        words += summary
        words += sheet_lines(S, t, log, field.models[t["name"]], field.points[t["name"]], S.stem)
        for figure in (
            strip_log_figure(D, t, log, summary),
            trench_plan_figure(D, t, log, field.context),
        ):
            try:
                words += _texts(figure)
            finally:
                plt.close(figure)
    text = " ".join(words)
    assert not [word for word in NEGATIVE if word in text]
    # The summary says plainly why a body trench is there and what it costs.
    assert "Why here: across deposit-hypothesis body IP3D-04, 1 of 20 in Area" in text
    assert "Cost: not costed until trench prices are declared." in text
    # The calculation's own words and measures stand on the Methods sheet.
    statements = " ".join(methods(D, None, field))
    assert "Only target volumes are targets" in statements and "nats" in statements
    assert "Tests deposit-hypothesis body IP3D-04, NOT A TARGET" in statements


def test_a_body_trench_is_worth_what_the_hole_value_run_gives_at_both_densities():
    from types import SimpleNamespace

    from mining_pipeline.products.trench_field_pages import plain_summary

    row = {"trench_id": "TR-DB01", "length_m": 100.0, "reach_m": 3.0, "body_m": 40.0,
           "cost_usd": float("nan"), **BODY}  # fmt: skip
    values = pd.DataFrame(
        [{"trench_id": "TR-DB01", "value_of_information_usd_low": 0.0,
          "value_of_information_usd_high": 17_090_730.0}]
    )  # fmt: skip
    scene = SimpleNamespace(
        trench_values=values, trench_record={"regions": []},
        trench_designs=[{"name": "TR-DB01", "programme": True}],
    )  # fmt: skip
    t = {"name": "TR-DB01", "kind": "deposit body", "region_id": "DB01", "row": row, "rank": 1}
    words = " ".join(plain_summary(scene, t))
    assert (
        "worth USD 17.1 million at the high deposit density and USD 0 at the low "
        "(hole-value run, Trench_Values.csv)."
    ) in words
    scene.trench_values = None
    words = " ".join(plain_summary(scene, t))
    assert "Worth: given by the drill calculation's hole-value run" in words


def test_a_trench_plan_writes_every_name_apart_and_its_north_arrow_beside_the_map(tmp_path):
    """Altan Jim's trench plans wrote a chainage over a unit's code, the background's credit
    over another and the north arrow over the ground (documents audit of 4 December 2026): every
    chainage, unit code and name is now set where it covers no other word or the map's
    furniture, none dropped, a code's index below the line, and the arrow stands beside the
    map."""

    from dataclasses import replace

    import geopandas as gpd
    from matplotlib.text import Text
    from shapely.geometry import box

    from mining_pipeline.products import sheet_labels
    from mining_pipeline.products.drill_package_sections import prepare_drawing
    from mining_pipeline.products.trench_field_pages import trench_plan_figure
    from mining_pipeline.products.trench_package import read_field

    S = _scene(tmp_path)
    field = read_field(S)
    D = prepare_drawing(S)
    (t,) = [t for t in S.trench_designs if t["name"] == "TR-DB01"]
    west, east = 600_150.0, 600_370.0
    geology = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"rock_class": ["cover", "volcanic"], "code": ["Q_IV", "γ₂C₂b"]},
        geometry=[box(west, 5_400_150.0, 600_260.0, 5_400_420.0),
                  box(600_260.0, 5_400_150.0, east, 5_400_420.0)],
        crs=S.epsg,
    )  # fmt: skip
    context = replace(field.context, geology=geology)
    figure = trench_plan_figure(D, t, field.logs[t["name"]], context)
    try:
        axes = figure.axes[0]
        figure.canvas.draw()
        renderer = figure.canvas.get_renderer()

        def furnishing(child) -> bool:
            return child.get_visible() and child.get_gid() == sheet_labels.FURNITURE

        furniture = [c.get_window_extent(renderer) for c in axes.get_children() if furnishing(c)]
        words = [
            (text.get_text(), Text.get_window_extent(text, renderer))
            for text in axes.texts
            if not furnishing(text)
        ]
        shown = [word for word, _ in words]
        assert {"0", "25", "50", "75", "100", "120", "TR-DB01 start"} <= set(shown)
        assert r"Q$_{\mathregular{IV}}$" in shown and "Q_IV" not in shown
        assert not [
            (first[0], second[0])
            for first, second in itertools.combinations(words, 2)
            if first[1].overlaps(second[1])
        ]
        assert not [word for word, extent in words for found in furniture if extent.overlaps(found)]
        (north,) = [text for text in figure.texts if text.get_text() == "N"]
        assert not axes.get_window_extent(renderer).overlaps(north.get_window_extent(renderer))
    finally:
        plt.close(figure)


def test_a_trench_plan_prints_each_chainage_once():
    """BT-1's BT1TR-DB01 ends at 225.4 m and its plan printed "225" twice, at the regular tick
    and at the end (documents fixes of 5 December 2026): a regular tick that rounds to the end's
    chainage gives way to the end's own."""

    from types import SimpleNamespace

    from shapely.geometry import LineString

    from mining_pipeline.products.trench_field_pages import _draw_trench

    def chainages(end: float) -> list[str]:
        log = SimpleNamespace(
            line=LineString([(0.0, 0.0), (end, 0.0)]),
            pieces=[(0.0, end, "trench")],
            pits=[],
            along=(1.0, 0.0),
            edges=np.array([0.0, end]),
            at=lambda s: (s, 0.0),
        )
        figure = plt.figure()
        try:
            return [label.text for label in _draw_trench(figure.add_subplot(), log)]  # ty: ignore[invalid-argument-type]
        finally:
            plt.close(figure)

    assert chainages(225.4) == ["0", "25", "50", "75", "100", "125", "150", "175", "200", "225"]
    assert chainages(237.0) == [
        "0", "25", "50", "75", "100", "125", "150", "175", "200", "225", "237",
    ]  # fmt: skip


def test_the_samples_track_keys_only_the_shades_it_draws():
    """The channel samples' key names a shade only where a sample is drawn in it, so a trench
    whose samples all lie in the ground it tests names no blue background."""

    from types import SimpleNamespace

    from mining_pipeline.products.trench_strip_log import _samples

    def key(*grounds: str, pits: bool = False) -> str:
        samples = pd.DataFrame(
            {
                "from_m": [2.0 * k for k in range(len(grounds))],
                "to_m": [2.0 * k + 2.0 for k in range(len(grounds))],
                "length_m": 2.0,
                "ground": list(grounds),
                "dug_as": "trench",
            }
        )
        figure = plt.figure()
        try:
            log = SimpleNamespace(samples=samples, pits=pits)
            return " ".join(_samples(figure.add_subplot(), log).split())  # ty: ignore[invalid-argument-type]
        finally:
            plt.close(figure)

    tested = "in the ground tested"
    assert key(tested, tested) == "2 samples: grey in the ground tested"
    assert key(tested, "background", pits=True) == (
        "2 samples: grey in the ground tested, blue in background, squares from pits"
    )


def test_a_strip_log_lays_a_trench_on_the_samples_its_search_scored():
    """The strip log samples a trench as the search scored its line (``trench_design.sampling``):
    the searched line cut into equal samples no longer than the step, the dug stretch holding as
    many of them as fit."""

    import math

    from mining_pipeline.core.drilling.trench_design import sampling
    from mining_pipeline.core.drilling.trench_strip import _sampling

    for line in (0.4, 1.0, 9.99, 10.0, 10.01, 37.3, 300.0):
        for step in (0.5, 1.0, 2.5):
            count, spacing = sampling(line, step)
            assert count == max(1, math.ceil(line / step)) and spacing <= step
            assert spacing * count == pytest.approx(line)
            assert _sampling({"length_m": line, "line_length_m": line}, step) == (spacing, count)
    # Dug along part of its searched line, a trench keeps the line's spacing, not its own.
    assert _sampling({"length_m": 5.0, "line_length_m": 10.4}, 1.0) == (10.4 / 11, 5)
    # A run that recorded no searched line is read along the dug length.
    assert _sampling({"length_m": 10.4}, 1.0) == (10.4 / 11, 11)
