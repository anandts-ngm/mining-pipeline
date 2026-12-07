"""The panels of a line sheet (``products.line_sheets``), each drawn on the line's own chainage.

A sheet is an A4 landscape page in the frame of the map-sheet section pages
(``products.section_frame``): its panels take the page's width, with no column beside them.
They share one horizontal scale: from the top, the geological maps under the line as a strip
(with the mapped structures that cross it), the soil results of the corridor either side as one
compact row per element, the magnetic field along the line as a profile, and then the sections,
each at true scale (the same scale along the line and in elevation, so a body's shape and dip
read as they are in the ground) over one elevation window. Right of each panel stand its name
and colour bar; under the panels, the station axis with the sheet's true scale, coordinate
system and datum, and a key row of what is the sheet's own; at the top right, a plan of the
line's ground, in the band of the titles where the line runs east-west and else reaching down
from it at the page's right edge, beside the panels' names and colour bars
(:func:`plan_size`), its title and scale bar left of it. Nothing on the sheet crosses the
margins its titles and footer keep. Every colour is the shared colour standard's
(``products.color_ramps``); a section is drawn by the shared section renderer
(``products.section_panel``), as the IP and drill packages draw theirs: in full colour with its
model's depth of investigation as a line, the ground no model reaches hatched. Where more than
one 3-D magnetic model
gives the magnetic section, each pixel is the finest model's there, never a blend, and a thin
outline with a letter marks where each model is drawn (:func:`_draw_models`). Nothing here
computes a scientific quantity.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

import matplotlib.patheffects as pe
import numpy as np

from mining_pipeline.products import (
    color_ramps,
    geology_map,
    map_sheets,
    package_frame,
    pdf_map,
    section_frame,
    section_panel,
    sheet_labels,
    sheet_package,
)
from mining_pipeline.products.geology_sheets import LINE_STYLES
from mining_pipeline.products.ip_section_display import (
    DISPLAY_STEP_M,
    HALO,
    ThresholdMarks,
    clip_to_ground,
    decade_ticks,
)

__all__ = [
    "MODEL_LETTERS",
    "Layout",
    "POPULATION_MARKERS",
    "PlanSize",
    "RATIO_LIMITS",
    "bearing_words",
    "chainage_axis",
    "chargeable_marks",
    "draw_geology",
    "draw_magnetic_profile",
    "draw_plan",
    "draw_section",
    "draw_soils",
    "end_labels",
    "layout",
    "model_handle",
    "plan_frame",
    "plan_rect",
    "plan_room_in",
    "plan_size",
    "plan_title",
    "population_handles",
    "ratio_scale",
    "row_name",
    "section_of",
]

#: The soil results are coloured by their value over their population's fence, a tenth to ten
#: times it on every sheet, so one colour is one ratio on every line.
RATIO_LIMITS = (0.1, 10.0)
#: The markers of the soil populations, one for each in the order the specification declares
#: them (``Soils`` declares no more populations than there are markers), so two populations
#: that measured the same stations never share one.
POPULATION_MARKERS = ("o", "s", "^", "D", "v", "P", "X", "*", "<", ">")
#: A geology row's name, left of the strip in at most two lines of ``ROW_NAME_SIZE`` type
#: ``ROW_NAME_IN`` wide, ``ROW_NAME_GAP_PT`` from it (:func:`row_name`): room for a map's
#: place, scale and kind (``Nergui Undur`` over ``1:50,000 geology``, ``Heseg Uul geology``
#: over ``master v3``), the rest of its title being in the notes.
ROW_NAME_SIZE, ROW_NAME_IN, ROW_NAME_GAP_PT = 4.4, 0.64, 3.0
#: Where the panels lie on the page, in inches: the room left of them for their axis labels
#: and the geology rows' names, inside the page's left margin (``section_frame.LEFT``), where
#: the titles and footer start; the room right of them (their names, colour bars and keys) up
#: to the page's right margin (``section_frame.RIGHT``), the titles and the end labels above,
#: the footer, the gap between panels and the chainage labels under the last one, on one line.
#: Set 0.8 in from the page's edge, the rows' names began 1.5 mm from it, where most printers
#: print nothing (TD-IP-03, documents audit of 5 December 2026).
LEFT_IN = section_frame.LEFT * section_frame.SIZE[0] + max(
    package_frame.Y_AXIS_IN, ROW_NAME_IN + ROW_NAME_GAP_PT / 72.0
)
RIGHT_IN, TOP_IN = 1.20, 1.00
FOOTER_IN, GAP_IN, AXIS_IN = section_frame.FOOTER_IN, 0.07, 0.30
#: The heights of the panels that are not sections: one row of the geology strip, one element
#: of the soil rows, and the magnetic profile. A soil row is only a little taller than its
#: 5.4 pt element name, so the sections below take the page's height; the soils are never
#: shorter than ``SOILS_MIN_IN``, which holds their colour bar.
STRIP_ROW_IN, SOIL_ROW_IN, PROFILE_IN = 0.16, 0.10, 0.80
SOILS_MIN_IN = 0.50
#: The widest the plan of the line's ground is drawn. In the titles' band it is as high as the
#: band (``section_frame.band_height_in``), from the page's top margin to the end labels of the
#: top panel.
PLAN_IN = 3.2
#: The tallest the plan is drawn where it stands at the page's right edge beside the panels'
#: names and colour bars, reaching down from the titles' band (:func:`plan_size`): about as
#: tall as the square plan beside the notes was until 4 December 2026, which read a line, its
#: chainage, its bodies and the geology at about 1:20,000.
PLAN_TALL_IN = 3.0
#: The narrowest such a plan is drawn, and the room kept between it and the panels' names and
#: colour bars.
PLAN_LEAST_IN, PLAN_GAP_IN = 1.5, 0.15
#: The type of the plan's title and of its scale bar's numbers.
PLAN_TITLE_SIZE, PLAN_SCALE_SIZE = 5.6, 5.0
#: The outline that marks where each of several magnetic models is drawn (:func:`_draw_models`):
#: a light line edged in dark grey, which reads over every colour of the section, and the
#: letters that name the models.
MODEL_EDGE_COLOUR, MODEL_EDGE_WIDTH = "#f2f2f2", 0.6
_MODEL_STROKE = [pe.withStroke(linewidth=1.4, foreground="#333333")]
MODEL_LETTERS = "ABCDEFGH"
FAINT = "#8c8c8c"
BODY_COLOUR = "#111111"
#: The line sheets' holes are the drillhole database's, the current drilling.
HOLE_COLOUR = color_ramps.hole_colour(False)


@dataclass(frozen=True)
class Layout:
    """Where each panel of a package's line sheets lies, the same on every sheet, in figure
    fractions (left, bottom, width, height): the profiles by name, the section slots from the
    top, each the page's full width left of the panels' names and bars, and the key row under
    the chainage axis, with the sheet's ``size`` in inches."""

    rects: dict[str, tuple[float, float, float, float]]
    sections: tuple[tuple[float, float, float, float], ...]
    key: tuple[float, float, float, float]
    size: tuple[float, float]


