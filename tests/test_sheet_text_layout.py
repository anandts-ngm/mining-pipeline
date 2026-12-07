"""The words the package sheets print: kept on the page, apart from each other, whole, and in a
form a reader can take as it stands."""

from __future__ import annotations

import itertools
import math
import re
from typing import Literal

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.products import map_sheets, package_frame, sheet_labels, sheet_tables


def _sheet():
    return map_sheets.new_sheet()


def _texts(figure) -> list:
    from matplotlib.text import Text

    return [item for item in figure.findobj(Text) if item.get_text().strip()]


def test_the_names_of_crowded_points_stand_apart_inside_their_map():
    figure = _sheet()
    axes = figure.add_axes((0.1, 0.1, 0.25, 0.3))
    axes.set_xlim(0, 4000)
    axes.set_ylim(0, 4000)
    axes.set_aspect("equal")
    # Twenty holes within 300 m on a 4 km panel, as the drilled cluster of a licence plan.
    rng = np.random.default_rng(3)
    xs, ys = 2600 + rng.uniform(0, 300, 20), 2000 + rng.uniform(0, 300, 20)
    names = [f"DTDH26{index:02d}" for index in range(20)]
    sheet_labels.place_labels(axes, names, xs, ys, size=5)
    from matplotlib.text import Text

    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    # The names' own extents: an annotation's would take in its leader line.
    boxes = [Text.get_window_extent(text, renderer) for text in axes.texts]
    assert sorted(text.get_text() for text in axes.texts) == sorted(names)
    inside = axes.get_window_extent(renderer)
    assert all(inside.contains(box.x0, box.y0) and inside.contains(box.x1, box.y1) for box in boxes)
    assert not [pair for pair in itertools.combinations(boxes, 2) if pair[0].overlaps(pair[1])]


@pytest.mark.parametrize("below_pt", [0.5 * step for step in range(1, 25)])
def test_a_name_by_the_maps_edge_keeps_its_white_edge_off_the_frame(below_pt):
    """Altan Jim's AJDH-EX01 section set IP3D-03 against its panels' top edge, its white edge
    cutting the frame (documents fixes of 5 December 2026): a name placed by a point just
    under the edge is drawn, white edge and all, inside the frame's line."""

    from matplotlib.text import Text

    figure = _sheet()
    axes = figure.add_axes((0.1, 0.1, 0.4, 0.4))
    axes.set_xlim(0, 100)
    axes.set_ylim(0, 100)
    renderer = figure.canvas.get_renderer()
    pixels = figure.dpi / 72.0
    top = axes.get_window_extent(renderer).y1
    _, y = axes.transData.inverted().transform((0.0, top - below_pt * pixels))
    name = sheet_labels.Label(30.0, y, "IP3D-03", {"fontweight": "bold", "fontsize": 6.5})
    sheet_labels.place(axes, [name], size=6.0, marker_pt=3.5, avoid_drawn=True)
    figure.canvas.draw()
    (item,) = axes.texts
    drawn = Text.get_window_extent(item, renderer)
    # The name's white edge, 0.8 points wide, and the inner half of the frame's line.
    reach = (0.8 + axes.spines["top"].get_linewidth() / 2) * pixels
    assert drawn.y1 + reach <= axes.get_window_extent(renderer).y1


def test_a_name_in_the_corner_is_set_clear_of_the_scale_bar_drawn_over_the_map():
    from matplotlib.text import Text

    figure = _sheet()
    # A square panel over a square frame, so the frame is the panel's extent as drawn.
    height = 0.4
    axes = figure.add_axes(
        (0.1, 0.1, height * figure.get_figheight() / figure.get_figwidth(), height)
    )
    frame = (683000.0, 686000.0, 5450800.0, 5453800.0)
    axes.set_xlim(*frame[:2])
    axes.set_ylim(*frame[2:])
    map_sheets.scale_bar(axes, frame)
    renderer = figure.canvas.get_renderer()
    furniture = [
        child.get_window_extent(renderer)
        for child in axes.get_children()
        if child.get_gid() == sheet_labels.FURNITURE
    ]
    # A pick under the scale bar's box, as AN-014 lies under the credit on Nergui Undur's
    # Euler sheet.
    point = (683300.0, 5450930.0)
    assert any(found.contains(*axes.transData.transform(point)) for found in furniture)
    sheet_labels.place_labels(axes, ["AN-014"], [point[0]], [point[1]], size=5.8)
    figure.canvas.draw()
    (name,) = [text for text in axes.texts if text.get_text() == "AN-014"]
    box = Text.get_window_extent(name, renderer)
    assert not [found for found in furniture if box.overlaps(found)]


def test_a_name_beside_a_line_drawn_over_the_furniture_stays_beside_its_point():
    """Altan Jim's trench plans set their chainage numbers far from their ticks on long leader
    lines: the trench, drawn above the scale bar's height, was kept clear of as if it were the
    scale bar. Only the furniture itself, and words, push a name away."""

    figure = _sheet()
    axes = figure.add_axes((0.1, 0.1, 0.4, 0.4))
    frame = (0.0, 400.0, 0.0, 400.0)
    axes.set_xlim(*frame[:2])
    axes.set_ylim(*frame[2:])
    axes.set_aspect("equal")
    map_sheets.scale_bar(axes, frame)
    axes.plot([20.0, 380.0], [100.0, 300.0], lw=3.8, zorder=13)
    ticks = [sheet_labels.Label(x, 100.0 + (x - 20.0) * 200.0 / 360.0, f"{x:.0f}", mark_pt=0.0,
                              toward=(-0.5, 0.9)) for x in (100.0, 200.0, 300.0)]  # fmt: skip
    sheet_labels.place(axes, ticks, size=6.0, zorder=18)

    names = {label.text for label in ticks}
    offsets = {text.get_text(): text.xyann for text in axes.texts if text.get_text() in names}
    assert sorted(offsets) == ["100", "200", "300"]
    assert all(math.hypot(*offset) < 6.0 for offset in offsets.values())


