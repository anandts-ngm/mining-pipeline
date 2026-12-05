"""How a metal zonation is drawn on a sheet, by whichever product frames the sheet.

The zonation's own delivery (:mod:`products.geochemical_zonation`) and the zonation section of
the geochemistry package (:mod:`products.geochemistry_zonation`) draw the same maps and diagrams:
each mapped quantity's P50 (or exceedance probability) and, on a sheet of its own, its relative
kriging variance, the proximity index with its arrows and highs, the quantities down the holes
and at their collars, and the intrusion-affinity diagrams. A :class:`Layout` says how the
drawing product titles a sheet and opens a map panel, and the notes beside each drawing are the
product's own, given the facts the drawing gathered. Everything drawn arrives computed
(:mod:`core.geochemistry.zonation`); this module colours it with the shared scientific scheme
and lays it out.

* Concentrations and ratios are drawn on the geochemistry palette with a logarithmic stretch,
  normal scores and the proximity index on the signed palette centred on zero, probabilities and
  relative kriging variances on the magnitude palette over their fixed interval.
* A measured sample is a filled circle on the map's own colour scale. A bound is a hollow
  triangle pointing the way the true value lies (up: larger, down: smaller).
* Every surface is drawn between the centres of its cells and contoured there
  (``between_centres``, the owner's decision of 2 December 2026): a surface is kriged on cells a
  quarter of the station spacing, finer than the samples resolve, so drawn cell for cell it shows
  the grid. Its colours are interpolated bilinearly between the cell centres (a logarithmic
  scale in its log10) and its lines (:func:`surface_contours`, :func:`index_contours`) are the
  processing standard's levels: a P50 at the median and the 90th percentile of its own mapped
  cells, an exceedance probability at fixed probabilities, the proximity index at zero and at its
  median and 90th percentile above zero. The cells are the values.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.geochemistry.zonation import PopulationZonation, Quantity, Surface
from mining_pipeline.products import (
    between_centres,
    color_ramps,
    map_sheets,
    sheet_labels,
    sheet_package,
)

__all__ = [
    "BETWEEN_CENTRES_NOTE",
    "VARIANCE_NOTE",
    "between_centres_note",
    "variance_notes",
    "ZonationContour",
    "contour_table",
    "grid_transform",
    "index_contours",
    "surface_contours",
    "AFFINITY_COLOURS",
    "REACH_COLOUR",
    "historical_traces",
    "HoleMedians",
    "Layout",
    "Notes",
    "affinity_by_hole",
    "affinity_figure",
    "downhole_figure",
    "draw_overlays",
    "grid_extent",
    "hole_median_figure",
    "hole_medians",
    "index_figure",
    "index_scale",
    "layer_style",
    "legend_handles",
    "mapped_outline",
    "measured_values",
    "population_frame",
    "quantity_figure",
    "range_text",
    "uncertainty_figure",
    "uncertainty_scale",
    "value_scale",
]

#: What a P50's relative kriging variance sheet says beside its map.
VARIANCE_NOTE = (
    "The kriging variance of the normal score at each cell over the variogram's sill: 0 where "
    "the samples fix the value, 1 where they say nothing about it. Drawn on a map the size of "
    "the P50's, so each cell shows as the P50's does."
)


def variance_notes(surface: Surface) -> list[str]:
    """What a P50's relative kriging variance sheet says beside its map: what the variance is,
    and what alone shapes it. Two ratios of one population share their samples' places, so
    their maps differ only by their variograms and look alike where those nearly agree (the
    Cu/Zn and Zn/Pb maps of Nudengiin Khar's soils, 4 December 2026)."""

    variogram = surface.summary.get("variogram") or {}
    if "nugget_share" not in variogram or "range_m" not in variogram:
        return [VARIANCE_NOTE]
    return [
        VARIANCE_NOTE,
        "The map follows the samples' places and the variogram's shape alone, not the values: "
        f"a {variogram.get('kind', 'spherical')} variogram with a nugget share of "
        f"{float(variogram['nugget_share']):.2f} and a range of {range_text(variogram)}. A ratio "
        "of the same samples whose variogram has the same kind, nugget share and range has the "
        "same map; a larger nugget share raises it at every cell the samples inform.",
    ]


#: What every map of a zonation surface says of how it is drawn.
BETWEEN_CENTRES_NOTE = (
    "Drawn between cell centres: colours interpolated bilinearly between the centres of the "
    "{cell} m cells{log}, lines contoured there, never into an unmapped cell; a display only. "
    "The cells are the values."
)


def between_centres_note(population: PopulationZonation, scale: color_ramps.ColorScale) -> str:
    """What a map of ``population`` drawn on ``scale`` says of how it is drawn."""

    return BETWEEN_CENTRES_NOTE.format(
        cell=f"{population.settings.cell_m:.3g}",
        log=" (in log10, as the scale is logarithmic)" if scale.normalization == "log" else "",
    )


#: Notes a sheet writes beside its drawing, given the facts the drawing gathered.
Notes = Callable[[dict[str, Any]], list[str]]


@dataclass(frozen=True)
class ZonationContour:
    """One contour of a zonation surface drawn between its cell centres: of ``quantity`` (a
    quantity's name, or ``proximity_index``), of its ``layer`` (``p50``, ``probability`` or
    ``proximity_index``) at ``level`` (in the layer's unit), set by ``rule`` (``fixed`` or the
    quantile of the mapped cells it is), with the words of its legend (``label``) and its
    colour on the surface's scale."""

    quantity: str
    layer: str
    rule: str
    level: float
    label: str
    colour: str
    geometry: Any

    @property
    def key(self) -> str:
        return f"{self.quantity}:{self.rule}"


def grid_transform(population: PopulationZonation):
    """The north-up transform of a population's grid drawn north row first (``np.flipud`` of
    its layers)."""

    from affine import Affine

    west, _east, _south, north = grid_extent(population.xs, population.ys)
    cell = float(population.xs[1] - population.xs[0]) if len(population.xs) > 1 else 1.0
    return Affine(cell, 0.0, west, 0.0, -cell, north)


def _quantile_rule(quantile: float) -> str:
    return "median" if quantile == 0.5 else f"{100 * quantile:g}th percentile"


def _rule_words(value: str, rule: str) -> str:
    if rule == "fixed":
        return value
    return f"{value} ({rule} of the mapped cells)"


def _colour(scale: color_ramps.ColorScale, level: float) -> str:
    rgba = color_ramps.colourize(np.array([level]), scale)[0]
    return "#{:02x}{:02x}{:02x}".format(*(int(part) for part in rgba[:3]))


def surface_levels(surface: Surface) -> list[tuple[float, str]]:
    """The levels a mapped surface is contoured at, each with the rule that set it: a P50 at the
    processing standard's quantiles of its own mapped cells, an exceedance probability at the
    standard's probabilities."""

    standard = between_centres.display_standard().zonation
    if surface.method == "normal_score":
        values = surface.layers["p50"]
        mapped = values[np.isfinite(values) & (values > 0)]
        if not mapped.size:
            return []
        return [
            (float(np.quantile(mapped, quantile)), _quantile_rule(quantile))
            for quantile in standard.cell_quantiles
        ]
    if surface.method == "indicator":
        return [
            (float(level), f"probability {float(level):g}") for level in standard.probability_levels
        ]
    return []


def surface_contours(population: PopulationZonation, surface: Surface) -> list[ZonationContour]:
    """A mapped surface's contours between its cell centres at its levels (:func:`surface_levels`):
    a P50 contoured in log10, as it is drawn."""

    quantity = surface.quantity
    transform = grid_transform(population)
    found = []
    if surface.method == "normal_score":
        values = np.flipud(surface.layers["p50"])
        scale = value_scale(quantity, surface, population.points)
        for level, rule in surface_levels(surface):
            for item in between_centres.contour_lines(values, transform, [level], log=True):
                found.append(
                    ZonationContour(
                        quantity.name, "p50", rule, level,
                        _rule_words(f"P50 {map_sheets.format_value(level)}", rule),
                        _colour(scale, level), item.geometry,
                    )
                )  # fmt: skip
    elif surface.method == "indicator":
        values = np.flipud(surface.layers["probability"])
        scale = color_ramps.resolve_scale(layer_style(quantity, "probability"), values)
        levels = [level for level, _rule in surface_levels(surface)]
        for item in between_centres.contour_lines(values, transform, levels):
            found.append(
                ZonationContour(
                    quantity.name, "probability", f"probability {item.level:g}", item.level,
                    f"probability {item.level:g}", _colour(scale, item.level), item.geometry,
                )
            )  # fmt: skip
    return found


def index_levels(population: PopulationZonation) -> list[tuple[float, str]]:
    """The levels a population's proximity index is contoured at, each with the rule that set
    it: the processing standard's fixed levels (``fixed``; 0, neither proximal nor distal) and
    its quantiles of the mapped cells that lie above them."""

    standard = between_centres.display_standard().zonation
    mapped = population.index[np.isfinite(population.index)]
    if not mapped.size:
        return []
    levels = [(float(level), "fixed") for level in standard.index_levels]
    top = max(level for level, _ in levels)
    levels += [
        (float(np.quantile(mapped, quantile)), _quantile_rule(quantile))
        for quantile in standard.cell_quantiles
        if float(np.quantile(mapped, quantile)) > top
    ]
    return levels


def index_contours(population: PopulationZonation) -> list[ZonationContour]:
    """A population's proximity index contoured between its cell centres at its levels
    (:func:`index_levels`)."""

    values = np.flipud(population.index)
    scale = index_scale(population)
    found = []
    for level, rule in index_levels(population):
        for item in between_centres.contour_lines(values, grid_transform(population), [level]):
            words = (
                f"{level:g} (neither proximal nor distal)"
                if rule == "fixed" and level == 0
                else _rule_words(map_sheets.format_value(level), rule)
            )
            found.append(
                ZonationContour(
                    "proximity_index", "proximity_index", rule if rule != "fixed" else f"{level:g}",
                    level, words, _colour(scale, level), item.geometry,
                )
            )  # fmt: skip
    return found


def contour_table(population: PopulationZonation, surfaces: Sequence[Surface], epsg: int):
    """A population's contours (each mapped surface's and its proximity index's) as one
    GeoPackage table and its QGIS style, each line in its surface's colour at its level;
    ``(None, None)`` where it has none."""

    import geopandas as gpd

    from mining_pipeline.products import qgis_project

    contours = [line for surface in surfaces for line in surface_contours(population, surface)]
    if population.index.size and np.isfinite(population.index).any():
        contours += index_contours(population)
    if not contours:
        return None, None
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "population": population.id,
                "quantity": line.quantity,
                "layer": line.layer,
                "rule": line.rule,
                "level": line.level,
                "label": line.label,
                "key": line.key,
                "geometry": line.geometry,
            }
            for line in contours
        ],
        geometry="geometry",
        crs=f"EPSG:{epsg}",
    )
    style = qgis_project.categorized_qml(
        "key",
        [
            (line.key, f"{line.quantity.replace('_', ' ')}: {line.label}",
             qgis_project.line_symbol(qgis_project.qgis_rgba(line.colour), 0.45))
            for line in {line.key: line for line in contours}.values()
        ],
        geometry_type=1,
    )  # fmt: skip
    return frame, style