def layout(
    size: tuple[float, float],
    *,
    profiles: Sequence[tuple[str, float]],
    sections: int,
    key_in: float = 0.0,
) -> Layout:
    """The panels of a package's line sheets: ``profiles`` (name, height in inches) stacked from
    the top across the page, then ``sections`` section slots sharing the height left above the
    chainage labels and a key row ``key_in`` high. Every sheet of the package takes this layout,
    whatever its own line's length, window and number of sections, its panels running on past
    the line's ends where the window at the sheet's true scale needs more height than the slots
    have (``ip_section_display.line_views``)."""

    width_in, height_in = size
    stacked = sum(height for _, height in profiles) + GAP_IN * (len(profiles) + sections)
    room = height_in - TOP_IN - FOOTER_IN - AXIS_IN - key_in - stacked
    each = room / max(sections, 1)
    top = height_in - TOP_IN
    across = width_in * section_frame.RIGHT - LEFT_IN - RIGHT_IN
    rects = []
    for height in [*(height for _, height in profiles), *([each] * sections)]:
        rects.append(
            (LEFT_IN / width_in, (top - height) / height_in, across / width_in, height / height_in)
        )
        top -= height + GAP_IN
    names = [name for name, _ in profiles]
    key = (
        section_frame.LEFT, FOOTER_IN / height_in, section_frame.RIGHT - section_frame.LEFT,
        key_in / height_in,
    )  # fmt: skip
    return Layout(
        dict(zip(names, rects, strict=False)), tuple(rects[len(profiles) :]), key,
        (width_in, height_in),
    )  # fmt: skip


def ratio_scale() -> color_ramps.ColorScale:
    """The colours of a result over its fence: the geochemistry palette, logarithmic, over
    ``RATIO_LIMITS``."""

    return color_ramps.resolve_scale(
        color_ramps.quantity_style("element_ratio", unit="x fence"),
        np.asarray(RATIO_LIMITS),
        limits=RATIO_LIMITS,
    )


def _axes(figure, rect, x_limits):
    axes = figure.add_axes(rect)
    axes.set_xlim(*x_limits)
    axes.tick_params(labelsize=5.6, length=2.0, pad=1.5)
    axes.tick_params(axis="x", labelbottom=False)
    return axes


def _label(figure, axes, text: str) -> float:
    """The panel's name in the room right of it, from its top; returns the figure height (as a
    fraction) the name takes. Names stand beside their panels, not on them, so no name hides a
    value."""

    box = axes.get_position()
    figure.text(box.x1 + 0.010, box.y1, text, fontsize=5.8, va="top", ha="left",
                fontweight="bold", linespacing=1.1)  # fmt: skip
    return (text.count("\n") + 1) * 5.8 * 1.25 / 72 / figure.get_figheight()


