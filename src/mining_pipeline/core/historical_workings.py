"""Historical drilling and workings from previous exploration, placed on today's magnetics.

A licence with a Soviet-era report behind it usually has three kinds of record of where the ground
was already tested: a borehole register (depths, lithology, assays, but positions only on the
old survey grid), a factual-material map that was later georeferenced and digitised into
collars, trenches and pits with modern coordinates, and the occasional GPS waypoint from a
field visit that found the old casing. This module joins them on the hole number and writes one
GeoPackage the 3-D scene, the QGIS project, the atlas sheets and the follow-up proposal can all
read, so a reader sees what was drilled beside what the inversion says.

Nothing here reinterprets the historical data: depths are the register's, positions are the
digitiser's, and every row says which.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

HISTORICAL_SUFFIX = "_Phase11_Historical_Workings_v01"
MAP_SUFFIX = "_Phase11_Historical_Map_{slug}_v01"
COLLAR_LAYER = "historical_collar"
TRACE_LAYER = "historical_trace"
TRENCH_LAYER = "historical_trench"
PIT_LAYER = "historical_pit"
SECTION_LAYER = "historical_section_line"
LITHOLOGY_TABLE = "historical_lithology"
SAMPLE_TABLE = "historical_sample"
PROVENANCE_TABLE = "source_provenance"

#: Layer or file names that carry each kind of record (matched case-insensitively).
#: Layers naming work that has not happened: an interpretation package can sit on a path that
#: says "historical" and still hold candidate trenches and modelled traces.
PLANNED_TOKENS = (
    "candidate",
    "proposed",
    "planned",
    "target",
    "display",
    "conceptual",
    "predicted",
    "modelled",
)
WELL_TOKENS = ("well", "tsoonog", "цооног", "collar", "borehole", "drillhole", "drill_hole")
TRENCH_TOKENS = ("trench", "kanav", "канав")
PIT_TOKENS = ("shurf", "шурф", "pit")
SECTION_TOKENS = ("section",)
WAYPOINT_TOKENS = ("old_well", "waypoint", "field_point")
REGISTER_TOKENS = ("burtgel", "register", "tsoonog")
REGISTER_SHEET_TOKENS = ("цооног", "hole", "collar")
#: A digitised collar this close to a GPS waypoint of the same programme is the same hole.
WAYPOINT_SUPERSEDES_M = 100.0
CAVEAT = (
    "Historical workings: positions digitised from a georeferenced 1:10 000 report map (or a "
    "2026 GPS waypoint where one exists), depths and geology from the converted register; "
    "map-scale positions, not surveyed collars. No historical value has been reinterpreted."
)
ELEMENT_COLUMNS = (
    ("cu_pct", "Cu"),
    ("mo_pct", "Mo"),
    ("pb_pct", "Pb"),
    ("zn_pct", "Zn"),
    ("w_pct", "W"),
    ("au_gpt", "Au"),
    ("ag_gpt", "Ag"),
)


@dataclass(frozen=True)
class HistoricalWorkings:
    """The joined record set plus the files that carry it once written."""

    collars: Any
    traces: Any
    lithology: Any
    samples: Any
    trenches: Any = None
    pits: Any = None
    section_lines: Any = None
    maps: tuple[tuple[str, Path], ...] = ()
    geopackage: Path | None = None
    manifest: Path | None = None
    title: str = "Historical workings"
    sources: tuple[dict[str, Any], ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_empty(self) -> bool:
        return (
            not len(self.collars) and not self._count(self.trenches) and not self._count(self.pits)
        )

    @staticmethod
    def _count(frame) -> int:
        return int(len(frame)) if frame is not None else 0

    @property
    def outputs(self) -> tuple[Path, ...]:
        paths = [p for p in (self.geopackage, self.manifest) if p is not None]
        paths.extend(path for _title, path in self.maps)
        return tuple(paths)

    def summary(self) -> dict[str, Any]:
        located = self.collars
        return {
            "collars": int(len(located)),
            "collars_with_depth": int(located["depth_m"].notna().sum()) if len(located) else 0,
            "collars_in_register": int((located["register_status"] == "REGISTERED").sum())
            if len(located)
            else 0,
            "trenches": self._count(self.trenches),
            "pits": self._count(self.pits),
            "section_lines": self._count(self.section_lines),
            "lithology_intervals": int(len(self.lithology)),
            "samples": int(len(self.samples)),
            "maps": [title for title, _path in self.maps],
        }


# --------------------------------------------------------------------------- discovery


def _has_token(text: str, tokens) -> bool:
    lowered = text.casefold()
    return any(token in lowered for token in tokens)


def is_workings_package(path: Path) -> bool:
    """True when a GeoPackage carries a historical wells layer (so it is not a generic delivery)."""

    path = Path(path)
    if path.suffix.casefold() != ".gpkg":
        return False
    try:
        import fiona

        return any(_has_token(layer, WELL_TOKENS) for layer in fiona.listlayers(path))
    except Exception:  # noqa: BLE001 - an unreadable package is not a workings package
        return False


#: A georeferenced raster is a historical map only when its path says so: a report number,
#: a twentieth-century year, a scan or archive folder. Contractor grids (RTP, total field)
#: are georeferenced too and must not become drapes of "history".
_HISTORICAL_PATH = re.compile(
    r"(19\d\d|f-?\d{4}|\d{4}_report|georef|scan|histor|archive|previous|\b\d{4}\b/)", re.I
)


def _file_digest(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def discover_sources(roots) -> dict[str, list]:
    """Wells, trenches, pits, section lines, registers, waypoints and georeferenced maps.

    ``roots`` are the folders to search: the campaign's geophysics source and the licence's
    previous-exploration folder. Pipeline outputs and Windows lock files are ignored.
    """

    found: dict[str, list] = {
        "wells": [],
        "trenches": [],
        "pits": [],
        "sections": [],
        "waypoints": [],
        "registers": [],
        "maps": [],
    }
    seen: set[Path] = set()
    # The same package or scan often sits in several folders (field returns, archive
    # copies); bytes decide, so each is read once.
    digests: set[str] = set()
    for root in roots:
        if root is None:
            continue
        root = Path(root)
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path in seen:
                continue
            name = path.name
            if "_Phase11_" in name or name.startswith("~"):
                continue
            suffix = path.suffix.casefold()
            if suffix not in {".gpkg", ".shp", ".xlsx", ".xls", ".tif", ".tiff"}:
                continue
            # A richer archive holds plenty that merely sounds historical: a conceptual 3-D
            # model with a drillhole-trace layer, this year's collars, candidate trenches from
            # an IP study. Previous exploration announces itself in the path, so require it.
            if not _HISTORICAL_PATH.search(path.relative_to(root).as_posix()):
                continue
            digest = _file_digest(path)
            if digest in digests:
                seen.add(path)
                continue
            digests.add(digest)
            if suffix == ".gpkg":
                _classify_package(path, found)
            elif suffix == ".shp":
                if _has_token(path.stem, WAYPOINT_TOKENS):
                    found["waypoints"].append((path, None))
                elif _has_token(path.stem, WELL_TOKENS):
                    found["wells"].append((path, None))
                elif _has_token(path.stem, TRENCH_TOKENS):
                    found["trenches"].append((path, None))
            elif suffix in {".xlsx", ".xls"} and _has_token(path.stem, REGISTER_TOKENS):
                found["registers"].append(path)
            elif suffix in {".tif", ".tiff"} and _georeferenced(path):
                found["maps"].append(path)
            seen.add(path)
    return found


def _classify_package(path: Path, found: dict[str, list]) -> None:
    import fiona

    try:
        layers = fiona.listlayers(path)
    except Exception:  # noqa: BLE001
        return
    for layer in layers:
        if _has_token(layer, PLANNED_TOKENS):
            continue
        if _has_token(layer, WAYPOINT_TOKENS):
            if _is_point_layer(path, layer):
                found["waypoints"].append((path, layer))
        elif _has_token(layer, WELL_TOKENS):
            # A collar is a point. A layer of the same name holding traces is a 3-D display
            # of the holes, not the collars, and reading it as points fails on the geometry.
            if _is_point_layer(path, layer):
                found["wells"].append((path, layer))
        elif _has_token(layer, TRENCH_TOKENS):
            found["trenches"].append((path, layer))
        elif _has_token(layer, PIT_TOKENS):
            found["pits"].append((path, layer))
        # A drill section is a line; points that merely intersect one are not.
        elif _has_token(layer, SECTION_TOKENS) and _is_line_layer(path, layer):
            found["sections"].append((path, layer))


def _is_line_layer(path: Path, layer: str | None) -> bool:
    """Whether the layer holds lines, which is what a drill section line has to be."""

    return _geometry_kind(path, layer).endswith("linestring")


def _is_point_layer(path: Path, layer: str | None) -> bool:
    """Whether the layer holds points, which is what a collar or a waypoint has to be."""

    return "point" in _geometry_kind(path, layer)


def _geometry_kind(path: Path, layer: str | None) -> str:
    """The layer's geometry type in lower case, or an empty string when it cannot be read."""

    import fiona

    try:
        with fiona.open(path, layer=layer) if layer else fiona.open(path) as source:
            return str(source.schema.get("geometry", "")).casefold()
    except Exception:  # noqa: BLE001 - an unreadable layer is not one of ours
        return ""


