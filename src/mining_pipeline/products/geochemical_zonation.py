"""How a metal zonation is delivered: one GeoPackage, A4 map sheets and a summary.

Everything drawn here arrives computed (:mod:`core.geochemistry.zonation`): surfaces and their
uncertainty, sample values with their censoring states, vectors, drilled and trench intervals and
the intrusion-affinity classes. This module colours them with the shared scientific scheme and
lays them out; it derives no scientific quantity.

* Colours follow the shared standard (:mod:`products.color_ramps`): concentrations and ratios on
  the geochemistry palette with a logarithmic stretch, normal scores and the proximity index on
  the signed palette centred on zero, probabilities and relative kriging variances on the
  magnitude palette over their fixed interval.
* A measured sample is a filled circle on the map's own colour scale. A bound is a hollow
  triangle pointing the way the true value lies (up: larger, down: smaller); indeterminate and
  absent values are not drawn.
* Drilled intervals and trench readings never share a surface with soil; they are drawn on their
  own sheets, and on the maps only as hole traces and trench lines.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.geochemistry.zonation import PopulationZonation, Quantity, Surface
from mining_pipeline.products import color_ramps, map_sheets, qgis_project
from mining_pipeline.strict_json import dump_json, json_facts

__all__ = ["AFFINITY_COLOURS", "write_delivery"]

#: Intrusion-affinity classes, from the muted family of the categorical legends: the fertile
#: porphyry class takes the coincidence red, the tin-tungsten class the warm orange and the
#: undecided classes the neutral greys.
AFFINITY_COLOURS = {
    "Cu-Mo": "#bd3b59",
    "Sn-W": "#ed9b45",
    "mixed": "#efc345",
    "neither": "#ddd8ca",
    "indeterminate": "#9e9e9e",
}
TRACE_COLOUR = "#222222"
REACH_COLOUR = "#1f2a5a"
FOOTER = "Screening geochemistry; zonation surfaces are declared readings, not probabilities."


def _style(quantity: Quantity, layer: str) -> color_ramps.QuantityStyle:
    if layer == "probability":
        return color_ramps.quantity_style("exceedance_probability", unit="probability")
    if layer == "relative_variance":
        return color_ramps.quantity_style("relative_kriging_variance", unit="fraction of sill")
    if layer == "score":
        return color_ramps.quantity_style("normal_score", unit="score")
    return color_ramps.quantity_style(
        "element_ratio" if quantity.kind == "ratio" else "concentration_ppm", unit=quantity.unit
    )


def _measured(points: pd.DataFrame, name: str) -> np.ndarray:
    state = points[f"{name}_state"] if f"{name}_state" in points else pd.Series(dtype=str)
    return points.loc[state.eq("measured"), f"{name}_value"].to_numpy(float)


def value_scale(quantity: Quantity, surface: Surface | None, points: pd.DataFrame):
    """The logarithmic scale of a quantity's values, shared by its surface and its samples."""

    values = _measured(points, quantity.name)
    comparison = ()
    if surface is not None and surface.method == "normal_score":
        comparison = (surface.layers["p50"],)
    return color_ramps.resolve_scale(_style(quantity, "p50"), values, comparison_values=comparison)


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_") or "sheet"


def _extent(xs: np.ndarray, ys: np.ndarray) -> tuple[float, float, float, float]:
    cell = float(xs[1] - xs[0]) if len(xs) > 1 else 1.0
    return (xs[0] - cell / 2, xs[-1] + cell / 2, ys[0] - cell / 2, ys[-1] + cell / 2)


def _outline(mask: np.ndarray | None, xs: np.ndarray, ys: np.ndarray):
    """The edge of the mapped cells as one geometry, for drawing the reach of a surface."""

    import rasterio.features
    import shapely
    from affine import Affine
    from shapely.geometry import shape

    if mask is None or not mask.any():
        return None
    cell = float(xs[1] - xs[0])
    transform = Affine(cell, 0.0, xs[0] - cell / 2, 0.0, -cell, ys[-1] + cell / 2)
    polygons = [
        shape(geometry)
        for geometry, value in rasterio.features.shapes(
            np.flipud(mask).astype(np.uint8), transform=transform
        )
        if value == 1
    ]
    return shapely.union_all(polygons)


def _figure():
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    figure = Figure(figsize=map_sheets.SHEET_SIZE_IN, dpi=map_sheets.SHEET_DPI, facecolor="white")
    FigureCanvasAgg(figure)
    return figure


def _save(figure, destination: Path) -> Path:
    destination.unlink(missing_ok=True)
    figure.savefig(destination, dpi=map_sheets.SHEET_DPI, facecolor="white")
    return destination


def _map_axes(figure, rect, frame, epsg: int, *, labels: bool = True):
    axes = figure.add_axes(rect)
    axes.set_facecolor(map_sheets.BACKGROUND)
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="C")
    if labels:
        map_sheets.graticule(axes, frame, epsg)
        map_sheets.scale_bar(axes, frame)
    else:
        axes.set_xticks([])
        axes.set_yticks([])
    return axes


def _context(axes, *, boundary, traces: pd.DataFrame, trench_lines: pd.DataFrame) -> None:
    for geometry in boundary:
        map_sheets.draw_outline(
            axes, geometry, colour=map_sheets.BOUNDARY_COLOUR, width=1.2, dashes=(5, 3)
        )
    for path in traces.get("path", []):
        array = np.asarray(path, dtype=float)
        axes.plot(array[:, 0], array[:, 1], color=TRACE_COLOUR, lw=0.7, zorder=4)
        axes.plot(array[0, 0], array[0, 1], "+", ms=4.5, mew=0.9, color=TRACE_COLOUR, zorder=4)
    for row in trench_lines.itertuples():
        axes.plot(
            [row.start_easting, row.end_easting],
            [row.start_northing, row.end_northing],
            color=TRACE_COLOUR,
            lw=2.2,
            solid_capstyle="butt",
            zorder=4,
        )


def _points(axes, points: pd.DataFrame, name: str, scale, *, size: float = 9.0) -> dict[str, int]:
    """Measured values on ``scale``; bounds as hollow triangles pointing the way the truth lies."""

    state = points[f"{name}_state"]
    counts = {key: int(state.eq(key).sum()) for key in ("measured", "lower", "upper")}
    measured = points[state.eq("measured")]
    if len(measured):
        colours = color_ramps.colourize(measured[f"{name}_value"].to_numpy(float), scale)
        axes.scatter(
            measured.easting,
            measured.northing,
            s=size,
            c=colours[:, :3] / 255.0,
            edgecolors="black",
            linewidths=0.25,
            zorder=5,
        )
    for key, marker, colour in (("lower", "^", "#333333"), ("upper", "v", "#8a8a8a")):
        part = points[state.eq(key)]
        if len(part):
            axes.scatter(
                part.easting,
                part.northing,
                s=size * 0.9,
                marker=marker,
                facecolors="none",
                edgecolors=colour,
                linewidths=0.5,
                zorder=5,
            )
    return counts