def _bar_rect(figure, axes, below: float) -> tuple[float, float, float, float]:
    """Where a panel's colour bar stands: right of the panel, under its name (``below`` of the
    figure's height) and the unit over the bar."""

    box = axes.get_position()
    unit = 5.6 * 2.2 / 72 / figure.get_figheight()
    top = box.y1 - below - unit
    bottom = box.y0 + min(0.04 * box.height, 0.004)
    return (box.x1 + 0.010, bottom, 0.009, max(top - bottom, 0.012))


def _tidy_bar(bar, scale, *, decades: bool = False) -> None:
    """A sheet's short colour bar: its unit's title in the bar's type, a linear bar with at most
    five values, which a bar about an inch tall reads (the sheet bars' eight crowd it), and a
    logarithmic bar ticked at the ``decades`` alone where asked."""

    bar.title.set_fontsize(5.4)
    bar.title.set_y(1.0)
    if scale.normalization != "log":
        from matplotlib.ticker import MaxNLocator

        bar.yaxis.set_major_locator(MaxNLocator(nbins=5))
    if decades and scale.normalization == "log":
        from matplotlib.ticker import LogLocator

        bar.yaxis.set_major_locator(LogLocator(base=10.0, subs=(1.0,), numticks=12))


def _bar(figure, axes, scale, *, below: float, decades: bool = False) -> None:
    """A colour bar right of a panel that is not a section (the soils), under its name
    (:func:`_bar_rect`), with the unit over the bar."""

    bar = map_sheets.ramp_bar(
        figure, scale, _bar_rect(figure, axes, below), title=scale.unit, size=5.0
    )
    decade_ticks(bar, scale)
    _tidy_bar(bar, scale, decades=decades)


def section_of(s, panel) -> section_panel.SectionPanel:
    """A sheet's section ``panel`` on the 2.5-D display grid, ground and electrodes of ``s``,
    as the shared section renderer draws it: contoured at its chargeable threshold
    (``panel.threshold``, NaN for a panel of another quantity)."""

    return section_panel.SectionPanel(
        x=s.x, z=s.z, field=panel.field, scale=panel.scale, ground=s.ground, doi=panel.doi,
        base=panel.base, unmodelled=panel.unmodelled,
        contours=(section_panel.Contour(float(panel.threshold)),)
        if math.isfinite(panel.threshold)
        else (),
        stations=s.stations,
    )  # fmt: skip


def chargeable_marks(s, panel) -> ThresholdMarks:
    """How a section panel shows its chargeable threshold (``panel.threshold``, NaN for a panel
    of another quantity): a dashed contour where its values above its depth of investigation
    cross it, a dashed mark on its colour bar where the bar's range holds it
    (``section_panel.marks``)."""

    found = section_panel.marks(section_of(s, panel))
    return found[0] if found else ThresholdMarks()


def draw_section(figure, rect, s, panel, *, x_limits, window, holes, bodies, label_holes: bool):
    """One section panel, drawn by the shared section renderer (``products.section_panel``):
    the field in full colour, its DOI line, the ground, the electrodes, the ground no model
    reaches hatched, the chargeable threshold as a dashed contour where the values above the
    DOI cross it (:func:`chargeable_marks`); over it the projected holes, the numbered bodies
    drawn on this panel and, where several magnetic models give it, where each is drawn
    (:func:`_draw_models`); and its colour bar under its name. ``s`` is the 2.5-D section whose
    display grid, ground and stations every panel shares."""

    axes = _axes(figure, rect, x_limits)
    shown = section_of(s, panel)
    drawn = section_panel.draw(axes, shown, limits=(*x_limits, *window))
    if panel.models is not None:
        _draw_models(axes, s, panel.models, clip=(s.x, s.ground))
    _draw_bodies(axes, s, bodies)
    _draw_holes(axes, holes, label=label_holes)
    axes.set_xlim(*x_limits)
    axes.set_ylim(*window)
    axes.set_ylabel("elevation (m)", fontsize=5.8, labelpad=1.5)
    below = _label(figure, axes, panel.title)
    bar = section_panel.bar(
        figure, axes, shown, drawn, size=5.0, rect=_bar_rect(figure, axes, below)
    )
    _tidy_bar(bar, panel.scale)
    return axes