def test_a_hole_name_reads_as_its_own_collar_s_and_its_leader_passes_no_other_collar_or_name():
    """Nergui Undur's drillhole plan set DTDH2602's name under ZHDH2604's collar, ran ZHDH2604's
    leader line over ZHDH2601's collar and ZHDH2605's under ZHDH2606's name (documents
    re-audit of 5 December 2026): no name now stands beside another collar unless nearer its
    own, and every leader runs clear of the other collars and names and stops nearest its own
    collar."""

    from matplotlib.text import Text

    figure = _sheet()
    axes = figure.add_axes((0.06, 0.08, 0.66, 0.79))
    axes.set_xlim(668_080.0, 689_600.0)
    axes.set_ylim(5_440_650.0, 5_458_930.0)
    axes.set_aspect("equal")
    # The collars of Zuun and Dorniin Tumur, where the plan crowds them: ZHDH2605 and ZHDH2606
    # are 87 m apart, under a marker's width on a 21 km plan.
    collars = {
        "DTDH2601": (686_451.8, 5_452_041.4), "DTDH2602": (686_452.0, 5_452_250.0),
        "DTDH2603": (686_385.1, 5_452_435.9), "DTDH2605": (686_254.0, 5_450_911.0),
        "DTDH2606": (686_152.0, 5_450_727.7), "DTDH2607": (686_353.1, 5_450_877.3),
        "ZHDH2601": (685_524.0, 5_452_508.1), "ZHDH2602": (686_280.0, 5_453_249.0),
        "ZHDH2603": (684_071.4, 5_453_270.7), "ZHDH2604": (685_264.0, 5_452_318.0),
        "ZHDH2605": (683_751.2, 5_452_395.8), "ZHDH2606": (683_668.7, 5_452_369.7),
    }  # fmt: skip
    for x, y in collars.values():
        axes.plot(x, y, "o", ms=5, zorder=9)
    sheet_labels.place(
        axes, [sheet_labels.Label(x, y, hole) for hole, (x, y) in collars.items()],
        size=7.0, marker_pt=3.0, zorder=8,
    )  # fmt: skip
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    pixels = figure.dpi / 72.0
    points = {hole: axes.transData.transform(xy) for hole, xy in collars.items()}
    boxes = {text.get_text(): Text.get_window_extent(text, renderer) for text in axes.texts}

    def away(box, at) -> float:
        return math.hypot(
            max(box.x0 - at[0], 0.0, at[0] - box.x1), max(box.y0 - at[1], 0.0, at[1] - box.y1)
        )

    assert sorted(boxes) == sorted(collars)
    beside_another = [
        (name, other)
        for name, box in boxes.items()
        for other, at in points.items()
        if other != name
        and away(box, at) < min(away(box, points[name]), sheet_labels.BESIDE_PT * pixels)
    ]
    assert beside_another == []
    leaders = [text for text in axes.texts if text.arrow_patch is not None]
    assert leaders, "the cluster needs some names set out on leader lines"
    misleading = []
    for text in leaders:
        name = text.get_text()
        ends = text.arrow_patch.get_path().vertices
        line = np.concatenate([np.linspace(a, b, 40) for a, b in itertools.pairwise(ends)])
        stop = min(line, key=lambda at: math.hypot(*(at - points[name])))
        misleading += [
            (name, other)
            for other, at in points.items()
            if other != name
            and (
                (np.hypot(*(line - at).T) < 2.5 * pixels).any()
                or math.hypot(*(stop - at)) < math.hypot(*(stop - points[name]))
                or any(boxes[other].contains(x, y) for x, y in line)
            )
        ]
    assert misleading == []


def _overlapping(axes) -> list:
    """The pairs of words written in ``axes`` whose drawn extents overlap, an annotation's
    without its leader line."""

    from matplotlib.text import Text

    figure = axes.figure
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    boxes = [(text.get_text(), Text.get_window_extent(text, renderer)) for text in axes.texts]
    return [
        (first[0], second[0])
        for first, second in itertools.combinations(boxes, 2)
        if first[1].overlaps(second[1])
    ]


def test_dips_contour_labels_and_names_on_one_map_are_written_apart():
    """Nudengiin Khar's structure map wrote its dips over Nogoon Tolgoi's name and its deposit
    and zonation maps their contour values over Tsagaan Del's (documents audit of 4 December
    2026): an area's name is written first, and every dip and line label after it is set where
    it covers no word already written, none dropped."""

    from shapely.geometry import LineString, box

    figure = _sheet()
    frame = (271_000.0, 275_000.0, 5_010_000.0, 5_014_000.0)
    height = 0.6
    rect = (0.05, 0.1, height * figure.get_figheight() / figure.get_figwidth(), height)
    area = box(272_500.0, 5_011_500.0, 273_500.0, 5_012_500.0)
    axes = map_sheets.base_map(figure, rect, frame, epsg=32647, areas=[("Nogoon Tolgoi", area)])
    rng = np.random.default_rng(5)
    xs, ys = 273_000 + rng.normal(0, 120, 40), 5_012_000 + rng.normal(0, 120, 40)
    dips = [
        sheet_labels.Label(x, y, f"{dip:.0f}", {"color": "#1f77b4"}, toward=(0.6, 0.8))
        for x, y, dip in zip(xs, ys, rng.uniform(10, 89, 40), strict=True)
    ]
    sheet_labels.place(axes, dips, size=4.2, marker_pt=3.0, zorder=6)
    for level, offset in ((3, 0.0), (20, 150.0), (150, -150.0)):
        line = LineString([(271_200.0, 5_012_000.0 + offset), (274_800.0, 5_012_000.0 + offset)])
        assert map_sheets.label_lines(axes, line, f"{level:g}", colour="#202020", frame=frame) == 1

    written = [t.get_text() for t in axes.texts if t.get_zorder() < map_sheets.FURNITURE_ZORDER]
    assert sorted(written) == sorted(["Nogoon Tolgoi", "3", "20", "150", *(d.text for d in dips)])
    assert _overlapping(axes) == []
    assert [found for found in _crossings(axes) if found[0] == "Nogoon Tolgoi"] == []


def _crossings(axes) -> list:
    """The words written in ``axes`` whose drawn extents run over a line or mark drawn there
    (``sheet_labels.drawn_marks``: the outlines, contour lines and symbols), each with the kind
    of shape it runs over."""

    from matplotlib.text import Text
    from shapely.geometry import box

    figure = axes.figure
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    marks = sheet_labels.drawn_marks(axes)
    found = []
    for text in axes.texts:
        if text.get_gid() == sheet_labels.FURNITURE:
            continue
        extent = Text.get_window_extent(text, renderer)
        shape = box(extent.x0, extent.y0, extent.x1, extent.y1)
        found += [(text.get_text(), mark.geom_type) for mark in marks if shape.intersects(mark)]
    return found


def test_an_areas_name_is_written_outside_its_outline_clear_of_the_lines_and_symbols_drawn():
    """Nudengiin Khar's deposit and structure maps wrote each area's name across its own
    outline, Altan Jim's under the structure symbols where it could not be read (documents
    audit, 5 December 2026). Each name is written outside its outline, above it where that is
    clear, else on the nearest clear side, off every outline, contour line and symbol drawn, and
    two areas' names are not stacked between their outlines as if a pair. Lines drawn as the
    map's background (the structure map's lineaments and magnetic edges, every 150 m here) are
    written over: kept off, they would send every name out on a leader line."""

    from matplotlib.collections import LineCollection
    from matplotlib.text import Text
    from shapely.geometry import LineString, box

    figure = _sheet()
    frame = (271_000.0, 275_000.0, 5_010_000.0, 5_014_000.0)
    height = 0.6
    rect = (0.05, 0.1, height * figure.get_figheight() / figure.get_figwidth(), height)
    areas = [
        ("Ulaan Del", box(271_500.0, 5_010_500.0, 272_300.0, 5_011_100.0)),
        ("Altan Jim", box(272_700.0, 5_012_200.0, 273_500.0, 5_012_800.0)),
        ("Khar Aarag", box(273_600.0, 5_011_000.0, 274_400.0, 5_011_500.0)),
        # Under Khar Aarag a little more than two names' height apart, as Shar Aarag lies.
        ("Shar Aarag", box(273_600.0, 5_010_300.0, 274_400.0, 5_010_686.0)),
    ]
    axes = map_sheets.base_map(figure, rect, frame, epsg=32647, areas=areas, labels=False)
    # Structure symbols packed above Altan Jim, where its name is tried first.
    xs, ys = np.meshgrid(np.linspace(272_600, 273_600, 12), np.linspace(5_012_850, 5_013_100, 4))
    centres = zip(xs.ravel(), ys.ravel(), strict=True)
    segments = [[(x - 30, y - 20), (x + 30, y + 20)] for x, y in centres]
    axes.add_collection(LineCollection(segments, colors="#1f77b4", linewidths=0.9, zorder=6))
    # A contour line just above Khar Aarag.
    contour = LineString([(273_300.0, 5_011_560.0), (274_800.0, 5_011_560.0)])
    map_sheets.draw_lines(axes, contour, colour="#7a0019", width=2.2, halo="#202020")
    background = [
        [(x, 5_010_000.0), (x + 400.0, 5_014_000.0)] for x in range(270_000, 275_000, 150)
    ]
    axes.add_collection(LineCollection(background, colors="#7fa7c9", linewidths=0.45, zorder=4,
                                       gid=sheet_labels.WRITTEN_OVER))  # fmt: skip
    sheet_labels.name_areas(axes, areas, colour=map_sheets.AREA_COLOUR)

    names = [text.get_text() for text in axes.texts if text.get_gid() != sheet_labels.FURNITURE]
    assert sorted(names) == sorted(name for name, _ in areas)
    assert _crossings(axes) == []
    assert _overlapping(axes) == []
    renderer = figure.canvas.get_renderer()
    above = {}
    for name, area in areas:
        (text,) = [text for text in axes.texts if text.get_text() == name]
        corners = Text.get_window_extent(text, renderer).get_points()
        (x0, y0), (x1, y1) = axes.transData.inverted().transform(corners)
        written = box(x0, y0, x1, y1)
        assert not written.intersects(area) and written.distance(area) < 120.0
        above[name] = y0 > area.bounds[3]
        assert any(written.intersects(LineString(line)) for line in background), name
    assert above == {
        "Ulaan Del": True, "Altan Jim": False, "Khar Aarag": False, "Shar Aarag": False
    }  # fmt: skip