def _georeferenced(path: Path) -> bool:
    try:
        import rasterio

        with rasterio.open(path) as dataset:
            return dataset.crs is not None and dataset.transform is not None
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- register


def hole_number(text) -> int | None:
    """The hole number in ``C24``, ``C-46``, ``DH-3694-24`` or ``Цооног-24``: the last integer."""

    if text is None:
        return None
    matches = re.findall(r"\d+", str(text))
    return int(matches[-1]) if matches else None


def _sheet_named(workbook, tokens) -> str | None:
    for name in workbook.sheet_names:
        if _has_token(name, tokens):
            return name
    return None


def _header_row(frame, token: str) -> int:
    """Index of the row whose first cell carries ``token`` (the real header under a title)."""

    for index in range(min(len(frame), 8)):
        if _has_token(str(frame.iloc[index, 0]), (token,)):
            return index
    return 0


def read_register(path: Path):
    """Holes, lithology intervals and samples from a converted borehole register workbook.

    The workbook is read by position within each sheet after locating the header row, because
    the headers are Mongolian/Russian and the layout (hole id first, then the columns in the
    passport order) is what the converter guarantees. Numeric columns are coerced; text stays.
    """

    import pandas as pd

    workbook = pd.ExcelFile(path)
    holes = pd.DataFrame()
    lithology = pd.DataFrame()
    samples = pd.DataFrame()
    hole_sheet = _sheet_named(workbook, ("цооног", "hole", "collar", "register"))
    if hole_sheet is not None:
        raw = pd.read_excel(workbook, sheet_name=hole_sheet, header=None)
        header = _header_row(raw, "№") if not _has_token(str(raw.iloc[0, 0]), ("№",)) else 0
        table = pd.read_excel(workbook, sheet_name=hole_sheet, header=header)
        table = table.dropna(subset=[table.columns[1]])
        names = [
            "sequence",
            "hole_id",
            "area",
            "occurrence",
            "profile",
            "picket",
            "depth_m",
            "depth_note",
            "analyses",
            "ocr_status",
            "coordinate_status",
            "source_file",
            "drive_url",
            "note",
        ]
        holes = _rename_by_position(table, names)
        holes["depth_m"] = pd.to_numeric(holes["depth_m"], errors="coerce")
        holes["hole_number"] = holes["hole_id"].map(hole_number)
    lith_sheet = _sheet_named(workbook, ("литологи", "litholog", "geology"))
    if lith_sheet is not None:
        raw = pd.read_excel(workbook, sheet_name=lith_sheet, header=None)
        table = pd.read_excel(workbook, sheet_name=lith_sheet, header=_header_row(raw, "цооног"))
        table = table.dropna(subset=[table.columns[0]])
        lithology = _rename_by_position(
            table,
            [
                "hole_id",
                "sequence",
                "from_m",
                "to_m",
                "thickness_m",
                "description",
                "qa_note",
                "checked",
            ],
        )
        for column in ("from_m", "to_m", "thickness_m"):
            lithology[column] = pd.to_numeric(lithology[column], errors="coerce")
        lithology["hole_number"] = lithology["hole_id"].map(hole_number)
    sample_sheet = _sheet_named(workbook, ("сорьц", "sample", "assay"))
    if sample_sheet is not None:
        raw = pd.read_excel(workbook, sheet_name=sample_sheet, header=None)
        header = _header_row(raw, "цооног")
        table = pd.read_excel(workbook, sheet_name=sample_sheet, header=None, skiprows=header + 2)
        table = table.dropna(subset=[table.columns[0]])
        samples = _rename_by_position(
            table,
            [
                "hole_id",
                "sample_id",
                "from_m",
                "to_m",
                "length_m",
                "cu_pct",
                "mo_pct",
                "pb_pct",
                "zn_pct",
                "w_pct",
                "au_gpt",
                "ag_gpt",
                "mo_chem_pct",
                "cu_chem_pct",
                "method",
                "ocr_raw",
                "column_order",
                "qa_note",
                "checked",
            ],
        )
        for column in samples.columns:
            if column.endswith(("_m", "_pct", "_gpt")):
                samples[column] = pd.to_numeric(samples[column], errors="coerce")
        samples["hole_number"] = samples["hole_id"].map(hole_number)
    return holes, lithology, samples