def _draw_models(axes, s, models, *, clip) -> None:
    """Where each of several models gives a section's pixels (``models``: the position of each
    pixel's model among those drawn, NaN where none is): a thin outline round each model's
    pixels, cut at the ground as the drawing is, and the model's letter (:data:`MODEL_LETTERS`)
    on the deepest-inside pixel of each of its parts that is big enough to hold it. Nothing is
    drawn where one model gives every pixel. The outlines run along the edges of the pixels the
    sheet draws, so they meet where one model's pixels end and the next one's start."""

    from scipy import ndimage

    present = sorted(int(index) for index in np.unique(models[np.isfinite(models)]))
    if len(present) < 2:
        return
    drawn = []
    box = {"boxstyle": "square,pad=0.15", "facecolor": "white", "edgecolor": "#333333", "lw": 0.4}
    for index in present:
        mine = np.isfinite(models) & (np.nan_to_num(models, nan=-1.0) == index)
        edge = axes.contour(
            s.x, s.z, mine.astype(float), levels=[0.5], colors=[MODEL_EDGE_COLOUR],
            linewidths=MODEL_EDGE_WIDTH, zorder=3,
        )  # fmt: skip
        edge.set_path_effects(_MODEL_STROKE)
        drawn.append(edge)
        # The letter stands on the pixel farthest inside each part of the model's pixels, so it
        # never sits on an outline; a sliver too small to hold it is left unlettered.
        parts, count = ndimage.label(mine)
        inside = ndimage.distance_transform_edt(np.pad(mine, 1))[1:-1, 1:-1]
        for part in range(1, count + 1):
            own = parts == part
            if own.sum() < 0.02 * mine.size:
                continue
            row, column = np.unravel_index(np.argmax(np.where(own, inside, 0.0)), mine.shape)
            axes.text(
                s.x[column], s.z[row], MODEL_LETTERS[index % len(MODEL_LETTERS)], fontsize=5.4,
                ha="center", va="center", zorder=7, fontweight="bold", bbox=box,
            )  # fmt: skip
    clip_to_ground(axes, *clip, *drawn)


def _draw_bodies(axes, s, bodies) -> None:
    """Each body drawn on this panel: its plan footprint where the line crosses it, between its
    top and base below the ground, in the outline every section draws a body in
    (``section_panel.draw_outline``), with its number. A number that would sit on one already
    placed is moved along the line, so stacked bodies keep both numbers legible."""

    placed: list[tuple[float, float]] = []
    x_room = (s.x[-1] - s.x[0]) * 0.025
    z_room = (s.z[-1] - s.z[0]) * 0.08
    for body in bodies:
        x = np.arange(body["from_m"], body["to_m"] + 0.01, DISPLAY_STEP_M / 2)
        if len(x) < 2:
            x = np.array([body["from_m"], body["to_m"]])
        ground = np.interp(x, s.x, s.ground)
        top, base = ground - body["depth_from_m"], ground - body["depth_to_m"]
        ring = np.c_[np.r_[x, x[::-1], x[:1]], np.r_[top, base[::-1], top[:1]]]
        section_panel.draw_outline(axes, [ring], zorder=6)
        tag_x, tag_z = float(x.mean()), float(top.mean() + base.mean()) / 2
        while any(abs(tag_x - a) < x_room and abs(tag_z - b) < z_room for a, b in placed):
            tag_x += x_room
        placed.append((tag_x, tag_z))
        axes.text(
            tag_x, tag_z, str(body["number"]), ha="center", va="center", fontsize=5.4, zorder=7,
            fontweight="bold",
            bbox={"boxstyle": "circle,pad=0.12", "facecolor": "white", "edgecolor": BODY_COLOUR,
                  "linewidth": 0.5},
        )  # fmt: skip


def _draw_holes(axes, holes, *, label: bool) -> None:
    """Each hole's trace projected onto the section: solid where it lies in the corridor, its
    collar marked, and on the first section its name and offset from the line."""

    if holes is None or not len(holes):
        return
    for hole, trace in holes.groupby("hole_id", sort=True):
        trace = trace.sort_values("depth_m")
        x, z = trace.chainage_m.to_numpy(float), trace.elevation_m.to_numpy(float)
        inside = trace.inside.to_numpy(bool)
        axes.plot(x, z, color=FAINT, lw=0.7, zorder=6)
        axes.plot(
            np.where(inside, x, np.nan), np.where(inside, z, np.nan), color=HOLE_COLOUR, lw=1.1,
            zorder=6, path_effects=HALO,
        )  # fmt: skip
        axes.plot(x[0], z[0], marker="v", markersize=3.5, color=HOLE_COLOUR, mec="black",
                  mew=0.4, zorder=7)  # fmt: skip
        if label:
            axes.text(
                x[0], z[0], f" {hole} ({trace.offset_m.iloc[0]:+.0f} m)", fontsize=5.4,
                ha="left", va="bottom", zorder=7, path_effects=HALO,
            )  # fmt: skip


def row_name(title: str) -> str:
    """A geology row's name from its map's title, in the room left of the strip: the title up
    to the details in brackets it ends with (its source and digitisation, which the notes give
    with the whole title), cut after its last whole word that fits where even that needs more
    room. ``Nergui Undur 1:50,000 geology (digitised from F-3694)`` is named
    ``Nergui Undur 1:50,000 geology``."""

    head = re.sub(r"\s*\([^()]*\)\s*$", "", title) or title
    return package_frame.wrap_cut(head, ROW_NAME_IN, ROW_NAME_SIZE, 2)


