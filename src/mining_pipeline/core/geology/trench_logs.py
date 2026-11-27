"""Trench logs of every layout read into one form: per trench its line, its dug stretches and its
logged intervals.

Trenches are logged in several layouts: QField wall panels a phone records panel by panel, and
hand-drawn channel logs digitised into GeoPackages whose layers and field names differ from one
file to the next. Each layout is declared as data, in the methodology's ``trench_log_layouts.json``
(:class:`Layout`): the layers a file must hold, found by a pattern on their names and the fields
they carry, and which of their fields give each column of the trench log. A file whose layers
match no layout, or more than one, is refused with the reason, and the other files are read.

Every trench becomes one :class:`LoggedTrench`:

- its line, chainage 0 at its first point and metres along it, fitted to where its positioned
  records lie at their chainage (``trench_panels.fit_centreline``): the interval polygons of a
  digitised floor strip, or the GPS points of the wall panels;
- its stretches, each with the dug depth and the floor width where the log records them;
- its intervals: lithology (code and name), alteration and mineralisation with their intensity,
  veins (thickness, dip direction and dip) and structures (attitudes), each with the file, layer
  and row it came from;
- its georeference: as the source declares it (``measured``, or ``unverified`` for a drawing
  placed by hand), with a position uncertainty estimated from the file's own check points (the
  recorded positions of the trench's ends, compared with where its drawing puts them) or, for
  GPS-located panels, from the fix's uncertainty and the line's fit, and none where a drawing
  holds no check point.

Attitudes are turned to grid north by what the source declares they were measured from
(``attitudes.azimuth_correction``). :func:`measured_planes` lists every measured plane once, in
the form the structure declaration reads (``structures.read_measurements``), and
:func:`as_trench_log` gives a trench in the form of the historical interval tables
(``trench_tables.TrenchLog``), which a drill calculation's structural source reads.
"""

from __future__ import annotations

import fnmatch
import math
import re
import shutil
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Self

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.geology.attitudes import (
    TYPES,
    AzimuthReference,
    azimuth_correction,
    plane_strike,
)

__all__ = [
    "INTERVAL_COLUMNS",
    "KINDS",
    "LAYOUTS",
    "PLANE_COLUMNS",
    "STRETCH_COLUMNS",
    "Layout",
    "LayoutContract",
    "LoggedTrench",
    "TrenchLogRead",
    "TrenchLogSource",
    "as_trench_log",
    "load_layouts",
    "measured_planes",
    "read_trench_logs",
    "source_files",
    "source_paths",
]

#: The methodology resource declaring the layouts.
LAYOUTS = "trench_log_layouts.json"
#: The kinds of logged interval, in the order a trench's details list them.
KINDS = ("lithology", "alteration", "mineralisation", "vein", "structure")
_TABLE_KINDS = (*KINDS, "stretch", "check")
_NUMBERS = frozenset(
    {"from_m", "to_m", "at_m", "thickness_m", "dip_direction_deg", "dip_deg", "depth_m",
     "width_m", "easting", "northing", "difference_m", "top_m", "base_m"}
)  # fmt: skip
#: The numbers read as recorded; a chainage is read with the leg its letters may name.
_MEASURES = _NUMBERS - {"from_m", "to_m", "at_m"}
_TEXTS = frozenset({"trench_id", "code", "name", "intensity", "thickness", "wall", "description"})
INTERVAL_COLUMNS = (
    "trench_id", "kind", "from_m", "to_m", "code", "name", "intensity", "thickness",
    "thickness_m", "structure_type", "recorded_dip_direction", "dip_direction_deg", "dip_deg",
    "attitude_check", "wall", "top_m", "base_m", "description", "source_file", "source_layer",
    "source_row",
)  # fmt: skip
STRETCH_COLUMNS = (
    "trench_id", "from_m", "to_m", "depth_m", "width_m", "wall", "description", "source_file",
    "source_layer", "source_row",
)  # fmt: skip
PLANE_COLUMNS = (
    "trench_id", "kind", "structure_type", "code", "name", "chainage_m", "easting", "northing",
    "dip_direction_deg", "dip_deg", "strike_deg", "recorded_dip_direction", "azimuth_correction_deg",
    "georeference", "position_sd_m", "source_title", "source_file", "source_layer", "source_row",
)  # fmt: skip
#: How close a structural point's chainage and attitude must be to a vein's to be that vein's own
#: reading. A digitised log lists every drawn attitude among its structural points, veins
#: included, so each vein's attitude is written twice: on the vein and on its point.
_SAME_READING_M = 0.1
_SAME_READING_DEG = 1.0
_LEG = re.compile(r"^\s*(-?\d+(?:[.,]\d+)?)\s*([A-Za-z]*)\s*$")


class Join(BaseModel):
    """Another layer of the same file whose fields a table reads as ``join.<field>``: the row of
    ``layer`` whose ``right`` field equals this table's ``left`` field."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    layer: str = Field(min_length=1)
    left: str = Field(min_length=1)
    right: str = Field(min_length=1)


class CodeList(BaseModel):
    """A layer of the same file naming each code: the name of a row is the ``name`` of the code
    list row whose ``code`` is the row's code, where the row records no name of its own."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    layer: str = Field(min_length=1)
    code: str = Field(min_length=1)
    name: str = Field(min_length=1)