def _rename_by_position(table, names):
    import pandas as pd

    table = table.iloc[:, : len(names)].copy()
    table.columns = names[: table.shape[1]]
    for name in names[table.shape[1] :]:
        table[name] = pd.NA
    return table.reset_index(drop=True)


# --------------------------------------------------------------------------- build


def build_historical_workings(
    roots,
    output_dir: Path,
    *,
    data_prefix: str,
    target_epsg: int,
    terrain_of=None,
    max_map_pixels: int = 4000,
    extent_xy=None,
) -> HistoricalWorkings | None:
    """Join every discovered record and write the GeoPackage, manifest and derived map rasters.

    Returns ``None`` when the roots hold nothing historical, so callers keep their products as
    they are and the atlas simply has no historical sheet content. ``extent_xy`` is the survey
    block (xmin, ymin, xmax, ymax): report maps are derived only within 3 km of it, else within
    3 km of the located workings.
    """

    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import LineString

    from mining_pipeline.core import vector_io

    found = discover_sources(roots)
    if not any(found[key] for key in ("wells", "waypoints", "trenches", "pits")):
        return None
    notes: list[str] = []
    sources: list[dict[str, Any]] = []
    holes = lithology = samples = pd.DataFrame()
    for register in found["registers"]:
        try:
            holes, lithology, samples = read_register(register)
        except (OSError, ValueError, KeyError, IndexError) as exc:
            notes.append(f"register {register.name} skipped: {exc}")
            continue
        sources.append(
            {
                "file": register.name,
                "kind": "converted borehole register",
                "holes": int(len(holes)),
                "lithology_intervals": int(len(lithology)),
                "samples": int(len(samples)),
            }
        )
        break  # one register per licence; the first found is the one registered

    report_label = ""
    collar_rows: list[dict[str, Any]] = []
    for path, layer in found["waypoints"]:
        frame = _read_vector(path, layer, target_epsg)
        if frame is None:
            continue
        for record in frame.to_dict("records"):
            geometry = record["geometry"]
            if geometry is None or geometry.is_empty:
                continue
            label = str(record.get("Name") or record.get("name") or record.get("SAMPLE_ID") or "")
            number = hole_number(label)
            if number is None:
                continue
            depth = _first_number(record.get("Descript"), record.get("Depth"), record.get("depth"))
            elevation = geometry.z if geometry.has_z else _first_number(record.get("Elevation"))
            collar_rows.append(
                {
                    "hole_number": number,
                    "label": label or f"C-{number}",
                    "easting": float(geometry.x),
                    "northing": float(geometry.y),
                    "elevation_m": elevation,
                    "depth_map_m": depth,
                    "area_map": str(record.get("Area") or ""),
                    "year": None,
                    "position_basis": "2026 GPS waypoint at the historical collar",
                    "position_source": f"{path.name}" + (f":{layer}" if layer else ""),
                    "field_comment": str(record.get("Comment") or ""),
                    "precedence": 0,
                }
            )
        sources.append(
            {
                "file": path.name,
                "layer": layer,
                "kind": "GPS waypoints",
                "features": int(len(frame)),
            }
        )
    for path, layer in found["wells"]:
        frame = _read_vector(path, layer, target_epsg)
        if frame is None:
            continue
        for record in frame.to_dict("records"):
            geometry = record["geometry"]
            if geometry is None or geometry.is_empty:
                continue
            label = str(
                record.get("SAMPLE_ID") or record.get("hole_id") or record.get("Name") or ""
            )
            number = hole_number(label)
            if number is None:
                continue
            report = _first_number(record.get("report"), record.get("REPORT"))
            if report and not report_label:
                report_label = f"{report:.0f}"
            year = _first_number(record.get("Year"))
            collar_rows.append(
                {
                    "hole_number": number,
                    "label": label,
                    "easting": float(geometry.x),
                    "northing": float(geometry.y),
                    "elevation_m": geometry.z if geometry.has_z else None,
                    "depth_map_m": _first_number(record.get("Depth")),
                    "area_map": str(record.get("Area") or ""),
                    "year": int(year) if year and year > 0 else None,
                    "position_basis": "digitised from the georeferenced report map",
                    "position_source": f"{path.name}" + (f":{layer}" if layer else ""),
                    "field_comment": "",
                    "precedence": 1,
                }
            )
        sources.append(
            {
                "file": path.name,
                "layer": layer,
                "kind": "digitised collars",
                "features": int(len(frame)),
            }
        )
    collars = _resolve_collars(collar_rows, notes)
    if len(holes):
        register_ids = [str(h) for h in holes["hole_id"]]
        if not report_label:
            numbers = [n for n in (re.findall(r"\d{3,}", hid) for hid in register_ids) if n]
            report_label = numbers[0][0] if numbers else ""
    if not report_label:
        report_label = "historical"
    collars = _join_register(collars, holes, lithology, samples, report_label, notes)
    if terrain_of is not None and len(collars):
        ground = np.asarray(
            terrain_of(collars["easting"].to_numpy(float), collars["northing"].to_numpy(float)),
            dtype=float,
        )
        missing = collars["elevation_m"].isna().to_numpy() | ~np.isfinite(
            collars["elevation_m"].to_numpy(float)
        )
        collars.loc[missing, "elevation_m"] = ground[missing]
        collars.loc[missing, "elevation_basis"] = "DEM at the collar"
    trenches = _concat_layers(
        found["trenches"],
        target_epsg,
        ("TR_ID", "trench_id", "id"),
        "trench_id",
        ("LONG_m", "length_m"),
        "length_m",
    )
    pits = _concat_layers(
        found["pits"],
        target_epsg,
        ("SAMPLE_ID", "pit_id", "id"),
        "pit_id",
        ("Depth", "depth_m"),
        "depth_m",
    )
    sections = _concat_layers(
        found["sections"], target_epsg, ("Id", "id", "name"), "section_id", (), None
    )
    for key, frame in (("trenches", trenches), ("pits", pits), ("sections", sections)):
        if frame is not None:
            sources.append(
                {
                    "kind": key,
                    "features": int(len(frame)),
                    "files": sorted({p.name for p, _l in found[key]}),
                }
            )

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    title = (
        f"Historical workings (report {report_label})"
        if report_label != "historical"
        else "Historical workings"
    )
    geopackage = output_dir / f"{data_prefix}{HISTORICAL_SUFFIX}.gpkg"
    geopackage.unlink(missing_ok=True)
    crs = f"EPSG:{target_epsg}"
    collar_frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        collars.drop(columns=[c for c in ("precedence",) if c in collars.columns]),
        geometry=gpd.points_from_xy(collars["easting"], collars["northing"])
        if len(collars)
        else [],
        crs=crs,
    )
    trace_rows = []
    trace_geoms = []
    for record in collars.to_dict("records"):
        depth = record.get("depth_m")
        elevation = record.get("elevation_m")
        if (
            depth is None
            or elevation is None
            or not (math.isfinite(float(depth)) and math.isfinite(float(elevation)))
        ):
            continue
        trace_rows.append(
            {
                "hole_id": record["hole_id"],
                "label": record["label"],
                "depth_m": float(depth),
                "collar_elevation_m": float(elevation),
                "toe_elevation_m": float(elevation) - float(depth),
                "orientation": "vertical (no survey record)",
            }
        )
        trace_geoms.append(
            LineString(
                [
                    (record["easting"], record["northing"], float(elevation)),
                    (record["easting"], record["northing"], float(elevation) - float(depth)),
                ]
            )
        )
    traces = gpd.GeoDataFrame(trace_rows, geometry=trace_geoms, crs=crs)  # ty: ignore[no-matching-overload]
    if len(collar_frame):
        vector_io.write_layer(collar_frame, geopackage, COLLAR_LAYER)
    if len(traces):
        vector_io.write_layer(traces, geopackage, TRACE_LAYER)
    for layer_name, frame in (
        (TRENCH_LAYER, trenches),
        (PIT_LAYER, pits),
        (SECTION_LAYER, sections),
    ):
        if frame is not None and len(frame):
            vector_io.write_layer(frame, geopackage, layer_name)
    if len(lithology):
        vector_io.write_attribute_table(
            lithology.astype({"hole_id": str}), geopackage, LITHOLOGY_TABLE
        )
    if len(samples):
        vector_io.write_attribute_table(samples.astype({"hole_id": str}), geopackage, SAMPLE_TABLE)
    vector_io.write_attribute_table(
        pd.DataFrame(
            [
                {
                    k: json.dumps(v, ensure_ascii=False) if isinstance(v, list | dict) else v
                    for k, v in s.items()
                }
                for s in sources
            ]
        )
        if sources
        else pd.DataFrame([{"kind": "none"}]),
        geopackage,
        PROVENANCE_TABLE,
    )
    maps: list[tuple[str, Path]] = []
    # Only maps of the ground the workings are on: an archive also holds sheets of other
    # prospects, which would only add megabytes of drape nobody can see from this block.
    window = (
        _pad_window(extent_xy, 3000.0)
        if extent_xy is not None
        else _workings_window((collar_frame, trenches, pits, sections), margin_m=3000.0)
    )
    for stale in output_dir.glob(f"{data_prefix}_Phase11_Historical_Map_*_v01.tif"):
        stale.unlink()
    for path in found["maps"]:
        if window is not None and not _map_intersects(path, target_epsg, window):
            notes.append(f"map {path.name} lies beyond 3 km of the located workings; skipped")
            continue
        slug = re.sub(
            r"[^A-Za-z0-9]+",
            "_",
            path.parent.name
            if path.parent.name and path.parent not in {Path(r) for r in roots if r}
            else path.stem,
        ).strip("_")
        target = output_dir / f"{data_prefix}{MAP_SUFFIX.format(slug=slug)}.tif"
        try:
            _derive_map(path, target, target_epsg, max_pixels=max_map_pixels)
        except Exception as exc:  # noqa: BLE001 - a map that will not warp is a note, not a failure
            notes.append(f"map {path.name} skipped: {exc}")
            continue
        maps.append((slug.replace("_", " "), target))
        sources.append(
            {"file": path.name, "kind": "georeferenced historical map", "derived": target.name}
        )
    support = HistoricalWorkings(
        collars=collar_frame,
        traces=traces,
        lithology=lithology,
        samples=samples,
        trenches=trenches,
        pits=pits,
        section_lines=sections,
        maps=tuple(maps),
        geopackage=geopackage,
        title=title,
        sources=tuple(sources),
        notes=tuple(notes),
    )
    manifest = output_dir / f"{data_prefix}{HISTORICAL_SUFFIX}.json"
    manifest.write_text(
        json.dumps(
            {
                "format_version": "1.0.0",
                "title": title,
                "report": report_label,
                "geopackage": geopackage.name,
                "layers": {
                    "collars": COLLAR_LAYER,
                    "traces": TRACE_LAYER,
                    "trenches": TRENCH_LAYER,
                    "pits": PIT_LAYER,
                    "section_lines": SECTION_LAYER,
                    "lithology": LITHOLOGY_TABLE,
                    "samples": SAMPLE_TABLE,
                },
                "maps": [{"title": t, "file": p.name} for t, p in maps],
                "summary": support.summary(),
                "sources": sources,
                "notes": notes,
                "caveat": CAVEAT,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return dataclasses.replace(support, manifest=manifest)


def _first_number(*values):
    for value in values:
        if value is None:
            continue
        try:
            number = float(str(value).replace(",", "."))
        except ValueError:
            continue
        if math.isfinite(number):
            return number
    return None


def _text(value) -> str:
    """A register cell as caption text: a missing or NaN cell reads as nothing, not ``nan``."""

    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return ""
    return str(value)


def _read_vector(path: Path, layer: str | None, epsg: int):
    import geopandas as gpd

    try:
        frame = gpd.read_file(path, layer=layer) if layer else gpd.read_file(path)
    except Exception:  # noqa: BLE001
        return None
    if frame.empty or not hasattr(frame, "geometry"):
        return None
    if frame.crs is None:
        frame = frame.set_crs(epsg=epsg)
    elif frame.crs.to_epsg() != epsg:
        frame = frame.to_crs(epsg=epsg)
    return frame


def _concat_layers(entries, epsg: int, id_fields, id_name: str, size_fields, size_name):
    import geopandas as gpd
    import pandas as pd

    frames = []
    for path, layer in entries:
        frame = _read_vector(path, layer, epsg)
        if frame is None:
            continue
        out = gpd.GeoDataFrame(geometry=frame.geometry, crs=frame.crs)  # ty: ignore[no-matching-overload]
        id_column = next((c for c in id_fields if c in frame.columns), None)
        out[id_name] = (
            frame[id_column].astype(str)
            if id_column
            else [f"{layer or path.stem}-{i + 1}" for i in range(len(frame))]
        )
        if size_name:
            size_column = next((c for c in size_fields if c in frame.columns), None)
            out[size_name] = (
                pd.to_numeric(frame[size_column], errors="coerce") if size_column else np.nan
            )
        for extra in ("Area", "REPORT", "report", "Year"):
            if extra in frame.columns:
                out[extra.casefold()] = frame[extra]
        out["source"] = f"{path.name}" + (f":{layer}" if layer else "")
        out = out[out.geometry.apply(lambda g: g is not None and not g.is_empty).to_numpy(bool)]
        frames.append(out)
    if not frames:
        return None
    return gpd.GeoDataFrame(
        pd.concat(frames, ignore_index=True), geometry="geometry", crs=f"EPSG:{epsg}"
    )  # ty: ignore[no-matching-overload]


def _resolve_collars(rows, notes: list[str]):
    """One row per located hole: waypoints first, digitised positions they supersede dropped."""

    import pandas as pd

    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    # The same file staged in two folders is one record.
    frame["_e"] = frame["easting"].round(1)
    frame["_n"] = frame["northing"].round(1)
    frame = frame.drop_duplicates(subset=["hole_number", "_e", "_n", "position_source"]).drop(
        columns=["_e", "_n"]
    )
    frame = frame.sort_values(["precedence", "hole_number"]).reset_index(drop=True)
    keep = np.ones(len(frame), dtype=bool)
    waypoints = frame[frame["precedence"] == 0]
    for position in np.flatnonzero((frame["precedence"] > 0).to_numpy()):
        record = frame.iloc[int(position)]
        index = int(position)
        if not len(waypoints):
            break
        distance = np.hypot(
            waypoints["easting"] - record["easting"], waypoints["northing"] - record["northing"]
        )
        nearest = int(distance.argmin())
        if float(distance.iloc[nearest]) <= WAYPOINT_SUPERSEDES_M:
            keep[index] = False
            notes.append(
                f"digitised collar {record['label']} ({record['position_source']}) superseded by GPS "
                f"waypoint {waypoints.iloc[nearest]['label']} {float(distance.iloc[nearest]):.0f} m away"
            )
    frame = frame[keep].reset_index(drop=True)
    counts = frame["hole_number"].value_counts()
    frame["duplicate_position"] = frame["hole_number"].map(lambda n: bool(counts.get(n, 0) > 1))
    for number, group in frame.groupby("hole_number"):
        if len(group) > 1:
            notes.append(
                f"hole {number} is drawn at {len(group)} positions ({', '.join(group['position_source'].unique())}); "
                "the report map or the digitiser labelled two holes alike"
            )
    return frame


def _join_register(collars, holes, lithology, samples, report_label: str, notes: list[str]):
    import pandas as pd

    if collars.empty:
        collars = pd.DataFrame(
            columns=[
                "hole_number",
                "label",
                "easting",
                "northing",
                "elevation_m",
                "depth_map_m",
                "area_map",
                "year",
                "position_basis",
                "position_source",
                "field_comment",
                "duplicate_position",
            ]
        )
    collars = collars.copy()
    collars["hole_id"] = [f"DH-{report_label}-{int(n)}" for n in collars["hole_number"]]
    collars["register_status"] = "NOT IN REGISTER"
    collars["depth_m"] = collars["depth_map_m"]
    collars["depth_basis"] = np.where(collars["depth_map_m"].notna(), "map label", "unknown")
    for column in (
        "area",
        "occurrence",
        "profile",
        "picket",
        "analyses",
        "ocr_status",
        "register_note",
    ):
        collars[column] = ""
    collars["elevation_basis"] = np.where(collars["elevation_m"].notna(), "waypoint", "")
    if len(holes):
        by_number = holes.drop_duplicates("hole_number").set_index("hole_number")
        for index, record in collars.iterrows():
            number = record["hole_number"]
            if number not in by_number.index:
                continue
            hole = by_number.loc[number]
            collars.at[index, "hole_id"] = str(hole["hole_id"])
            collars.at[index, "register_status"] = "REGISTERED"
            if pd.notna(hole["depth_m"]):
                if (
                    pd.notna(record["depth_map_m"])
                    and abs(float(hole["depth_m"]) - float(record["depth_map_m"])) > 2.0
                ):
                    notes.append(
                        f"{hole['hole_id']}: register depth {float(hole['depth_m']):.1f} m, map label {float(record['depth_map_m']):.1f} m; the register is used"
                    )
                collars.at[index, "depth_m"] = float(hole["depth_m"])
                collars.at[index, "depth_basis"] = "register"
            for column, source in (
                ("area", "area"),
                ("occurrence", "occurrence"),
                ("profile", "profile"),
                ("picket", "picket"),
                ("analyses", "analyses"),
                ("ocr_status", "ocr_status"),
                ("register_note", "note"),
            ):
                value = hole.get(source)
                collars.at[index, column] = (
                    ""
                    if value is None or (isinstance(value, float) and math.isnan(value))
                    else str(value)
                )
        unlocated = sorted(set(by_number.index) - set(collars["hole_number"]))
        if unlocated:
            notes.append(
                f"{len(unlocated)} register hole(s) have no located collar and stay off the map: "
                + ", ".join(str(by_number.loc[n, "hole_id"]) for n in unlocated)
            )
    collars["lithology_intervals"] = 0
    collars["samples"] = 0
    for column, _element in ELEMENT_COLUMNS:
        collars[f"max_{column}"] = np.nan
    if len(lithology):
        counts = lithology.groupby("hole_number").size()
        collars["lithology_intervals"] = collars["hole_number"].map(counts).fillna(0).astype(int)
    if len(samples):
        counts = samples.groupby("hole_number").size()
        collars["samples"] = collars["hole_number"].map(counts).fillna(0).astype(int)
        for column, _element in ELEMENT_COLUMNS:
            if column in samples.columns:
                peak = samples.groupby("hole_number")[column].max()
                collars[f"max_{column}"] = collars["hole_number"].map(peak)
    collars["grade_summary"] = [grade_summary(record) for record in collars.to_dict("records")]
    return collars


def grade_summary(record) -> str:
    """``Cu 0.12 %, Mo 0.05 %, Ag 3 g/t``: the peak assay of each element the hole reported."""

    parts = []
    for column, element in ELEMENT_COLUMNS:
        value = record.get(f"max_{column}")
        if value is None or not (isinstance(value, int | float) and math.isfinite(float(value))):
            continue
        unit = "g/t" if column.endswith("_gpt") else "%"
        parts.append(f"{element} {float(value):.3g} {unit}")
    return ", ".join(parts)


def _pad_window(extent_xy, margin_m: float):
    xmin, ymin, xmax, ymax = (float(v) for v in extent_xy)
    return (xmin - margin_m, ymin - margin_m, xmax + margin_m, ymax + margin_m)


def _workings_window(frames, *, margin_m: float):
    """Bounding box (xmin, ymin, xmax, ymax) of the located workings plus a margin, or None."""

    boxes = [
        frame.total_bounds
        for frame in frames
        if frame is not None and len(frame) and not frame.geometry.is_empty.all()
    ]
    if not boxes:
        return None
    stacked = np.array(boxes, dtype=float)
    return (
        float(stacked[:, 0].min()) - margin_m,
        float(stacked[:, 1].min()) - margin_m,
        float(stacked[:, 2].max()) + margin_m,
        float(stacked[:, 3].max()) + margin_m,
    )


def _map_intersects(source: Path, epsg: int, window) -> bool:
    import rasterio
    from rasterio.warp import transform_bounds

    try:
        with rasterio.open(source) as dataset:
            if dataset.crs is None:
                return True
            left, bottom, right, top = transform_bounds(
                dataset.crs, f"EPSG:{epsg}", *dataset.bounds, densify_pts=5
            )
    except Exception:  # noqa: BLE001 - an unreadable map is reported by the warp, not here
        return True
    return not (right < window[0] or left > window[2] or top < window[1] or bottom > window[3])


def _derive_map(source: Path, target: Path, epsg: int, *, max_pixels: int) -> Path:
    """An 8-bit RGB copy of a georeferenced historical map in the target CRS, at most ``max_pixels`` wide."""

    import rasterio
    from rasterio.enums import ColorInterp, Resampling
    from rasterio.warp import calculate_default_transform, reproject

    with rasterio.open(source) as dataset:
        scale = max(1, int(math.ceil(max(dataset.width, dataset.height) / max_pixels)))
        width, height = dataset.width // scale, dataset.height // scale
        bands = min(dataset.count, 3)
        data = dataset.read(
            list(range(1, bands + 1)),
            out_shape=(bands, height, width),
            resampling=Resampling.average,
        )
        if bands == 1 and dataset.colormap(1) if dataset.count == 1 else False:
            colormap = dataset.colormap(1)
            lookup = np.array(
                [colormap.get(i, (0, 0, 0, 255))[:3] for i in range(256)], dtype=np.uint8
            )
            rgb = np.moveaxis(lookup[data[0].astype(int)], -1, 0)
        else:
            rgb = np.empty((3, height, width), dtype=np.uint8)
            for band in range(3):
                values = data[min(band, bands - 1)].astype(float)
                finite = values[np.isfinite(values)]
                low, high = np.percentile(finite, (0.5, 99.5)) if finite.size else (0.0, 1.0)
                rgb[band] = np.clip(
                    np.round((values - low) / max(high - low, 1e-9) * 255.0), 0, 255
                ).astype(np.uint8)
        src_transform = dataset.transform * dataset.transform.scale(
            dataset.width / width, dataset.height / height
        )
        dst_crs = rasterio.crs.CRS.from_epsg(epsg)
        dst_transform, dst_width, dst_height = calculate_default_transform(
            dataset.crs, dst_crs, width, height, *dataset.bounds
        )
        out = np.zeros((3, dst_height, dst_width), dtype=np.uint8)
        alpha = np.zeros((dst_height, dst_width), dtype=np.uint8)
        for band in range(3):
            reproject(
                rgb[band],
                out[band],
                src_transform=src_transform,
                src_crs=dataset.crs,
                dst_transform=dst_transform,
                dst_crs=dst_crs,
                resampling=Resampling.bilinear,
            )
        reproject(
            np.full((height, width), 255, dtype=np.uint8),
            alpha,
            src_transform=src_transform,
            src_crs=dataset.crs,
            dst_transform=dst_transform,
            dst_crs=dst_crs,
            resampling=Resampling.nearest,
        )
        profile = {
            "driver": "GTiff",
            "width": dst_width,
            "height": dst_height,
            "count": 4,
            "dtype": "uint8",
            "crs": dst_crs,
            "transform": dst_transform,
            "compress": "deflate",
            "photometric": "RGB",
            "tiled": True,
            "nodata": 0,
        }
        target.unlink(missing_ok=True)
        with rasterio.open(target, "w", **profile) as destination:
            destination.write(out, indexes=[1, 2, 3])
            destination.write(alpha, indexes=4)
            destination.colorinterp = (
                ColorInterp.red,
                ColorInterp.green,
                ColorInterp.blue,
                ColorInterp.alpha,
            )
            destination.update_tags(
                source=source.name,
                derived="downsampled 8-bit copy for display; the source remains the record",
            )
    return target


# --------------------------------------------------------------------------- read back


def load_historical_workings(directory: Path, prefix: str) -> HistoricalWorkings | None:
    """The support written beside a campaign, or None."""

    import fiona
    import geopandas as gpd
    import pandas as pd

    directory = Path(directory)
    geopackage = directory / f"{prefix}{HISTORICAL_SUFFIX}.gpkg"
    manifest = directory / f"{prefix}{HISTORICAL_SUFFIX}.json"
    if not geopackage.is_file():
        return None
    layers = set(fiona.listlayers(geopackage))

    def read(layer: str):
        return gpd.read_file(geopackage, layer=layer) if layer in layers else None

    def table(layer: str):
        return (
            pd.DataFrame(
                gpd.read_file(geopackage, layer=layer).drop(columns=["geometry"], errors="ignore")
            )
            if layer in layers
            else pd.DataFrame()
        )

    payload = json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else {}
    maps = tuple(
        (item["title"], directory / item["file"])
        for item in payload.get("maps", [])
        if (directory / item["file"]).is_file()
    )
    collars = read(COLLAR_LAYER)
    traces = read(TRACE_LAYER)
    return HistoricalWorkings(
        collars=collars if collars is not None else gpd.GeoDataFrame(geometry=[]),  # ty: ignore[no-matching-overload]
        traces=traces if traces is not None else gpd.GeoDataFrame(geometry=[]),  # ty: ignore[no-matching-overload]
        lithology=table(LITHOLOGY_TABLE),
        samples=table(SAMPLE_TABLE),
        trenches=read(TRENCH_LAYER),
        pits=read(PIT_LAYER),
        section_lines=read(SECTION_LAYER),
        maps=maps,
        geopackage=geopackage,
        manifest=manifest if manifest.is_file() else None,
        title=str(payload.get("title") or "Historical workings"),
        sources=tuple(payload.get("sources", [])),
        notes=tuple(payload.get("notes", [])),
    )


# --------------------------------------------------------------------------- views


def within(frame, bounds, margin_m: float = 0.0):
    """Rows whose geometry intersects ``bounds`` (xmin, ymin, xmax, ymax) grown by ``margin_m``."""

    if frame is None or not len(frame) or bounds is None:
        return frame
    from shapely.geometry import box

    xmin, ymin, xmax, ymax = (float(v) for v in bounds)
    window = box(xmin - margin_m, ymin - margin_m, xmax + margin_m, ymax + margin_m)
    return frame[frame.geometry.intersects(window)]


def scene_drillholes(
    support: HistoricalWorkings | None, bounds, margin_m: float = 500.0
) -> list[dict[str, Any]]:
    """Collar, toe and caption of every located hole within reach of the scene."""

    if support is None or not len(support.collars):
        return []
    frame = within(support.collars, bounds, margin_m)
    records = scene_hole_records(support)
    holes = []
    for record in frame.to_dict("records"):
        elevation = record.get("elevation_m")
        depth = record.get("depth_m")
        finite_depth = (
            depth is not None and isinstance(depth, int | float) and math.isfinite(float(depth))
        )
        finite_elevation = (
            elevation is not None
            and isinstance(elevation, int | float)
            and math.isfinite(float(elevation))
        )
        caption = f"{record['label']}" + (
            f" {float(depth):.0f} m" if finite_depth else " depth n/a"
        )
        detail = [
            record["hole_id"],
            f"{float(depth):.1f} m ({record.get('depth_basis', '')})"
            if finite_depth
            else "depth not recorded",
        ]
        year = _first_number(record.get("year"))
        if year is not None:
            detail.append(f"{year:.0f}")
        station = f"{_text(record.get('profile'))} {_text(record.get('picket'))}".strip()
        if station:
            detail.append(station)
        intervals = _first_number(record.get("lithology_intervals"))
        if intervals:
            samples = _first_number(record.get("samples")) or 0.0
            detail.append(f"{intervals:.0f} lithology intervals, {samples:.0f} samples")
        channels = records[str(record["hole_id"])]["assay_channels"]
        if channels:
            detail.append(
                "recorded maxima: "
                + ", ".join(
                    f"{channel['label']} {channel['maximum']:.4g} {channel['unit']}"
                    for channel in channels
                )
            )
        detail.append(_text(record.get("position_basis")))
        holes.append(
            {
                "id": record["hole_id"],
                "label": caption,
                "title": " | ".join(part for part in detail if part),
                "e": float(record["easting"]),
                "n": float(record["northing"]),
                "z": float(elevation) if finite_elevation else None,
                "depth_m": float(depth) if finite_depth else None,
                "kind": "historical",
                "position_basis": _text(record.get("position_basis")),
                "elevation_basis": _text(record.get("elevation_basis")),
                "path_basis": "Vertical display assumption; no downhole survey in the source register",
                "historical": records.get(str(record["hole_id"])),
            }
        )
    return holes


def scene_hole_records(support: HistoricalWorkings) -> dict[str, dict[str, Any]]:
    """Link exact hole IDs to source intervals and separate analytical channels for inspection."""

    import pandas as pd

    def clean(record, columns):
        result = {}
        for column in columns:
            value = record.get(column)
            if value is None or pd.isna(value):
                continue
            if isinstance(value, np.generic):
                value = value.item()
            if isinstance(value, float) and not math.isfinite(value):
                continue
            result[column] = value
        return result

    def grouped(frame):
        if frame is None or not len(frame):
            return {}
        columns = [c for c in frame.columns if c not in {"geometry", "hole_number", "hole_id"}]
        return {
            str(key): [clean(row, columns) for row in group.to_dict("records")]
            for key, group in frame.groupby("hole_id", sort=False)
        }

    samples, lithology = grouped(support.samples), grouped(support.lithology)
    names = {
        "cu": "Cu (copper)",
        "mo": "Mo (molybdenum)",
        "pb": "Pb (lead)",
        "zn": "Zn (zinc)",
        "w": "W (tungsten)",
        "au": "Au (gold)",
        "ag": "Ag (silver)",
    }
    units = {"pct": "%", "gpt": "g/t", "ppm": "ppm"}
    metadata = (
        "year",
        "area",
        "occurrence",
        "profile",
        "picket",
        "analyses",
        "register_status",
        "ocr_status",
        "register_note",
        "field_comment",
        "position_source",
        "register_source",
        "source_file",
        "depth_basis",
        "depth_note",
    )
    result = {}
    for collar in support.collars.to_dict("records"):
        key = str(collar["hole_id"])
        records = samples.get(key, [])
        channels: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for record in records:
            for column, value in record.items():
                base, _, suffix = column.rpartition("_")
                if suffix not in units or not isinstance(value, int | float):
                    continue
                symbol = base.removesuffix("_chem")
                label = names.get(symbol, symbol.upper())
                if base.endswith("_chem"):
                    label += " | chemical"
                # The converted register stores some WO3 results in w_pct. Keep that
                # source species separate; never relabel an oxide percentage as elemental W.
                source_heading = (
                    str(record.get("column_order", "")) + " " + str(record.get("ocr_raw", ""))
                )
                if column == "w_pct" and re.search(r"\bWO[3₃]\b", source_heading, re.I):
                    label = "WO3 (tungsten trioxide) | source label"
                channels.setdefault((column, label), []).append(record)
        summaries = []
        for (column, label), values in channels.items():
            peak = max(values, key=lambda row: row[column])
            summaries.append(
                {
                    "field": column,
                    "label": label,
                    "unit": units[column.rsplit("_", 1)[1]],
                    "records": len(values),
                    "minimum": min(row[column] for row in values),
                    "maximum": peak[column],
                    "peak": peak,
                    "peak_ties": sum(row[column] == peak[column] for row in values),
                }
            )
        result[key] = {
            "register": clean(collar, metadata),
            "assay_channels": summaries,
            "samples": records,
            "lithology": lithology.get(key, []),
            "unit_basis": "Units follow the imported register headings; source column order and raw transcription are retained. Chemical channels are separate. No unit conversion or interval compositing was applied.",
        }
    return result


def scene_overlays(
    support: HistoricalWorkings | None, bounds, margin_m: float = 500.0
) -> list[dict[str, Any]]:
    """Trenches, pits and the drill profile as one overlay set for the 3-D scene."""

    if support is None:
        return []
    classes = []
    rings: list[dict[str, Any]] = []

    def add(frame, key: str, label: str, colour, ring_of):
        if frame is None or not len(frame):
            return
        frame = within(frame, bounds, margin_m)
        count = 0
        for geometry in frame.geometry:
            for ring in ring_of(geometry):
                if len(ring) >= 2:
                    rings.append({"cls": key, "pts": [[float(x), float(y)] for x, y in ring]})
                    count += 1
        if count:
            classes.append({"key": key, "label": label, "colour": list(colour), "count": count})

    add(support.trenches, "trench", "Historical trench", (0.75, 0.45, 0.10), _polygon_rings)
    add(support.pits, "pit", "Historical pit", (0.90, 0.75, 0.20), lambda g: [_square(g, 6.0)])
    add(
        support.section_lines,
        "section",
        "Historical drill profile",
        (0.55, 0.55, 0.55),
        _line_rings,
    )
    if not rings:
        return []
    return [
        {"name": "Historical workings", "title": support.title, "classes": classes, "rings": rings}
    ]


def _polygon_rings(geometry):
    if geometry is None or geometry.is_empty:
        return []
    if geometry.geom_type == "Polygon":
        return [list(geometry.exterior.coords)]
    if geometry.geom_type == "MultiPolygon":
        return [list(part.exterior.coords) for part in geometry.geoms]
    return _line_rings(geometry)


def _line_rings(geometry):
    if geometry is None or geometry.is_empty:
        return []
    if geometry.geom_type == "LineString":
        return [[(x, y) for x, y, *_z in geometry.coords]]
    if geometry.geom_type == "MultiLineString":
        return [[(x, y) for x, y, *_z in part.coords] for part in geometry.geoms]
    return []


def _square(geometry, half: float):
    x, y = float(geometry.x), float(geometry.y)
    return [
        (x - half, y - half),
        (x + half, y - half),
        (x + half, y + half),
        (x - half, y + half),
        (x - half, y - half),
    ]


def nearest_holes(
    support: HistoricalWorkings | None, eastings, northings, *, radius_m: float = 300.0
):
    """For each query point, the nearest located hole within ``radius_m``: (label, distance, depth) or None."""

    results: list[tuple[str, float, float | None] | None] = []
    if support is None or not len(support.collars):
        return [None for _ in np.atleast_1d(eastings)]
    cx = support.collars["easting"].to_numpy(float)
    cy = support.collars["northing"].to_numpy(float)
    labels = support.collars["label"].astype(str).to_numpy()
    depths = support.collars["depth_m"].to_numpy(float)
    for e, n in zip(np.atleast_1d(eastings), np.atleast_1d(northings), strict=True):
        distance = np.hypot(cx - float(e), cy - float(n))
        index = int(distance.argmin())
        if distance[index] <= radius_m:
            depth = float(depths[index]) if math.isfinite(depths[index]) else None
            results.append((str(labels[index]), float(distance[index]), depth))
        else:
            results.append(None)
    return results