def draw_geology(figure, rect, rows, colours, structures, *, x_limits, capacity: int = 1) -> None:
    """The units of each map under the line, one row per map from the top of a strip of
    ``capacity`` rows, each labelled with its code where it is wide enough to hold it, and the
    mapped structures that cross the line as ticks through every row, keyed beside the strip."""

    from matplotlib.patches import Rectangle

    axes = _axes(figure, rect, x_limits)
    slots = max(len(rows), capacity, 1)
    axes.set_ylim(0, slots)
    axes.set_yticks([])
    axes.tick_params(axis="y", length=0)
    if not rows:
        axes.text(0.5, 0.5, "No declared geological map lies under the line.", ha="center",
                  va="center", fontsize=6, transform=axes.transAxes, color="#444444")  # fmt: skip
    span = x_limits[1] - x_limits[0]
    width_in = rect[2] * figure.get_figwidth()
    alpha = color_ramps.GEOLOGY_UNDERLAY_ALPHA
    for row, (title, intervals) in enumerate(rows):
        level = slots - row - 1
        for item in intervals.itertuples():
            colour = colours.get(title, {}).get(item.unit, "#cccccc")
            axes.add_patch(
                Rectangle((item.from_m, level), item.to_m - item.from_m, 1.0, facecolor=colour,
                          alpha=alpha, edgecolor="#555555", linewidth=0.3, zorder=1)
            )  # fmt: skip
            room_in = (item.to_m - item.from_m) / span * width_in
            if room_in >= 0.045 * max(len(item.unit), 2):
                axes.text((item.from_m + item.to_m) / 2, level + 0.5,
                          geology_map.unit_label(item.unit), ha="center",
                          va="center", fontsize=4.8, zorder=3, clip_on=True)  # fmt: skip
        name = row_name(title)
        axes.annotate(name, (0.0, (level + 0.5) / slots), xycoords="axes fraction",
                      xytext=(-ROW_NAME_GAP_PT, 0.0), textcoords="offset points", ha="right",
                      va="center", fontsize=ROW_NAME_SIZE, linespacing=1.0)  # fmt: skip
    shown = []
    for crossing in structures.itertuples() if structures is not None else ():
        colour, width, _dashes = LINE_STYLES.get(crossing.source, ("#111111", 0.8, None))
        axes.axvline(crossing.chainage_m, color=colour, lw=max(width, 0.9), zorder=4)
        if crossing.source not in shown:
            shown.append(crossing.source)
    below = _label(figure, axes, "Geology")
    box = axes.get_position()
    step = 5.2 * 1.3 / 72 / figure.get_figheight()
    for index, source in enumerate(shown):
        colour = LINE_STYLES.get(source, ("#111111", 0.8, None))[0]
        figure.text(box.x1 + 0.010, box.y1 - below - index * step, f"| {source}",
                    color=colour, fontsize=5.2, va="top", fontweight="bold")  # fmt: skip


def draw_soils(
    figure, rect, soils, elements, populations, scale, *, x_limits, empty: str, capacity: int = 1
):
    """The soil results of the corridor, one row per element from the top of ``capacity`` rows:
    each result at its chainage, coloured by its value over its population's fence, ringed where
    it lies above the fence, hollow below detection and grey where no fence judges it; one
    marker per population."""

    axes = _axes(figure, rect, x_limits)
    count = max(len(elements), 1)
    axes.set_ylim(count - max(count, capacity) - 0.5, count - 0.5)
    axes.set_yticks(range(len(elements)), list(elements)[::-1] if elements else [])
    axes.tick_params(axis="y", labelsize=5.4, length=0)
    axes.grid(axis="x", alpha=0.15, lw=0.4)
    for row in range(1, count):
        axes.axhline(row - 0.5, color="#dddddd", lw=0.4, zorder=0)
    if not len(soils) or not elements:
        axes.text(0.5, 0.5, empty, ha="center", va="center", fontsize=6,
                  transform=axes.transAxes, color="#444444")  # fmt: skip
    level = {element: count - 1 - index for index, element in enumerate(elements)}
    markers = {key: POPULATION_MARKERS[index] for index, (key, _label) in enumerate(populations)}
    # Two populations often measured the same stations (the laboratory and the pXRF the same
    # soils); each takes its own height in the row so neither hides the other.
    drawn = sorted(set(soils.population.astype(str))) if len(soils) else []
    shift = {key: (index - (len(drawn) - 1) / 2) * 0.26 for index, key in enumerate(drawn)}
    size = 10.0
    for key, group in soils.groupby("population", sort=True) if len(soils) else ():
        marker = markers[str(key)]
        group = group[group.element.isin(elements)]
        y = group.element.map(level).to_numpy(float) + shift[str(key)]
        x = group.chainage_m.to_numpy(float)
        ratio = (group.value_ppm / group.fence_ppm).to_numpy(float)
        censored = group.censored.to_numpy(bool)
        judged = np.isfinite(group.fence_ppm.to_numpy(float)) & ~censored & np.isfinite(ratio)
        above = group.anomalous.astype("boolean").fillna(False).to_numpy(bool)
        colours = color_ramps.colourize(np.where(judged, ratio, np.nan), scale)[..., :3] / 255.0
        axes.scatter(x[judged], y[judged], s=size, marker=marker, c=colours[judged],
                     edgecolors=np.where(above[judged, None], [[0, 0, 0]], [[0.45, 0.45, 0.45]]),
                     linewidths=np.where(above[judged], 0.8, 0.25), zorder=3)  # fmt: skip
        detected = ~censored & ~judged
        axes.scatter(x[detected], y[detected], s=size * 0.7, marker=marker, c="#bdbdbd",
                     edgecolors="#7a7a7a", linewidths=0.25, zorder=2)  # fmt: skip
        axes.scatter(x[censored], y[censored], s=size * 0.7, marker=marker, facecolors="none",
                     edgecolors="#7a7a7a", linewidths=0.4, zorder=2)  # fmt: skip
    below = _label(figure, axes, "Soils")
    # The compact rows leave a bar too short for the 1-2-5 steps; a tenth, the fence and ten
    # times it read the colours. The populations' markers are keyed in the sheet's key row
    # (:func:`population_handles`).
    _bar(figure, axes, scale, below=below, decades=True)
    return axes