@pytest.mark.parametrize("lines", ["through", "grazing", "two through"])
def test_an_areas_name_steps_out_a_little_from_a_line_through_it_but_no_further(lines):
    """Nudengiin Khar's intrusion-related gold map wrote Tsagaan Del's name over a contour line
    just under its outline where a place 9 points further down was clear (documents audit, 5
    December 2026): the name steps out that far, on a short leader, rather than run over the
    line. Two lines along the edges of the place beside the outline, leaving its letters clear,
    keep it there; so do two lines through it, where the nearest clear place is 14 points out,
    as on a plan dotted with samples. Here the area lies in the map's north-west corner, so its
    name is tried below it and to its right, and two lines 11 and 12 points to its right keep
    the right side 14 points out."""

    from matplotlib import cbook
    from matplotlib.font_manager import FontProperties
    from matplotlib.text import Text
    from shapely.geometry import LineString, box

    figure = _sheet()
    frame = (271_000.0, 275_000.0, 5_010_000.0, 5_014_000.0)
    height = 0.6
    rect = (0.05, 0.1, height * figure.get_figheight() / figure.get_figwidth(), height)
    area = box(271_000.0, 5_013_500.0, 271_800.0, 5_014_000.0)
    axes = map_sheets.base_map(
        figure, rect, frame, epsg=32647, areas=[("Tsagaan Del", area)], labels=False
    )
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    pixels = figure.dpi / 72.0
    to_data = axes.transData.inverted()
    (west, south), (east, _north) = axes.transData.transform([area.bounds[:2], area.bounds[2:]])
    font = FontProperties(size=8.0, weight="bold")
    _width, tall, _descent = renderer.get_text_width_height_descent("Tsagaan Del", font, False)
    # The height of the place a name takes, its white edge included, in points.
    name_pt = tall / pixels + 1.6
    assert not cbook.is_math_text("Tsagaan Del") and name_pt > 9.2

    def across(points_below: float) -> LineString:
        y = to_data.transform((west, south - points_below * pixels))[1]
        return LineString([(frame[0], y), (frame[1], y)])

    drawn = []
    for points_right in (11.0, 12.0):
        x = to_data.transform((east + points_right * pixels, south))[0]
        drawn.append(LineString([(x, frame[2]), (x, frame[3])]))
    if lines == "through":
        drawn.append(across(7.0))
    elif lines == "grazing":
        drawn += [across(1.0), across(2.0 + name_pt + 1.0)]
    else:
        # Through the places 2, 5 and 9 points out and the letters of the first, and 3.5 points
        # short of the place 14 out.
        drawn += [across(9.5), across(10.5)]
    for line in drawn:
        map_sheets.draw_lines(axes, line, colour="#7a0019", width=1.0)
    sheet_labels.name_areas(axes, [("Tsagaan Del", area)], colour=map_sheets.AREA_COLOUR)

    crossed = [kind for text, kind in _crossings(axes) if text == "Tsagaan Del"]
    assert crossed == (["LineString"] * 2 if lines == "two through" else [])
    (name,) = [text for text in axes.texts if text.get_text() == "Tsagaan Del"]
    extent = Text.get_window_extent(name, renderer)
    assert extent.x1 <= east
    gap = (south - extent.y1) / pixels
    if lines == "through":
        assert 9.0 < gap < 11.0 and name.arrow_patch is not None
    else:
        assert 2.0 < gap < 4.0 and name.arrow_patch is None


def test_a_line_label_with_no_clear_place_moves_to_another_part_of_its_line():
    """Nudengiin Khar's deposit map wrote a relative weight's value over Tsagaan Del's name: the
    line's longest loop lay wholly under the name. The label moves to the line's next part; a
    line whose every part lies under words still keeps one label."""

    from shapely.geometry import MultiLineString, Point, box

    figure = _sheet()
    frame = (271_000.0, 275_000.0, 5_010_000.0, 5_014_000.0)
    height = 0.6
    rect = (0.05, 0.1, height * figure.get_figheight() / figure.get_figwidth(), height)
    area = box(272_400.0, 5_011_800.0, 273_600.0, 5_012_200.0)
    axes = map_sheets.base_map(figure, rect, frame, epsg=32647, areas=[("Tsagaan Del", area)])
    (name,) = [text for text in axes.texts if text.get_text() == "Tsagaan Del"]
    figure.canvas.draw()
    extent = name.get_window_extent(figure.canvas.get_renderer())
    (x0, y0), (x1, y1) = axes.transData.inverted().transform(extent.get_points())
    under = box(x0 + 20.0, y0 + 5.0, x1 - 20.0, y1 - 5.0).exterior
    elsewhere = Point(274_000.0, 5_010_800.0).buffer(100.0).exterior
    line = MultiLineString([under, elsewhere])
    assert under.length > elsewhere.length

    assert map_sheets.label_lines(axes, line, "w 0.25", colour="#202020", frame=frame, most=1) == 1
    assert _overlapping(axes) == []
    (label,) = [text for text in axes.texts if text.get_text() == "w 0.25"]
    assert elsewhere.distance(Point(*label.get_position())) < 1.0
    assert map_sheets.label_lines(axes, under, "3", colour="#202020", frame=frame) == 1
    assert "3" in [text.get_text() for text in axes.texts]


def test_a_long_key_under_the_panels_keeps_its_names_whole_and_clear_of_footer_and_ticks():
    from matplotlib.patches import Patch

    figure = _sheet()
    grid = figure.add_gridspec(1, 3, left=0.07, right=0.97, top=0.76, bottom=0.2)
    panels = [figure.add_subplot(grid[0, index]) for index in range(3)]
    for axes in panels:
        axes.set_xlabel("chargeability (mV/V)")
    # Thirty lithologies of a logged hole, two of them alike in their first forty letters.
    names = [f"Fresh granodiorite, jointed with local broken zones, unit {i}" for i in range(30)]
    map_sheets.footer(figure, "21 runs, listed on the summary | generated 2026-12-04")
    map_sheets.key_under(figure, [Patch(label=name) for name in names], grid, x=0.07)
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    to_figure = figure.transFigure.inverted()
    legend = figure.legends[0]
    shown = [text.get_text().replace("\n", " ") for text in legend.get_texts()]
    key = legend.get_window_extent(renderer).transformed(to_figure)
    assert shown == names
    assert key.y0 >= map_sheets.KEY_FLOOR - 1e-3
    assert key.x1 <= map_sheets.RIGHT_MARGIN + 1e-3
    assert all(axes.get_tightbbox(renderer).transformed(to_figure).y0 > key.y1 for axes in panels)


