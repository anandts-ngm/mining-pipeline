"""The drill design package's long sections: which IP lines and target volumes get one
(those a drawn hole lies by) and the pages each is drawn on, one per quantity, each holding a
panel per model of that quantity, one above the other, in the packages' page frame
(``package_frame``): the panels across the figure area, the notes and the key in the column
beside them.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np

from mining_pipeline.core.drilling.package_models import StraightPlane, num
from mining_pipeline.core.drilling.package_scene import PackageScene, composite_words
from mining_pipeline.products import package_frame as frame
from mining_pipeline.products.drill_package_sections import (
    OPTION_COLOUR,
    PANEL_QUANTITIES,
    REGION_COLOUR,
    PackageDrawing,
    Section,
    _drilled_key,
    colour_caption,
    composite_block,
    design_colour,
    doi_caption,
    draw_panel,
    no_model_key,
    palette_name,
)
from mining_pipeline.products.ip_section_display import (
    CONTOUR_DASHES,
    DOI_LINE,
    line_views,
    scale_denominator,
)

#: The lines kept above each panel of a long section's page for its title.
LONG_TITLE_LINES = 2
#: A long section is drawn from above its ground to at least this far below it.
LONG_DEPTH_M = 350.0
#: Each page's quantity as its title names it.
LONG_PAGE_WORDS = {
    "charge": "chargeability",
    "rho": "resistivity",
    "chi": "magnetic susceptibility",
}

#: A panel's rectangle and what it shows: (left, bottom, width, height) as fractions of the
#: page and (x0, x1, z0, z1) in metres.
View = tuple[tuple[float, float, float, float], tuple[float, float, float, float]]


@dataclass
class LongSection:
    """A long section and where the panels of its pages lie: ``views`` holds, for each number
    of panels a page of it draws, each panel's :data:`View`, top to bottom, every page at the
    section's one true scale (:func:`long_views`).

    A long section along an IP line that a joint 3-D model holds also has the joint model's
    panels (``joints``, ``drill_package_joint``): the same section, its IP drawn from the joint
    model (``joint``, the model's chargeability fit as drawn) on the line's own stretch, drawn
    below the line's own panel of each IP quantity on that quantity's page. ``floor`` is the
    elevation the section must reach down to (``LONG_DEPTH_M`` below its lowest ground)."""

    name: str
    label: str
    axis: str
    sec: Section
    views: dict[int, list[View]] = field(default_factory=dict)
    joint: Any = None
    joints: list[LongSection] = field(default_factory=list)
    floor: float | None = None


def long_sections(D: PackageDrawing) -> list[LongSection]:
    """A long section along each IP line the specification reads and through each target volume
    no line passes over, along its long axis. A package of holes draws only those a drawn hole
    lies within the long section's window of (the window in which the section projects holes
    onto itself): a line no hole of the package comes near says nothing about the holes it
    proposes. Where none has one, the one nearest a drawn hole is kept, so the package still
    shows the IP evidence beside its holes. An evidence package, of no hole, draws every one.
    Each is drawn over its own extent from above its ground to at least ``LONG_DEPTH_M`` below
    it, its pages at one true scale (:func:`long_views`), its grid as deep as its deepest
    panel reaches."""

    S = D.scene
    planes: list[tuple[Any, str, str, str, np.ndarray, Any]] = [
        (
            L.line,
            f"{L.line_id} (IP line)",
            f"{L.line_id} station (m)",
            L.line_id,
            np.arange(5 * math.floor(L.line.s.min() / 5), L.line.s.max() + 0.1, 5.0),
            L,
        )
        for L in S.ip_lines
    ]
    for volume in S.volumes:
        if volume["line"] is not None:
            continue
        strike = num(volume["geometry"].get("strike_deg"))
        azimuth = strike if np.isfinite(strike) else 90.0
        row = volume["row"]
        planes.append(
            (
                StraightPlane(row["centroid_easting"], row["centroid_northing"], azimuth),
                f"through {volume['name']} along azimuth {azimuth:.0f}",
                f"distance from the volume's centre along azimuth {azimuth:.0f} (m)",
                volume["name"].replace(" ", "_"),
                np.arange(-600.0, 600.1, 5.0),
                None,
            )
        )
    window = S.settings.long_window_m
    offsets = [_nearest_design(S.designs, plane, xs) for plane, *_, xs, _ in planes]
    near = [offset <= window or not S.designs for offset in offsets]
    if planes and not any(near):
        near[int(np.argmin(offsets))] = True
    out = []
    for (plane, label, axis, name, xs, line), kept in zip(planes, near, strict=True):
        if not kept:
            continue
        e, n = plane.xy(xs)
        ground = S.ground(e, n)
        z0 = 10 * math.floor((np.nanmin(ground) - LONG_DEPTH_M) / 10)
        z1 = 10 * math.ceil((np.nanmax(ground) + 70.0) / 10)
        # A joint 3-D model holding the line draws a panel of its own below the line's on the
        # chargeability and resistivity pages (``drill_package_joint``).
        joints = (
            sum(model.fit_of(line.line_id) is not None for model in S.joint_models)
            if line is not None
            else 0
        )
        views = long_views((xs[0], xs[-1], z0, z1), 1 + joints)
        deepest = min(limits[2] for drawn in views.values() for _, limits in drawn)
        zs = np.arange(z1, deepest - 5.0, -5.0)[::-1]
        section = Section(D, name, plane, xs, zs, limits=views[1][0][1])
        out.append(LongSection(name, label, axis, section, views, floor=z0))
    return out


def _nearest_design(designs, plane, xs: np.ndarray) -> float:
    """The least distance off ``plane`` (metres) at which any of ``designs``' traces passes along
    the section's extent ``xs``; infinite where none does."""

    nearest = math.inf
    for d in designs:
        x, offset = plane.project(d["e"], d["n"])
        along = (np.asarray(x) >= xs[0]) & (np.asarray(x) <= xs[-1])
        if along.any():
            nearest = min(nearest, float(np.min(np.abs(np.asarray(offset)[along]))))
    return nearest


