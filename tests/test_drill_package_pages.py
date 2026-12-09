"""What a drill or trench package's pages draw and say beside the models: the deposit-hypothesis
bodies a section cuts, the strips of an IP panel drawing several sources, the plans' licence
boundary and scale bar, and the words a reader could misread (an expected nought, a fence below
1 ppm, a page holding a line or two alone)."""

from __future__ import annotations

from types import SimpleNamespace

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

from mining_pipeline.products import drill_package_section_marks as marks
from mining_pipeline.products import drill_package_sections as sections
from mining_pipeline.products.drill_package_section_marks import SectionLabel
from mining_pipeline.products.section_panel import scale_between


@pytest.fixture(autouse=True)
def _closed_figures():
    yield
    plt.close("all")


def _axes():
    return plt.figure().add_subplot()


def _section(ground: float = 990.0):
    """A section east from (600000, 5400000) on a display grid of 5 m pixels."""

    xs = np.arange(0.0, 101.0, 5.0)
    zs = np.arange(900.0, 1001.0, 5.0)
    _, Z = np.meshgrid(xs, zs)

    def xy(along):
        along = np.asarray(along, float)
        return 600000.0 + along, np.full(along.shape, 5400000.0)

    return SimpleNamespace(
        fxs=xs, fzs=zs, plane=SimpleNamespace(xy=xy), fground=np.full(len(xs), ground),
        fair=ground < Z, labels=[],
    )  # fmt: skip


def _cells(eastings, elevations, cell: float = 10.0) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"easting": e, "northing": 5400000.0, "elevation_m": z, "cell_m": cell}
            for e in eastings
            for z in elevations
        ]
    )


def test_a_section_outlines_and_names_each_deposit_body_it_cuts_below_the_ground():
    """A section cuts a deposit-hypothesis body where its display pixels lie in the body's cubic
    cells: those pixels are drawn, tinted and outlined along their own edges, never above the
    ground, and the body's name joins the section's labels in bold at the middle of its top,
    able to point at any column of that top. A body the section misses is neither drawn nor
    keyed."""

    sec = _section()
    scene = SimpleNamespace(
        deposit_body_cells={
            "T1": _cells([600040.0, 600050.0, 600060.0], [950.0, 960.0, 970.0]),
            # A cell standing half above the ground, which is at 990 m.
            "T2": _cells([600090.0], [990.0]),
            "T3": _cells([601000.0], [950.0]),
        },
        deposit_bodies={"T1": {"body": "IP3D-05", "leading_label": "Porphyry Cu-Au"}},
    )
    D = SimpleNamespace(scene=scene)
    cuts = marks.body_cuts(D, sec)  # ty: ignore[invalid-argument-type]
    assert set(cuts) == {"T1", "T2"}
    rows, columns = np.nonzero(cuts["T1"])
    # The cubes span 600035-600065 m east and 945-975 m in elevation, faces included.
    assert sorted(set(sec.fxs[columns])) == [35.0, 40.0, 45.0, 50.0, 55.0, 60.0, 65.0]
    assert sorted(set(sec.fzs[rows])) == [945.0, 950.0, 955.0, 960.0, 965.0, 970.0, 975.0]
    assert not (cuts["T2"] & sec.fair).any()
    assert sec.fzs[np.nonzero(cuts["T2"])[0]].max() == 990.0
    from matplotlib.collections import LineCollection
    from matplotlib.colors import to_rgba

    ax = _axes()
    drawn = marks.draw_bodies(ax, D, sec)  # ty: ignore[invalid-argument-type]
    assert drawn == frozenset({"T1", "T2"})
    # Nothing fills a body: each is one black dotted line over a wider white casing (the owner's
    # decision of 7 December 2026), so the model's colours beneath are left as they are.
    assert not ax.images
    casing, outline = [c for c in ax.collections if isinstance(c, LineCollection)][:2]
    assert tuple(casing.get_edgecolor()[0]) == to_rgba("white")
    assert tuple(outline.get_edgecolor()[0]) == to_rgba("black")
    assert outline.get_linestyle()[0][1] is not None and casing.get_linestyle()[0][1] is None
    assert casing.get_linewidth()[0] > outline.get_linewidth()[0]
    assert casing.get_zorder() < outline.get_zorder()
    # T1's outline is one closed ring along its 7 by 7 pixels' outer edges, so its dots run
    # evenly round it.
    (ring,) = outline.get_segments()
    assert np.array_equal(ring, casing.get_segments()[0])
    assert np.array_equal(ring[0], ring[-1])
    assert ring[:, 0].min() == 32.5 and ring[:, 0].max() == 67.5
    assert ring[:, 1].min() == 942.5 and ring[:, 1].max() == 977.5
    steps = np.diff(ring, axis=0)
    assert ((steps[:, 0] == 0) | (steps[:, 1] == 0)).all()
    first = next(label for label in sec.labels if label.text == "IP3D-05")
    assert (first.x, first.z, first.bold) == (50.0, 975.0, True)
    assert first.reach == (35.0, 40.0, 45.0, 50.0, 55.0, 60.0, 65.0)
    # A body the dimension table does not name keeps its key as its name.
    assert {label.text for label in sec.labels} == {"IP3D-05", "T2"}
    key = marks.body_key(scene, sections.PanelDrawn(bodies=frozenset({"T1"})))  # ty: ignore[invalid-argument-type]
    assert [handle.get_label() for handle in key] == [
        "deposit-hypothesis body IP3D-05 (Porphyry Cu-Au), the cells the section cuts"
    ]
    # The key's swatch is the same cased dotted line.
    (swatch,) = key
    assert to_rgba(swatch.get_color()) == tuple(outline.get_edgecolor()[0])
    assert swatch.get_linewidth() == outline.get_linewidth()[0]
    assert swatch.get_linestyle() != "-" and swatch.get_path_effects()
    assert marks.body_key(scene, sections.PanelDrawn()) == []  # ty: ignore[invalid-argument-type]