class TableMapping(BaseModel):
    """One kind of record a layout reads from one layer.

    ``layer`` is a pattern on the layer's name (case and surrounding spaces ignored); the layer
    must also hold every field ``columns`` needs. A list of patterns is tried in order and the
    first that names a layer holding those fields is read, for a file that keeps the same records
    in several layers (one per drawing scale, say). Each column names a field, or a list of fields
    of which a row's value is the first holding one, optional where the list ends in null.
    ``where`` keeps and ``exclude`` drops the rows whose field holds one of the values. A
    ``multiple`` code holds a set of codes (``{"SIL","SER"}``), one interval each. ``types``
    names the structure type of each code. A check point is compared with where the log places
    the chainage it records (``at_m``), or, where it records none, the end of the trench its code
    stands for (``stands_for``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal[
        "lithology", "alteration", "mineralisation", "vein", "structure", "stretch", "check"
    ]
    layer: str | tuple[str, ...]
    columns: dict[str, str | tuple[str | None, ...]]
    required: bool = True
    where: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    exclude: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    join: Join | None = None
    names: CodeList | None = None
    multiple: bool = False
    types: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    stands_for: dict[str, Literal["start", "end"]] = Field(default_factory=dict)

    @property
    def patterns(self) -> tuple[str, ...]:
        return (self.layer,) if isinstance(self.layer, str) else self.layer

    @model_validator(mode="after")
    def _declared_columns(self) -> Self:
        if not self.patterns or not all(self.patterns):
            raise ValueError(f"{self.kind} table: an empty layer pattern {self.layer!r}")
        unknown = sorted(set(self.columns) - _NUMBERS - _TEXTS)
        if unknown:
            raise ValueError(f"{self.kind} table {self.layer!r}: unknown columns {unknown}")
        for name, fields in self.columns.items():
            listed = (fields,) if isinstance(fields, str) else fields
            if not listed or any(item is None for item in listed[:-1]) or listed == (None,):
                raise ValueError(f"{self.layer!r}: column {name} names no field")
            if self.join is None and any(str(item).startswith("join.") for item in listed if item):
                raise ValueError(f"{self.layer!r}: column {name} reads a join it does not declare")
        chained = {"from_m", "to_m"} <= set(self.columns) or "at_m" in self.columns
        if self.kind != "check" and not chained:
            raise ValueError(f"{self.layer!r}: a {self.kind} table needs from_m and to_m, or at_m")
        if self.kind in KINDS and "code" not in self.columns:
            raise ValueError(f"{self.layer!r}: a {self.kind} table needs its code")
        if self.kind == "check" and not ({"easting", "northing", "code"} <= set(self.columns)):
            raise ValueError(f"{self.layer!r}: a check table needs code, easting and northing")
        if self.kind != "check" and self.stands_for:
            raise ValueError(f"{self.layer!r}: stands_for belongs to a check table")
        if self.kind == "check" and not (self.stands_for or "at_m" in self.columns):
            raise ValueError(
                f"{self.layer!r}: a check table needs the chainage its points record (at_m) or "
                "the end of the trench each code stands for (stands_for)"
            )
        undeclared = sorted(set(self.types) - set(TYPES))
        if undeclared:
            raise ValueError(f"{self.layer!r}: structure types {undeclared} are not {TYPES}")
        return self


class Placement(BaseModel):
    """How a layout's trenches are placed: their lines fitted to the polygons of their intervals
    or to the points of their stretches by chainage, a record farther than
    ``maximum_residual_m`` from its chainage left out; ``position_sd_m`` is the uncertainty of
    the positions the layout records (a GPS fix), none where the files' check points say it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    fit: Literal["intervals", "stretches"]
    maximum_residual_m: float = Field(gt=0)
    position_sd_m: float | None = Field(default=None, ge=0)
    basis: str = Field(min_length=1)


class Layout(BaseModel):
    """One layout of trench log. ``merge`` names the identifier (``<merge>_id``) by which the
    copies of one record in several returns are merged (QField's rules,
    ``field_mapping._deduplicate``); ``walls`` names each recorded wall's side, left or right
    looking along the chainage; with ``chainage_legs`` a chainage written with letters after its
    number (``26W``) belongs to a leg of the trench of its own; ``missing_values`` are the
    numbers a layout writes where it has none. A layout whose files log one trench each and name
    it only in the file's name declares ``file_trench_id``, a regular expression whose first
    group, found in the file's name, is the id of every row the file's tables give none."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    merge: str | None = None
    walls: dict[str, Literal["left", "right", "both"]] = Field(default_factory=dict)
    chainage_legs: bool = False
    missing_values: tuple[float, ...] = ()
    file_trench_id: str | None = None
    placement: Placement
    tables: tuple[TableMapping, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _file_trench_id(self) -> Self:
        if self.file_trench_id is not None and re.compile(self.file_trench_id).groups < 1:
            raise ValueError(f"{self.name}: file_trench_id needs a group that captures the id")
        return self


class LayoutContract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    format_version: Literal["1.0.0"]
    description: str = Field(min_length=1)
    layouts: tuple[Layout, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_names(self) -> Self:
        names = Counter(layout.name for layout in self.layouts)
        repeated = sorted(name for name, count in names.items() if count > 1)
        if repeated:
            raise ValueError(f"trench log layouts declared more than once: {repeated}")
        return self


class TrenchLogSource(BaseModel):
    """Trench logs a specification declares: ``path`` (a GeoPackage, or a folder with ``glob``,
    one pattern or a list), whether their georeference is ``measured`` or ``unverified`` (a
    drawing placed by hand), the north their attitudes are measured from (``grid``, ``true``, or
    ``magnetic`` with its ``declination_deg``, east positive), optional ``trench_ids`` and the
    ``basis`` of the source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1)
    path: str = Field(min_length=1)
    glob: str | tuple[str, ...] | None = None
    georeference: Literal["measured", "unverified"] = "unverified"
    azimuth_reference: AzimuthReference
    declination_deg: float | None = Field(default=None, ge=-90.0, le=90.0)
    declination_basis: str = ""
    trench_ids: tuple[str, ...] | None = None
    basis: str = ""

    @model_validator(mode="after")
    def _declination(self) -> Self:
        if (self.azimuth_reference == "magnetic") != (self.declination_deg is not None):
            raise ValueError(
                f"{self.title}: a declination is declared with magnetic azimuths, and only then"
            )
        return self


