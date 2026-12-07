"""The magnetics package: A4 sheets of a finished 2-D magnetics run, one PNG per sheet and one PDF
of them all.

The sheets draw what a sealed ``magnetics.process`` run wrote, with the shared colour standard as
it is now rather than as it was when the run drew its own sheets: a summary of the survey from
the run's records; the survey coverage and the reading density; every grid of the licence-wide
field; and, for each declared detail area, the grids of the survey block covering most of it,
with the run's anomaly picks and Euler solutions there, closing with its Table 1
(``products.table1``) and the Methods and Sources sheets every package ends with. Grids are
coloured and laid out by ``products.magnetic_grids``, the renderer of the run's own sheets. Beside the sheets lie the package's standard outputs
(``products.magnetics_package_layers``): every vector the sheets draw in a GeoPackage, every grid
as its sheet draws it, the tables behind the sheets, a QGIS project of them, the sources list and
the index. Nothing here computes a scientific quantity: the stretches, counts and medians
describe what is drawn.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.values import as_float
from mining_pipeline.core.magnetics import acquisition
from mining_pipeline.core.magnetics import euler as euler_module
from mining_pipeline.core.magnetics.interpretation import grid_product
from mining_pipeline.core.spatial.vector_io import read_layer_in
from mining_pipeline.products import (
    between_centres,
    color_ramps,
    geology_map,
    magnetic_grids,
    magnetic_maps,
    map_sheets,
    package_outputs,
    sheet_labels,
    sheet_package,
    sheet_tables,
    table1,
)
from mining_pipeline.products import magnetics_package_layers as layers
from mining_pipeline.products.magnetics_package_layers import AREA_COLOUR, LINE_COLOUR
from mining_pipeline.products.magnetics_run import MagneticRun, read_run

__all__ = [
    "DEFAULT_DETAIL_QUANTITIES",
    "FOLDER",
    "DetailArea",
    "MagneticRun",
    "PackageSpec",
    "read_run",
    "write_package",
]

FOLDER = "package"
#: The grids a detail area is drawn with when its specification names none.
DEFAULT_DETAIL_QUANTITIES = (
    "residual_tmi",
    "reduced_to_pole",
    "first_vertical_derivative",
    "tilt_derivative",
    "analytic_signal",
    "horizontal_gradient",
)
#: Marker of each Euler structural index on the detail areas' Euler sheets.
EULER_MARKERS = {0.0: "D", 1.0: "o", 2.0: "s", 3.0: "^"}
#: Readings are counted in cells of this size on the coverage sheet: one hectare.
DENSITY_CELL_M = 100.0
#: Where the coverage sheet's two maps and a detail area's Euler map lie on the page.
_COVERAGE_MAPS = ((0.05, 0.2, 0.42, 0.68), (0.53, 0.2, 0.42, 0.68))
_EULER_MAP = (0.05, 0.11, 0.58, 0.76)
_SCOPE_LABELS = {"airborne": "Airborne block", "ground": "Walking block"}


DetailArea = sheet_package.AreaOutline


class PackageSpec(BaseModel):
    """The native specification of ``magnetics.package``. Every setting is presentation.

    ``quantities`` are the licence-wide sheets (every grid of the field when not given) and
    ``detail_quantities`` the sheets of each detail area (:data:`DEFAULT_DETAIL_QUANTITIES`, those
    the run made, when not given); a quantity named here that the run did not make is refused.
    ``detail_margin_m`` is the ground drawn around each detail area. ``archive_root`` is the root
    the package's Sources give archive paths from, and ``provenance`` the governance folders that
    say where on Drive each file came from (as ``sheet_package.PresentationSpec`` has them).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    boundary: str = Field(min_length=1)
    terrain: str | None = None
    detail_areas: tuple[DetailArea, ...] = ()
    geology: tuple[geology_map.GeologyMap, ...] = ()
    quantities: tuple[str, ...] | None = None
    detail_quantities: tuple[str, ...] | None = None
    detail_margin_m: float = Field(default=300.0, ge=0.0)
    archive_root: str | None = None
    provenance: tuple[sheet_package.ProvenanceRegister, ...] = ()

    @model_validator(mode="after")
    def _maps_name_declared_areas(self) -> Self:
        geology_map.check_areas(self.geology, [area.name for area in self.detail_areas])
        return self


# ---- the package ---------------------------------------------------------------------------------
@dataclass
class _Detail:
    """A detail area and the block whose grid draws it."""

    name: str
    geometry: Any
    #: The area with the specification's margin: the picks and Euler solutions its sheets and
    #: tables list. Its maps show this frame widened to their shape (:attr:`view`).
    frame: tuple[float, float, float, float]
    scope: str | None = None
    block_id: str | None = None
    block: Any = None
    share: float = 0.0
    quantities: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        return f"{_SCOPE_LABELS[self.scope]} {self.block_id}" if self.scope else ""

    @property
    def view(self) -> tuple[float, float, float, float]:
        """What its grid sheets' maps show: its frame widened to their shape."""

        return magnetic_grids.map_frame(self.frame)


@dataclass
class _Context:
    run: MagneticRun
    spec: PackageSpec
    boundary: list
    frame: tuple[float, float, float, float]
    #: Which grids draw the licence: the merged field when the run made one.
    licence_scope: str
    quantities: tuple[str, ...]
    details: list[_Detail]
    terrain: Path | None
    created: str
    #: The package folder, where each grid sheet writes the grid it draws.
    folder: Path
    shade: sheet_package.FrameShade = field(init=False)
    solutions: dict[tuple[float, ...], Any] = field(default_factory=dict)
    records: list[dict[str, Any]] = field(default_factory=list)
    grids: list[layers.Grid] = field(default_factory=list)
    #: Each Euler sheet's area, the solutions it draws and their depth colour scale.
    euler: list[tuple[_Detail, Any, color_ramps.ColorScale]] = field(default_factory=list)
    #: The contours each grid sheet draws, as GeoPackage tables.
    contours: list[package_outputs.Layer] = field(default_factory=list)
    geology: tuple = ()
    #: The satellite background under the maps (``satellite_background.Background``), if any.
    background: Any = None

    def __post_init__(self) -> None:
        self.shade = sheet_package.FrameShade(self.terrain, self.epsg, self.background)

    @property
    def project(self) -> str:
        return self.spec.project

    @property
    def epsg(self) -> int:
        return self.spec.epsg


