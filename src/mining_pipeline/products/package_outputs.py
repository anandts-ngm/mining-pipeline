"""What every package writes beside its sheets, the same way for every package.

A package's ``package/`` folder holds its report (``<stem>_<Package>.pdf``, one PNG per sheet),
and beside it:

- ``<stem>_<Package>.gpkg``: every vector the sheets draw, one table per kind, each carrying the
  style it is drawn with so it opens coloured in QGIS without a project;
- ``tables/<name>.csv``: the numbers behind the sheets' tables;
- ``rasters/<name>.tif``: every grid the sheets draw, where the package draws grids;
- ``<stem>_<Package>.qgz``: a QGIS project of the GeoPackage and rasters, grouped as the sheets
  are, styled on the shared colour standard as the sheets are, every path relative to it;
- ``<stem>_<Package>_Sources.csv``: every file behind the package, from the runs it draws back
  to the raw data (``core.datasets.package_lineage``), with its archive path, size, SHA-256 and
  the Drive file or folder it was pulled from;
- ``<stem>_<Package>_Facts.json``: the package's own values;
- ``<stem>_<Package>_Index.json``: every file above with its role, size and SHA-256.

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
from mining_pipeline.products import color_ramps, map_sheets, sheet_package

__all__ = [
    "FOLDER",
    "Layer",
    "Table",
    "View",
    "provenance_sheets",
    "scale_qml",
    "write_index",
    "write_outputs",
]

FOLDER = "package"
#: Rows of a Sources sheet's tables before the sheet continues on another.
SOURCE_ROWS = 34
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


@dataclass(frozen=True)
class View:
    """A further project layer drawing one GeoPackage table another way: one element of a sample
    table, say, each with its own colours."""

    table: str
    title: str
    group: str
    style: str
    visible: bool = False


@dataclass(frozen=True)
class Table:
    """The numbers behind one of the sheets' tables."""

    name: str
    frame: Any


def scale_qml(column: str, scale: color_ramps.ColorScale, values, *, size_mm: float = 1.6) -> str:
    """A graduated point style colouring ``column`` exactly as ``scale`` colours it on a sheet.

    The classes follow the scale's normalisation (equal steps of the logarithm on a logarithmic
    scale) and each takes the colour the sheet gives its midpoint, so a sample is the same colour
    in QGIS as on paper. The first and last classes reach the data's own extremes, so no value
    is left without a colour.
    """

    from mining_pipeline.products.qgis_project import graduated_qml, point_symbol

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
    symbols = [point_symbol(f"{int(r)},{int(g)},{int(b)},255", size_mm) for r, g, b, _ in colours]
    precision = 0 if high >= 100 else 2 if high >= 1 else 4
    return graduated_qml(
        column, [float(edge) for edge in edges], symbols, geometry_type=0, label_precision=precision
    )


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
) -> list[sheet_package.Sheet]:
    """The Methods sheet and the Sources sheets that close every report.

    ``statements`` say what the package itself does; ``runs`` and ``files`` are its lineage;
    ``sources_name`` is the CSV listing every file, named on the sheets.
    """

    sheets = [
        sheet_package.Sheet(
            "Methods", lambda: _methods_sheet(project, statements, runs, epsg, terrain)
        )
    ]
    pages = _source_pages(runs, files)
    for index, (run_rows, folder_rows, other_rows) in enumerate(pages, start=1):
        sheets.append(
            sheet_package.Sheet(
                "Sources" if index == 1 else f"Sources_{index}",
                lambda r=run_rows, f=folder_rows, o=other_rows, i=index: _sources_sheet(
                    project, r, f, o, sources_name, i, len(pages)
                ),
            )
        )
    return sheets


def _methods_sheet(project, statements, runs, epsg, terrain):
    from pyproj import CRS

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, project, "Methods")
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
        f"  Drawn with {software}, on {datetime.now(UTC).strftime('%Y-%m-%d')}.",
    ]
    map_sheets.wrapped(figure, notes, x=0.05, y=0.86, width=190, bottom=0.06, size=7.4)
    return figure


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
    "package": "package settings",
}


def _input_words(role: str) -> str:
    return ", ".join(
        dict.fromkeys(
            INPUT_WORDS.get(part.strip(), part.strip().replace("_", " "))
            for part in role.split(",")
        )
    )


def _shown(path: str) -> str:
    """A file outside the archive: inside the repository from its root (``mining-pipeline/``),
    elsewhere from its drive's root, so no one's own folder names appear."""

    import mining_pipeline

    resolved = Path(path).resolve()
    try:
        repository = Path(mining_pipeline.__file__).resolve().parents[2]
        return f"mining-pipeline/{resolved.relative_to(repository).as_posix()}"
    except ValueError:
        return resolved.relative_to(resolved.anchor).as_posix()


def _short(path: str, keep: int = 3) -> str:
    """A long archive folder kept to its first part and its last ``keep`` parts."""

    parts = PurePosixPath(path).parts
    return path if len(parts) <= keep + 1 else "/".join((parts[0], "…", *parts[-keep:]))