def test_a_body_s_name_points_at_the_column_of_its_top_clear_of_the_collars():
    """On a long section a body's leader goes down to the column of its top furthest from the
    holes' collars, up to a name's width away, nearest the top's middle; holes keep theirs."""

    hole = SectionLabel(50.0, 1000.0, "AJDH-DB01 (0-20 m off)", "black", 5.8)
    body = SectionLabel(
        55.0, 975.0, "IP3D-05", "black", 5.8, bold=True,
        reach=(40.0, 45.0, 50.0, 55.0, 60.0, 65.0, 70.0),
    )  # fmt: skip
    kept, moved = marks.clear_of_collars([hole, body], lambda _: 12.0)
    assert kept == hole
    # 65 m and 70 m are at least 12 m from the collar at 50 m; 65 m is nearer the middle.
    assert moved.x == 65.0
    assert marks.clear_of_collars([hole, body], lambda _: 100.0)[1].x == 70.0
    assert marks.clear_of_collars([body], lambda _: 12.0) == [body]


def test_a_long_section_sets_a_body_s_name_in_bold_with_its_leader_clear_of_the_hole_s():
    from mining_pipeline.products import package_frame as frame

    fig = plt.figure(figsize=frame.PAGE)
    ax = fig.add_axes((0.1, 0.1, 0.6, 0.4))
    across = 0.6 * frame.PAGE[0]
    ax.set_xlim(0.0, 400.0)
    ax.set_ylim(1100.0 - 0.4 * frame.PAGE[1] * 400.0 / across, 1100.0)
    sec = SimpleNamespace(
        ground=np.full(10, 1000.0),
        labels=[
            SectionLabel(200.0, 1000.0, "AJDH-DB01 (0-20 m off)", "black", 5.8),
            SectionLabel(
                200.0, 960.0, "IP3D-05", "black", 5.8, bold=True,
                reach=tuple(float(x) for x in np.arange(150.0, 251.0, 5.0)),
            ),
        ],
    )  # fmt: skip
    marks.place_long_labels(ax, sec)  # ty: ignore[invalid-argument-type]
    texts = {text.get_text(): text for text in ax.texts}
    assert texts["IP3D-05"].get_fontweight() == "bold"
    assert texts["AJDH-DB01 (0-20 m off)"].get_fontweight() == "normal"
    # The hole's leader rises from its collar; the body's from a column of its top clear of it.
    leaders = {float(np.asarray(line.get_xdata())[0]) for line in ax.lines}
    assert len(leaders) == 2 and 200.0 in leaders
    fig.canvas.draw()
    body, hole = (texts[name].get_window_extent() for name in texts)
    assert not body.overlaps(hole)