def write_package(
    run_folder: Path,
    output: Path,
    spec: PackageSpec,
    *,
    boundary,
    details: Sequence[tuple[str, Any]] = (),
    terrain: Path | None = None,
    provenance: tuple[Sequence[Any], Sequence[Any]] = ((), ()),
    geology: Sequence[Any] = (),
    background=None,
) -> dict[str, Any]:
    """Draw the run in ``run_folder`` into ``output/package`` with the package's standard outputs.

    ``boundary`` is the licence as a GeoDataFrame and ``details`` the named areas to draw closer
    (name, geometry), both in ``spec.epsg``. ``provenance`` is the package's lineage, its run
    records and source files (``package_layers.package_lineage``). ``geology`` (geological maps)
    are drawn as contacts over the grids, on the sheets and in the QGIS project, whose
    ``Geology`` group lies above every group holding a grid. ``background``, a
    ``satellite_background.Background``, lies faded under the maps and at the bottom of the QGIS
    project. Returns the package's facts, also written beside it.
    """

    run = read_run(Path(run_folder), spec.epsg)
    scope = next((name for name in ("merged", "airborne", "ground") if name in run.grids), None)
    if scope is None:
        raise ValueError(f"{run.folder} holds no magnetic grid")
    available = sorted(run.grids[scope], key=magnetic_grids.order_key)
    quantities = _requested(spec.quantities, available, f"the {scope} field")
    west, south, east, north = boundary.total_bounds
    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    context = _Context(
        run=run,
        spec=spec,
        boundary=[geometry for geometry in boundary.geometry if geometry is not None],
        frame=sheet_package.padded((west, east, south, north), 0.03),
        licence_scope=scope,
        quantities=quantities,
        details=[_detail(run, spec, name, geometry) for name, geometry in details],
        terrain=terrain,
        created=datetime.now(UTC).strftime("%Y-%m-%d"),
        folder=folder,
        geology=tuple(geology),
        background=background,
    )
    makers: list[tuple[str, Callable[[], Any]]] = [
        ("Summary", lambda: _summary_sheet(context)),
        ("Coverage", lambda: _coverage_sheet(context)),
    ]
    # A grid sheet writes the grid it draws as a raster named after the sheet.
    makers += [
        (f"Licence_{name}", lambda n=name, s=f"Licence_{name}": _field_sheet(context, n, s))
        for name in quantities
    ]
    for detail in context.details:
        if detail.scope is None:
            continue
        area = sheet_package.safe_name(detail.name, "Area")
        makers += [
            (
                f"{area}_{name}",
                lambda d=detail, n=name, s=f"{area}_{name}": _detail_sheet(context, d, n, s),
            )
            for name in detail.quantities
        ]
        # The run solves Euler depths on the flown blocks' grids only; a walking block's picks
        # are drawn on its grid sheets and listed on the summary.
        if len(_euler_in(context, detail.frame)):
            makers.append((f"{area}_Euler", lambda d=detail: _euler_sheet(context, d)))

    stem = sheet_package.safe_name(spec.project, "Area")
    package_stem = f"{stem}_Magnetics_Package"
    pdf_path = folder / f"{package_stem}.pdf"
    lineage_runs, lineage_files = provenance
    sources_name = f"{package_stem}_Sources.csv"
    rows = table1.magnetics(context, files=lineage_files, sources_name=sources_name)
    makers += [
        (sheet.name, sheet.draw)
        for sheet in package_outputs.provenance_sheets(
            spec.project,
            statements=_methods(context),
            runs=lineage_runs,
            files=lineage_files,
            epsg=spec.epsg,
            terrain=terrain,
            sources_name=sources_name,
            background=background,
        )
    ]

    def fresh(make: Callable[[], Any]) -> Callable[[], Any]:
        """A sheet records what it drew into the context; each starts from an empty record."""

        def draw():
            context.records.clear()
            return make()

        return draw

    pages = sheet_package.write_sheets(
        [sheet_package.Sheet(name, fresh(make)) for name, make in makers],
        folder,
        pdf_path,
        file_name=sheet_package.numbered(stem),
        title=f"{spec.project}: magnetics",
        footer=lambda file: (
            f"Run {context.run.run_id} | EPSG:{context.epsg} | generated {context.created} | {file}"
        ),
        describe=lambda sheet: _page_record(context),
    )
    facts = _facts(context, pdf_path.name, pages)
    if background is not None:
        facts["background"] = background.record()
    facts_path = folder / f"{package_stem}_Facts.json"
    atomic_bytes(
        facts_path,
        (json.dumps(facts, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8"),
    )
    table1.write(folder, package_stem, rows)
    _write_outputs(context, package_stem, lineage_files)
    package_outputs.write_index(folder, package_stem, project=spec.project, package="magnetics")
    return facts


def _methods(c: _Context) -> tuple[str, ...]:
    """What the package draws and how, for its Methods sheet."""

    relief = (
        f" Grids are drawn at {100 * magnetic_grids.RELIEF_GRID_ALPHA:.0f} % opacity over the "
        "hillshade of the terrain, lit from 315 degrees at 45 degrees."
        if c.terrain is not None
        else ""
    )
    return (
        "The sheets draw one sealed magnetics.process run: its grids, survey lines, block "
        "coverage, anomaly picks and Euler solutions, each value as the run wrote it.",
        "Licence sheets: each grid of the merged field (the airborne, else the walking, field of "
        "a run without one) on the colour standard's palette for its quantity, over the stretch "
        "its colour bar states; the cells the run marked as interpolated beyond its stated "
        "distance from a reading are drawn blank, as on the run's own sheets." + relief,
        "Drawn between cell centres: a magnetic grid "
        "is an interpolated continuous surface, so every sheet draws it interpolated "
        "bilinearly between its cell centres and contours it there by marching squares, never "
        "into a blank cell: every interval of the 1, 2, 2.5, 5 series (times a power of ten) "
        "that spans the colour stretch in at most "
        f"{between_centres.display_standard().continuous_grids.most_intervals} intervals, every "
        f"{between_centres.display_standard().continuous_grids.index_every}th an index contour "
        "drawn heavier and labelled, and beyond the stretch only index contours; a signed grid's "
        "below zero dashed. The vertical derivatives and the tilt derivative are contoured at "
        "zero alone, near the edges of sources magnetised along the field (Miller and Singh "
        "1994; Blakely 1995), and the horizontal derivative, the analytic signal, the horizontal "
        "tilt angle and the theta map, never below zero and marking edges by their highs, not "
        "at all. Each sheet states how it is contoured. A display only: the rasters keep the "
        "cells.",
        "Detail areas: each area is drawn from the survey block whose coverage holds the largest "
        "share of it, with that block's cells in the frame, the anomaly picks in the frame and, "
        "on a flown block, the Euler solutions coloured by depth below ground.",
        "Coverage: each block's coverage and survey lines, beside the readings per hectare in "
        f"{DENSITY_CELL_M:.0f} m cells, summed from the run's 10 m reading-count grids.",
        "GeoPackage: every vector the sheets draw, in the style the sheets draw it, each grid "
        "sheet's contours among them (<sheet>_contours). Rasters: every grid as its sheet draws "
        "it, cell for cell. Tables: the survey blocks, the detail areas, the "
        "anomaly picks inside them and the Euler depths near each pick. The QGIS project draws "
        "each grid on the colour scale of its sheet.",
        *filter(None, [acquisition.not_read_statement(c.run.manifest.get("sources") or ())]),
        *geology_map.statement(c.geology, drawn=geology_map.CONTACTS),
    )


def _write_outputs(c: _Context, stem: str, files) -> None:
    """The GeoPackage, tables, sources list and QGIS project beside the
    sheets (``magnetics_package_layers``); the grids were written as their sheets were drawn."""

    import geopandas as gpd

    areas = _areas(c)
    drawn: dict[Any, list[str]] = {}
    for detail in c.details:
        if detail.scope is not None:
            for index in _picks_in(c, detail.frame).index:
                drawn.setdefault(index, []).append(detail.name)
    picks = _empty() if c.run.picks is None else c.run.picks[c.run.picks.index.isin(list(drawn))]
    picks = picks.assign(detail_area=["; ".join(drawn[index]) for index in picks.index])
    near = [
        euler_module.depths_near_picks(solutions, _picks_in(c, detail.frame)).assign(
            detail_area=detail.name
        )
        for detail, solutions, _ in c.euler
    ]
    vectors = (
        layers.layers(
            epsg=c.epsg,
            boundary=c.boundary,
            areas=gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                areas, geometry=[detail.geometry for detail in c.details], crs=f"EPSG:{c.epsg}"
            ),
            coverage=c.run.coverage,
            lines=c.run.lines,
            picks=picks,
            euler=[(detail.name, solutions, scale) for detail, solutions, scale in c.euler],
        )
        + package_outputs.geology_layers(c.geology, fill=False)
        + c.contours
    )
    tables = [
        package_outputs.Table("survey_blocks", _blocks(c)),
        package_outputs.Table("detail_areas", areas),
        package_outputs.Table("anomaly_picks_in_areas", _area_picks(c)),
        package_outputs.Table(
            "euler_depths_near_picks",
            pd.concat(near, ignore_index=True) if near else pd.DataFrame(),
        ),
    ]
    title = f"{c.project}: magnetics"
    west, east, south, north = c.frame
    package_outputs.write_outputs(
        c.folder, stem, title=title, epsg=c.epsg, layers=vectors, tables=tables, files=files,
        rasters=layers.rasters(c.grids),
        groups=[layers.OUTLINES, layers.PICKS, *([geology_map.GROUP] if c.geology else []),
                layers.COVERAGE, *(detail.name for detail in c.details), layers.LICENCE],
        extent=(west, south, east, north), background=c.background,
    )  # fmt: skip


def _requested(names, available: Sequence[str], where: str) -> tuple[str, ...]:
    if names is None:
        return tuple(available)
    missing = [name for name in names if name not in available]
    if missing:
        raise ValueError(f"the run made no {', '.join(missing)} grid for {where}")
    return tuple(names)


def _detail(run: MagneticRun, spec: PackageSpec, name: str, geometry) -> _Detail:
    """The detail area with the block covering the largest share of it."""

    west, south, east, north = geometry.bounds
    margin = spec.detail_margin_m
    detail = _Detail(
        name=name,
        geometry=geometry,
        frame=(west - margin, east + margin, south - margin, north + margin),
    )
    best = (0.0, None, None, None)
    for scope in ("ground", "airborne"):
        frame = run.coverage.get(scope)
        if frame is None or scope not in run.grids:
            continue
        for block_id, part in frame.groupby("block_id", sort=True):
            block = part.geometry.union_all()
            share = float(block.intersection(geometry).area / geometry.area)
            if share > best[0]:
                best = (share, scope, str(block_id), block)
    share, scope, block_id, block = best
    if scope is None:
        return detail
    available = sorted(run.grids[scope], key=magnetic_grids.order_key)
    quantities = (
        _requested(spec.detail_quantities, available, f"{name} ({block_id})")
        if spec.detail_quantities is not None
        else tuple(name for name in DEFAULT_DETAIL_QUANTITIES if name in available)
    )
    detail.scope, detail.block_id, detail.block, detail.share = scope, block_id, block, share
    detail.quantities = quantities
    return detail


# ---- grid sheets ---------------------------------------------------------------------------------
def _field_sheet(c: _Context, name: str, sheet: str):
    import rasterio

    scope = c.licence_scope
    path = c.run.grids[scope][name]
    with rasterio.open(path) as dataset:
        values = dataset.read(1, masked=True).filled(np.nan).astype(float)
        transform, tags, crs = dataset.transform, dataset.tags(), dataset.crs
    blank = (
        magnetic_maps.inferred_cells(c.run.inferred_mask, values.shape, transform)
        if scope == "merged"
        else None
    )
    if blank is not None:
        values[blank] = np.nan
    extent = _extent(transform, values.shape)
    colour_scale = magnetic_grids.scale(name, values)
    product = grid_product(name)
    label = (
        _merged_label(c.run)
        if scope == "merged"
        else f"{_SCOPE_LABELS[scope].removesuffix(' block')} survey"
    )
    notes = [
        _prediction_note(tags, "merged_" if scope == "merged" else "", None),
        magnetic_maps.inferred_note(tags) if blank is not None else "",
        *_rtp_note(c.run, scope, name),
        _relief_note(c),
    ]
    frame = magnetic_grids.map_frame(c.frame)
    figure, axes = magnetic_grids.draw_sheet(
        values=values,
        extent=extent,
        product=product,
        colour_scale=colour_scale,
        boundary=c.boundary,
        outline=_union(c.run.coverage.values()),
        outline_label="Survey coverage",
        header=f"{c.project} | {label}",
        footer="",
        status_note=_status(c),
        epsg=c.epsg,
        notes=[note for note in notes if note],
        frame=frame,
        relief=c.shade(frame),
        legend=_area_handles(c),
    )
    _draw_areas(axes, c.details, labels=True)
    geology_map.draw_sheet_maps(axes, c.geology, frame, fill=False)
    raster = _keep_grid(
        c, sheet, name, path, values, (transform, crs, tags), colour_scale, layers.LICENCE,
        visible=name == c.quantities[0],
    )  # fmt: skip
    c.records.append(
        _grid_record(scope, None, name, path, colour_scale, values, transform) | {"raster": raster}
    )
    return figure


def _detail_sheet(c: _Context, detail: _Detail, name: str, sheet: str):
    scope = str(detail.scope)
    path = c.run.grids[scope][name]
    view = detail.view
    values, transform, tags, crs = _block_values(path, detail.block, view)
    extent = _extent(transform, values.shape)
    colour_scale = magnetic_grids.scale(name, values)
    picks = _picks_in(c, view)
    notes = [
        f"{detail.label} covers {_percent(detail.share)} of {detail.name}; cells outside the "
        "block are not drawn.",
        _prediction_note(tags, "", detail.block_id),
        *_rtp_note(c.run, scope, name),
        _relief_note(c),
    ]
    figure, axes = magnetic_grids.draw_sheet(
        values=values,
        extent=extent,
        product=grid_product(name),
        colour_scale=colour_scale,
        boundary=c.boundary,
        outline=detail.block,
        outline_label=f"{detail.block_id} coverage",
        header=f"{c.project} | {detail.name} | {detail.label}",
        footer="",
        status_note=_status(c),
        epsg=c.epsg,
        notes=[note for note in notes if note],
        frame=view,
        relief=c.shade(view),
        legend=[_area_handle(detail.name), *_pick_handles(picks)],
        marks=lambda axes: _mark_picks(axes, picks),
    )
    _draw_areas(axes, [detail], labels=False)
    _name_picks(axes, picks)
    geology_map.draw_sheet_maps(axes, c.geology, view, area=detail.name, fill=False)
    raster = _keep_grid(
        c, sheet, name, path, values, (transform, crs, tags), colour_scale, detail.name
    )
    c.records.append(
        _grid_record(scope, detail, name, path, colour_scale, values, transform)
        | {"raster": raster}
    )
    return figure


def _keep_grid(c: _Context, sheet: str, name: str, path: Path, values, where, colour_scale,
               group: str, *, visible: bool = False) -> str:  # fmt: skip
    """Write the cells a sheet draws of grid ``name`` (the run's ``path``) as the package's
    raster named after the sheet; ``where`` is their transform, CRS and the run grid's tags.
    Returns the raster's path in the package."""

    transform, crs, tags = where
    product = grid_product(name)
    found = magnetic_grids.grid_contours(
        values, _extent(transform, values.shape), colour_scale, product=name
    )
    table = layers.contour_layer(
        sheet, found, crs, unit=product.unit, title=f"{product.title}: contours", group=group
    )
    if table is not None:
        c.contours.append(table)
    grid = layers.write_grid(
        c.folder, sheet, values, transform, crs, scale=colour_scale,
        title=f"{product.title} ({product.unit})", group=group, unit=product.unit,
        tags={**tags, "source_grid": path.name, "source_run_id": c.run.run_id,
              "package_sheet": sheet},
        visible=visible,
    )  # fmt: skip
    c.grids.append(grid)
    return grid.file


def _extent(transform, shape) -> tuple[float, float, float, float]:
    """The (left, right, bottom, top) of ``shape`` cells on a north-up ``transform``."""

    return (
        transform.c,
        transform.c + transform.a * shape[1],
        transform.f + transform.e * shape[0],
        transform.f,
    )


def _block_values(path: Path, block, frame):
    """The block's cells of grid ``path`` inside ``frame``, top row first, the cells outside the
    block blank, with their transform, the grid's tags and its CRS. The block overlaps the frame,
    because it covers part of the detail area the frame is drawn around."""

    import rasterio
    from rasterio.features import geometry_mask
    from rasterio.windows import Window

    with rasterio.open(path) as dataset:
        rows, columns = zip(
            dataset.index(frame[0], frame[3]), dataset.index(frame[1], frame[2]), strict=True
        )
        top, bottom = max(0, min(rows)), min(dataset.height, max(rows) + 1)
        left, right = max(0, min(columns)), min(dataset.width, max(columns) + 1)
        window = Window.from_slices((top, bottom), (left, right))
        values = dataset.read(1, window=window, masked=True).filled(np.nan).astype(float)
        transform, tags, crs = dataset.window_transform(window), dataset.tags(), dataset.crs
    inside = geometry_mask([block], out_shape=values.shape, transform=transform, invert=True)
    values[~inside] = np.nan
    return values, transform, tags, crs


# ---- summary and coverage ------------------------------------------------------------------------
def _summary_sheet(c: _Context):
    figure = map_sheets.new_sheet()
    _titles(figure, c, f"Magnetic survey, corrections and grids of run {c.run.run_id}")
    figure.text(0.04, 0.87, "Survey and processing", fontsize=10, fontweight="bold", va="top")
    map_sheets.wrapped(figure, _summary_notes(c), x=0.04, y=0.84, width=84, bottom=0.07, size=7.4)
    x, y = 0.48, 0.87
    tables = [
        (
            "Survey blocks",
            _block_rows(c),
            (0.065, 0.04, 0.032, 0.056, 0.044, 0.06, 0.063, 0.055, 0.065),
        ),
        ("Detail areas", _area_rows(c), (0.08, 0.13, 0.07, 0.05, 0.1)),
        (
            "Anomaly picks in the detail areas",
            _pick_rows(c),
            (0.08, 0.06, 0.04, 0.06, 0.06, 0.07, 0.06),
        ),
    ]
    for title, rows, widths in tables:
        if len(rows) < 2:
            continue
        figure.text(x, y, title, fontsize=10, fontweight="bold", va="top")
        y = sheet_tables.table(figure, rows, x=x, y=y - 0.03, widths=widths, size=6.8) - 0.035
    palettes: dict[str, list[str]] = {}
    for name in c.quantities:
        palette = color_ramps.PALETTE_NAMES[magnetic_grids.style(name).ramp]
        palettes.setdefault(palette, []).append(grid_product(name).title.lower())
    figure.text(x, y, "Colours", fontsize=10, fontweight="bold", va="top")
    map_sheets.wrapped(
        figure,
        [
            f"Shared scientific colour standard {color_ramps.STYLE_VERSION}.",
            *(f"{palette}: {', '.join(titles)}." for palette, titles in palettes.items()),
            "Every sheet states its stretch beside its colour bar.",
        ],
        x=x, y=y - 0.03, width=92, bottom=0.07, size=7.0,
    )  # fmt: skip
    return figure


def _summary_notes(c: _Context) -> list[str]:
    m, g, run = c.run.metrics, c.run.ground_metrics, c.run
    notes = []
    airborne = run.lines.get("airborne")
    if airborne is not None:
        roles = airborne["line_role"].value_counts() if "line_role" in airborne else {}
        blocks = run.coverage.get("airborne")
        notes.append(
            f"UAV survey: {len(airborne):,} flight lines ({int(roles.get('production', 0)):,} "
            f"production and {int(roles.get('tie', 0)):,} tie lines) in "
            f"{0 if blocks is None else len(blocks)} blocks, "
            f"{_int(m.get('observations_10hz'))} readings at 10 Hz, flown a median "
            f"{_number(m.get('median_agl_m'), 0)} m above ground."
        )
    ground = run.lines.get("ground")
    if ground is not None:
        notes.append(
            f"Walking survey: {len(ground):,} lines in {ground['block_id'].nunique()} blocks, "
            f"{_int(m.get('ground_observations') or g.get('retained_line_observations'))} "
            f"readings, the sensor {_number(_setting(c, 'ground_sensor_height_m'), 1)} m above "
            "ground."
        )
    if m.get("base_corrected_observations") is not None:
        total = (m.get("base_corrected_observations") or 0) + (
            m.get("base_uncorrected_observations") or 0
        )
        notes.append(
            f"Diurnal correction: {_int(m.get('base_corrected_observations'))} of {_int(total)} "
            f"UAV readings ({_percent(m.get('base_coverage_fraction'))}) lie within a base-station "
            f"record of {_int(m.get('base_source_count'))}; walking readings "
            f"{_percent(g.get('base_coverage_fraction'))}. The IGRF-14 field is removed at every "
            "reading."
        )
    if m.get("crossover_count") is not None:
        levelling = (m.get("crossover_count") or 0) - (m.get("crossover_qa_only_count") or 0)
        notes.append(
            f"Tie-line levelling: {_int(m.get('crossover_count'))} crossovers, {_int(levelling)} "
            f"of them within the {_number(_setting(c, 'crossover_height_tolerance_m'), 0)} m "
            "height tolerance used for levelling; RMS crossover misfit "
            f"{_number(m.get('crossover_rmse_before_nt'), 1)} nT before and "
            f"{_number(m.get('crossover_rmse_after_nt'), 1)} nT after levelling. "
            f"{_count_list(m.get('level_microlevelled_lines'))} lines that no tie crosses are "
            "microlevelled."
        )
    if m.get("lolo_lines") is not None:
        notes.append(
            f"Leave-one-line-out check: {_int(m.get('lolo_lines'))} UAV lines each left out of "
            f"the grid and compared with it, RMS difference {_number(m.get('lolo_rmse_nt'), 1)} nT "
            f"(bias {_number(m.get('lolo_bias_nt'), 2, signed=True)} nT)"
            + (
                f"; {_int(g.get('grid_lolo_lines'))} walking lines, "
                f"{_number(g.get('grid_lolo_rmse_nt'), 1)} nT."
                if g.get("grid_lolo_lines") is not None
                else "."
            )
            + table1.line_out_skill_text(m.get("lolo_skill"), "UAV")
            + table1.line_out_skill_text(g.get("grid_lolo_skill"), "walking")
        )
    if m.get("sensor_noise_p95_nt") is not None:
        notes.append(
            f"Sensor noise: {_number(m.get('sensor_noise_p95_nt'), 2)} nT at the 95th percentile "
            "of the lines."
        )
    heights = _setting(c, "upward_continuations_m") or []
    notes.append(
        f"Grids: {_number(m.get('grid_spacing_m'), 0)} m cells from equivalent sources predicted "
        "on a terrain-draped surface; reduced to the pole at the IGRF-14 inclination of "
        f"{_number(m.get('rtp_inclination_deg'), 1)} degrees"
        + (
            f"; upward continuations to {', '.join(f'{h:g}' for h in heights)} m."
            if heights
            else "."
        )
    )
    if m.get("merged_area_ha") is not None:
        notes.append(
            f"Merged field: {_number(m.get('merged_area_ha'), 0)} ha from "
            f"{_int(m.get('merged_bins_airborne'))} UAV and {_int(m.get('merged_bins_ground'))} "
            f"walking cells of readings; {_number(m.get('merged_inferred_marked_area_ha'), 0)} ha "
            f"lie more than {_number(m.get('merged_inferred_beyond_m'), 0)} m from a reading and "
            "are left blank on its sheets."
        )
    if m.get("euler_solutions") is not None:
        indices = [
            f"N={index} ({euler_module.STRUCTURAL_INDEX_MEANING.get(float(index), '')}): "
            f"{_int(m.get(f'euler_si{index}_solutions'))}, median "
            f"{_number(m.get(f'euler_si{index}_median_depth_m'), 0)} m below ground"
            for index in (0, 1, 2, 3)
            if m.get(f"euler_si{index}_solutions") is not None
        ]
        notes.append(
            f"Euler deconvolution: {_int(m.get('euler_solutions'))} solutions; "
            + "; ".join(indices)
            + "."
        )
    if m.get("anomaly_picks") is not None:
        notes.append(
            f"Anomaly picks: {_int(m.get('anomaly_picks'))}, {_int(m.get('anomaly_picks_high'))} "
            "of them high; a pick marks the centre of a magnetic anomaly on the grids."
        )
    notes.append(
        f"This package draws the run's own grids and layers again with the colour standard "
        f"{color_ramps.STYLE_VERSION}; every value drawn is the run's"
        + (
            f", over the hillshade of {c.terrain.name} (light from 315 degrees at 45 degrees)."
            if c.terrain is not None
            else "."
        )
        + " The package facts name the GeoTIFF each sheet draws."
    )
    return notes


def _blocks(c: _Context) -> pd.DataFrame:
    """The survey blocks table: each block's survey, lines, spacing and area, and where ties
    levelled it, its crossovers, their RMS misfit before and after and the lines tied."""

    levels = {row.get("block_id"): row for row in _json_list(c.run.metrics.get("level_blocks"))}
    rows = []
    for scope in ("airborne", "ground"):
        frame = c.run.coverage.get(scope)
        if frame is None:
            continue
        for row in frame.sort_values("block_id").to_dict("records"):
            level = levels.get(row["block_id"], {})
            tied = bool(level.get("crossovers"))
            rows.append(
                {
                    "block_id": str(row["block_id"]),
                    "survey": layers.SURVEYS[scope],
                    "line_count": row.get("line_count"),
                    "line_spacing_m": row.get("line_spacing_m"),
                    "area_ha": row["geometry"].area / 1e4,
                    "crossovers": level.get("crossovers") if tied else None,
                    "rms_before_nt": level.get("rms_before_nt") if tied else None,
                    "rms_after_nt": level.get("rms_after_nt") if tied else None,
                    "tied_lines": level.get("tied_lines", 0) if tied else None,
                    "lines": level.get("lines", 0) if tied else None,
                }
            )
    return pd.DataFrame(rows)


def _block_rows(c: _Context) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = [
        ("Block", "Survey", "Lines", "Spacing m", "Area ha", "Crossovers", "RMS before nT",
         "RMS after nT", "Lines tied"),
    ]  # fmt: skip
    for row in _blocks(c).to_dict("records"):
        tied = pd.notna(row["crossovers"])
        rows.append(
            (
                row["block_id"],
                row["survey"],
                _int(row["line_count"]),
                _number(row["line_spacing_m"], 0),
                _number(row["area_ha"], 0),
                _int(row["crossovers"]) if tied else "",
                _number(row["rms_before_nt"], 2) if tied else "",
                _number(row["rms_after_nt"], 2) if tied else "",
                f"{_int(row['tied_lines'])} of {_int(row['lines'])}" if tied else "",
            )
        )
    return rows


def _areas(c: _Context) -> pd.DataFrame:
    """The detail areas table: the block that draws each area, the share of it covered, and the
    anomaly picks and Euler solutions inside it."""

    rows = []
    for detail in c.details:
        reached = detail.scope is not None
        rows.append(
            {
                "area": detail.name,
                "survey": layers.SURVEYS.get(str(detail.scope), ""),
                "block_id": detail.block_id or "",
                "area_covered": detail.share if reached else None,
                "anomaly_picks": len(_inside(_picks_in(c, detail.frame), detail.geometry))
                if reached
                else None,
                "euler_solutions": len(_inside(_euler_in(c, detail.frame), detail.geometry))
                if reached
                else None,
            }
        )
    return pd.DataFrame(
        rows,
        columns=["area", "survey", "block_id", "area_covered", "anomaly_picks", "euler_solutions"],
    )


def _area_rows(c: _Context) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = [
        ("Area", "Grid drawn", "Area covered", "Picks", "Euler solutions")
    ]
    for detail, row in zip(c.details, _areas(c).to_dict("records"), strict=True):
        if detail.scope is None:
            rows.append((detail.name, "no survey block reaches it", "", "", ""))
            continue
        rows.append(
            (
                detail.name,
                detail.label,
                _percent(row["area_covered"]),
                _int(row["anomaly_picks"]),
                _int(row["euler_solutions"]),
            )
        )
    return rows


def _coverage_sheet(c: _Context):
    from affine import Affine
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    figure = map_sheets.new_sheet()
    _titles(figure, c, "Survey coverage and reading density")
    frame = sheet_package.to_panel(c.frame, _COVERAGE_MAPS[0])
    left = _map(figure, c, _COVERAGE_MAPS[0], frame)
    blocks = [
        (scope, str(block_id), part.geometry.union_all())
        for scope, frame in c.run.coverage.items()
        for block_id, part in frame.groupby("block_id", sort=True)
    ]
    colours = color_ramps.categorical_colours(len(blocks))
    for (_scope, _block_id, geometry), colour in zip(blocks, colours, strict=True):
        _fill(left, geometry, colour, alpha=0.35, width=0.6)
    for lines in c.run.lines.values():
        for geometry in lines.geometry:
            map_sheets.draw_outline(left, geometry, colour=LINE_COLOUR, width=0.15)
    _draw_areas(left, c.details, labels=True)
    for scope, block_id, geometry in blocks:
        if scope == "airborne" and geometry.area > 1e5:
            _label(left, geometry.representative_point(), block_id, size=6.0)
    handles: list[Any] = [
        Patch(facecolor=colour, alpha=0.6, edgecolor=colour, label=block_id)
        for (_scope, block_id, _geometry), colour in zip(blocks, colours, strict=True)
    ]
    handles += [
        Line2D([], [], color=LINE_COLOUR, lw=0.6, label="Survey lines"),
        *_area_handles(c),
        Line2D([], [], color=map_sheets.BOUNDARY_COLOUR, lw=1.0, dashes=(5, 3), label="Licence"),
    ]
    figure.legend(
        handles=handles, loc="upper left", bbox_to_anchor=(0.04, 0.165), ncols=5, fontsize=6.5,
        frameon=False,
    )  # fmt: skip
    right = _map(figure, c, _COVERAGE_MAPS[1], frame)
    density, extent = _density(c)
    if density is not None:
        style = color_ramps.quantity_style("reading_count", unit="readings per hectare")
        colour_scale = color_ramps.resolve_scale(style, density)
        map_sheets.draw_cells(right, color_ramps.colourize(density, colour_scale), extent, zorder=1)
        # Low enough that its title clears the map's easting label above it, and its tick
        # labels the notes below.
        map_sheets.ramp_bar(
            figure, colour_scale, (0.56, 0.112, 0.36, 0.015),
            title="Readings per hectare (100 m cell), UAV and walking added", horizontal=True,
        )  # fmt: skip
        grid = layers.write_grid(
            c.folder, "Coverage_readings_per_hectare", density,
            Affine(DENSITY_CELL_M, 0.0, extent[0], 0.0, -DENSITY_CELL_M, extent[3]),
            f"EPSG:{c.epsg}", scale=colour_scale, title="Readings per hectare (100 m cell)",
            group=layers.COVERAGE, unit="readings per hectare",
            tags={"quantity": "Readings per hectare", "units": "readings per hectare",
                  "definition": "the run's 10 m reading-count grids summed in 100 m cells, UAV "
                  "and walking added", "source_run_id": c.run.run_id, "package_sheet": "Coverage"},
        )  # fmt: skip
        c.grids.append(grid)
        c.records.append(
            {"product": "reading_count", "scope": "survey", "color_scale": _scale(colour_scale),
             "raster": grid.file}
        )  # fmt: skip
    _draw_areas(right, c.details, labels=False)
    map_sheets.north_arrow(figure, x=0.965, y=0.78, height=0.06)
    notes = [
        "Left: each block's coverage is its lines widened by their blanking distance, the ground "
        "its grid fills. Right: the readings of the run's 10 m reading-count grids summed in "
        "100 m cells."
    ]
    map_sheets.wrapped(figure, notes, x=0.53, y=0.075, width=110, bottom=0.04, size=6.8)
    return figure


def _density(c: _Context):
    """Readings per 100 m cell over the licence frame: the run's own reading counts summed."""

    import rasterio
    from affine import Affine
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    if not c.run.reading_counts:
        return None, None
    left = np.floor(c.frame[0] / DENSITY_CELL_M) * DENSITY_CELL_M
    top = np.ceil(c.frame[3] / DENSITY_CELL_M) * DENSITY_CELL_M
    width = int(np.ceil((c.frame[1] - left) / DENSITY_CELL_M))
    height = int(np.ceil((top - c.frame[2]) / DENSITY_CELL_M))
    transform = Affine(DENSITY_CELL_M, 0.0, left, 0.0, -DENSITY_CELL_M, top)
    total = np.zeros((height, width))
    for path in c.run.reading_counts.values():
        target = np.zeros((height, width))
        with rasterio.open(path) as dataset:
            reproject(
                source=rasterio.band(dataset, 1),
                destination=target,
                dst_transform=transform,
                dst_crs=f"EPSG:{c.epsg}",
                src_nodata=0,
                dst_nodata=0,
                resampling=Resampling.sum,
            )
        total += target
    total[total <= 0] = np.nan
    extent = (left, left + width * DENSITY_CELL_M, top - height * DENSITY_CELL_M, top)
    return total, extent


# ---- picks and Euler solutions -------------------------------------------------------------------
def _picks_in(c: _Context, frame):
    picks = c.run.picks
    return _empty() if picks is None else picks.cx[frame[0] : frame[1], frame[2] : frame[3]]


def _euler_in(c: _Context, frame):
    if c.run.euler is None:
        return _empty()
    key = tuple(frame)
    if key not in c.solutions:
        c.solutions[key] = read_layer_in(
            c.run.euler,
            euler_module.SOLUTIONS_LAYER,
            c.epsg,
            bbox=(frame[0], frame[2], frame[1], frame[3]),
        )
    return c.solutions[key]


def _empty():
    import geopandas as gpd

    return gpd.GeoDataFrame(geometry=[])  # ty: ignore[no-matching-overload]


def _inside(frame, geometry):
    return frame if not len(frame) else frame[frame.within(geometry)]


def _euler_sheet(c: _Context, detail: _Detail):
    from matplotlib.lines import Line2D

    solutions = _euler_in(c, detail.frame)
    picks = _picks_in(c, detail.frame)
    frame = sheet_package.to_panel(detail.frame, _EULER_MAP)
    figure = map_sheets.new_sheet()
    title = "Euler solutions" + (" and anomaly picks" if len(picks) else "")
    _titles(figure, c, f"{detail.name}: {title}", sub=detail.label)
    axes = _map(figure, c, _EULER_MAP, frame)
    map_sheets.draw_outline(
        axes, map_sheets.exterior(detail.block), colour=magnetic_grids.COVERAGE_COLOUR, width=0.9
    )
    depths = solutions["depth_below_ground_m"].to_numpy(float)
    style = color_ramps.quantity_style("depth_below_ground", unit="m")
    colour_scale = color_ramps.resolve_scale(style, depths)
    colours = color_ramps.colourize(depths, colour_scale) / 255.0
    indices = solutions["structural_index"].to_numpy(float)
    handles: list[Any] = []
    for index in sorted(set(indices)):
        chosen = indices == index
        marker = EULER_MARKERS.get(index, "o")
        axes.scatter(
            solutions.geometry.x[chosen], solutions.geometry.y[chosen], s=4.0, c=colours[chosen],
            marker=marker, linewidths=0, zorder=3,
        )  # fmt: skip
        handles.append(
            Line2D(
                [], [], marker=marker, color="none", markerfacecolor="#555555",
                markeredgecolor="none", markersize=5,
                label=f"N={index:g}, {euler_module.STRUCTURAL_INDEX_MEANING.get(index, '')}",
            )
        )  # fmt: skip
    map_sheets.ramp_bar(
        figure, colour_scale, (0.67, 0.6, 0.022, 0.27), title="Euler depth below ground (m)"
    )
    c.records.append(
        {
            "product": "euler_depth_below_ground",
            "scope": detail.scope,
            "detail_area": detail.name,
            "block_id": detail.block_id,
            "color_scale": _scale(colour_scale),
        }
    )
    c.euler.append((detail, solutions, colour_scale))
    _draw_areas(axes, [detail], labels=False)
    _draw_picks(axes, picks)
    handles += [
        _area_handle(detail.name),
        Line2D([], [], color=magnetic_grids.COVERAGE_COLOUR, lw=0.9, label=f"{detail.block_id}"),
        *_pick_handles(picks),
    ]
    figure.legend(
        handles=handles, loc="upper left", bbox_to_anchor=(0.75, 0.875), fontsize=7,
        frameon=False,
    )  # fmt: skip
    map_sheets.north_arrow(figure, x=0.695, y=0.5, height=0.06)
    notes = _euler_notes(detail, _inside(solutions, detail.geometry))
    map_sheets.wrapped(figure, notes, x=0.67, y=0.44, width=70, bottom=0.29, size=6.8)
    _pick_table(figure, picks, solutions)
    return figure


def _euler_notes(detail: _Detail, inside) -> list[str]:
    notes = [
        "Euler deconvolution of the residual field in moving windows: each solution is a source "
        "point of the shape its structural index N stands for, coloured by its depth below ground "
        "and drawn as the run wrote it."
    ]
    if not len(inside):
        notes.append(f"No Euler solution lies within {detail.name}.")
        return notes
    for index, part in inside.groupby("structural_index", sort=True):
        depths = part["depth_below_ground_m"].to_numpy(float)
        point = euler_module.STRUCTURAL_INDEX_DEPTH_POINT.get(float(index), "source")
        notes.append(
            f"N={float(index):g} inside {detail.name}: {len(part):,} solutions, depth to the "
            f"{point} {np.nanpercentile(depths, 25):.0f}-{np.nanpercentile(depths, 75):.0f} m "
            f"below ground (median {np.nanmedian(depths):.0f} m)."
        )
    return notes


def _pick_table(figure, picks, solutions) -> None:
    if not len(picks):
        return
    near = euler_module.depths_near_picks(solutions, picks)
    depth = {}
    for row in near.to_dict("records") if len(near) else []:
        depth.setdefault(row["anomaly_id"], []).append(
            f"N={row['structural_index']:g} {row['depth_median_m']:.0f}"
        )
    rows: list[tuple[str, ...]] = [
        (
            "Pick",
            "Rank",
            "Strength",
            "Residual nT",
            "AS nT/m",
            "Euler depth (m), median within 200 m",
        )
    ]
    for row in picks.sort_values("rank").to_dict("records"):
        rows.append(
            (
                str(row.get("anomaly_id", "")),
                _int(row.get("rank")),
                str(row.get("strength", "")),
                _number(row.get("residual_tmi_nt"), 0),
                _number(row.get("analytic_signal_nt_m"), 2),
                ", ".join(depth.get(str(row.get("anomaly_id", "")), [])),
            )
        )
    figure.text(0.67, 0.27, "Anomaly picks in the frame", fontsize=8, fontweight="bold")
    room = _PICK_TOP - _PICK_FLOOR
    shown = sheet_tables.table_pages(rows, widths=_PICK_WIDTHS, size=_PICK_SIZE, room=room)[0]
    left = len(rows) - 1 - len(shown)
    if left:
        line = sheet_tables.table_line(_PICK_SIZE)
        shown = sheet_tables.table_pages(
            rows, widths=_PICK_WIDTHS, size=_PICK_SIZE, room=room - line
        )[0]
        left = len(rows) - 1 - len(shown)
    bottom = sheet_tables.table(
        figure, [rows[0], *shown], x=0.67, y=_PICK_TOP, widths=_PICK_WIDTHS, size=_PICK_SIZE
    )
    if left:
        figure.text(
            0.67, bottom, f"and {left} more, every pick in the package's {layers.PICKS} layer",
            fontsize=_PICK_SIZE, va="top",
        )  # fmt: skip


#: The frame's table of anomaly picks on the Euler sheet: its type, its columns' widths (the
#: depths column as wide as three structural indices' depths, 'N=1 64, N=2 107, N=3 120', and
#: the last ending at the sheet's right margin), its top and how far down the sheet it may
#: reach, clear of the footer that is set in 7 pt type at 0.025 of the sheet's height
#: (``map_sheets.footer``). The picks that do not fit are counted on a line under it.
_PICK_SIZE = 6.0
_PICK_WIDTHS = (0.034, 0.027, 0.044, 0.043, 0.03, 0.112)
_PICK_TOP = 0.255
_PICK_FLOOR = 0.035


#: The summary lists at most this many of the detail areas' anomaly picks.
_LISTED_PICKS = 12


def _area_picks(c: _Context) -> pd.DataFrame:
    """The anomaly picks inside the detail areas, each with its area, strongest rank first."""

    rows = [
        {"detail_area": detail.name, **row}
        for detail in c.details
        for row in pd.DataFrame(
            _inside(_picks_in(c, detail.frame), detail.geometry).drop(columns="geometry")
        ).to_dict("records")
    ]
    rows.sort(key=lambda row: as_float(row.get("rank")))
    return pd.DataFrame(rows).drop(columns=list(layers.RUN_ONLY), errors="ignore")


def _pick_rows(c: _Context) -> list[tuple[str, ...]]:
    """The anomaly picks inside the detail areas, strongest rank first."""

    rows = [(row["detail_area"], row) for row in _area_picks(c).to_dict("records")]
    table: list[tuple[str, ...]] = [
        ("Area", "Pick", "Rank", "Strength", "Polarity", "Residual nT", "AS nT/m")
    ]
    table += [
        (
            name,
            str(row.get("anomaly_id", "")),
            _int(row.get("rank")),
            str(row.get("strength", "")),
            str(row.get("polarity", "")),
            _number(row.get("residual_tmi_nt"), 0),
            _number(row.get("analytic_signal_nt_m"), 2),
        )
        for name, row in rows[:_LISTED_PICKS]
    ]
    if len(rows) > _LISTED_PICKS:
        table.append((f"and {len(rows) - _LISTED_PICKS} more", "", "", "", "", "", ""))
    return table if rows else []


def _draw_picks(axes, picks) -> None:
    """The anomaly picks on a map: each marked (:func:`_mark_picks`), then named beside its mark
    clear of the words and marks already there."""

    _mark_picks(axes, picks)
    _name_picks(axes, picks)


def _mark_picks(axes, picks) -> None:
    """Each pick's triangle, over the map's furniture so that a scale bar never hides one (it
    hid Zuun's AN-014), and each drawn as its own mark that the words written later keep clear
    of (``sheet_labels.KEPT_CLEAR``): a contour's value and a pick's name."""

    for row in picks.to_dict("records"):
        point = row["geometry"]
        marker = "v" if str(row.get("polarity", "")) == "negative" else "^"
        axes.plot(
            point.x, point.y, marker=marker, markersize=6, markerfacecolor="white",
            markeredgecolor="black", markeredgewidth=0.8, linestyle="none",
            zorder=map_sheets.FURNITURE_ZORDER + 0.5, gid=sheet_labels.KEPT_CLEAR,
        )  # fmt: skip


def _name_picks(axes, picks) -> None:
    (x0, x1), (y0, y1) = axes.get_xlim(), axes.get_ylim()
    named = [
        (str(row.get("anomaly_id", "")), row["geometry"].x, row["geometry"].y)
        for row in picks.to_dict("records")
        if x0 <= row["geometry"].x <= x1 and y0 <= row["geometry"].y <= y1
    ]
    if named:
        names, xs, ys = zip(*named, strict=True)
        sheet_labels.place_labels(axes, names, xs, ys, size=5.8, marker_pt=3.5)


def _pick_handles(picks) -> list:
    from matplotlib.lines import Line2D

    polarities = set(picks["polarity"].astype(str)) if len(picks) else set()
    return [
        Line2D(
            [], [], marker=marker, color="none", markerfacecolor="white", markeredgecolor="black",
            markersize=6, label=f"Anomaly pick, {polarity}",
        )
        for polarity, marker in (("positive", "^"), ("negative", "v"))
        if polarity in polarities
    ]  # fmt: skip


# ---- drawing -------------------------------------------------------------------------------------
def _titles(figure, c: _Context, title: str, *, sub: str = "") -> None:
    map_sheets.titles(figure, c.project, title + (f" | {sub}" if sub else ""))


def _status(c: _Context) -> str:
    return f"Colour standard {color_ramps.STYLE_VERSION}"


def _map(figure, c: _Context, rect, frame):
    axes = figure.add_axes(rect)
    axes.set_facecolor(map_sheets.BACKGROUND)
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="C")
    map_sheets.draw_relief(axes, c.shade(frame), frame, alpha=0.6)
    map_sheets.graticule(axes, frame, c.epsg, labelsize=6)
    map_sheets.scale_bar(axes, frame)
    for geometry in c.boundary:
        map_sheets.draw_outline(
            axes, map_sheets.exterior(geometry), colour=map_sheets.BOUNDARY_COLOUR, width=1.0,
            dashes=(5, 3),
        )  # fmt: skip
    return axes


