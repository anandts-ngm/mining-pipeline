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
        "Drawn between cell centres (the owner's decision of 2 December 2026): colours "
        f"interpolated bilinearly between the centres of the {cell_m:g} m cells, lines and areas "
        "contoured there, never into a cell nothing observes; a display only. The cells, the "
        "package's rasters, are the values every number is read from."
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
    holes = context["holes"]
    if holes is not None and len(holes):
        axes.scatter(holes["easting"], holes["northing"], s=6, c=color_ramps.DRILL_TRACE_COLOUR,
                     edgecolors="black", linewidths=0.3, zorder=5)  # fmt: skip
    return axes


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
    figure.legend(
        handles=handles, loc="upper left", bbox_to_anchor=(0.645, 0.335), fontsize=6.3,
        frameon=False, title="Lines", title_fontsize=6.8, alignment="left",
    )  # fmt: skip
    seen = np.isfinite(cells)
    test = [row for row in context["validation"].get("results", []) if row["model"] == model]
    notes = [
        f"Bayes factor of the evidence within {context['window']:g} m of each cell under "
        f"{label} against the licence's other models together (each by its prior): above "
        "1 (red) the window's evidence is likelier under this model, below 1 (blue) under the "
        "others. 2 on the scale is a factor of 100, -2 one of 1/100.",
        f"Cells observed: {int(seen.sum())} of {seen.size}; factor above 1 in "
        f"{int((cells[seen] > 0).sum())}, above 10 in {int((cells[seen] > 1).sum())}.",
        f"Prior {compiled.model.priors[model]:.2f}; suite "
        f"{', '.join(compiled.model.hypotheses[model]['suite']) or '-'}; systems "
        f"{', '.join(compiled.model.hypotheses[model]['mineral_systems']) or '-'}.",
        "Lines: the model's Bayes factor against barren ground at the bounds of Kass and "
        "Raftery's bands of evidence (3 positive, 20 strong, 150 very strong), its relative "
        "weight, and the edge of the ground where it ranks first.",
        between_centres_note(context["cell"]),
    ]
    for row in test:
        if row["score"] == "against_others":
            notes.append(_test_text(row))
    if not test:
        notes.append(f"Not yet tested on drilled holes: {context['validation_reason']}.")
    # The notes beside the bar start level with its top, below its title, which runs across
    # their column.
    top = bar.get_position().y1
    map_sheets.wrapped(figure, notes, x=0.70, y=top, width=50, bottom=0.35, size=6.6)
    return figure


