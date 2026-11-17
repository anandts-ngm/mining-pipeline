"""The drill design package's long sections: which IP lines and target volumes get one
(those a drawn hole lies by) and the page each is drawn on.
"""

from __future__ import annotations

import math
import textwrap
from dataclasses import dataclass
from typing import Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np

from mining_pipeline.core.drilling.package_models import StraightPlane, num
from mining_pipeline.core.drilling.package_scene import composite_words
from mining_pipeline.products.drill_package_sections import (
    A4L,
    COMPOSITE_CMAP,
    OPTION_COLOUR,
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
    section_views,
)

#: A long section's panels on its A4 landscape page: a. and b. on top, c. below a.; the slot
#: below b. holds the key.
LONG_PANELS = ((0.05, 0.45, 0.36, 0.30), (0.56, 0.45, 0.36, 0.30), (0.05, 0.06, 0.36, 0.30))


@dataclass
class LongSection:
    name: str
    label: str
    axis: str
    sec: Section


def long_sections(D: PackageDrawing) -> list[LongSection]:
    """A long section along each IP line the specification reads and through each target volume
    no line passes over, along its long axis. A package of holes draws only those a drawn hole
    lies within the long section's window of (the window in which the section projects holes
    onto itself): a line no hole of the package comes near says nothing about the holes it
    proposes. Where none has one, the one nearest a drawn hole is kept, so the package still
    shows the IP evidence beside its holes. An evidence package, of no hole, draws every one.
    Each is drawn from above its ground to at least 350 m below it, deeper where its panels hold
    more at true scale, and blank past its end where they are longer than it."""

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
        z0 = 10 * math.floor((np.nanmin(ground) - 350.0) / 10)
        z1 = 10 * math.ceil((np.nanmax(ground) + 70.0) / 10)
        (limits, *_) = section_views([(xs[0], xs[-1], z0, z1)] * 3, LONG_PANELS, A4L)
        zs = np.arange(z1, limits[2] - 5.0, -5.0)[::-1]
        out.append(LongSection(name, label, axis, Section(D, name, plane, xs, zs, limits=limits)))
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


def long_section_figure(D: PackageDrawing, ls: LongSection):
    S = D.scene
    sec = ls.sec
    short = "thin black line = depth of investigation"
    kinds = [
        (
            "charge",
            "a. Chargeability (mV/V, linear over each line's 2nd-98th percentiles), 2.5-D IP model within "
            f"the electrode spread; {doi_caption(D)}",
        ),
        ("rho", f"b. Resistivity (ohm m, log10), same model; {short}"),
        (
            "chi",
            f"c. Magnetic susceptibility (SI, linear 0-{D.chi_top:g}), 3-D model {', '.join(S.mag_names)}; {short}",
        ),
    ]
    fig = plt.figure(figsize=A4L)
    L = next((L for L in S.ip_lines if L.line is sec.plane), None)
    for (kind, title), rect in zip(kinds, LONG_PANELS, strict=True):
        ax = fig.add_axes(rect)
        cax = ax.inset_axes((1.02, 0.0, 0.03, 1.0))
        draw_panel(ax, cax, D, sec, kind, long_section=True, window=S.settings.long_window_m)
        ax.set_title(textwrap.fill(title, 100), fontsize=6.4, loc="left")
        ax.set_xlabel(ls.axis, fontsize=6.2)
        if L is not None:
            for s in (L.electrode_from, L.electrode_to):
                ax.axvline(s, color="purple", lw=0.6, ls=":", zorder=3)
    scale = (sec.limits[1] - sec.limits[0]) / (LONG_PANELS[0][2] * A4L[0] * 0.0254)
    fig.text(
        0.04,
        0.975,
        f"{S.title}: long section {ls.label}, ground to at least 350 m below it, true scale "
        "(1:1)"
        f"{S.at.replace(' at ', '; targets and designs at ')}",
        fontsize=11,
        fontweight="bold",
        va="top",
    )
    programme = any(d["programme"] for d in S.designs)
    options = any(not d["programme"] for d in S.designs)
    fig.text(
        0.04,
        0.935,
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
        + colour_caption(D),
        fontsize=6.2,
        va="top",
        wrap=True,
    )
    stroke = [pe.withStroke(linewidth=3.4, foreground="black")]
    handles: list[Any] = _drilled_key(S, "vertical")
    if S.volumes:
        handles.append(plt.Line2D([], [], color=REGION_COLOUR, lw=1.6, label="target volume"))
    handles += [
        plt.Line2D([], [], label="depth of investigation", **DOI_LINE),
        plt.Line2D(
            [], [], color="black", lw=0.6, ls=CONTOUR_DASHES, label="chargeable threshold (a.)"
        ),
    ]
    if options:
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
    if programme:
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
    fig.legend(
        handles=handles,
        loc="upper left",
        bbox_to_anchor=(0.56, 0.37),
        ncol=2,
        fontsize=6.0,
        frameon=False,
    )
    for i, el in enumerate([el for el in S.elements if el in D.composite_norms]):
        cax = fig.add_axes((0.58 + i * 0.11, 0.075, 0.09, 0.012))
        bar = plt.colorbar(
            plt.cm.ScalarMappable(norm=D.composite_norms[el], cmap=COMPOSITE_CMAP),
            cax=cax,
            orientation="horizontal",
        )
        tidy_log_bar(bar, 5.5)
        bar.set_label(f"drilled {el} (%)", fontsize=6)
    return fig
