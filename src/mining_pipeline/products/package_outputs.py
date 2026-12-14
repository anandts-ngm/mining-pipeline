"""What every package writes beside its sheets, the same way for every package.

A package's ``package/`` folder holds its report (``<stem>_<Package>.pdf``, one PNG per sheet),
and beside it:

- ``<stem>_<Package>.gpkg``: every vector the sheets draw, one table per kind, each carrying the
  style it is drawn with so it opens coloured in QGIS without a project;
- ``tables/<name>.csv``: the numbers behind the sheets' tables;
- ``rasters/<name>.tif``: every grid the sheets draw, where the package draws grids;
- ``<stem>_<Package>.qgz``: a QGIS project of the GeoPackage and rasters, grouped as the sheets
  are, styled on the shared colour standard as the sheets are, every path relative to it; where
  the package draws a satellite background, it is the project's lowest layer, in the group
  ``Background`` (``rasters/background_<scene>.tif``);
- ``<stem>_<Package>_Sources.csv``: every file behind the package, from the runs it draws back
  to the raw data (``core.datasets.package_lineage``), with its archive path, size, SHA-256 and
  the Drive file or folder it was pulled from;
- ``<stem>_<Package>_Facts.json``: the package's own values;
- ``<stem>_<Package>_Index.json``: every file above with its role, size and SHA-256, and every
  layer of the QGIS project as the project draws it (``qgis_project``), so another project can
  draw the same layers from the package's files without reading the package's project.

Every report ends with a Methods sheet (what the package and each run behind it did, the
coordinate system, the colour standard and the software) and Sources sheets (the runs and the
data folders, with where on Drive each was pulled from), drawn from the same records as the CSV.
"""

from __future__ import annotations

import csv
import hashlib
import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path, PurePosixPath
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.package_lineage import RunRecord, SourceFile
from mining_pipeline.products import color_ramps, map_sheets, sheet_package, sheet_tables

__all__ = [
    "AREA_LABEL_SCALE",
    "BACKGROUND",
    "DETAIL_LABEL_SCALE",
    "FOLDER",
    "MM_PER_POINT",
    "OUTLINES",
    "Layer",
    "Raster",
    "Table",
    "View",
    "opening_extent",
    "outline_layers",
    "project_layer",
    "provenance_sheets",
    "raster_style",
    "scale_qml",
    "style_record",
    "text_sheets",
    "write_index",
    "write_outputs",
    "write_project",
    "write_sources",
    "write_workbook",
]

FOLDER = "package"
#: The project group of the outlines a package draws its maps in: the licence, its areas, a
#: survey's coverage. A licence project draws the licence and areas once, for every package.
OUTLINES = "Outlines"
#: The project group of a package's satellite background (``satellite_background``), drawn
#: beneath every other layer. A licence project draws one background for every package.
BACKGROUND = "Background"
#: The scales (1:n) closer than which a project names its features: points and lines packed
#: tens of metres apart (samples, electrodes, walked survey lines), and areas a few hundred
#: metres across (geological units, candidate zones). Outlines, IP lines and other sparse
#: features are named at every scale.
DETAIL_LABEL_SCALE = 5_000
AREA_LABEL_SCALE = 50_000
#: The type size of the Sources sheet (its table and the notes under it), where the table
#: starts, the space it leaves above its notes, how low the notes may reach (clear of the
#: footer) and the characters a line of them holds.
SOURCE_SIZE, SOURCE_TOP, SOURCE_NOTES_GAP, SOURCE_BOTTOM, SOURCE_NOTES_WIDTH = (
    6.8, 0.86, 0.025, 0.05, 190,
)  # fmt: skip
SOURCE_HEADER = (
    "Run",
    "Workflow",
    "Finished",
    "Archive files",
    "MB",
    "Other files",
    "Archive folders read",
)


#: How deep below a licence's archive root the Sources sheet names the folders a run read (the
#: archive's sections, ``1. Geological Data Acquisition/5. Geophysics``, of which it shows the
#: last), and how many it names before counting the rest. The folders below a section are years,
#: contractors and batches, which the Sources CSV gives file by file.
SOURCE_FOLDER_DEPTH, SOURCE_FOLDERS_NAMED = 2, 3
#: Software named on the Methods sheet, as installed.
SOFTWARE = ("mining-pipeline", "numpy", "pandas", "geopandas", "matplotlib", "rasterio", "pyproj")


@dataclass(frozen=True)
class Layer:
    """One GeoPackage table: its name, its features (a GeoDataFrame in the package's CRS), the
    QML it opens with, and how the package's QGIS project lists it."""

    name: str
    frame: Any
    title: str
    group: str
    style: str | None = None
    visible: bool = True
    #: The field each feature is labelled with on the map, if any.
    label: str | None = None
    #: The scale denominator beyond which those labels are not drawn: dense features are named
    #: only once the map is close enough to read them.
    label_scale: int | None = None
    #: The QGIS map tip (an HTML template with ``[% field %]`` expressions), if any.
    tip: str | None = None