def population_handles(populations, drawn) -> list:
    """The key row's entries for the soil populations of ``drawn`` (their keys): each one's
    marker as :func:`draw_soils` draws it, by its place among the ``populations`` (key, name)
    the specification declares, in that order, named by its name."""

    from matplotlib.lines import Line2D

    def handle(index: int, label: str):
        return Line2D(
            [], [], ls="none", marker=POPULATION_MARKERS[index],
            markersize=3.5, markerfacecolor="#bdbdbd", markeredgecolor="#555555",
            markeredgewidth=0.4, label=label,
        )  # fmt: skip

    return [handle(index, label) for index, (key, label) in enumerate(populations) if key in drawn]


def model_handle():
    """The key row's entry for the outline of :func:`_draw_models`."""

    from matplotlib.lines import Line2D

    return Line2D(
        [], [], color=MODEL_EDGE_COLOUR, lw=MODEL_EDGE_WIDTH, path_effects=_MODEL_STROKE,
        label="edge of a magnetic model's cells, lettered",
    )  # fmt: skip


def profile_base(scale) -> float:
    """The value a magnetic profile is filled from: physical zero on a diverging scale, else the
    low end of its stretch, so the fill grows with the field as its colour does."""

    return 0.0 if scale.normalization == "symmetric" else float(scale.minimum)


def draw_magnetic_profile(figure, rect, x, profile, scale, *, x_limits, empty: str):
    """The magnetic field along the line: the residual total field (or its reduction to the
    pole) as a curve, filled from :func:`profile_base` to the curve in the colour each value
    takes on the magnetics package's maps, with the reduction to the pole dashed beside it."""

    axes = _axes(figure, rect, x_limits)
    axes.grid(alpha=0.15, lw=0.4)
    axes.set_ylabel("nT", fontsize=5.8, labelpad=1.5)
    names = [name for name in ("residual_tmi", "reduced_to_pole") if name in profile]
    if not names:
        axes.set_yticks([])
        axes.text(0.5, 0.5, empty, ha="center", va="center", fontsize=6,
                  transform=axes.transAxes, color="#444444")  # fmt: skip
        _label(figure, axes, "Magnetic field")
        return axes
    first = profile[names[0]]
    if scale is not None and np.isfinite(first).any():
        centre = profile_base(scale)
        colours = color_ramps.colourize(first, scale)[..., :3] / 255.0
        finite = np.isfinite(first)
        axes.bar(
            x[finite], (first - centre)[finite], bottom=centre, width=DISPLAY_STEP_M,
            color=colours[finite], linewidth=0, zorder=1,
        )  # fmt: skip
        axes.axhline(centre, color="#555555", lw=0.4, zorder=2)
    words = {"residual_tmi": "residual total field", "reduced_to_pole": "reduced to the pole"}
    for name, style in zip(names, ("-", "--"), strict=False):
        axes.plot(x, profile[name], color="black" if style == "-" else "#444444", lw=0.8,
                  ls=style, zorder=3, label=words[name])  # fmt: skip
    values = np.concatenate([profile[name][np.isfinite(profile[name])] for name in names])
    if values.size:
        low, high = float(values.min()), float(values.max())
        pad = max((high - low) * 0.08, 1.0)
        axes.set_ylim(low - pad, high + pad)
    below = _label(figure, axes, "Magnetic field")
    box_height = axes.get_position().height
    axes.legend(loc="upper left", bbox_to_anchor=(1.0, 1.0 - below / box_height), fontsize=4.8,
                frameon=False, handlelength=1.8, borderaxespad=0.6, labelspacing=0.3)  # fmt: skip
    return axes


