"""The drill design package's long sections: which IP lines and target volumes get one
(those a drawn hole lies by) and the pages each is drawn on, one per quantity, each holding a
panel per model of that quantity, one above the other.
"""

from __future__ import annotations

import copy
import math
import textwrap
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np

from mining_pipeline.core.drilling.package_models import StraightPlane, num
from mining_pipeline.core.drilling.package_scene import PackageScene, composite_words
from mining_pipeline.products.drill_package_sections import (
    A4L,
    COMPOSITE_CMAP,
    OPTION_COLOUR,
    PANEL_QUANTITIES,
    REGION_COLOUR,
    PackageDrawing,
    Section,
    _drilled_key,
    colour_caption,
    design_colour,
    doi_caption,
    draw_panel,
    no_model_key,
    palette_name,
    tidy_log_bar,
)
from mining_pipeline.products.ip_section_display import (
    CONTOUR_DASHES,
    DOI_LINE,
    line_views,
    scale_denominator,
)

#: A long section's one panel slot on each of its A4 landscape pages, as wide as the page holds
#: with the elevation axis to its left and the colour bar and its label to its right. Above it is
#: room for a title of two lines and notes of eight, below it for the key.
LONG_PANEL = (0.06, 0.18, 0.81, 0.58)
#: The height kept between two panels of one page, as a fraction of the page: this much beside
#: ``LONG_TITLE_LINE`` for each line of the lower panel's title. The upper panel shares the lower
#: one's stations and draws no station labels of its own.
LONG_GAP = 0.012
#: One line of a panel's title (6.4 points, spaced at 1.25), as a fraction of the A4 page's height.
LONG_TITLE_LINE = 6.4 * 1.25 / 72 / 8.27
#: The characters a panel's title holds on one line across ``LONG_PANEL``'s width.
LONG_TITLE_CHARS = 175
#: A long section is drawn from above its ground to at least this far below it.
LONG_DEPTH_M = 350.0
#: Each page's quantity as its title names it.
LONG_PAGE_WORDS = {
    "charge": "chargeability",
    "rho": "resistivity",
    "chi": "magnetic susceptibility",
}