@dataclass(frozen=True)
class Raster:
    """One grid the package draws: its file relative to ``package/`` (``rasters/<name>.tif``),
    how the package's QGIS project lists it, and the ``qgis_project.RasterStyle`` it opens with,
    the colours its sheet draws it in. One file may be listed several times, each with a style
    of its own (classes drawn at different opacities, say)."""

    file: str
    title: str
    group: str
    style: Any
    visible: bool = False


@dataclass(frozen=True)
class View:
    """A further project layer drawing one GeoPackage table another way: one element of a sample
    table, say, each with its own colours."""

    table: str
    title: str
    group: str
    style: str
    visible: bool = False
    label: str | None = None
    label_scale: int | None = None


@dataclass(frozen=True)
class Table:
    """The numbers behind one of the sheets' tables."""

    name: str
    frame: Any


def scale_qml(
    column: str,
    scale: color_ramps.ColorScale,
    values,
    *,
    size_mm: float = 1.6,
    geometry: str = "point",
    label_precision: int | None = None,
) -> str:
    """A graduated style colouring ``column`` exactly as ``scale`` colours it on a sheet.

    The classes follow the scale's normalisation (equal steps of the logarithm on a logarithmic
    scale) and each takes the colour the sheet gives its midpoint, so a sample is the same colour
    in QGIS as on paper. The first and last classes reach the data's own extremes, so no value
    is left without a colour. ``geometry`` is ``"point"`` (markers ``size_mm`` across) or
    ``"line"`` (lines ``size_mm`` wide, for intervals along a hole, say). The class labels carry
    ``label_precision`` decimals, or by default as many as the scale's top needs.
    """

    from mining_pipeline.products.qgis_project import (
        graduated_qml,
        line_symbol,
        point_symbol,
        qgis_rgba,
    )

    if geometry not in ("point", "line"):
        raise ValueError(f"a graduated style is drawn on points or lines, not {geometry!r}")

    values = np.asarray(values, float)
    values = values[np.isfinite(values)]
    low, high = float(scale.minimum), float(scale.maximum)
    if scale.normalization == "log" and low > 0:
        edges = np.geomspace(low, high, 13)
        middles = np.sqrt(edges[:-1] * edges[1:])
    else:
        edges = np.linspace(low, high, 13)
        middles = (edges[:-1] + edges[1:]) / 2
    if values.size:
        edges[0] = min(edges[0], float(values.min()))
        edges[-1] = max(edges[-1], float(values.max()))
    colours = color_ramps.colourize(middles, scale)
    symbol = point_symbol if geometry == "point" else line_symbol
    symbols = [symbol(qgis_rgba(np.divide(colour[:3], 255)), size_mm) for colour in colours]
    if label_precision is None:
        label_precision = 0 if high >= 100 else 2 if high >= 1 else 4
    return graduated_qml(
        column, [float(edge) for edge in edges], symbols,
        geometry_type=0 if geometry == "point" else 1, label_precision=label_precision,
    )  # fmt: skip


#: The sheets size lines in points; QGIS sizes them in millimetres.
MM_PER_POINT = 25.4 / 72.0


def outline_layers(boundary, areas, *, epsg: int, label: str = "name") -> list[Layer]:
    """The licence boundary and the named areas as every package's QGIS project draws them, in
    its :data:`OUTLINES` group: as the map sheets draw them (``map_sheets.LICENCE_WIDTH``,
    ``map_sheets.AREA_WIDTH``), the licence dashed, each area named by its ``label`` field from
    :data:`AREA_LABEL_SCALE` closer. ``boundary`` holds the licence's geometries; ``areas`` is
    the areas' (name, geometry) pairs or a GeoDataFrame of them. A licence with no geometry or
    no areas gives no layer."""

    import geopandas as gpd

    from mining_pipeline.products.qgis_project import polygon_outline, qgis_rgba, single_symbol_qml

    crs = f"EPSG:{epsg}"

    def outline(colour: str, points: float, *, dash: bool = False) -> str:
        width = round(points * MM_PER_POINT, 3)
        return single_symbol_qml(polygon_outline(qgis_rgba(colour), width, dash=dash),
                                 geometry_type=2)  # fmt: skip

    found = []
    licence = [geometry for geometry in boundary if geometry is not None]
    if licence:
        found.append(
            Layer("licence", gpd.GeoDataFrame(geometry=licence, crs=crs),  # ty: ignore[no-matching-overload]
                  map_sheets.LICENCE_KEY, OUTLINES,
                  outline(map_sheets.BOUNDARY_COLOUR, map_sheets.LICENCE_WIDTH, dash=True))
        )  # fmt: skip
    if not isinstance(areas, gpd.GeoDataFrame):
        areas = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {label: [name for name, _ in areas]}, geometry=[geometry for _, geometry in areas],
            crs=crs,
        )  # fmt: skip
    if len(areas):
        found.append(
            Layer("detail_areas", areas, map_sheets.AREAS_KEY, OUTLINES,
                  outline(map_sheets.AREA_COLOUR, map_sheets.AREA_WIDTH), label=label,
                  label_scale=AREA_LABEL_SCALE)
        )  # fmt: skip
    return found