@dataclass(frozen=True)
class LoggedTrench:
    """One trench as its log places it. ``line`` runs from chainage 0 to ``length_m``;
    ``georeference`` is the source's status with ``position_sd_m`` (None where nothing estimates
    it), its ``basis`` and the ``checks`` it came from."""

    trench_id: str
    source: str
    layout: str
    line: Any
    length_m: float
    azimuth_deg: float
    azimuth_correction_deg: float
    intervals: pd.DataFrame
    stretches: pd.DataFrame
    georeference: dict[str, Any]
    placement: dict[str, Any]
    files: tuple[str, ...]


@dataclass(frozen=True)
class MarkedTrench:
    """A trench whose log places panels at one chainage only, so no line runs through them:
    it stands at ``point``, the mean of those panels' positions, logged over ``chainage_m``
    (from, to). ``intervals`` and ``stretches`` are its log as :class:`LoggedTrench` holds one;
    ``georeference`` its source's status with the ``position_sd_m`` its layout declares for a
    panel's position (None where none is declared) and its ``basis``."""

    trench_id: str
    source: str
    layout: str
    point: tuple[float, float]
    chainage_m: tuple[float, float]
    intervals: pd.DataFrame
    stretches: pd.DataFrame
    georeference: dict[str, Any]
    files: tuple[str, ...]


@dataclass
class TrenchLogRead:
    """The trenches placed, those logged at one chainage only (``marked``), the files refused
    with their reasons, and per source what was read."""

    trenches: list[LoggedTrench]
    refused: list[dict[str, str]] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    marked: list[MarkedTrench] = field(default_factory=list)


def load_layouts() -> LayoutContract:
    from mining_pipeline.core.methodology import methodology_resource_bytes
    from mining_pipeline.strict_json import parse_json

    payload = parse_json(methodology_resource_bytes(LAYOUTS), label=f"methodology {LAYOUTS}")
    return LayoutContract.model_validate(payload)


def source_files(source: TrenchLogSource, base: Path) -> list[Path]:
    """The GeoPackages a source names, its patterns expanded below its folder."""

    root = beside(source.path, base)
    patterns = (source.glob,) if isinstance(source.glob, str) else source.glob
    found = (
        sorted({path for pattern in patterns for path in root.glob(pattern) if path.is_file()})
        if patterns
        else [root]
    )
    if not found or not all(path.is_file() for path in found):
        raise FileNotFoundError(f"{source.title}: no trench log found at {root} ({source.glob})")
    return found


def source_paths(sources: Sequence[TrenchLogSource], base: Path) -> list[Path]:
    """Every file the sources are read from, each GeoPackage's write-ahead log beside it (where
    a QField return keeps its latest edits), and the layouts they are read by."""

    from mining_pipeline.core.methodology import methodology_resource_path

    files: list[Path] = []
    for source in sources:
        for path in source_files(source, base):
            files.append(path)
            sidecar = path.with_name(path.name + "-wal")
            if sidecar.is_file():
                files.append(sidecar)
    if sources:
        files.append(methodology_resource_path(LAYOUTS))
    return list(dict.fromkeys(files))


def read_trench_logs(
    sources: Sequence[TrenchLogSource],
    base: Path,
    epsg: int,
    *,
    layouts: LayoutContract | None = None,
) -> TrenchLogRead:
    """Every trench the sources' files log, in ``epsg``, and the files refused.

    Each GeoPackage is read from a copy taken with its write-ahead log, because opening the
    original could fold the log into it and change the source's bytes."""

    contract = layouts or load_layouts()
    read = TrenchLogRead([])
    for source in sources:
        files = source_files(source, base)
        root = beside(source.path, base)
        record: dict[str, Any] = {"title": source.title, "files": len(files), "refused": 0}
        frames: dict[str, dict[int, list[pd.DataFrame]]] = {}
        names: dict[tuple[str, int], dict[str, str]] = {}
        with tempfile.TemporaryDirectory(prefix="trench_logs_") as scratch:
            for number, path in enumerate(files):
                name = path.relative_to(root).as_posix() if root.is_dir() else path.name
                try:
                    layout, tables, codes = _read_file(
                        path, Path(scratch) / str(number), name, epsg, contract
                    )
                except _Refused as refusal:
                    read.refused.append(
                        {"source": source.title, "file": name, "reason": str(refusal)}
                    )
                    record["refused"] += 1
                    continue
                for index, frame in tables.items():
                    frames.setdefault(layout.name, {}).setdefault(index, []).append(frame)
                for index, listed in codes.items():
                    names.setdefault((layout.name, index), {}).update(listed)
        rows: list[pd.DataFrame] = []
        for name, tables in frames.items():
            layout = next(item for item in contract.layouts if item.name == name)
            merged = {index: _merged(layout, items, record) for index, items in tables.items()}
            rows += [
                _rows(layout, layout.tables[index], frame, names.get((name, index), {}))
                for index, frame in merged.items()
            ]
        trenches, placing = _trenches(source, contract, rows, epsg)
        read.trenches += [item for item in trenches if isinstance(item, LoggedTrench)]
        read.marked += [item for item in trenches if isinstance(item, MarkedTrench)]
        read.sources.append({**record, **placing})
    return read


