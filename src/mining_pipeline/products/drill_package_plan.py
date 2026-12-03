"""The plan page of a drill design package: an overview of the run's analysis extent on terrain
relief, and a detail panel for each cluster of target volumes, in the packages' page frame
(``package_frame``)."""

from __future__ import annotations

import math
import textwrap
from typing import Any

import matplotlib.colors
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from shapely.geometry import Point, box
from shapely.ops import substring

from mining_pipeline.core.drilling.package_scene import region_footprint
from mining_pipeline.products import (
    color_ramps,
    drill_package_trenches,
    map_sheets,
    sheet_package,
)
from mining_pipeline.products import package_frame as frame
from mining_pipeline.products.drill_package_sections import (
    A4L,
    HALO,
    OPTION_COLOUR,
    REGION_COLOUR,
    TRENCH_COLOUR,
    PackageDrawing,
    design_colour,
    drilled_campaigns,
)

# Soil stations on the plan: the strongest element's value over its anomaly fence, in four classes
# stepping along the shared geochemistry palette.
_SOIL_RAMP = color_ramps.palette_of("concentration")
SOIL_CLASSES = tuple(
    (low, high, matplotlib.colors.to_hex(color_ramps.sample(_SOIL_RAMP, position)), text)
    for low, high, position, text in (
        (0.0, 0.5, 0.0, "below half the fence"),
        (0.5, 1.0, 1 / 3, "0.5-1 x the fence"),
        (1.0, 2.0, 2 / 3, "1-2 x the fence"),
        (2.0, math.inf, 1.0, "2 x the fence or more"),
    )
)
SOIL_SIZES = {0.0: 2.2, 0.5: 3.0, 1.0: 4.2, 2.0: 5.4}


def draw_relief(ax, D: PackageDrawing, frame, *, alpha: float, credit: bool = True) -> None:
    """The terrain's hillshade over ``frame`` (west, east, south, north), shaded on its own
    cells, with the package's satellite background over it where it draws one, both pictures
    drawn bilinearly (``map_sheets.draw_relief``)."""

    S = D.scene
    relief = map_sheets.terrain_relief(S.terrain_path, frame, S.epsg)
    map_sheets.draw_relief(ax, relief, frame, alpha=alpha, credit=False)
    if D.background is not None:
        D.background.draw(ax, frame, S.epsg, relief, credit=credit)


def draw_polygons(ax, frame, **style) -> None:
    for geometry in frame.geometry:
        if geometry is None:
            continue
        boundary = (
            geometry.boundary if geometry.geom_type in ("Polygon", "MultiPolygon") else geometry
        )
        for part in getattr(boundary, "geoms", [boundary]):
            xs, ys = part.xy
            ax.plot(xs, ys, **style)


def place_labels(ax, labels) -> None:
    """Plan labels, each at the first of a ring of offsets around its point where it lies
    within the map and covers no label placed before; where none does, at the first within the
    map, so a label never runs out over what lies beside the map."""

    ax.apply_aspect()
    renderer = ax.figure.canvas.get_renderer()
    bounds = ax.get_window_extent(renderer)
    placed = []
    ring = [
        (7, 6),
        (7, -6),
        (-7, 6),
        (-7, -6),
        (0, 12),
        (0, -12),
        (12, 18),
        (12, -18),
        (-12, 18),
        (-12, -18),
        (0, 26),
        (0, -26),
        (20, 32),
        (20, -32),
        (-20, 32),
        (-20, -32),
    ]

    def label(text, x, y, i, style):
        dx, dy = ring[i]
        return ax.annotate(
            text,
            (x, y),
            xytext=(dx, dy),
            textcoords="offset points",
            ha="left" if dx > 0 else "right" if dx < 0 else "center",
            va="bottom" if dy > 0 else "top",
            path_effects=HALO,
            arrowprops={"arrowstyle": "-", "color": "0.3", "lw": 0.4} if i >= 4 else None,
            **style,
        )

    # A label keeps a space of about its own height's tenth above and below it and of a
    # character beside it from those placed before, so two names side by side never read as one.
    room = (1.12, 1.1)
    for x, y, text, style in labels:
        style = {"zorder": 18, **style}
        within = None
        for i in range(len(ring)):
            item = label(text, x, y, i, style)
            extent = item.get_window_extent(renderer).expanded(*room)
            inside = bounds.x0 <= extent.x0 and extent.x1 <= bounds.x1
            inside = inside and bounds.y0 <= extent.y0 and extent.y1 <= bounds.y1
            if inside and not any(extent.overlaps(other) for other in placed):
                placed.append(extent)
                break
            if inside and within is None:
                within = i
            item.remove()
        else:
            item = label(text, x, y, 0 if within is None else within, style)
            placed.append(item.get_window_extent(renderer).expanded(*room))