def _legend_handles(*, surface: bool, traces: bool, trenches: bool, bounds: bool = True):
    from matplotlib.lines import Line2D

    handles = [
        Line2D([], [], color=map_sheets.BOUNDARY_COLOUR, lw=1.2, dashes=(5, 3), label="Licence"),
        Line2D(
            [], [], marker="o", ls="", ms=4, mfc="#7f7f7f", mec="black", mew=0.4,
            label="Measured sample",
        ),
    ]  # fmt: skip
    if bounds:
        handles += [
            Line2D([], [], marker="^", ls="", ms=4, mfc="none", mec="#333333",
                   label="Bound, truly larger"),
            Line2D([], [], marker="v", ls="", ms=4, mfc="none", mec="#8a8a8a",
                   label="Bound, truly smaller"),
        ]  # fmt: skip
    if surface:
        handles.append(Line2D([], [], color=REACH_COLOUR, lw=0.9, label="Mapped edge"))
    if traces:
        handles.append(
            Line2D([], [], color=TRACE_COLOUR, lw=0.7, marker="+", ms=5, label="Drill hole")
        )
    if trenches:
        handles.append(Line2D([], [], color=TRACE_COLOUR, lw=2.2, label="Trench"))
    return handles


def _surface_notes(surface: Surface, population: PopulationZonation) -> list[str]:
    summary = surface.summary
    quantity = surface.quantity
    states = summary.get("samples_by_state") or {}
    notes = []
    if quantity.basis:
        notes.append(f"Reading: {quantity.basis}")
    if states:
        notes.append(
            "Samples: "
            + ", ".join(f"{count} {state}" for state, count in states.items() if count)
            + "."
        )
    if quantity.kind == "element" and f"{quantity.name}_state" in population.points:
        below = population.points[f"{quantity.name}_state"].eq("upper")
        limits = population.points.loc[below, f"{quantity.name}_upper"].astype(float)
        if len(limits.dropna()):
            notes.append(
                f"Readings below detection lie under limits of {limits.min():,.0f} to "
                f"{limits.max():,.0f} ppm (median {limits.median():,.0f}); they say nothing "
                "about lower contents, so the absence of detections is not the absence of the "
                "element."
            )
    if surface.status != "mapped":
        notes.append(f"Not mapped: {summary.get('reason', surface.status)}.")
        return notes
    variogram = summary["variogram"]
    cv = summary["cross_validation"]
    notes.append(
        f"Method: {summary['method']}; spherical variogram, nugget share "
        f"{variogram['nugget_share']:.2f}, range {variogram['range_m']:,.0f} m."
    )
    if "skill" in cv:
        notes.append(
            f"Leave-one-out check: the kriging explains {100 * cv['skill']:.0f}% of the variance "
            "of a withheld sample's score."
        )
    else:
        notes.append(
            f"Leave-one-out Brier score {cv['brier']:.3f} against {cv['brier_climatology']:.3f} "
            "for the population's own share."
        )
    notes.append(
        f"Mapped only within {population.settings.reach_m:,.0f} m of a sample and where at most "
        f"{100 * population.settings.informed_relative_variance:.0f}% of the spatial variance "
        "stays unexplained; elsewhere blank."
    )
    if surface.method == "normal_score":
        notes.append(
            "Map: P50 of a sample at each cell. Inset: kriging variance relative to the sill "
            "(0 = fixed by the data, 1 = the data say nothing). P10 and P90 are in the GeoPackage."
        )
    return notes


def _quantity_sheet(
    destination: Path,
    *,
    population: PopulationZonation,
    surface: Surface,
    context: dict[str, Any],
) -> dict[str, Any]:
    quantity = surface.quantity
    points = population.points
    frame = _frame(population)
    figure = _figure()
    figure.text(
        0.04, 0.955, f"{context['project']} | {population.label}", fontsize=14,
        fontweight="bold", va="top",
    )  # fmt: skip
    title = f"{quantity.label} ratio" if quantity.kind == "ratio" else f"{quantity.label} (ppm)"
    if surface.method == "indicator":
        title = f"P({quantity.label} > {quantity.level_ppm:g} ppm)"
    figure.text(0.04, 0.915, title, fontsize=12, va="top", color="#222222")
    axes = _map_axes(figure, (0.05, 0.09, 0.50, 0.80), frame, context["epsg"])
    extent = _extent(population.xs, population.ys)
    scale = value_scale(quantity, surface, points)
    record: dict[str, Any] = {"quantity": quantity.name, "status": surface.status}
    if surface.method == "normal_score":
        axes.imshow(
            color_ramps.colourize(np.flipud(surface.layers["p50"]), scale),
            extent=extent, origin="upper", interpolation="nearest", zorder=1,
        )  # fmt: skip
    elif surface.method == "indicator":
        probability = color_ramps.resolve_scale(
            _style(quantity, "probability"), surface.layers["probability"]
        )
        axes.imshow(
            color_ramps.colourize(np.flipud(surface.layers["probability"]), probability),
            extent=extent, origin="upper", interpolation="nearest", zorder=1,
        )  # fmt: skip
        record["probability_scale"] = probability.as_dict() | {"palette_stops": None}
    reach = _outline(surface.informed, population.xs, population.ys)
    if reach is not None:
        map_sheets.draw_outline(axes, map_sheets.exterior(reach), colour=REACH_COLOUR, width=0.9)
    _context(axes, **context["overlays"])
    sparse = int(points[f"{quantity.name}_state"].eq("measured").sum()) < 50
    counts = _points(axes, points, quantity.name, scale, size=22.0 if sparse else 9.0)
    map_sheets.north_arrow(figure, x=0.575, y=0.12, height=0.06)
    if surface.method == "indicator":
        map_sheets.ramp_bar(
            figure, probability, (0.60, 0.84, 0.36, 0.022),
            title="Probability of exceeding the level (map)", horizontal=True,
        )  # fmt: skip
        map_sheets.ramp_bar(
            figure, scale, (0.60, 0.74, 0.36, 0.018),
            title=f"Measured {quantity.label}, {quantity.unit} (samples)", horizontal=True,
        )  # fmt: skip
    else:
        map_sheets.ramp_bar(
            figure, scale, (0.60, 0.84, 0.36, 0.022),
            title=f"{quantity.label} ({quantity.unit}), logarithmic", horizontal=True,
        )  # fmt: skip
    stats = (
        f"Stretch: {scale.limits_basis}. Measured samples {counts['measured']}, "
        f"lower bounds {counts['lower']}, upper bounds {counts['upper']}."
    )
    map_sheets.wrapped(figure, [stats], x=0.60, y=0.715, width=80, bottom=0.66, size=7)
    if surface.method == "normal_score":
        inset_scale = color_ramps.resolve_scale(
            _style(quantity, "relative_variance"), surface.layers["relative_variance"]
        )
        inset = _map_axes(figure, (0.60, 0.40, 0.21, 0.24), frame, context["epsg"], labels=False)
        inset.imshow(
            color_ramps.colourize(np.flipud(surface.layers["relative_variance"]), inset_scale),
            extent=extent, origin="upper", interpolation="nearest", zorder=1,
        )  # fmt: skip
        for geometry in context["overlays"]["boundary"]:
            map_sheets.draw_outline(inset, geometry, colour=map_sheets.BOUNDARY_COLOUR, width=0.6)
        inset.set_title("Relative kriging variance", fontsize=7.5, loc="left")
        map_sheets.ramp_bar(figure, inset_scale, (0.822, 0.40, 0.01, 0.24), title="", size=6.5)
        record["uncertainty_scale"] = inset_scale.as_dict() | {"palette_stops": None}
    figure.legend(
        handles=_legend_handles(
            surface=reach is not None,
            traces=bool(len(context["overlays"]["traces"])),
            trenches=bool(len(context["overlays"]["trench_lines"])),
        ),
        loc="upper left", bbox_to_anchor=(0.873, 0.645), fontsize=6.5, frameon=False,
    )  # fmt: skip
    map_sheets.wrapped(
        figure, _surface_notes(surface, population), x=0.60, y=0.36, width=88, bottom=0.07,
        size=6.8,
    )  # fmt: skip
    _footer(figure, destination, context)
    _save(figure, destination)
    record.update(
        {
            "file": destination.name,
            "population": population.id,
            "color_scale": scale.as_dict() | {"palette_stops": None},
        }
    )
    return record


