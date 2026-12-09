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
- the GeoPackage (licence, detail areas and the drilled holes tested), the tables, the QGIS
  project, the Facts, the Sources and the index.

The sheets and the 3-D view draw the maps between the centres of their cells
(``between_centres``, the owner's decision of 2 December 2026): a 50 m cell is the centre of a
250 m window, so the cells drawn whole show the grid, not the evidence. Every map is a map page
of the shared layout (``sheet_package.map_page``). Each model's map is drawn as an image
interpolated bilinearly between the centres (``map_sheets.draw_surface``), the model ranked
first as the model whose interpolated relative weight is the largest and the coverage as the
interpolated count of families rounded (``map_sheets.draw_classes``), without contours: the
3-D view alone contours the maps (:func:`map_contours`, the owner's request of 7 December 2026):
each model's Bayes factor against barren ground at the bounds of Kass and Raftery's bands of
evidence, its relative weight at the processing standard's levels, and where it ranks first.
Every page says so, and the rasters keep the cells, the values.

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
#: The lowest a table on the test sheet reaches, in figure fractions: clear of the footer.
PAGE_FLOOR = 0.07
QUALIFICATION = (
    "Each cell is scored as the centre of a window treated as a detail area is: the evidence "
    "inside the window, judged by the deposit catalogue's rules against each run's ground "
    "outside it, scored by the catalogue's drafted likelihoods and the licence's priors. A map "
    "says how many times likelier the window's evidence is under a model than under the "
    "licence's other models (or barren ground); it is not the probability that a deposit "
    "exists, and neighbouring cells share their windows' evidence. Families that observe "
    "nothing at a cell are left out there, and evidence without a reliability (the satellite "
    "mineral systems) is set aside, as in the area ranking. No tonnage or grade is derived."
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
_GROUP_OTHERS = "Deposit models against the others"
_GROUP_BARREN = "Deposit models against barren ground"
_GROUP_WEIGHTS = "Relative weights"
_GROUP_COVERAGE = "Coverage"
#: How opaque the maps are drawn over the terrain's hillshade, so the relief reads through them.
MAP_OPACITY = 0.85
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
    """What the 3-D view draws of the maps between their cell centres (``between_centres``),
    where the sheets draw the maps as images alone: per deposit model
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
    """The contours and areas of the maps, each grid north row first on ``transform``, as the
    3-D view draws them from the run's rasters (``scene_deposits.deposit_map_outlines``). The
    levels are the processing standard's (``map_display.deposit_maps``)."""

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
    """A contour's words, as the 3-D view's legend gives them."""

    if quantity == "against_barren":
        from mining_pipeline.core.interpretation.deposit_bands import glow_band

        return f"Bayes factor {level:g} against barren ground ({glow_band(level)} evidence)"
    return f"relative weight {level:g}"


def between_centres_note(cell_m: float) -> str:
    """What every map page drawn between the cell centres says of it."""

    return (
        "Drawn between cell centres: colours interpolated bilinearly between the centres of the "
        f"{cell_m:g} m cells, never into a cell nothing observes; a display only, without "
        "contours (the 3-D view contours the maps). The cells, the package's rasters, are the "
        "values every number is read from."
    )


def factor_colour(level: float) -> str:
    """The colour of a Bayes factor's contour in the 3-D view: the factor scale's at its
    log10."""

    return _hex(color_ramps.colourize(np.array([math.log10(level)]), _factor_scale([0.0]))[0] / 255)


def weight_colour(level: float) -> str:
    """The colour of a relative weight's contour in the 3-D view: the weight scale's at the
    level."""

    return _hex(color_ramps.colourize(np.array([level]), _weight_scale([0.0]))[0] / 255)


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
def _page(context, title: str, *, place: str | None = None):
    """A map page of the licence (``sheet_package.map_page``, for ``place`` where it is for one)
    on the terrain's hillshade, with the licence, the detail areas and the drilled holes
    tested."""

    frame = context["frame"]
    page = sheet_package.map_page(
        context["project"], title, frame, epsg=context["epsg"], place=place,
        relief=context["shade"](frame), boundary=[context["boundary"]], areas=context["areas"],
    )  # fmt: skip
    _draw_holes(page.axes, context["holes"])
    return page


def _extent(context) -> tuple[float, float, float, float]:
    """The (west, east, south, north) of the map's grid."""

    west, south, east, north = context["grid"].bounds
    return (west, east, south, north)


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


def _hole_handles(context) -> list:
    """The drilled holes' entry in a map's key, where the map draws any."""

    from matplotlib.lines import Line2D

    if context["holes"] is None or not len(context["holes"]):
        return []
    return [
        Line2D(
            [], [], color=color_ramps.DRILL_TRACE_COLOUR, lw=HOLE_TRACE_WIDTH, marker="o",
            ms=HOLE_COLLAR_SIZE, mfc=color_ramps.DRILL_TRACE_COLOUR, mec="#202020", mew=0.4,
            label="Drilled hole tested: collar and straight trace in plan",
        )
    ]  # fmt: skip


def _model_sheet(context, model: str):
    values, compiled = context["values"], context["compiled"]
    index = values.models.index(model)
    label = compiled.model.hypotheses[model]["label"]
    page = _page(context, "Evidence against the other models", place=label)
    cells = values.against_others[index]
    scale = _factor_scale(cells)
    map_sheets.draw_surface(
        page.axes, context["grid"].spread(cells), _extent(context), scale, frame=page.frame,
        alpha=MAP_OPACITY,
    )  # fmt: skip
    seen = np.isfinite(cells)
    test = [row for row in context["validation"].get("results", []) if row["model"] == model]
    notes = [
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
        between_centres_note(context["cell"]),
    ]
    for row in test:
        if row["score"] == "against_others":
            notes.append(_test_text(row, context["validation"].get("unit", "holes")))
    if not test:
        notes.append(f"Not yet tested on drilled holes: {context['validation_reason']}.")
    sheet_package.side_column(
        page,
        colour_scale=scale,
        scale_title="log10 Bayes factor against the others",
        scale_notes=[
            f"Bayes factor of the evidence within {context['window']:g} m of each cell under "
            f"{label} against the licence's other models together (each by its prior): above "
            "1 (red) the window's evidence is likelier under this model, below 1 (blue) under "
            "the others. 2 on the scale is a factor of 100, -2 one of 1/100.",
            f"Cells observed: {int(seen.sum()):,} of {seen.size:,}; factor above 1 in "
            f"{int((cells[seen] > 0).sum()):,}, above 10 in {int((cells[seen] > 1).sum()):,}.",
        ],
        key=_hole_handles(context),
        notes=notes,
    )
    return page.figure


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
        return map_sheets.MISSING
    return f"{float(value):.3f}" if float(value) < 0.01 else f"{float(value):.2f}"


def _interval(row: Mapping[str, Any]) -> str | None:
    """An AUC's 95 % interval as 'low to high', or ``None`` where no resample gave one."""

    low, high = row.get("interval") or [None, None]
    if low is None or high is None:
        return None
    return f"{float(low):.2f} to {float(high):.2f}"


def _summary_sheet(context):
    from matplotlib.patches import Patch

    values, compiled = context["values"], context["compiled"]
    page = _page(context, "The deposit model ranked first")
    colours = {
        index: color_ramps.deposit_colour(model, barren=model == compiled.barren)
        for index, model in enumerate(values.models)
    }
    # The model ranked first is drawn on the squares the maps are drawn on: each model's relative
    # weight interpolated between the cell centres, and each square in the colour of the model
    # whose weight is the largest there, so neighbouring models meet where two interpolated
    # weights are equal, where the 3-D view draws the edge of the ground each ranks first.
    _image, drawn = map_sheets.draw_classes(
        page.axes, [context["grid"].spread(weights) for weights in values.weights],
        _extent(context), colours, frame=page.frame, alpha=MAP_OPACITY,
    )  # fmt: skip
    labels = compiled.model.hypotheses
    barren = values.models.index(compiled.barren)
    # The key lists the models the map colours, those ranked first somewhere, not the catalogue;
    # barren ground, the ground most of a licence is, first.
    key = [
        Patch(facecolor=colours[index], alpha=MAP_OPACITY,
              label=labels[values.models[index]]["label"])
        for index in sorted(drawn, key=lambda index: (index != barren, index))
    ]  # fmt: skip
    # The short notes first, so they stand whole above the north arrow; the rest under it.
    notes = [
        f"Grid {context['cell']:g} m; window radius {context['window']:g} m; the geophysics "
        f"read from {context['depth'][0]:g} to {context['depth'][1]:g} m below the ground. "
        "Each point is in the colour of the model with the largest relative weight under the "
        "licence's priors there, grey where barren ground has it.",
        between_centres_note(context["cell"]),
        QUALIFICATION,
        # The catalogue's own status is its change record, kept in the result facts; the reader
        # needs only which version scored the maps and what kind of numbers its rows are.
        f"Deposit-model catalogue version {compiled.catalogue.version}: its likelihoods are "
        "drafted judgement from the literature it cites, not frequencies measured at a licence.",
        context["set_aside_text"],
    ]
    sheet_package.side_column(page, key=[*key, *_hole_handles(context)], notes=notes)
    return page.figure


def _coverage_sheet(context):
    from matplotlib.patches import Patch

    from mining_pipeline.core.interpretation.deposit_maps import FAMILIES

    values = context["values"]
    page = _page(context, "Which families of evidence observe each cell")
    classes = coverage_classes(len(FAMILIES))
    # A count's ground is where the count of families, interpolated between the cell centres,
    # rounds to it (half-way counts round up, as the 3-D view's bands hold them): two
    # neighbouring counts meet half-way between their cells' centres.
    _image, drawn = map_sheets.draw_classes(
        page.axes, [context["grid"].spread(values.families_observed.astype(float))],
        _extent(context), {code: colour for code, _label, colour in classes},
        classify=lambda drawn: np.floor(drawn[0] + 0.5), frame=page.frame, alpha=MAP_OPACITY,
    )  # fmt: skip
    total = values.families_observed.size
    observed = "; ".join(
        f"{name.replace('_', ' ')} ({', '.join(KIND_WORDS.get(kind, kind) for kind in kinds)}) "
        f"{int(values.observed[name].sum()):,}, {map_sheets.percent(values.observed[name].mean())}"
        for name, kinds in FAMILIES.items()
    )
    sheet_package.side_column(
        page,
        key=[
            *(
                Patch(facecolor=colour, alpha=MAP_OPACITY, label=label)
                for code, label, colour in classes
                if code in drawn
            ),
            *_hole_handles(context),
        ],  # fmt: skip
        notes=[
            f"Cells each family observes, of the {total:,} scored: {observed}.",
            "A family that observes nothing at a cell is left out of its scores there, never "
            "read as absent. A family's members (every model's suites read from the same "
            "samples, the systems from the same mineral groups) count as one kind of evidence, "
            f"the rock chips together as "
            f"{context['compiled'].cut('geochemistry', 'rock_family_weight'):g} of one, each "
            "further weighed by its support (its samples, or the share of the window its "
            "models cover) and its reliability, as in the area ranking.",
            context["set_aside_text"],
            between_centres_note(context["cell"]),
            *_reach_lines(
                context["surface_reach"], context["populations"], window=context["window"]
            ),
        ],
    )
    return page.figure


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
            str(first["reaching"]) if cut else map_sheets.MISSING,
            str(first["not_reaching"]) if cut else map_sheets.MISSING,
        ]
        for name in SCORES:
            row = scored.get(name, {})
            if row.get("auc") is None:
                cells += ["not tested", *[map_sheets.MISSING] * 3]
                continue
            cells += [
                f"{row['auc']:.2f}", _p(row.get("permutation_p_value")),
                _p(row.get("shift_p_value")), _interval(row) or map_sheets.MISSING,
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
        f"Each {one} is scored by the mean of a model's map over its scored composites; the "
        f"map fits nothing on the holes. AUC: how often a {one} that reaches "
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
            word = map_sheets.MISSING if reached is None else ("reaches" if reached else "does not")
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
        f"({compiled.catalogue.version}) and weighed by the evidence contract the area ranking "
        "scores by: the members of a dependency group (the suites read from the same samples, "
        "the systems from the same pixels, the IP and resistivity where the IP reads the "
        "resistivity split) share one weight, and each observation's likelihood is raised to "
        "its share times its support and its reliability; the groups are treated as "
        "independent given the model. A model's map is its Bayes factor against the others "
        "together (each by its prior) and against barren ground, with its relative weight "
        "under the licence's priors.",
        "Where no inverted magnetic model covers a window, the magnetic family does not "
        "observe it: a 2-D grid is not read in its place, since no grid of a licence is "
        "qualified to score.",
        "Each soil population is read within the larger of the window and the radius at "
        "which a square grid of its station spacing always holds the catalogue's minimum "
        "number of results (for three, 1.12 spacings: a grid edge's midpoint to its third "
        "station), so its evidence does not switch on and off with where a cell falls among "
        "its stations. The spacing is the median distance from a station to its third "
        "nearest, the spacing of a square grid and the longer side of a rectangular one. Rock "
        "chips are taken where rock crops out, not on a grid, and keep the window.",
        *_reach_lines(context["surface_reach"], context["populations"]),
        context["set_aside_text"],
        "Each map is tested on the drilled holes (see the test sheet).",
        "Drawn between cell centres: a cell is the centre of a window wider than itself, so the "
        "sheets and the 3-D view draw each map as an image interpolated bilinearly between the "
        "cell centres, its weights taken over the centres that hold a value, never into a cell "
        "nothing observes; the model ranked first is the model whose interpolated relative "
        "weight is the largest, and the coverage the interpolated count of families rounded. "
        "The sheets draw no contours; the 3-D view contours each deposit model's Bayes factor "
        "against barren ground at "
        + ", ".join(f"{level:g}" for level in context["display"].factor_levels)
        + " (the bounds of Kass and Raftery's bands of evidence, 1995) and its relative weight "
        "at "
        + ", ".join(f"{level:g}" for level in context["display"].weight_levels)
        + " (judgement). The rasters keep the cells, the values every number is read from.",
    ]


def _reach_lines(
    reach: Sequence[Mapping[str, Any]],
    populations: Sequence[Mapping[str, Any]] = (),
    *,
    window: float | None = None,
) -> list[str]:
    """Each surface population's radius, for the sheets, the population named as its run's
    records name it (``populations``, the run's record of what it read;
    ``geochemistry_package.reader_name``), not by its key. Given the map's ``window`` radius,
    only the populations read beyond it are listed, and the others said to keep it: the coverage
    sheet's short form, the Methods listing every population."""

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

    def read(item) -> str:
        return (
            f"{names.get(str(item['population']), item['population'])}, {item['stations']} "
            f"{item['role']} stations {map_sheets.format_value(item['neighbour_spacing_m'])} m "
            f"apart: {item['radius_m']:.0f} m"
        )

    if window is None:
        return ["Surface populations, read within: " + "; ".join(map(read, reach)) + "."]
    wider = [item for item in reach if round(float(item["radius_m"])) > round(window)]
    if not wider:
        return [f"Every surface population is read within the {window:g} m window."]
    return [
        f"Read beyond the {window:g} m window, where the stations stand too far apart for the "
        "window to hold the catalogue's minimum: "
        + "; ".join(map(read, wider))
        + ". The other surface populations are "
        "read within the window (the Methods sheet lists each)."
    ]


def _set_aside_text(scores) -> str:
    """Which families observed something they hold no reliability for, and where, in words."""

    from mining_pipeline.core.interpretation.deposit_maps import FAMILIES

    held = [
        (name, int(flags.sum()))
        for name, flags in (scores.set_aside or {}).items()
        if name in FAMILIES and flags.any()
    ]
    if not held:
        return "Set aside: nothing; every family observed holds a reliability."
    return (
        "Set aside, observed but without a reliability fitted on drilled ground or declared, so "
        "scoring nothing: "
        + "; ".join(f"{name.replace('_', ' ')} at {count:,} cells" for name, count in held)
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
        qgis_rgba,
        single_symbol_qml,
    )

    layers = package_outputs.outline_layers([boundary], areas, epsg=epsg)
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
                    line_symbol(qgis_rgba(color_ramps.DRILL_TRACE_COLOUR), 0.4), geometry_type=1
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
                    point_symbol(qgis_rgba(color_ramps.DRILL_TRACE_COLOUR), 2.0), geometry_type=0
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
    """The places tested, one row each: its holes, composites, scores and whether it reaches the
    cut for each model."""

    rows = []
    for place in validation.get("places") or []:
        row = {key: _joined(value) for key, value in place.items()}
        row.update(
            {key: _reach_word(value) for key, value in place.items() if key.startswith("reaches:")}
        )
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
                             if key != "holes"}}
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
    boundary,
    areas: Sequence[tuple[str, Any]],
    terrain: Path | None,
    collars: pd.DataFrame | None,
    validation: Mapping[str, Any],
    provenance: tuple[Sequence[Any], Sequence[Any]],
    record: Mapping[str, Any],
    levels: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Write the maps of ``scores`` (``core.interpretation.deposit_maps``), the test of each on
    the drilled holes (``collars``: those tested), the levels each surface population's elements
    were judged at (``levels``, ``deposit_sources.judged_levels``) and the package, into
    ``output``; returns the operation's result facts."""

    from mining_pipeline.core.interpretation.deposit_maps import FAMILIES
    from mining_pipeline.strict_json import finite_or_none, write_json

    output = Path(output)
    folder = output / package_outputs.FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    values = scores.maps()
    stem = f"{sheet_package.safe_name(spec.project, 'Licence')}_Deposit_Maps"
    project_rasters, raster_records = _rasters(folder, grid, values, compiled)
    cells = _cells_table(grid, scores, values)
    atomic_bytes(output / CELLS_FILE, cells.to_parquet(index=False))
    holes = _holes(collars, validation)
    depth = (spec.grid.depth_from_m, compiled.cut("magnetic", "area_depth_m"))
    reason = validation.get("reason", "")
    west, south, east, north = boundary.bounds
    context = {
        "project": spec.project, "epsg": spec.epsg, "grid": grid, "values": values,
        "compiled": compiled, "boundary": boundary, "areas": list(areas), "holes": holes,
        "frame": sheet_package.to_panel(
            sheet_package.padded((west, east, south, north), 0.03), sheet_package.MAP_RECT
        ),
        "shade": sheet_package.FrameShade(terrain, spec.epsg), "cell": spec.grid.cell_m,
        "window": spec.grid.window_radius_m, "depth": depth, "validation": validation,
        "validation_reason": reason,
        "set_aside_text": _set_aside_text(scores),
        "surface_reach": list(record.get("surface_reach") or []),
        "populations": list(record.get("populations") or []),
        "drilling": dict(record.get("drilling") or {}),
        "display": between_centres.display_standard().deposit_maps,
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
        first = int((values.leading == index).sum())
        model_rows.append(
            {
                "model": model,
                "label": compiled.model.hypotheses[model]["label"],
                "prior": compiled.model.priors[model],
                "cells_ranked_first": first,
                "area_ranked_first_ha": first * spec.grid.cell_m**2 / 1e4,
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
            "cells_set_aside": int(scores.set_aside[name].sum()) if scores.set_aside else 0,
        }
        for name, kinds in FAMILIES.items()
    ]
    tables = [
        package_outputs.Table("models", pd.DataFrame(model_rows)),
        package_outputs.Table("families", pd.DataFrame(family_rows)),
        package_outputs.Table(
            "surface_reach", pd.DataFrame(list(record.get("surface_reach") or []))
        ),
        *([package_outputs.Table("geochemistry_levels", levels)] if levels is not None else []),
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
        layers=_layers(boundary, areas, holes, spec.epsg),
        tables=tables, files=files,
        rasters=project_rasters,
        groups=["Summary", _GROUP_OTHERS, _GROUP_BARREN, _GROUP_WEIGHTS, _GROUP_COVERAGE,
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
        },
        "validation": validation,
        "inputs": dict(record),
        "cells_table": CELLS_FILE,
        "package": package_outputs.FOLDER,
        "pages": [page["file"] for page in pages],
        "qualification": QUALIFICATION,
    }
    document = finite_or_none(facts)
    write_json(folder / f"{stem}_Facts.json", document)
    # The run's own record, where the 3-D view and later operations read the maps; its raster
    # paths are relative to the output folder, because the run is written to staging and moved.
    write_json(output / SUMMARY_FILE, document)
    package_outputs.write_index(folder, stem, project=spec.project, package="deposit maps")
    tested = [row for row in validation.get("results", []) if row.get("auc") is not None]
    return {
        "cells_scored": facts["grid"]["cells_scored"],
        "cells_with_evidence": facts["grid"]["cells_with_evidence"],
        "models": [row["model"] for row in model_rows],
        "validated": [
            {"model": row["model"], "score": row["score"], "auc": row["auc"]} for row in tested
        ],
        "validation_reason": reason or None,
        "notes": list(record.get("notes", [])),
        "qualification": QUALIFICATION,
    }
