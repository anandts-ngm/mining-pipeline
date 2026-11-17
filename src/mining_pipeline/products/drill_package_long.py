"""The drill design package's long sections: which IP lines and target volumes get one
(those a drawn hole lies by) and the page each is drawn on.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np

from mining_pipeline.core.drilling.package_models import StraightPlane, num
from mining_pipeline.core.drilling.package_scene import composite_words
from mining_pipeline.products import sheet_package
from mining_pipeline.products.drill_package_sections import (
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
from mining_pipeline.products.ip_section_display import CONTOUR_DASHES, DOI_LINE

#: Every long section's page width, left margin and panel width and height, in inches.
LONG_PAGE_IN, LONG_LEFT_IN, LONG_PANEL_IN = 18.0, 1.3, (14.3, 6.0)


@dataclass
class LongSection:
    name: str
    label: str
    axis: str
    sec: Section


def long_sections(D: PackageDrawing) -> list[LongSection]:
    """A long section along each IP line the specification reads and through each target volume
    no line passes over, along its long axis, but only where a drawn hole lies within the long
    section's window of it (the window in which the section projects holes onto itself): a line
    no hole of the package comes near says nothing about the holes the package proposes. Where no
    line or volume has one, the one nearest a drawn hole is kept, so the package still shows the
    IP evidence beside its holes. Each is drawn from above its ground to at least 350 m below it,
    deeper where its panels hold more at true scale, and blank past its end where they are longer
    than it."""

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
    near = [offset <= window for offset in offsets]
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
        limits = sheet_package.to_aspect(
            (xs[0], xs[-1], z0, z1), LONG_PANEL_IN[0] / LONG_PANEL_IN[1], anchor="NW"
        )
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
    W, left, (AW, PH) = LONG_PAGE_IN, LONG_LEFT_IN, LONG_PANEL_IN
    top_h, title_h, bottom_h = 1.25, 0.34, 1.7
    H = top_h + len(kinds) * (PH + title_h) + bottom_h
    fig = plt.figure(figsize=(W, H))

    def frac(x, y, w, h):
        return (x / W, y / H, w / W, h / H)

    y = H - top_h
    ax = None
    for kind, title in kinds:
        y -= title_h + PH
        ax = fig.add_axes(frac(left, y, AW, PH))
        cax = fig.add_axes(frac(left + AW + 0.12, y, 0.14, PH))
        draw_panel(ax, cax, D, sec, kind, long_section=True, window=S.settings.long_window_m)
        ax.set_title(title, fontsize=7.5, loc="left")
        L = next((L for L in S.ip_lines if L.line is sec.plane), None)
        if L is not None:
            for s in (L.electrode_from, L.electrode_to):
                ax.axvline(s, color="purple", lw=0.6, ls=":", zorder=3)
    if ax is not None:
        ax.set_xlabel(ls.axis, fontsize=8)
    scale = (sec.limits[1] - sec.limits[0]) / (AW * 0.0254)
    fig.text(
        left / W,
        1 - 0.3 / H,
        f"{S.title}: long section {ls.label}, ground to at least 350 m below it, true scale "
        "(1:1)"
        f"{S.at.replace(' at ', '; targets and designs at ')}",
        fontsize=14,
        fontweight="bold",
        va="top",
    )
    programme = any(d["programme"] for d in S.designs)
    options = any(not d["programme"] for d in S.designs)
    fig.text(
        left / W,
        1 - 0.68 / H,
        f"Scale about 1:{scale:,.0f} at {W:.0f} x {H:.1f} in. EPSG:{S.epsg}; elevations {S.vertical_datum}. "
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
        fontsize=7.5,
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
        loc="lower left",
        bbox_to_anchor=(left / W, 0.12 / H),
        ncol=4,
        fontsize=7,
        frameon=False,
    )
    for i, el in enumerate([el for el in S.elements if el in D.composite_norms]):
        cax = fig.add_axes(frac(left + AW - 3 * 1.6 + i * 1.6 + 0.2, 0.95, 1.2, 0.1))
        bar = plt.colorbar(
            plt.cm.ScalarMappable(norm=D.composite_norms[el], cmap=COMPOSITE_CMAP),
            cax=cax,
            orientation="horizontal",
        )
        tidy_log_bar(bar, 5.5)
        bar.set_label(f"drilled {el} (%)", fontsize=6)
    return fig