@pytest.mark.parametrize(
    ("low", "high", "rect", "size"),
    [
        (5.0, 20000.0, (0.1, 0.5, 0.12, 0.012), 6.0),
        # Nergui Undur's Fe bar of Sant, under a third of a power of ten: its labels, evenly
        # spaced by the axis's fallback, ran together ('40,00045,000', documents re-audit of 5
        # December 2026).
        (14000.0, 48000.0, (0.08, 0.1, 0.238, 0.012), 5.5),
        (14500.0, 29000.0, (0.08, 0.1, 0.238, 0.012), 5.5),
        (14000.0, 26000.0, (0.08, 0.1, 0.12, 0.012), 5.5),
    ],
)
def test_a_logarithmic_bar_labels_only_the_steps_its_length_has_room_for(low, high, rect, size):
    figure = _sheet()
    bar = map_sheets.ramp_bar(figure, _scale(low, high), rect, title="", size=size, horizontal=True)
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    labels = [label for label in bar.get_xticklabels() if label.get_text()]
    boxes = sorted((label.get_window_extent(renderer) for label in labels), key=lambda b: b.x0)
    assert len(labels) >= 2
    assert all(left.x1 <= right.x0 for left, right in itertools.pairwise(boxes))
    assert all(low <= value <= high for value in bar.xaxis.get_majorticklocs())


@pytest.mark.parametrize(("low", "high"), [(50.0, 20000.0), (25.0, 400.0), (91.0, 99.0)])
def test_a_drill_logs_upright_labels_take_a_lines_height_each(low, high):
    """A drill log's element panel turns its labels upright at 5 points. Measured by their
    width, as if they lay along the axis, the labels with their thousands separated left
    Nergui Undur's S panel of DTDH2601 only '100' and '10,000'; upright, each needs only a
    line's height, so every power of ten in the range keeps its label."""
    figure = _sheet()
    axes = figure.add_axes((0.3, 0.2, 0.065, 0.6))
    axes.set_xscale("log")
    axes.set_xlim(low, high)
    axes.tick_params(axis="x", labelsize=5, labelrotation=90)
    map_sheets.plain_log_ticks(axes.xaxis, low, high)
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    labels = [label for label in axes.get_xticklabels() if label.get_text()]
    boxes = sorted((label.get_window_extent(renderer) for label in labels), key=lambda b: b.x0)
    assert len(labels) >= 2
    assert all(left.x1 <= right.x0 for left, right in itertools.pairwise(boxes))
    values = axes.xaxis.get_majorticklocs()
    assert all(low <= value <= high for value in values)
    assert {10.0**power for power in range(-1, 6) if low <= 10.0**power <= high} <= set(values)


def test_a_linear_bar_prints_its_values_with_no_multiplier_set_apart():
    figure = _sheet()
    bar = map_sheets.ramp_bar(
        figure, _scale(0.0, 1e-6, normalization="linear"), (0.1, 0.5, 0.3, 0.012), title="",
        size=6, horizontal=True,
    )  # fmt: skip
    figure.canvas.draw()
    assert bar.xaxis.get_offset_text().get_text() == ""
    # Each value in plain figures, without an exponent, which reads on a sheet as an error.
    labels = [label.get_text() for label in bar.get_xticklabels() if label.get_text()]
    assert len(labels) >= 3 and not any("e" in label for label in labels)
    assert any(label.startswith("0.0000") and float(label) > 0 for label in labels)
    # Large values are written with their thousands separated, as the tables write them.
    figure = _sheet()
    bar = map_sheets.ramp_bar(
        figure, _scale(-200000.0, 400000.0, normalization="linear"), (0.1, 0.5, 0.012, 0.3),
        title="",
    )  # fmt: skip
    figure.canvas.draw()
    labels = [label.get_text() for label in bar.get_yticklabels() if label.get_text()]
    assert "160,000" in labels and "−160,000" in labels
    assert all(re.fullmatch(r"0|−?\d{1,3}(,\d{3})*", label) for label in labels)


def _scale(low: float, high: float, *, normalization: Literal["linear", "log"] = "log"):
    from mining_pipeline.products import color_ramps

    style = color_ramps.QuantityStyle("value", "geochemistry", normalization, unit="ppm")
    return color_ramps.ColorScale(style, low, high, low, high, "test", 2, 0)


def test_notes_too_long_for_their_column_are_set_smaller_never_cut_short():
    figure = _sheet()
    notes = [
        f"Note {index}: " + "a caveat that must stay whole on the sheet " * 3 for index in range(9)
    ]
    left = map_sheets.wrapped(figure, notes, x=0.1, y=0.6, width=60, bottom=0.3, size=7.5)
    drawn = " ".join(text.get_text() for text in _texts(figure))
    assert left == []
    assert "..." not in drawn
    assert all(f"Note {index}:" in drawn for index in range(9))
    assert min(text.get_fontsize() for text in _texts(figure)) >= map_sheets.SMALLEST_NOTE_SIZE


def test_notes_that_no_size_can_hold_are_named_and_returned_not_dropped():
    figure = _sheet()
    notes = [f"Note {index}: " + "words " * 80 for index in range(12)]
    left = map_sheets.wrapped(figure, notes, x=0.1, y=0.4, width=50, bottom=0.3, size=7.5)
    drawn = [text.get_text() for text in _texts(figure)]
    assert left
    assert drawn[-1] == f"{len(left)} further notes did not fit here."
    assert all("..." not in line for line in drawn)


def test_a_web_address_is_never_broken_and_too_long_for_the_column_stands_alone_on_its_line():
    """Audit L9 of 5 December 2026: a web address broken after 'https://' or at a slash cannot
    be copied whole from the PDF. One that does not fit the rest of a line starts the next; one
    longer than a line stands alone on it, set smaller to keep the column's width."""

    address = (
        "https://asterweb.jpl.nasa.gov/content/03_data/04_Documents/ASTER%20QA%20Plan%20v2.0.pdf"
    )
    lines = map_sheets.wrap_note(
        f"Quality screening applied as the QA plan sets out; {address}.", 40
    )
    assert f"{address}." in lines
    assert all(len(line) <= 40 for line in lines if address not in line)
    short = "https://example.org/a-long-name/v2"
    lines = map_sheets.wrap_note(f"{'word ' * 6}see {short} for the method.", 40)
    assert any(short in line for line in lines)
    assert all(len(line) <= 40 and not line.endswith(("//", "/", "-")) for line in lines)
    # A path is not an address: it still breaks after a slash when too long for its line.
    path = "phases/11/scientific/package/rasters/a_long_raster_name.tif"
    assert all(len(line) <= 40 for line in map_sheets.wrap_note(f"Read from {path}.", 40))

    # The satellite sheets' side column: 70 characters at 6.8 points.
    note = (
        "Quality screening applied: ASTER first-plane good category and second-plane per-band "
        f"good-from-good-input code; {address}."
    )
    for width, smallest in ((70, False), (40, True)):
        figure = _sheet()
        map_sheets.wrapped(figure, [note], x=0.1, y=0.6, width=width, bottom=0.3, size=6.8)
        texts = _texts(figure)
        (alone,) = [text for text in texts if text.get_text() == f"{address}."]
        prose = [text for text in texts if text is not alone]
        assert all(text.get_fontsize() == 6.8 for text in prose)
        if smallest:
            assert alone.get_fontsize() == map_sheets.SMALLEST_NOTE_SIZE
        else:
            assert map_sheets.SMALLEST_NOTE_SIZE < alone.get_fontsize() < 6.8
            column = max(map_sheets._drawn_width_in(text) for text in prose)
            assert map_sheets._drawn_width_in(alone) <= column * 1.03