def option_label(ax, text: str, at: tuple[float, float], angle: float) -> None:
    """The design numbers of the options sharing a collar, on a leader standing out from the
    cluster along ``angle`` (radians): as far out as keeps them within the map, else drawn the
    other way, so they never run out over what lies beside the map."""

    ax.apply_aspect()
    renderer = ax.figure.canvas.get_renderer()
    bounds = ax.get_window_extent(renderer)
    tries = [(reach, turn) for turn in (0.0, math.pi) for reach in (55, 40, 28)]
    for k, (reach, turn) in enumerate(tries):
        dx, dy = reach * math.cos(angle + turn), reach * math.sin(angle + turn)
        item = ax.annotate(
            text,
            at,
            xytext=(dx, dy),
            textcoords="offset points",
            fontsize=5.4,
            color="navy",
            ha="left" if dx >= 0 else "right",
            va="center",
            path_effects=HALO,
            zorder=16,
            arrowprops={"arrowstyle": "-", "color": "navy", "lw": 0.5},
        )
        extent = item.get_window_extent(renderer)
        if (
            bounds.x0 <= extent.x0
            and extent.x1 <= bounds.x1
            and bounds.y0 <= extent.y0
            and extent.y1 <= bounds.y1
        ) or k == len(tries) - 1:
            return
        item.remove()


def soil_ratios(D: PackageDrawing) -> pd.DataFrame:
    """Per soil station: position, the element with the largest value over its fence, that value
    and the ratio."""

    S = D.scene
    if S.soil is None or not len(S.soil) or not S.soil_fences:
        return pd.DataFrame()
    soil = S.soil[S.soil.element.isin(S.soil_fences)].copy()
    soil["ratio"] = soil.value_ppm / soil.element.map(S.soil_fences)
    soil = soil[np.isfinite(soil.ratio)]
    return soil.loc[soil.groupby(["population", "sample_id"]).ratio.idxmax()].reset_index(drop=True)


def soil_layer(ax, D: PackageDrawing, view, detail: bool, labels: list) -> None:
    stations = soil_ratios(D)
    if not len(stations):
        return
    for low, high, colour, _ in SOIL_CLASSES:
        for infill, marker, scale in ((False, "o", 1.0), (True, "D", 0.85)):
            part = stations[
                (stations.ratio >= low) & (stations.ratio < high) & (stations.infill == infill)
            ]
            size = SOIL_SIZES[low] * (1.35 if detail else 1.0) * scale
            ax.plot(
                part.easting,
                part.northing,
                marker,
                ms=size,
                mfc=colour,
                mec="black",
                mew=0.3,
                ls="",
                zorder=4.6,
            )
    if detail:
        for r in stations[stations.ratio >= 1.0].itertuples():
            if view.contains(Point(r.easting, r.northing)):
                text = f"{r.element} {r.value_ppm:.0f}" + (" pXRF" if r.infill else "")
                labels.append((r.easting, r.northing, text, {"fontsize": 5.0, "color": "#7f0000"}))


def soil_handles(D: PackageDrawing) -> list:
    stations = soil_ratios(D)
    if not len(stations):
        return []
    fences = D.scene.soil_fences
    handles: list[Any] = [
        plt.Line2D(
            [],
            [],
            marker="o",
            ls="",
            ms=4.5,
            mfc=colour,
            mec="black",
            mew=0.3,
            label=f"soil station: {text}",
        )
        for _, _, colour, text in SOIL_CLASSES
    ]
    if stations.infill.any():
        handles += [
            plt.Line2D(
                [],
                [],
                marker="o",
                ls="",
                ms=4.5,
                mfc="white",
                mec="black",
                mew=0.3,
                label="  circle: laboratory assay",
            ),
            plt.Line2D(
                [],
                [],
                marker="D",
                ls="",
                ms=3.8,
                mfc="white",
                mec="black",
                mew=0.3,
                label="  diamond: pXRF converted to the laboratory scale, where the laboratory took no sample",
            ),
        ]
    values = ", ".join(f"{el} {v:.0f}" for el, v in fences.items())
    handles.append(
        plt.Line2D(
            [], [], ls="", label=f"  (strongest of {', '.join(fences)}; fences {values} ppm)"
        )
    )
    return handles