def _frame(population: PopulationZonation):
    left, right, bottom, top = _extent(population.xs, population.ys)
    pad = max(right - left, top - bottom) * 0.03
    return (left - pad, right + pad, bottom - pad, top + pad)


def _footer(figure, destination: Path, context: dict[str, Any]) -> None:
    footer = " | ".join(
        (
            f"Run {context['run_id']}",
            f"generated {context['created']}",
            f"EPSG:{context['epsg']}",
            destination.name,
        )
    )
    figure.text(0.04, 0.025, footer, fontsize=7, color="#333333")
    figure.text(0.96, 0.025, FOOTER, fontsize=7, color="#333333", ha="right")


def _index_sheet(destination: Path, *, population: PopulationZonation, context) -> dict:
    figure = _figure()
    figure.text(
        0.04, 0.955, f"{context['project']} | {population.label}", fontsize=14,
        fontweight="bold", va="top",
    )  # fmt: skip
    names = " and ".join(name.replace("_", "/") for name in population.index_quantities)
    figure.text(0.04, 0.915, f"Proximity index from {names}", fontsize=12, va="top")
    frame = _frame(population)
    axes = _map_axes(figure, (0.05, 0.09, 0.50, 0.80), frame, context["epsg"])
    scale = color_ramps.resolve_scale(
        _style(population.surfaces[0].quantity, "score"), population.index
    )
    extent = _extent(population.xs, population.ys)
    axes.imshow(
        color_ramps.colourize(np.flipud(population.index), scale),
        extent=extent, origin="upper", interpolation="nearest", zorder=1,
    )  # fmt: skip
    _context(axes, **context["overlays"])
    vectors = population.vectors
    if len(vectors):
        length = population.settings.cell_m * population.settings.vector_step_cells * 0.8
        axes.quiver(
            vectors.easting, vectors.northing, vectors.dx * length, vectors.dy * length,
            angles="xy", scale_units="xy", scale=1.0, width=0.0018, color="black", zorder=6,
        )  # fmt: skip
    vectors_summary = population.summary.get("vectors", {})
    highs = vectors_summary.get("proximity_index", {}).get("highs", [])
    for high in highs:
        axes.plot(*high["peak"], marker="*", ms=10, color="white", mec="black", mew=0.7, zorder=7)
        axes.annotate(
            str(high["rank"]), high["peak"], xytext=(5, 3), textcoords="offset points",
            fontsize=7.5, fontweight="bold", zorder=7,
        )  # fmt: skip
    map_sheets.north_arrow(figure, x=0.575, y=0.12, height=0.06)
    map_sheets.ramp_bar(
        figure, scale, (0.60, 0.84, 0.36, 0.022),
        title="Proximity index (mean signed normal score; positive reads proximal)",
        horizontal=True,
    )  # fmt: skip
    notes = [
        "The index averages the kriged normal scores of the quantities with a declared proximal "
        "side, each signed so that positive reads proximal, over the quantities mapped at a cell "
        "(at least two). It summarises declared readings; it is not a probability or a distance "
        "to a source.",
        "Arrows point up the index, towards the proximal side, on every "
        f"{population.settings.vector_step_cells}th cell. Numbered stars mark the peaks of the "
        "separate areas where the index is in its highest tenth, highest first.",
        *(
            f"High {high['rank']}: peak {high['peak_value']:.2f} at {high['peak'][0]:,.0f} E "
            f"{high['peak'][1]:,.0f} N, {high['area_ha']:.0f} ha in the highest tenth."
            for high in highs
        ),
    ]
    for name, record in vectors_summary.items():
        if record.get("azimuth_deg") is None:
            continue
        label = "Index" if name == "proximity_index" else name.replace("_", "/")
        notes.append(
            f"{label}: mean rise towards {record['azimuth_deg']:.0f} deg, consistency "
            f"{record['consistency']:.2f} (1 = every cell agrees, near 0 = no common direction)."
        )
    map_sheets.wrapped(figure, notes, x=0.60, y=0.76, width=84, bottom=0.07, size=7.2)
    _footer(figure, destination, context)
    _save(figure, destination)
    return {
        "file": destination.name,
        "population": population.id,
        "quantity": "proximity_index",
        "color_scale": scale.as_dict() | {"palette_stops": None},
    }