def _draw_areas(axes, details: Sequence[_Detail], *, labels: bool) -> None:
    for detail in details:
        map_sheets.draw_outline(axes, detail.geometry, colour=AREA_COLOUR, width=1.5)
        if labels:
            west, _south, east, north = detail.geometry.bounds
            point = SimpleNamespace(x=(west + east) / 2.0, y=north)
            _label(axes, point, detail.name, size=7.5, colour=AREA_COLOUR, dy=0.012, bold=True)


def _area_handle(name: str):
    from matplotlib.lines import Line2D

    return Line2D([], [], color=AREA_COLOUR, lw=1.5, label=name)


def _area_handles(c: _Context) -> list:
    return [_area_handle("Detail areas (labelled)")] if c.details else []


def _label(axes, point, text: str, *, size: float, colour="black", dy=0.0, bold=False) -> None:
    import matplotlib.patheffects as effects

    x0, x1 = axes.get_xlim()
    y0, y1 = axes.get_ylim()
    if not (x0 <= point.x <= x1 and y0 <= point.y <= y1):
        return
    axes.text(
        point.x, point.y + dy * (y1 - y0), text, fontsize=size, color=colour, ha="center",
        va="bottom" if dy else "center", zorder=7, fontweight="bold" if bold else "normal",
        path_effects=[effects.withStroke(linewidth=2.0, foreground="white")],
    )  # fmt: skip