def nice_bar(span: float) -> float:
    target = span / 5
    exponent = 10 ** math.floor(math.log10(target))
    return max(s * exponent for s in (1, 2, 5) if s * exponent <= target)


def plan_layers(ax, D: PackageDrawing, bounds, detail: bool) -> None:
    S = D.scene
    x0, x1, y0, y1 = bounds
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    view = box(x0, y0, x1, y1)
    labels: list = []
    draw_relief(ax, D, (x0 - 60, x1 + 60, y0 - 60, y1 + 60), alpha=0.6, credit=not detail)
    for coverage in S.coverage:
        for geometry in coverage.geometry:
            for part in getattr(geometry, "geoms", [geometry]):
                xs, ys = part.exterior.xy
                ax.fill(xs, ys, color="teal", alpha=0.07, lw=0, zorder=1)
        draw_polygons(ax, coverage, color="teal", lw=1.0, ls="-.", zorder=2)
    draw_polygons(ax, S.extent, color="black", lw=0.9, ls=":", zorder=2)
    for _, area in S.areas:
        draw_polygons(ax, area, color="darkgreen", lw=1.5, ls="--", zorder=3)
    soil_layer(ax, D, view, detail, labels)
    if S.licence is not None:
        draw_polygons(ax, S.licence, color="black", lw=1.8, zorder=3)
    line_names = ip_line_layer(ax, S, view, detail)
    dug_trench_layer(ax, S, view, detail, labels)
    drill_package_trenches.draw_near_miss(ax, D, labels)
    drill_package_trenches.draw_trenches(ax, D, view, detail, labels)
    for volume in S.volumes:
        footprint = region_footprint(S, volume["cells"])
        for part in getattr(footprint, "geoms", [footprint]):
            xs, ys = part.exterior.xy
            ax.fill(xs, ys, color=REGION_COLOUR, alpha=0.25, zorder=4)
            ax.plot(xs, ys, color=REGION_COLOUR, lw=1.2, zorder=4)
        spread = region_footprint(S, volume["union"])
        if detail and spread is not None and not spread.equals(footprint):
            for part in getattr(spread, "geoms", [spread]):
                xs, ys = part.exterior.xy
                ax.plot(xs, ys, color=REGION_COLOUR, lw=0.8, ls="--", zorder=4)
        row = volume["row"]
        if view.contains(Point(row["centroid_easting"], row["centroid_northing"])):
            labels.append(
                (
                    row["centroid_easting"],
                    row["centroid_northing"],
                    f"{volume['name']} ({volume['region_id']})",
                    {
                        "color": "darkmagenta",
                        "fontsize": 7.0 if detail else 6.2,
                        "fontweight": "bold",
                    },
                )
            )
    drilled_hole_layer(ax, S, view, labels)
    options = [d for d in S.designs if not d["programme"]]
    for d in options:
        ax.plot(
            d["e"],
            d["n"],
            color=OPTION_COLOUR,
            lw=0.9 if detail else 0.6,
            zorder=10,
            path_effects=[pe.withStroke(linewidth=1.8 if detail else 1.2, foreground="black")],
        )
        ax.plot(
            d["e"][0], d["n"][0], "o", ms=3.0, mfc=OPTION_COLOUR, mec="black", mew=0.5, zorder=11
        )
    # The option numbers are placed once the map's extent is set, as they are kept within it.
    numbered = []
    if detail and options:
        groups: dict = {}
        for d in options:
            groups.setdefault((round(d["collar"][0], 0), round(d["collar"][1], 0)), []).append(
                d["design_id"].split("-")[-1]
            )
        middle = np.mean(
            [d["collar"][:2] for d in S.designs if view.contains(Point(*d["collar"][:2]))]
            or [[cx, cy]],
            axis=0,
        )
        for (e, n), ids in groups.items():
            if not view.contains(Point(e, n)):
                continue
            # Option collars share a few set-out points; each group's numbers stand outward from the
            # cluster.
            angle = (
                math.atan2(n - middle[1], e - middle[0])
                if math.hypot(e - middle[0], n - middle[1]) > 1
                else math.pi / 2
            )
            numbered.append(("\n".join(textwrap.wrap(", ".join(ids), 22)), (e, n), angle))
    for d in S.designs:
        if not d["programme"]:
            continue
        # As on the sections, the best hole (green) lies over every other hole, and its label is
        # placed first.
        lift = 1.0 if d["best"] else 0.0
        colour = design_colour(d)
        ax.plot(
            d["e"],
            d["n"],
            color=colour,
            lw=2.6,
            zorder=13 + 2 * lift,
            path_effects=[pe.withStroke(linewidth=4.0, foreground="black")],
        )
        ax.plot(d["e"][0], d["n"][0], "o", color=colour, mec="black", ms=7, zorder=14 + 1.5 * lift)
        for mark in range(50, int(d["length"]) + 1, 50):
            k = int(np.argmin(np.abs(d["md"] - mark)))
            ax.plot(d["e"][k], d["n"][k], "|", color="black", ms=5, zorder=14 + 1.5 * lift)
        if np.isfinite(d["entry"][1]):
            for value, marker in ((d["entry"][1], ">"), (d["exit"][1], "s")):
                k = int(np.argmin(np.abs(d["md"] - value)))
                ax.plot(
                    d["e"][k],
                    d["n"][k],
                    marker,
                    ms=4.5,
                    mfc="white",
                    mec="black",
                    zorder=15 + 0.7 * lift,
                )
        if detail and view.contains(Point(d["e"][0], d["n"][0])):
            label = (
                d["e"][0],
                d["n"][0],
                d["name"],
                {"fontsize": 8.0, "fontweight": "bold", "zorder": 18 + 0.5 * lift},
            )
            labels.insert(0 if d["best"] else len(labels), label)
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    ax.set_aspect("equal")
    for text, at, angle in numbered:
        option_label(ax, text, at, angle)
    place_labels(ax, labels + line_names)
    ax.ticklabel_format(useOffset=False, style="plain")
    ax.tick_params(labelsize=5.6)
    span = x1 - x0
    bar = nice_bar(span)
    # In the lower right corner: the background's credit takes the lower left
    # (``map_sheets.draw_relief``).
    sx, sy = x1 - 0.05 * span - bar, y0 + 0.04 * (y1 - y0)
    ax.plot([sx, sx + bar], [sy, sy], color="black", lw=3, zorder=16)
    ax.text(
        sx + bar / 2,
        sy + 0.012 * (y1 - y0),
        f"{bar:.0f} m",
        ha="center",
        fontsize=7,
        path_effects=HALO,
        zorder=16,
    )
    ax.annotate(
        "N",
        (x1 - 0.05 * span, y1 - 0.04 * (y1 - y0)),
        xytext=(x1 - 0.05 * span, y1 - 0.12 * (y1 - y0)),
        ha="center",
        fontsize=9,
        fontweight="bold",
        arrowprops={"arrowstyle": "-|>", "color": "black"},
        zorder=16,
    )