def long_slots(count: int) -> list[tuple[float, float, float, float]]:
    """The slots of a long section page's ``count`` panels, top to bottom: across the figure
    area less the elevation axis to their left and the colour bar to their right, and down it
    less each panel's title and the station axis under the lowest. An upper panel draws no
    station labels, so only its tick marks and the lower panel's title lie between two
    panels."""

    left = frame.LEFT + frame.x_room(frame.Y_AXIS_IN)
    across = frame.FIGURE_RIGHT - frame.x_room(frame.BAR_IN) - left
    title = frame.title_room(LONG_TITLE_LINES)
    apart = title + frame.y_room(frame.TICK_IN)
    top = frame.CONTENT_TOP - title
    bottom = frame.BOTTOM + frame.y_room(frame.X_AXIS_IN)
    height = (top - bottom - apart * (count - 1)) / count
    return [(left, top - (i + 1) * height - i * apart, across, height) for i in range(count)]


def long_views(window, count: int) -> dict[int, list[View]]:
    """Where the panels of a long section's pages lie and what each shows: for its pages of
    ``count`` panels, one above the other, and of one panel. ``window`` (x0, x1, z0, z1) is the
    section's extent from above its ground down to its floor.

    Every page of the section is at one true scale, the larger at which the window fits each
    of ``count`` stacked slots (``ip_section_display.line_views``), so a hole is at the same
    place on every page and the panels are as wide on each: across the whole slot where the
    section is long enough for its depth, else as wide as that scale makes them. Each panel
    shows from the window's top as far down as its slot reaches, so a page of one panel, whose
    slot is the figure area's whole height, reaches deeper than a page of several."""

    x0, x1, _, z1 = window
    stacked = line_views([window] * count, long_slots(count), frame.PAGE)
    (_, _, across, _), _ = stacked[0]
    inches_per_metre = across * frame.PAGE[0] / (x1 - x0)
    ((left, bottom, _, up),) = long_slots(1)
    single = ((left, bottom, across, up), (x0, x1, z1 - up * frame.PAGE[1] / inches_per_metre, z1))
    return {1: [single], count: stacked} if count > 1 else {1: [single]}