def test_a_hole_section_places_its_names_within_the_panel_clear_of_what_it_writes():
    """The names a hole's section gathers stand inside the panel, so none runs over the depth or
    elevation numbers beside it, and clear of what the panel already writes."""

    fig = plt.figure(figsize=(6.0, 4.0))
    ax = fig.add_axes((0.15, 0.15, 0.7, 0.7))
    ax.set_xlim(0.0, 300.0)
    ax.set_ylim(700.0, 1000.0)
    written = ax.text(285.0, 905.0, "depth 120 m", fontsize=6.0)
    sec = SimpleNamespace(
        labels=[
            SectionLabel(295.0, 900.0, "AJDH-EX02 (26 m off)", "black", 5.8),
            SectionLabel(5.0, 705.0, "IP3D-05", "black", 5.8, bold=True),
        ]
    )
    marks.place_section_labels(ax, sec)  # ty: ignore[invalid-argument-type]
    assert sec.labels == []
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()  # ty: ignore[unresolved-attribute]
    inside = ax.get_window_extent(renderer)
    placed = [text for text in ax.texts if text is not written]
    assert sorted(text.get_text() for text in placed) == ["AJDH-EX02 (26 m off)", "IP3D-05"]
    for text in placed:
        box = text.get_window_extent(renderer)
        assert inside.x0 <= box.x0 and box.x1 <= inside.x1
        assert inside.y0 <= box.y0 and box.y1 <= inside.y1
        assert not box.overlaps(written.get_window_extent(renderer))


def test_plan_and_section_names_keep_off_each_other_and_the_traces_drawn():
    """Altan Jim's structure map wrote AJDH-EX02 across DB02's trace and the soil values around
    it over each other ("Zn 1...", "Te 1.74", "331"), and the EX01 section's IP3D-02 touched
    DB03's projected trace (documents audit, 5 December 2026). The plans' and sections' names
    are placed by ``sheet_labels.place``: clear of one another and of every trace drawn, a line
    drawn with gaps among them, while the lines drawn as background (``sheet_labels.
    WRITTEN_OVER``) are written over."""

    from matplotlib.text import Text
    from shapely.geometry import LineString
    from shapely.geometry import box as shape_box

    from mining_pipeline.products import sheet_labels

    fig = plt.figure(figsize=(6.0, 4.0))
    ax = fig.add_axes((0.1, 0.1, 0.8, 0.8))
    ax.set_xlim(0.0, 1000.0)
    ax.set_ylim(0.0, 1000.0)
    ax.set_aspect("equal")
    for x in range(0, 1001, 15):
        ax.plot([x, x], [0.0, 1000.0], color="#3b528b", lw=0.5, gid=sheet_labels.WRITTEN_OVER)
    # Two holes' traces pass either side of the collar, about 8 points away on the page.
    traces = [[(250.0, y), (750.0, y)] for y in (465.0, 535.0)]
    for trace in traces:
        ax.plot(*zip(*trace, strict=True), color="orange", lw=2.6)
    # A section's ground or projected trace is drawn with gaps where it leaves the model.
    ax.plot([100.0, 200.0, np.nan, 300.0, 400.0], [100.0, 120.0, np.nan, 140.0, 160.0], "k-")
    ax.plot([500.0, 520.0, 480.0], [500.0, 510.0, 492.0], "o", ms=5)
    marks.place_labels(
        ax,
        [
            (500.0, 500.0, "AJDH-EX02", {"fontsize": 8.0, "fontweight": "bold"}),
            (520.0, 510.0, "Te 1.74", {"fontsize": 5.6, "color": "darkred"}),
            (480.0, 492.0, "Zn 189", {"fontsize": 5.6, "color": "darkred"}),
        ],
    )
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()  # ty: ignore[unresolved-attribute]
    placed = {text.get_text(): Text.get_window_extent(text, renderer) for text in ax.texts}
    assert sorted(placed) == ["AJDH-EX02", "Te 1.74", "Zn 189"]
    drawn = [LineString(ax.transData.transform(trace)) for trace in traces]
    inside = ax.get_window_extent(renderer)
    for name, extent in placed.items():
        assert not any(shape_box(*extent.extents).intersects(line) for line in drawn), name
        assert inside.x0 <= extent.x0 and extent.x1 <= inside.x1
        assert inside.y0 <= extent.y0 and extent.y1 <= inside.y1
        assert not [other for other, seen in placed.items()
                    if other != name and seen.overlaps(extent)]  # fmt: skip