def geology_layers(layers, *, fill: bool = True) -> list[Layer]:
    """Each declared geological map (``geology_map.GeologyLayer``) as a GeoPackage layer of the
    package (``geology_<n>``) in the group ``geology_map.GROUP``, with its unit as the map tip,
    and a filled map's overlay (``geology_<n>_overlay``) hatched above it. None without a
    declared map, so the package is unchanged.

    With ``fill`` each map is styled as the sheets fill it under the data, each polygon recording
    its map and the colour it is filled with (``geology_map.drawn_units``); the group must then
    lie beneath the layers drawn over it. Without it each map is styled as its units' contacts,
    for a group drawn above grids: a fill beneath a grid would be hidden by it, and one above a
    grid would tint the grid's colours away from its colour bar."""

    from mining_pipeline.products import geology_map

    found = []
    for number, layer in enumerate(layers, start=1):
        # An overlay is listed before its map, so the project draws it above the units.
        if fill and layer.overlay is not None:
            found.append(
                Layer(
                    name=f"{geology_map.layer_name(number)}_overlay",
                    frame=layer.overlay.zones,
                    title=f"{layer.overlay.title}: {layer.title}",
                    group=geology_map.GROUP,
                    style=geology_map.overlay_style(layer.overlay),
                    tip=f'<b>[% "{geology_map.CLASS}" %]</b> ({layer.overlay.title})',
                )
            )
        found.append(
            Layer(
                name=geology_map.layer_name(number),
                frame=geology_map.drawn_units(layer) if fill else layer.units,
                title=f"{'Geology' if fill else 'Geological contacts'}: {layer.title}",
                group=geology_map.GROUP,
                style=geology_map.style(layer, fill=fill),
                tip=f'<b>[% "{geology_map.UNIT}" %]</b> ({layer.title})',
            )
        )
    return found


# ---- sheets ----------------------------------------------------------------------------------
def provenance_sheets(
    project: str,
    *,
    statements: Sequence[str],
    runs: Sequence[RunRecord],
    files: Sequence[SourceFile],
    epsg: int,
    terrain: Path | None,
    sources_name: str,
    background=None,
) -> list[sheet_package.Sheet]:
    """The Methods sheets and the Sources sheets that close every report, each continuing on
    further sheets where it needs them.

    ``statements`` say what the package itself does; ``runs`` and ``files`` are its lineage;
    ``sources_name`` is the CSV listing every file, named on the sheets. ``background``, the
    package's satellite background (``satellite_background.Background``), is described with the
    presentation.
    """

    notes = _methods_notes(statements, runs, epsg, terrain, background)
    sheets = text_sheets(project, "Methods", "Methods", notes)
    widths, pages = _source_pages(runs, files, sources_name)
    for index, rows in enumerate(pages, start=1):
        sheets.append(
            sheet_package.Sheet(
                "Sources" if index == 1 else f"Sources_{index}",
                lambda r=rows, i=index: _sources_sheet(
                    project, r, widths, sources_name, i, len(pages)
                ),
            )
        )
    return sheets


#: How the Methods sheet sets its notes: their size and wrap, and how far down the sheet they run.
METHODS_SIZE, METHODS_WIDTH, METHODS_TOP, METHODS_FLOOR = 7.4, 190, 0.86, 0.06
#: The smallest size ``map_sheets.wrapped`` sets notes at, as a share of their own.
METHODS_SMALLEST = 0.78


def text_sheets(project: str, title: str, name: str, notes: list[str]) -> list[sheet_package.Sheet]:
    """``notes`` on sheets of text titled ``title``, set as the Methods sheet sets its notes and
    continued on as many sheets as they need (:func:`_methods_pages`): the first named ``name``,
    the next ``<name>_2`` and on. A note starting with two spaces is set under the one before it."""

    return [
        sheet_package.Sheet(
            name if index == 1 else f"{name}_{index}",
            lambda part=part: _methods_sheet(project, part, title),
        )
        for index, part in enumerate(_methods_pages(notes), start=1)
    ]


def _methods_sheet(project, notes, title: str = "Methods"):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, project, title)
    map_sheets.wrapped(
        figure, notes, x=0.05, y=METHODS_TOP, width=METHODS_WIDTH, bottom=METHODS_FLOOR,
        size=METHODS_SIZE,
    )  # fmt: skip
    return figure