def test_a_table_heading_too_wide_for_its_column_wraps_rather_than_being_cut():
    figure = _sheet()
    rows = [("Logged hole", "Named as logged"), ("DTDH2601", "80%")]
    sheet_tables.table(figure, rows, x=0.04, y=0.6, widths=(0.08, 0.045), size=6.4)
    printed = [text.get_text() for text in _texts(figure)]
    assert "..." not in " ".join(printed)
    assert any(text.replace("\n", " ") == "Named as logged" for text in printed)


def test_a_table_that_wraps_keeps_every_value_whole_and_its_rows_apart():
    figure = _sheet()
    # The drillhole summary's cell: each instrument held together by no-break spaces.
    instruments = [item.replace(" ", "\xa0") for item in ("Bruker 219.4", "Vanta 801119 21",
                                                           "Vanta 804716 80")]  # fmt: skip
    pxrf = "; ".join(instruments)
    rows = [
        ("Hole", "Core pXRF (m read)", "Rock class (composites)"),
        ("DTDH2601", pxrf, "granitoid 21, skarn 0, a class with a long name 4"),
        ("DTDH2602", "Vanta 801119 284.2", "granitoid 93\nskarn 60"),
    ]
    bottom = sheet_tables.table(figure, rows, x=0.04, y=0.8, widths=(0.07, 0.09, 0.08), size=6.6)
    printed = [text.get_text() for text in _texts(figure)]
    assert "..." not in " ".join(printed)
    # A long value wraps to its column, and only between the instruments it lists.
    wrapped = next(text for text in printed if text.startswith("Bruker"))
    assert "\n" in wrapped
    lines = wrapped.split("\n")
    assert [part.rstrip(";") for line in lines for part in line.split("; ")] == instruments
    long = next(text for text in printed if text.startswith("granitoid 21"))
    assert long.count("\n") >= 1 and long.replace("\n", " ") == rows[1][2]
    # A line the value starts itself stays a line of its own.
    assert "granitoid 93\nskarn 60" in printed
    # The next row starts below the lines of the first and the gap set after a wrapped row.
    second = next(text for text in _texts(figure) if text.get_text() == "DTDH2602")
    first = next(text for text in _texts(figure) if text.get_text() == "DTDH2601")
    tallest = max(text.count("\n") + 1 for text in (wrapped, long))
    line = sheet_tables.table_line(6.6)
    drop = first.get_position()[1] - second.get_position()[1]
    assert tallest >= 3
    assert drop == pytest.approx((tallest + sheet_tables.WRAPPED_ROW_GAP) * line)
    assert bottom < second.get_position()[1]
    set_rows = sheet_tables.table_rows(rows, widths=(0.07, 0.09, 0.08), size=6.6)
    assert 0.8 - bottom == pytest.approx(sheet_tables.table_height(set_rows, size=6.6))


def test_a_table_of_single_lines_is_set_a_line_apart_without_gaps():
    figure = _sheet()
    rows = [("Hole", "Depth m"), ("DTDH2601", "253"), ("DTDH2602", "489.3"), ("ZHDH2601", "109.4")]
    bottom = sheet_tables.table(figure, rows, x=0.04, y=0.8, widths=(0.1, 0.1), size=6.4)
    line = sheet_tables.table_line(6.4)
    heights = [text.get_position()[1] for text in _texts(figure) if text.get_position()[0] == 0.04]
    assert heights[0] - heights[1] == pytest.approx((1 + sheet_tables.HEADING_GAP) * line)
    assert [a - b for a, b in itertools.pairwise(heights[1:])] == pytest.approx([line, line])
    assert heights[-1] - bottom == pytest.approx(line)


def test_a_value_with_no_space_wider_than_its_column_is_broken_inside_it_not_cut():
    figure = _sheet()
    path = "phases/11/scientific/package/rasters/a_long_raster_name.tif"
    sheet_tables.table(figure, [("Folder", "Files"), (path, "3")], x=0.04, y=0.8,
                       widths=(0.06, 0.04), size=6.4)  # fmt: skip
    (cell,) = [text.get_text() for text in _texts(figure) if text.get_text().startswith("phases")]
    room = 0.06 * map_sheets.SHEET_SIZE_IN[0] - sheet_tables.TABLE_GUTTER_PT / 72
    assert cell.count("\n") >= 2 and cell.replace("\n", "") == path
    assert all(package_frame.text_width_in(line, 6.4) <= room for line in cell.split("\n"))
    # It breaks after a separator where one lies far enough along a line.
    assert all(line.endswith(("/", "_")) for line in cell.split("\n")[:-1])


def test_a_table_is_paged_by_the_height_its_rows_take():
    rows = [("Line", "Set aside")] + [
        (f"L{index}", "2 M outlier" if index % 3 else "1 M outlier, 12 low voltage, 12 R outlier")
        for index in range(12)
    ]
    widths, size = (0.05, 0.08), 6.4
    line = sheet_tables.table_line(size)
    room = line * (1 + sheet_tables.HEADING_GAP + 8)
    pages = sheet_tables.table_pages(rows, widths=widths, size=size, room=room)
    heading = sheet_tables.table_rows(rows[:1], widths=widths, size=size)
    assert [row[0] for page in pages for row in page] == [row[0] for row in rows[1:]]
    assert all(sheet_tables.table_height([*heading, *page], size=size) <= room for page in pages)
    # A row of two lines takes the room of more than two of one, so fewer than eight fit.
    assert all(len(page) < 8 for page in pages) and len(pages) >= 2
    # The first page may be given less room than the rest.
    first = sheet_tables.table_pages(rows, widths=widths, size=size, room=room, first=room / 2)
    assert len(first[0]) < len(pages[0])
    assert sheet_tables.table_pages([("Line", "Set aside")], widths=widths, size=size,
                                  room=room) == [[]]  # fmt: skip


def test_a_number_on_an_axis_or_a_contour_is_written_in_plain_figures_with_separators():
    assert map_sheets.plain_number(1e6) == "1,000,000"
    assert map_sheets.plain_number(250000.0) == "250,000"
    assert map_sheets.plain_number(1250) == "1,250"
    assert map_sheets.plain_number(50) == "50"
    assert map_sheets.plain_number(0.0005) == "0.0005"
    assert map_sheets.plain_number(1.5e-7) == "0.00000015"
    assert map_sheets.plain_number(0.30000000000000004) == "0.3"
    assert map_sheets.plain_number(0.0) == "0"
    assert map_sheets.tick_label(-180000.0) == "−180,000"
    assert map_sheets.tick_label(12345.6, digits=2) == "12,000"
    figure = _sheet()
    axes = figure.add_axes((0.1, 0.1, 0.5, 0.5))
    axes.set_xlim(0, 300000)
    map_sheets.plain_ticks(axes.xaxis)
    figure.canvas.draw()
    labels = [label.get_text() for label in axes.get_xticklabels() if label.get_text()]
    assert "100,000" in labels and not any(text.isdigit() and len(text) >= 4 for text in labels)


def test_a_small_panel_carries_its_coordinates_and_a_scale_bar():
    figure = _sheet()
    frame = (670000.0, 688000.0, 5443000.0, 5461000.0)
    axes = map_sheets.base_map(
        figure, (0.1, 0.1, 0.2, 0.3), frame, epsg=32649, labels=False, furniture="panel"
    )
    figure.canvas.draw()
    eastings = [label.get_text() for label in axes.get_xticklabels() if label.get_text()]
    assert 2 <= len(eastings) <= 5
    assert all(text.endswith(" E") for text in eastings)
    assert axes.get_xlabel() == ""
    assert any(text.get_text().endswith("km") for text in axes.texts)