def ip_line_layer(ax, S, view, detail: bool) -> list:
    """Every IP line over its electrode spread, ticked at its stations. Returns each line's
    name at its start as a label for ``place_labels``, for the caller to place after its own
    labels: lines a survey ran side by side start close together, so their names must be set
    apart, and a hole's or trench's name keeps the first place by its point."""

    step, label_step = (50, 100) if detail else (100, 500)
    names = []
    for L in S.ip_lines:
        s = np.arange(L.electrode_from, L.electrode_to + 0.1, 5.0)
        e, n = L.line.xy(s)
        ax.plot(e, n, color="purple", lw=1.6, zorder=5)
        for station in np.arange(
            math.ceil(L.electrode_from / step) * step, L.electrode_to + 0.1, step
        ):
            pe_, pn = L.line.xy(np.array([station - 1.0, station + 1.0]))
            de, dn = pe_[1] - pe_[0], pn[1] - pn[0]
            norm = math.hypot(de, dn) or 1.0
            ce, cn = L.line.xy(station)
            if not view.contains(Point(float(ce), float(cn))):
                continue
            tick = 14.0 if station % label_step == 0 else 7.0
            ax.plot(
                [ce - dn / norm * tick, ce + dn / norm * tick],
                [cn + de / norm * tick, cn - de / norm * tick],
                color="purple",
                lw=0.8,
                zorder=5,
            )
            if station % label_step == 0:
                ax.text(
                    ce - dn / norm * 22,
                    cn + de / norm * 22,
                    f"{station:.0f}",
                    color="purple",
                    fontsize=5.8,
                    ha="center",
                    va="bottom",
                    path_effects=HALO,
                    zorder=6,
                )
        start = L.line.xy(L.electrode_from)
        if view.contains(Point(float(start[0]), float(start[1]))):
            style = {"color": "purple", "fontsize": 7.5, "fontweight": "bold", "zorder": 6}
            names.append((float(start[0]), float(start[1]), L.line_id, style))
    return names


