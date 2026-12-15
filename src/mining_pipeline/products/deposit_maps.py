"""The outputs of ``interpretation.deposit-maps``: per deposit model, licence-wide rasters of how
strongly the evidence around each cell supports it, the coverage of every family of evidence,
the test of each map on the drilled holes, and the package drawing them.

Beside the run's summary (``Deposit_Maps.json``) and its cells (``Deposit_Maps_Cells.parquet``:
every scored cell's levels, each family's weight and its factor against barren ground per
model, each model's maps, and last the maps that read the deposit models apart from barren
ground), ``package/`` holds, as every package does (``package_outputs``):

- ``rasters/<model>_against_others.tif`` and ``<model>_against_barren.tif``: log10 of the
  model's support ratio against the licence's other models together and against barren ground;
  ``rasters/<model>_weight.tif``: its relative weight; ``rasters/leading_model.tif``: the model
  ranked first; ``rasters/families_observed.tif`` and ``rasters/coverage.tif`` (one band per
  family): which families observed each cell; ``rasters/deposit_models_against_barren.tif``,
  ``rasters/leading_deposit_model.tif`` and ``rasters/leading_over_second.tif``: log10 of the
  support ratio of the deposit models together against barren ground, the deposit model ranked
  first with barren ground left out, and log10 of its relative weight over the second's. Float
  rasters hold NaN where no family observes a cell and outside the licence; every raster is
  north-up in the licence's CRS;
- the sheets (a summary with the leading model, the coverage, the three maps beside barren
  ground, one map per model, the test on the drilled holes, drawn by
  ``deposit_map_test_sheet``, Methods and Sources) as PNGs and one PDF;
- the GeoPackage (licence, detail areas and the drilled holes tested), the tables, the QGIS
  project, the Facts, the Sources and the index.

The sheets draw the maps between the centres of their cells (``between_centres``, the
owner's decision of 2 December 2026): a 50 m cell is the centre of a 250 m window, so the cells
drawn whole show the grid, not the evidence. Every map is a map page of the shared layout
(``sheet_package.map_page``). Each model's map is drawn as an image interpolated bilinearly
between the centres (``map_sheets.draw_surface``), the model ranked first as the model whose
interpolated relative weight is the largest and the coverage as the interpolated count of
families rounded (``map_sheets.draw_classes``), without contours; the deposit model ranked first
with barren ground left out likewise among the deposit models, faint where the evidence for
them together against barren ground falls below every band of ``deposit_bands`` (a factor
below 3). The 3-D view draws neither the
maps nor their outlines (the owner's decisions of 9 December 2026). Every page says so, and the
rasters keep the cells, the values.

Nothing here computes a scientific quantity: the maps are ``core.interpretation.deposit_maps``'s
and the test ``deposit_map_validation``'s. A support ratio is drawn as its log10 on one diverging
scale for every model, so a colour means the same factor on every sheet.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.interpretation.deposit_bands import WEAK_BELOW, below_bands, factor_text
from mining_pipeline.products import (
    between_centres,
    color_ramps,
    map_sheets,
    package_outputs,
    sheet_package,
)
from mining_pipeline.products.deposit_map_test_sheet import drilled_test_sheet, drilled_test_text

__all__ = [
    "FACTOR_LIMIT",
    "NO_EVIDENCE",
    "OUTSIDE",
    "QUALIFICATION",
    "SUMMARY_FILE",
    "between_centres_note",
    "coverage_classes",
    "write_maps",
]

SUMMARY_FILE = "Deposit_Maps.json"
CELLS_FILE = "Deposit_Maps_Cells.parquet"
#: Judgement: every support-ratio map is drawn from a ratio of 1/100 to 100 (log10 -2 to 2), so
#: one colour is one ratio on every sheet; larger ratios saturate. A hundred is where Jeffreys
#: (1961, Theory of Probability, Appendix B) calls a Bayes factor decisive; the ratio is not a
#: Bayes factor, so here the limit is a display convention only.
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
#: How faint the map of the deposit model ranked first draws ground where the evidence for the
#: deposit models together against barren ground is weak (``deposit_bands.WEAK_BELOW``): as faint
#: as the 3-D view draws what lies beyond a model's depth of investigation and the mineral-systems
#: sheets draw cells short of a system's minimum. A display setting, not a scientific number.
WEAK_OPACITY = 0.3
#: The key's swatch for that faint ground, a neutral grey apart from every model's colour.
WEAK_SWATCH = "#7f7f7f"
#: How a drilled hole is drawn on the maps: its trace's width and its collar's size in points.
HOLE_TRACE_WIDTH = 1.1
HOLE_COLLAR_SIZE = 3.2


def _factor_scale(values) -> color_ramps.ColorScale:
    style = color_ramps.quantity_style("log10_support_ratio", unit="log10", signed=True)
    return color_ramps.resolve_scale(style, values, limits=(-FACTOR_LIMIT, FACTOR_LIMIT))


def _separation_scale(values) -> color_ramps.ColorScale:
    # A ratio of the leading deposit model's weight over the second's is never below one, so it
    # is drawn as a magnitude from a ratio of 1 to the ratio maps' limit of 100.
    style = color_ramps.quantity_style("log10_weight_ratio", unit="log10")
    return color_ramps.resolve_scale(style, values, limits=(0.0, FACTOR_LIMIT))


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
    """The classes (code, label, colour) the families-observed raster is drawn in, on the
    sheets and in the QGIS project alike."""

    # A cell no family observes is drawn pale, so the ramp's darkest end is not read as evidence.
    colours = color_ramps.sample_colours("magnitude", families)
    return [(0, "no family", "#f0f0f0")] + [
        (count, f"{count} famil{'y' if count == 1 else 'ies'}", _hex(rgb))
        for count, rgb in enumerate(colours, start=1)
    ]


def _hex(rgb) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(int(round(255 * part)) for part in rgb[:3]))


def between_centres_note(cell_m: float) -> str:
    """What every map page drawn between the cell centres says of it."""

    return (
        "Drawn between cell centres: colours interpolated bilinearly between the centres of the "
        f"{cell_m:g} m cells, never into a cell nothing observes; a display only, without "
        "contours. The cells, the package's rasters, are the values every number is read from."
    )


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


def _deposit_rasters(folder: Path, grid, values, compiled) -> tuple[list, dict[str, Any]]:
    """The rasters of the maps that read the deposit models apart from barren ground in
    ``folder/rasters``: their support ratio together against barren ground, the deposit model
    ranked first with barren ground left out (coded as ``leading_model.tif`` codes each model)
    and how far it stands above the second; with how the project lists each and what the
    summary records of it."""

    from mining_pipeline.products.qgis_project import style_from_scale

    project: list[package_outputs.Raster] = []
    records: dict[str, Any] = {}
    for quantity, cells, scale_of, title in (
        ("deposit_models_against_barren", values.deposits_against_barren, _factor_scale,
         "Deposit models together against barren ground"),
        ("leading_over_second", values.leading_over_second, _separation_scale,
         "Leading deposit model over the second"),
    ):  # fmt: skip
        name = f"rasters/{quantity}.tif"
        scale = scale_of(cells)
        empty = "NaN: outside the licence, or no family observes the cell"
        if quantity == "leading_over_second":
            empty += ", or fewer than two deposit models are left to compare"
        _write_raster(
            folder / name, grid, [grid.spread(cells.astype(np.float32))], dtype="float32",
            nodata=float("nan"), tags={"quantity": quantity, "unit": "log10", "no_data": empty},
        )  # fmt: skip
        project.append(
            package_outputs.Raster(
                file=name, title=title, group="Summary",
                style=style_from_scale(scale, opacity=MAP_OPACITY), visible=False,
            )
        )  # fmt: skip
        records[quantity] = {"path": f"package/{name}", "colour_scale": scale.as_dict()}
    classes = [
        (code, "no family observes the cell, or the evidence rules out every deposit model", colour)
        if code == NO_EVIDENCE
        else (code, label, colour)
        for code, label, colour in _leading_classes(compiled, values.models)
        if code != 0
    ]
    codes = np.where(values.leading_deposit < 0, NO_EVIDENCE, values.leading_deposit + 1)
    name = "rasters/leading_deposit_model.tif"
    _write_raster(
        folder / name, grid, [grid.spread(codes.astype(np.uint8), fill=OUTSIDE)], dtype="uint8",
        nodata=OUTSIDE, tags={"classes": json.dumps(classes, ensure_ascii=False)},
    )  # fmt: skip
    project.append(
        package_outputs.Raster(
            file=name, title="Deposit model ranked first, barren ground left out",
            group="Summary", style=_paletted(classes), visible=False,
        )
    )  # fmt: skip
    records["leading_deposit_model"] = {"path": f"package/{name}", "classes": classes}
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


def _surface_sheet(
    context,
    title: str,
    cells: np.ndarray,
    scale: color_ramps.ColorScale,
    *,
    place: str | None = None,
    scale_title: str,
    scale_notes: Sequence[str],
    notes: Sequence[str],
):
    """A map page of one value per cell (``cells``), drawn between the cell centres on
    ``scale`` with its colour bar, the drilled holes keyed, and ``notes`` beside it."""

    page = _page(context, title, place=place)
    map_sheets.draw_surface(
        page.axes, context["grid"].spread(cells), _extent(context), scale, frame=page.frame,
        alpha=MAP_OPACITY,
    )  # fmt: skip
    sheet_package.side_column(
        page,
        colour_scale=scale,
        scale_title=scale_title,
        scale_notes=scale_notes,
        key=_hole_handles(context),
        notes=notes,
    )
    return page.figure


def _model_sheet(context, model: str):
    values, compiled = context["values"], context["compiled"]
    index = values.models.index(model)
    label = compiled.model.hypotheses[model]["label"]
    cells = values.against_others[index]
    scale = _factor_scale(cells)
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
            notes.append(drilled_test_text(row, context["validation"].get("unit", "holes")))
    if not test:
        notes.append(f"Not yet tested on drilled holes: {context['validation_reason']}.")
    return _surface_sheet(
        context,
        "Evidence against the other models",
        cells,
        scale,
        place=label,
        scale_title="log10 support ratio against the others",
        scale_notes=[
            f"support ratio of the evidence within {context['window']:g} m of each cell under "
            f"{label} against the licence's other models together (each by its prior): above "
            "1 (red) the window's evidence is likelier under this model, below 1 (blue) under "
            "the others. 2 on the scale is a ratio of 100, -2 one of 1/100.",
            f"Cells observed: {int(seen.sum()):,} of {seen.size:,}; ratio above 1 in "
            f"{int((cells[seen] > 0).sum()):,}, above 10 in {int((cells[seen] > 1).sum()):,}.",
        ],
        notes=notes,
    )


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
    # weights are equal.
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
    # rounds to it (half-way counts round up): two neighbouring counts meet half-way between
    # their cells' centres.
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


def _deposit_priors(compiled) -> tuple[float, float, bool]:
    """The licence's prior of barren ground, that of its deposit models together, and whether
    it gives every deposit model the same prior."""

    priors = compiled.model.priors
    deposits = [float(priors[key]) for key in compiled.model.keys if key != compiled.barren]
    same = len(set(deposits)) == 1
    return float(priors[compiled.barren]), float(sum(deposits)), same


def _weak(log10_factors) -> np.ndarray:
    """Whether each support ratio, given by its log10 as the maps hold it, lies below every band
    of evidence (``deposit_bands.below_bands``); a cell without a value is not."""

    with np.errstate(over="ignore"):
        return below_bands(np.power(10.0, log10_factors))


def _strong_alone(values, compiled) -> np.ndarray:
    """The cells where at least one deposit model on its own stands at or above the weak band
    against barren ground, whatever the deposit models together do."""

    deposits = [index for index, model in enumerate(values.models) if model != compiled.barren]
    if not deposits:
        return np.zeros(values.leading_deposit.shape, bool)
    alone = values.against_barren[deposits]
    return (np.isfinite(alone) & ~_weak(alone)).any(axis=0)


def _weak_words() -> str:
    """What the weak band is, as the sheets say it."""

    return (
        "not worth more than a bare mention in the categories Kass and Raftery (1995) give for a "
        "Bayes factor, a convention here since this ratio is not one, by which the 3-D view "
        "glows its bodies"
    )


def _deposits_sheet(context):
    """The deposit models together against barren ground: log10 of their support ratio."""

    values, compiled = context["values"], context["compiled"]
    cells = values.deposits_against_barren
    seen = ~np.isnan(cells)
    weak = _weak(cells)
    barren, deposits, _same = _deposit_priors(compiled)
    label = compiled.model.hypotheses[compiled.barren]["label"]
    return _surface_sheet(
        context,
        "Evidence for the deposit models together against barren ground",
        cells,
        _factor_scale(cells),
        scale_title="log10 weighted support ratio against barren ground",
        scale_notes=[
            f"support ratio of the evidence within {context['window']:g} m of each cell under the "
            "licence's deposit models together, each weighted by its prior, against barren "
            f"ground ({label}): above 1 (red) the window's evidence is likelier under the "
            "deposit models, below 1 (blue) under barren ground. 2 on the scale is a ratio of "
            "100, -2 one of 1/100.",
            f"Cells observed: {int(seen.sum()):,} of {seen.size:,}; ratio above 1 in "
            f"{int((cells[seen] > 0).sum()):,}, {factor_text(WEAK_BELOW)} or more in "
            f"{int((seen & ~weak).sum()):,}, above 10 in {int((cells[seen] > 1).sum()):,}.",
        ],
        notes=[
            "A support ratio, not the odds under the priors: the licence's prior odds of the "
            f"deposit models against barren ground ({deposits:.2f} to {barren:.2f}) are left "
            "out, so the map reads on the scale of each model's own map; the odds under the "
            f"priors are the ratio times {deposits / barren:.2f}. It is barren ground's ratio "
            "against the other models turned over.",
            "It says how much better the deposit models explain the window's evidence than "
            "barren ground does, by the catalogue's drafted likelihoods; it is not the "
            "probability of a deposit, and a geophysical or geochemical response is not "
            "mineralisation.",
            between_centres_note(context["cell"]),
        ],
    )


def _leading_deposit_sheet(context):
    """The deposit model ranked first with barren ground left out, faint where the evidence for
    the deposit models together against barren ground is weak."""

    from matplotlib.patches import Patch

    values, compiled = context["values"], context["compiled"]
    labels = compiled.model.hypotheses
    deposits = [index for index, model in enumerate(values.models) if model != compiled.barren]
    colours = {
        place: color_ramps.deposit_colour(values.models[index])
        for place, index in enumerate(deposits)
    }
    page = _page(context, "The deposit model ranked first, barren ground left out")
    grid = context["grid"]
    layers = [grid.spread(values.weights[index]) for index in deposits]
    layers.append(grid.spread(values.deposits_against_barren))

    def classes(weak: bool):
        # Each square takes the deposit model whose interpolated relative weight is the largest,
        # as the summary map ranks every model, and is drawn in this pass only where the
        # interpolated support ratio of the deposit models together is (or is not) weak.
        def chosen(drawn):
            weights = drawn[:-1]
            first = np.argmax(np.where(np.isfinite(weights), weights, -np.inf), axis=0)
            return np.where(_weak(drawn[-1]) == weak, first, -1)

        return chosen

    drawn: set[int] = set()
    for weak, alpha in ((False, MAP_OPACITY), (True, WEAK_OPACITY)):
        _image, found = map_sheets.draw_classes(
            page.axes, layers, _extent(context), colours, classify=classes(weak),
            frame=page.frame, alpha=alpha,
        )  # fmt: skip
        drawn.update(found)
    key = [
        Patch(facecolor=colours[place], alpha=MAP_OPACITY,
              label=labels[values.models[deposits[place]]]["label"])
        for place in sorted(drawn)
    ]  # fmt: skip
    if drawn:
        key.append(
            Patch(facecolor=WEAK_SWATCH, alpha=WEAK_OPACITY,
                  label=f"Faint: the deposit models together below {factor_text(WEAK_BELOW)} "
                  "against barren ground")
        )  # fmt: skip
    seen = values.leading_deposit >= 0
    weak = _weak(values.deposits_against_barren) & seen
    alone = weak & _strong_alone(values, compiled)
    counts = "; ".join(
        f"{labels[values.models[index]]['label']} {int(ranked.sum()):,}"
        f" ({int((ranked & weak).sum()):,} faint)"
        for index in deposits
        if (ranked := values.leading_deposit == index).any()
    )
    sheet_package.side_column(
        page,
        key=[*key, *_hole_handles(context)],
        notes=[
            "Each point is in the colour of the deposit model with the largest relative weight "
            "under the licence's priors there, barren ground left out. It names the relatively "
            "most plausible deposit model, not that the ground is mineralised: read it with the "
            "map of the deposit models together against barren ground and the coverage.",
            "Drawn faint where the support ratio of the deposit models together against barren "
            f"ground is below {factor_text(WEAK_BELOW)} ({_weak_words()}): there the evidence "
            "barely favours, or does not favour, the deposit models taken together, each "
            "weighted by its prior, over barren ground. One deposit model alone may still stand "
            f"{factor_text(WEAK_BELOW)} or more times above barren ground in a faint cell (its "
            "own map shows it), so faint does not say every deposit model is weak there. Faint: "
            f"{int(weak.sum()):,} of {int(seen.sum()):,} cells, {int(alone.sum()):,} of them "
            f"with a deposit model {factor_text(WEAK_BELOW)} or more times above barren ground "
            "on its own.",
            f"Cells where each model ranks first: {counts}." if counts else "",
            between_centres_note(context["cell"]),
        ],
    )
    return page.figure


def _separation_sheet(context):
    """How far the leading deposit model stands above the second: log10 of their weights'
    ratio."""

    values, compiled = context["values"], context["compiled"]
    cells = values.leading_over_second
    seen = ~np.isnan(cells)
    weak = _weak(cells) & seen
    single = int(((values.leading_deposit >= 0) & (values.second_deposit < 0)).sum())
    _barren, _deposits, same = _deposit_priors(compiled)
    priors = (
        "The licence gives its deposit models one prior, so the ratio is the support ratio "
        "between the two, the evidence's alone."
        if same
        else "The licence's priors differ among its deposit models, so the ratio is the support "
        "ratio between the two times the ratio of their priors."
    )
    return _surface_sheet(
        context,
        "How far the leading deposit model stands above the second",
        cells,
        _separation_scale(cells),
        scale_title="log10 weight of the first over the second",
        scale_notes=[
            "Relative weight of the deposit model ranked first at each cell, barren ground left "
            "out, over that of the second, under the licence's priors: 0 where the two weigh "
            "the same, 1 where the first weighs 10 times the second; 2, a factor of 100, and "
            "more are drawn alike.",
            f"Cells with a second deposit model: {int(seen.sum()):,} of {seen.size:,}; the "
            f"first less than {factor_text(WEAK_BELOW)} times the second in "
            f"{int(weak.sum()):,} ({_weak_words()}), 10 times or more in "
            f"{int((cells[seen] >= 1).sum()):,}. A cell where the evidence leaves one deposit "
            f"model alone has no second and is left blank: {single:,}.",
        ],
        notes=[
            "A small value says the evidence does not separate the two: the map of the deposit "
            "model ranked first then names the first with little more support than the second.",
            priors,
            ""
            if seen.any()
            else "No cell holds a second deposit model the evidence leaves possible, so the map "
            "is empty.",
            between_centres_note(context["cell"]),
        ],
    )


def _methods(context) -> list[str]:
    from mining_pipeline.core.interpretation.evidence_contract import ACQUISITION

    compiled = context["compiled"]
    electrical = (
        "they come from one survey's readings or the IP reads the resistivity split"
        if ACQUISITION in compiled.dependence
        else "the IP reads the resistivity split"
    )
    return [
        "Each cell of the grid is scored as the centre of a disc of the window radius, read by "
        "the deposit-hypotheses operation's rules for a detail area: the magnetic models' high "
        "ground and low ground beside it and the IP fits' chargeable ground against each run's "
        "ground outside "
        "the window, the resistivity shells, the soils against their fences, the rock chips at "
        "their own percentiles, the map units and intrusion bands, and the mineral systems "
        "against their run's share.",
        "Each level is scored by the catalogue's likelihood rows "
        f"({compiled.catalogue.version}) and weighed by the evidence contract the area ranking "
        "scores by: the members of a dependency group (the suites read from the same samples, "
        f"the systems from the same pixels, the IP and resistivity where {electrical}) share "
        "one weight, and each observation's likelihood is raised to "
        "its share times its support and its reliability; the groups are treated as "
        "independent given the model. A model's map is its support ratio against the others "
        "together (each by its prior) and against barren ground, with its relative weight "
        "under the licence's priors.",
        *_deposit_methods(context),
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
        "sheets draw each map as an image interpolated bilinearly between the cell centres, its "
        "weights taken over the centres that hold a value, never into a cell nothing observes; "
        "the model ranked first is the model whose interpolated relative weight is the largest, "
        "the deposit model ranked first likewise among the deposit models, faint where the "
        "interpolated support ratio of the deposit models together against barren ground is below "
        f"{factor_text(WEAK_BELOW)}, "
        "and the coverage the interpolated count of families rounded. Nothing is contoured. The "
        "rasters keep the cells, the values every number is read from.",
    ]


def _deposit_methods(context) -> list[str]:
    """What the three maps that read the deposit models apart from barren ground are, and which
    of the catalogue's models the run scored."""

    compiled, values = context["compiled"], context["values"]
    labels = compiled.model.hypotheses
    barren, deposits, same = _deposit_priors(compiled)
    scored = [labels[model]["label"] for model in values.models if model != compiled.barren]
    others = "; ".join(context["not_scored"][key] for key in context["not_scored"])
    return [
        "The deposit models together against barren ground: log10 of the support ratio of the "
        "window's evidence under the licence's deposit models, each weighted by its share of "
        "their priors, against barren ground, which is barren ground's support ratio against the "
        "other models turned over. It is a support ratio rather than the odds under the priors "
        "(the deposit models' relative weights over barren ground's), so the prior odds "
        f"({deposits:.2f} to {barren:.2f}) do not enter it and it reads on the scale of each "
        "model's own map; the odds under the priors are the ratio times those prior odds.",
        "The deposit model ranked first, barren ground left out: the deposit model of the "
        "largest relative weight under the licence's priors, ties to the model listed first. It "
        "names the relatively most plausible deposit model, never that a cell is mineralised, "
        "and is read with the map of the deposit models together against barren ground and the "
        "coverage. It is drawn faint where that ratio is below "
        f"{factor_text(WEAK_BELOW)} ({_weak_words()}).",
        "How far the leading deposit model stands above the second: log10 of its relative "
        "weight over the second's, 0 where they weigh the same; a small value says the evidence "
        "does not separate them. "
        + (
            "The licence gives its deposit models one prior, so it is the support ratio between "
            "the two."
            if same
            else "The licence's priors differ among its deposit models, so it is the support "
            "ratio between the two times the ratio of their priors."
        ),
        f"Deposit models scored for this licence: {'; '.join(scored)}; and barren ground, "
        f"{labels[compiled.barren]['label']}. "
        + (
            f"Deposit-model catalogue version {compiled.catalogue.version}, models not scored "
            f"for this licence: {others}."
            if others
            else "The licence scores every model of the catalogue."
        ),
    ]