def _ip_panel(monkeypatch, sources: int = 2):
    """An IP panel's section drawing ``sources`` lines side by side, each strip's cells holding
    values of their own, from 2-10 mV/V in the first strip up, and each line's whole stretch
    reaching far above what the section draws of it, as a few strong cells elsewhere on a line
    would. The bottom rows lie below the depth of investigation and hold a value higher still."""

    from mining_pipeline.products import section_panel

    drawn: list[tuple[np.ndarray, object]] = []
    render = section_panel.draw

    def recorded(axes, panel, **kwargs):
        drawn.append((np.asarray(panel.field), panel.scale))
        return render(axes, panel, **kwargs)

    monkeypatch.setattr(section_panel, "draw", recorded)
    for name, none in (
        ("draw_regions", False),
        ("draw_historical", set()),
        ("draw_trenches", False),
    ):
        monkeypatch.setattr(sections, name, lambda *args, none=none, **kwargs: none)
    lines = [
        SimpleNamespace(
            line_id=f"Line-{k + 1}", chargeable=12.0 + 9.0 * k, bounds=None,
            stretch=f"Line-{k + 1}'s own stretch",
            display={
                "charge_scale": scale_between("chargeability", "mV/V", 2.0, 400.0),
                "rho_scale": scale_between("resistivity", "ohm m", 10.0, 100.0),
            },
        )
        for k in range(sources)
    ]  # fmt: skip
    rng = np.random.default_rng(3)
    width = 16
    columns = width * sources
    pick = np.repeat(np.arange(sources), width)
    charge = rng.uniform(2.0, 10.0, size=(12, columns)) + 18.0 * pick[None, :] / max(1, sources - 1)
    # The two lowest rows lie below the depth of investigation, at 4 m.
    charge[:2] = 1000.0
    sec = SimpleNamespace(
        fine={
            "chargeability_mv_v": charge,
            "chargeability_mv_v_display": charge.copy(),
            "resistivity_ohm_m": np.full((12, columns), 50.0),
            "line:doi_ip_index": np.full(columns, 4.0),
        },
        fine_pick=pick,
        ip_sources=lines,
        fxs=np.arange(float(columns)) * 2.5,
        fzs=np.arange(12.0) * 2.5,
        fine_extent=(0.0, columns * 2.5, 0.0, 30.0),
        limits=(0.0, columns * 2.5, 0.0, 30.0),
        xs=np.arange(float(columns)) * 2.5,
        ground=np.full(columns, 30.0),
        fground=np.full(columns, 30.0),
        labels=[],
        threshold_note="",
    )
    D = SimpleNamespace(scene=SimpleNamespace(designs=[]))
    return D, sec, drawn


def test_an_ip_panel_of_two_lines_draws_one_stretch_names_its_strips_and_breaks_its_doi(
    monkeypatch,
):
    """Where a hole's plane passes two IP lines, the panel draws each line's columns, the line
    the drill calculation reads there, on one colour stretch over the 2nd to 98th percentiles of
    the values it draws above the depth of investigation, not over the lines' whole sections, so
    one colour is one value across the panel and the colours spread over what it shows; it names
    each strip over the ground, and draws each line's depth of investigation over its own strip
    alone, the line broken at the seam rather than jumping from one line's to the other's."""

    from mining_pipeline.products.ip_section_display import DOI_LINE

    D, sec, drawn = _ip_panel(monkeypatch)
    fig = plt.figure()
    ax = fig.add_axes((0.1, 0.1, 0.6, 0.8))
    sections.draw_panel(ax, D, sec, "charge")
    ((field, scale),) = drawn
    low, high = np.percentile(sec.fine["chargeability_mv_v"][2:], [2, 98])
    assert (scale.minimum, scale.maximum) == pytest.approx((low, high))
    assert high < 30.0
    # Both strips are drawn in one image, each column its own line's values.
    assert np.array_equal(field, sec.fine["chargeability_mv_v_display"])
    (bar,) = ax.child_axes
    label = " ".join(bar.get_ylabel().split())
    assert "2nd-98th percentile of the values drawn above the DOI" in label
    assert "values beyond take the end colours" in label
    names = {text.get_text(): text for text in ax.texts}
    assert names["Line-1"].get_position()[0] == pytest.approx(sec.fxs[:16].mean())
    assert names["Line-2"].get_position()[0] == pytest.approx(sec.fxs[16:].mean())
    assert names["Line-1"].get_color() == "purple"
    (doi,) = [line for line in ax.lines if line.get_linewidth() == DOI_LINE["lw"]]
    elevations = np.asarray(doi.get_ydata(), float)
    assert np.flatnonzero(np.isnan(elevations)).tolist() == [15]