class _Refused(Exception):
    """A file read by no layout, with the reason."""


def _read_file(path: Path, scratch: Path, name: str, epsg: int, contract: LayoutContract):
    """The one layout ``path`` matches and the raw rows of each of its tables, each with the
    file, layer and row it came from (``source_capture``); refused with the reason otherwise."""

    import warnings

    import pyogrio

    # GDAL warns of a GeoPackage written without its application id (a QGIS export); the file
    # reads as one all the same.
    warnings.filterwarnings("ignore", message=".*bad application_id.*", category=RuntimeWarning)
    scratch.mkdir()
    copy = scratch / path.name
    shutil.copyfile(path, copy)
    sidecar = path.with_name(path.name + "-wal")
    if sidecar.is_file():
        shutil.copyfile(sidecar, copy.with_name(copy.name + "-wal"))
    try:
        with warnings.catch_warnings(record=True) as warned:
            warnings.simplefilter("always")
            layers = {
                str(layer).strip(): (str(layer), _fields(copy, str(layer)))
                for layer in pyogrio.list_layers(copy)[:, 0]
            }
    except Exception as exc:  # noqa: BLE001 - any failure to open is the file's refusal
        raise _Refused(f"cannot be opened: {exc}") from exc
    # GDAL opens a GeoPackage whose write-ahead log does not fit it by reading the file alone, so
    # the latest edits, which live in the log, would be lost without a word.
    broken = [
        str(item.message) for item in warned if "malformed database schema" in str(item.message)
    ]
    if broken:
        raise _Refused(f"cannot be read with its write-ahead log: {broken[0]}")
    matched, reasons = [], []
    for layout in contract.layouts:
        found = _match(layout, layers)
        if isinstance(found, str):
            reasons.append(f"{layout.name}: {found}")
        else:
            matched.append((layout, found))
    if not matched:
        raise _Refused("matches no trench log layout (" + "; ".join(reasons) + ")")
    if len(matched) > 1:
        raise _Refused(f"matches more than one layout: {[layout.name for layout, _ in matched]}")
    layout, chosen = matched[0]
    tables: dict[int, pd.DataFrame] = {}
    names: dict[int, dict[str, str]] = {}
    for index, (layer, join_layer, names_layer) in chosen.items():
        table = layout.tables[index]
        frame = _layer(copy, layers[layer][0], epsg, name)
        frame = _filtered(frame, table)
        if table.join is not None and join_layer is not None:
            other = _layer(copy, layers[join_layer][0], epsg, name).drop(
                columns=["geometry", "source_capture"], errors="ignore"
            )
            other = other.drop_duplicates(subset=[table.join.right]).add_prefix("join.")
            frame = frame.merge(
                other, how="left", left_on=table.join.left, right_on=f"join.{table.join.right}"
            )
        if table.names is not None and names_layer is not None:
            codes = _layer(copy, layers[names_layer][0], epsg, name)
            names[index] = {
                _text(code): _text(value)
                for code, value in zip(
                    codes[table.names.code], codes[table.names.name], strict=True
                )
                if _text(code) and _text(value)
            }
        tables[index] = frame
    _inherit_trench_ids(layout, tables, path.name)
    return layout, tables, names


def _fields(path: Path, layer: str) -> set[str]:
    import pyogrio

    return {str(name).strip() for name in pyogrio.read_info(path, layer=layer)["fields"]}


def _match(layout: Layout, layers: dict[str, tuple[str, set[str]]]):
    """Per table of ``layout`` the layer it reads and its join and code-list layers, or why the
    layers do not hold the layout."""

    def named(pattern: str) -> list[str]:
        return [n for n in layers if fnmatch.fnmatchcase(n.casefold(), pattern.casefold())]

    chosen: dict[int, tuple[str, str | None, str | None]] = {}
    for index, table in enumerate(layout.tables):
        joins = named(table.join.layer) if table.join is not None else [None]
        names = named(table.names.layer) if table.names is not None else [None]
        candidates = []
        for pattern in table.patterns:
            for layer in named(pattern):
                fields = set(layers[layer][1])
                for join in joins:
                    if join is not None:
                        fields |= {f"join.{item}" for item in layers[join][1]}
                    if _resolvable(table, fields):
                        candidates.append((layer, join))
            if candidates:
                break
        wanted = sorted(table.columns)
        if len(candidates) > 1:
            return (
                f"several layers match {table.layer!r} with {wanted}: {[c for c, _ in candidates]}"
            )
        if not candidates:
            if table.required:
                return f"no layer matching {table.layer!r} holds the fields of {wanted}"
            continue
        if len(names) != 1:
            return f"no single code list {table.names.layer!r}" if table.names else "no code list"
        chosen[index] = (*candidates[0], names[0])
    return chosen


def _resolvable(table: TableMapping, fields: set[str]) -> bool:
    for listed in table.columns.values():
        options = (listed,) if isinstance(listed, str) else listed
        if not any(item in fields for item in options if item) and options[-1] is not None:
            return False
    filters = {*table.where, *table.exclude}
    if table.join is not None:
        filters.add(table.join.left)
    return filters <= fields


