"""The drill design package's long sections: which IP lines and target volumes get one
(those a drawn hole lies by) and the pages each is drawn on, one per quantity.
"""

from __future__ import annotations

import math
import textwrap
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np

from mining_pipeline.core.drilling.package_models import StraightPlane, num
from mining_pipeline.core.drilling.package_scene import PackageScene, composite_words
from mining_pipeline.products.drill_package_sections import (
    A4L,
    COMPOSITE_CMAP,
    DISPLAY_STEP_M,
    OPTION_COLOUR,
    PANEL_FIELDS,
    PANEL_QUANTITIES,
    REGION_COLOUR,
    PackageDrawing,
    Section,
    _drilled_key,
    colour_caption,
    design_colour,
    doi_caption,
    draw_panel,
    palette_name,
    tidy_log_bar,
)
from mining_pipeline.products.ip_section_display import (
    CONTOUR_DASHES,
    DOI_LINE,
    filled_floor,
    line_views,
    scale_denominator,
)

#: A long section's one panel slot on each of its A4 landscape pages, as wide as the page holds
#: with the elevation axis to its left and the colour bar and its label to its right. Above it is
#: room for a title of two lines and notes of eight, below it for the key.
LONG_PANEL = (0.06, 0.18, 0.81, 0.58)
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
    at the scale its length would fill it at."""

    name: str
    label: str
    axis: str
    sec: Section
    panel: tuple[float, float, float, float] = LONG_PANEL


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
        out.append(LongSection(name, label, axis, section, panel))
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
    chargeability, one of resistivity and one of magnetic susceptibility, in that order, named
    ``<stem>_Long_Section_<name>_<Quantity>.png`` so a section's pages sort together."""

    return [
        (
            lambda ls=ls, kind=kind: long_section_figure(D, ls, kind),
            f"{stem}_Long_Section_{ls.name}_{quantity.capitalize()}.png",
        )
        for ls in longs
        for kind, quantity in PANEL_QUANTITIES.items()
    ]


def long_section_figure(D: PackageDrawing, ls: LongSection, kind: str):
    """The page of ``ls`` for one quantity (``kind``, a key of ``PANEL_QUANTITIES``): its panel
    across the page at true scale with its colour bar, the notes above it and the key below.

    The three pages of a long section share its frame, but each quantity's model reaches its own
    depth: a 2.5-D IP model stops a few hundred metres down, its base stepping with the ground,
    while a 3-D magnetic model runs far deeper. A page is drawn no deeper than its model fills
    every column (``ip_section_display.filled_floor``), its panel cut short at the same scale with
    its top kept, rather than run on blank below the model."""

    S = D.scene
    sec = ls.sec
    caption = {
        "charge": "Chargeability (mV/V, linear over each line's 2nd-98th percentiles), 2.5-D IP "
        "model within the electrode spread",
        "rho": "Resistivity (ohm m, log10 over each line's 2nd-98th percentiles), 2.5-D IP model "
        "within the electrode spread",
        "chi": f"Magnetic susceptibility (SI, linear 0-{D.chi_top:g}), 3-D model "
        f"{', '.join(S.mag_names)}",
    }[kind]
    fig = plt.figure(figsize=A4L)
    ax = fig.add_axes(ls.panel)
    cax = ax.inset_axes((1.01, 0.0, 0.012, 1.0))
    draw_panel(ax, cax, D, sec, kind, long_section=True, window=S.settings.long_window_m)
    panel, (z0, z1) = ls.panel, sec.limits[2:]
    floor = filled_floor(sec.fine[f"{PANEL_FIELDS[kind][0]}_display"], sec.fzs, DISPLAY_STEP_M)
    if floor is not None and floor > z0:
        left, bottom, width, height = panel
        kept = height * (z1 - floor) / (z1 - z0)
        panel = (left, bottom + height - kept, width, kept)
        ax.set_position(panel)
        ax.set_ylim(floor, z1)
        z0 = floor
    # The deepest the page reaches below the section's lowest ground, in whole tens of metres.
    reached = 10 * math.floor((float(np.nanmin(sec.ground)) - z0) / 10)
    ax.set_title(textwrap.fill(f"{caption}; {doi_caption(D)}", 175), fontsize=6.4, loc="left")
    ax.set_xlabel(ls.axis, fontsize=6.2)
    L = next((L for L in S.ip_lines if L.line is sec.plane), None)
    if L is not None:
        for s in (L.electrode_from, L.electrode_to):
            ax.axvline(s, color="purple", lw=0.6, ls=":", zorder=3)
    # The page holds about 118 characters of the bold title across. A longer title breaks after
    # the quantity, so a section's three pages break it alike, and the notes start below it.
    width = 118
    depth = (
        f"ground to at least {LONG_DEPTH_M:.0f} m below it"
        if reached >= LONG_DEPTH_M
        else f"ground to the model's base, {reached:.0f} m below its lowest ground"
    )
    heading = [
        f"{S.title}: long section {ls.label}, {LONG_PAGE_WORDS[kind]},",
        f"{depth}, true scale (1:1){S.at.replace(' at ', '; targets and designs at ')}",
    ]
    if len(" ".join(heading)) <= width:
        heading = [" ".join(heading)]
    heading = [line for part in heading for line in textwrap.wrap(part, width)]
    fig.text(0.04, 0.975, "\n".join(heading), fontsize=11, fontweight="bold", va="top")
    scale = scale_denominator(sec.limits[:2], ls.panel, A4L)
    fig.text(
        0.04,
        0.965 - 0.026 * len(heading),
        _notes(D, scale),
        fontsize=6.2,
        va="top",
        wrap=True,
    )
    # The key and the drilled-grade bars keep their place under the panel when it is cut short.
    below = panel[1] - LONG_PANEL[1]
    fig.legend(
        handles=_key(S, kind),
        loc="upper left",
        bbox_to_anchor=(LONG_PANEL[0], 0.13 + below),
        ncol=3,
        fontsize=6.0,
        frameon=False,
    )
    for i, el in enumerate([el for el in S.elements if el in D.composite_norms]):
        bar = plt.colorbar(
            plt.cm.ScalarMappable(norm=D.composite_norms[el], cmap=COMPOSITE_CMAP),
            cax=fig.add_axes((0.64 + i * 0.085, 0.11 + below, 0.07, 0.012)),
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


def _key(S: PackageScene, kind: str) -> list[Any]:
    """The symbols of a long section's page of ``kind``; only the chargeability page draws the
    chargeable threshold."""

    stroke = [pe.withStroke(linewidth=3.4, foreground="black")]
    handles: list[Any] = _drilled_key(S, "vertical")
    if S.volumes:
        handles.append(plt.Line2D([], [], color=REGION_COLOUR, lw=1.6, label="target volume"))
    handles.append(plt.Line2D([], [], label="depth of investigation", **DOI_LINE))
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