def test_a_line_whose_id_names_it_a_line_is_not_called_line_twice():
    from mining_pipeline.products.ip_package_outputs import line_title

    assert line_title("Line-1") == "Line-1"
    assert line_title("BT-1B-03") == "Line BT-1B-03"


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("11/8/2026 9:16:53 PM", "2026-11-08 21:16"),
        ("11/20/2026 8:19:56 PM", "2026-11-20 20:19"),
        ("9/30/2026  12:52:25 PM", "2026-09-30 12:52"),
        ("2025-08-18T10:53:16", "2025-08-18 10:53"),
        ("today", ""),
        ("", ""),
    ],
)
def test_a_receiver_file_s_own_time_reads_as_one_unambiguous_date(written, read):
    from mining_pipeline.core.ip.survey import file_time

    assert file_time(written) == read


def test_the_threshold_note_names_only_the_marks_drawn_for_it():
    from mining_pipeline.products.ip_section_display import ThresholdMarks, threshold_words

    what = "the run's chargeable threshold"
    drawn = threshold_words(8.0, ThresholdMarks(contour=True, mark=True), what)
    above = threshold_words(8.0, ThresholdMarks(above=True), what)
    assert drawn.startswith("dashed contour and dashed mark on the colour bar: 8.0 mV/V")
    assert "dashed" not in above
    assert "lies above every value drawn" in above


def test_hole_pages_follow_the_holes_in_area_and_number_order():
    from mining_pipeline.core.datasets.values import natural_key

    register = ["ZHDH2601", "DTDH2602", "DTDH2603", "DTDH2601", "DH-3694-10", "DH-3694-9"]
    assert sorted(register, key=natural_key) == [
        "DH-3694-9", "DH-3694-10", "DTDH2601", "DTDH2602", "DTDH2603", "ZHDH2601",
    ]  # fmt: skip


def test_core_pxrf_is_drawn_down_the_hole_with_a_break_where_nothing_was_measured():
    from mining_pipeline.products.model_check_sheets import composite_steps

    rows = pd.DataFrame(
        {"from_m": [30.0, 32.0, 84.0], "to_m": [32.0, 34.0, 86.0], "value_ppm": [900, 1100, 6000]}
    )
    values, depths = composite_steps(rows)
    gap = int(np.flatnonzero(np.isnan(values))[0])
    assert list(depths[:gap]) == [30.0, 32.0, 32.0, 34.0]
    assert list(values[gap + 1 :]) == [6000.0, 6000.0]


def test_crossing_marks_shrink_as_their_number_grows():
    from mining_pipeline.products.geology_sheets import crossing_marker_size

    assert crossing_marker_size(200) == 1.6
    assert crossing_marker_size(12648) < 0.6
    assert crossing_marker_size(10**7) == 0.5


def test_a_source_outside_the_archive_names_no_folder_of_the_machine_that_drew_it():
    from mining_pipeline.products.package_outputs import _shown

    for path in (
        "C:/MINING_PIPELINE_WORK/nergui_undur/specs/nu_deposit_maps.json",
        "C:/MINING_PIPELINE_REMOTE/mining-pipeline/config/drilling/bt1.json",
    ):
        shown = _shown(path)
        assert "MINING_PIPELINE" not in shown
        assert ":" not in shown
    assert _shown("C:/MINING_PIPELINE_REMOTE/mining-pipeline/config/drilling/bt1.json") == (
        "mining-pipeline/config/drilling/bt1.json"
    )


def test_a_fitted_heading_stays_on_the_page_the_pdf_draws(tmp_path):
    import pypdfium2 as pdfium

    from mining_pipeline.products.package_pages import table_pages

    title = (
        "Nudengiin Khar - Nogoon Tolgoi: deposit bodies the deposit-body trenches test (run "
        "nkh-drill-nogoon-tolgoi-tradeoff2-20261204-r1)"
    )
    figure = table_pages(title, [("A", 1, "a")], [{"a": "x"}], size=6.0)[0]
    figure.savefig(tmp_path / "page.pdf")
    page = pdfium.PdfDocument(tmp_path / "page.pdf")[0]
    text = page.get_textpage()
    width, _height = page.get_size()
    assert max(text.get_charbox(index)[2] for index in range(text.count_chars())) < width


def test_a_threshold_the_run_did_not_record_is_said_to_be_missing_not_printed_as_nan():
    from mining_pipeline.products.ip_section_display import ThresholdMarks, threshold_words

    words = threshold_words(math.nan, ThresholdMarks(), "the run's chargeable threshold")
    assert "nan" not in words
    assert "not recorded" in words


def test_a_value_of_information_of_nothing_says_why_beside_its_zero():
    from mining_pipeline.products.hole_value import (
        NO_CHOICE_CHANGED,
        information_usd,
        rig_time_words,
    )

    assert information_usd(0.0) == f"USD 0 ({NO_CHOICE_CHANGED})"
    assert information_usd(22632.0) == "USD 22,632"
    assert information_usd(1.0e4, millions=True) == f"USD 0.0 M ({NO_CHOICE_CHANGED})"
    assert information_usd(None) == "not valued"
    timed = {"days": 4.0, "days_low": 2.8, "days_high": 4.9, "shifts": 8.1,
             "move_days": 0.0, "move_days_low": 0.0, "move_days_high": 0.0,
             "beyond_measured_depth": False}  # fmt: skip
    words = rig_time_words({"C1300": timed})
    assert "0.0 (0.0-0.0)" not in words.split("drilling")[1]
    assert "moving within the shift the move began in" in words


def test_a_target_worth_nothing_in_most_outcomes_says_so_rather_than_a_range_of_zeros():
    from mining_pipeline.products.drill_package_outputs import value_words

    words = value_words(
        {
            "target_tested": "IP3D-01",
            "target_value_mean_usd": 3.7e6,
            "target_value_p10_usd": 0.0,
            "target_value_p90_usd": 0.0,
            "value_of_information_usd": 1.2e5,
            "hole_cost_usd": 2.0e4,
        }
    )
    assert "0.0-0.0" not in words
    assert "P10 and P90 both USD 0.0 M" in words


def test_a_coordinate_label_that_would_run_past_the_maps_corner_is_left_off():
    """Buduunkhad's zonation maps and Nergui Undur's deposit, geology, IP and magnetics maps set
    their top northing, centred on its grid line 60 m below the frame, into the sheet's subtitle
    or across the first easting at the corner (documents audit of 5 December 2026). Such a line
    is drawn unlabelled; every label written lies along the map's own side."""

    figure = _sheet()
    frame = (320_600.0, 323_700.0, 5_089_850.0, 5_093_560.0)
    axes = map_sheets.base_map(figure, (0.05, 0.09, 0.5, 0.8), frame, epsg=32647, labels=False)
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    side = axes.get_window_extent(renderer)
    northings = [label for label in axes.get_yticklabels() if label.get_text()]
    eastings = [label for label in axes.get_xticklabels() if label.get_text()]
    assert "5093500 N" not in [label.get_text() for label in northings]
    assert {"5090000 N", "5093000 N"} <= {label.get_text() for label in northings}
    for label in northings:
        box = label.get_window_extent(renderer)
        assert side.y0 - 0.5 <= box.y0 and box.y1 <= side.y1 + 0.5, label.get_text()
    for label in eastings:
        box = label.get_window_extent(renderer)
        assert side.x0 - 0.5 <= box.x0 and box.x1 <= side.x1 + 0.5, label.get_text()
    # The grid lines themselves are all drawn.
    assert len(axes.get_yticks()) == 8