def long_section_sheets(
    D: PackageDrawing, longs: list[LongSection], stem: str
) -> list[tuple[Callable[[], Any], str]]:
    """How to draw each page of ``longs`` and its file name: per long section a page of
    chargeability, one of resistivity and, where the area has a magnetic model, one of magnetic
    susceptibility (an area no magnetic survey covers gets no empty page), in that order, named
    ``<stem>_Long_Section_<name>_<Quantity>.png`` so a section's pages sort together. Each page
    holds a panel per model of its quantity (``panels_of``): where a joint 3-D model holds the
    line, its chargeability and resistivity are drawn below the line's own 2.5-D panel of each,
    so the two models are compared on one page at one scale (the owner's request of 3 December
    2026)."""

    pages = []
    for ls in longs:
        for kind, quantity in PANEL_QUANTITIES.items():
            if kind == "chi" and not D.scene.mag_paths:
                continue
            name = f"{stem}_Long_Section_{ls.name}_{quantity.capitalize()}"
            pages.append((lambda ls=ls, kind=kind: long_section_figure(D, ls, kind), f"{name}.png"))
    return pages


def panels_of(ls: LongSection, kind: str) -> list[LongSection]:
    """The panels of ``ls``'s page of ``kind``, top to bottom: the section's own, then each joint
    3-D model's for chargeability and resistivity (a joint model holds no susceptibility)."""

    return [ls, *(ls.joints if kind != "chi" else ())]


def long_section_figure(D: PackageDrawing, ls: LongSection, kind: str):
    """The page of ``ls`` for one quantity (``kind``, a key of ``PANEL_QUANTITIES``): a panel per
    model of the quantity (``panels_of``), one above the other across the figure area at the
    section's one true scale with their colour bars, so a hole is at the same place in each and
    on each page of the section; the notes and the key in the column beside them.

    The pages of a long section share its extent, though each quantity's model reaches its own
    depth and extent: a 2.5-D IP model stops a few hundred metres down and at its line's end
    electrodes, a 3-D magnetic model runs far deeper. Each panel keeps the whole frame, the
    ground past its model hatched over no colour and its model's base dashed
    (``drill_package_sections.draw_panel``), and its key names them where it draws them."""

    S = D.scene
    own = {
        "charge": "Chargeability (mV/V, linear over each line's 2nd-98th percentiles), 2.5-D IP "
        "model within the electrode spread",
        "rho": "Resistivity (ohm m, log10 over each line's 2nd-98th percentiles), 2.5-D IP model "
        "within the electrode spread",
        "chi": f"Magnetic susceptibility (SI, linear 0-{D.chi_top:g}), 3-D model "
        f"{', '.join(S.mag_names)}",
    }[kind]
    panels = panels_of(ls, kind)
    stacked = len(panels) > 1
    captions = [panel.joint.caption[kind] if panel.joint is not None else own for panel in panels]
    if stacked:
        # The depth of investigation's words stay on the first panel; the notes say how each
        # joint model's own is drawn.
        captions = [
            f"{'abcdefgh'[i]}. {caption}" + (f"; {doi_caption(D)}" if i == 0 else "")
            for i, caption in enumerate(captions)
        ]
    else:
        captions = [f"{captions[0]}; {doi_caption(D)}"]
    views = ls.views[len(panels)]
    fig = plt.figure(figsize=frame.PAGE)
    quantity = LONG_PAGE_WORDS[kind]
    if ls.joint is not None:
        quantity += ", joint 3-D model"
    elif stacked:
        joints = len(panels) - 1
        quantity += (
            ", 2.5-D model above the joint 3-D model"
            if joints == 1
            else f", 2.5-D model above {joints} joint 3-D models"
        )
    # A heading too long for one line breaks after the quantity, so a section's pages break it
    # alike.
    frame.heading(
        fig,
        [
            f"{S.title}: long section {ls.label}, {quantity},",
            f"ground to at least {LONG_DEPTH_M:.0f} m below it, true scale (1:1)"
            f"{S.at.replace(' at ', '; targets and designs at ')}",
        ],
    )
    # A title may run past a narrow panel to the figure area's edge, where nothing else lies.
    titled = (frame.FIGURE_RIGHT - views[0][0][0]) * frame.PAGE[0]
    L = next((L for L in S.ip_lines if L.line is ls.sec.plane), None)
    based = hatched = False
    for i, (panel, caption, (rect, limits)) in enumerate(zip(panels, captions, views, strict=True)):
        sec = copy.copy(panel.sec)
        sec.limits = limits
        ax = fig.add_axes(rect)
        drew_base, drew_hatch = draw_panel(
            ax, frame.colour_bar(ax, rect), D, sec, kind, long_section=True,
            window=S.settings.long_window_m,
        )  # fmt: skip
        based, hatched = based or drew_base, hatched or drew_hatch
        frame.fit_title(ax, caption, titled, LONG_TITLE_LINES)
        if i < len(panels) - 1:
            ax.tick_params(labelbottom=False)
        else:
            ax.set_xlabel(ls.axis, fontsize=6.2)
        if L is not None:
            for s in (L.electrode_from, L.electrode_to):
                ax.axvline(s, color="purple", lw=0.6, ls=":", zorder=3)
    rect, limits = views[0]
    scale = scale_denominator(limits[:2], rect, frame.PAGE)
    notes = _notes(D, scale) + "".join(
        f" {panel.joint.note}" for panel in panels if panel.joint is not None
    )
    blocks = [
        frame.text_block(notes, 6.2),
        frame.legend_block(_key(S, kind, based=based, hatched=hatched), 6.0, frameon=False),
    ]
    bars = composite_block(D)
    if bars is not None:
        blocks.append(bars)
    frame.stack(fig, frame.COLUMN, blocks)
    return fig