def _reach_lines(
    reach: Sequence[Mapping[str, Any]],
    populations: Sequence[Mapping[str, Any]] = (),
    *,
    window: float | None = None,
) -> list[str]:
    """Each surface population's radius, for the sheets, the population named as its run's
    records name it (``populations``, the run's record of what it read;
    ``geochemistry_sheets.reader_name``), not by its key. Given the map's ``window`` radius,
    only the populations read beyond it are listed, and the others said to keep it: the coverage
    sheet's short form, the Methods listing every population."""

    from mining_pipeline.products.geochemistry_sheets import reader_name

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
    # The maps that read the deposit models apart from barren ground come last, so every column
    # written before them keeps its place.
    frame["deposit_models_against_barren"] = values.deposits_against_barren
    for column, ranked in (("leading_deposit_model", values.leading_deposit),
                           ("second_deposit_model", values.second_deposit)):  # fmt: skip
        frame[column] = [values.models[index] if index >= 0 else None for index in ranked]
    frame["leading_over_second"] = values.leading_over_second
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

    from mining_pipeline.core.drilling.trajectories import trace_points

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


def _deposit_facts(values, compiled, records: Mapping[str, Any]) -> dict[str, Any]:
    """What the summary records of the maps that read the deposit models apart from barren
    ground: their rasters, the weak band's bound and basis, and the cells each counts."""

    together = values.deposits_against_barren
    seen = ~np.isnan(together)
    weak = _weak(together) & seen
    close = _weak(values.leading_over_second)
    ranked = values.leading_deposit >= 0
    seconded = values.second_deposit >= 0
    return {
        **records,
        "definitions": {
            "deposit_models_against_barren": (
                "log10 support ratio of the deposit models together, each weighted by its share "
                "of their priors, against barren ground; barren ground's support ratio against the "
                "others turned over; the prior odds are left out"
            ),
            "leading_deposit_model": (
                "the deposit model of the largest relative weight under the licence's priors, "
                "barren ground left out, ties to the model listed first; not a statement that "
                "the cell is mineralised"
            ),
            "leading_over_second": (
                "log10 of the leading deposit model's relative weight over the second's; empty "
                "where fewer than two deposit models are left, since one alone has nothing to "
                "stand above"
            ),
            "faint": (
                "a cell where the deposit models together, each weighted by its share of their "
                "priors, stand less than weak_below times above barren ground; one deposit model "
                "alone may still stand weak_below or more times above it there"
            ),
        },
        "weak_below": WEAK_BELOW,
        "weak_basis": (
            "Kass and Raftery (1995, section 3.2): a Bayes factor below 3 is not worth more than "
            "a bare mention; the lowest band of deposit_bands.EVIDENCE_BANDS, by which the 3-D "
            "view glows its bodies, used as a convention on the weighted support ratio, which "
            "is not a Bayes factor"
        ),
        "cells_observed": int(seen.sum()),
        "cells_above_1": int((together[seen] > 0).sum()),
        "cells_weak": int(weak.sum()),
        "cells_ranked_first": {
            model: int((values.leading_deposit == index).sum())
            for index, model in enumerate(values.models)
            if model != compiled.barren
        },
        "cells_faint": int((weak & ranked).sum()),
        "cells_faint_with_a_model_strong_alone": int(
            (weak & ranked & _strong_alone(values, compiled)).sum()
        ),
        "cells_with_second": int(seconded.sum()),
        "cells_single_deposit": int((ranked & ~seconded).sum()),
        # The cells where the leading deposit model's weight is less than ``weak_below`` times
        # the second's.
        "cells_separation_weak": int(close.sum()),
    }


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
    deposit_rasters, deposit_records = _deposit_rasters(folder, grid, values, compiled)
    # Listed in the project after the model ranked first, ahead of the models' own maps.
    project_rasters[1:1] = deposit_rasters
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
        # The catalogue's models the run did not score, read from the catalogue it was bound to.
        "not_scored": {
            key: model.label for key, model in compiled.catalogue.models.items()
            if key not in values.models
        },
    }  # fmt: skip
    deposit_models = [model for model in values.models if model != compiled.barren]
    sheets = [
        sheet_package.Sheet("Summary", lambda: _summary_sheet(context)),
        sheet_package.Sheet("Coverage", lambda: _coverage_sheet(context)),
        sheet_package.Sheet("Deposit_Models_Against_Barren", lambda: _deposits_sheet(context)),
        sheet_package.Sheet("Leading_Deposit_Model", lambda: _leading_deposit_sheet(context)),
        sheet_package.Sheet("Leading_Over_Second", lambda: _separation_sheet(context)),
        *(
            sheet_package.Sheet(f"Model_{model}", lambda model=model: _model_sheet(context, model))
            for model in deposit_models
        ),
        sheet_package.Sheet("Drilled_Test", lambda: drilled_test_sheet(context)),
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
        "deposit_models_together": _deposit_facts(values, compiled, deposit_records),
        "models_not_scored": [
            {"model": key, "label": label, "status": "not scored for this licence"}
            for key, label in context["not_scored"].items()
        ],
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
    # The run's own record; its raster paths are relative to the output folder, because the run
    # is written to staging and moved.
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