def draw_contours(axes, contours: Sequence[ZonationContour], frame) -> list:
    """Draw ``contours`` over a map, each in its colour over a dark edge and labelled with its
    value; returns the legend entries."""

    handles = []
    seen = set()
    # Each quantity's highest level is drawn the heavier, its lower levels lighter.
    highest = {}
    for line in contours:
        highest[line.quantity] = max(highest.get(line.quantity, line.level), line.level)
    for line in contours:
        width = 1.4 if line.level == highest[line.quantity] else 1.0
        map_sheets.draw_lines(axes, line.geometry, colour=line.colour, width=width, halo="#202020")
        map_sheets.label_lines(
            axes, line.geometry, map_sheets.format_value(line.level), colour="#202020",
            frame=frame,
        )  # fmt: skip
        if line.key not in seen:
            seen.add(line.key)
            handles.append(map_sheets.line_handle(line.colour, width, line.label, halo="#202020"))
    return handles


@dataclass(frozen=True)
class Layout:
    """How a zonation sheet is framed by the product drawing it.

    ``heading(figure, part, title)`` writes the sheet's titles for a ``part`` of the zonation (a
    population's label, the drilled intervals); ``map_axes(figure, rect, frame, labels)`` opens
    a map panel over ``frame`` (west, east, south, north), with its graticule and scale bar where
    ``labels``. ``overlays`` are what every map draws over its surface: the ``boundary``
    geometries (empty where ``map_axes`` draws the licence itself), the hole ``traces`` and the
    ``trench_lines``. ``hole_sources`` give each drilled source's ``label`` and ``kind``.
    ``credit`` is the credit of the maps' satellite background, which a sheet of small panels
    without labels prints once (``map_sheets.sheet_credit``); ``None`` without a background.
    ``name_areas(axes)`` names the areas a map panel with labels outlines, once its surface,
    contours, samples and marks are drawn, so the names keep clear of them
    (``sheet_labels.name_areas``); a map without areas names none.
    """

    heading: Callable[[Any, str, str], None]
    map_axes: Callable[[Any, tuple, tuple, bool], Any]
    overlays: dict[str, Any]
    hole_sources: dict[str, dict[str, Any]] = field(default_factory=dict)
    credit: str | None = None
    name_areas: Callable[[Any], None] = lambda _axes: None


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
REACH_COLOUR = "#1f2a5a"
#: The size of the star marking a high's peak on the proximity index's map, in points.
PEAK_PT = 10.0
#: The least distance between two arrows of a proximity index's map, in points on the page.
#: The run sets an arrow on every few cells (``vector_step_cells``), which on a fine grid drawn
#: at a licence's scale lie a few points apart, a black hatch over the colours: Nudengiin
#: Khar's Nogoon Tolgoi soils, on 12.1 m cells with an arrow every 48 m, drew them 2.5 points
#: apart (the documents re-audit of 5 December 2026). About an arrow's length and a half at
#: the 0.8 of its spacing it is drawn.
ARROW_APART_PT = 8.0