def test_an_ip_panel_of_one_line_keeps_the_line_s_own_stretch_and_names_no_strip(monkeypatch):
    D, sec, drawn = _ip_panel(monkeypatch)
    sec.fine_pick = np.zeros(len(sec.fxs), int)
    ax = _axes()
    sections.draw_panel(ax, D, sec, "charge")
    ((_, scale),) = drawn
    assert scale is sec.ip_sources[0].display["charge_scale"]
    assert not [text for text in ax.texts if text.get_text().startswith("Line-")]
    assert sec.threshold_note == ""


def test_a_hole_section_s_colour_bar_caption_keeps_clear_of_panel_b_at_eight_lines(monkeypatch):
    """However many IP lines a hole's plane passes, panel a.'s colour bar caption stays a few
    lines long beside its bar and clear of panel b.: each line's chargeable threshold is written
    once, in plain words, in the note the page sets beside its key."""

    D, sec, _ = _ip_panel(monkeypatch, sources=8)
    fig = plt.figure(figsize=sections.A4L)
    rect = sections.SECTION_PANELS[0]
    # As on a page, the section fills its slot at true scale.
    across, up = rect[2] * sections.A4L[0], rect[3] * sections.A4L[1]
    length = sec.limits[1] - sec.limits[0]
    sec.limits = (*sec.limits[:2], sec.limits[3] - length * up / across, sec.limits[3])
    ax = fig.add_axes(rect)
    sections.draw_panel(ax, D, sec, "charge")
    renderer = fig.canvas.get_renderer()  # ty: ignore[unresolved-attribute]
    (bar,) = ax.child_axes
    caption = bar.yaxis.label
    assert caption.get_text().count(chr(10)) <= 3
    b_left = sections.SECTION_PANELS[1][0] * fig.bbox.width
    assert caption.get_window_extent(renderer).x1 <= b_left
    note = sec.threshold_note
    assert note.startswith("Chargeable thresholds in a., each line's own in mV/V:")
    for k in range(8):
        assert note.count(f"Line-{k + 1} (") == 1
    assert "dashed contour on Line-1 (12.0)" in note
    assert "dashed mark: dashed contour" not in note


def test_a_threshold_contour_s_words_lie_wholly_inside_the_panel(monkeypatch):
    """A chargeable-threshold contour running out to the panel's frame, wavy along most of its
    length and straight at its ends, where matplotlib's own choice set its words and the frame
    cut them (Tsagaan Del's drill package p35): its words now lie wholly inside the panel."""

    D, sec, _ = _ip_panel(monkeypatch, sources=1)
    xs, zs = np.arange(0.0, 300.0, 1.0), np.arange(0.0, 100.0, 1.0)
    edge = 50.0 + np.where((xs > 30.0) & (xs < 270.0), 12.0 * np.sin(xs / 6.0), 0.0)
    charge = np.where(zs[:, None] > edge[None, :], 20.0, 4.0)
    shape = charge.shape
    sec.fine = {
        "chargeability_mv_v": charge,
        "chargeability_mv_v_display": charge.copy(),
        "resistivity_ohm_m": np.full(shape, 50.0),
        "line:doi_ip_index": np.full(len(xs), 0.0),
    }
    sec.fine_pick = np.zeros(len(xs), int)
    sec.fxs, sec.fzs, sec.xs = xs, zs, xs
    sec.fine_extent = sec.limits = (0.0, float(xs[-1]), 0.0, 120.0)
    sec.ground = sec.fground = np.full(len(xs), 110.0)
    fig = plt.figure(figsize=sections.A4L)
    rect = sections.SECTION_PANELS[0]
    ax = fig.add_axes(rect)
    sections.draw_panel(ax, D, sec, "charge")
    renderer = fig.canvas.get_renderer()  # ty: ignore[unresolved-attribute]
    words = [text for text in ax.texts if text.get_text() == "12.0 mV/V"]
    assert words
    panel = ax.get_window_extent(renderer)
    for text in words:
        seen = text.get_window_extent(renderer)
        assert panel.x0 <= seen.x0 and seen.x1 <= panel.x1
        assert panel.y0 <= seen.y0 and seen.y1 <= panel.y1


