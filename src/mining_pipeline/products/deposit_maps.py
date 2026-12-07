"""The outputs of ``interpretation.deposit-maps``: per deposit model, licence-wide rasters of how
strongly the evidence around each cell supports it, the coverage of every family of evidence,
the test of each map on the drilled holes, and the package drawing them.

Beside the run's summary (``Deposit_Maps.json``) and its cells (``Deposit_Maps_Cells.parquet``:
every scored cell's levels, each family's weight and its factor against barren ground per
model), ``package/`` holds, as every package does (``package_outputs``):

- ``rasters/<model>_against_others.tif`` and ``<model>_against_barren.tif``: log10 of the
  model's Bayes factor against the licence's other models together and against barren ground;
  ``rasters/<model>_weight.tif``: its relative weight; ``rasters/leading_model.tif``: the model
  ranked first; ``rasters/families_observed.tif`` and ``rasters/coverage.tif`` (one band per
  family): which families observed each cell. Float rasters hold NaN where no family observes
  a cell and outside the licence; every raster is north-up in the licence's CRS, so the 3-D view
  can drape it as it lies;
- the sheets (a summary with the leading model, the coverage, one map per model, the test on the
  drilled holes, Methods and Sources) as PNGs and one PDF;
- the GeoPackage (licence, detail areas, the drilled holes tested, and the lines and areas drawn
  between the cell centres: each deposit model's contours, ``contours_<model>``, and where each
  model ranks first, ``leading_model_regions``), the tables, the QGIS project, the Facts, the
  Sources and the index.

The sheets and the 3-D view draw the maps between the centres of their cells
(``between_centres``, the owner's decision of 2 December 2026): a 50 m cell is the centre of a
250 m window, so the cells drawn whole show the grid, not the evidence. Each model's map is
interpolated bilinearly between the centres and contoured there (:func:`map_contours`): its
Bayes factor against barren ground at the bounds of Kass and Raftery's bands of evidence, its
relative weight at the processing standard's levels, and where it ranks first; the summary and
the coverage are drawn as those areas. Every page and layer says so, and the rasters keep the
cells, the values.

Nothing here computes a scientific quantity: the maps are ``core.interpretation.deposit_maps``'s
and the test ``deposit_map_validation``'s. A Bayes factor is drawn as its log10 on one diverging
scale for every model, so a colour means the same factor on every sheet.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.products import (
    between_centres,
    color_ramps,
    map_sheets,
    package_outputs,
    sheet_labels,
    sheet_package,
    sheet_tables,
)

__all__ = [
    "FACTOR_LIMIT",
    "NO_EVIDENCE",
    "OUTSIDE",
    "QUALIFICATION",
    "SUMMARY_FILE",
    "MapContours",
    "between_centres_note",
    "contour_label",
    "coverage_classes",
    "factor_colour",
    "map_contours",
    "weight_colour",
    "write_maps",
]

SUMMARY_FILE = "Deposit_Maps.json"
CELLS_FILE = "Deposit_Maps_Cells.parquet"
#: Judgement: every Bayes-factor map is drawn from a factor of 1/100 to 100 (log10 -2 to 2), so
#: one colour is one factor on every sheet; larger factors saturate. A hundred is where Jeffreys
#: (1961, Theory of Probability, Appendix B) calls evidence decisive.
FACTOR_LIMIT = 2.0
#: Codes of the leading-model and coverage rasters beyond the models' own.
NO_EVIDENCE, OUTSIDE = 254, 255
#: What a sheet writes where a table has no value.
EMPTY = "—"
#: The lowest a table on the test sheet reaches, in figure fractions: clear of the footer.
PAGE_FLOOR = 0.07
QUALIFICATION = (
    "Each cell is scored as the centre of a window treated as a detail area is: the evidence "
    "inside the window, judged by the deposit catalogue's rules against each run's ground "
    "outside it, scored by the catalogue's drafted likelihoods and the licence's priors. A map "
    "says how many times likelier the window's evidence is under a model than under the "
    "licence's other models (or barren ground); it is not the probability that a deposit "
    "exists, and neighbouring cells share their windows' evidence. Families that observe "
    "nothing at a cell are left out there. The satellite systems count only at the reliability "
    "drilled intervals give them. No tonnage, grade or resource is derived."
)
#: Each kind of evidence of a family (``core.interpretation.deposit_maps.FAMILIES``), as the
#: coverage sheet names it.
KIND_WORDS = {
    "magnetic": "magnetic level",
    "ip": "chargeability level",
    "resistivity": "resistivity level",
    "geochemistry": "soil suites",
    "rock_geochemistry": "rock-chip suites",
    "host_rock": "host rock",
    "intrusion_proximity": "intrusion proximity",
    "mineral_system": "mineral systems",
}
_MAP = (0.05, 0.09, 0.55, 0.80)
_GROUP_OTHERS = "Deposit models against the others"
_GROUP_BARREN = "Deposit models against barren ground"
_GROUP_WEIGHTS = "Relative weights"
_GROUP_COVERAGE = "Coverage"
_GROUP_CONTOURS = "Contours and areas, drawn between cell centres"
#: The table of the areas where each model ranks first.
REGIONS_LAYER = "leading_model_regions"
#: How each kind of contour is drawn on the sheets: its line width in points.
FACTOR_WIDTHS = (1.1, 1.5, 1.9)
WEIGHT_WIDTH = 1.0
WEIGHT_DASHES = (3.0, 1.6)
#: How a drilled hole is drawn on the maps: its trace's width and its collar's size in points.
HOLE_TRACE_WIDTH = 1.1
HOLE_COLLAR_SIZE = 3.2


def _factor_scale(values) -> color_ramps.ColorScale:
    style = color_ramps.quantity_style("log10_bayes_factor", unit="log10", signed=True)
    return color_ramps.resolve_scale(style, values, limits=(-FACTOR_LIMIT, FACTOR_LIMIT))


def _weight_scale(values) -> color_ramps.ColorScale:
    style = color_ramps.quantity_style("relative_weight", unit="1")
    return color_ramps.resolve_scale(style, values, limits=(0.0, 1.0))


def _write_raster(path: Path, grid, bands: Sequence[np.ndarray], *, dtype: str, nodata, tags):
    """``bands`` (north-up arrays on ``grid``) as a tiled GeoTIFF in the licence's CRS."""

    from rasterio.io import MemoryFile

    profile = {
        "driver": "GTiff", "width": grid.shape[1], "height": grid.shape[0], "count": len(bands),
        "dtype": dtype, "crs": f"EPSG:{grid.epsg}", "transform": grid.transform,
        "nodata": nodata, "compress": "deflate", "tiled": True, "blockxsize": 256,
        "blockysize": 256,
    }  # fmt: skip
    with MemoryFile() as memory:
        with memory.open(**profile) as target:
            for index, band in enumerate(bands, start=1):
                target.write(np.asarray(band, dtype=dtype), index)
                if "bands" in tags:
                    target.set_band_description(index, tags["bands"][index - 1])
            target.update_tags(**{k: str(v) for k, v in tags.items() if k != "bands"})
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_bytes(path, memory.read())


def _paletted(categories) -> Any:
    from mining_pipeline.products.qgis_project import RasterStyle

    return RasterStyle(kind="paletted", categories=tuple(categories), resampling="nearest")


def _leading_classes(compiled, models: Sequence[str]) -> list[tuple[int, str, str]]:
    labels = compiled.model.hypotheses
    found = []
    for index, model in enumerate(models):
        barren = model == compiled.barren
        found.append(
            (
                0 if barren else index + 1,
                labels[model]["label"],
                color_ramps.deposit_colour(model, barren=barren),
            )
        )
    found.append((NO_EVIDENCE, "no family observes the cell", "#ffffff"))
    return sorted(found)