def _fill(axes, geometry, colour, *, alpha, width) -> None:
    from shapely.geometry import MultiPolygon, Polygon
    from shapely.plotting import patch_from_polygon

    if not isinstance(geometry, Polygon | MultiPolygon) or geometry.is_empty:
        return
    axes.add_patch(
        patch_from_polygon(
            geometry, facecolor=colour, edgecolor=colour, linewidth=width, alpha=alpha, zorder=1
        )
    )


# ---- notes and records ---------------------------------------------------------------------------
def _merged_label(run: MagneticRun) -> str:
    return (
        "Merged UAV and walking field"
        if run.metrics.get("merged_bins_ground")
        else "Merged field of all flown blocks"
    )


def _prediction_note(tags: dict[str, str], prefix: str, block: str | None) -> str:
    """Where the grid was predicted, from the raster's own tags."""

    surface = tags.get(f"{prefix}prediction_surface", "")
    clearance = tags.get(f"{prefix}prediction_clearance_m", "")
    if surface == "terrain-draped" and clearance:
        try:
            value = json.loads(clearance)
        except json.JSONDecodeError:
            return ""
        if isinstance(value, dict):
            value = value.get(block) if block else float(np.median(list(value.values())))
        if isinstance(value, int | float) and np.isfinite(value):
            return (
                f"Predicted on the terrain draped {value:,.0f} m above the smoothed DEM; the "
                "derivatives treat the draped grid as level."
            )
        return ""
    height = as_float(tags.get(f"{prefix}prediction_height_m"))
    return f"Predicted at a constant {height:,.0f} m elevation." if np.isfinite(height) else ""