def _downhole_sheet(
    destination: Path, *, quantity: Quantity, drilled: pd.DataFrame, context
) -> dict | None:
    from matplotlib.lines import Line2D

    name = quantity.name
    state = drilled[f"{name}_state"]
    if not state.eq("measured").any():
        return None
    holes = (
        drilled[state.isin(["measured", "lower", "upper"])]
        .groupby("hole_id")
        .easting.median()
        .sort_values()
    )
    order = {hole: index for index, hole in enumerate(holes.index)}
    scale = color_ramps.resolve_scale(_style(quantity, "p50"), _measured(drilled, name))
    figure = _figure()
    figure.text(
        0.04, 0.955, f"{context['project']} | drilled intervals", fontsize=14,
        fontweight="bold", va="top",
    )  # fmt: skip
    figure.text(
        0.04, 0.915, f"{quantity.label} down the holes, holes ordered west to east", fontsize=12,
        va="top",
    )  # fmt: skip
    axes = figure.add_axes((0.07, 0.17, 0.62, 0.70))
    markers = {"laboratory": "o", "pxrf": "s"}
    sources = context["hole_sources"]
    for source, block in drilled.groupby("source"):
        kind = sources.get(source, {}).get("kind", "laboratory")
        jitter = -0.12 if kind == "laboratory" else 0.12
        x = block.hole_id.map(order) + jitter
        part_state = block[f"{name}_state"]
        measured = part_state.eq("measured")
        if measured.any():
            colours = color_ramps.colourize(
                block.loc[measured, f"{name}_value"].to_numpy(float), scale
            )
            axes.scatter(
                x[measured], block.loc[measured, "elevation"], s=10, marker=markers[kind],
                c=colours[:, :3] / 255.0, edgecolors="none", zorder=3,
            )  # fmt: skip
        for key, marker, colour in (("lower", "^", "#333333"), ("upper", "v", "#8a8a8a")):
            chosen = part_state.eq(key)
            if chosen.any():
                axes.scatter(
                    x[chosen], block.loc[chosen, "elevation"], s=8, marker=marker,
                    facecolors="none", edgecolors=colour, linewidths=0.4, zorder=2,
                )  # fmt: skip
    axes.set_xticks(range(len(order)), list(order), rotation=90, fontsize=6.5)
    axes.set_xlim(-0.7, len(order) - 0.3)
    axes.set_ylabel("Elevation of the interval midpoint (m)", fontsize=8)
    axes.tick_params(axis="y", labelsize=7)
    axes.grid(axis="y", color="#bbbbbb", lw=0.4)
    map_sheets.ramp_bar(
        figure, scale, (0.74, 0.84, 0.22, 0.022), title=f"{quantity.label}, logarithmic",
        horizontal=True,
    )  # fmt: skip
    legend = [
        Line2D([], [], marker="o", ls="", ms=4, mfc="#7f7f7f", mec="none",
               label="Historical analysis (left of the hole)"),
        Line2D([], [], marker="s", ls="", ms=4, mfc="#7f7f7f", mec="none",
               label="2026 core pXRF (right of the hole)"),
        Line2D([], [], marker="^", ls="", ms=4, mfc="none", mec="#333333",
               label="Bound: true value larger"),
        Line2D([], [], marker="v", ls="", ms=4, mfc="none", mec="#8a8a8a",
               label="Bound: true value smaller"),
    ]  # fmt: skip
    figure.legend(
        handles=legend, loc="upper left", bbox_to_anchor=(0.735, 0.77), fontsize=7,
        frameon=False,
    )  # fmt: skip
    counts = drilled.groupby("label")[f"{name}_state"].value_counts().unstack(fill_value=0)
    notes = [
        "Each source keeps its own analytical method: the 1981-83 spectral analyses and the 2026 "
        "core pXRF are drawn on one colour scale for their pattern, but they are not calibrated "
        "against each other and are never pooled.",
        *(
            f"{label}: " + ", ".join(f"{int(row[key])} {key}" for key in row.index if int(row[key]))
            for label, row in counts.iterrows()
        ),
        quantity.basis,
    ]
    map_sheets.wrapped(figure, notes, x=0.735, y=0.6, width=46, bottom=0.07, size=7)
    _footer(figure, destination, context)
    _save(figure, destination)
    return {
        "file": destination.name,
        "quantity": name,
        "color_scale": scale.as_dict() | {"palette_stops": None},
    }


def _hole_median_sheet(
    destination: Path,
    *,
    quantities: Sequence[Quantity],
    hole_summary: pd.DataFrame,
    traces: pd.DataFrame,
    populations: Sequence[PopulationZonation],
    context,
) -> dict | None:
    """Each drilled quantity's median per hole, at the hole's collar, one panel per quantity."""

    shown = [
        q
        for q in quantities
        if f"{q.name}_median" in hole_summary
        and hole_summary[f"{q.name}_median"].notna().sum() >= 3
    ]
    if not shown or traces.empty:
        return None
    collars = traces.set_index("hole_id")[["collar_easting", "collar_northing"]]
    table = hole_summary.join(collars, on="hole_id", rsuffix="_trace")
    # The plan is framed on the mapped soil areas, where the holes can be read against the
    # surfaces; holes beyond them are named in the notes and stay on the downhole sheets.
    if populations:
        extents = np.array([_frame(p) for p in populations])
        frame = (
            float(extents[:, 0].min()),
            float(extents[:, 1].max()),
            float(extents[:, 2].min()),
            float(extents[:, 3].max()),
        )
    else:
        pad = 250.0
        east, north = table["collar_easting_trace"], table["collar_northing_trace"]
        frame = (east.min() - pad, east.max() + pad, north.min() - pad, north.max() + pad)
    inside = table["collar_easting_trace"].between(frame[0], frame[1]) & table[
        "collar_northing_trace"
    ].between(frame[2], frame[3])
    outside = sorted(table.loc[~inside, "hole_id"].astype(str).unique())
    table = table[inside].reset_index(drop=True)
    x, y = table["collar_easting_trace"], table["collar_northing_trace"]
    figure = _figure()
    figure.text(
        0.04, 0.955, f"{context['project']} | drilled intervals in plan", fontsize=14,
        fontweight="bold", va="top",
    )  # fmt: skip
    figure.text(
        0.04, 0.915, "Median of each hole's measured values, at its collar", fontsize=12, va="top"
    )
    columns = min(len(shown), 3)
    rows = (len(shown) + columns - 1) // columns
    width, height = 0.68 / columns, 0.8 / rows
    scales = []
    for number, quantity in enumerate(shown):
        r, c = divmod(number, columns)
        rect = (0.04 + c * width, 0.1 + (rows - 1 - r) * height + 0.06, width * 0.9, height - 0.11)
        axes = _map_axes(figure, rect, frame, context["epsg"], labels=False)
        for population in populations:
            outline = None
            for surface in population.surfaces:
                if surface.informed is not None and surface.informed.any():
                    outline = _outline(surface.informed, population.xs, population.ys)
                    break
            if outline is not None:
                map_sheets.draw_outline(
                    axes, map_sheets.exterior(outline), colour=REACH_COLOUR, width=0.6
                )
        _context(axes, **context["overlays"])
        values = table[f"{quantity.name}_median"].to_numpy(float)
        scale = color_ramps.resolve_scale(_style(quantity, "p50"), values)
        known = np.isfinite(values)
        colours = color_ramps.colourize(values[known], scale)
        laboratory = table.source.str.contains("1981", regex=False).to_numpy()
        for kind, marker in ((True, "o"), (False, "s")):
            chosen = known & (laboratory == kind)
            if chosen.any():
                axes.scatter(
                    x[chosen], y[chosen], s=26, marker=marker,
                    c=colours[laboratory[known] == kind][:, :3] / 255.0,
                    edgecolors="black", linewidths=0.5, zorder=6,
                )  # fmt: skip
        for hole, east, north, value in zip(table.hole_id, x, y, values, strict=True):
            if np.isfinite(value):
                axes.annotate(
                    str(hole).replace("DH-3694-", ""), (east, north), xytext=(3, 3),
                    textcoords="offset points", fontsize=5, zorder=7,
                )  # fmt: skip
        axes.set_title(quantity.label, fontsize=8.5, loc="left")
        map_sheets.ramp_bar(
            figure, scale, (rect[0] + 0.01, rect[1] - 0.035, rect[2] - 0.02, 0.012), title="",
            size=6, horizontal=True,
        )  # fmt: skip
        scales.append({"quantity": quantity.name} | scale.as_dict() | {"palette_stops": None})
    notes = [
        "Circles: 1981-83 spectral analyses (labelled by register hole number); squares: 2026 "
        "core pXRF. Each panel has its own logarithmic colour scale; the two methods are not "
        "calibrated against each other, so compare holes of one method.",
        "A hole is drawn where at least one interval has the quantity measured; the median is "
        "over its measured intervals only. Historical non-detects are blank in the register, so "
        "historical medians describe the intervals where both metals were reported.",
        "Outlines: the mapped soil surfaces. Lines: hole traces and trenches.",
        *(
            [
                "Framed on the mapped soil areas; holes beyond them are on the downhole sheets "
                "and in the hole summary: " + ", ".join(outside) + "."
            ]
            if outside
            else []
        ),
    ]
    map_sheets.wrapped(figure, notes, x=0.74, y=0.86, width=44, bottom=0.07, size=7)
    _footer(figure, destination, context)
    _save(figure, destination)
    return {"file": destination.name, "color_scales": scales, "holes_outside_frame": outside}