@pytest.mark.parametrize("shape", ["band plan", "full map"])
def test_a_scale_bar_keeps_its_numbers_inside_the_map_and_on_its_ground(shape):
    """The line sheets' plans, 0.7 in high, set the scale bar's "0" and "500 m" across the
    plan's bottom edge (Nergui Undur's line sheets, documents audit of 5 December 2026): the
    bar was placed by shares of the frame and its numbers in points. Its numbers lie inside the
    map and on its white ground however low the map."""

    from matplotlib.patches import Rectangle

    figure = _sheet()
    if shape == "band plan":
        rect = (0.6, 0.8, 3.2 / 11.69, 0.7 / 8.27)
        frame = (679_000.0, 679_000.0 + 2_300.0, 5_456_000.0, 5_456_000.0 + 2_300.0 * 0.7 / 3.2)
        size = 5.0
    else:
        rect = (0.05, 0.09, 0.5, 0.8)
        frame = (320_600.0, 323_700.0, 5_089_850.0, 5_093_560.0)
        size = 7.0
    axes = figure.add_axes(rect)
    axes.set_xlim(*frame[:2])
    axes.set_ylim(*frame[2:])
    axes.set_aspect("equal", adjustable="box", anchor="NW")
    map_sheets.scale_bar(axes, frame, size=size)
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    side = axes.get_window_extent(renderer)
    ground = max(
        (child for child in axes.patches if isinstance(child, Rectangle)),
        key=lambda patch: patch.get_window_extent(renderer).width,
    ).get_window_extent(renderer)
    numbers = [text for text in axes.texts if text.get_gid() == sheet_labels.FURNITURE]
    assert [text.get_text() for text in numbers][0] == "0" and len(numbers) == 2
    for text in numbers:
        box = text.get_window_extent(renderer)
        assert side.x0 <= box.x0 and box.x1 <= side.x1 and side.y0 <= box.y0, text.get_text()
        assert ground.x0 <= box.x0 and box.x1 <= ground.x1 and ground.y0 <= box.y0
        assert box.y1 <= ground.y1


def _name_boxes(axes, name: str) -> list:
    from matplotlib.text import Text
    from shapely.geometry import box

    figure = axes.figure
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    found = []
    for text in axes.texts:
        if text.get_text() != name:
            continue
        corners = Text.get_window_extent(text, renderer).get_points()
        (x0, y0), (x1, y1) = axes.transData.inverted().transform(corners)
        found.append(box(x0, y0, x1, y1))
    return found


def test_an_area_of_parts_apart_is_named_beside_each_of_them():
    """Buduunkhad's BT-5 has five parts up to 3 km apart and was named once, above the box round
    all of them, 1-2 km from four of them (documents audit of 5 December 2026); then three parts
    some 200 m apart at its north-west shared one name 1 km from two of them (the re-audit of
    5 December 2026). Each part apart from the others is named beside itself, and parts that
    nearly touch on the page, reading as one shape, are named once."""

    from shapely.geometry import MultiPolygon, Point

    figure = _sheet()
    frame = (314_500.0, 324_000.0, 5_089_000.0, 5_098_000.0)
    rect = (0.05, 0.09, 0.5, 0.8)
    # Three parts 200-250 m apart at the north-west, some ten points on the page at this scale
    # of about 22 m a point; two 20 m apart 2 km south-east of them.
    north_west = [Point(315_200, 5_096_700).buffer(300), Point(315_900, 5_096_000).buffer(450),
                  Point(316_550, 5_095_500).buffer(250)]  # fmt: skip
    south_east = [Point(318_000, 5_094_000).buffer(500), Point(319_000, 5_094_000).buffer(480)]
    area = MultiPolygon([*north_west, *south_east])
    axes = map_sheets.base_map(
        figure, rect, frame, epsg=32647, areas=[("BT-5", area)], labels=False
    )
    sheet_labels.name_areas(axes, [("BT-5", area)], colour=map_sheets.AREA_COLOUR)
    names = _name_boxes(axes, "BT-5")
    assert len(names) == 4
    # Each part apart has a name beside it, nearer it than any other part, at most about 18
    # points away.
    for part in north_west:
        name = min(names, key=part.distance)
        assert part.distance(name) < 400.0
        others = [other for other in [*north_west, *south_east] if other is not part]
        assert part.distance(name) < min(other.distance(name) for other in others)
    assert sum(min(part.distance(name) for part in south_east) < 400.0 for name in names) == 1
    assert _overlapping(axes) == []


def test_two_areas_names_are_each_nearer_its_own_outline_than_the_others():
    """Buduunkhad's BT-4 was named under its outline and BT-1 over its own, 150 m below, so the
    two names read as a pair between two outlines (documents audit of 5 December 2026). Each
    name stands where it is nearer its own outline than any other area's."""

    from shapely.geometry import LineString, Point

    figure = _sheet()
    frame = (314_500.0, 324_000.0, 5_089_000.0, 5_098_000.0)
    rect = (0.05, 0.09, 0.5, 0.8)
    # BT-1's outline 280 m under BT-4's, and a line over BT-4 that keeps its name off its top.
    areas = [
        ("BT-4", Point(321_650, 5_094_400).buffer(320)),
        ("BT-1", Point(321_900, 5_092_600).buffer(1_200)),
    ]
    axes = map_sheets.base_map(figure, rect, frame, epsg=32647, areas=areas, labels=False)
    above = LineString([(320_000.0, 5_094_800.0), (323_500.0, 5_094_800.0)])
    map_sheets.draw_lines(axes, above, colour="#7a0019", width=1.0)
    sheet_labels.name_areas(axes, areas, colour=map_sheets.AREA_COLOUR)
    # Nearer its own box by more than four points, some 100 m at this scale of 22 m a point.
    for name, area in areas:
        (written,) = _name_boxes(axes, name)
        own = written.distance(area.envelope)
        others = [other.envelope for other_name, other in areas if other_name != name]
        assert all(written.distance(other) > own + 100.0 for other in others), name
    assert _overlapping(axes) == []


def test_a_peaks_number_stands_beside_its_star_and_a_lines_value_clear_of_both():
    """Buduunkhad's proximity-index map wrote a contour's value, 0.183, over high 3's star, and
    Nudengiin Khar's put star 2 on Nogoon Tolgoi's name (documents audit of 5 December 2026).
    A star's number is set beside it, clear of the star, without a leader line; a star drawn to
    be kept clear of (``sheet_labels.KEPT_CLEAR``) keeps a line's value written later off it."""

    from matplotlib.text import Text
    from shapely.geometry import LineString

    figure = _sheet()
    frame = (271_000.0, 275_000.0, 5_010_000.0, 5_014_000.0)
    rect = (0.05, 0.1, 0.6 * figure.get_figheight() / figure.get_figwidth(), 0.6)
    axes = map_sheets.base_map(figure, rect, frame, epsg=32647, labels=False)
    peak = (273_000.0, 5_012_000.0)
    number = sheet_labels.Label(*peak, "3", {"fontweight": "bold"}, mark_pt=5.0)
    sheet_labels.place(axes, [number], size=7.5, zorder=7)
    (star,) = axes.plot(*peak, marker="*", ms=10.0, color="white", mec="black", mew=0.7,
                        zorder=7, gid=sheet_labels.KEPT_CLEAR)  # fmt: skip
    # A contour whose only part runs north through the star, its middle on it, clear of the
    # number to the star's right.
    line = LineString([(peak[0], 5_011_000.0), (peak[0], 5_013_000.0)])
    assert map_sheets.label_lines(axes, line, "0.183", colour="#202020", frame=frame) == 1
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    mark = star.get_window_extent(renderer)
    (written,) = [text for text in axes.texts if text.get_text() == "3"]
    assert written.arrow_patch is None
    assert not Text.get_window_extent(written, renderer).overlaps(mark)
    (value,) = [text for text in axes.texts if text.get_text() == "0.183"]
    assert not value.get_window_extent(renderer).overlaps(mark)
    assert _overlapping(axes) == []