def _methods_height(notes: Sequence[str], scale: float) -> float:
    """The height ``map_sheets.wrapped`` gives ``notes`` on the Methods sheet at ``scale``,
    wrapped as it wraps them (``map_sheets.wrap_note``), so a sheet never takes a note that
    ``wrapped`` would then leave off."""

    step = METHODS_SIZE * scale * 1.45 / (map_sheets.SHEET_SIZE_IN[1] * 72)
    width = round(METHODS_WIDTH / scale)
    lines = sum(len(map_sheets.wrap_note(str(note), width)) for note in notes)
    return step * (lines + 0.5 * len(notes)) - step * 0.5


def _methods_pages(notes: list[str]) -> list[list[str]]:
    """The Methods notes on as many sheets as they need. Notes that fit on one sheet at the
    smallest size ``map_sheets.wrapped`` shrinks to stay on one; a longer lineage (a package
    drawing a run that read many others) continues at full size on further sheets, so no run of
    it is cut off the report. A last sheet whose notes also fit on the one before at the smallest
    size is folded into it, so no sheet holds a line or two alone."""

    room = METHODS_TOP - METHODS_FLOOR
    if _methods_height(notes, METHODS_SMALLEST) <= room:
        return [notes]
    pages: list[list[str]] = [[]]
    for note in notes:
        if pages[-1] and _methods_height([*pages[-1], note], 1.0) > room:
            pages.append([])
        pages[-1].append(note)
    if len(pages) > 1 and _methods_height([*pages[-2], *pages[-1]], METHODS_SMALLEST) <= room:
        last = pages.pop()
        pages[-1].extend(last)
    return pages


def _methods_notes(statements, runs, epsg, terrain, background=None) -> list[str]:
    from pyproj import CRS

    notes = ["This package"] + [f"  {statement}" for statement in statements]
    notes.append("Runs drawn and the runs behind them")
    for run in runs:
        line = f"  {run.workflow} run {run.run_id}, finished {run.finished_at[:10]}"
        if run.qualification:
            line += f": {run.qualification}"
        notes.append(line + ("" if line.endswith(".") else "."))
    software = ", ".join(f"{name} {_version(name)}" for name in SOFTWARE)
    crs = CRS.from_epsg(epsg)
    notes += [
        "Presentation",
        f"  Coordinates: {crs.name} (EPSG:{epsg}), metres. Elevations in metres"
        + (f" from {Path(terrain).name}." if terrain else "."),
        f"  Colours: the shared colour standard {color_ramps.STYLE_VERSION}; each quantity keeps "
        "its palette on every sheet, layer and map.",
        *([f"  {background.statement}"] if background is not None else []),
        f"  Drawn with {software}, on {datetime.now(UTC).strftime('%Y-%m-%d')}.",
    ]
    return notes