def coverage_classes(families: int) -> list[tuple[int, str, str]]:
    """The classes (code, label, colour) the families-observed raster is drawn in, by the
    package and the 3-D view alike."""

    # A cell no family observes is drawn pale, so the ramp's darkest end is not read as evidence.
    colours = color_ramps.sample_colours("magnitude", families)
    return [(0, "no family", "#f0f0f0")] + [
        (count, f"{count} famil{'y' if count == 1 else 'ies'}", _hex(rgb))
        for count, rgb in enumerate(colours, start=1)
    ]


def _hex(rgb) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(int(round(255 * part)) for part in rgb[:3]))


# ---- the maps drawn between their cell centres ---------------------------------------------------
@dataclass(frozen=True)
class MapContours:
    """What the maps draw between their cell centres (``between_centres``): per deposit model
    its contours of the Bayes factor against barren ground, each :class:`Contour` at its factor
    (``factors``), and of its relative weight (``weights``); and, for every model barren ground
    included, where it ranks first (``regions``), its relative weight interpolated between the
    cell centres at least every other model's."""

    factors: dict[str, list[between_centres.Contour]]
    weights: dict[str, list[between_centres.Contour]]
    regions: dict[str, Any]


def map_contours(
    models: Sequence[str],
    barren: str,
    against_barren: Mapping[str, np.ndarray],
    weights: Mapping[str, np.ndarray],
    transform,
) -> MapContours:
    """The contours and areas of the maps, each grid north row first on ``transform``: the
    package draws them from its own maps, the 3-D view from the run's rasters
    (``scene_deposits.deposit_map_outlines``), so both draw the same lines. The levels are the
    processing standard's (``map_display.deposit_maps``)."""

    levels = between_centres.display_standard().deposit_maps
    factors: dict[str, list[between_centres.Contour]] = {}
    for model in models:
        if model == barren or model not in against_barren:
            continue
        found = between_centres.contour_lines(
            against_barren[model], transform, [math.log10(level) for level in levels.factor_levels]
        )
        factors[model] = [
            between_centres.Contour(float(round(10.0**item.level, 6)), item.geometry)
            for item in found
        ]
    weighted = {
        model: between_centres.contour_lines(weights[model], transform, levels.weight_levels)
        for model in models
        if model != barren and model in weights
    }
    ranked = [model for model in models if model in weights]
    regions = between_centres.leading([weights[model] for model in ranked], transform)
    return MapContours(factors, weighted, dict(zip(ranked, regions, strict=True)))


def contour_label(quantity: str, level: float) -> str:
    """A contour's words, as the sheets, the GeoPackage and the 3-D view's legend give them."""

    if quantity == "against_barren":
        from mining_pipeline.core.interpretation.deposit_bands import glow_band

        return f"Bayes factor {level:g} against barren ground ({glow_band(level)} evidence)"
    return f"relative weight {level:g}"


def between_centres_note(cell_m: float) -> str:
    """What every page and layer drawn between the cell centres says of it."""

    return (
        "Drawn between cell centres: colours interpolated bilinearly between the centres of the "
        f"{cell_m:g} m cells, lines and areas contoured there, never into a cell nothing "
        "observes; a display only. The cells, the package's rasters, are the values every "
        "number is read from."
    )


def factor_colour(level: float) -> str:
    """The colour of a Bayes factor's contour: the factor scale's at its log10."""

    return _hex(color_ramps.colourize(np.array([math.log10(level)]), _factor_scale([0.0]))[0] / 255)


def weight_colour(level: float) -> str:
    """The colour of a relative weight's contour: the weight scale's at the level."""

    return _hex(color_ramps.colourize(np.array([level]), _weight_scale([0.0]))[0] / 255)


def _contour_layers(contours: MapContours, compiled, epsg: int) -> list[package_outputs.Layer]:
    """The contours as one GeoPackage table per deposit model and the areas where each model
    ranks first as one more, each styled as the sheets draw it."""

    import geopandas as gpd

    from mining_pipeline.core.interpretation.deposit_bands import glow_band
    from mining_pipeline.products.qgis_project import (
        categorized_qml,
        line_symbol,
        polygon_fill,
        qgis_rgba,
    )

    labels = compiled.model.hypotheses
    levels = between_centres.display_standard().deposit_maps
    keys = [
        ("against_barren", level, factor_colour(level), width / 2.6, False)
        for level, width in zip(levels.factor_levels, FACTOR_WIDTHS, strict=False)
    ] + [
        ("weight", level, weight_colour(level), WEIGHT_WIDTH / 2.6, True)
        for level in levels.weight_levels
    ]
    style = categorized_qml(
        "key",
        [
            (f"{quantity}:{level:g}", contour_label(quantity, level),
             line_symbol(qgis_rgba(colour), round(width, 2), dash=dash))
            for quantity, level, colour, width, dash in keys
        ],
        geometry_type=1,
    )  # fmt: skip
    layers = []
    for model in contours.weights:
        rows = [
            {
                "model": model,
                "quantity": quantity,
                "level": item.level,
                "log10_level": math.log10(item.level) if quantity == "against_barren" else None,
                "band": glow_band(item.level) if quantity == "against_barren" else None,
                "label": contour_label(quantity, item.level),
                "key": f"{quantity}:{item.level:g}",
                "geometry": item.geometry,
            }
            for quantity, found in (
                ("against_barren", contours.factors.get(model, [])),
                ("weight", contours.weights[model]),
            )
            for item in found
        ]
        if not rows:
            continue
        layers.append(
            package_outputs.Layer(
                name=f"contours_{model}",
                frame=gpd.GeoDataFrame(rows, geometry="geometry", crs=epsg),  # ty: ignore[no-matching-overload]
                title=f"{labels[model]['label']}: contours between cell centres",
                group=_GROUP_CONTOURS, style=style, visible=False,
            )
        )  # fmt: skip
    rows = [
        {
            "model": model,
            "label": labels[model]["label"],
            "barren": model == compiled.barren,
            "area_ha": float(geometry.area) / 1e4,
            "geometry": geometry,
        }
        for model, geometry in contours.regions.items()
        if not geometry.is_empty
    ]
    if rows:
        categories = [
            (
                model, str(labels[model]["label"]),
                polygon_fill(
                    qgis_rgba(color_ramps.deposit_colour(model, barren=model == compiled.barren))
                    .rsplit(",", 1)[0] + ",210",
                    "60,60,60,255", 0.15,
                ),
            )
            for model in (str(row["model"]) for row in rows)
        ]  # fmt: skip
        layers.append(
            package_outputs.Layer(
                name=REGIONS_LAYER,
                frame=gpd.GeoDataFrame(rows, geometry="geometry", crs=epsg),  # ty: ignore[no-matching-overload]
                title="Model ranked first, between cell centres", group=_GROUP_CONTOURS,
                style=categorized_qml("model", categories, geometry_type=2), visible=False,
            )
        )  # fmt: skip
    return layers