def drawn_vectors(axes, population: PopulationZonation) -> tuple[pd.DataFrame, int]:
    """The arrows a proximity index's map draws in ``axes`` and on every how many cells they
    stand: the run's arrows, on every ``vector_step_cells``-th cell, thinned to every k-th along
    each axis, the least k that sets them :data:`ARROW_APART_PT` apart on the page. The run's
    tables and the GIS layers keep every arrow."""

    import math

    settings = population.settings
    vectors = population.vectors
    step = settings.cell_m * settings.vector_step_cells
    west, east = axes.get_xlim()
    south, north = axes.get_ylim()
    across, _ = map_sheets.inches_per_metre(axes, (west, east, south, north))
    every = max(1, math.ceil(ARROW_APART_PT / (72.0 * across * step)))
    if every > 1 and len(vectors):
        columns = np.rint((vectors.easting - vectors.easting.min()) / step).astype(int)
        rows = np.rint((vectors.northing - vectors.northing.min()) / step).astype(int)
        vectors = vectors[(columns % every == 0) & (rows % every == 0)]
    return vectors, settings.vector_step_cells * every


def arrow_spacing_words(population: PopulationZonation, cells: int) -> str:
    """How far apart a proximity index's map draws its arrows, one every ``cells`` cells
    (:func:`drawn_vectors`), and, where the map thinned them, how many the GIS layer keeps."""

    settings = population.settings
    words = (
        f"one every {cells} cells along each axis "
        f"({map_sheets.format_value(cells * settings.cell_m)} m apart"
    )
    if cells != settings.vector_step_cells:
        words += f"; the GIS layer holds one every {settings.vector_step_cells}"
    return words + ")"