def _layer(path: Path, layer: str, epsg: int, name: str) -> pd.DataFrame:
    """A layer of the copy, its field names stripped of surrounding spaces, its geometry in
    ``epsg``, each row's ``source_capture`` its file, layer and row (fid)."""

    import pyogrio

    from mining_pipeline.core.spatial.vector_io import to_target_crs

    frame = pyogrio.read_dataframe(path, layer=layer, fid_as_index=True)
    rows = [int(value) for value in frame.index]
    if (
        "geometry" in frame.columns
        and getattr(frame, "crs", None) is None
        and frame.geometry.notna().any()
    ):
        raise _Refused(f"layer {layer.strip()!r} declares no CRS")
    if "geometry" in frame.columns and getattr(frame, "crs", None) is not None:
        frame = to_target_crs(frame, int(epsg))
    frame = frame.rename(columns={column: str(column).strip() for column in frame.columns})
    frame = frame.reset_index(drop=True)
    frame["source_capture"] = [f"{name}\t{layer.strip()}\t{row}" for row in rows]
    return frame


def _text(value) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return ""
    if value is pd.NA or value is pd.NaT:
        return ""
    return str(value).strip()


def _filtered(frame: pd.DataFrame, table: TableMapping) -> pd.DataFrame:
    keep = pd.Series(True, index=frame.index)
    for column, values in table.where.items():
        keep &= frame[column].map(_text).isin({value.strip() for value in values})
    for column, values in table.exclude.items():
        keep &= ~frame[column].map(_text).isin({value.strip() for value in values})
    return frame[keep].copy()


def _inherit_trench_ids(layout: Layout, tables: dict[int, pd.DataFrame], file_name: str) -> None:
    """A table that records no trench id (a drawing's check points) belongs to the file's one
    trench: it is given the id the file's other tables record, where they record exactly one, or
    the id the layout finds in the file's name (``file_trench_id``); a file whose name holds none
    by that pattern is refused."""

    if layout.file_trench_id is not None:
        found = re.search(layout.file_trench_id, file_name)
        if found is None or not found.group(1):
            raise _Refused(
                f"its name holds no trench id by the layout's pattern {layout.file_trench_id!r}"
            )
        for index, frame in tables.items():
            if "trench_id" not in layout.tables[index].columns:
                frame["__trench_id"] = found.group(1)
        return
    ids = set()
    for index, frame in tables.items():
        fields = layout.tables[index].columns.get("trench_id")
        for name in (fields,) if isinstance(fields, str) else fields or ():
            if name and name in frame:
                ids |= {_text(value) for value in frame[name]} - {""}
    for index, frame in tables.items():
        if "trench_id" not in layout.tables[index].columns:
            frame["__trench_id"] = next(iter(ids)) if len(ids) == 1 else ""


def _merged(layout: Layout, frames: list[pd.DataFrame], record: dict[str, Any]) -> pd.DataFrame:
    """One table's rows across the files of a source: the copies of one record in several QField
    returns merged where the layout declares how (``merge``), else as read."""

    frame = pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]
    if layout.merge is None or frame.empty:
        return frame
    if "geometry" in frame.columns and frame.geometry.notna().any():
        import geopandas as gpd

        from mining_pipeline.core.geology.field_mapping import _deduplicate

        merged = gpd.GeoDataFrame(frame, geometry="geometry", crs=frames[0].crs)  # ty: ignore[no-matching-overload]
        result = _deduplicate(merged, layout.merge)
        record["versions_read"] = record.get("versions_read", 0) + len(merged)
        record["versions_replaced"] = record.get("versions_replaced", 0) + len(result.superseded)
        record["edit_conflicts"] = sorted({*record.get("edit_conflicts", []), *result.conflicts})
        return pd.DataFrame(result.frame).assign(geometry=result.frame.geometry)
    compared = [column for column in frame.columns if column != "source_capture"]
    return frame.loc[~frame[compared].astype(str).duplicated()].reset_index(drop=True)


def _value(row: Mapping[Any, Any], fields, *, numeric: bool, missing: tuple[float, ...]):
    """A row's value of a column: the first of its fields holding one, as a number or text."""

    for name in (fields,) if isinstance(fields, str) else fields:
        if not name or name not in row:
            continue
        value = row[name]
        if numeric:
            number = _number(value)
            if math.isfinite(number) and not any(math.isclose(number, m) for m in missing):
                return number
        elif _text(value):
            return _text(value)
    return math.nan if numeric else ""


def _number(value) -> float:
    if isinstance(value, str):
        value = value.strip().replace(",", ".")
    try:
        number = float(value)
    except TypeError, ValueError:
        return math.nan
    return number if math.isfinite(number) else math.nan


def _chainage(value) -> tuple[float, str]:
    """A recorded chainage as metres and the leg its letters name (``26W`` is 26 m of leg W)."""

    if isinstance(value, str):
        found = _LEG.match(value)
        if found:
            return float(found.group(1).replace(",", ".")), found.group(2).upper()
        return math.nan, ""
    return _number(value), ""


def _codes(text: str, multiple: bool) -> list[str]:
    if not multiple:
        return [text] if text else []
    return [
        code.strip()
        for code in re.findall(r'"([^"]*)"', text) or text.strip("{}").split(",")
        if code.strip()
    ]