def _trench_sheet(
    destination: Path, *, quantities: Sequence[Quantity], points: pd.DataFrame, context
) -> dict | None:
    shown = [q for q in quantities if points[f"{q.name}_state"].eq("measured").sum() >= 10]
    trenches = sorted(points.trench_id.unique())
    if not shown or not trenches:
        return None
    figure = _figure()
    figure.text(
        0.04, 0.955, f"{context['project']} | trench channel pXRF", fontsize=14,
        fontweight="bold", va="top",
    )  # fmt: skip
    figure.text(
        0.04, 0.915, "Quantities along each trench, by sample number", fontsize=12, va="top"
    )
    rows, columns = len(trenches), len(shown)
    width, height = 0.66 / columns, 0.74 / rows
    for r, trench in enumerate(trenches):
        block = points[points.trench_id == trench].sort_values("sample_number")
        for c, quantity in enumerate(shown):
            axes = figure.add_axes(
                (0.06 + c * width, 0.13 + (rows - 1 - r) * height, width * 0.78, height * 0.7)
            )
            state = block[f"{quantity.name}_state"]
            measured = block[state.eq("measured")]
            axes.plot(
                measured.sample_number, measured[f"{quantity.name}_value"], "-o", ms=2, lw=0.6,
                color="black",
            )  # fmt: skip
            title = f"{trench}: {quantity.label}"
            if quantity.kind == "ratio":
                for key, marker, colour in (("lower", "^", "#333333"), ("upper", "v", "#8a8a8a")):
                    part = block[state.eq(key)]
                    if len(part):
                        axes.plot(
                            part.sample_number, part[f"{quantity.name}_value"], marker, ms=3,
                            mfc="none", mec=colour, ls="",
                        )  # fmt: skip
            else:
                title += f" ({len(measured)} of {len(block)} measured)"
            axes.set_yscale("log")
            if len(measured):
                map_sheets.plain_log_ticks(axes.yaxis, *axes.get_ylim())
            axes.tick_params(labelsize=6.5)
            axes.set_title(title, fontsize=7.5, loc="left")
    figure.text(0.36, 0.085, "Sample number along the trench", ha="center", fontsize=8)
    notes = [
        context["trench_basis"] or "",
        "Filled points are measured. For a ratio, hollow triangles are bounds (up: truly larger, "
        "down: truly smaller). Single-element readings below detection are counted in the panel "
        "title but not drawn: their limits, hundreds of ppm for W, Sn and Bi on this instrument, "
        "say nothing at the levels measured. A quantity is shown where at least ten readings are "
        "measured. These are rock channel readings, not soil, and carry no surface colour scale.",
    ]
    map_sheets.wrapped(figure, notes, x=0.74, y=0.86, width=44, bottom=0.07, size=7)
    _footer(figure, destination, context)
    _save(figure, destination)
    return {"file": destination.name, "quantities": [q.name for q in shown]}


def _affinity_sheet(destination: Path, *, table: pd.DataFrame, summary: dict, context):
    from matplotlib.lines import Line2D

    if table.empty:
        return None
    figure = _figure()
    figure.text(
        0.04, 0.955, f"{context['project']} | intrusion affinity", fontsize=14,
        fontweight="bold", va="top",
    )  # fmt: skip
    figure.text(
        0.04, 0.915, "Logged intrusive core, 2026 core pXRF: fractionation and Sr/Y", fontsize=12,
        va="top",
    )  # fmt: skip
    levels = {name: record["level"] for name, record in summary["as_read"]["ratios"].items()}
    panels = (
        ((0.07, 0.12, 0.36, 0.72), "as_read_K_Rb", "as_read_Rb_Sr", "K/Rb", "Rb/Sr"),
        ((0.50, 0.12, 0.22, 0.72), "as_read_Rb_Sr", "as_read_Sr_Y", "Rb/Sr", "Sr/Y"),
    )
    for rect, x_name, y_name, x_label, y_label in panels:
        axes = figure.add_axes(rect)
        for affinity, colour in AFFINITY_COLOURS.items():
            part = table[table.as_read_affinity.eq(affinity)]
            if len(part):
                axes.scatter(
                    part[x_name], part[y_name], s=9, color=colour, edgecolors="#444444",
                    linewidths=0.2, label=f"{affinity} ({len(part)})",
                )  # fmt: skip
        axes.set_xscale("log")
        axes.set_yscale("log")
        map_sheets.plain_log_ticks(axes.xaxis, *axes.get_xlim())
        map_sheets.plain_log_ticks(axes.yaxis, *axes.get_ylim())
        axes.set_xlabel(f"{x_label} (as read)", fontsize=8)
        axes.set_ylabel(f"{y_label} (as read)", fontsize=8)
        axes.tick_params(labelsize=7)
        for ratio, draw in ((x_label, axes.axvline), (y_label, axes.axhline)):
            level = levels.get(ratio.replace("/", "_"))
            if level is not None:
                draw(level, color="black", lw=0.7, ls="--")
    handles = [
        Line2D([], [], marker="o", ls="", ms=5, mfc=colour, mec="#444444", label=affinity)
        for affinity, colour in AFFINITY_COLOURS.items()
    ]
    figure.legend(
        handles=handles, loc="upper left", bbox_to_anchor=(0.75, 0.86), fontsize=7.5,
        frameon=False, title="Class (as read)", title_fontsize=8,
    )  # fmt: skip
    notes = [
        f"As read: {summary['as_read']['verdict']}.",
        f"After the one-point CRM correction: {summary['corrected']['verdict']}.",
        "Dashed lines are the declared levels. Only measured ratios vote; bounds do not.",
        f"Screened: {summary['screened_intervals']} intervals "
        f"({', '.join(f'{k} {v}' for k, v in summary['intervals_by_class'].items())}). "
        "Core pXRF not screened (not logged as intrusive): "
        + ", ".join(f"{k} {v}" for k, v in summary["core_pxrf_not_screened"].items()),
        summary["basis"],
    ]
    map_sheets.wrapped(figure, notes, x=0.75, y=0.62, width=44, bottom=0.07, size=7)
    _footer(figure, destination, context)
    _save(figure, destination)
    return {"file": destination.name, "classes": AFFINITY_COLOURS}