def test_a_lines_value_never_covers_a_mark_kept_clear_even_where_it_has_no_other_place():
    """Nergui Undur's magnetics wrote the values of the index contours ringing anomaly GN-008
    over the pick's triangle on Urtiin Gol's sheets (documents audit of 5 December 2026): every
    place along so small a loop covers the pick, and the fallback that keeps a line's label
    wrote it there all the same; then a "0" set against the pick's side read with the triangle
    as one sign. A line's value may go over a word where it has no clear place, never over a
    mark kept clear nor within its own height of one; a loop that cannot keep that far is left
    unlabelled, its value read from the index lines beside it."""

    from shapely.geometry import Point

    figure = _sheet()
    frame = (271_000.0, 275_000.0, 5_010_000.0, 5_014_000.0)
    rect = (0.05, 0.1, 0.6 * figure.get_figheight() / figure.get_figwidth(), 0.6)
    axes = map_sheets.base_map(figure, rect, frame, epsg=32647, labels=False)
    pick = (273_000.0, 5_012_000.0)
    axes.plot(*pick, marker="^", ms=6.0, mfc="white", mec="black", linestyle="none", zorder=7,
              gid=sheet_labels.KEPT_CLEAR)  # fmt: skip
    # About 250 m round, long enough to be labelled; each of its places lies within 40 m of the
    # pick, under a value some 150 m wide.
    loop = Point(pick).buffer(40.0).exterior
    assert map_sheets.label_lines(axes, loop, "-100", colour="#202020", frame=frame) == 0
    # Round 80 m, a "0" fits beside the triangle, a pixel or two from it.
    beside = Point(pick).buffer(80.0).exterior
    assert map_sheets.label_lines(axes, beside, "0", colour="#202020", frame=frame) == 0
    # The scale bar writes its own "0"; a line's value is written on a pale ground.
    assert not [text for text in axes.texts if text.get_bbox_patch() is not None]
    # A wider loop has places clear of the pick, and keeps its label a letter's height off it.
    wider = Point(pick).buffer(400.0).exterior
    assert map_sheets.label_lines(axes, wider, "-200", colour="#202020", frame=frame) == 1
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    (value,) = [text for text in axes.texts if text.get_text() == "-200"]
    (mark,) = sheet_labels.kept_clear_extents(axes, renderer)
    height = 6.0 * figure.dpi / 72.0
    assert not value.get_bbox_patch().get_window_extent(renderer).overlaps(mark.padded(height))


@pytest.mark.parametrize(
    ("value", "written"),
    [(1.48e-05, "0.0000148"), (1e-05, "0.00001"), (0.034, "0.034"), (2.5, "2.50"),
     (15238, "15,238")],
)  # fmt: skip
def test_a_small_value_is_written_in_decimals_not_as_an_exponent(value, written):
    assert map_sheets.format_value(value) == written


@pytest.mark.parametrize(
    ("value", "written"),
    [(6.2, "6 ha"), (0.36, "0.36 ha"), (0.044, "0.044 ha"), (1234.0, "1,234 ha")],
)
def test_an_area_under_a_hectare_is_not_written_as_nothing(value, written):
    assert map_sheets.hectares(value) == written


def _first_place(axes, renderer, point, text: str, size: float, weight: str = "normal"):
    """The box :func:`sheet_labels.place` first tries for ``text`` beside ``point`` (data
    units): its letters from 3.5 points right of it, 3 up, with their white edge all round, in
    display units."""

    from matplotlib.text import Text

    pixels = axes.figure.dpi / 72.0
    edge = sheet_labels.HALO_PT * pixels
    probe = axes.text(0.0, 0.0, text, fontsize=size, fontweight=weight)
    box = Text.get_window_extent(probe, renderer)
    probe.remove()
    x, y = axes.transData.transform(point)
    left, middle = x + 3.5 * pixels - edge, y + 3.0 * pixels
    width, height = box.width + 2 * edge, box.height + 2 * edge
    return left, middle - height / 2, left + width, middle + height / 2


def test_a_name_keeps_a_space_from_a_word_written_just_above_it():
    """Altan Jim's AJDH-EX01 section set AJDH-DB02's name just under the depth 200 along the
    hole (documents re-audit of 5 December 2026): the two boxes met, and their white edges ran
    the letters together. A name now keeps a space from a word above or below it."""

    from matplotlib.text import Text

    figure = _sheet()
    axes = figure.add_axes((0.1, 0.1, 0.4, 0.4))
    axes.set_xlim(0, 100)
    axes.set_ylim(0, 100)
    renderer = figure.canvas.get_renderer()
    pixels = figure.dpi / 72.0
    text = "AJDH-DB02 (19 m off)"
    x0, _y0, _x1, y1 = _first_place(axes, renderer, (50.0, 50.0), text, 6.0)
    # A word whose box sits a fifth of a point above the first place tried.
    x, y = axes.transData.inverted().transform((x0, y1 + 0.2 * pixels))
    word = axes.text(x, y, "200", fontsize=5.0, va="bottom")
    sheet_labels.place(axes, [sheet_labels.Label(50.0, 50.0, text)], size=6.0, avoid_drawn=True)
    figure.canvas.draw()
    (name,) = [item for item in axes.texts if item is not word]
    a, b = Text.get_window_extent(name, renderer), Text.get_window_extent(word, renderer)
    beside = max(b.x0 - a.x1, a.x0 - b.x1) > 0
    above_or_below = max(b.y0 - a.y1, a.y0 - b.y1)
    # Its letters stand nearly two points clear of the word's: a space and its white edge.
    assert beside or above_or_below >= 1.9 * pixels


def test_a_name_keeps_off_the_band_a_thick_line_covers():
    """A hole's trace is drawn 2 points wide in a 3.4-point black edge: Altan Jim's AJDH-EX01
    section set IP3D-02 against AJDH-DB03's projected trace, clear of its course by more than the
    reach a name keeps from a line but within the band the trace covers (documents re-audit of
    5 December 2026). A name now keeps off that band."""

    import matplotlib.patheffects as pe
    from matplotlib.text import Text

    figure = _sheet()
    axes = figure.add_axes((0.1, 0.1, 0.4, 0.4))
    axes.set_xlim(0, 100)
    axes.set_ylim(0, 100)
    renderer = figure.canvas.get_renderer()
    pixels = figure.dpi / 72.0
    _x0, _y0, x1, _y1 = _first_place(axes, renderer, (40.0, 50.0), "IP3D-02", 6.5, "bold")
    # A trace 1.55 points right of the first place tried: past the 1.5-point reach of a line's
    # course, within the 1.7 points either side its black edge covers.
    x, _ = axes.transData.inverted().transform((x1 + 1.55 * pixels, 0.0))
    axes.plot([x, x], [0.0, 100.0], lw=2.0,
              path_effects=[pe.withStroke(linewidth=3.4, foreground="black")])  # fmt: skip
    name = sheet_labels.Label(40.0, 50.0, "IP3D-02", {"fontsize": 6.5, "fontweight": "bold"})
    sheet_labels.place(axes, [name], size=6.0, avoid_drawn=True)
    figure.canvas.draw()
    (item,) = axes.texts
    box = Text.get_window_extent(item, renderer)
    course = axes.transData.transform((x, 0.0))[0]
    # The name's white edge, 0.8 points wide, keeps off the band too.
    band = (1.7 + 0.8) * pixels
    assert box.x1 <= course - band or box.x0 >= course + band