def _draw_contours(axes, context, model: str) -> list:
    """The model's contours and the edge of the ground where it ranks first over its map, and
    the legend entries they need."""

    contours: MapContours = context["contours"]
    frame = context["frame"]
    handles = []
    region = contours.regions.get(model)
    colour = color_ramps.deposit_colour(model)
    if region is not None and not region.is_empty:
        map_sheets.draw_lines(axes, region, colour=colour, width=2.2, halo="#202020", zorder=3.4)
        handles.append(
            map_sheets.line_handle(
                colour, 2.2, "Edge of the ground where it ranks first", halo="#202020"
            )
        )
    levels = between_centres.display_standard().deposit_maps
    for level, width in zip(levels.factor_levels, FACTOR_WIDTHS, strict=False):
        found = [item for item in contours.factors.get(model, []) if item.level == level]
        shade = factor_colour(level)
        handles.append(
            map_sheets.line_handle(
                shade, width, f"Factor {level:g} against barren ground", halo="#202020"
            )
        )
        for item in found:
            map_sheets.draw_lines(axes, item.geometry, colour=shade, width=width, halo="#202020")
            map_sheets.label_lines(axes, item.geometry, f"{level:g}", colour="#202020", frame=frame)
    for level in levels.weight_levels:
        shade = weight_colour(level)
        handles.append(
            map_sheets.line_handle(
                shade,
                WEIGHT_WIDTH,
                f"Relative weight {level:g}",
                halo="white",
                dashes=WEIGHT_DASHES,
            )  # fmt: skip
        )
        for item in contours.weights.get(model, []):
            if item.level != level:
                continue
            map_sheets.draw_lines(
                axes, item.geometry, colour=shade, width=WEIGHT_WIDTH, halo="white",
                dashes=WEIGHT_DASHES,
            )  # fmt: skip
            map_sheets.label_lines(
                axes, item.geometry, f"w {level:g}", colour="#303030", frame=frame
            )
    return handles


def _rasters(folder: Path, grid, values, compiled) -> tuple[list, dict[str, dict[str, Any]]]:
    """Every raster of the maps in ``folder/rasters``, with how the project lists each and what
    the summary records of it."""

    from mining_pipeline.core.interpretation.deposit_maps import FAMILIES
    from mining_pipeline.products.qgis_project import style_from_scale

    labels = compiled.model.hypotheses
    project: list[package_outputs.Raster] = []
    records: dict[str, dict[str, Any]] = {}
    for index, model in enumerate(values.models):
        entries = [("weight", values.weights[index], _weight_scale, _GROUP_WEIGHTS)]
        if model != compiled.barren:
            entries = [
                ("against_others", values.against_others[index], _factor_scale, _GROUP_OTHERS),
                ("against_barren", values.against_barren[index], _factor_scale, _GROUP_BARREN),
                *entries,
            ]
        for quantity, cells, scale_of, group in entries:
            name = f"rasters/{model}_{quantity}.tif"
            array = grid.spread(cells.astype(np.float32))
            scale = scale_of(cells)
            _write_raster(
                folder / name, grid, [array], dtype="float32", nodata=float("nan"),
                tags={
                    "model": model, "label": labels[model]["label"], "quantity": quantity,
                    "unit": "log10" if quantity != "weight" else "1",
                    "no_data": "NaN: outside the licence, or no family observes the cell",
                },
            )  # fmt: skip
            project.append(
                package_outputs.Raster(
                    file=name, title=f"{labels[model]['label']}", group=group,
                    style=style_from_scale(scale, opacity=0.85),
                    visible=quantity == "against_others" and index == 0,
                )
            )  # fmt: skip
            records.setdefault(model, {})[quantity] = {
                "path": f"package/{name}",
                "colour_scale": scale.as_dict(),
            }
    leading = np.where(values.leading < 0, NO_EVIDENCE, values.leading + 1)
    barren = values.models.index(compiled.barren)
    leading = np.where(values.leading == barren, 0, leading)
    classes = _leading_classes(compiled, values.models)
    _write_raster(
        folder / "rasters/leading_model.tif", grid,
        [grid.spread(leading.astype(np.uint8), fill=OUTSIDE)], dtype="uint8", nodata=OUTSIDE,
        tags={"classes": json.dumps(classes, ensure_ascii=False)},
    )  # fmt: skip
    project.insert(
        0,
        package_outputs.Raster(
            file="rasters/leading_model.tif", title="Model ranked first", group="Summary",
            style=_paletted(classes), visible=False,
        ),
    )  # fmt: skip
    names = list(FAMILIES)
    count = values.families_observed
    coverage = coverage_classes(len(names))
    _write_raster(
        folder / "rasters/families_observed.tif", grid,
        [grid.spread(count.astype(np.uint8), fill=OUTSIDE)], dtype="uint8", nodata=OUTSIDE,
        tags={"meaning": "the number of families of evidence observing each cell"},
    )  # fmt: skip
    _write_raster(
        folder / "rasters/coverage.tif", grid,
        [grid.spread(values.observed[name].astype(np.uint8), fill=OUTSIDE) for name in names],
        dtype="uint8", nodata=OUTSIDE,
        tags={"bands": names, "meaning": "1 where the family observes the cell, 0 where not"},
    )  # fmt: skip
    project.append(
        package_outputs.Raster(
            file="rasters/families_observed.tif", title="Families observing each cell",
            group=_GROUP_COVERAGE, style=_paletted(coverage),
        )
    )  # fmt: skip
    for band, name in enumerate(names, start=1):
        style = _paletted([(0, "not observed", "#f0f0f0"), (1, "observed", "#3b6ea8")])
        project.append(
            package_outputs.Raster(
                file="rasters/coverage.tif", title=f"Observed by {name.replace('_', ' ')}",
                group=_GROUP_COVERAGE, style=_with_band(style, band),
            )
        )  # fmt: skip
    records["coverage"] = {
        "leading_model": "package/rasters/leading_model.tif",
        "families_observed": "package/rasters/families_observed.tif",
        "coverage": "package/rasters/coverage.tif",
        "bands": names,
        "leading_classes": classes,
    }
    return project, records


def _with_band(style, band: int):
    import dataclasses

    return dataclasses.replace(style, band=band)


# ---- sheets ----------------------------------------------------------------------------------
def _map(figure, context, rect):
    frame = context["frame"]
    axes = figure.add_axes(rect)
    axes.set_facecolor("white")
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="C")
    map_sheets.draw_relief(axes, context["shade"](frame), frame, alpha=0.55)
    map_sheets.graticule(axes, frame, context["epsg"])
    map_sheets.scale_bar(axes, frame)
    map_sheets.draw_outline(
        axes, map_sheets.exterior(context["boundary"]), colour=map_sheets.BOUNDARY_COLOUR,
        width=1.0, dashes=(5, 3),
    )  # fmt: skip
    for _name, geometry in context["areas"]:
        map_sheets.draw_outline(axes, geometry, colour=map_sheets.AREA_COLOUR, width=0.8)
    _draw_holes(axes, context["holes"])
    return axes


def _draw_holes(axes, holes) -> None:
    """Each drilled hole as the drillhole database's plan draws it: its collar, and its trace in
    plan, straight to the end of the hole, in the colour of the current drilling. A thin dark
    edge keeps both legible on either end of the maps' diverging scale."""

    import matplotlib.patheffects as effects

    if holes is None or not len(holes):
        return
    edge = [effects.withStroke(linewidth=HOLE_TRACE_WIDTH + 0.8, foreground="#202020")]
    for row in holes.itertuples():
        axes.plot(
            [row.easting, row.toe_easting], [row.northing, row.toe_northing],
            color=color_ramps.DRILL_TRACE_COLOUR, lw=HOLE_TRACE_WIDTH, solid_capstyle="round",
            path_effects=edge, zorder=5,
        )  # fmt: skip
    axes.plot(
        holes["easting"], holes["northing"], "o", ms=HOLE_COLLAR_SIZE, ls="",
        mfc=color_ramps.DRILL_TRACE_COLOUR, mec="#202020", mew=0.4, zorder=5.1,
    )  # fmt: skip


def _hole_key(figure, context, above, *, size: float) -> float:
    """The drilled holes' entry in a sheet's key, set just below the legend ``above`` and lined
    up with it; returns the bottom of the key, in figure fractions."""

    from matplotlib.lines import Line2D

    figure.canvas.draw()
    inverse = figure.transFigure.inverted()
    box = above.get_window_extent().transformed(inverse)
    if context["holes"] is None or not len(context["holes"]):
        return box.y0
    handle = Line2D(
        [], [], color=color_ramps.DRILL_TRACE_COLOUR, lw=HOLE_TRACE_WIDTH, marker="o",
        ms=HOLE_COLLAR_SIZE, mfc=color_ramps.DRILL_TRACE_COLOUR, mec="#202020", mew=0.4,
        label="Drilled hole tested: collar and straight trace in plan",
    )  # fmt: skip
    key = figure.legend(
        handles=[handle], loc="upper left", bbox_to_anchor=(box.x0, box.y0), borderaxespad=0.0,
        fontsize=size, frameon=False,
    )  # fmt: skip
    figure.canvas.draw()
    return key.get_window_extent().transformed(inverse).y0