@dataclass
class LongSection:
    """A long section and its panel on its pages (left, bottom, width, height as fractions of
    the page), narrower than ``LONG_PANEL`` where its depth needs more height than the slot has
    at the scale its length would fill it at.

    A long section along an IP line that a joint 3-D model holds also has the joint model's
    panels (``joints``, ``drill_package_joint``): the same section, its IP drawn from the joint
    model (``joint``, the model's chargeability fit as drawn) on the line's own stretch, drawn
    below the line's own panel of each IP quantity on that quantity's page. ``floor`` is the
    elevation the section must reach down to (``LONG_DEPTH_M`` below its lowest ground), which a
    page of several panels draws it to."""

    name: str
    label: str
    axis: str
    sec: Section
    panel: tuple[float, float, float, float] = LONG_PANEL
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
    Each is drawn from above its ground to at least ``LONG_DEPTH_M`` below it over its own
    extent, at the true scale at which it fills its panel's width (``ip_section_display.line_views``):
    deeper where the panel holds more, and on a narrower panel where its depth needs more height
    than the panel has, so nothing past its ends is drawn."""

    S = D.scene
    planes: list[tuple[Any, str, str, str, np.ndarray]] = [
        (
            L.line,
            f"{L.line_id} (IP line)",
            f"{L.line_id} station (m)",
            L.line_id,
            np.arange(5 * math.floor(L.line.s.min() / 5), L.line.s.max() + 0.1, 5.0),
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
            )
        )
    window = S.settings.long_window_m
    offsets = [_nearest_design(S.designs, plane, xs) for plane, *_, xs in planes]
    near = [offset <= window or not S.designs for offset in offsets]
    if planes and not any(near):
        near[int(np.argmin(offsets))] = True
    out = []
    for (plane, label, axis, name, xs), kept in zip(planes, near, strict=True):
        if not kept:
            continue
        e, n = plane.xy(xs)
        ground = S.ground(e, n)
        z0 = 10 * math.floor((np.nanmin(ground) - LONG_DEPTH_M) / 10)
        z1 = 10 * math.ceil((np.nanmax(ground) + 70.0) / 10)
        ((panel, limits),) = line_views([(xs[0], xs[-1], z0, z1)], [LONG_PANEL], A4L)
        zs = np.arange(z1, limits[2] - 5.0, -5.0)[::-1]
        section = Section(D, name, plane, xs, zs, limits=limits)
        out.append(LongSection(name, label, axis, section, panel, floor=z0))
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


def page_views(ls: LongSection, count: int, gap: float = LONG_GAP) -> list[tuple[tuple, tuple]]:
    """Where each of ``count`` panels of ``ls``'s page lies and what it shows, top to bottom (as
    ``ip_section_display.line_views``). One panel keeps the section's own panel and frame. Several
    share ``LONG_PANEL``'s height, ``gap`` between them for the lower one's title, at one
    true scale, each drawn from above the ground to the section's ``floor``, or deeper where its
    slot holds more: never deeper than the section's own frame, which fills a slot of the whole
    height."""

    if count == 1:
        return [(ls.panel, ls.sec.limits)]
    left, bottom, across, up = LONG_PANEL
    height = (up - gap * (count - 1)) / count
    rects = [
        (left, bottom + (count - 1 - i) * (height + gap), across, height) for i in range(count)
    ]
    x0, x1, _, z1 = ls.sec.limits
    floor = ls.floor if ls.floor is not None else ls.sec.limits[2]
    return line_views([(x0, x1, floor, z1)] * count, rects, A4L)


def long_section_figure(D: PackageDrawing, ls: LongSection, kind: str):
    """The page of ``ls`` for one quantity (``kind``, a key of ``PANEL_QUANTITIES``): a panel per
    model of the quantity (``panels_of``), one above the other at one true scale with their colour
    bars and on one stretch of the section, so a hole is at the same place in each; the notes
    above them and the key below.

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

    def titles(views) -> list[str]:
        return [
            textwrap.fill(caption, int(LONG_TITLE_CHARS * rect[2] / LONG_PANEL[2]))
            for caption, (rect, _) in zip(captions, views, strict=True)
        ]

    views = page_views(ls, len(panels))
    if stacked:
        below = max(title.count("\n") + 1 for title in titles(views)[1:])
        views = page_views(ls, len(panels), LONG_GAP + below * LONG_TITLE_LINE)
    fig = plt.figure(figsize=A4L)
    L = next((L for L in S.ip_lines if L.line is ls.sec.plane), None)
    based = hatched = False
    for i, (panel, title, (rect, limits)) in enumerate(
        zip(panels, titles(views), views, strict=True)
    ):
        sec = copy.copy(panel.sec)
        sec.limits = limits
        ax = fig.add_axes(rect)
        # The colour bar is as thick on the page whatever its panel's width.
        cax = ax.inset_axes((1.01, 0.0, 0.012 * LONG_PANEL[2] / rect[2], 1.0))
        drew_base, drew_hatch = draw_panel(
            ax, cax, D, sec, kind, long_section=True, window=S.settings.long_window_m
        )
        based, hatched = based or drew_base, hatched or drew_hatch
        ax.set_title(title, fontsize=6.4, loc="left")
        if i < len(panels) - 1:
            ax.tick_params(labelbottom=False)
        else:
            ax.set_xlabel(ls.axis, fontsize=6.2)
        if stacked:
            # A colour bar's words wrapped to its bar, which is shorter on a page of several.
            reach = int(rect[3] * A4L[1] * 72 / (0.55 * 6))
            words = cax.get_ylabel().split("\n")
            cax.set_ylabel(
                "\n".join(part for line in words for part in textwrap.wrap(line, reach)),
                fontsize=6,
            )
        if L is not None:
            for s in (L.electrode_from, L.electrode_to):
                ax.axvline(s, color="purple", lw=0.6, ls=":", zorder=3)
    # The page holds about 118 characters of the bold title across. A longer title breaks after
    # the quantity, so a section's pages break it alike, and the notes start below it.
    width = 118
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
    heading = [
        f"{S.title}: long section {ls.label}, {quantity},",
        f"ground to at least {LONG_DEPTH_M:.0f} m below it, true scale (1:1)"
        f"{S.at.replace(' at ', '; targets and designs at ')}",
    ]
    if len(" ".join(heading)) <= width:
        heading = [" ".join(heading)]
    heading = [line for part in heading for line in textwrap.wrap(part, width)]
    fig.text(0.04, 0.975, "\n".join(heading), fontsize=11, fontweight="bold", va="top")
    rect, limits = views[0]
    scale = scale_denominator(limits[:2], rect, A4L)
    notes = _notes(D, scale) + "".join(
        f" {panel.joint.note}" for panel in panels if panel.joint is not None
    )
    fig.text(0.04, 0.965 - 0.026 * len(heading), notes, fontsize=6.2, va="top", wrap=True)
    fig.legend(
        handles=_key(S, kind, based=based, hatched=hatched),
        loc="upper left",
        bbox_to_anchor=(LONG_PANEL[0], 0.13),
        ncol=3,
        fontsize=6.0,
        frameon=False,
    )
    for i, el in enumerate([el for el in S.elements if el in D.composite_norms]):
        bar = plt.colorbar(
            plt.cm.ScalarMappable(norm=D.composite_norms[el], cmap=COMPOSITE_CMAP),
            cax=fig.add_axes((0.64 + i * 0.085, 0.11, 0.07, 0.012)),
            orientation="horizontal",
        )
        tidy_log_bar(bar, 5.5)
        bar.set_label(f"drilled {el} (%)", fontsize=6)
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