def layer_style(quantity: Quantity, layer: str) -> color_ramps.QuantityStyle:
    """The shared colour standard's style of one layer of a quantity's surface: ``p50`` (the
    quantity's own palette), ``probability``, ``relative_variance`` or ``score``."""

    if layer == "probability":
        return color_ramps.quantity_style("exceedance_probability", unit="probability")
    if layer == "relative_variance":
        return color_ramps.quantity_style("relative_kriging_variance", unit="fraction of sill")
    if layer == "score":
        return color_ramps.quantity_style("normal_score", unit="score")
    return color_ramps.quantity_style(
        "element_ratio" if quantity.kind == "ratio" else "concentration_ppm", unit=quantity.unit
    )


def measured_values(points: pd.DataFrame, name: str) -> np.ndarray:
    """The measured values of quantity ``name`` among ``points``; bounds are left out."""

    state = points[f"{name}_state"] if f"{name}_state" in points else pd.Series(dtype=str)
    return points.loc[state.eq("measured"), f"{name}_value"].to_numpy(float)


def value_scale(quantity: Quantity, surface: Surface | None, points: pd.DataFrame):
    """The logarithmic scale of a quantity's values, shared by its surface and its samples."""

    values = measured_values(points, quantity.name)
    comparison = ()
    if surface is not None and surface.method == "normal_score":
        comparison = (surface.layers["p50"],)
    return color_ramps.resolve_scale(
        layer_style(quantity, "p50"), values, comparison_values=comparison
    )


def grid_extent(xs: np.ndarray, ys: np.ndarray) -> tuple[float, float, float, float]:
    """The (west, east, south, north) edges of the cells centred on ``xs`` by ``ys``."""

    cell = float(xs[1] - xs[0]) if len(xs) > 1 else 1.0
    return (xs[0] - cell / 2, xs[-1] + cell / 2, ys[0] - cell / 2, ys[-1] + cell / 2)


def mapped_outline(mask: np.ndarray | None, xs: np.ndarray, ys: np.ndarray):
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


def draw_overlays(axes, *, boundary, traces: pd.DataFrame, trench_lines: pd.DataFrame) -> None:
    """The licence, the hole traces with their collars and the trench lines over a map."""

    for geometry in boundary:
        map_sheets.draw_outline(
            axes, geometry, colour=map_sheets.BOUNDARY_COLOUR, width=1.2, dashes=(5, 3)
        )
    for path, historical in zip(traces.get("path", []), historical_traces(traces), strict=True):
        array = np.asarray(path, dtype=float)
        colour = color_ramps.hole_colour(historical)
        axes.plot(array[:, 0], array[:, 1], color=colour, lw=0.7, zorder=4)
        axes.plot(array[0, 0], array[0, 1], "+", ms=4.5, mew=0.9, color=colour, zorder=4)
    for row in trench_lines.itertuples():
        axes.plot(
            [row.start_easting, row.end_easting],
            [row.start_northing, row.end_northing],
            color=color_ramps.TRENCH_COLOUR,
            lw=2.2,
            solid_capstyle="butt",
            zorder=4,
        )


def draw_samples(
    axes, points: pd.DataFrame, name: str, scale, *, size: float = 9.0
) -> dict[str, int]:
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


def historical_traces(traces: pd.DataFrame) -> list[bool]:
    """Whether each of ``traces`` is a historical hole's, by its ``role``; a trace that records
    none is the current drilling's."""

    roles = traces["role"] if "role" in traces else pd.Series("", index=traces.index)
    return [str(role) == "historical" for role in roles]