def _rtp_note(run: MagneticRun, scope: str, name: str) -> tuple[str, ...]:
    if name not in {"reduced_to_pole", "pseudo_gravity"}:
        return ()
    inclination = {
        "merged": run.metrics.get("merged_rtp_inclination_deg"),
        "airborne": run.metrics.get("rtp_inclination_deg"),
        "ground": run.ground_metrics.get("grid_rtp_inclination_deg"),
    }[scope]
    if inclination is None:
        return ()
    return (f"Reduced to the pole at the IGRF-14 inclination of {float(inclination):.1f} degrees.",)


def _relief_note(c: _Context) -> str:
    if c.terrain is None:
        return ""
    return (
        f"The grid is drawn at {100 * magnetic_grids.RELIEF_GRID_ALPHA:.0f} % opacity over the "
        "terrain's hillshade."
    )


def _setting(c: _Context, key: str):
    return (c.run.manifest.get("settings") or {}).get(key)


def _grid_record(
    scope: str, detail: _Detail | None, name: str, path: Path, colour_scale, values, transform
):
    levels = magnetic_grids.contour_levels(name, values, colour_scale)
    record = {
        "product": name,
        "title": grid_product(name).title,
        "unit": grid_product(name).unit,
        "scope": scope,
        "grid": path.name,
        "color_scale": _scale(colour_scale),
        "contours": {
            "contouring": magnetic_grids.contouring(name),
            "interval": levels.interval,
            "outer_interval": levels.outer_interval,
            "levels": list(levels.levels),
        },
    }
    if detail is not None:
        record.update(detail_area=detail.name, block_id=detail.block_id)
    return record