def _name_areas(axes, context) -> None:
    """The areas' names outside their outlines, written once the map is drawn so that they keep
    off its contour lines and the words along them."""

    sheet_labels.name_areas(axes, context["areas"], colour=map_sheets.AREA_COLOUR, size=6.5)


def _model_sheet(context, model: str):
    values, compiled = context["values"], context["compiled"]
    index = values.models.index(model)
    label = compiled.model.hypotheses[model]["label"]
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, context["project"], f"{label}: evidence against the other models")
    axes = _map(figure, context, _MAP)
    cells = values.against_others[index]
    scale = _factor_scale(cells)
    west, south, east, north = context["grid"].bounds
    map_sheets.draw_surface(
        axes, context["grid"].spread(cells), (west, east, south, north), scale,
        frame=context["frame"], alpha=0.85,
    )  # fmt: skip
    handles = _draw_contours(axes, context, model)
    _name_areas(axes, context)
    map_sheets.north_arrow(figure, x=0.62, y=0.12, height=0.06)
    # Its two-line title ends below the sheet's title, which a long model name runs across.
    bar = map_sheets.ramp_bar(
        figure, scale, (0.65, 0.585, 0.015, 0.25),
        title="log10 Bayes factor against\nthe other models",
    )  # fmt: skip
    lines = figure.legend(
        handles=handles, loc="upper left", bbox_to_anchor=(0.645, 0.335), fontsize=6.3,
        frameon=False, title="Lines", title_fontsize=6.8, alignment="left",
    )  # fmt: skip
    _hole_key(figure, context, lines, size=6.3)
    seen = np.isfinite(cells)
    test = [row for row in context["validation"].get("results", []) if row["model"] == model]
    notes = [
        f"Bayes factor of the evidence within {context['window']:g} m of each cell under "
        f"{label} against the licence's other models together (each by its prior): above "
        "1 (red) the window's evidence is likelier under this model, below 1 (blue) under the "
        "others. 2 on the scale is a factor of 100, -2 one of 1/100.",
        f"Cells observed: {int(seen.sum()):,} of {seen.size:,}; factor above 1 in "
        f"{int((cells[seen] > 0).sum()):,}, above 10 in {int((cells[seen] > 1).sum()):,}.",
        f"Prior {compiled.model.priors[model]:.2f}; suite "
        f"{', '.join(compiled.model.hypotheses[model]['suite']) or 'none'}; mineral systems "
        + (
            "; ".join(
                compiled.system_label(system)
                for system in compiled.model.hypotheses[model]["mineral_systems"]
            )
            or "none"
        )
        + ".",
        "Lines: the model's Bayes factor against barren ground at the bounds of Kass and "
        "Raftery's bands of evidence (3 positive, 20 strong, 150 very strong), its relative "
        "weight, and the edge of the ground where it ranks first.",
        between_centres_note(context["cell"]),
    ]
    for row in test:
        if row["score"] == "against_others":
            notes.append(_test_text(row, context["validation"].get("unit", "holes")))
    if not test:
        notes.append(f"Not yet tested on drilled holes: {context['validation_reason']}.")
    # The notes beside the bar start level with its top, below its title, which runs across
    # their column.
    top = bar.get_position().y1
    map_sheets.wrapped(figure, notes, x=0.70, y=top, width=50, bottom=0.35, size=6.6)
    return figure


def _test_text(row: Mapping[str, Any], unit: str) -> str:
    """What the drilled test found for one model and score, in a sentence or two."""

    if row.get("auc") is None:
        return f"Not tested on the drilled holes: {row.get('reason', 'no reason recorded')}."
    span = _interval(row)
    return (
        f"Drilled test, each of the {row['places']} {unit} held out (see the test sheet): AUC "
        f"{row['auc']:.2f} over {row['reaching']} that reach the cut and {row['not_reaching']} "
        f"that do not ({f'95 % interval {span}' if span else 'no 95 % interval'}), p "
        f"{_p(row.get('permutation_p_value'))} against permuted labels and "
        f"{_p(row.get('shift_p_value'))} against the map shifted. "
        f"{VERDICTS.get(row.get('verdict'), VERDICTS['undecided'])}"
    )


#: What each verdict of the drilled test (``deposit_map_validation._auc_test``) says, plainly.
VERDICTS = {
    "above chance": "Those that reach the cut score higher, more than chance explains.",
    "below chance": (
        "Those that reach the cut score lower, more than chance explains: the map points away "
        "from them."
    ),
    "undecided": (
        "Chance ranks them as well, so the test cannot decide: the drilling neither supports "
        "nor contradicts this map."
    ),
}


def _p(value) -> str:
    """A p-value to two places, or to three below 0.01 (999 draws resolve 0.001)."""

    if value is None:
        return EMPTY
    return f"{float(value):.3f}" if float(value) < 0.01 else f"{float(value):.2f}"


def _interval(row: Mapping[str, Any]) -> str | None:
    """An AUC's 95 % interval as 'low to high', or ``None`` where no resample gave one."""

    low, high = row.get("interval") or [None, None]
    if low is None or high is None:
        return None
    return f"{float(low):.2f} to {float(high):.2f}"


def _summary_sheet(context):
    compiled = context["compiled"]
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, context["project"], "Deposit models: the model ranked first")
    axes = _map(figure, context, _MAP)
    classes = context["leading_classes"]
    for model, region in context["contours"].regions.items():
        colour = color_ramps.deposit_colour(model, barren=model == compiled.barren)
        map_sheets.draw_areas(axes, region, colour=colour, edge="#3a3a3a", width=0.3, alpha=0.85)
    _name_areas(axes, context)
    from matplotlib.patches import Patch

    # The key lists the models the map colours, those ranked first somewhere, not the catalogue.
    labels = compiled.model.hypotheses
    drawn = {
        labels[model]["label"]
        for model, region in context["contours"].regions.items()
        if not region.is_empty
    }
    key = figure.legend(
        handles=[Patch(facecolor=colour, label=label) for _c, label, colour in classes
                 if _c != NO_EVIDENCE and label in drawn],
        loc="upper left", bbox_to_anchor=(0.62, 0.89), fontsize=6.5, frameon=False,
    )  # fmt: skip
    below = _hole_key(figure, context, key, size=6.5)
    notes = [
        QUALIFICATION,
        f"Grid {context['cell']:g} m; window radius {context['window']:g} m; evidence from "
        f"{context['depth'][0]:g} m to {context['depth'][1]:g} m below the ground for the "
        "geophysics. The model ranked first has the largest relative weight under the "
        "licence's priors; grey where barren ground does. Each area is where the model's "
        "relative weight, interpolated between the cell centres, is at least every other "
        "model's, so neighbouring areas meet where two weights are equal.",
        between_centres_note(context["cell"]),
        # The catalogue's own status is its change record, kept in the result facts; the reader
        # needs only which version scored the maps and what kind of numbers its rows are.
        f"Deposit-model catalogue version {compiled.catalogue.version}: its likelihoods are "
        "drafted judgement, each a stated belief from the literature the catalogue cites beside "
        "it, none a frequency measured at a licence.",
        context["satellite_text"],
    ]
    map_sheets.wrapped(
        figure, notes, x=0.62, y=min(0.72, below - 0.03), width=70, bottom=0.07, size=6.4
    )
    return figure