def _notes(D: PackageDrawing, scale: float) -> str:
    """What a long section's page draws, in words, at its ``scale`` on A4."""

    S = D.scene
    programme = any(d["programme"] for d in S.designs)
    options = any(not d["programme"] for d in S.designs)
    return (
        f"Scale about 1:{scale:,.0f} on A4. EPSG:{S.epsg}; elevations {S.vertical_datum}. "
        f"Holes within {S.settings.long_window_m:.0f} m projected with their distance off the section"
        + (
            f"; drilled holes carry their {composite_words(S)} ({', '.join(S.elements)}, "
            f"{palette_name('concentration')}, log) as strips beside them. "
            if S.holes
            else ". "
        )
        + (
            "Programme holes thick with their deviation envelope and p50 target entry to exit; "
            if programme
            else ""
        )
        + ("Pareto-optimal options thin blue. " if options else "")
        + ("Magenta = target volume. " if S.volumes else "")
        + "Purple dotted = end electrodes of the line. Thin black line = depth of investigation "
        f"(IP and DC index {S.ip_doi_level}, magnetic sensitivity index {S.mag_doi_level}). "
        + colour_caption(D)
    )


def _key(S: PackageScene, kind: str, *, based: bool = False, hatched: bool = False) -> list[Any]:
    """The symbols of a long section's page of ``kind``; only the chargeability page draws the
    chargeable threshold, and the model's base and the hatch over ground no model reaches are
    keyed where its panel draws them (``based``, ``hatched``,
    ``drill_package_sections.draw_panel``)."""

    stroke = [pe.withStroke(linewidth=3.4, foreground="black")]
    handles: list[Any] = _drilled_key(S, "vertical")
    if S.volumes:
        handles.append(plt.Line2D([], [], color=REGION_COLOUR, lw=1.6, label="target volume"))
    handles.append(plt.Line2D([], [], label="depth of investigation", **DOI_LINE))
    handles += no_model_key(based=based, hatched=hatched)
    if kind == "charge":
        handles.append(
            plt.Line2D(
                [], [], color="black", lw=0.6, ls=CONTOUR_DASHES, label="chargeable threshold"
            )
        )
    if any(not d["programme"] for d in S.designs):
        handles.append(
            plt.Line2D(
                [],
                [],
                color=OPTION_COLOUR,
                lw=0.7,
                path_effects=[pe.withStroke(linewidth=1.5, foreground="black")],
                label="Pareto-optimal design option",
            )
        )
    if any(d["programme"] for d in S.designs):
        handles.append(
            plt.Rectangle((0, 0), 1, 1, fc="0.45", alpha=0.35, label="deviation envelope (p5-p95)")
        )
    handles += [
        plt.Line2D(
            [],
            [],
            color=design_colour(d),
            lw=2.0,
            path_effects=stroke,
            label=f"{d['name']}: az {d['azimuth_grid']:.0f} grid, dip {d['dip']:.0f}, {d['length']:.0f} m",
        )
        for d in S.designs
        if d["programme"]
    ]
    return handles