def legend_handles(*, surface: bool, traces: pd.DataFrame, trenches: bool, bounds: bool = True):
    """The legend entries of a map: what it draws of samples, reach, holes (each campaign in
    its colour) and trenches."""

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
    for historical in sorted(set(historical_traces(traces))):
        handles.append(
            Line2D(
                [], [], color=color_ramps.hole_colour(historical), lw=0.7, marker="+", ms=5,
                label="Historical drill hole" if historical else "Current drill hole",
            )
        )  # fmt: skip
    if trenches:
        handles.append(Line2D([], [], color=color_ramps.TRENCH_COLOUR, lw=2.2, label="Trench"))
    return handles


def uncertainty_scale(quantity: Quantity, surface: Surface):
    """The scale a surface's relative kriging variance is drawn on, fixed over zero to one."""

    return color_ramps.resolve_scale(
        layer_style(quantity, "relative_variance"), surface.layers["relative_variance"]
    )


def index_scale(population: PopulationZonation):
    """The signed scale a population's proximity index is drawn on, centred on zero."""

    return color_ramps.resolve_scale(
        layer_style(population.surfaces[0].quantity, "score"), population.index
    )


def quantity_figure(
    layout: Layout, *, population: PopulationZonation, surface: Surface, notes: Notes
) -> tuple[Any, dict[str, Any]]:
    """A quantity's map: its P50 (or its exceedance probability) over the population's samples,
    the reach of the data and its colour bars. The relative kriging variance of a P50 has a sheet
    of its own (:func:`uncertainty_figure`).

    ``notes`` receive the counts of samples drawn (``counts``). Returns the figure and its
    record of colour scales."""

    quantity = surface.quantity
    points = population.points
    frame = population_frame(population)
    figure = map_sheets.new_sheet()
    title = f"{quantity.label} ratio" if quantity.kind == "ratio" else f"{quantity.label} (ppm)"
    if surface.method == "indicator":
        title = f"P({quantity.label} > {quantity.level_ppm:g} ppm)"
    layout.heading(figure, population.label, title)
    axes = _map(layout, figure, (0.05, 0.09, 0.50, 0.80), frame, True)
    extent = grid_extent(population.xs, population.ys)
    scale = value_scale(quantity, surface, points)
    record: dict[str, Any] = {"quantity": quantity.name, "status": surface.status}
    if surface.method == "normal_score":
        map_sheets.draw_surface(axes, np.flipud(surface.layers["p50"]), extent, scale)
    elif surface.method == "indicator":
        probability = color_ramps.resolve_scale(
            layer_style(quantity, "probability"), surface.layers["probability"]
        )
        map_sheets.draw_surface(axes, np.flipud(surface.layers["probability"]), extent, probability)
        record["probability_scale"] = probability.as_dict() | {"palette_stops": None}
    lines = surface_contours(population, surface)
    contour_handles = draw_contours(axes, lines, (*axes.get_xlim(), *axes.get_ylim()))
    record["contours"] = [
        {"rule": line.rule, "level": line.level, "label": line.label} for line in lines
    ]
    reach = mapped_outline(surface.informed, population.xs, population.ys)
    if reach is not None:
        map_sheets.draw_outline(axes, map_sheets.exterior(reach), colour=REACH_COLOUR, width=0.9)
    draw_overlays(axes, **layout.overlays)
    sparse = int(points[f"{quantity.name}_state"].eq("measured").sum()) < 50
    counts = draw_samples(axes, points, quantity.name, scale, size=22.0 if sparse else 9.0)
    layout.name_areas(axes)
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
    _legend_and_notes(
        figure, layout, reach,
        [*notes({"counts": counts}), between_centres_note(population, scale)],
        extra=contour_handles,
    )  # fmt: skip
    record.update(
        {"population": population.id, "color_scale": scale.as_dict() | {"palette_stops": None}}
    )
    return figure, record


def uncertainty_figure(
    layout: Layout, *, population: PopulationZonation, surface: Surface, notes: Notes
) -> tuple[Any, dict[str, Any]]:
    """A P50's relative kriging variance on a map of its own, the size of the P50's, so each of
    its cells gets the pixels the P50's do: as an inset beside the P50 a 12 m cell got less than
    one pixel and the inset could not show every cell. ``notes`` receive nothing (``{}``).
    Returns the figure and its record of the colour scale."""

    quantity = surface.quantity
    figure = map_sheets.new_sheet()
    layout.heading(figure, population.label, f"{quantity.label}: relative kriging variance")
    axes = _map(layout, figure, (0.05, 0.09, 0.50, 0.80), population_frame(population), True)
    scale = uncertainty_scale(quantity, surface)
    map_sheets.draw_surface(
        axes,
        np.flipud(surface.layers["relative_variance"]),
        grid_extent(population.xs, population.ys),
        scale,
    )
    reach = mapped_outline(surface.informed, population.xs, population.ys)
    if reach is not None:
        map_sheets.draw_outline(axes, map_sheets.exterior(reach), colour=REACH_COLOUR, width=0.9)
    draw_overlays(axes, **layout.overlays)
    layout.name_areas(axes)
    map_sheets.north_arrow(figure, x=0.575, y=0.12, height=0.06)
    map_sheets.ramp_bar(
        figure, scale, (0.60, 0.84, 0.36, 0.022),
        title="Kriging variance over the sill: 0 where the samples fix the value, 1 at the sill",
        horizontal=True,
    )  # fmt: skip
    _legend_and_notes(
        figure, layout, reach,
        [*notes({}), between_centres_note(population, scale)],
    )  # fmt: skip
    record = {
        "quantity": quantity.name,
        "population": population.id,
        "layer": "relative_variance",
        "color_scale": scale.as_dict() | {"palette_stops": None},
    }
    return figure, record