def _coverage_sheet(context):
    from mining_pipeline.core.interpretation.deposit_maps import FAMILIES

    values = context["values"]
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, context["project"], "Which families of evidence observe each cell")
    axes = _map(figure, context, _MAP)
    count = context["grid"].spread(values.families_observed.astype(float))
    classes = coverage_classes(len(FAMILIES))
    for code, _label, colour in classes:
        # A count's area is where the count, interpolated between the cell centres, rounds to
        # it: two neighbouring counts meet half-way between their cells' centres.
        area = between_centres.band(count, context["grid"].transform, code - 0.5, code + 0.5)
        map_sheets.draw_areas(axes, area, colour=colour, edge=colour, width=0.2, alpha=0.85)
    _name_areas(axes, context)
    from matplotlib.patches import Patch

    key = figure.legend(
        handles=[Patch(facecolor=colour, label=label) for _c, label, colour in classes],
        loc="upper left", bbox_to_anchor=(0.62, 0.89), fontsize=6.5, frameon=False,
    )  # fmt: skip
    _hole_key(figure, context, key, size=6.5)
    total = values.families_observed.size
    rows = [["Family", "Kinds", "Cells", "Share"]]
    for name, kinds in FAMILIES.items():
        seen = int(values.observed[name].sum())
        rows.append([
            name.replace("_", " "), ", ".join(KIND_WORDS.get(kind, kind) for kind in kinds),
            f"{seen:,}", f"{seen / total:.2f}",
        ])  # fmt: skip
    sheet_tables.table(figure, rows, x=0.62, y=0.55, widths=(0.09, 0.17, 0.05, 0.05), size=6.6)
    map_sheets.wrapped(
        figure,
        [
            "A family that observes nothing at a cell is left out of its scores there, never "
            "read as absent. The members of a family (the suites of every model read from the "
            "same samples, the systems from the same mineral groups) count together as one "
            "kind of evidence; the rock chips together weigh "
            f"{context['compiled'].cut('geochemistry', 'rock_family_weight'):g} of one (the "
            "catalogue's rock-family weight).",
            *_reach_lines(context["surface_reach"], context["populations"]),
            between_centres_note(context["cell"]),
        ],
        x=0.62, y=0.30, width=70, bottom=0.07, size=6.6,
    )  # fmt: skip
    return figure


def _validation_sheet(context):
    from mining_pipeline.core.interpretation.deposit_map_validation import SCORES

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, context["project"], "The maps against the drilled holes")
    validation = context["validation"]
    results = validation.get("results", [])
    if not results:
        map_sheets.wrapped(
            figure, [f"Not yet tested on drilled holes: {context['validation_reason']}."],
            x=0.04, y=0.85, width=150, bottom=0.07, size=8,
        )  # fmt: skip
        return figure
    label = context["compiled"].model.hypotheses
    unit = validation.get("unit", "holes")
    y = _notes_down(figure, _test_rules(context), x=0.04, y=0.86, width=200, size=6.8)
    by_model: dict[str, dict[str, Mapping[str, Any]]] = {}
    for row in results:
        by_model.setdefault(row["model"], {})[row["score"]] = row
    rows = [[
        "Model", f"{unit.capitalize()} that reach the cut", f"{unit.capitalize()} that do not",
        "AUC against the other models", "p, labels permuted", "p, map shifted", "95 % interval",
        "AUC against barren ground", "p, labels permuted", "p, map shifted", "95 % interval",
    ]]  # fmt: skip
    for model, scored in by_model.items():
        first = next(iter(scored.values()))
        cut = bool(first.get("elements"))
        cells = [
            label[model]["label"],
            str(first["reaching"]) if cut else EMPTY,
            str(first["not_reaching"]) if cut else EMPTY,
        ]
        for name in SCORES:
            row = scored.get(name, {})
            if row.get("auc") is None:
                cells += ["not tested", EMPTY, EMPTY, EMPTY]
                continue
            cells += [
                f"{row['auc']:.2f}", _p(row.get("permutation_p_value")),
                _p(row.get("shift_p_value")), _interval(row) or EMPTY,
            ]  # fmt: skip
        rows.append(cells)
    y = sheet_tables.table(
        figure, rows, x=0.04, y=y - 0.005,
        widths=(0.255, 0.07, 0.075, 0.075, 0.055, 0.055, 0.07, 0.075, 0.055, 0.055, 0.07), size=6.8,
    )  # fmt: skip
    uncut = [model for model, scored in by_model.items()
             if not next(iter(scored.values())).get("elements")]  # fmt: skip
    sentences = [
        _reading(label[model]["label"], scored, unit)
        for model, scored in by_model.items()
        if model not in uncut
    ]
    if uncut:
        sentences.append(_uncut(context, uncut))
    one = unit.removesuffix("s")
    sentences.append(
        f"Each {one} is scored by the mean of a model's map over its scored composites, with the "
        f"satellite reliabilities fitted again without it. AUC: how often a {one} that reaches "
        f"the cut scores above one that does not (0.5 is chance, ties count half); its 95 % "
        f"interval resamples whole {unit}. p: the share of {validation.get('draws')} references "
        f"doing at least as well, the {unit}' labels permuted among them and the map shifted on "
        f"a torus off them; the test decides where both fall to "
        f"{validation.get('significance', 0.05):g} or below on the same side."
    )
    y = _notes_down(figure, sentences, x=0.04, y=y - 0.012, width=200, size=6.6)
    _place_table(figure, context, by_model, y=y - 0.005)
    return figure


def _notes_down(figure, notes: Sequence[str], *, x: float, y: float, width: int,
                size: float) -> float:  # fmt: skip
    """``notes`` from ``y`` down, wrapped to ``width`` characters, half a line apart, as
    ``map_sheets.wrapped`` sets them; returns the ``y`` below the last."""

    step = size * 1.45 / (map_sheets.SHEET_SIZE_IN[1] * 72)
    for note in notes:
        for line in map_sheets.wrap_note(note, width):
            figure.text(x, y, line, fontsize=size, va="top", color="#222222")
            y -= step
        y -= step * 0.5
    return y


def _test_rules(context) -> list[str]:
    """The test sheet's opening notes: what reaching the cut means, the cuts, the drilling read
    and the holes counted as one place."""

    validation, drilling = context["validation"], context["drilling"]
    cuts = drilling.get("cuts") or {}
    depth = drilling.get("depth_m") or list(context["depth"])
    minimum = float(validation.get("minimum_intersection_m") or 0.0)
    rules = [
        f"A hole reaches the cut for a model where {validation.get('rule')}, between "
        f"{depth[0]:g} and {depth[1]:g} m below its collar (the depth the maps' geophysical "
        "evidence reads). Cuts: "
        + ", ".join(f"{element} {item['ppm']:g} ppm" for element, item in cuts.items())
        + ". This says only that core pXRF read the metal above a background fence; it is not "
        "an assayed intercept and implies no grade or tonnage (JORC Code)."
    ]
    if drilling.get("read"):
        length = drilling.get("composite_m")

        def count(key: str) -> str:
            value = drilling.get(key)
            return f"{value:,}" if isinstance(value, int) else str(value)

        line = (
            f"Drilling: {drilling.get('run')}, {count('holes_with_intervals')} holes with "
            f"{count('intervals')} {f'{length:g} m ' if length else ''}composites of core "
            f"pXRF in that depth on the {drilling.get('reference_scale')} scale, made as the drill "
            f"calculation composites its analyses; {count('intervals_reaching_cut')} of "
            "them reach a cut"
        )
        if minimum > 0:
            line += (
                f", {count('intervals_in_intersections')} of them in runs of at least "
                f"{minimum:g} m without a break"
            )
        rules.append(f"{line}. {drilling.get('basis') or ''}".strip())
    places = validation.get("places", [])
    merged = [row["place"] for row in places if len(row["holes"]) > 1]
    if merged:
        rules.append(
            "Holes whose scored composites lie mostly in the same cells of the map (at least "
            f"{validation.get('place_overlap', 0.5):.0%} of each one's score) count as one "
            f"place, scored once and reaching the cut where any of them does: "
            f"{'; '.join(merged)}. The {sum(len(row['holes']) for row in places)} holes are "
            f"{len(places)} places."
        )
    return rules