def _summary_sheet(
    destination: Path, *, populations: Sequence[PopulationZonation], summary: dict, context
) -> dict:
    figure = _figure()
    figure.text(
        0.04, 0.955, f"{context['project']} | metal zonation summary", fontsize=14,
        fontweight="bold", va="top",
    )  # fmt: skip
    figure.text(
        0.04, 0.915,
        "Proximity index and its strongest ratios per soil population; drill and trench readings "
        "on their own sheets",
        fontsize=10, va="top",
    )  # fmt: skip
    rows = max(1, len(populations))
    height = 0.79 / rows
    scales = []
    for r, population in enumerate(populations):
        panels: list[tuple[str, np.ndarray, Any]] = []
        if population.index.size and np.isfinite(population.index).any():
            panels.append(
                (
                    "Proximity index",
                    population.index,
                    color_ramps.resolve_scale(
                        _style(population.surfaces[0].quantity, "score"), population.index
                    ),
                )
            )
        for surface in population.surfaces:
            if surface.method == "normal_score" and surface.mapped and len(panels) < 3:
                panels.append(
                    (
                        surface.quantity.label,
                        surface.layers["p50"],
                        value_scale(surface.quantity, surface, population.points),
                    )
                )
        frame = _frame(population)
        top = 0.865 - r * height
        figure.text(0.04, top + 0.005, population.label, fontsize=9, fontweight="bold")
        for c, (title, layer, scale) in enumerate(panels):
            axes = _map_axes(
                figure, (0.04 + c * 0.215, top - height + 0.07, 0.2, height - 0.1), frame,
                context["epsg"], labels=False,
            )  # fmt: skip
            axes.imshow(
                color_ramps.colourize(np.flipud(layer), scale),
                extent=_extent(population.xs, population.ys), origin="upper",
                interpolation="nearest", zorder=1,
            )  # fmt: skip
            _context(axes, **context["overlays"])
            if title == "Proximity index" and len(population.vectors):
                vectors = population.vectors.iloc[::3]
                length = population.settings.cell_m * population.settings.vector_step_cells * 1.4
                axes.quiver(
                    vectors.easting, vectors.northing, vectors.dx * length, vectors.dy * length,
                    angles="xy", scale_units="xy", scale=1.0, width=0.004, color="black",
                    zorder=6,
                )  # fmt: skip
            axes.set_title(title, fontsize=8, loc="left")
            map_sheets.ramp_bar(
                figure, scale, (0.05 + c * 0.215, top - height + 0.045, 0.18, 0.012), title="",
                size=6, horizontal=True,
            )  # fmt: skip
            scales.append({"population": population.id, "panel": title} | scale.as_dict())
    figure.text(0.70, 0.88, "Findings", fontsize=10, fontweight="bold")
    map_sheets.wrapped(figure, context["findings"], x=0.70, y=0.86, width=48, bottom=0.07, size=6.9)
    _footer(figure, destination, context)
    _save(figure, destination)
    for scale in scales:
        scale["palette_stops"] = None
    return {"file": destination.name, "color_scales": scales}


def findings(summary: dict) -> list[str]:
    """Plain statements of what the zonation shows, read from its summary."""

    lines = []
    for population in summary["surface"]:
        mapped, other = [], []
        for name, record in population["quantities"].items():
            if record.get("status") == "mapped":
                skill = record.get("cross_validation", {}).get("skill")
                mapped.append(
                    f"{name.replace('_', '/')} (explains {100 * skill:.0f}% of a withheld "
                    "sample's score)"
                    if skill is not None
                    else name.replace("_", "/")
                )
            else:
                other.append(name.replace("_", "/"))
        lines.append(
            f"{population['label']} ({population['samples']} samples): mapped "
            f"{', '.join(mapped) or 'nothing'}; not mapped {', '.join(other) or 'none'}."
        )
        vectors = population.get("vectors", {})
        index = vectors.get("proximity_index")
        declared = population.get("proximity_index", {})
        if index is None and declared:
            lines.append(
                f"No proximity index: fewer than {declared.get('minimum_quantities')} signed "
                "surfaces explain at least "
                f"{100 * float(declared.get('minimum_skill') or 0):.0f}% of a withheld sample's "
                "score."
            )
        if index and index.get("highs"):
            highs = index["highs"]
            peaks = "; ".join(
                f"{high['peak'][0]:,.0f} E {high['peak'][1]:,.0f} N (index {high['peak_value']:.2f}, "
                f"{high['area_ha']:.0f} ha)"
                for high in highs[:3]
            )
            lines.append(
                f"Its proximity index is highest in {len(highs)} separate area(s); the strongest: "
                f"{peaks}."
            )
        if index and index.get("azimuth_deg") is not None:
            lines.append(
                f"Averaged over the whole area the index rises towards {index['azimuth_deg']:.0f} "
                f"deg with consistency {index['consistency']:.2f} (1 = one common direction)."
            )
        directions = [
            f"{name.replace('_', '/')} {record['azimuth_deg']:.0f} deg"
            for name, record in vectors.items()
            if name != "proximity_index" and record.get("azimuth_deg") is not None
        ]
        if len(directions) > 1:
            lines.append("Mean rise of each signed ratio: " + "; ".join(directions) + ".")
    drill = summary.get("drill") or {}
    if drill.get("holes"):
        sources = ", ".join(
            f"{count:,} intervals of {label}"
            for label, count in drill["intervals_by_source"].items()
        )
        lines.append(
            f"Drill holes: {drill['holes']} ({sources}); shown down the holes on their own sheets, "
            "never interpolated into the soil surfaces."
        )
    for name, ranking in (drill.get("highest_hole_medians") or {}).items():
        lines.append(
            f"Highest hole medians of {name.replace('_', '/')}: "
            + ", ".join(f"{item['hole_id']} {item['median']:.3g}" for item in ranking)
            + "."
        )
    affinity = summary.get("affinity")
    if affinity:
        lines.append(
            f"Intrusion affinity, logged intrusive core as read: {affinity['as_read']['verdict']}."
        )
        lines.append(f"After the one-point CRM correction: {affinity['corrected']['verdict']}.")
    trenches = summary.get("trenches") or {}
    if trenches.get("readings"):
        lines.append(
            f"Trench channel pXRF: {trenches['readings']} readings in "
            f"{', '.join(trenches['trenches'])}, summarised per trench."
        )
    lines.extend(summary.get("limits", []))
    return lines


# --------------------------------------------------------------------------- GeoPackage