def _legend_and_notes(figure, layout: Layout, reach, notes: list[str], extra=()) -> None:
    """The overlays' legend (with any ``extra`` entries) and the notes, in the column beside a
    quantity's map."""

    legend = figure.legend(
        handles=[
            *legend_handles(
                surface=reach is not None,
                traces=layout.overlays["traces"],
                trenches=bool(len(layout.overlays["trench_lines"])),
            ),
            *extra,
        ],
        loc="upper left", bbox_to_anchor=(0.595, 0.645), fontsize=6.5, frameon=False,
    )  # fmt: skip
    figure.canvas.draw()
    box = legend.get_window_extent().transformed(figure.transFigure.inverted())
    map_sheets.wrapped(
        figure, notes, x=0.60, y=min(box.y0 - 0.02, 0.62), width=88, bottom=0.07, size=6.8
    )


def _map(layout: Layout, figure, rect, frame, labels: bool):
    """A map panel of ``layout`` at ``rect`` over ``frame`` widened to the panel's shape, so it
    fills the panel whatever the shape of the ground (``sheet_package.to_panel``)."""

    frame = sheet_package.to_panel(frame, rect, figure.get_size_inches())
    return layout.map_axes(figure, rect, frame, labels)


def population_frame(population: PopulationZonation):
    """A population's grid with a margin of 3% of its longer side, as its maps frame it."""

    left, right, bottom, top = grid_extent(population.xs, population.ys)
    pad = max(right - left, top - bottom) * 0.03
    return (left - pad, right + pad, bottom - pad, top + pad)


def index_figure(
    layout: Layout, *, population: PopulationZonation, notes: Notes
) -> tuple[Any, dict[str, Any]]:
    """A population's proximity index with its arrows and the numbered peaks of its highs.

    ``notes`` receive the ``highs`` drawn. Returns the figure and its record."""

    figure = map_sheets.new_sheet()
    names = " and ".join(name.replace("_", "/") for name in population.index_quantities)
    layout.heading(figure, population.label, f"Proximity index from {names}")
    frame = population_frame(population)
    axes = _map(layout, figure, (0.05, 0.09, 0.50, 0.80), frame, True)
    scale = index_scale(population)
    extent = grid_extent(population.xs, population.ys)
    map_sheets.draw_surface(axes, np.flipud(population.index), extent, scale)
    highs = population.summary.get("vectors", {}).get("proximity_index", {}).get("highs", [])
    # The stars and their numbers come before the contours, so that the contours' values are
    # written clear of both; each star is a mark of its own, as a mark's extent is the box round
    # all its points, and is drawn after the numbers, which are set beside it, not off it.
    numbers = [
        sheet_labels.Label(float(high["peak"][0]), float(high["peak"][1]), str(high["rank"]),
                           {"fontweight": "bold"}, mark_pt=PEAK_PT / 2)
        for high in highs
    ]  # fmt: skip
    sheet_labels.place(axes, numbers, size=7.5, zorder=7)
    for high in highs:
        axes.plot(*high["peak"], marker="*", ms=PEAK_PT, color="white", mec="black", mew=0.7,
                  zorder=7, gid=sheet_labels.KEPT_CLEAR)  # fmt: skip
    lines = index_contours(population)
    handles = draw_contours(axes, lines, (*axes.get_xlim(), *axes.get_ylim()))
    draw_overlays(axes, **layout.overlays)
    vectors, cells = drawn_vectors(axes, population)
    if len(vectors):
        length = population.settings.cell_m * cells * 0.8
        axes.quiver(
            vectors.easting, vectors.northing, vectors.dx * length, vectors.dy * length,
            angles="xy", scale_units="xy", scale=1.0, width=0.0018, color="black", zorder=6,
        )  # fmt: skip
    layout.name_areas(axes)
    map_sheets.north_arrow(figure, x=0.575, y=0.12, height=0.06)
    map_sheets.ramp_bar(
        figure, scale, (0.60, 0.84, 0.36, 0.022),
        title="Proximity index (mean signed normal score; positive reads proximal)",
        horizontal=True,
    )  # fmt: skip
    key = figure.legend(
        handles=handles, loc="upper left", bbox_to_anchor=(0.595, 0.79), fontsize=6.5,
        frameon=False, title="Contours", title_fontsize=7, alignment="left",
    )  # fmt: skip
    figure.canvas.draw()
    below = key.get_window_extent().transformed(figure.transFigure.inverted()).y0
    map_sheets.wrapped(
        figure,
        [*notes({"highs": highs, "arrow_cells": cells}), between_centres_note(population, scale)],
        x=0.60, y=min(0.76, below - 0.02), width=84, bottom=0.07, size=7.2,
    )  # fmt: skip
    return figure, {
        "population": population.id,
        "quantity": "proximity_index",
        "color_scale": scale.as_dict() | {"palette_stops": None},
        "contours": [
            {"rule": line.rule, "level": line.level, "label": line.label} for line in lines
        ],
        "arrows_every_cells": cells,
    }