def draw_plan(figure, rect, *, frame, epsg, stretch, corridor, others, areas, layers, area,
              samples, collars, bodies, ends) -> None:  # fmt: skip
    """A plan of the line's ground: the area's geological map filled, the other lines faint, the
    line drawn by the sheet with its corridor, the soil samples and collars in it, and the
    numbered footprints of the bodies it crosses, with its title and a scale bar left of it
    (:func:`_scale_bar_beside`)."""

    axes = figure.add_axes(rect)
    axes.set_facecolor("white")
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="NW")
    axes.set_xticks([])
    axes.set_yticks([])
    geology_map.draw(axes, geology_map.for_sheet(layers, area), frame)
    for _name, geometry in areas:
        map_sheets.draw_outline(
            axes, map_sheets.exterior(geometry), colour=map_sheets.AREA_COLOUR, width=0.6
        )
    for trace in others:
        east, north = trace.xy
        axes.plot(east, north, color=FAINT, lw=0.6, zorder=3)
    map_sheets.draw_outline(axes, map_sheets.exterior(corridor), colour="#444444", width=0.5,
                            dashes=(3, 2))  # fmt: skip
    east, north = stretch.xy
    axes.plot(east, north, color="black", lw=1.4, zorder=5, solid_capstyle="butt")
    if len(samples):
        axes.scatter(samples.easting, samples.northing, s=2.0, color="black", zorder=6, lw=0)
    if len(collars):
        axes.scatter(collars.easting, collars.northing, s=12, marker="v", color=HOLE_COLOUR,
                     edgecolors="black", linewidths=0.4, zorder=7)  # fmt: skip
    # The plan outlines each body as its section does, so the sheet keys one outline.
    for body in bodies:
        footprint = body["footprint"]
        rings = [
            np.asarray(part.exterior.coords, float)
            for part in getattr(footprint, "geoms", [footprint])
        ]
        section_panel.draw_outline(axes, rings, zorder=6)
        point = body["footprint"].representative_point()
        if frame[0] < point.x < frame[1] and frame[2] < point.y < frame[3]:
            axes.text(point.x, point.y, str(body["number"]), fontsize=5, ha="center",
                      va="center", zorder=8, fontweight="bold", path_effects=HALO)  # fmt: skip
    # Each end's chainage is set beside the end, tried first beyond it, clear of the bodies'
    # numbers and the other end's chainage.
    sheet_labels.place(
        axes,
        [
            sheet_labels.Label(x, y, text, mark_pt=0.0, toward=(x - other[0], y - other[1]))
            for ((x, y), text), (other, _) in zip(ends, reversed(ends), strict=True)
        ],
        size=5.2,
        zorder=8,
    )
    title = section_frame.band_title(figure, rect, plan_title(epsg), PLAN_TITLE_SIZE)
    _scale_bar_beside(figure, rect, frame, title)


def _scale_bar_beside(figure, rect, frame, title) -> None:
    """The scale bar of the plan at ``rect`` over ``frame``, on one line under its ``title``
    left of the plan, its right end under the title's: a round distance near a fifth of the
    plan's width, its numbers beside its ends. Inside the plan, as a map draws it
    (``map_sheets.scale_bar``), it covered the corridor of a plan in the titles' band, which
    the corridor fills from top to bottom."""

    from matplotlib.patches import Rectangle

    width_in, height_in = figure.get_figwidth(), figure.get_figheight()
    renderer = figure.canvas.get_renderer()
    above = title.get_window_extent(renderer).transformed(figure.dpi_scale_trans.inverted())
    size = PLAN_SCALE_SIZE
    distance = pdf_map.nice_distance((frame[1] - frame[0]) / 5)
    length = distance * rect[2] * width_in / (frame[1] - frame[0])
    gap, high = 2.0 / 72.0, max(2.0, 0.45 * size) / 72.0
    middle = above.y0 - 0.04 - 0.6 * size / 72.0
    last = figure.text(above.x1 / width_in, middle / height_in, pdf_map.format_distance(distance),
                       fontsize=size, ha="right", va="center")  # fmt: skip
    end = last.get_window_extent(renderer).x0 / figure.dpi - gap
    start = end - length
    for index in range(4):
        figure.add_artist(
            Rectangle(
                ((start + index * length / 4) / width_in, (middle - high / 2) / height_in),
                length / 4 / width_in, high / height_in, transform=figure.transFigure,
                facecolor="black" if index % 2 == 0 else "white", edgecolor="black", lw=0.6,
            )
        )  # fmt: skip
    figure.text((start - gap) / width_in, middle / height_in, "0", fontsize=size, ha="right",
                va="center")  # fmt: skip