def _rows(
    layout: Layout, table: TableMapping, frame: pd.DataFrame, names: dict[str, str]
) -> pd.DataFrame:
    """The table's rows as trench-log rows: canonical columns, the chainage with its leg, the
    code's name from its code list and the structure type of the code, its geometry kept for the
    line's fit and its provenance."""

    types = {code.strip(): kind for kind, codes in table.types.items() for code in codes}
    columns = dict(table.columns)
    columns.setdefault("trench_id", "__trench_id")
    out = []
    for row in frame.to_dict("records"):
        values = {
            column: _value(row, fields, numeric=column in _MEASURES, missing=layout.missing_values)
            for column, fields in columns.items()
        }
        legs = set()
        for column in ("from_m", "to_m", "at_m"):
            if column in columns:
                raw = next(
                    (row.get(n) for n in _listed(columns[column]) if _text(row.get(n))), None
                )
                number, leg = _chainage(raw)
                if leg and not layout.chainage_legs:
                    number = math.nan
                values[column] = (
                    math.nan
                    if any(math.isclose(number, m) for m in layout.missing_values)
                    else number
                )
                legs |= {leg} - {""}
        if "at_m" in columns:
            values["from_m"] = values["to_m"] = values.pop("at_m")
        wall = values.get("wall", "")
        file, layer, number = str(row["source_capture"]).split("\t")
        base = {
            **values,
            "trench_id": values["trench_id"] + (f" ({''.join(sorted(legs))})" if legs else ""),
            "kind": table.kind,
            "wall": layout.walls.get(wall, "both") if "wall" in table.columns else "both",
            "source_file": file,
            "source_layer": layer,
            "source_row": int(number),
            "geometry": row.get("geometry"),
            "stands_for": "",
            "layout": layout.name,
        }
        if table.kind == "check":
            base["stands_for"] = table.stands_for.get(values.get("code", ""), "")
            out.append(base)
            continue
        for code in _codes(values.get("code", ""), table.multiple) or (
            [""] if table.kind == "stretch" else []
        ):
            out.append(
                {
                    **base,
                    "code": code,
                    "name": values.get("name") or names.get(code, ""),
                    "structure_type": types.get(code, ""),
                }
            )
    return pd.DataFrame(out)


def _drawn(geometry: Any) -> bool:
    return geometry is not None and not isinstance(geometry, float) and not geometry.is_empty


def _polygonal(geometry: Any) -> bool:
    return geometry.geom_type in ("Polygon", "MultiPolygon")


def _listed(fields) -> list[str]:
    return [fields] if isinstance(fields, str) else [item for item in fields if item]


def _trenches(source: TrenchLogSource, contract: LayoutContract, frames, epsg: int):
    """Every trench of a source's rows, placed on its line or, logged at one chainage only,
    marked at it, and a record of both and of the trenches that could not be placed."""

    record: dict[str, Any] = {
        "trenches": 0,
        "one_chainage": [],
        "not_placed": [],
        "rows_without_trench": 0,
    }
    frames = [frame for frame in frames if len(frame)]
    if not frames:
        return [], record
    rows = pd.concat(frames, ignore_index=True)
    rows["trench_id"] = rows["trench_id"].fillna("").astype(str)
    named = rows["trench_id"].ne("")
    record["rows_without_trench"] = int((~named & rows["kind"].ne("check")).sum())
    rows = rows[named]
    if source.trench_ids is not None:
        wanted = {item.strip() for item in source.trench_ids}
        rows = rows[rows["trench_id"].str.replace(r" \([A-Z]+\)$", "", regex=True).isin(wanted)]
    layouts = {layout.name: layout for layout in contract.layouts}
    trenches = []
    for (trench_id, layout), block in rows.groupby(["trench_id", "layout"], sort=True):
        try:
            trenches.append(_placed(source, layouts[str(layout)], str(trench_id), block, epsg))
        except ValueError as exc:
            record["not_placed"].append({"trench_id": str(trench_id), "reason": str(exc)})
    for item in trenches:
        if isinstance(item, MarkedTrench):
            record["one_chainage"].append(
                {
                    "trench_id": item.trench_id,
                    "chainage_m": list(item.chainage_m),
                    "point": [round(value, 2) for value in item.point],
                }
            )
    record["trenches"] = sum(isinstance(item, LoggedTrench) for item in trenches)
    return trenches, record