def downhole_figure(
    layout: Layout, *, quantity: Quantity, drilled: pd.DataFrame, notes: Notes
) -> tuple[Any, dict[str, Any]] | None:
    """A quantity down every hole with it, holes ordered west to east, each interval at the
    elevation of its midpoint; ``None`` where no interval has it measured.

    ``notes`` receive each source's ``counts`` by state, as lines. Returns the figure and its
    record."""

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
    scale = color_ramps.resolve_scale(layer_style(quantity, "p50"), measured_values(drilled, name))
    figure = map_sheets.new_sheet()
    layout.heading(
        figure, "drilled intervals", f"{quantity.label} down the holes, holes ordered west to east"
    )
    axes = figure.add_axes((0.07, 0.17, 0.62, 0.70))
    markers = {"laboratory": "o", "pxrf": "s"}
    for source, block in drilled.groupby("source"):
        kind = layout.hole_sources.get(source, {}).get("kind", "laboratory")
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
    lines = [
        f"{label}: " + ", ".join(f"{int(row[key])} {key}" for key in row.index if int(row[key]))
        for label, row in counts.iterrows()
    ]
    map_sheets.wrapped(
        figure, notes({"counts": lines}), x=0.735, y=0.6, width=46, bottom=0.07, size=7
    )
    return figure, {"quantity": name, "color_scale": scale.as_dict() | {"palette_stops": None}}


@dataclass(frozen=True)
class HoleMedians:
    """What a plan of hole medians draws: the ``quantities`` measured in at least three holes,
    one ``table`` row per hole and source inside the ``frame`` (with its collar as
    ``collar_easting_trace`` and ``collar_northing_trace``), the holes ``outside`` it and each
    quantity's colour ``scales`` over the medians drawn."""

    quantities: list[Quantity]
    table: pd.DataFrame
    frame: tuple[float, float, float, float]
    outside: list[str]
    scales: dict[str, Any]


def hole_medians(
    quantities: Sequence[Quantity],
    hole_summary: pd.DataFrame,
    traces: pd.DataFrame,
    populations: Sequence[PopulationZonation],
) -> HoleMedians | None:
    """The hole medians a plan draws, framed on the mapped soil areas; ``None`` where no
    quantity is measured in three holes."""

    shown = [
        q
        for q in quantities
        if f"{q.name}_median" in hole_summary
        and hole_summary[f"{q.name}_median"].notna().sum() >= 3
    ]
    if not shown or traces.empty:
        return None
    collars = traces.drop_duplicates("hole_id").set_index("hole_id")
    table = hole_summary.join(
        collars[["collar_easting", "collar_northing"]], on="hole_id", rsuffix="_trace"
    )
    # The plan is framed on the mapped soil areas, where the holes can be read against the
    # surfaces; holes beyond them are named in the notes and stay on the downhole sheets.
    if populations:
        extents = np.array([population_frame(p) for p in populations])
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
    scales = {
        q.name: color_ramps.resolve_scale(
            layer_style(q, "p50"), table[f"{q.name}_median"].to_numpy(float)
        )
        for q in shown
    }
    return HoleMedians(shown, table, frame, outside, scales)