def _uncut(context, models: Sequence[str]) -> str:
    """One sentence for every model none of whose commodities has a declared cut, naming each
    model's commodities, rather than a sentence each that repeats the cuts."""

    compiled = context["compiled"]
    label = compiled.model.hypotheses
    named = "; ".join(
        f"{label[model]['label']}, with {', '.join(compiled.catalogue.models[model].commodities)}"
        for model in models
    )
    cuts = ", ".join(context["drilling"].get("cuts") or {})
    return (
        f"Not tested, since no cut is declared for any of their commodities: {named}. Cuts are "
        f"declared for {cuts}."
    )


def _reading(name: str, scored: Mapping[str, Mapping[str, Any]], unit: str) -> str:
    """One model's result in words: why it is not tested, or its AUCs with their p-values and
    what they decide."""

    first = next(iter(scored.values()))
    if first.get("auc") is None:
        return f"{name} is not tested: {first.get('reason', 'no reason recorded')}."
    parts = []
    for score, title in (("against_others", "against the other models"),
                         ("against_barren", "against barren ground")):  # fmt: skip
        row = scored.get(score)
        if row is not None and row.get("auc") is not None:
            parts.append(
                f"AUC {row['auc']:.2f} {title} (p {_p(row.get('permutation_p_value'))} and "
                f"{_p(row.get('shift_p_value'))})"
            )
    verdicts = {row.get("verdict", "undecided") for row in scored.values()}
    verdict = verdicts.pop() if len(verdicts) == 1 else "undecided"
    return (
        f"{name}: {' and '.join(parts)} over {first['reaching']} {unit} that reach the cut and "
        f"{first['not_reaching']} that do not. {VERDICTS.get(verdict, VERDICTS['undecided'])}"
    )


def _place_table(figure, context, by_model, *, y: float) -> None:
    """Each place's holes, composites scored and, per model with a cut, whether it reaches the
    cut and its map's score against the other models, as many as the sheet holds."""

    validation = context["validation"]
    places = validation.get("places", [])
    models = [model for model, scored in by_model.items()
              if next(iter(scored.values())).get("elements")]  # fmt: skip
    if not places or not models:
        return
    label = context["compiled"].model.hypotheses
    unit = validation.get("unit", "holes")
    rows = [[
        unit.removesuffix("s").capitalize(), "Composites scored",
        *(f"{label[model]['label']}: reaches the cut; log10 Bayes factor against the others"
          for model in models),
    ]]  # fmt: skip
    for place in places:
        cells = [place["place"], str(place["intervals_scored"])]
        for model in models:
            reached = place.get(f"reaches:{model}")
            word = EMPTY if reached is None else ("reaches" if reached else "does not")
            cells.append(f"{word}; {place[f'against_others:{model}']:+.2f}")
        rows.append(cells)
    size = 6.4
    widths = (0.14, 0.07, *([min(0.2, 0.72 / len(models))] * len(models)))
    # A line is kept under the table for the word on the places it leaves out.
    room = y - PAGE_FLOOR - sheet_tables.table_line(size)
    heading = sheet_tables.table_rows(rows[:1], widths=widths, size=size)
    shown = sheet_tables.table_pages(rows, widths=widths, size=size, room=room)[0]
    if shown and sheet_tables.table_height([*heading, shown[0]], size=size) > room:
        shown = []
    bottom = sheet_tables.table(figure, [*heading, *shown], x=0.04, y=y, widths=widths, size=size)
    if len(rows) - 1 > len(shown):
        figure.text(
            0.04, bottom, f"and {len(rows) - 1 - len(shown)} more {unit} in the drilled test's "
            "table that comes with the package", fontsize=size, va="top", style="italic",
        )  # fmt: skip


def _methods(context) -> list[str]:
    compiled = context["compiled"]
    return [
        "Each cell of the grid is scored as the centre of a disc of the window radius, read by "
        "the deposit-hypotheses operation's rules for a detail area: the magnetic models' high "
        "and halo ground and the IP fits' chargeable ground against each run's ground outside "
        "the window, the resistivity shells, the soils against their fences, the rock chips at "
        "their own percentiles, the map units and intrusion bands, and the mineral systems "
        "against their run's share.",
        "Each level is scored by the catalogue's likelihood rows "
        f"({compiled.catalogue.version}); the families' members are weighted to count once "
        "together; the kinds are treated as independent given the model, as in the area "
        "ranking. A model's map is its Bayes factor against the others together (each by its "
        "prior) and against barren ground, with its relative weight under the licence's priors.",
        "Where no inverted magnetic model observes a window, the declared 2-D magnetic grid "
        "is read by the same magnetic rule in its place; never both.",
        "Each soil population is read within the larger of the window and the radius at "
        "which a square grid of its station spacing always holds the catalogue's minimum "
        "number of results (for three, 1.12 spacings: a grid edge's midpoint to its third "
        "station), so its evidence does not switch on and off with where a cell falls among "
        "its stations. The spacing is the median distance from a station to its third "
        "nearest, the spacing of a square grid and the longer side of a rectangular one. Rock "
        "chips are taken where rock crops out, not on a grid, and keep the window.",
        *_reach_lines(context["surface_reach"], context["populations"]),
        context["satellite_text"],
        "Each map is tested on the drilled holes it did not see (see the test sheet).",
        "Drawn between cell centres: a cell is the centre of a window wider than itself, so the "
        "sheets and the 3-D view draw each map interpolated bilinearly between the cell "
        "centres, its weights taken over the centres that hold a value, and contour it there by "
        "marching squares, no line entering a cell nothing observes: each deposit model's "
        "Bayes factor against barren ground at "
        + ", ".join(f"{level:g}" for level in context["display"].factor_levels)
        + " (the bounds of Kass and Raftery's bands of evidence, 1995) and its relative weight "
        "at "
        + ", ".join(f"{level:g}" for level in context["display"].weight_levels)
        + " (judgement), and where each model ranks first, its relative weight interpolated so "
        "at least every other model's; the coverage is drawn as the areas where the count of "
        "families, interpolated so, rounds to each count. The GeoPackage holds these lines and "
        "areas; the rasters keep the cells, the values every number is read from.",
    ]


def _reach_lines(
    reach: Sequence[Mapping[str, Any]], populations: Sequence[Mapping[str, Any]] = ()
) -> list[str]:
    """Each surface population's radius, for the sheets, the population named as its run's
    records name it (``populations``, the run's record of what it read;
    ``geochemistry_package.reader_name``), not by its key."""

    from mining_pipeline.products.geochemistry_package import reader_name

    if not reach:
        return []
    names = {
        str(item["population"]): reader_name(
            str(item.get("name") or item["population"]),
            str(item.get("method") or ""),
            str(item.get("role") or "soil"),
        )
        for item in populations
    }
    return [
        "Surface populations, read within: "
        + "; ".join(
            f"{names.get(str(item['population']), item['population'])}, {item['stations']} "
            f"{item['role']} stations {map_sheets.format_value(item['neighbour_spacing_m'])} m "
            f"apart: {item['radius_m']:.0f} m"
            for item in reach
        )
        + "."
    ]