def _test_text(row: Mapping[str, Any]) -> str:
    if row.get("auc") is None:
        return f"Drilled test: {row.get('reason', 'not tested')}."
    interval = row.get("interval") or [None, None]
    return (
        f"Drilled test, each hole held out: AUC {row['auc']:.2f} over "
        f"{row['mineralised_holes']} mineralised and {row['barren_holes']} barren holes "
        f"(95 % interval {map_sheets.format_value(interval[0])}-"
        f"{map_sheets.format_value(interval[1])}); labels permuted give a median "
        f"{map_sheets.format_value(row.get('permutation_median'))} (p "
        f"{map_sheets.format_value(row.get('permutation_p_value'))}), the map shifted "
        f"{map_sheets.format_value(row.get('shift_median'))} (p "
        f"{map_sheets.format_value(row.get('shift_p_value'))})."
    )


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
    figure.canvas.draw()
    below = key.get_window_extent().transformed(figure.transFigure.inverted()).y0
    notes = [
        QUALIFICATION,
        f"Grid {context['cell']:g} m; window radius {context['window']:g} m; evidence from "
        f"{context['depth'][0]:g} m to {context['depth'][1]:g} m below the ground for the "
        "geophysics. The model ranked first has the largest relative weight under the "
        "licence's priors; grey where barren ground does. Each area is where the model's "
        "relative weight, interpolated between the cell centres, is at least every other "
        "model's, so neighbouring areas meet where two weights are equal.",
        between_centres_note(context["cell"]),
        f"Catalogue {compiled.catalogue.version}: {compiled.catalogue.status}",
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

    figure.legend(
        handles=[Patch(facecolor=colour, label=label) for _c, label, colour in classes],
        loc="upper left", bbox_to_anchor=(0.62, 0.89), fontsize=6.5, frameon=False,
    )  # fmt: skip
    total = values.families_observed.size
    rows = [["Family", "Kinds", "Cells", "Share"]]
    for name, kinds in FAMILIES.items():
        seen = int(values.observed[name].sum())
        rows.append([name.replace("_", " "), ", ".join(kinds), str(seen), f"{seen / total:.2f}"])
    map_sheets.table(figure, rows, x=0.62, y=0.55, widths=(0.09, 0.17, 0.05, 0.05), size=6.6)
    map_sheets.wrapped(
        figure,
        [
            "A family that observes nothing at a cell is left out of its scores there, never "
            "read as absent. The members of a family (the suites of every model read from the "
            "same samples, the systems from the same mineral groups) count together as one "
            "kind of evidence; the rock chips together weigh "
            f"{context['compiled'].cut('geochemistry', 'rock_family_weight'):g} of one (the "
            "catalogue's rock-family weight).",
            *_reach_lines(context["surface_reach"]),
            between_centres_note(context["cell"]),
        ],
        x=0.62, y=0.30, width=70, bottom=0.07, size=6.6,
    )  # fmt: skip
    return figure


def _validation_sheet(context):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, context["project"], "The maps against the drilled holes")
    results = context["validation"].get("results", [])
    if not results:
        map_sheets.wrapped(
            figure, [f"Not yet tested on drilled holes: {context['validation_reason']}."],
            x=0.04, y=0.85, width=150, bottom=0.07, size=8,
        )  # fmt: skip
        return figure
    rows = [["Model", "Score", "Holes", "Mineral.", "Barren", "AUC", "95 % interval",
             "Permuted median", "p", "Shifted median", "p"]]  # fmt: skip
    for row in results:
        interval = row.get("interval") or [None, None]
        rows.append(
            [
                row["model"], row["score"].replace("_", " "), str(row["holes"]),
                str(row["mineralised_holes"]), str(row["barren_holes"]),
                map_sheets.format_value(row.get("auc")),
                f"{map_sheets.format_value(interval[0])}-{map_sheets.format_value(interval[1])}",
                map_sheets.format_value(row.get("permutation_median")),
                map_sheets.format_value(row.get("permutation_p_value")),
                map_sheets.format_value(row.get("shift_median")),
                map_sheets.format_value(row.get("shift_p_value")),
            ]
        )  # fmt: skip
    bottom = map_sheets.table(
        figure, rows[:45], x=0.04, y=0.86,
        widths=(0.17, 0.09, 0.04, 0.05, 0.05, 0.04, 0.08, 0.08, 0.04, 0.08, 0.04), size=6.4,
    )  # fmt: skip
    map_sheets.wrapped(
        figure,
        [
            "Each hole is scored by the mean of a model's map over its trace within the "
            "evidence's depth, with the satellite reliabilities fitted again without it. A hole "
            "is mineralised for a model where an interval reaches the declared cut in one of the "
            "model's commodities. AUC: how often a mineralised hole scores above a barren one "
            "(0.5 is chance). The references permute the holes' labels and shift the map on a "
            f"torus, {context['validation'].get('draws')} times each.",
        ],
        x=0.04, y=min(bottom, 0.3) - 0.02, width=150, bottom=0.07, size=6.8,
    )  # fmt: skip
    return figure