def test_a_threshold_contour_s_words_keep_clear_of_a_hole_s_depths_and_lines():
    """Altan Jim's AJDH-DB01 wrote its "8.0 mV/V" over the hole's depth "50" and across a body's
    outline, at the middle of each contour (the documents re-audit of 5 December 2026): the
    words now take the point nearest the middle where they cover no word and no line drawn but
    their own contour."""

    import shapely

    from mining_pipeline.products import sheet_labels
    from mining_pipeline.products.drill_package_section_marks import label_contour

    fig = plt.figure(figsize=sections.A4L)
    ax = fig.add_axes(sections.SECTION_PANELS[0])
    xs, zs = np.linspace(0.0, 300.0, 301), np.linspace(0.0, 100.0, 101)
    field = np.broadcast_to(zs[:, None], (len(zs), len(xs)))
    contour = ax.contour(xs, zs, field, levels=[50.0], colors="black", linestyles="--")
    ax.set_xlim(0.0, 300.0)
    ax.set_ylim(0.0, 100.0)
    depth = ax.text(150.0, 50.0, "50", fontsize=5.5, ha="center", va="center")
    ax.plot([175.0, 185.0], [0.0, 100.0], color="black", lw=2.0)
    label_contour(ax, contour, "8.0 mV/V", 4.6)
    renderer = fig.canvas.get_renderer()  # ty: ignore[unresolved-attribute]
    (words,) = [text for text in ax.texts if text.get_text() == "8.0 mV/V"]
    seen = words.get_window_extent(renderer)
    assert not seen.overlaps(depth.get_window_extent(renderer))
    others = sheet_labels.drawn_marks(ax, ignore=[contour])
    assert not any(shapely.box(seen.x0, seen.y0, seen.x1, seen.y1).intersects(o) for o in others)
    plt.close(fig)


def test_strip_names_too_close_to_stand_side_by_side_stand_one_above_the_other():
    sec = SimpleNamespace(
        ip_sources=[
            SimpleNamespace(line_id="L1", strip_name="joint 3-D fit of the Altan Jim lines"),
            SimpleNamespace(line_id="L2", strip_name="joint 3-D fit of the Nogoon Tolgoi lines"),
        ],
        fxs=np.arange(12.0) * 2.5,
        fground=np.full(12, 30.0),
    )
    # At 100 m across the panel each name is some 30 m wide, and the strips' middles 15 m apart.
    ax = _axes()
    ax.set_xlim(0.0, 100.0)
    marks.name_strips(ax, sec, np.r_[np.zeros(6, int), np.ones(6, int)])  # ty: ignore[invalid-argument-type]
    low, high = sorted(ax.texts, key=lambda text: text.get_position()[1])
    assert 30.0 < low.get_position()[1] < high.get_position()[1]
    assert low.get_text() == "joint 3-D fit of the Altan Jim lines"
    # Where they stand apart, both stand on the one line over the ground.
    ax = _axes()
    ax.set_xlim(0.0, 30.0)
    marks.name_strips(ax, sec, np.r_[np.zeros(6, int), np.ones(6, int)])  # ty: ignore[invalid-argument-type]
    assert len({text.get_position()[1] for text in ax.texts}) == 1
    # A sliver of a strip at a seam is left unnamed.
    ax = _axes()
    ax.set_xlim(0.0, 30.0)
    marks.name_strips(ax, sec, np.r_[np.zeros(9, int), np.ones(3, int)])  # ty: ignore[invalid-argument-type]
    assert [text.get_text() for text in ax.texts] == ["joint 3-D fit of the Altan Jim lines"]


def test_a_hole_section_keys_its_thick_part_only_where_it_draws_one():
    from mining_pipeline.products.drill_package_hole_section import section_key

    drawing = SimpleNamespace(scene=SimpleNamespace(designs=[], holes=[], spec={}, at=""))

    def label(entry: float, exit_: float) -> str:
        d = {"name": "AJDH-01", "shown": "AJDH-01", "programme": True, "index": 0,
             "entry": (0, entry, 0), "exit": (0, exit_, 0)}  # fmt: skip
        return section_key(drawing, d, sections.PanelDrawn())[0].get_label()  # ty: ignore[invalid-argument-type]

    assert label(80.0, 130.0) == "AJDH-01, this section (thick = p50 target entry to exit)"
    assert label(np.nan, np.nan) == "AJDH-01, this section"


def test_an_expected_nought_of_target_says_no_target_is_expected():
    from mining_pipeline.core.drilling.package_tiers import expected_target

    assert expected_target(12.46) == "expected 12.5 m of target"
    assert expected_target(12.46, ".0f", "in the target") == "expected 12 m in the target"
    assert expected_target(0.04) == "no target expected"
    assert expected_target(0.4, ".0f") == "no target expected"
    assert expected_target(None) == "expected target not recorded"