def plan_title(epsg: int) -> str:
    return f"Plan (EPSG:{epsg}, grid north up)"


def plan_frame(stretch, corridor, aspect: float | None = None, *, margin: float = 0.06):
    """The plan's frame: the corridor with a margin either way of ``margin`` of its extent that
    way, widened to the plan's ``aspect`` (width over height) where given. A margin of the
    longer side either way put 225 m of empty ground above and below the 500 m corridor of
    Zuun's 3.8 km lines, nearly half the height of a plan in the titles' band."""

    west, south, east, north = corridor.union(stretch).bounds
    across, up = (east - west) * margin, (north - south) * margin
    frame = (west - across, east + across, south - up, north + up)
    return frame if aspect is None else sheet_package.to_aspect(frame, aspect)


@dataclass(frozen=True)
class PlanSize:
    """How large the plan of a line's ground is drawn, in inches, and whether it stands beside
    the panels (``beside``) rather than in the band of the titles alone."""

    width: float
    height: float
    beside: bool


def plan_size(stretch, corridor, room_in: float, least_in: float = PLAN_LEAST_IN) -> PlanSize:
    """The plan of the line's ground at the top right of the page, its top on the page's top
    margin, at the larger of two scales: in the band of the titles, as high as the band
    (``section_frame.band_height_in``) and up to ``PLAN_IN`` wide, which suits a line running
    east-west; or reaching down from the band at the page's right edge, in the ``room_in``
    inches the panels' names and colour bars leave beside it, up to ``PLAN_TALL_IN`` high,
    which suits any other. Either is at least ``least_in`` wide. A north-south line's plan in
    the band alone would be a square the band's height, at 1:60,000 for a line of 1.6 km, too
    small to read its chainage, its bodies or the geology (the documents audit of 5 December
    2026)."""

    west, east, south, north = plan_frame(stretch, corridor)
    wide, high = east - west, max(north - south, 1e-9)
    tall = section_frame.band_height_in()
    band = PlanSize(min(PLAN_IN, max(least_in, tall * wide / high)), tall, False)
    across = min(PLAN_IN, room_in)
    if across < least_in:
        return band
    width = min(across, max(least_in, PLAN_TALL_IN * wide / high))
    beside = PlanSize(width, min(PLAN_TALL_IN, width * high / wide), True)

    def scale(size: PlanSize) -> float:
        return min(size.width / wide, size.height / high)

    return beside if scale(beside) > scale(band) else band


def plan_room_in(stretch, corridor, least_in: float = PLAN_LEAST_IN) -> float:
    """The room a line's plan needs kept free at the page's right edge beside its panels' names
    and colour bars: none where the band of the titles draws it at least as large as a plan
    ``least_in`` wide beside them would, else that width and the gap before it. A sheet's
    panels narrow to leave it, so every line's plan reads, whatever its direction."""

    size = plan_size(stretch, corridor, least_in, least_in)
    return least_in + PLAN_GAP_IN if size.beside else 0.0


def plan_rect(size: PlanSize) -> tuple[float, float, float, float]:
    """Where the plan stands: at the top right of the page, its top on the page's top margin
    (``section_frame.band_rect``)."""

    return section_frame.band_rect(size.width, size.height)


def chainage_axis(axes, words: str) -> None:
    """The chainage labels under the last panel, with the sheet's scale, coordinate system and
    datum (``section_frame.axis_words``)."""

    axes.tick_params(axis="x", labelbottom=True)
    # Set from the panels' left edge, so a narrow stack does not push it off the page.
    axes.set_xlabel(words, fontsize=6.0, labelpad=1.5, loc="left")


def bearing_words(east: Sequence[float], north: Sequence[float]) -> tuple[str, str]:
    """The compass points of a line's two ends, from its first point to its last."""

    names = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    azimuth = math.degrees(math.atan2(east[-1] - east[0], north[-1] - north[0])) % 360.0
    ahead = names[round(azimuth / 45.0) % 8]
    behind = names[round(((azimuth + 180.0) % 360.0) / 45.0) % 8]
    return behind, ahead


def end_labels(figure, axes, bearings: tuple[str, str], ends: tuple[float, float]) -> None:
    """The bearing of each end of the line above the top panel, over the chainage ``ends`` of
    the line, which may stop short of the panel's right edge."""

    box = axes.get_position()
    low, high = axes.get_xlim()
    for chainage, text, align in ((ends[0], bearings[0], "left"), (ends[1], bearings[1], "right")):
        x = box.x0 + box.width * (chainage - low) / (high - low)
        figure.text(x, box.y1 + 0.004, text, fontsize=7, fontweight="bold", ha=align,
                    va="bottom")  # fmt: skip