def _scale(colour_scale) -> dict[str, Any]:
    record = colour_scale.as_dict()
    record.pop("palette_stops")
    return record


def _page_record(c: _Context) -> dict[str, Any]:
    if not c.records:
        return {}
    return c.records[0] if len(c.records) == 1 else {"layers": list(c.records)}


def _facts(c: _Context, pdf: str, pages: list[dict[str, Any]]) -> dict[str, Any]:
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    return {
        "format": "magnetics-package/1",
        "project": c.project,
        "epsg": c.epsg,
        "run_id": c.run.run_id,
        "run_folder": str(c.run.folder),
        "campaign_manifest": c.run.manifest_path.name,
        "campaign_manifest_sha256": sha256_file(c.run.manifest_path),
        "licence_scope": c.licence_scope,
        "quantities": list(c.quantities),
        "colour_scheme_version": color_ramps.STYLE_VERSION,
        "palette_version": color_ramps.PALETTE_VERSION,
        "detail_areas": [
            {
                "name": detail.name,
                "scope": detail.scope,
                "block_id": detail.block_id,
                "area_covered": detail.share,
                "frame": list(detail.frame),
                "quantities": list(detail.quantities),
            }
            for detail in c.details
        ],
        "pdf": pdf,
        "pdf_pages": len(pages),
        "pages": pages,
        "purpose": "presentation of a sealed magnetics run; its GeoTIFFs hold the values",
    }


def _union(frames):
    from shapely.ops import unary_union

    return unary_union([geometry for frame in frames for geometry in frame.geometry])


def _json_list(text) -> list[dict[str, Any]]:
    if not text:
        return []
    value = json.loads(text) if isinstance(text, str) else text
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _count_list(text) -> str:
    return f"{len([item for item in str(text or '').split(',') if item.strip()]):,}"


def _number(value, digits: int, *, signed: bool = False) -> str:
    number = as_float(value)
    if not np.isfinite(number):
        return map_sheets.MISSING
    return f"{number:+,.{digits}f}" if signed else f"{number:,.{digits}f}"


def _int(value) -> str:
    number = as_float(value)
    return f"{int(round(number)):,}" if np.isfinite(number) else map_sheets.MISSING


def _percent(value) -> str:
    number = as_float(value)
    return f"{100.0 * number:.1f} %" if np.isfinite(number) else map_sheets.MISSING