def dug_trench_layer(ax, S, view, detail: bool, labels: list) -> None:
    """The trenches already dug, their logged zones in colour, each named."""

    for T in S.trenches:
        geometry = T["geometry"]
        xs, ys = geometry.xy
        ax.plot(
            xs,
            ys,
            color=TRENCH_COLOUR,
            lw=3.0 if detail else 2.2,
            alpha=0.85,
            solid_capstyle="butt",
            zorder=6,
        )
        scale = geometry.length / T["length"]
        for a, b, _, colour in T["zones"]:
            part = substring(geometry, a * scale, b * scale)
            if part.length > 0:
                px, py = part.xy
                ax.plot(
                    px,
                    py,
                    color=colour,
                    lw=4.2 if detail else 3.0,
                    solid_capstyle="butt",
                    zorder=6.5,
                )
        middle = geometry.interpolate(0.5, normalized=True)
        if view.contains(middle):
            labels.append(
                (
                    middle.x,
                    middle.y,
                    f"{T['id']} trench",
                    {"fontsize": 6.3, "color": TRENCH_COLOUR, "fontweight": "bold"},
                )
            )


def drilled_hole_layer(ax, S, view, labels: list) -> None:
    """The drilled holes at their collars in their campaign's colour, each named with its depth."""

    for h in sorted(S.holes, key=lambda h: (h["e"], h["n"])):
        ax.plot(
            h["e"],
            h["n"],
            "s",
            mfc=color_ramps.hole_colour(h["role"] == "historical"),
            mec="black",
            ms=7,
            zorder=9,
        )
        if view.contains(Point(h["e"], h["n"])):
            labels.append(
                (
                    h["e"],
                    h["n"],
                    f"{h['hole_id']} ({h['length']:.1f} m)",
                    {"fontsize": 6.3, "fontweight": "bold"},
                )
            )


def target_clusters(D: PackageDrawing, gap: float = 350.0) -> list[list[dict]]:
    """Target volumes grouped by proximity (single linkage at ``gap`` metres between centres),
    largest group first."""

    volumes = D.scene.volumes
    centres = [
        np.array([v["row"]["centroid_easting"], v["row"]["centroid_northing"]]) for v in volumes
    ]
    groups: list[list[int]] = []
    for i, c in enumerate(centres):
        joined = [g for g in groups if any(np.hypot(*(centres[j] - c)) <= gap for j in g)]
        merged = [i, *[j for g in joined for j in g]]
        groups = [g for g in groups if g not in joined] + [merged]
    return sorted(
        ([volumes[j] for j in sorted(g)] for g in groups),
        key=lambda g: (-len(g), g[0]["region_id"]),
    )


def cluster_bounds(D: PackageDrawing, volumes: list[dict]):
    S = D.scene
    ids = {v["region_id"] for v in volumes}
    points = [np.c_[d["e"], d["n"]] for d in S.designs if d["region_id"] in ids]
    points += [np.asarray(t["line"].coords) for t in S.trench_designs if t["region_id"] in ids]
    for volume in volumes:
        footprint = region_footprint(S, volume["cells"])
        if footprint is not None:
            points += [
                np.asarray(g.exterior.coords) for g in getattr(footprint, "geoms", [footprint])
            ]
    xy = np.vstack(points)
    cx, cy = (xy[:, 0].min() + xy[:, 0].max()) / 2, (xy[:, 1].min() + xy[:, 1].max()) / 2
    half = max(
        150.0,
        (xy[:, 0].max() - xy[:, 0].min()) / 2 + 90,
        (xy[:, 1].max() - xy[:, 1].min()) / 2 + 90,
    )
    return (cx - half, cx + half, cy - half, cy + half)