def _placed(
    source: TrenchLogSource, layout: Layout, trench_id: str, rows: pd.DataFrame, epsg: int
) -> LoggedTrench | MarkedTrench:
    """One trench: its line fitted to its positioned rows by chainage, its georeference checked
    against its check points and its attitudes turned to grid north; or, where every positioned
    row lies at one chainage, marked where they lie (:class:`MarkedTrench`)."""

    from shapely.geometry import LineString

    from mining_pipeline.core.drilling.trench_panels import fit_centreline

    intervals = rows[rows["kind"].isin(KINDS)]
    stretches = rows[rows["kind"].eq("stretch")]
    checks = rows[rows["kind"].eq("check")]
    recorded_at = np.isfinite(pd.to_numeric(checks["from_m"], errors="coerce").to_numpy(float))
    checks = checks[checks["stands_for"].ne("").to_numpy() | recorded_at]
    fitted = intervals if layout.placement.fit == "intervals" else stretches
    fitted = fitted.loc[fitted["geometry"].map(_drawn).astype(bool)]
    fitted = fitted.loc[np.isfinite(fitted[["from_m", "to_m"]].to_numpy(float)).all(axis=1)]
    if layout.placement.fit == "intervals":
        # A vein is drawn along its own strike, across the strip and often beyond it, so its
        # polygon's centre need not lie on the centre-line.
        strips = fitted["geometry"].map(_polygonal).astype(bool)
        fitted = fitted.loc[strips & fitted["kind"].ne("vein")]
    points = np.array([[g.centroid.x, g.centroid.y] for g in fitted["geometry"]]).reshape(-1, 2)
    middle = 0.5 * (fitted["from_m"].to_numpy(float) + fitted["to_m"].to_numpy(float))
    located = np.isfinite(points).all(axis=1)
    if not located.any():
        raise ValueError("no logged row of it records a position")
    if len(np.unique(middle[located])) == 1:
        return _marked(source, layout, trench_id, rows, fitted, points, epsg)
    try:
        fit = fit_centreline(middle, points, maximum_residual_m=layout.placement.maximum_residual_m)
    except ValueError as exc:
        # Panels at several chainages whose positions no line runs through within the layout's
        # residual: which of them were saved elsewhere cannot be told, so none is kept.
        spread = max(float(np.hypot(*(a - b))) for a in points[located] for b in points[located])
        ends = fitted.loc[located, ["from_m", "to_m"]].to_numpy(float)
        span = float(ends[:, 1].max() - ends[:, 0].min())
        raise ValueError(
            f"{exc}: its {int(located.sum())} positioned panels over about {span:.0f} m of "
            f"chainage lie up to {spread:,.0f} m apart, so no line runs within "
            f"{layout.placement.maximum_residual_m:g} m of them and none can be told the one "
            "saved elsewhere"
        ) from exc
    ends = pd.concat([intervals, stretches])[["from_m", "to_m"]].to_numpy(float)
    length = float(np.nanmax(ends)) if np.isfinite(ends).any() else math.nan
    if not length > 0:
        raise ValueError("no logged chainage beyond 0 m")
    start, end = fit.at(0.0), fit.at(length)
    correction = float(
        azimuth_correction(
            source.azimuth_reference, source.declination_deg, [start[0]], [start[1]], epsg
        )[0]
    )
    measured = _attitudes(intervals, correction)
    tested: list[dict[str, Any]] = []
    differences: list[float] = []
    for row in checks.to_dict("records"):
        recorded_chainage = _number(row["from_m"])
        if math.isfinite(recorded_chainage):
            chainage = recorded_chainage
        else:
            chainage = 0.0 if row["stands_for"] == "start" else length
        placed = fit.at(chainage)
        computed = math.hypot(row["easting"] - placed[0], row["northing"] - placed[1])
        recorded = _number(row.get("difference_m", math.nan))
        if not math.isfinite(computed):
            continue
        differences.append(recorded if math.isfinite(recorded) else computed)
        tested.append(
            {
                "code": row["code"],
                "stands_for": row["stands_for"] or None,
                "chainage_m": chainage,
                "recorded": [row["easting"], row["northing"]],
                "placed": [round(float(placed[0]), 2), round(float(placed[1]), 2)],
                "difference_m": round(computed, 2),
                "recorded_difference_m": recorded if math.isfinite(recorded) else None,
                "source": f"{row['source_file']} | {row['source_layer']} | row {row['source_row']}",
            }
        )
    used = int(fit.used.sum())
    if differences:
        sd = math.sqrt(sum(value * value for value in differences) / len(differences))
        basis = "the root mean square of the file's check points' differences from where the log places them"
    elif layout.placement.position_sd_m is not None:
        sd = math.hypot(layout.placement.position_sd_m, fit.rms_m / math.sqrt(used))
        basis = layout.placement.basis
    else:
        sd, basis = None, "not estimated: the file records no check point"
    files = tuple(dict.fromkeys(rows["source_file"]))
    return LoggedTrench(
        trench_id=trench_id,
        source=source.title,
        layout=layout.name,
        line=LineString([tuple(start), tuple(end)]),
        length_m=length,
        azimuth_deg=fit.azimuth_deg,
        azimuth_correction_deg=correction,
        intervals=measured[list(INTERVAL_COLUMNS)].reset_index(drop=True),
        stretches=stretches.reindex(columns=list(STRETCH_COLUMNS)).reset_index(drop=True),
        georeference={
            "status": source.georeference,
            "position_sd_m": None if sd is None else round(sd, 2),
            "basis": basis,
            "checks": tested,
        },
        placement={
            "fit": layout.placement.fit,
            "records_fitted": used,
            "records_off_line": int((~fit.used).sum()),
            "rms_m": round(fit.rms_m, 3),
        },
        files=files,
    )


def _marked(
    source: TrenchLogSource,
    layout: Layout,
    trench_id: str,
    rows: pd.DataFrame,
    fitted: pd.DataFrame,
    points: np.ndarray,
    epsg: int,
) -> MarkedTrench:
    """A trench whose positioned rows (``fitted``, at ``points``) all lie at one chainage: no
    direction can be read from them, so it stands at their mean position with its log, its
    attitudes turned to grid north there. Its position is as sure as one panel's fix."""

    intervals = rows[rows["kind"].isin(KINDS)]
    stretches = rows[rows["kind"].eq("stretch")]
    located = np.isfinite(points).all(axis=1)
    point = points[located].mean(axis=0)
    correction = float(
        azimuth_correction(
            source.azimuth_reference, source.declination_deg, [point[0]], [point[1]], epsg
        )[0]
    )
    span = fitted.loc[located, ["from_m", "to_m"]].to_numpy(float)
    sd = layout.placement.position_sd_m
    return MarkedTrench(
        trench_id=trench_id,
        source=source.title,
        layout=layout.name,
        point=(float(point[0]), float(point[1])),
        chainage_m=(float(span[:, 0].min()), float(span[:, 1].max())),
        intervals=_attitudes(intervals, correction)[list(INTERVAL_COLUMNS)].reset_index(drop=True),
        stretches=stretches.reindex(columns=list(STRETCH_COLUMNS)).reset_index(drop=True),
        georeference={
            "status": source.georeference,
            "position_sd_m": sd,
            "basis": layout.placement.basis
            if sd is not None
            else "not estimated: the file records no check point",
            "checks": [],
        },
        files=tuple(dict.fromkeys(rows["source_file"])),
    )