def _graduated(column: str, scale: color_ramps.ColorScale, *, geometry: str, values) -> str:
    """A QGIS style colouring ``column`` on ``scale``: classes coloured as the sheets are."""

    low, high = scale.minimum, scale.maximum
    logarithmic = scale.normalization == "log"
    edges = np.geomspace(low, high, 13) if logarithmic else np.linspace(low, high, 13)
    finite = np.asarray(values, dtype=float)
    finite = finite[np.isfinite(finite)]
    if finite.size:
        edges[0] = min(edges[0], float(finite.min()))
        edges[-1] = max(edges[-1], float(finite.max()))
    middles = np.sqrt(edges[:-1] * edges[1:]) if logarithmic else (edges[:-1] + edges[1:]) / 2
    colours = color_ramps.colourize(middles, scale)
    symbols = []
    for red, green, blue, _alpha in colours:
        rgba = f"{red},{green},{blue},255"
        if geometry == "fill":
            symbol = qgis_project.polygon_fill(rgba, rgba, 0.0)
            symbol[1]["outline_style"] = "no"
        else:
            symbol = qgis_project.point_symbol(rgba, 1.8)
        symbols.append(symbol)
    return qgis_project.graduated_qml(
        column, edges.tolist(), symbols, geometry_type=2 if geometry == "fill" else 0,
        label_precision=3,
    )  # fmt: skip


def _grid_cells(population: PopulationZonation, epsg: int):
    import geopandas as gpd
    import shapely

    informed = np.zeros((len(population.ys), len(population.xs)), dtype=bool)
    for surface in population.surfaces:
        if surface.informed is not None:
            informed |= surface.informed
    if population.index.size:
        informed |= np.isfinite(population.index)
    rows, columns = np.nonzero(informed)
    if not len(rows):
        return None
    half = population.settings.cell_m / 2
    x, y = population.xs[columns], population.ys[rows]
    frame: dict[str, Any] = {"easting": x, "northing": y}
    for surface in population.surfaces:
        for layer, values in surface.layers.items():
            frame[f"{surface.quantity.name}_{layer}"] = values[rows, columns]
    if population.index.size:
        frame["proximity_index"] = population.index[rows, columns]
        frame["index_quantities"] = population.index_count[rows, columns]
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame,
        geometry=shapely.box(x - half, y - half, x + half, y + half),
        crs=f"EPSG:{epsg}",
    )


def _points_frame(table: pd.DataFrame, epsg: int):
    import geopandas as gpd

    located = table[np.isfinite(table.easting) & np.isfinite(table.northing)]
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        located.reset_index(drop=True),
        geometry=gpd.points_from_xy(located.easting, located.northing),
        crs=f"EPSG:{epsg}",
    )


def _write_layers(path: Path, *, populations, quantities, drilled, hole_summary, traces,
                  trench_points, trench_summary, affinity, calibration, counts, epsg) -> dict:  # fmt: skip
    import geopandas as gpd
    from shapely.geometry import LineString

    from mining_pipeline.core.spatial.vector_io import write_attribute_table

    path.unlink(missing_ok=True)
    layers: dict[str, int] = {}

    def styled(frame, layer: str, style: str | None) -> None:
        if style is None:
            qgis_project.write_styled_layer(
                frame, path, layer,
                style=qgis_project.single_symbol_qml(
                    qgis_project.point_symbol("90,90,90,255", 1.6), geometry_type=0
                ),
            )  # fmt: skip
        else:
            qgis_project.write_styled_layer(frame, path, layer, style=style)
        layers[layer] = len(frame)

    primary = quantities[0]
    for population in populations:
        points = _points_frame(population.points, epsg)
        scale = value_scale(primary, None, population.points)
        styled(
            points,
            f"{population.id}_samples",
            _graduated(f"{primary.name}_value", scale, geometry="marker",
                       values=points[f"{primary.name}_value"]),
        )  # fmt: skip
        cells = _grid_cells(population, epsg)
        if cells is not None:
            # The layer opens styled by the proximity index where one was mapped, otherwise by
            # the first mapped quantity's P50; every column is written either way.
            candidates = ["proximity_index"] + [
                f"{s.quantity.name}_p50" for s in population.surfaces if s.method == "normal_score"
            ]
            column = next((c for c in candidates if c in cells and cells[c].notna().any()), None)
            style = qgis_project.single_symbol_qml(
                qgis_project.polygon_fill("150,150,150,255", "150,150,150,255", 0.0),
                geometry_type=2,
            )
            if column is not None:
                quantity = next(
                    (s.quantity for s in population.surfaces if column.startswith(s.quantity.name)),
                    primary,
                )
                cell_scale = color_ramps.resolve_scale(
                    _style(quantity, "score" if column == "proximity_index" else "p50"),
                    cells[column],
                )
                style = _graduated(column, cell_scale, geometry="fill", values=cells[column])
            styled(cells, f"{population.id}_grid", style)
        if len(population.vectors):
            length = population.settings.cell_m * population.settings.vector_step_cells * 0.8
            vectors = population.vectors
            lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                vectors,
                geometry=[
                    LineString([(x, y), (x + dx * length, y + dy * length)])
                    for x, y, dx, dy in vectors[["easting", "northing", "dx", "dy"]].to_numpy()
                ],
                crs=f"EPSG:{epsg}",
            )
            qgis_project.write_styled_layer(
                lines, path, f"{population.id}_vectors",
                style=qgis_project.single_symbol_qml(
                    qgis_project.line_symbol("20,20,20,255", 0.35), geometry_type=1
                ),
            )  # fmt: skip
            layers[f"{population.id}_vectors"] = len(lines)
    if len(drilled):
        points = _points_frame(drilled, epsg)
        scale = color_ramps.resolve_scale(_style(primary, "p50"), _measured(drilled, primary.name))
        styled(
            points, "drill_intervals",
            _graduated(f"{primary.name}_value", scale, geometry="marker",
                       values=points[f"{primary.name}_value"]),
        )  # fmt: skip
    if len(traces):
        frame = traces.drop(columns=["path"]).merge(
            hole_summary.drop(columns=["collar_easting", "collar_northing"], errors="ignore"),
            on="hole_id",
            how="left",
        )
        geometry = traces.set_index("hole_id").loc[frame.hole_id, "path"]
        lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            frame,
            geometry=[LineString(path) if len(path) > 1 else None for path in geometry],
            crs=f"EPSG:{epsg}",
        )
        qgis_project.write_styled_layer(
            lines, path, "drill_holes",
            style=qgis_project.single_symbol_qml(
                qgis_project.line_symbol("20,20,20,255", 0.4), geometry_type=1
            ),
        )  # fmt: skip
        layers["drill_holes"] = len(lines)
    if len(trench_summary):
        placed = trench_summary.dropna(subset=["start_easting"])
        lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            placed,
            geometry=[
                LineString([(a, b), (c, d)])
                for a, b, c, d in placed[
                    ["start_easting", "start_northing", "end_easting", "end_northing"]
                ].to_numpy(float)
            ],
            crs=f"EPSG:{epsg}",
        )
        qgis_project.write_styled_layer(
            lines, path, "trench_lines",
            style=qgis_project.single_symbol_qml(
                qgis_project.line_symbol("20,20,20,255", 0.9), geometry_type=1
            ),
        )  # fmt: skip
        layers["trench_lines"] = len(lines)
    if len(affinity):
        points = _points_frame(affinity, epsg)
        categories = [
            (name, name, qgis_project.point_symbol(
                ",".join(str(int(v * 255)) for v in color_ramps.hex_to_rgb(colour)) + ",255", 2.0
            ))
            for name, colour in AFFINITY_COLOURS.items()
        ]  # fmt: skip
        qgis_project.write_styled_layer(
            points, path, "intrusion_affinity",
            style=qgis_project.categorized_qml("as_read_affinity", categories, geometry_type=0),
        )  # fmt: skip
        layers["intrusion_affinity"] = len(points)
    for name, table in (
        ("trench_readings", trench_points),
        ("calibration", calibration),
        ("data_counts", counts),
    ):
        if len(table):
            write_attribute_table(_plain(table), path, name, mode="a")
            layers[name] = len(table)
    return layers