def _methods(context) -> list[str]:
    compiled = context["compiled"]
    return [
        "Each cell of the grid is scored as the centre of a disc of the window radius, read by "
        "interpretation.deposit-hypotheses' rules for a detail area (deposit_evidence.assemble): "
        "the magnetic models' high and halo ground and the IP fits' chargeable ground against "
        "each run's ground outside the window, the resistivity shells, the soils against their "
        "fences, the rock chips at their own percentiles, the map units and intrusion bands, "
        "and the mineral systems against their run's share.",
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
        *_reach_lines(context["surface_reach"]),
        context["satellite_text"],
        "Each map is tested on the drilled holes it did not see (see the test sheet).",
        "Drawn between cell centres (the owner's decision of 2 December 2026): a cell is the "
        "centre of a window wider than itself, so the sheets and the 3-D view draw each map "
        "interpolated bilinearly between the cell centres, its weights taken over the centres "
        "that hold a value, and contour it there by marching squares, no line entering a cell "
        "nothing observes: each deposit model's Bayes factor against barren ground at "
        + ", ".join(f"{level:g}" for level in context["display"].factor_levels)
        + " (the bounds of Kass and Raftery's bands of evidence, 1995) and its relative weight "
        "at "
        + ", ".join(f"{level:g}" for level in context["display"].weight_levels)
        + " (judgement), and where each model ranks first, its relative weight interpolated so "
        "at least every other model's; the coverage is drawn as the areas where the count of "
        "families, interpolated so, rounds to each count. The GeoPackage holds these lines and "
        "areas; the rasters keep the cells, the values every number is read from.",
    ]


def _reach_lines(reach: Sequence[Mapping[str, Any]]) -> list[str]:
    """Each surface population's radius, for the sheets."""

    if not reach:
        return []
    return [
        "Surface populations, read within: "
        + "; ".join(
            f"{item['population']} ({item['role']}, {item['stations']} stations, spacing "
            f"{map_sheets.format_value(item['neighbour_spacing_m'])} m) {item['radius_m']:.0f} m"
            for item in reach
        )
        + "."
    ]


def _satellite_text(record: Mapping[str, Any]) -> str:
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
        + ", ".join(f"{key} {value['weight']:.2f}" for key, value in sorted(read.items()))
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
        layers.append(
            package_outputs.Layer(
                name="drilled_holes",
                frame=gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                    holes, geometry=gpd.points_from_xy(holes["easting"], holes["northing"]),
                    crs=epsg,
                ),
                title="Drilled holes tested", group=package_outputs.OUTLINES,
                style=single_symbol_qml(
                    point_symbol(rgba(color_ramps.DRILL_TRACE_COLOUR), 2.0), geometry_type=0
                ),
                label="hole_id", label_scale=package_outputs.DETAIL_LABEL_SCALE,
            )
        )  # fmt: skip
    return layers


def _holes(intervals: pd.DataFrame, validation: Mapping[str, Any]) -> pd.DataFrame | None:
    if intervals is None or not len(intervals):
        return None
    places = intervals.groupby("hole_id")[["easting", "northing"]].mean().reset_index()
    scored = pd.DataFrame(validation.get("holes") or [])
    if len(scored):
        scored = scored.drop(columns=["satellite_weights"], errors="ignore")
        places = places.merge(scored, on="hole_id", how="left")
    return places.rename(columns=lambda column: str(column).replace(":", "__"))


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
    intervals: pd.DataFrame,
    validation: Mapping[str, Any],
    provenance: tuple[Sequence[Any], Sequence[Any]],
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """Write the maps of ``scores`` (``core.interpretation.deposit_maps``) with the satellite
    systems at ``reliabilities``, the test of each on the drilled holes and the package, into
    ``output``; returns the operation's result facts."""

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
    holes = _holes(intervals, validation)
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
            "leading_classes"], "satellite_text": _satellite_text(record.get("satellite") or {}),
        "surface_reach": list(record.get("surface_reach") or []),
        "contours": contours, "display": between_centres.display_standard().deposit_maps,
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
                        **{k: v for k, v in row.items() if k != "interval"},
                        "interval_low": (row.get("interval") or [None, None])[0],
                        "interval_high": (row.get("interval") or [None, None])[1],
                    }
                    for row in validation.get("results", [])
                ]
            ),
        ),
        package_outputs.Table(
            "validation_holes",
            pd.DataFrame(validation.get("holes") or []).drop(
                columns=["satellite_weights"], errors="ignore"
            ),
        ),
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