def _attitudes(intervals: pd.DataFrame, correction: float) -> pd.DataFrame:
    """The intervals with each recorded attitude checked and its dip direction turned to grid
    north; a row whose numbers cannot be a plane keeps none, with the check it failed."""

    frame = intervals.reindex(columns=[*INTERVAL_COLUMNS, "geometry"]).copy()
    direction = pd.to_numeric(frame["dip_direction_deg"], errors="coerce").to_numpy(float)
    dip = pd.to_numeric(frame["dip_deg"], errors="coerce").to_numpy(float)
    check = np.full(len(frame), "", dtype=object)
    attitude = np.isin(frame["kind"].to_numpy(), ["vein", "structure"])
    recorded = attitude & (np.isfinite(direction) | np.isfinite(dip))
    check[recorded & ~np.isfinite(dip)] = "no dip"
    check[recorded & np.isfinite(dip) & ((dip < 0) | (dip > 90))] = "dip outside 0-90 degrees"
    check[recorded & np.isfinite(dip) & ~np.isfinite(direction)] = "no dip direction"
    outside = recorded & np.isfinite(direction) & ((direction < 0) | (direction > 360))
    check[outside & (check == "")] = "dip direction outside 0-360 degrees"
    valid = recorded & (check == "")
    frame["recorded_dip_direction"] = np.where(recorded, direction, np.nan)
    frame["dip_direction_deg"] = np.where(
        valid, np.round((direction + correction) % 360.0, 2), np.nan
    )
    frame["dip_deg"] = np.where(valid, dip, np.nan)
    frame["attitude_check"] = check
    return frame


def measured_planes(trench: LoggedTrench) -> pd.DataFrame:
    """Every measured plane of the trench once (:data:`PLANE_COLUMNS`): its veins' and
    structures' attitudes in grid north at their chainage along the line, a structural point
    that repeats a vein's reading left out, flagged by the trench's georeference."""

    rows = trench.intervals
    planes = rows[rows["kind"].isin(["vein", "structure"]) & rows["dip_deg"].notna()]
    veins = planes[planes["kind"].eq("vein")]
    kept = []
    for row in planes.to_dict("records"):
        if row["kind"] == "structure" and row["structure_type"] == "vein":
            turned = (veins["dip_direction_deg"] - row["dip_direction_deg"] + 180) % 360 - 180
            same = veins[
                (veins["from_m"] - _SAME_READING_M <= row["from_m"])
                & (row["to_m"] <= veins["to_m"] + _SAME_READING_M)
                & turned.abs().le(_SAME_READING_DEG)
                & (veins["dip_deg"] - row["dip_deg"]).abs().le(_SAME_READING_DEG)
            ]
            if len(same):
                continue
        chainage = 0.5 * (float(row["from_m"]) + float(row["to_m"]))
        point = trench.line.interpolate(min(max(chainage, 0.0), trench.length_m))
        kept.append(
            {
                **row,
                "chainage_m": round(chainage, 3),
                "easting": float(point.x),
                "northing": float(point.y),
                "strike_deg": round(float(plane_strike(row["dip_direction_deg"])), 2),
                "azimuth_correction_deg": round(trench.azimuth_correction_deg, 3),
                "georeference": trench.georeference["status"],
                "position_sd_m": trench.georeference["position_sd_m"],
                "source_title": trench.source,
            }
        )
    return pd.DataFrame(kept, columns=list(PLANE_COLUMNS))


def as_trench_log(trench: LoggedTrench):
    """The trench in the form of the historical interval tables (``trench_tables.TrenchLog``):
    every logged interval a zone row by its code, and every measured plane a structure row at
    its chainage with its grid attitude, confidently recorded (``FLAG_CONF`` H) and flagged by
    the trench's ``GEOREFERENCE``."""

    from mining_pipeline.core.drilling.trench_tables import TrenchLog

    rows = trench.intervals[trench.intervals["kind"].ne("structure")]
    zones = pd.DataFrame(
        {
            "HOLE_ID": trench.trench_id,
            "FROM": rows["from_m"],
            "TO": rows["to_m"],
            "ZONE": rows["code"],
        }
    )
    planes = measured_planes(trench)
    structures = pd.DataFrame(
        {
            "AT": planes["chainage_m"].astype(float),
            "TYPE": planes["structure_type"].replace("", "undifferentiated"),
            "AZ": planes["dip_direction_deg"].astype(float),
            "DIP": planes["dip_deg"].astype(float),
            "FLAG_CONF": "H",
            "GEOREFERENCE": trench.georeference["status"],
        }
    )
    return TrenchLog(
        trench.trench_id,
        trench.length_m,
        trench.azimuth_deg,
        zones.reset_index(drop=True),
        structures,
    )