#: The plan's notes and the largest size of its key's type: a key of more than twenty entries
#: (trenches beside the evidence) starts a size smaller.
NOTE_FONTSIZE = 6.0
KEY_FONTSIZE = 5.8
#: The room the easting tick labels take under a map, in inches.
EASTING_IN = 0.22


def plan_panels(count: int, wide: bool) -> tuple[tuple, list[tuple]]:
    """Where the plan's overview and its ``count`` detail panels lie in the figure area
    (``package_frame.FIGURE``; left, bottom, width, height as fractions of the page), each with
    room for its northing labels to its left, its easting labels under it and its title above.
    With no detail panel the overview takes the whole area; over an extent much wider than it is
    high, the top of it, the detail panels sharing a row beneath; else its left half, the detail
    panels in the right half, one above the other, or two to a row for three or four."""

    across = frame.x_room(frame.Y_AXIS_IN)
    left, right = frame.LEFT + across, frame.FIGURE_RIGHT
    ticks = frame.y_room(EASTING_IN)
    bottom = frame.BOTTOM + ticks
    top = frame.CONTENT_TOP - frame.title_room(1, 8.0)
    titled = frame.title_room(2)
    if not count:
        return (left, bottom, right - left, top - bottom), []
    if wide:
        height = 0.55 * (top - bottom)
        row = top - height - ticks - titled
        width = (right - left - across * (count - 1)) / count
        boxes = [(left + k * (width + across), bottom, width, row - bottom) for k in range(count)]
        return (left, top - height, right - left, height), boxes
    half = (right - left - across) / 2
    start = left + half + across
    columns = 1 if count <= 2 else 2
    rows = math.ceil(count / columns)
    width = (right - start - across * (columns - 1)) / columns
    upper = frame.CONTENT_TOP - titled
    height = (upper - bottom - (rows - 1) * (ticks + titled)) / rows
    boxes = [
        (
            start + (k % columns) * (width + across),
            upper - (k // columns + 1) * height - (k // columns) * (ticks + titled),
            width,
            height,
        )
        for k in range(count)
    ]
    return (left, bottom, half, top - bottom), boxes


def plan_figure(D: PackageDrawing):
    """The plan page in the packages' page frame (``package_frame``): the overview and the
    detail panels in the figure area (:func:`plan_panels`), the key and the notes in the column
    beside them."""

    S = D.scene
    bx = S.extent.total_bounds
    overview = (bx[0] - 150, bx[2] + 150, bx[1] - 150, bx[3] + 150)
    clusters = target_clusters(D)
    if len(clusters) > 4:
        clusters = [*clusters[:3], [v for g in clusters[3:] for v in g]]
    fig = plt.figure(figsize=A4L)
    wide = (overview[1] - overview[0]) > 1.3 * (overview[3] - overview[2])
    first, boxes = plan_panels(len(clusters), wide)
    ax1 = fig.add_axes(first)
    plan_layers(ax1, D, sheet_package.to_panel(overview, first, A4L), False)
    ax1.set_title("Overview: the drill calculation's analysis extent", fontsize=8, loc="left")
    drill_package_trenches.near_miss_key(ax1, D)
    for k, (volumes, position) in enumerate(zip(clusters, boxes, strict=False)):
        ax = fig.add_axes(position)
        bounds = sheet_package.to_panel(cluster_bounds(D, volumes), position, A4L)
        plan_layers(ax, D, bounds, True)
        ax1.add_patch(
            plt.Rectangle(
                (bounds[0], bounds[2]),
                bounds[1] - bounds[0],
                bounds[3] - bounds[2],
                fill=False,
                ec="black",
                lw=1.0,
                zorder=17,
            )
        )
        ax1.text(
            bounds[0],
            bounds[3],
            f" {chr(65 + k)}",
            fontsize=8,
            fontweight="bold",
            va="bottom",
            path_effects=HALO,
            zorder=17,
        )
        names = ", ".join(f"{v['name']} ({v['region_id']})" for v in volumes)
        frame.fit_title(ax, f"{chr(65 + k)}. Detail: {names}", position[2] * A4L[0], 2)
    notes = (
        [
            "Detail panels: ticks every 50 m down the programme holes; > = p50 target entry, square = p50 exit; option "
            "collars labelled by design number."
        ]
        if clusters and S.designs
        else []
    )
    notes.append(
        f"Relief: terrain hillshade (sun 315/45) shaded on the terrain's own cells and drawn bilinearly, a picture, not data; elevations {S.vertical_datum}. Coordinates: EPSG:{S.epsg}. Run {S.run_id}"
        + (f", targets and designs at {S.variant_label} ({S.variant})." if S.variant else ".")
    )
    handles: list[Any] = [
        plt.Line2D([], [], color="black", lw=1.8, label="licence boundary"),
        plt.Line2D(
            [], [], color="darkgreen", lw=1.5, ls="--", label=f"{S.settings.area} area boundary"
        ),
        plt.Line2D(
            [], [], color="black", lw=0.9, ls=":", label="drill-calculation analysis extent"
        ),
        plt.Rectangle(
            (0, 0),
            1,
            1,
            fc=(0, 0.5, 0.5, 0.12),
            ec="teal",
            ls="-.",
            label="magnetic survey coverage",
        ),
        plt.Line2D(
            [], [], color="purple", lw=1.6, label="IP line (electrode spread; station labels)"
        ),
    ]
    if S.volumes:
        handles += [
            plt.Rectangle(
                (0, 0),
                1,
                1,
                fc=(1, 0, 1, 0.25),
                ec=REGION_COLOUR,
                label="target volume (plan footprint)",
            ),
            plt.Line2D([], [], color=REGION_COLOUR, lw=0.8, ls="--", label=S.spread_label),
        ]
    handles += [
        plt.Line2D(
            [], [], marker="s", ls="", mfc=colour, mec="black", label=f"{name} drilled hole (depth)"
        )
        for colour, name in drilled_campaigns(S)
    ]
    handles += soil_handles(D)
    handles += drill_package_trenches.plan_handles(D)
    if any(not d["programme"] for d in S.designs):
        handles.append(
            plt.Line2D(
                [],
                [],
                color=OPTION_COLOUR,
                lw=0.9,
                marker="o",
                ms=3,
                mec="black",
                label="Pareto-optimal design option",
            )
        )
    if S.trenches:
        handles.append(
            plt.Line2D([], [], color=TRENCH_COLOUR, lw=3.0, label="trench (logged zones in colour)")
        )
        zone_colours = {name: colour for T in S.trenches for _, _, name, colour in T["zones"]}
        handles += [
            plt.Line2D([], [], color=colour, lw=4.2, label=f"trench zone: {name}")
            for name, colour in zone_colours.items()
        ]
    kind = "compared" if S.settings.declared else "programme"

    def keyed(d: dict) -> str:
        # A near-miss or best exploration hole is keyed with its tier, never as a programme hole.
        return kind if d["tier"] == "target" else f"{d['tier']}, NOT A TARGET"

    handles += [
        plt.Line2D(
            [],
            [],
            color=design_colour(d),
            lw=2.6,
            marker="o",
            mec="black",
            path_effects=[pe.withStroke(linewidth=4.0, foreground="black")],
            label=f"{d['name']} ({keyed(d)}): az {d['azimuth_grid']:.0f}, dip {d['dip']:.0f}, {d['length']:.0f} m",
        )
        for d in S.designs
        if d["programme"]
    ]
    size = KEY_FONTSIZE if len(handles) <= 20 else KEY_FONTSIZE - 0.6
    frame.stack(
        fig,
        frame.COLUMN,
        [
            frame.legend_block(handles, size, frameon=True),
            frame.text_block("\n".join(notes), NOTE_FONTSIZE),
        ],
    )
    what = (
        "drill design plan"
        if S.designs
        else "trench design plan"
        if S.trench_designs
        else "plan of the drilling evidence"
    )
    frame.heading(fig, f"{S.title}: {what}{S.at.replace(' at ', ', targets and designs at ')}")
    return fig