def test_a_body_hole_says_how_it_crosses_a_declared_plane_or_that_none_constrains_it():
    """The review of 9 December 2026: a deposit-body hole was aimed by its metres through the
    body alone, with nothing said of how it crosses the mineralisation. Against a declared plane
    its purpose gives the crossing angle, its spread and the true thickness it crosses; without
    one it says no measured attitude constrains its azimuth."""

    from mining_pipeline.core.drilling.package_tiers import _crossing_words

    row = {
        "body_m": 120.0,
        "body_true_m": 84.9,
        "crossing_angle_deg": 45.0,
        "crossing_angle_deg_p10": 38.0,
        "crossing_angle_deg_p90": 52.0,
    }
    assert _crossing_words(row) == (
        "It crosses the declared plane of the mineralisation at 45 deg (38-52 deg over the "
        "plane's uncertainty), so its 120 m through the body are 85 m of true thickness."
    )
    assert _crossing_words(
        row | {"crossing_angle_deg_p10": 45.0, "crossing_angle_deg_p90": 45.2}
    ) == (
        "It crosses the declared plane of the mineralisation at 45 deg, so its 120 m through the "
        "body are 85 m of true thickness."
    )
    assert _crossing_words({"body_m": 120.0, "body_true_m": float("nan")}).startswith(
        "No measured attitude of the mineralisation constrains its azimuth"
    )


def test_why_no_hole_says_a_trench_expected_to_cross_no_target_expects_none():
    from mining_pipeline.core.drilling.no_hole import _reasons

    def reason(expected: float) -> str:
        region = {
            "region_id": "TV01", "cells": 12, "persistence_max": 0.6, "status": "trench_target",
            "deep_cells": 2, "trench": "TR-01", "trench_status": "trenched",
        }  # fmt: skip
        record = {
            "minimum_cells": 8, "minimum_target_depth_m": 30.0, "persistence_threshold": 0.5,
            "regions": [region], "undecided": [],
        }  # fmt: skip
        trench = {"length_m": 120.0, "azimuth_deg": 45.0, "expected_target_m": expected}
        (text,) = _reasons(record, {"TR-01": trench})
        return text

    assert reason(0.0).endswith(
        "trench TR-01 crosses it (120 m at azimuth 45, no target expected)."
    )
    assert reason(12.5).endswith("(120 m at azimuth 45, expected 12.5 m of target).")


def test_soil_values_and_fences_are_written_to_three_significant_figures():
    from mining_pipeline.products.drill_package_plan import ppm_text

    assert [ppm_text(v) for v in (0.639, 0.6391, 12.54, 99.95, 1234.4, 0.0)] == [
        "0.639", "0.639", "12.5", "100", "1,234", "0",
    ]  # fmt: skip
    assert ppm_text(float("nan")) == "-"


def test_the_plans_draw_and_key_the_licence_as_every_map_sheet_does_and_keep_the_credit_clear():
    """The licence boundary is red and dashed as on every map sheet (``map_sheets``), never the
    black of a mapped fault, and keyed; the scale bar stands in the lower right, clear of the
    background's credit in the lower left."""

    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.products import map_sheets
    from mining_pipeline.products.drill_package_plan import (
        draw_licence,
        licence_handles,
        map_furniture,
    )

    outline = gpd.GeoDataFrame(geometry=[box(0.0, 0.0, 1000.0, 800.0)])  # ty: ignore[no-matching-overload]
    scene = SimpleNamespace(licence=outline)
    (handle,) = licence_handles(scene)
    assert handle.get_label() == "licence boundary"
    assert handle.get_color() == map_sheets.BOUNDARY_COLOUR
    assert handle.get_linestyle() != "-"
    ax = _axes()
    draw_licence(ax, scene)
    assert [line.get_color() for line in ax.lines] == [map_sheets.BOUNDARY_COLOUR]
    assert licence_handles(SimpleNamespace(licence=None)) == []
    ax = _axes()
    map_furniture(ax, (0.0, 1000.0, 0.0, 800.0))
    (bar,) = [line for line in ax.lines if line.get_linewidth() == 3]
    assert min(bar.get_xdata()) > 500.0 and max(bar.get_ydata()) < 100.0