def hole_median_figure(
    layout: Layout,
    *,
    medians: HoleMedians,
    populations: Sequence[PopulationZonation],
    notes: Notes,
) -> tuple[Any, dict[str, Any]]:
    """Each drilled quantity's median per hole, at the hole's collar, one panel per quantity:
    circles for a laboratory source, squares for pXRF, each hole labelled.

    ``notes`` receive the holes ``outside`` the frame. Returns the figure and its record."""

    table, frame = medians.table, medians.frame
    x, y = table["collar_easting_trace"], table["collar_northing_trace"]
    kinds = {item.get("label", key): item["kind"] for key, item in layout.hole_sources.items()}
    laboratory = table.source.map(kinds).eq("laboratory").to_numpy()
    figure = map_sheets.new_sheet()
    layout.heading(
        figure, "drilled intervals in plan", "Median of each hole's measured values, at its collar"
    )
    columns = min(len(medians.quantities), 3)
    rows = (len(medians.quantities) + columns - 1) // columns
    width, height = 0.68 / columns, 0.8 / rows
    scales = []
    for number, quantity in enumerate(medians.quantities):
        r, c = divmod(number, columns)
        rect = (0.04 + c * width, 0.1 + (rows - 1 - r) * height + 0.06, width * 0.9, height - 0.11)
        axes = _map(layout, figure, rect, frame, False)
        for population in populations:
            outline = None
            for surface in population.surfaces:
                if surface.informed is not None and surface.informed.any():
                    outline = mapped_outline(surface.informed, population.xs, population.ys)
                    break
            if outline is not None:
                map_sheets.draw_outline(
                    axes, map_sheets.exterior(outline), colour=REACH_COLOUR, width=0.6
                )
        draw_overlays(axes, **layout.overlays)
        values = table[f"{quantity.name}_median"].to_numpy(float)
        scale = medians.scales[quantity.name]
        known = np.isfinite(values)
        colours = color_ramps.colourize(values[known], scale)
        for kind, marker in ((True, "o"), (False, "s")):
            chosen = known & (laboratory == kind)
            if chosen.any():
                axes.scatter(
                    x[chosen], y[chosen], s=26, marker=marker,
                    c=colours[laboratory[known] == kind][:, :3] / 255.0,
                    edgecolors="black", linewidths=0.5, zorder=6,
                )  # fmt: skip
        known_holes = table.hole_id[known].astype(str).str.replace("DH-3694-", "", regex=False)
        sheet_labels.place_labels(
            axes, known_holes.tolist(), x[known].to_numpy(), y[known].to_numpy(), size=5
        )
        axes.set_title(quantity.label, fontsize=8.5, loc="left")
        map_sheets.ramp_bar(
            figure, scale, (rect[0] + 0.01, rect[1] - 0.04, rect[2] - 0.02, 0.012), title="",
            size=6, horizontal=True,
        )  # fmt: skip
        scales.append({"quantity": quantity.name} | scale.as_dict() | {"palette_stops": None})
    map_sheets.wrapped(
        figure, notes({"outside": medians.outside}), x=0.74, y=0.86, width=44, bottom=0.21,
        size=7,
    )  # fmt: skip
    map_sheets.north_arrow(figure, x=0.755, y=0.12, height=0.05)
    map_sheets.sheet_credit(figure, layout.credit, x=0.79, y=0.115)
    return figure, {"color_scales": scales, "holes_outside_frame": medians.outside}


def affinity_figure(
    layout: Layout, *, table: pd.DataFrame, summary: dict, notes: Notes
) -> tuple[Any, dict[str, Any]] | None:
    """The screened intrusive core on K/Rb against Rb/Sr and Rb/Sr against Sr/Y as read, each
    interval coloured by its class, with the declared levels dashed; ``None`` where nothing was
    screened. ``notes`` receive nothing further. Returns the figure and its record."""

    from matplotlib.lines import Line2D

    if table.empty:
        return None
    figure = map_sheets.new_sheet()
    layout.heading(
        figure,
        "intrusion affinity",
        "Logged intrusive core, 2026 core pXRF: fractionation and Sr/Y",
    )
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
        if rect[2] < 0.3:
            # The narrow panel spans as many decades as the wide one, so its labels stand
            # upright to keep them apart.
            axes.tick_params(axis="x", labelrotation=90)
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
    map_sheets.wrapped(figure, notes({}), x=0.75, y=0.62, width=44, bottom=0.07, size=7)
    return figure, {"classes": AFFINITY_COLOURS}


def affinity_by_hole(affinity: dict) -> list[str]:
    """Each screened hole's leading class: ``ZHDH2601 Cu-Mo 395 of 439 (405)``, its count as read
    of the intervals with a measured ratio and, in brackets, after the one-point correction."""

    lines = []
    for hole, record in (affinity.get("by_hole") or {}).items():
        decided = {k: v for k, v in record["as_read"].items() if k != "indeterminate"}
        if not any(decided.values()):
            lines.append(f"{hole} no measured ratio ({record['intervals']} intervals)")
            continue
        leading = max(decided, key=lambda name: decided[name])
        lines.append(
            f"{hole} {leading} {decided[leading]} of {sum(decided.values())} "
            f"({record['corrected'].get(leading, 0)})"
        )
    return lines


def range_text(variogram: dict) -> str:
    """A fitted variogram's range as a sheet states it. A range lying at the longest lag read
    (the run's ``range_reaches_longest_lag``) is the least the structure reaches and not a
    measured range, and one beyond it (an indicator's, whose sill is fitted too) was not seen
    by any lag, so each is stated as that; a run made before this was recorded states the range
    alone."""

    range_m = float(variogram.get("range_m", float("nan")))
    text = f"{range_m:,.0f} m"
    if not variogram.get("range_reaches_longest_lag"):
        return text
    longest = float(variogram["longest_lag_m"])
    if range_m > longest * (1.0 + 1e-6):
        return f"{text}, beyond the longest lag read ({longest:,.0f} m)"
    return f"at least {text}, the longest lag read"
