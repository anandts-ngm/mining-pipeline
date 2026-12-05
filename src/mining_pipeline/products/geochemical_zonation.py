"""How a metal zonation is delivered: one GeoPackage, A4 map sheets and a summary.

Everything drawn here arrives computed (:mod:`core.geochemistry.zonation`): surfaces and their
uncertainty, sample values with their censoring states, vectors, drilled and trench intervals and
the intrusion-affinity classes. The maps and diagrams are drawn by :mod:`products.zonation_sheets`,
which the geochemistry package shares; this module frames them as the zonation's own sheets, with
its notes and footer, and writes the GeoPackage, the tables and the summary. It derives no
scientific quantity.

* Colours follow the shared standard (:mod:`products.color_ramps`).
* Drilled intervals and trench readings never share a surface with soil; they are drawn on their
  own sheets, and on the maps only as hole traces and trench lines.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.geochemistry.zonation import PopulationZonation, Quantity, Surface
from mining_pipeline.products import color_ramps, map_sheets, qgis_project, sheet_package
from mining_pipeline.products import zonation_sheets as drawing
from mining_pipeline.products.drill_style import campaign_qml
from mining_pipeline.strict_json import dump_json, json_facts

__all__ = ["write_delivery"]

FOOTER = "Screening geochemistry; zonation surfaces are declared readings, not probabilities."


def _map_axes(figure, rect, frame, epsg: int, *, labels: bool = True):
    """A map panel at ``rect`` over ``frame`` widened to the panel's shape, which it fills."""

    frame = sheet_package.to_panel(frame, rect, figure.get_size_inches())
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


def _layout(context: dict[str, Any]) -> drawing.Layout:
    """The zonation's own sheets: titled ``<project> | <part>``, maps on a plain background."""

    def heading(figure, part: str, title: str) -> None:
        figure.text(
            0.04, 0.955, f"{context['project']} | {part}", fontsize=14, fontweight="bold",
            va="top",
        )  # fmt: skip
        figure.text(0.04, 0.915, title, fontsize=12, va="top", color="#222222")

    return drawing.Layout(
        heading=heading,
        map_axes=lambda figure, rect, frame, labels: _map_axes(
            figure, rect, frame, context["epsg"], labels=labels
        ),
        overlays=context["overlays"],
        hole_sources=context["hole_sources"],
    )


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
        f"{variogram['nugget_share']:.2f}, range {drawing.range_text(variogram)}."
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
            "Map: P50 of a sample at each cell. The kriging variance relative to the sill "
            "(0 = fixed by the data, 1 = the data say nothing) is on the next sheet. P10 and P90 "
            "are in the GeoPackage."
        )
    return notes


def _quantity_sheet(
    destination: Path,
    *,
    population: PopulationZonation,
    surface: Surface,
    context: dict[str, Any],
) -> dict[str, Any]:
    figure, record = drawing.quantity_figure(
        _layout(context),
        population=population,
        surface=surface,
        notes=lambda facts: _surface_notes(surface, population),
    )
    _footer(figure, destination, context)
    sheet_package.save_sheet(figure, destination)
    return record | {"file": destination.name}


def _uncertainty_sheet(
    destination: Path, *, population: PopulationZonation, surface: Surface, context
) -> dict[str, Any]:
    figure, record = drawing.uncertainty_figure(
        _layout(context),
        population=population,
        surface=surface,
        notes=lambda facts: drawing.variance_notes(surface),
    )
    _footer(figure, destination, context)
    sheet_package.save_sheet(figure, destination)
    return record | {"file": destination.name}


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
    figure, record = drawing.index_figure(
        _layout(context),
        population=population,
        notes=lambda facts: _index_notes(population, facts["arrow_cells"]),
    )
    _footer(figure, destination, context)
    sheet_package.save_sheet(figure, destination)
    return record | {"file": destination.name}