def _version(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "(not installed)"


#: How each input a run bound is named on a Sources sheet.
INPUT_WORDS = {
    "native_source": "data",
    "native_source component": "data",
    "native_spec": "run settings",
    "invocation": "run invocation",
    "package": "read by the package",
}


def _input_words(role: str) -> str:
    return ", ".join(
        dict.fromkeys(
            INPUT_WORDS.get(part.strip(), part.strip().replace("_", " "))
            for part in role.split(",")
        )
    )


def _shown(path: str) -> str:
    """A file outside the archive, written so that no folder of the machine that ran it
    appears: inside a checkout of the repository (the one running, another, one of its
    worktrees, or the checkout of another machine, named ``mining-pipeline``) from the
    checkout's root as ``mining-pipeline/``; elsewhere (the work folders, a home folder) by its
    name alone, which with its SHA-256 identifies it. A work folder's path is of no use to a
    reader, who cannot open it, and names the machines the pipeline runs on."""

    resolved = Path(path).resolve()
    for parent in resolved.parents:
        if (parent / "src" / "mining_pipeline").is_dir() and (parent / "pyproject.toml").is_file():
            return f"mining-pipeline/{resolved.relative_to(parent).as_posix()}"
    parts = resolved.parts
    if "mining-pipeline" in parts[:-1]:
        index = len(parts) - 1 - parts[::-1].index("mining-pipeline")
        return "/".join(parts[index:])
    return resolved.name


def _archive_folder(archive_path: str) -> str:
    """The section folder of the archive a file lies in: the deepest of the folders
    ``SOURCE_FOLDER_DEPTH`` levels below the licence's archive root that holds it."""

    parts = PurePosixPath(archive_path).parent.parts
    return parts[min(len(parts), SOURCE_FOLDER_DEPTH + 1) - 1] if parts else ""


def _source_pages(
    runs: Sequence[RunRecord], files: Sequence[SourceFile], sources_name: str
) -> tuple[tuple[float, ...], list[list[tuple]]]:
    """The Sources table's column widths and its rows, one for each run behind a package, as
    many to a sheet as its height holds.

    A run's row counts the files it was the first to read: those in the archive (the raw data
    and reference layers), with their size and the archive folders they lie in, and the other
    files (configuration, settings and run invocations). The Sources CSV lists every file. Each
    row is measured as the sheet sets it (``sheet_tables.table_pages``), so a sheet takes rows
    until the next would reach into the notes under the table (:func:`_source_floor`), and only
    then does the table go on to another sheet.
    """

    from mining_pipeline.products import package_frame

    read: dict[str, list[SourceFile]] = defaultdict(list)
    for item in files:
        read[item.read_by].append(item)
    rows = []
    for run in runs:
        held = read.get(run.run_id, [])
        archive = [item for item in held if item.archive_path]
        folders = list(dict.fromkeys(_archive_folder(item.archive_path) for item in archive))
        named = "; ".join(folders[:SOURCE_FOLDERS_NAMED])
        if len(folders) > SOURCE_FOLDERS_NAMED:
            named += f" and {len(folders) - SOURCE_FOLDERS_NAMED} more"
        rows.append(
            (
                run.run_id,
                run.workflow,
                run.finished_at[:10],
                f"{len(archive):,}" if archive else "-",
                f"{sum(item.size_bytes for item in archive) / 1e6:,.1f}" if archive else "-",
                f"{len(held) - len(archive):,}" if len(held) > len(archive) else "-",
                named or "-",
            )
        )
    # A run's id is what names it in the run store, so its column takes the longest id whole,
    # the same on every sheet; the archive folders, a summary of the Sources CSV, take what is
    # left and wrap within it.
    longest = max((package_frame.text_width_in(row[0], SOURCE_SIZE) for row in rows), default=0)
    run_width = min(0.4, max(0.22, longest / map_sheets.SHEET_SIZE_IN[0] + 0.012))
    widths = (run_width, 0.17, 0.06, 0.065, 0.055, 0.06, 0.5 - run_width)
    room = SOURCE_TOP - _source_floor(sources_name)
    return widths, sheet_tables.table_pages(
        [SOURCE_HEADER, *rows], widths=widths, size=SOURCE_SIZE, room=room
    )


def _source_notes(sources_name: str) -> list[str]:
    return [
        "One row for each run behind the package, the runs it draws first and then the runs "
        "behind them: the files in the archive each run was the first to read (the raw data and "
        "reference layers) with the archive folders they lie in, and the other files it read "
        "(configuration, settings and run invocations).",
        f"Every file with its archive path, size, SHA-256, the Drive folder it was pulled from "
        f"and its Drive link: {sources_name}.",
    ]


def _source_floor(sources_name: str) -> float:
    """The lowest the Sources table may reach: its notes, set under it after a gap, then fit
    above the sheet's bottom margin at their full size (``map_sheets.wrapped``, which sets each
    note's lines a line apart and half a line more after its last)."""

    step = sheet_tables.table_line(SOURCE_SIZE)
    lines = sum(
        len(map_sheets.wrap_note(note, SOURCE_NOTES_WIDTH)) + 0.5
        for note in _source_notes(sources_name)
    )
    return SOURCE_BOTTOM + (lines - 0.5) * step + SOURCE_NOTES_GAP


def _sources_sheet(project, rows, widths, sources_name, index, total):
    figure = map_sheets.new_sheet()
    title = "Sources" if total == 1 else f"Sources ({index} of {total})"
    map_sheets.titles(figure, project, title)
    y = SOURCE_TOP
    if rows:
        y = sheet_tables.table(
            figure, [SOURCE_HEADER, *rows], x=0.05, y=y, widths=widths, size=SOURCE_SIZE
        )
    map_sheets.wrapped(
        figure, _source_notes(sources_name), x=0.05, y=y - SOURCE_NOTES_GAP,
        width=SOURCE_NOTES_WIDTH, bottom=SOURCE_BOTTOM, size=SOURCE_SIZE,
    )  # fmt: skip
    return figure


# ---- files -----------------------------------------------------------------------------------
def write_outputs(
    folder: Path,
    stem: str,
    *,
    title: str,
    epsg: int,
    layers: Sequence[Layer],
    views: Sequence[View] = (),
    tables: Sequence[Table] = (),
    files: Sequence[SourceFile] = (),
    rasters: Sequence[Raster] = (),
    groups: Sequence[str] = (),
    extent: tuple[float, float, float, float] | None = None,
    background=None,
) -> dict[str, Path]:
    """Write the package's GeoPackage, tables, sources list and QGIS project into ``folder``
    (``package/``), named from ``stem`` (``<project>_<Package>``). Returns their paths.

    The project lists the views, then the tables no view draws, then the ``rasters`` (already
    written under ``folder``), each in its group. ``groups`` orders the groups from the top
    (others follow in the order they first appear; within a group the order given is kept).
    The project opens on ``extent`` (west, south, east, north) where given, else on the
    layers' extent with a margin. ``background``, a ``satellite_background.Background``, is
    written to ``rasters/`` around the opening extent and drawn beneath every other layer, in the
    group ``BACKGROUND``; it does not move the opening extent.

    The project's layers are recorded as ``<stem>_Index.json`` is started, and ``write_index``,
    called once every other file is written, completes the index around them.
    """

    from mining_pipeline.core.spatial.vector_io import write_layer
    from mining_pipeline.products.qgis_project import QgzExtent, QgzLayer, write_geopackage_styles

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    gpkg = folder / f"{stem}.gpkg"
    if gpkg.exists():
        gpkg.unlink()
    kept = [layer for layer in layers if len(layer.frame)]
    for layer in kept:
        write_layer(layer.frame, gpkg, layer.name, mode="a" if gpkg.exists() else "w")
    if kept:
        write_geopackage_styles(gpkg, {layer.name: layer.style for layer in kept if layer.style})
        written["geopackage"] = gpkg
    for table in tables:
        path = folder / "tables" / f"{table.name}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_bytes(path, table.frame.to_csv(index=False, lineterminator="\n").encode("utf-8"))
    sources = folder / f"{stem}_Sources.csv"
    write_sources(sources, files)
    written["sources"] = sources
    geometry = {layer.name: _geometry(layer.frame) for layer in kept}
    entries = [
        QgzLayer(
            name=view.title,
            source=f"{gpkg.name}|layername={view.table}",
            geometry=geometry[view.table],
            group=view.group,
            visible=view.visible,
            renderer_qml=view.style,
            read_only=True,
            label_field=view.label,
            label_hide_when_further_than=view.label_scale,
        )  # fmt: skip
        for view in views
        if view.table in geometry
    ]
    viewed = {view.table for view in views}
    entries += [
        QgzLayer(
            name=layer.title,
            source=f"{gpkg.name}|layername={layer.name}",
            geometry=geometry[layer.name],
            group=layer.group,
            visible=layer.visible,
            renderer_qml=layer.style,
            read_only=True,
            label_field=layer.label,
            label_hide_when_further_than=layer.label_scale,
            map_tip=layer.tip,
        )  # fmt: skip
        for layer in kept
        if layer.name not in viewed
    ]
    entries += [
        QgzLayer(
            name=raster.title,
            source=raster.file,
            geometry="Raster",
            provider="gdal",
            group=raster.group,
            visible=raster.visible,
            read_only=True,
            raster_style=raster.style,
            crs_wkt=_own_crs(folder / raster.file, epsg),
        )  # fmt: skip
        for raster in rasters
    ]
    if not entries:
        _start_index(folder, stem, None)
        return written
    rank = {group: index for index, group in enumerate(groups)}
    entries.sort(key=lambda entry: rank.get(entry.group, len(rank)))
    opening = (
        QgzExtent(*(float(value) for value in extent))
        if extent is not None
        else opening_extent([layer.frame for layer in kept], [folder / r.file for r in rasters])
    )
    if background is not None:
        entries += _background_layers(folder, background, opening, epsg)
    written["project"] = write_project(
        folder, stem, title=title, epsg=epsg, layers=entries, extent=opening
    )
    return written


def _own_crs(path: Path, epsg: int) -> str | None:
    """A grid's own CRS as WKT where it is not the project's ``epsg``, else ``None``. A project
    layer without one is read in the project's CRS, which would place a grid stored in latitude
    and longitude (EMIT's) at its degrees taken as metres."""

    import rasterio

    with rasterio.open(path) as dataset:
        crs = dataset.crs
    if crs is None or crs.to_epsg() == int(epsg):
        return None
    return crs.to_wkt()


def _background_layers(folder: Path, background, opening, epsg: int) -> list:
    """The package's satellite background written to ``rasters/`` around the ``opening`` extent
    and listed as the project's lowest layer; none where the scene does not reach it."""

    from mining_pipeline.products.qgis_project import QgzLayer

    name = f"rasters/background_{sheet_package.safe_name(background.scene.scene, 'scene')}.tif"
    extent = (opening.xmin, opening.ymin, opening.xmax, opening.ymax)
    if background.write_raster(Path(folder) / name, extent, epsg) is None:
        return []
    return [
        QgzLayer(
            name=background.title,
            source=name,
            geometry="Raster",
            provider="gdal",
            group=BACKGROUND,
            visible=True,
            read_only=True,
            raster_style=background.style(),
        )
    ]


def write_project(
    folder: Path, stem: str, *, title: str, epsg: int, layers, extent, bookmarks=(), themes=()
) -> Path:
    """``<stem>.qgz`` drawing ``layers`` (``qgis_project.QgzLayer``, sources relative to
    ``folder``) and opening on ``extent`` (a ``qgis_project.QgzExtent``), with its spatial
    ``bookmarks`` and map ``themes`` (``qgis_views``); the index is started with a record of
    every layer, which ``write_index`` keeps."""

    from mining_pipeline.products.qgis_project import write_layered_qgz

    qgz = Path(folder) / f"{stem}.qgz"
    write_layered_qgz(
        qgz, epsg=epsg, title=title, layers=list(layers), initial_extent=extent,
        bookmarks=bookmarks, themes=themes,
    )  # fmt: skip
    _start_index(
        folder,
        stem,
        {
            "file": qgz.name,
            "title": title,
            "epsg": epsg,
            "extent": [extent.xmin, extent.ymin, extent.xmax, extent.ymax],
            "layers": [_layer_record(entry) for entry in layers],
        },
    )
    return qgz


def _start_index(folder: Path, stem: str, project: dict[str, Any] | None) -> None:
    """``<stem>_Index.json`` holding the project's layers alone, until ``write_index`` lists
    every output around them. It is always rewritten, so no earlier project's layers remain."""

    document = json.dumps({"qgis_project": project}, indent=2, ensure_ascii=False) + "\n"
    atomic_bytes(Path(folder) / f"{stem}_Index.json", document.encode("utf-8"))


def _layer_record(entry) -> dict[str, Any]:
    """One project layer as the index records it: its title, group, source relative to
    ``package/``, kind, provider and geometry, whether it is shown when the project opens, its
    label field and the scale its labels stop at, its map tip, and its style (the QML of a
    vector, the raster style of a grid)."""

    return {
        "title": entry.name,
        "group": entry.group,
        "source": entry.source,
        "kind": "raster" if entry.geometry == "Raster" else "vector",
        "provider": entry.provider,
        "geometry": entry.geometry,
        "visible": entry.visible,
        "label": entry.label_field,
        "label_scale": entry.label_hide_when_further_than,
        "tip": entry.map_tip,
        "qml": entry.renderer_qml,
        "raster_style": None if entry.raster_style is None else style_record(entry.raster_style),
        "crs_wkt": entry.crs_wkt,
    }


def style_record(style) -> dict[str, Any]:
    """A ``qgis_project.RasterStyle`` as plain values; ``raster_style`` reads it back."""

    from dataclasses import fields

    record = {item.name: getattr(style, item.name) for item in fields(style)}
    record["color_scale"] = None if style.color_scale is None else style.color_scale.as_dict()
    return json.loads(json.dumps(record))


def raster_style(record: dict[str, Any]):
    """The ``qgis_project.RasterStyle`` a ``style_record`` holds. A colour scale recorded on
    another colour standard is refused (``color_ramps.color_scale_from_dict``)."""

    from mining_pipeline.products.qgis_project import RasterStyle

    scale = record["color_scale"]
    values: dict[str, Any] = {
        **record,
        **{key: tuple(tuple(item) for item in record[key]) for key in ("ramp", "band_limits")},
        "categories": tuple(
            (int(code), label, colour) for code, label, colour in record["categories"]
        ),
        "color_scale": None if scale is None else color_ramps.color_scale_from_dict(scale),
    }
    return RasterStyle(**values)


def project_layer(record: dict[str, Any], *, folder: str, group, visible: bool):
    """The ``qgis_project.QgzLayer`` an index's layer record draws, its source re-based from
    ``package/`` onto ``folder`` (relative to the project it goes in), in ``group``."""

    from mining_pipeline.products.qgis_project import QgzLayer

    style = record["raster_style"]
    return QgzLayer(
        name=record["title"],
        source=f"{folder.rstrip('/')}/{record['source']}",
        geometry=record["geometry"],
        provider=record["provider"],
        group=group,
        visible=visible,
        read_only=True,
        renderer_qml=record["qml"],
        label_field=record["label"],
        # Indexes written before label scales were recorded label at every scale.
        label_hide_when_further_than=record.get("label_scale"),
        map_tip=record["tip"],
        raster_style=None if style is None else raster_style(style),
        # Indexes written before layers recorded their own CRS hold none.
        crs_wkt=record.get("crs_wkt"),
    )


def opening_extent(frames: Sequence[Any], rasters: Sequence[Path] = ()):
    """The extent of ``frames`` (GeoDataFrames; the rasters' where there are none) with a margin
    of 5% of its longer side and at least 50 m, so a project also opens on a lone point or on
    features along one straight north-south or east-west line."""

    from mining_pipeline.products.qgis_project import QgzExtent

    if frames:
        bounds = np.array([frame.total_bounds for frame in frames], float)
    else:
        import rasterio

        boxes = []
        for path in rasters:
            with rasterio.open(path) as source:
                boxes.append(tuple(source.bounds))
        bounds = np.array(boxes, float)
    x0, y0 = float(bounds[:, 0].min()), float(bounds[:, 1].min())
    x1, y1 = float(bounds[:, 2].max()), float(bounds[:, 3].max())
    margin = max(0.05 * max(x1 - x0, y1 - y0), 50.0)
    return QgzExtent(x0 - margin, y0 - margin, x1 + margin, y1 + margin)


def _geometry(frame) -> str:
    """The layer's geometry for the project: one family (points, lines or polygons), its multi
    form where any feature is multi-part."""

    from mining_pipeline.products.qgis_project import GEOMETRY_ATTR

    kinds = sorted(set(frame.geom_type.dropna()))
    if len({GEOMETRY_ATTR.get(kind, kind) for kind in kinds}) != 1:
        raise ValueError(f"a package layer holds one kind of geometry, not {kinds}")
    return next((kind for kind in kinds if kind.startswith("Multi")), kinds[0])


SOURCE_COLUMNS = (
    "archive_path", "path", "size_bytes", "sha256", "input", "read_by_run",
    "drive_file_id", "drive_folder_id", "drive_tree", "drive_path", "drive_link",
)  # fmt: skip


def write_sources(path: Path, files: Sequence[SourceFile]) -> None:
    """``<stem>_Sources.csv``: every file behind a package with its archive path, or its path
    shown without anyone's own folder names, its size, SHA-256, input and Drive origin."""

    import io

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(SOURCE_COLUMNS)
    writer.writerows(_source_rows(files))
    atomic_bytes(path, buffer.getvalue().encode("utf-8"))


def _source_rows(files: Sequence[SourceFile]) -> list[tuple]:
    """One row of ``SOURCE_COLUMNS`` per file behind a package."""

    return [
        (
            item.archive_path,
            "" if item.archive_path else _shown(item.path),
            item.size_bytes,
            item.sha256,
            _input_words(item.role),
            item.read_by,
            item.drive_file_id,
            item.drive_folder_id,
            item.drive_tree,
            item.drive_path,
            item.drive_link,
        )  # fmt: skip
        for item in files
    ]


#: The longest sheet name Excel accepts.
SHEET_NAME_CHARACTERS = 31


def write_workbook(
    folder: Path,
    stem: str,
    tables: Sequence[Table],
    *,
    statements: Sequence[str],
    runs: Sequence[RunRecord],
    files: Sequence[SourceFile],
) -> Path:
    """``<stem>.xlsx``: every table of the package on a sheet of its own name, then a Methods
    sheet (what the package does, ``statements``, and each run behind it with what its operation
    qualifies it by) and a Sources sheet (every file behind the package, as ``<stem>_Sources.csv``
    lists it), so the workbook can be read without the report."""

    import pandas as pd

    from mining_pipeline.products.workbooks import write_workbook as write_sheets

    sheets: dict[str, Any] = {}
    for table in tables:
        if len(table.name) > SHEET_NAME_CHARACTERS or table.name in ("Methods", "Sources"):
            raise ValueError(f"a workbook sheet cannot be named {table.name!r}")
        sheets[table.name] = table.frame
    methods = [("This package", statement) for statement in statements]
    methods += [
        (
            f"{run.workflow} run {run.run_id}".strip(),
            f"Finished {run.finished_at[:10]}"
            + (f": {run.qualification}" if run.qualification else "."),
        )
        for run in runs
    ]
    sheets["Methods"] = pd.DataFrame(methods, columns=["item", "statement"])
    sheets["Sources"] = pd.DataFrame(_source_rows(files), columns=list(SOURCE_COLUMNS))
    path = Path(folder) / f"{stem}.xlsx"
    return write_sheets(path, sheets, wrapped=frozenset({"statement"}), widths={"statement": 110})


#: What each output is, by where it lies and what it is called.
ROLES = (
    ("_Index.json", "index"),
    ("_Sources.csv", "sources"),
    ("_JORC_Table1.csv", "jorc table 1"),
    ("_Facts.json", "facts"),
    (".pdf", "report"),
    (".png", "sheet"),
    (".gpkg", "layers"),
    (".qgz", "project"),
    (".tif", "raster"),
    (".csv", "table"),
)


def write_index(folder: Path, stem: str, *, project: str, package: str) -> Path:
    """``<stem>_Index.json``: every file in ``folder`` with its role, size and SHA-256, and the
    QGIS project's layers as ``write_outputs`` recorded them (``qgis_project``, empty where the
    package has no project)."""

    folder = Path(folder)
    index = folder / f"{stem}_Index.json"
    started = json.loads(index.read_text(encoding="utf-8")) if index.is_file() else {}
    outputs = []
    for path in sorted(p for p in folder.rglob("*") if p.is_file() and p != index):
        name = path.name
        role = next((role for suffix, role in ROLES if name.endswith(suffix)), "other")
        outputs.append(
            {
                "file": path.relative_to(folder).as_posix(),
                "role": role,
                "bytes": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )
    document = {
        "project": project,
        "package": package,
        "created": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "colour_standard": color_ramps.STYLE_VERSION,
        "qgis_project": started.get("qgis_project"),
        "outputs": outputs,
    }
    atomic_bytes(index, (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return index
