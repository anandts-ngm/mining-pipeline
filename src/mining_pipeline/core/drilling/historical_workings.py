"""Historical drilling and workings from previous exploration, placed on today's magnetics.

A licence with a Soviet-era report behind it usually has three kinds of record of where the ground
was already tested: a borehole register (depths, lithology, assays, but positions only on the
old survey grid), a factual-material map that was later georeferenced and digitised into
collars, trenches and pits with modern coordinates, and the occasional GPS waypoint from a
field visit that found the old casing. This module joins declared report and hole identities and writes one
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
import warnings
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.drilling.register_readers import (
    _has_token as _has_token,
)
from mining_pipeline.core.drilling.register_readers import (
    _header_row as _header_row,
)
from mining_pipeline.core.drilling.register_readers import (
    _read_register as _read_register,
)
from mining_pipeline.core.drilling.register_readers import (
    _rename_by_position as _rename_by_position,
)
from mining_pipeline.core.drilling.register_readers import (
    _sheet_named as _sheet_named,
)
from mining_pipeline.core.drilling.register_readers import (
    hole_number as hole_number,
)

HISTORICAL_SUFFIX = "_Phase11_Historical_Workings_v01"
MAP_SUFFIX = "_Phase11_Historical_Map_{slug}_v01"
COLLAR_LAYER = "historical_collar"
TRACE_LAYER = "historical_trace"
TRENCH_LAYER = "historical_trench"
PIT_LAYER = "historical_pit"
SECTION_LAYER = "historical_section_line"
LITHOLOGY_TABLE = "historical_lithology"
SAMPLE_TABLE = "historical_sample"
HOLE_TABLE = "historical_hole"
PROVENANCE_TABLE = "source_provenance"
SOURCE_CATALOGUE_TABLE = "historical_source_catalogue"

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
#: Maximum map/GPS disagreement accepted after the source-qualified hole identity is proven.
WAYPOINT_SUPERSEDES_M = 100.0
CAVEAT = (
    "Historical workings: supplied digitised map positions and GPS waypoints, depths and geology "
    "from attributable historical registers. Unmeasured coordinate uncertainty, unspecified "
    "vertical references and unknown acquisition dates remain explicit. Vertical traces are "
    "display assumptions where no downhole survey was supplied. No historical value has been reinterpreted."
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
    holes: Any = None
    source_catalogue: Any = None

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
            "register_holes": self._count(self.holes),
            "maps": [title for title, _path in self.maps],
        }


# --------------------------------------------------------------------------- discovery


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
    from mining_pipeline.core.datasets.files import dataset_sha256

    return dataset_sha256(path)


def discover_sources(roots, *, registered_sources=(), notes=None) -> dict[str, list]:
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
        "csv": [],
    }
    explicit = {
        Path(record["path"]).resolve()
        for record in registered_sources
        if record.get("resolution_status") == "resolved"
        and record.get("path")
        and not record.get("input_record", {}).get("is_sidecar", False)
    }
    notes = notes if notes is not None else []
    candidates = dict.fromkeys(sorted(explicit), True)
    for root in roots:
        if root is None or not Path(root).is_dir():
            continue
        root = Path(root)
        for path in sorted(root.rglob("*")):
            if path.is_file():
                historical = bool(
                    _HISTORICAL_PATH.search((Path(root.name) / path.relative_to(root)).as_posix())
                )
                path = path.resolve()
                candidates[path] = candidates.get(path, False) or historical
    # The same package or scan often sits in several folders (field returns, archive
    # copies); bytes decide, so each is read once.
    digests: set[str] = set()
    for path, historical in candidates.items():
        if not path.is_file():
            if path in explicit:
                notes.append(f"registered historical input {path} disappeared before discovery")
            continue
        name = path.name
        if "_Phase11_" in name or name.startswith("~"):
            continue
        suffix = path.suffix.casefold()
        if suffix not in {".gpkg", ".shp", ".xlsx", ".xls", ".tif", ".tiff", ".csv"}:
            if path in explicit:
                notes.append(
                    f"registered historical input {path.name}: unsupported format {suffix}"
                )
            continue
        # A richer archive holds plenty that merely sounds historical: a conceptual 3-D
        # model with a drillhole-trace layer, this year's collars, candidate trenches from
        # an IP study. Previous exploration announces itself in the path, so require it.
        if not historical:
            continue
        digest = _file_digest(path)
        if digest in digests:
            continue
        digests.add(digest)
        previous = sum(map(len, found.values()))
        if suffix == ".gpkg":
            _classify_package(path, found)
        elif suffix == ".shp":
            if _has_token(path.stem, WAYPOINT_TOKENS):
                found["waypoints"].append((path, None))
            elif _has_token(path.stem, WELL_TOKENS):
                found["wells"].append((path, None))
            elif _has_token(path.stem, TRENCH_TOKENS):
                found["trenches"].append((path, None))
        elif suffix in {".xlsx", ".xls"} and (
            path in explicit or _has_token(path.stem, REGISTER_TOKENS)
        ):
            found["registers"].append(path)
        elif suffix == ".csv":
            found["csv"].append(path)
        elif suffix in {".tif", ".tiff"} and _georeferenced(path):
            found["maps"].append(path)
        if path in explicit and sum(map(len, found.values())) == previous:
            notes.append(
                f"registered historical input {path.name}: unsupported scientific schema or geometry"
            )
    return found


@dataclass(frozen=True)
class ConfiguredHistoricalSources:
    roots: tuple[Path, ...]
    records: tuple[dict[str, Any], ...]
    diagnostics: tuple[str, ...]


def configured_historical_sources(config) -> ConfiguredHistoricalSources:
    """Keep every selected register identity and diagnose unresolved source bindings."""
    from mining_pipeline.config import load_register
    from mining_pipeline.core.datasets.raw_guard import RawIntegrityError, resolve_registered_input

    archive = Path(config.raw_root).resolve()
    roots = set()
    records = []
    diagnostics = []
    if config.register_path.is_file():
        for record in load_register(config.register_path):
            if not _has_token(record.evidence_group, ("historical", "previous")):
                continue
            identity = {
                "kind": "registered historical input",
                "input_record": record.model_dump(mode="json"),
                "archive_root": str(archive),
                "register_path": str(config.register_path.resolve()),
                "file": record.filename,
                "path": None,
                "sha256": None,
            }
            try:
                path = resolve_registered_input(archive, record)
            except RawIntegrityError as exc:
                diagnostic = f"historical input {record.no} {record.filename}: ambiguous or invalid source binding: {exc}"
                diagnostics.append(diagnostic)
                records.append(
                    {
                        **identity,
                        "resolution_status": "ambiguous_or_invalid",
                        "diagnostic": diagnostic,
                    }
                )
                continue
            if path is None:
                expected = archive / record.relative_path if record.relative_path else archive
                diagnostic = f"historical input {record.no} {record.filename} missing from configured path: {expected}"
                diagnostics.append(diagnostic)
                records.append(
                    {
                        **identity,
                        "resolution_status": "missing",
                        "expected_path": str(expected),
                        "diagnostic": diagnostic,
                    }
                )
                continue
            records.append(
                {
                    **identity,
                    "path": str(path.resolve()),
                    "sha256": _file_digest(path),
                    "resolution_status": "resolved",
                }
            )
            container = next(
                (
                    parent
                    for parent in path.parents
                    if parent.name.casefold() == record.evidence_group.casefold()
                ),
                path.parent,
            )
            roots.add(container)
    else:
        diagnostics.append(f"historical input register missing: {config.register_path}")
    legacy = archive / "07_Previous_Exploration"
    if legacy.is_dir():
        roots.add(legacy)
    return ConfiguredHistoricalSources(tuple(sorted(roots)), tuple(records), tuple(diagnostics))


def configured_historical_roots(
    config, *, diagnostics: list[str] | None = None
) -> tuple[Path, ...]:
    """Compatibility view of resolved source roots with visible resolution diagnostics."""
    selection = configured_historical_sources(config)
    if diagnostics is not None:
        diagnostics.extend(selection.diagnostics)
    elif selection.diagnostics:
        warnings.warn("; ".join(selection.diagnostics), RuntimeWarning, stacklevel=2)
    return selection.roots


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


def read_register(path: Path, *, cache_root: Path | None = None, with_provenance: bool = False):
    from mining_pipeline.core.drilling.normalization import (
        historical_declaration,
        normalize_drilling,
    )

    data = normalize_drilling(Path(path), cache_root=cache_root)
    contract = data.scientific_contract(historical_declaration(data.tables, family=data.family))
    frames = tuple(
        data.frame_with_provenance(name).rename(
            columns={
                "_source_id": "normalization_source_id",
                "_source_record": "normalization_record",
            }
        )
        if with_provenance
        else data.frame(name)
        for name in ("holes", "lithology", "samples")
    )
    for frame in frames:
        frame.attrs["normalized_dataset"] = str(data.directory)
        frame.attrs["scientific_contract"] = contract.model_dump(mode="json")
        if with_provenance:
            frame["scientific_contract_fingerprint"] = contract.fingerprint()
    return frames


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
    source_crs: Mapping[str, str | int] | None = None,
    registered_sources: Sequence[Mapping[str, Any]] = (),
    source_diagnostics: Sequence[str] = (),
) -> HistoricalWorkings | None:
    """Publish a verified historical generation while preserving the previous one on failure."""
    import shutil
    from tempfile import TemporaryDirectory

    from mining_pipeline.core.datasets.directory_transaction import install_directory
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    output_dir = Path(output_dir).resolve()
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    owned = {f"{data_prefix}{HISTORICAL_SUFFIX}.{suffix}" for suffix in ("gpkg", "json")}

    def is_owned(name):
        return name in owned or bool(
            re.fullmatch(re.escape(data_prefix) + r"_Phase11_Historical_Map_.*_v01\.tif", name)
        )

    def snapshot(root):
        if not root.exists():
            return {}
        identities = {}
        for path in [root, *root.rglob("*")]:
            if path.is_symlink() or path.is_junction():
                raise ValueError("historical output contains a linked file or directory")
            identities[path.relative_to(root).as_posix()] = (
                sha256_file(path) if path.is_file() else "directory"
            )
        return identities

    previous = snapshot(output_dir)
    with TemporaryDirectory(dir=output_dir.parent, prefix=".historical-stage-") as temporary:
        staging = Path(temporary) / "products"
        staging.mkdir()
        if output_dir.is_dir():
            for existing in output_dir.iterdir():
                if is_owned(existing.name):
                    continue
                target = staging / existing.name
                if existing.is_dir():
                    shutil.copytree(existing, target)
                else:
                    shutil.copy2(existing, target)
        support = _build_historical_workings(
            tuple(roots),
            staging,
            data_prefix=data_prefix,
            target_epsg=target_epsg,
            terrain_of=terrain_of,
            max_map_pixels=max_map_pixels,
            extent_xy=extent_xy,
            source_crs=source_crs,
            registered_sources=registered_sources,
            source_diagnostics=source_diagnostics,
        )
        if support is None:
            return None

        def unchanged(root):
            if snapshot(root) != previous:
                raise ValueError("historical output changed during staged publication")

        install_directory(
            staging,
            output_dir,
            lambda root: _verify_historical_generation(root, data_prefix, target_epsg),
            validate_destination=unchanged,
        )
        return dataclasses.replace(
            support,
            geopackage=output_dir / support.geopackage.name if support.geopackage else None,
            manifest=output_dir / support.manifest.name if support.manifest else None,
            maps=tuple((title, output_dir / path.name) for title, path in support.maps),
        )


def _verify_historical_generation(directory: Path, prefix: str, epsg: int) -> None:
    from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value

    payload = json.loads(
        (directory / f"{prefix}{HISTORICAL_SUFFIX}.json").read_text(encoding="utf8")
    )
    for name, identity in payload["products"].items():
        if Path(name).name != name or sha256_file(directory / name) != identity["sha256"]:
            raise ValueError("historical product hash does not match its generation")
    if payload["generation_id"] != sha256_value(payload["products"]):
        raise ValueError("historical generation identity differs from its products")
    loaded = load_historical_workings(directory, prefix)
    if loaded is None or loaded.summary() != payload["summary"]:
        raise ValueError("historical product observations differ from their manifest")
    for frame in (
        loaded.collars,
        loaded.traces,
        loaded.trenches,
        loaded.pits,
        loaded.section_lines,
    ):
        if frame is not None and len(frame) and frame.crs.to_epsg() != epsg:
            raise ValueError("historical spatial product CRS differs from the consumed frame")


def _build_historical_workings(
    roots,
    output_dir: Path,
    *,
    data_prefix: str,
    target_epsg: int,
    terrain_of=None,
    max_map_pixels: int = 4000,
    extent_xy=None,
    source_crs: Mapping[str, str | int] | None = None,
    registered_sources: Sequence[Mapping[str, Any]] = (),
    source_diagnostics: Sequence[str] = (),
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

    from mining_pipeline.core.spatial import vector_io

    notes: list[str] = list(source_diagnostics)
    found = discover_sources(roots, registered_sources=registered_sources, notes=notes)
    if not any(found.values()) and not registered_sources and not source_diagnostics:
        return None
    sources: list[dict[str, Any]] = [dict(record) for record in registered_sources]
    register_tables: dict[str, list] = {"holes": [], "lithology": [], "samples": []}
    for register in found["registers"]:
        try:
            holes, lithology, samples = read_register(register, with_provenance=True)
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
                "path": str(register.resolve()),
                "sha256": _file_digest(register),
                "normalized_dataset": holes.attrs.get("normalized_dataset"),
                "scientific_contract": holes.attrs.get("scientific_contract"),
            }
        )
        for name, frame in zip(register_tables, (holes, lithology, samples), strict=True):
            if len(frame):
                register_tables[name].append(frame)
    from mining_pipeline.core.datasets.fingerprints import sha256_value
    from mining_pipeline.core.drilling.normalization import historical_csv_table

    catalogues = []
    for source in found["csv"]:
        bundle_id = sha256_value(
            sorted(_file_digest(path) for path in found["csv"] if path.parent == source.parent)
        )[:16]
        try:
            kind, frame = historical_csv_table(source, bundle_id=bundle_id)
        except (OSError, ValueError, KeyError) as exc:
            notes.append(f"historical CSV {source.name} skipped: {exc}")
            continue
        sources.append(
            {
                "file": source.name,
                "path": str(source.resolve()),
                "sha256": _file_digest(source),
                "kind": f"historical CSV {kind}",
                "records": len(frame),
                "normalized_dataset": frame.attrs.get("normalized_dataset"),
                "scientific_contract": frame.attrs.get("scientific_contract"),
            }
        )
        if kind in register_tables:
            register_tables[kind].append(frame)
        elif kind == "samples_and_lithology":
            register_tables["samples"].append(frame)
            register_tables["lithology"].append(frame)
        elif kind == "source_catalogue":
            catalogues.append(frame)
        else:
            notes.append(
                f"historical CSV {source.name}: unsupported scientific schema; normalized source table retained"
            )
    source_catalogue = pd.concat(catalogues, ignore_index=True) if catalogues else pd.DataFrame()
    holes, lithology, samples = (
        pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        for frames in register_tables.values()
    )

    def read_vector(path, layer):
        declarations = source_crs or {}
        resolved = str(path.resolve())
        declared = declarations.get(f"{resolved}:{layer}") if layer else None
        if declared is None:
            declared = declarations.get(resolved)
        frame = _read_vector(path, layer, target_epsg, source_crs=declared, notes=notes)
        sources.append(
            {
                "file": path.name,
                "path": resolved,
                "layer": layer,
                "sha256": _file_digest(path),
                "kind": "historical spatial input",
                "geometry_status": "located" if frame is not None else "withheld",
                "source_crs_declaration": declared,
                "normalized_dataset": frame.attrs.get("normalized_dataset")
                if frame is not None
                else None,
                "scientific_contract": frame.attrs.get("scientific_contract")
                if frame is not None
                else None,
                "source_scientific_contract": frame.attrs.get("source_scientific_contract")
                if frame is not None
                else None,
                "source_normalized_dataset": frame.attrs.get("source_normalized_dataset")
                if frame is not None
                else None,
            }
        )
        return frame

    report_label = ""
    collar_rows: list[dict[str, Any]] = []
    for path, layer in found["waypoints"]:
        frame = read_vector(path, layer)
        if frame is None:
            continue
        digest = _file_digest(path)
        for row_number, record in enumerate(frame.to_dict("records"), start=1):
            geometry = record["geometry"]
            if geometry is None or geometry.is_empty:
                continue
            label = str(record.get("Name") or record.get("name") or record.get("SAMPLE_ID") or "")
            number = hole_number(label)
            if number is None:
                continue
            depth = _first_number(record.get("Descript"), record.get("Depth"), record.get("depth"))
            elevation = geometry.z if geometry.has_z else _first_number(record.get("Elevation"))
            year = _first_number(record.get("Year"), record.get("year"))
            collar_rows.append(
                {
                    "hole_number": number,
                    "hole_id": record.get("hole_id") or label,
                    "report_id": _first_number(record.get("report"), record.get("REPORT")),
                    "label": label or f"C-{number}",
                    "easting": float(geometry.x),
                    "northing": float(geometry.y),
                    "elevation_m": elevation,
                    "depth_map_m": depth,
                    "area_map": str(record.get("Area") or ""),
                    "year": int(year) if year and year.is_integer() and year > 0 else None,
                    "position_basis": (
                        f"{year:.0f} " if year and year.is_integer() and year > 0 else ""
                    )
                    + "GPS waypoint at the historical collar",
                    "position_source": f"{path.name}" + (f":{layer}" if layer else ""),
                    "source_path": str(path.resolve()),
                    "source_layer": layer or "",
                    "source_record": row_number,
                    "source_sha256": digest,
                    **_spatial_provenance(record),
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
        frame = read_vector(path, layer)
        if frame is None:
            continue
        digest = _file_digest(path)
        for row_number, record in enumerate(frame.to_dict("records"), start=1):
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
                    "hole_id": record.get("hole_id") or label,
                    "report_id": report,
                    "label": label,
                    "easting": float(geometry.x),
                    "northing": float(geometry.y),
                    "elevation_m": geometry.z if geometry.has_z else None,
                    "depth_map_m": _first_number(record.get("Depth")),
                    "area_map": str(record.get("Area") or ""),
                    "year": int(year) if year and year > 0 else None,
                    "position_basis": "digitised from the georeferenced report map",
                    "position_source": f"{path.name}" + (f":{layer}" if layer else ""),
                    "source_path": str(path.resolve()),
                    "source_layer": layer or "",
                    "source_record": row_number,
                    "source_sha256": digest,
                    **_spatial_provenance(record),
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
    reports = {
        match[1]
        for identity in (list(collars.get("hole_id", [])) + list(holes.get("hole_id", [])))
        if (match := re.fullmatch(r"DH-(\d+)-\d+", str(identity)))
    }
    if len(reports) == 1:
        report_label = next(iter(reports))
    elif len(reports) > 1:
        report_label = "historical"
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
        fill = missing & np.isfinite(ground)
        collars.loc[fill, "elevation_m"] = ground[fill]
        collars.loc[fill, "elevation_basis"] = "DEM at the collar"
        if np.any(missing & ~np.isfinite(ground)):
            notes.append(
                "DEM has no valid elevation at some historical collars; elevations withheld"
            )
    trenches = _concat_layers(
        found["trenches"],
        target_epsg,
        ("TR_ID", "trench_id", "id"),
        "trench_id",
        ("LONG_m", "length_m"),
        "length_m",
        reader=read_vector,
    )
    pits = _concat_layers(
        found["pits"],
        target_epsg,
        ("SAMPLE_ID", "pit_id", "id"),
        "pit_id",
        ("Depth", "depth_m"),
        "depth_m",
        reader=read_vector,
    )
    sections = _concat_layers(
        found["sections"],
        target_epsg,
        ("Id", "id", "name"),
        "section_id",
        (),
        None,
        reader=read_vector,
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
        if record.get("position_status") == "conflicting_positions":
            continue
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
                "scientific_role": "display assumption",
                "vertical_reference": record.get("vertical_reference", "unspecified"),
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
    if len(holes):
        vector_io.write_attribute_table(holes.astype({"hole_id": str}), geopackage, HOLE_TABLE)
    if len(source_catalogue):
        vector_io.write_attribute_table(source_catalogue, geopackage, SOURCE_CATALOGUE_TABLE)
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
    selected_maps = []
    for path in found["maps"]:
        if window is not None and not _map_intersects(path, target_epsg, window):
            notes.append(f"map {path.name} lies beyond 3 km of the located workings; skipped")
            continue
        selected_maps.append(path)
    stems = {
        path: re.sub(r"[^A-Za-z0-9]+", "_", path.stem).strip("_") or "Map" for path in selected_maps
    }
    counts = Counter(stem.casefold() for stem in stems.values())
    names = {
        path: f"{stem}_{_file_digest(path)[:16]}" if counts[stem.casefold()] > 1 else stem
        for path, stem in stems.items()
    }
    if len({name.casefold() for name in names.values()}) != len(names):
        raise ValueError("distinct historical maps resolve to the same output basename")
    for path in selected_maps:
        slug = re.sub(
            r"[^A-Za-z0-9]+",
            "_",
            path.parent.name
            if path.parent.name and path.parent not in {Path(r) for r in roots if r}
            else path.stem,
        ).strip("_")
        target = output_dir / f"{data_prefix}{MAP_SUFFIX.format(slug=names[path])}.tif"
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
        holes=holes,
        source_catalogue=source_catalogue,
    )
    manifest = output_dir / f"{data_prefix}{HISTORICAL_SUFFIX}.json"
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    products = {path.name: {"sha256": sha256_file(path)} for path in support.outputs}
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
                    "holes": HOLE_TABLE,
                    "source_catalogue": SOURCE_CATALOGUE_TABLE,
                },
                "maps": [{"title": t, "file": p.name} for t, p in maps],
                "summary": support.summary(),
                "sources": sources,
                "notes": notes,
                "caveat": CAVEAT,
                "products": products,
                "generation_id": sha256_value(products),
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


def _spatial_provenance(record):
    return {
        name: record.get(name)
        for name in (
            "source_crs",
            "source_crs_basis",
            "source_x",
            "source_y",
            "source_z",
            "source_geometry_wkb",
            "source_attributes",
            "vertical_reference",
            "position_uncertainty_m",
            "scientific_role",
            "scientific_contract_fingerprint",
            "source_scientific_contract_fingerprint",
            "normalization_source_id",
            "normalization_record",
        )
    }


def _read_vector(path: Path, layer: str | None, epsg: int, *, source_crs=None, notes=None):
    import pandas as pd
    from pyproj import CRS

    from mining_pipeline.core.datasets.normalized_data import normalize, require_columns
    from mining_pipeline.core.datasets.scientific_contract import (
        QualityDeclaration,
        ScientificDeclaration,
        SpatialDeclaration,
    )
    from mining_pipeline.core.datasets.tabular_normalization import normalize_table, table_frame

    notes = notes if notes is not None else []
    label = f"{path.name}" + (f":{layer}" if layer else "")

    try:
        data = normalize_table(
            path,
            family="historical_workings_spatial",
            declaration={"layer": layer, "source_crs": source_crs},
            required_columns=set(),
        )
        frame = table_frame(data)
    except Exception as exc:  # noqa: BLE001 - preserve independent sources after a parse failure
        notes.append(f"spatial source {label} skipped: {exc}")
        return None
    if frame.empty or not hasattr(frame, "geometry"):
        return None
    frame["source_attributes"] = [
        json.dumps(record, ensure_ascii=False)
        for record in json.loads(
            frame.drop(columns=[frame.geometry.name]).to_json(
                orient="records", force_ascii=False, date_format="iso"
            )
        )
    ]
    frame["source_geometry_wkb"] = frame.geometry.to_wkb(hex=True)
    if "vertical_reference" not in frame:
        frame["vertical_reference"] = "unspecified"
    if "position_uncertainty_m" not in frame:
        frame["position_uncertainty_m"] = None
    frame["scientific_role"] = "observation"
    if frame.crs is None:
        if source_crs is None:
            notes.append(f"spatial source {label} has no source CRS; geometry withheld")
            return None
        frame = frame.set_crs(CRS.from_user_input(source_crs))
        basis = "explicit declaration"
    else:
        if source_crs is not None and frame.crs != CRS.from_user_input(source_crs):
            raise ValueError(f"spatial source {label}: explicit source CRS conflicts with file CRS")
        basis = "source metadata"
    frame["source_crs"] = frame.crs.to_wkt()
    frame["source_crs_basis"] = basis
    unit = frame.crs.axis_info[0].unit_name if frame.crs.axis_info else None
    declaration = ScientificDeclaration(
        family=data.family,
        representation="vector",
        evidence_kind="observation",
        spatial=SpatialDeclaration(
            source_crs=frame.crs.to_wkt(),
            processing_crs=frame.crs.to_wkt(),
            coordinate_convention="geometry x,y in the original source coordinate order",
            horizontal_unit=unit,
            support_kind="point"
            if frame.geometry.geom_type.str.contains("Point").all()
            else "surface",
        ),
        quality=QualityDeclaration(
            support_status="recorded",
            decision_qualification="diagnostic_only",
            limitations=(
                "Native source geometry and attributes retained; coordinate uncertainty, vertical datum and acquisition time are unrecorded unless explicitly supplied",
                "Transport record ordinal is not an original source feature ID",
            ),
        ),
    )
    contract = data.scientific_contract(declaration)
    native = data.frame_with_provenance("records")
    frame["normalization_source_id"] = native["_source_id"]
    frame["normalization_record"] = native["_source_record"]
    frame["source_scientific_contract_fingerprint"] = contract.fingerprint()
    for name, coordinate in (("source_x", "x"), ("source_y", "y"), ("source_z", "z")):
        frame[name] = [
            getattr(geometry, coordinate)
            if geometry is not None
            and geometry.geom_type == "Point"
            and not geometry.is_empty
            and (coordinate != "z" or geometry.has_z)
            else None
            for geometry in frame.geometry
        ]
    native_crs = frame.crs
    if frame.crs.to_epsg() != epsg:
        frame = frame.to_crs(epsg=epsg)
    consumed_declaration = ScientificDeclaration(
        family="historical_workings_spatial_consumed",
        representation="vector",
        evidence_kind="derived",
        spatial=SpatialDeclaration(
            source_crs=native_crs.to_wkt(),
            processing_crs=frame.crs.to_wkt(),
            horizontal_unit=frame.crs.axis_info[0].unit_name if frame.crs.axis_info else None,
            coordinate_convention="XY; source native coordinates and geometry retained separately",
            support_kind=declaration.spatial.support_kind,
        ),
        quality=declaration.quality,
    )

    def read_consumed():
        geometry_column = frame.geometry.name
        records = pd.DataFrame(frame.drop(columns=[geometry_column]))
        records[geometry_column] = frame.geometry.to_wkb()
        records.attrs = {}
        return {"records": records}, {
            "source_crs_wkt": frame.crs.to_wkt(),
            "geometry_column": geometry_column,
            "geometry_encoding": "WKB",
            "source_scientific_contract": contract.model_dump(mode="json"),
            "source_normalized_dataset": str(data.directory),
        }

    consumed = normalize(
        path,
        family=consumed_declaration.family,
        reader=read_consumed,
        validator=lambda result: require_columns(
            result.tables["records"], {"source_geometry_wkb", "source_crs"}, "records"
        ),
        code_paths=[Path(__file__)],
        parameters={
            "layer": layer,
            "source_contract_fingerprint": contract.fingerprint(),
            "target_crs": frame.crs.to_wkt(),
            "operation": "pyproj via GeoDataFrame.to_crs; original source coordinates retained separately; no vertical datum declared",
            "source_crs_basis": basis,
        },
    )
    if consumed.manifest["dependency"]["source_id"] != data.manifest["dependency"]["source_id"]:
        raise ValueError(
            f"spatial source {label} changed between native and consumed normalization"
        )
    consumed_contract = consumed.scientific_contract(consumed_declaration)
    result = table_frame(consumed)
    result["scientific_contract_fingerprint"] = consumed_contract.fingerprint()
    result.attrs["scientific_contract"] = consumed_contract.model_dump(mode="json")
    result.attrs["source_scientific_contract"] = contract.model_dump(mode="json")
    result.attrs["source_normalized_dataset"] = str(data.directory)
    return result


def _concat_layers(
    entries, epsg: int, id_fields, id_name: str, size_fields, size_name, *, reader=None
):
    import geopandas as gpd
    import pandas as pd

    frames = []
    for path, layer in entries:
        frame = reader(path, layer) if reader is not None else _read_vector(path, layer, epsg)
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
        out["source_path"] = str(path.resolve())
        out["source_sha256"] = _file_digest(path)
        out["source_layer"] = layer or ""
        out["source_record"] = np.arange(1, len(frame) + 1)
        out["source_crs"] = frame["source_crs"]
        out["source_crs_basis"] = frame["source_crs_basis"]
        out = out[out.geometry.apply(lambda g: g is not None and not g.is_empty).to_numpy(bool)]
        frames.append(out)
    if not frames:
        return None
    return gpd.GeoDataFrame(
        pd.concat(frames, ignore_index=True), geometry="geometry", crs=f"EPSG:{epsg}"
    )  # ty: ignore[no-matching-overload]


def _collar_identity(record):
    from mining_pipeline.core.datasets.fingerprints import sha256_value

    declared = _text(record.get("hole_id")).strip().upper()
    match = re.fullmatch(r"DH-(.+)-(\d+)", declared)
    report = _first_number(record.get("report_id"), record.get("report"), record.get("REPORT"))
    if match:
        if report and report > 0 and match[1] != f"{report:.0f}":
            raise ValueError("collar hole ID disagrees with its declared report")
        if int(match[2]) != int(record["hole_number"]):
            raise ValueError("collar hole ID disagrees with its recorded hole number")
        return declared, "declared hole ID"
    if report and report > 0:
        return f"DH-{report:.0f}-{int(record['hole_number'])}", "declared report and hole number"
    source = (
        _text(record.get("source_sha256"))
        or _text(record.get("source_path"))
        or _text(record.get("position_source"))
    )
    identity = sha256_value({"source": source, "layer": _text(record.get("source_layer"))})[:16]
    return (
        f"DH-SOURCE{identity.upper()}-{int(record['hole_number'])}",
        "source-qualified; report unverified",
    )


def _resolve_collars(rows, notes: list[str]):
    """Resolve positions only within a proven hole identity, retaining every source record."""
    import pandas as pd

    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    identities = [_collar_identity(record) for record in frame.to_dict("records")]
    frame["hole_id"] = [identity for identity, _ in identities]
    frame["identity_basis"] = [basis for _, basis in identities]
    unverified = frame.identity_basis.eq("source-qualified; report unverified").sum()
    if unverified:
        notes.append(
            f"{unverified} collar record(s) lack a declared report identity; retained with "
            "source-qualified IDs without assuming a register association"
        )
    resolved = []
    for identity, group in frame.groupby("hole_id", sort=True):
        ordered = group.sort_values("precedence", kind="stable")
        best = ordered[ordered.precedence.eq(ordered.precedence.min())]
        coordinate_columns = [c for c in ("easting", "northing", "elevation_m") if c in best]
        best = best.drop_duplicates(coordinate_columns)
        selected = best.iloc[0]
        displacement = np.hypot(
            group.easting - selected.easting, group.northing - selected.northing
        )
        superseded = group.precedence.gt(selected.precedence)
        replacement = selected.precedence == 0 and superseded.any()
        conflict = len(best) > 1 or (replacement and displacement.max() > WAYPOINT_SUPERSEDES_M)
        if conflict:
            kept = ordered.drop_duplicates(coordinate_columns)
            status = "conflicting_positions"
            notes.append(
                f"{identity}: {len(kept)} conflicting collar positions retained; no position selected"
            )
        else:
            kept = best.iloc[:1]
            status = "measured_replacement" if replacement else "consistent_position"
            if replacement:
                notes.append(
                    f"{identity}: digitised position superseded by GPS waypoint {selected['label']}; "
                    f"maximum displacement {displacement.max():.1f} m; both source records retained"
                )
        provenance = group.drop(columns=["geometry"], errors="ignore").to_json(orient="records")
        for record in kept.to_dict("records"):
            record["position_records"] = provenance
            record["position_status"] = status
            record["duplicate_position"] = bool(conflict)
            resolved.append(record)
    return pd.DataFrame(resolved).reset_index(drop=True)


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
    if "hole_id" not in collars:
        collars["hole_id"] = pd.Series(dtype="object")
    collars["register_status"] = "NOT IN REGISTER"
    collars["register_records"] = "[]"
    collars["register_source"] = ""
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
        by_identity = dict(iter(holes.groupby("hole_id", sort=False)))
        for index, record in collars.iterrows():
            identity = record["hole_id"]
            if identity not in by_identity:
                continue
            records = by_identity[identity]
            collars.at[index, "register_records"] = records.to_json(orient="records")
            collars.at[index, "register_source"] = "; ".join(
                sorted(set(records.get("source_file", pd.Series(dtype="str")).dropna().astype(str)))
            )
            collars.at[index, "register_status"] = "REGISTERED"
            depths = pd.to_numeric(records["depth_m"], errors="coerce")
            depths = depths[np.isfinite(depths) & depths.ge(0)].unique()
            if len(depths) > 1:
                collars.at[index, "register_status"] = "CONFLICTING REGISTER RECORDS"
                collars.at[index, "depth_m"] = np.nan
                collars.at[index, "depth_basis"] = "conflicting register depths; no depth selected"
                notes.append(
                    f"{identity}: conflicting register depths {sorted(depths)}; all source records retained"
                )
            elif len(depths) == 1:
                depth = float(depths[0])
                if (
                    pd.notna(record["depth_map_m"])
                    and abs(depth - float(record["depth_map_m"])) > 2.0
                ):
                    notes.append(
                        f"{identity}: register depth {depth:.1f} m, map label {float(record['depth_map_m']):.1f} m; the register is used"
                    )
                collars.at[index, "depth_m"] = depth
                collars.at[index, "depth_basis"] = "register"
            else:
                collars.at[index, "register_status"] = "INVALID REGISTER DEPTH"
            for column, source in (
                ("area", "area"),
                ("occurrence", "occurrence"),
                ("profile", "profile"),
                ("picket", "picket"),
                ("analyses", "analyses"),
                ("ocr_status", "ocr_status"),
                ("register_note", "note"),
            ):
                values = (
                    records.get(source, pd.Series(dtype="object")).dropna().astype(str).unique()
                )
                collars.at[index, column] = values[0] if len(values) == 1 else ""
        unlocated = sorted(set(by_identity) - set(collars["hole_id"]))
        if unlocated:
            notes.append(
                f"{len(unlocated)} register hole(s) have no located collar and stay off the map: "
                + ", ".join(str(identity) for identity in unlocated)
            )
    collars["lithology_intervals"] = 0
    collars["samples"] = 0
    for column, _element in ELEMENT_COLUMNS:
        collars[f"max_{column}"] = np.nan
    if len(lithology):
        counts = lithology.groupby("hole_id").size()
        collars["lithology_intervals"] = collars["hole_id"].map(counts).fillna(0).astype(int)
    if len(samples):
        counts = samples.groupby("hole_id").size()
        collars["samples"] = collars["hole_id"].map(counts).fillna(0).astype(int)
        for column, _element in ELEMENT_COLUMNS:
            if column in samples.columns:
                peak = samples.groupby("hole_id")[column].max()
                collars[f"max_{column}"] = collars["hole_id"].map(peak)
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

    if max_pixels < 1:
        raise ValueError("max_map_pixels must be positive")
    with rasterio.open(source) as dataset:
        scale = max(1, int(math.ceil(max(dataset.width, dataset.height) / max_pixels)))
        width, height = max(1, dataset.width // scale), max(1, dataset.height // scale)
        bands = min(dataset.count, 3)
        data = dataset.read(
            list(range(1, bands + 1)),
            out_shape=(bands, height, width),
            resampling=Resampling.average,
        )
        valid = dataset.dataset_mask(out_shape=(height, width), resampling=Resampling.nearest) > 0
        colormap = None
        if dataset.count == 1 and dataset.colorinterp[0] == ColorInterp.palette:
            colormap = dataset.colormap(1)
        if colormap:
            lookup = np.array(
                [colormap.get(i, (0, 0, 0, 255))[:3] for i in range(max(colormap) + 1)],
                dtype=np.uint8,
            )
            indices = np.where(valid, data[0], 0).astype(int)
            rgb = np.moveaxis(lookup[indices], -1, 0)
        else:
            rgb = np.empty((3, height, width), dtype=np.uint8)
            for band in range(3):
                values = data[min(band, bands - 1)].astype(float)
                finite = values[valid & np.isfinite(values)]
                low, high = np.percentile(finite, (0.5, 99.5)) if finite.size else (0.0, 1.0)
                rgb[band] = np.where(
                    valid & np.isfinite(values),
                    np.clip(np.round((values - low) / max(high - low, 1e-9) * 255.0), 0, 255),
                    0,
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
                np.where(valid, rgb[band].astype(np.float32), np.nan),
                out[band],
                src_transform=src_transform,
                src_crs=dataset.crs,
                dst_transform=dst_transform,
                dst_crs=dst_crs,
                resampling=Resampling.bilinear,
                src_nodata=np.nan,
                dst_nodata=0,
            )
        reproject(
            valid.astype(np.uint8) * 255,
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
                source_sha256=_file_digest(source),
                source_crs=dataset.crs.to_wkt(),
                source_transform=json.dumps(tuple(dataset.transform)),
                validity="source dataset mask; nearest resampling for alpha",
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
        holes=table(HOLE_TABLE),
        source_catalogue=table(SOURCE_CATALOGUE_TABLE),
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
        "source_crs",
        "source_crs_basis",
        "source_x",
        "source_y",
        "source_z",
        "source_path",
        "source_layer",
        "source_record",
        "source_sha256",
        "source_geometry_wkb",
        "source_attributes",
        "position_records",
        "register_records",
        "vertical_reference",
        "position_uncertainty_m",
        "scientific_role",
        "scientific_contract_fingerprint",
        "source_scientific_contract_fingerprint",
        "normalization_source_id",
        "normalization_record",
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