def _satellite_text(record: Mapping[str, Any], compiled) -> str:
    systems = record.get("systems") or {}
    if not systems:
        return f"Satellite systems: not read ({record.get('reason', 'none supplied')})."
    read = {k: v for k, v in systems.items() if v.get("weight", 0) > 0}
    if not read:
        return (
            "Satellite systems: not read; they enter a map only at a reliability fitted on "
            f"drilled intervals ({record.get('reason') or 'none earned one'})."
        )
    return (
        "Satellite systems read at their fitted reliabilities: "
        + "; ".join(
            f"{compiled.system_label(key)} {value['weight']:.2f}"
            for key, value in sorted(read.items())
        )
        + "."
    )


# ---- the outputs -----------------------------------------------------------------------------
def _cells_table(grid, scores, values) -> pd.DataFrame:
    x, y = grid.centres()
    frame: dict[str, Any] = {"easting": x, "northing": y}
    names = sorted({name for shown in scores.levels for name in shown})
    for name in names:
        frame[f"level:{name}"] = [
            " or ".join(shown.get(name, ())) or None for shown in scores.levels
        ]
    for family, weight in values.family_weight.items():
        frame[f"weight:{family}"] = weight
    for family, factors in values.contributions.items():
        for index, model in enumerate(values.models):
            frame[f"factor:{family}:{model}"] = np.where(values.observed[family], factors[index],
                                                         np.nan)  # fmt: skip
    for index, model in enumerate(values.models):
        frame[f"against_others:{model}"] = values.against_others[index]
        frame[f"against_barren:{model}"] = values.against_barren[index]
        frame[f"weight:{model}"] = values.weights[index]
    return pd.DataFrame(frame)


def _layers(boundary, areas, holes, epsg: int) -> list[package_outputs.Layer]:
    import geopandas as gpd

    from mining_pipeline.products.qgis_project import (
        line_symbol,
        point_symbol,
        polygon_outline,
        single_symbol_qml,
    )

    def rgba(colour: str) -> str:
        return ",".join(str(int(round(255 * c))) for c in color_ramps.hex_to_rgb(colour)) + ",255"

    layers = [
        package_outputs.Layer(
            name="licence",
            frame=gpd.GeoDataFrame({"name": ["licence"]}, geometry=[boundary], crs=epsg),  # ty: ignore[no-matching-overload]
            title="Licence", group=package_outputs.OUTLINES,
            style=single_symbol_qml(
                polygon_outline(rgba(map_sheets.BOUNDARY_COLOUR), 0.5, dash=True), geometry_type=2
            ),
        ),
    ]  # fmt: skip
    if areas:
        layers.append(
            package_outputs.Layer(
                name="detail_areas",
                frame=gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                    {"name": [n for n, _ in areas]}, geometry=[g for _, g in areas], crs=epsg
                ),
                title="Detail areas", group=package_outputs.OUTLINES,
                style=single_symbol_qml(
                    polygon_outline(rgba(map_sheets.AREA_COLOUR), 0.6), geometry_type=2
                ),
                label="name", label_scale=package_outputs.AREA_LABEL_SCALE,
            )
        )  # fmt: skip
    if holes is not None and len(holes):
        from shapely.geometry import LineString

        traces = [
            LineString([(row.easting, row.northing), (row.toe_easting, row.toe_northing)])
            for row in holes.itertuples()
        ]
        layers += [
            package_outputs.Layer(
                name="drilled_hole_traces",
                frame=gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                    holes[["hole_id", "place"]], geometry=traces, crs=epsg
                ),
                title="Drilled holes tested, straight traces in plan",
                group=package_outputs.OUTLINES,
                style=single_symbol_qml(
                    line_symbol(rgba(color_ramps.DRILL_TRACE_COLOUR), 0.4), geometry_type=1
                ),
            ),
            package_outputs.Layer(
                name="drilled_holes",
                frame=gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                    holes, geometry=gpd.points_from_xy(holes["easting"], holes["northing"]),
                    crs=epsg,
                ),
                title="Drilled holes tested, collars", group=package_outputs.OUTLINES,
                style=single_symbol_qml(
                    point_symbol(rgba(color_ramps.DRILL_TRACE_COLOUR), 2.0), geometry_type=0
                ),
                label="hole_id", label_scale=package_outputs.DETAIL_LABEL_SCALE,
            ),
        ]  # fmt: skip
    return layers


def _joined(value):
    """A list of a record as one cell of a table: its items joined by semicolons."""

    return "; ".join(map(str, value)) if isinstance(value, list) else value


def _reach_word(value) -> str | None:
    """Whether a place reaches the cut, as a table writes it."""

    if value is None or value is pd.NA:
        return None
    return "reaches" if value else "does not"


def _places_table(validation: Mapping[str, Any]) -> pd.DataFrame:
    """The places tested, one row each: its holes, composites, satellite weights, scores and
    whether it reaches the cut for each model."""

    rows = []
    for place in validation.get("places") or []:
        row = {key: _joined(value) for key, value in place.items() if key != "satellite_weights"}
        row.update(
            {key: _reach_word(value) for key, value in place.items() if key.startswith("reaches:")}
        )
        row.update({f"satellite:{k}": v for k, v in (place.get("satellite_weights") or {}).items()})
        rows.append(row)
    return pd.DataFrame(rows)


def _holes(collars: pd.DataFrame | None, validation: Mapping[str, Any]) -> pd.DataFrame | None:
    """Each hole tested: its collar and the end of its straight trace in plan, the place it
    belongs to, that place's score per model and whether it reaches the cut for each."""

    from mining_pipeline.core.drilling.hole_database import trace_points

    if collars is None or not len(collars):
        return None
    rows = []
    for collar in collars.to_dict("records"):
        top = (float(collar["easting"]), float(collar["northing"]), float(collar["elevation_m"]))
        end = trace_points(
            top, float(collar["azimuth_deg"]), float(collar["dip_deg"]), [collar["length_m"]]
        )[0]
        rows.append(
            {"hole_id": str(collar["hole_id"]), "easting": top[0], "northing": top[1],
             "toe_easting": float(end[0]), "toe_northing": float(end[1])}
        )  # fmt: skip
    holes = pd.DataFrame(rows)
    scored = [
        {"hole_id": hole, **{key: _reach_word(value) if key.startswith("reaches:") else value
                             for key, value in place.items()
                             if key not in ("holes", "satellite_weights")}}
        for place in validation.get("places") or []
        for hole in place["holes"]
    ]  # fmt: skip
    if scored:
        holes = holes.merge(pd.DataFrame(scored), on="hole_id", how="left")
    else:
        holes["place"] = holes["hole_id"]
    return holes.rename(columns=lambda column: str(column).replace(":", "__"))