def _index_notes(population: PopulationZonation, cells: int) -> list[str]:
    """The index map's notes; ``cells``, on every how many cells its arrows stand
    (``zonation_sheets.drawn_vectors``)."""

    vectors_summary = population.summary.get("vectors", {})
    highs = vectors_summary.get("proximity_index", {}).get("highs", [])
    notes = [
        "The index averages the kriged normal scores of the quantities with a declared proximal "
        "side, each signed so that positive reads proximal, over the quantities mapped at a cell "
        "(at least two). It summarises declared readings; it is not a probability or a distance "
        "to a source.",
        f"Arrows point up the index, towards the proximal side, one every {cells} cells along "
        f"each axis ({map_sheets.format_value(cells * population.settings.cell_m)} m apart; "
        f"the GIS layer holds one every {population.settings.vector_step_cells}). Numbered stars "
        "mark the peaks of the separate areas where the index is in its highest tenth, highest "
        "first.",
        *(
            f"High {high['rank']}: peak {high['peak_value']:.2f} at {high['peak'][0]:,.0f} E "
            f"{high['peak'][1]:,.0f} N, {map_sheets.hectares(high['area_ha'])} in the highest "
            "tenth."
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
    return notes


def _downhole_sheet(
    destination: Path, *, quantity: Quantity, drilled: pd.DataFrame, context
) -> dict | None:
    drawn = drawing.downhole_figure(
        _layout(context),
        quantity=quantity,
        drilled=drilled,
        notes=lambda facts: [
            "Each source keeps its own analytical method: the 1981-83 spectral analyses and the "
            "2026 core pXRF are drawn on one colour scale for their pattern, but they are not "
            "calibrated against each other and are never pooled.",
            *facts["counts"],
            quantity.basis,
        ],
    )
    if drawn is None:
        return None
    figure, record = drawn
    _footer(figure, destination, context)
    sheet_package.save_sheet(figure, destination)
    return record | {"file": destination.name}


def _hole_median_sheet(
    destination: Path,
    *,
    quantities: Sequence[Quantity],
    hole_summary: pd.DataFrame,
    traces: pd.DataFrame,
    populations: Sequence[PopulationZonation],
    context,
) -> dict | None:
    def notes(facts: dict[str, Any]) -> list[str]:
        outside = facts["outside"]
        return [
            "Circles: 1981-83 spectral analyses (labelled by register hole number); squares: 2026 "
            "core pXRF. Each panel has its own logarithmic colour scale; the two methods are not "
            "calibrated against each other, so compare holes of one method.",
            "A hole is drawn where at least one interval has the quantity measured; the median "
            "is over its measured intervals only. Historical non-detects are blank in the "
            "register, so historical medians describe the intervals where both metals were "
            "reported.",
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

    medians = drawing.hole_medians(quantities, hole_summary, traces, populations)
    if medians is None:
        return None
    figure, record = drawing.hole_median_figure(
        _layout(context), medians=medians, populations=populations, notes=notes
    )
    _footer(figure, destination, context)
    sheet_package.save_sheet(figure, destination)
    return record | {"file": destination.name}


def _trench_sheet(
    destination: Path, *, quantities: Sequence[Quantity], points: pd.DataFrame, context
) -> dict | None:
    shown = [q for q in quantities if points[f"{q.name}_state"].eq("measured").sum() >= 10]
    trenches = sorted(points.trench_id.unique())
    if not shown or not trenches:
        return None
    figure = map_sheets.new_sheet()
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
    sheet_package.save_sheet(figure, destination)
    return {"file": destination.name, "quantities": [q.name for q in shown]}


def _affinity_sheet(destination: Path, *, table: pd.DataFrame, summary: dict, context):
    def notes(facts: dict[str, Any]) -> list[str]:
        per_hole = drawing.affinity_by_hole(summary)
        return [
            f"As read: {summary['as_read']['verdict']}.",
            f"After the one-point CRM correction: {summary['corrected']['verdict']}.",
            *(["Per hole, as read (after the correction): " + "; ".join(per_hole) + "."]
              if per_hole else []),
            "Dashed lines are the declared levels. Only measured ratios vote; bounds do not.",
            f"Screened: {summary['screened_intervals']} intervals "
            f"({', '.join(f'{k} {v}' for k, v in summary['intervals_by_class'].items())}). "
            "Core pXRF not screened (not logged as intrusive): "
            + ", ".join(f"{k} {v}" for k, v in summary["core_pxrf_not_screened"].items()),
            summary["basis"],
        ]  # fmt: skip

    drawn = drawing.affinity_figure(_layout(context), table=table, summary=summary, notes=notes)
    if drawn is None:
        return None
    figure, record = drawn
    _footer(figure, destination, context)
    sheet_package.save_sheet(figure, destination)
    return record | {"file": destination.name}


def _summary_sheet(
    destination: Path, *, populations: Sequence[PopulationZonation], summary: dict, context
) -> dict:
    figure = map_sheets.new_sheet()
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
                        drawing.layer_style(population.surfaces[0].quantity, "score"),
                        population.index,
                    ),
                )
            )
        for surface in population.surfaces:
            if surface.method == "normal_score" and surface.mapped and len(panels) < 3:
                panels.append(
                    (
                        surface.quantity.label,
                        surface.layers["p50"],
                        drawing.value_scale(surface.quantity, surface, population.points),
                    )
                )
        frame = drawing.population_frame(population)
        top = 0.865 - r * height
        figure.text(0.04, top + 0.005, population.label, fontsize=9, fontweight="bold")
        rect = (0.04, top - height + 0.07, 0.2, height - 0.1)
        fits = map_sheets.cell_pixels(rect, frame, population.settings.cell_m)
        if panels and fits < 1.0:
            # A thumbnail would give a cell less than a pixel and could not show every cell;
            # the population's own sheets draw its maps where each cell has one.
            figure.text(
                0.04, top - 0.03, f"Maps not drawn at this size: a {population.settings.cell_m:g} m "
                f"cell would get {fits:.1f} pixels. Each is on the population's own sheet.",
                fontsize=7.5, va="top",
            )  # fmt: skip
            panels = []
        for c, (title, layer, scale) in enumerate(panels):
            axes = _map_axes(
                figure, (rect[0] + c * 0.215, *rect[1:]), frame, context["epsg"], labels=False
            )
            map_sheets.draw_cells(
                axes, color_ramps.colourize(np.flipud(layer), scale),
                drawing.grid_extent(population.xs, population.ys), zorder=1,
            )  # fmt: skip
            drawing.draw_overlays(axes, **context["overlays"])
            if title == "Proximity index" and len(population.vectors):
                vectors, cells = drawing.drawn_vectors(axes, population)
                length = population.settings.cell_m * cells * 0.8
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
    sheet_package.save_sheet(figure, destination)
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
                f"{map_sheets.hectares(high['area_ha'])})"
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
        per_hole = drawing.affinity_by_hole(affinity)
        if per_hole:
            lines.append("Per hole, as read (after the correction): " + "; ".join(per_hole) + ".")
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
        scale = drawing.value_scale(primary, None, population.points)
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
                    drawing.layer_style(
                        quantity, "score" if column == "proximity_index" else "p50"
                    ),
                    cells[column],
                )
                style = _graduated(column, cell_scale, geometry="fill", values=cells[column])
            styled(cells, f"{population.id}_grid", style)
        contours, style = drawing.contour_table(
            population, [s for s in population.surfaces if s.mapped], epsg
        )
        if contours is not None:
            styled(contours, f"{population.id}_contours", style)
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
        scale = color_ramps.resolve_scale(
            drawing.layer_style(primary, "p50"), drawing.measured_values(drilled, primary.name)
        )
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
            style=campaign_qml(
                "role", lambda colour: qgis_project.line_symbol(colour, 0.4), geometry_type=1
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
                qgis_project.line_symbol(qgis_project.qgis_rgba(color_ramps.TRENCH_COLOUR), 0.9),
                geometry_type=1,
            ),
        )  # fmt: skip
        layers["trench_lines"] = len(lines)
    if len(affinity):
        points = _points_frame(affinity, epsg)
        categories = [
            (name, name, qgis_project.point_symbol(
                ",".join(str(int(v * 255)) for v in color_ramps.hex_to_rgb(colour)) + ",255", 2.0
            ))
            for name, colour in drawing.AFFINITY_COLOURS.items()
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
                    sheets
                    / f"{sheet_package.safe_name(population.id, 'sheet')}_00_proximity_index.png",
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
            base = f"{sheet_package.safe_name(population.id, 'sheet')}_{number:02d}"
            base += f"_{surface.quantity.name}"
            records.append(
                _quantity_sheet(
                    sheets / f"{base}.png", population=population, surface=surface, context=context
                )
            )
            if surface.method == "normal_score":
                records.append(
                    _uncertainty_sheet(
                        sheets / f"{base}_variance.png",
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