def _plain(frame: pd.DataFrame) -> pd.DataFrame:
    """Object columns as text, so a GeoPackage table keeps mixed values without guessing types."""

    out = frame.copy()
    for column in out.columns:
        if out[column].dtype == object:
            out[column] = out[column].map(lambda v: None if v is None else str(v))
    return out


def write_delivery(
    output: Path,
    *,
    prefix: str,
    project_name: str,
    run_id: str,
    epsg: int,
    boundary,
    populations: Sequence[PopulationZonation],
    quantities: Sequence[Quantity],
    drilled: pd.DataFrame,
    hole_summary: pd.DataFrame,
    hole_traces: pd.DataFrame,
    trench_points: pd.DataFrame,
    trench_summary: pd.DataFrame,
    trench_lines: pd.DataFrame,
    affinity: pd.DataFrame,
    calibration: pd.DataFrame,
    counts: pd.DataFrame,
    summary: dict[str, Any],
    hole_sources: dict[str, dict[str, Any]] | None = None,
) -> list[Path]:
    """The GeoPackage, the sheets, the tables and the machine-readable summary."""

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    stem = f"{prefix}_Geochemical_Zonation"
    written: list[Path] = []
    tables = {
        "Data_Counts": counts,
        "Calibration": calibration,
        "Drill_Intervals": drilled,
        "Hole_Summary": hole_summary,
        "Trench_Readings": trench_points,
        "Trench_Summary": trench_summary,
        "Intrusion_Affinity": affinity,
    }
    for population in populations:
        tables[f"Samples_{population.id}"] = population.points
        variograms = [
            s.variogram.assign(quantity=s.quantity.name)
            for s in population.surfaces
            if len(s.variogram)
        ]
        if variograms:
            tables[f"Variograms_{population.id}"] = pd.concat(variograms, ignore_index=True)
    for name, table in tables.items():
        if table is None or not len(table):
            continue
        destination = output / f"{stem}_{name}.csv"
        table.to_csv(destination, index=False)
        written.append(destination)
    package = output / f"{stem}.gpkg"
    layers = _write_layers(
        package,
        populations=populations,
        quantities=quantities,
        drilled=drilled,
        hole_summary=hole_summary,
        traces=hole_traces,
        trench_points=trench_points,
        trench_summary=trench_summary,
        affinity=affinity,
        calibration=calibration,
        counts=counts,
        epsg=epsg,
    )
    written.append(package)

    sheets = output / f"{stem}_Sheets"
    sheets.mkdir(exist_ok=True)
    for stale in sheets.glob("*.png"):
        stale.unlink()
    placed_trenches = (
        trench_summary.dropna(subset=["start_easting"]) if len(trench_summary) else trench_lines
    )
    context = {
        "project": project_name,
        "run_id": run_id,
        "epsg": epsg,
        "created": datetime.now(UTC).strftime("%Y-%m-%d"),
        "overlays": {
            "boundary": list(boundary.to_crs(epsg=epsg).geometry),
            "traces": hole_traces,
            "trench_lines": placed_trenches,
        },
        "hole_sources": hole_sources or {},
        "trench_basis": (summary.get("trenches") or {}).get("basis"),
        "findings": findings(summary),
    }
    records: list[dict[str, Any]] = []
    records.append(
        _summary_sheet(
            sheets / "00_Zonation_Summary.png",
            populations=populations,
            summary=summary,
            context=context,
        )
    )
    for population in populations:
        if population.index.size and np.isfinite(population.index).any():
            records.append(
                _index_sheet(
                    sheets / f"{_safe(population.id)}_00_proximity_index.png",
                    population=population,
                    context=context,
                )
            )
        for number, surface in enumerate(population.surfaces, start=1):
            if surface.status == "excluded":
                records.append(
                    {
                        "population": population.id,
                        "quantity": surface.quantity.name,
                        "status": "excluded",
                        "reason": surface.summary.get("reason"),
                        "file": None,
                    }
                )
                continue
            records.append(
                _quantity_sheet(
                    sheets / f"{_safe(population.id)}_{number:02d}_{surface.quantity.name}.png",
                    population=population,
                    surface=surface,
                    context=context,
                )
            )
    if len(drilled):
        for number, quantity in enumerate(quantities, start=1):
            record = _downhole_sheet(
                sheets / f"drill_{number:02d}_{quantity.name}.png",
                quantity=quantity,
                drilled=drilled,
                context=context,
            )
            if record is not None:
                records.append(record)
    if len(hole_summary):
        record = _hole_median_sheet(
            sheets / "drill_00_hole_medians.png",
            quantities=quantities,
            hole_summary=hole_summary,
            traces=hole_traces,
            populations=populations,
            context=context,
        )
        if record is not None:
            records.append(record)
    if len(trench_points):
        record = _trench_sheet(
            sheets / "trench_profiles.png",
            quantities=quantities,
            points=trench_points,
            context=context,
        )
        if record is not None:
            records.append(record)
    if len(affinity) and summary.get("affinity"):
        record = _affinity_sheet(
            sheets / "intrusion_affinity.png",
            table=affinity,
            summary=summary["affinity"],
            context=context,
        )
        if record is not None:
            records.append(record)
    methods = sheets / "Map_Methods.json"
    methods.write_text(
        dump_json(
            json_facts(
                {
                    "format": "geochemical-zonation-sheets/1",
                    "page": "A4 landscape",
                    "dpi": map_sheets.SHEET_DPI,
                    "epsg": epsg,
                    "colour_scheme_version": color_ramps.STYLE_VERSION,
                    "palette_version": color_ramps.PALETTE_VERSION,
                    "purpose": "presentation of the zonation; the GeoPackage and tables hold "
                    "the values",
                    "sheets": records,
                }
            )
        ),
        encoding="utf-8",
    )
    written.extend(sorted(sheets.glob("*.png")))
    written.append(methods)
    document = output / f"{stem}_Summary.json"
    document.write_text(
        dump_json(
            json_facts(
                {
                    **summary,
                    "findings": context["findings"],
                    "data_counts": counts.to_dict(orient="records"),
                    "calibration_table": calibration.to_dict(orient="records"),
                    "hole_summary": hole_summary.to_dict(orient="records"),
                    "trench_summary": trench_summary.to_dict(orient="records"),
                    "geopackage": {"path": package.name, "layers": layers},
                    "sheets": [r.get("file") for r in records if r.get("file")],
                }
            )
        ),
        encoding="utf-8",
    )
    written.append(document)
    return written