def test_a_plan_scale_bar_stands_on_a_white_ground_over_its_words():
    """A line under a plan's scale bar (Buduunkhad BT-1 Trench p5's licence boundary) ran
    through its distance: the bar and its words now stand on a white ground, which the names
    keep clear of."""

    from mining_pipeline.products import sheet_labels
    from mining_pipeline.products.drill_package_plan import map_furniture

    ax = _axes()
    ax.set_xlim(0.0, 1000.0)
    ax.set_ylim(0.0, 800.0)
    ax.set_aspect("equal")
    map_furniture(ax, (0.0, 1000.0, 0.0, 800.0))
    (ground,) = [patch for patch in ax.patches if patch.get_gid() == sheet_labels.FURNITURE]
    assert ground.get_facecolor()[:3] == (1.0, 1.0, 1.0)
    (bar,) = [line for line in ax.lines if line.get_linewidth() == 3]
    assert ground.get_zorder() < bar.get_zorder()
    renderer = ax.figure.canvas.get_renderer()
    held = ground.get_window_extent(renderer)
    (words,) = [text for text in ax.texts if text.get_text().endswith(" m")]
    told = words.get_window_extent(renderer)
    line = bar.get_window_extent(renderer)
    for inside in (told, line):
        assert held.x0 < inside.x0 and inside.x1 < held.x1
        assert held.y0 < inside.y0 and inside.y1 < held.y1


def test_the_near_miss_key_stands_above_the_plan_s_scale_bar():
    """Nogoon Tolgoi's overview drew its near-miss key in the lower right corner at a fixed
    height, under the scale bar's white ground, which hid the key's right end and its title."""

    from mining_pipeline.products import sheet_labels
    from mining_pipeline.products.drill_package_plan import map_furniture
    from mining_pipeline.products.drill_package_trenches import near_miss_key

    scene = SimpleNamespace(
        near_miss={"floor": 0.1, "persistence": [0.15, 0.25]},
        no_hole={"persistence_threshold": 0.3},
    )
    ax = _axes()
    ax.set_xlim(0.0, 1000.0)
    ax.set_ylim(0.0, 800.0)
    ax.set_aspect("equal")
    map_furniture(ax, (0.0, 1000.0, 0.0, 800.0))
    near_miss_key(ax, SimpleNamespace(scene=scene))  # ty: ignore[invalid-argument-type]
    renderer = ax.figure.canvas.get_renderer()
    (ground,) = [patch for patch in ax.patches if patch.get_gid() == sheet_labels.FURNITURE]
    (key,) = ax.child_axes
    held = ground.get_window_extent(renderer)
    drawn = key.get_tightbbox(renderer)
    assert drawn.x0 < held.x1 and held.x0 < drawn.x1
    assert drawn.y0 > held.y1


def test_a_last_text_page_of_a_line_or_two_is_set_on_the_page_before():
    from mining_pipeline.products.package_pages import text_pages

    # Eight lines past a page of 58 are under 15 % of a page: they join the first page, in a
    # font smaller in proportion.
    lines = [f"line {k}" for k in range(66)]
    (page,) = text_pages("Summary", lines, per_page=58)
    (written,) = [text for text in page.texts if "line 0" in text.get_text()]
    assert written.get_text().count("\n") == 65
    assert written.get_fontsize() == pytest.approx(7.0 * 58 / 66)
    # Twenty-eight are a page of their own.
    assert len(text_pages("Summary", [*lines, *[f"more {k}" for k in range(20)]], 58)) == 2


def test_the_sections_notes_say_how_the_joint_models_are_drawn_once():
    """A joint 3-D model drawn under five lines' long sections is described once, two models
    drawn alike in one sentence, and each way a panel shows the chargeable threshold once with
    the lines whose panels show it so."""

    from mining_pipeline.products.drill_package_long import joint_notes

    drawn = "drawn on the vertical plane through each line's stations"
    contoured = "dashed: the 3-D fit's chargeable threshold, 10.0"
    above = "the 3-D fit's chargeable threshold 10.0, above every value drawn"

    def joint(title: str, line: str, threshold: str):
        source = SimpleNamespace(note=drawn, title=title, threshold=threshold)
        return SimpleNamespace(joint=source, line=SimpleNamespace(line_id=line), label=line)

    joints = [
        joint("joint 3-D AJ-north", f"L{k}", contoured if k < 4 else above) for k in range(1, 6)
    ]
    assert joint_notes(joints) == (
        f"The joint 3-D AJ-north is {drawn}. Along L1, L2, L3: {contoured}. Along L4, L5: {above}."
    )
    joints.append(joint("joint 3-D AJ-south", "L6", ""))
    assert joint_notes(joints).startswith(
        f"The joint 3-D AJ-north and joint 3-D AJ-south are each {drawn}. Along L1, L2, L3: "
    )