def _source_pages(runs: Sequence[RunRecord], files: Sequence[SourceFile]):
    run_rows = [
        (
            run.run_id,
            run.workflow,
            run.finished_at[:10],
            str(sum(f.read_by == run.run_id for f in files)),
        )
        for run in runs
    ]
    folders: dict[str, list[SourceFile]] = defaultdict(list)
    others = []
    for item in files:
        if item.archive_path:
            folders[str(PurePosixPath(item.archive_path).parent)].append(item)
        else:
            others.append(item)
    folder_rows = []
    for folder, held in sorted(folders.items()):
        drive = sorted({str(PurePosixPath(f.drive_path).parent) for f in held if f.drive_path})
        linked = sum(1 for f in held if f.drive_file_id)
        where = drive[0] if len(drive) == 1 else f"{len(drive)} Drive folders" if drive else "-"
        if linked:
            where += f" ({linked} file link{'s' if linked != 1 else ''})"
        folder_rows.append(
            (_short(folder), str(len(held)), f"{sum(f.size_bytes for f in held) / 1e6:.1f}", where)
        )
    other_rows = [(_shown(item.path), _input_words(item.role)) for item in others]
    chunks = max(1, -(-max(len(folder_rows), len(other_rows), len(run_rows)) // SOURCE_ROWS))
    return [
        (
            run_rows[i * SOURCE_ROWS : (i + 1) * SOURCE_ROWS],
            folder_rows[i * SOURCE_ROWS : (i + 1) * SOURCE_ROWS],
            other_rows[i * SOURCE_ROWS : (i + 1) * SOURCE_ROWS],
        )
        for i in range(chunks)
    ]


def _sources_sheet(project, runs, folders, others, sources_name, index, total):
    figure = map_sheets.new_sheet()
    title = "Sources" if total == 1 else f"Sources ({index} of {total})"
    map_sheets.titles(figure, project, title)
    y = 0.86
    if runs:
        y = map_sheets.table(
            figure, [("Run", "Workflow", "Finished", "Files read"), *runs], x=0.05, y=y,
            widths=(0.30, 0.22, 0.10, 0.08), size=6.8,
        )  # fmt: skip
        y -= 0.025
    if folders:
        y = map_sheets.table(
            figure, [("Data folder (archive path)", "Files", "MB", "Pulled from (Drive path)"), *folders],
            x=0.05, y=y, widths=(0.42, 0.05, 0.05, 0.38), size=6.0,
        )  # fmt: skip
        y -= 0.025
    if others:
        y = map_sheets.table(
            figure, [("Configuration and settings", "Input"), *others], x=0.05, y=y,
            widths=(0.72, 0.18), size=6.2,
        )  # fmt: skip
        y -= 0.02
    notes = [
        "Archive paths are relative to the archive root; the Drive column gives the folder on "
        "Drive each file was pulled from, and file links where Drive recorded the file's own id.",
        f"Every file with its size, SHA-256, archive path and Drive link: {sources_name}.",
    ]
    map_sheets.wrapped(figure, notes, x=0.05, y=max(y, 0.14), width=190, bottom=0.05, size=6.8)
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
) -> dict[str, Path]:
    """Write the package's GeoPackage, tables, sources list and QGIS project into ``folder``
    (``package/``), named from ``stem`` (``<project>_<Package>``). Returns their paths."""

    from mining_pipeline.core.spatial.vector_io import write_layer
    from mining_pipeline.products.qgis_project import (
        QgzExtent,
        QgzLayer,
        write_geopackage_styles,
        write_layered_qgz,
    )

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
    _write_sources(sources, files)
    written["sources"] = sources
    if kept:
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
            )  # fmt: skip
            for layer in kept
            if layer.name not in viewed
        ]
        bounds = np.array([layer.frame.total_bounds for layer in kept], float)
        extent = QgzExtent(
            float(bounds[:, 0].min()), float(bounds[:, 1].min()),
            float(bounds[:, 2].max()), float(bounds[:, 3].max()),
        )  # fmt: skip
        qgz = folder / f"{stem}.qgz"
        write_layered_qgz(qgz, epsg=epsg, title=title, layers=entries, initial_extent=extent)
        written["project"] = qgz
    return written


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


def _write_sources(path: Path, files: Sequence[SourceFile]) -> None:
    import io

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(SOURCE_COLUMNS)
    for item in files:
        writer.writerow(
            (
                item.archive_path, "" if item.archive_path else _shown(item.path), item.size_bytes,
                item.sha256, _input_words(item.role), item.read_by, item.drive_file_id,
                item.drive_folder_id,
                item.drive_tree, item.drive_path, item.drive_link,
            )
        )  # fmt: skip
    atomic_bytes(path, buffer.getvalue().encode("utf-8"))


#: What each output is, by where it lies and what it is called.
ROLES = (
    ("_Index.json", "index"),
    ("_Sources.csv", "sources"),
    ("_Facts.json", "facts"),
    (".pdf", "report"),
    (".png", "sheet"),
    (".gpkg", "layers"),
    (".qgz", "project"),
    (".tif", "raster"),
    (".csv", "table"),
)


def write_index(folder: Path, stem: str, *, project: str, package: str) -> Path:
    """``<stem>_Index.json``: every file in ``folder`` with its role, size and SHA-256."""

    folder = Path(folder)
    index = folder / f"{stem}_Index.json"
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
        "outputs": outputs,
    }
    atomic_bytes(index, (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return index