def write_maps(
    output: Path,
    *,
    spec,
    compiled,
    grid,
    scores,
    reliabilities: Mapping[str, float],
    boundary,
    areas: Sequence[tuple[str, Any]],
    terrain: Path | None,
    collars: pd.DataFrame | None,
    validation: Mapping[str, Any],
    provenance: tuple[Sequence[Any], Sequence[Any]],
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """Write the maps of ``scores`` (``core.interpretation.deposit_maps``) with the satellite
    systems at ``reliabilities``, the test of each on the drilled holes (``collars``: those
    tested) and the package, into ``output``; returns the operation's result facts."""

    from mining_pipeline.core.interpretation.deposit_maps import FAMILIES
    from mining_pipeline.strict_json import dump_json, finite_or_none

    output = Path(output)
    folder = output / package_outputs.FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    values = scores.maps(reliabilities)
    stem = f"{sheet_package.safe_name(spec.project, 'Licence')}_Deposit_Maps"
    project_rasters, raster_records = _rasters(folder, grid, values, compiled)
    contours = map_contours(
        values.models,
        compiled.barren,
        {model: grid.spread(values.against_barren[i]) for i, model in enumerate(values.models)},
        {model: grid.spread(values.weights[i]) for i, model in enumerate(values.models)},
        grid.transform,
    )
    cells = _cells_table(grid, scores, values)
    atomic_bytes(output / CELLS_FILE, cells.to_parquet(index=False))
    holes = _holes(collars, validation)
    depth = (spec.grid.depth_from_m, compiled.cut("magnetic", "area_depth_m"))
    reason = validation.get("reason", "")
    west, south, east, north = boundary.bounds
    context = {
        "project": spec.project, "epsg": spec.epsg, "grid": grid, "values": values,
        "compiled": compiled, "boundary": boundary, "areas": list(areas), "holes": holes,
        "frame": sheet_package.to_panel(sheet_package.padded((west, east, south, north), 0.03), _MAP),
        "shade": sheet_package.FrameShade(terrain, spec.epsg), "cell": spec.grid.cell_m,
        "window": spec.grid.window_radius_m, "depth": depth, "validation": validation,
        "validation_reason": reason, "leading_classes": raster_records["coverage"][
            "leading_classes"],
        "satellite_text": _satellite_text(record.get("satellite") or {}, compiled),
        "surface_reach": list(record.get("surface_reach") or []),
        "populations": list(record.get("populations") or []),
        "drilling": dict(record.get("drilling") or {}), "contours": contours, "display": between_centres.display_standard().deposit_maps,
    }  # fmt: skip
    deposit_models = [model for model in values.models if model != compiled.barren]
    sheets = [
        sheet_package.Sheet("Summary", lambda: _summary_sheet(context)),
        sheet_package.Sheet("Coverage", lambda: _coverage_sheet(context)),
        *(
            sheet_package.Sheet(f"Model_{model}", lambda model=model: _model_sheet(context, model))
            for model in deposit_models
        ),
        sheet_package.Sheet("Drilled_Test", lambda: _validation_sheet(context)),
    ]
    runs, files = provenance
    sources_name = f"{stem}_Sources.csv"
    sheets += package_outputs.provenance_sheets(
        spec.project, statements=_methods(context), runs=runs, files=files, epsg=spec.epsg,
        terrain=terrain, sources_name=sources_name,
    )  # fmt: skip
    created = datetime.now(UTC).strftime("%Y-%m-%d")
    pages = sheet_package.write_sheets(
        sheets, folder, folder / f"{stem}.pdf", file_name=sheet_package.numbered(stem),
        title=f"{spec.project}: deposit maps",
        footer=lambda file: (
            f"Deposit maps | EPSG:{spec.epsg} | colour standard {color_ramps.STYLE_VERSION} | "
            f"generated {created} | {file}"
        ),
    )  # fmt: skip
    model_rows = []
    for index, model in enumerate(values.models):
        others = values.against_others[index]
        seen = np.isfinite(others)
        model_rows.append(
            {
                "model": model,
                "label": compiled.model.hypotheses[model]["label"],
                "prior": compiled.model.priors[model],
                "cells_observed": int(seen.sum()),
                "cells_above_1": int((others[seen] > 0).sum()),
                "cells_above_10": int((others[seen] > 1).sum()),
                "median_log10_against_others": float(np.median(others[seen]))
                if seen.any()
                else None,
            }
        )
    family_rows = [
        {
            "family": name,
            "kinds": ", ".join(kinds),
            "cells_observed": int(values.observed[name].sum()),
            "share_observed": float(values.observed[name].mean()),
        }
        for name, kinds in FAMILIES.items()
    ]
    satellite_rows = [
        {"system": key, **{k: v for k, v in item.items() if not isinstance(v, dict)}}
        for key, item in ((record.get("satellite") or {}).get("systems") or {}).items()
    ]
    tables = [
        package_outputs.Table("models", pd.DataFrame(model_rows)),
        package_outputs.Table("families", pd.DataFrame(family_rows)),
        package_outputs.Table(
            "surface_reach", pd.DataFrame(list(record.get("surface_reach") or []))
        ),
        package_outputs.Table("satellite_fits", pd.DataFrame(satellite_rows)),
        package_outputs.Table(
            "validation",
            pd.DataFrame(
                [
                    {
                        **{k: _joined(v) for k, v in row.items() if k != "interval"},
                        "interval_low": (row.get("interval") or [None, None])[0],
                        "interval_high": (row.get("interval") or [None, None])[1],
                    }
                    for row in validation.get("results", [])
                ]
            ),
        ),
        package_outputs.Table("validation_places", _places_table(validation)),
    ]
    package_outputs.write_outputs(
        folder, stem, title=f"{spec.project}: deposit maps", epsg=spec.epsg,
        layers=[*_layers(boundary, areas, holes, spec.epsg),
                *_contour_layers(contours, compiled, spec.epsg)],
        tables=tables, files=files,
        rasters=project_rasters,
        groups=["Summary", _GROUP_CONTOURS, _GROUP_OTHERS, _GROUP_BARREN, _GROUP_WEIGHTS,
                _GROUP_COVERAGE,
                package_outputs.OUTLINES],
        extent=(west, south, east, north),
    )  # fmt: skip
    facts = {
        "project": spec.project,
        "epsg": spec.epsg,
        "operation": "interpretation.deposit-maps",
        "catalogue": {
            "path": compiled.paths.get("catalogue"),
            "version": compiled.catalogue.version,
            "status": compiled.catalogue.status,
        },
        "licence": {
            "path": compiled.paths.get("licence"),
            "priors": {key: item.prior for key, item in compiled.licence.models.items()},
            "barren": compiled.barren,
            "barren_from_map": compiled.barren_rows,
        },
        "cuts": compiled.cuts,
        "grid": {
            "cell_m": spec.grid.cell_m,
            "window_radius_m": spec.grid.window_radius_m,
            "depth_from_m": depth[0],
            "depth_to_m": depth[1],
            "bounds": list(grid.bounds),
            "shape": list(grid.shape),
            "cells_scored": int(grid.inside.sum()),
            "cells_with_evidence": int((values.families_observed > 0).sum()),
        },
        "families": family_rows,
        "models": model_rows,
        "rasters": raster_records,
        "factor_limit_log10": FACTOR_LIMIT,
        "between_centres": {
            "rule": between_centres.display_standard().interpolation,
            "note": between_centres_note(spec.grid.cell_m),
            "factor_levels": list(context["display"].factor_levels),
            "weight_levels": list(context["display"].weight_levels),
            "contour_layers": [f"contours_{model}" for model in contours.weights],
            "regions_layer": REGIONS_LAYER,
            "leading_area_ha": {
                model: float(region.area) / 1e4 for model, region in contours.regions.items()
            },
        },
        "satellite_reliabilities": dict(reliabilities),
        "validation": validation,
        "inputs": dict(record),
        "cells_table": CELLS_FILE,
        "package": package_outputs.FOLDER,
        "pages": [page["file"] for page in pages],
        "qualification": QUALIFICATION,
    }
    document = finite_or_none(json.loads(json.dumps(facts, default=_plain)))
    atomic_bytes(folder / f"{stem}_Facts.json", dump_json(document).encode("utf-8"))
    # The run's own record, where the 3-D view and later operations read the maps; its raster
    # paths are relative to the output folder, because the run is written to staging and moved.
    atomic_bytes(
        output / SUMMARY_FILE,
        json.dumps(document, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8"),
    )
    package_outputs.write_index(folder, stem, project=spec.project, package="deposit maps")
    tested = [row for row in validation.get("results", []) if row.get("auc") is not None]
    return {
        "cells_scored": facts["grid"]["cells_scored"],
        "cells_with_evidence": facts["grid"]["cells_with_evidence"],
        "models": [row["model"] for row in model_rows],
        "satellite_reliabilities": dict(reliabilities),
        "validated": [
            {"model": row["model"], "score": row["score"], "auc": row["auc"]} for row in tested
        ],
        "validation_reason": reason or None,
        "notes": list(record.get("notes", [])),
        "qualification": QUALIFICATION,
    }


def _plain(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if hasattr(value, "item"):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    return str(value)
