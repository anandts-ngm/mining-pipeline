"""Structural measurements and traces a licence declares, read as dip direction and dip.

A licence's structures are declared once, in a structure declaration (:class:`StructureSpec`),
and every consumer reads them through it: the geology package draws and analyses them, and the
geological model takes its contact orientations from them where they lie near a contact.

A measurement layer (:class:`MeasurementLayer`) is a point layer holding one attitude of a
plane per row. Field books and mapping templates record attitudes in different conventions, and
the same numbers mean different planes under each, so a layer must declare its own: the dip
direction is recorded (``dip_direction``), or the strike under the right-hand rule, where the
plane dips to the right of the strike direction (``strike_right_hand``). Any other convention
is refused when the declaration is read. A layer also declares the north its azimuths are
measured from (``grid``, ``true``, or ``magnetic`` with the declination applied), because a
compass reads magnetic north and a map is drawn on grid north. A field the convention does not
use may still be declared as a check: a strike that is not perpendicular to the recorded dip
direction, or a dip direction that does not follow the right-hand rule from the strike, sets
the row aside, because one of the two numbers is wrong and the row does not say which.

Every reading is converted to the dip direction and dip of the plane, the dip direction measured
clockwise from grid north of the project's coordinate system. A row whose numbers cannot be
read, lie outside their range or contradict each other is set aside with its reason; a row
whose structure type the declaration does not name is counted, by its value, and not read.
Every kept row keeps its source file, layer, row, identifier and the values as recorded.

A trace layer (:class:`TraceLayer`) is a line layer of mapped structures (faults, veins,
contacts, dykes, bedding form lines), each with its declared type.

Trench logs (``trench_logs``, :class:`~mining_pipeline.core.geology.trench_logs.TrenchLogSource`)
add their veins' and structures' attitudes, each at its chainage along its trench, flagged by
the trench's georeference and its position uncertainty; the other rows are ``recorded`` points.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Self

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.datasets.values import as_float
from mining_pipeline.core.geology.attitudes import (
    FABRIC_TYPES,
    TYPES,
    StructureType,
    azimuth_correction,
    grid_convergence,
    plane_strike,
)
from mining_pipeline.core.geology.trench_logs import TrenchLogSource

__all__ = [
    "FABRIC_TYPES",
    "TYPES",
    "MeasurementLayer",
    "Measurements",
    "StructureSpec",
    "TraceLayer",
    "Traces",
    "grid_convergence",
    "load",
    "plane_strike",
    "read_measurements",
    "read_traces",
    "source_paths",
]

MEASUREMENT_COLUMNS = (
    "measurement_id", "type", "source_type", "dip_direction_deg", "dip_deg", "strike_deg",
    "easting", "northing", "recorded_dip_direction", "recorded_strike", "recorded_dip",
    "convention", "azimuth_reference", "azimuth_correction_deg", "identifier", "source_title",
    "source_file", "source_layer", "source_row", "georeference", "position_sd_m",
)  # fmt: skip
SET_ASIDE_COLUMNS = (
    "source_title", "source_file", "source_layer", "source_row", "identifier", "source_type",
    "recorded_dip_direction", "recorded_strike", "recorded_dip", "check", "reason",
)  # fmt: skip


class TypeField(BaseModel):
    """The field holding each row's structure type and which of its values name each type.
    Values are matched with surrounding spaces ignored."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    field: str = Field(min_length=1)
    values: dict[StructureType, tuple[str, ...]]

    @model_validator(mode="after")
    def _one_type_per_value(self) -> Self:
        seen = Counter(value.strip() for values in self.values.values() for value in values)
        repeated = sorted(value for value, count in seen.items() if count > 1)
        if repeated:
            raise ValueError(f"values naming more than one structure type: {repeated}")
        if not seen:
            raise ValueError("a type field must name at least one value")
        return self


class _Layer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1)
    path: str = Field(min_length=1)
    layer: str | None = None
    #: Every file below ``path`` matching this pattern is read and the copies of one record
    #: (device resyncs, extracted archives) are kept once, as QField captures are unioned.
    glob: str | None = None
    type: StructureType | TypeField
    #: What the source is: field compass readings, attitudes digitised from a map, and so on.
    basis: str = ""


class MeasurementLayer(_Layer):
    """A point layer of planar attitudes and the convention its numbers are recorded in."""

    convention: Literal["dip_direction", "strike_right_hand"]
    azimuth_reference: Literal["grid", "true", "magnetic"]
    #: Magnetic declination, degrees east of true north, for ``magnetic`` azimuths.
    declination_deg: float | None = Field(default=None, ge=-90.0, le=90.0)
    declination_basis: str = ""
    dip: str = Field(min_length=1)
    dip_direction: str | None = None
    strike: str | None = None
    strike_tolerance_deg: float = Field(default=20.0, gt=0.0, le=45.0)
    identifier: str | None = None

    @model_validator(mode="after")
    def _convention_fields(self) -> Self:
        if self.convention == "dip_direction" and self.dip_direction is None:
            raise ValueError(f"{self.title}: the dip_direction convention needs its field")
        if self.convention == "strike_right_hand" and self.strike is None:
            raise ValueError(f"{self.title}: the strike_right_hand convention needs its field")
        if (self.azimuth_reference == "magnetic") != (self.declination_deg is not None):
            raise ValueError(
                f"{self.title}: a declination is declared with magnetic azimuths, and only then"
            )
        return self


class TraceLayer(_Layer):
    """A line layer of mapped structures."""


class StructureSpec(BaseModel):
    """A licence's structure declaration. Paths are relative to the declaration's folder."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    measurements: tuple[MeasurementLayer, ...] = ()
    traces: tuple[TraceLayer, ...] = ()
    trench_logs: tuple[TrenchLogSource, ...] = ()

    @model_validator(mode="after")
    def _unique_titles(self) -> Self:
        titles = [item.title for item in (*self.measurements, *self.traces, *self.trench_logs)]
        repeated = sorted({title for title in titles if titles.count(title) > 1})
        if repeated:
            raise ValueError(f"structure layers declared more than once: {repeated}")
        return self


def load(path: Path) -> StructureSpec:
    return StructureSpec.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))


def _files(item: _Layer, base: Path) -> list[Path]:
    root = beside(item.path, base)
    if item.glob is None:
        return [root]
    return sorted(path for path in root.glob(item.glob) if path.is_file())


def source_paths(spec: StructureSpec, base: Path) -> list[Path]:
    """Every file the declaration names, its glob patterns expanded, with the trench logs' and
    the layouts they are read by."""

    from mining_pipeline.core.geology import trench_logs

    found = [path for item in (*spec.measurements, *spec.traces) for path in _files(item, base)]
    found += trench_logs.source_paths(spec.trench_logs, base)
    return list(dict.fromkeys(found))


@dataclass
class Measurements:
    """The attitudes kept (a GeoDataFrame of points, :data:`MEASUREMENT_COLUMNS`), the rows set
    aside with their reasons, and per layer what was read."""

    frame: Any
    set_aside: pd.DataFrame
    sources: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Traces:
    """The mapped structure lines (``type``, ``source_type``, ``source_title``, ``source_file``,
    ``source_row``) and per layer what was read."""

    frame: Any
    sources: list[dict[str, Any]] = field(default_factory=list)


def _column(frame, name: str) -> str:
    """The column ``name`` names, matched with surrounding spaces ignored (Nogoon Tolgoi's
    fields end in spaces)."""

    found = [column for column in frame.columns if str(column).strip() == name.strip()]
    if len(found) != 1:
        raise ValueError(f"no single field named {name!r} among {list(frame.columns)}")
    return found[0]


def _read_layer(item: _Layer, base: Path, epsg: int, *, kind: str):
    """The layer's rows in ``epsg`` with ``source_file`` and ``source_row``, the files read, and
    what the merging of copies decided.

    Copies of one record read from several files, or merged twice into one file by QGIS's merge
    tool, are kept once (``field_mapping._deduplicate``)."""

    import geopandas as gpd

    from mining_pipeline.core.geology.field_mapping import (
        _canonicalise,
        _deduplicate,
        _fold_case_variant_columns,
        merge_provenance,
    )
    from mining_pipeline.core.spatial.vector_io import layer_named, read_layer_in

    files = _files(item, base)
    if not files:
        raise FileNotFoundError(f"{item.title}: no file matches {item.glob!r} below {item.path}")
    root = beside(item.path, base)
    frames = []
    for path in files:
        layer = None if item.layer is None else layer_named(path, item.layer)
        frame = read_layer_in(path, layer, epsg)
        frame = frame[frame.geometry.notna() & ~frame.geometry.is_empty]
        if item.glob is not None:
            frame = _canonicalise(frame)
        name = path.relative_to(root).as_posix() if item.glob else ""
        # Deduplication compares every column but its own provenance columns, so the file, layer
        # and row ride in ``source_capture``: copies of one record differ only there.
        frames.append(
            frame.assign(
                source_capture=[f"{name}\t{layer or ''}\t{n}" for n in range(1, len(frame) + 1)]
            )
        )
    merged = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
    merging: dict[str, Any] = {"copies_dropped": 0, "merge_copies": [], "edit_conflicts": []}
    if (item.glob is not None or merge_provenance(merged)) and len(merged):
        merged, _ = _fold_case_variant_columns(merged, kind)
        result = _deduplicate(merged, kind)
        merging = {
            "copies_dropped": result.dropped,
            "merge_copies": [_merge_copy(copy, root) for copy in result.merge_copies],
            "edit_conflicts": list(result.conflicts),
        }
        merged = result.frame
    parts = [str(value).split("\t") for value in merged["source_capture"]]
    merged = merged.assign(
        source_file=[str(root / name) if name else str(root) for name, _, _ in parts],
        source_layer=[layer for _, layer, _ in parts],
        source_row=[int(row) for _, _, row in parts],
    ).drop(columns="source_capture")
    merged = merged.sort_values(["source_file", "source_row"], kind="stable")
    return merged.reset_index(drop=True), files, merging


def _merge_copy(copy: dict[str, str], root: Path) -> dict[str, str]:
    """A merge copy's record with each capture written as its file, layer and row."""

    def where(capture: str) -> str:
        name, layer, row = capture.split("\t")
        return f"{root / name if name else root} | {layer} | row {row}"

    return {
        key: where(value) if key in ("kept_capture", "copy_capture") else value
        for key, value in copy.items()
    }


def _types(item: _Layer, frame) -> tuple[pd.Series, Counter]:
    """Each row's declared structure type (empty where its value is not declared) and the count
    of every undeclared value."""

    if isinstance(item.type, str):
        return pd.Series(item.type, index=frame.index), Counter()
    raw = frame[_column(frame, item.type.field)].astype("string").str.strip()
    lookup = {value.strip(): kind for kind, values in item.type.values.items() for value in values}
    kinds = raw.map(lambda value: lookup.get(value, "") if isinstance(value, str) else "")
    undeclared = Counter(
        "(blank)" if not isinstance(value, str) or not value else value
        for value, kind in zip(raw, kinds, strict=True)
        if not kind
    )
    return kinds.astype(str), undeclared


def _number(value) -> float:
    if isinstance(value, str):
        value = value.strip()
    return as_float(value)


def _axial_difference(a: float, b: float) -> float:
    """The angle between two lines of azimuth ``a`` and ``b``, 0-90 degrees."""

    difference = abs(a - b) % 180.0
    return min(difference, 180.0 - difference)


def _attitude(item: MeasurementLayer, dip_direction, strike, dip) -> tuple[float, str, str]:
    """The recorded dip direction under the layer's convention, or NaN with the check it failed
    (the same words for every row that fails it) and the reason, which gives the row's values."""

    if not math.isfinite(dip):
        return math.nan, "no dip", "no dip"
    if not 0.0 <= dip <= 90.0:
        return math.nan, "dip outside 0-90 degrees", f"dip {dip:g} outside 0-90 degrees"
    for name, value in (("dip direction", dip_direction), ("strike", strike)):
        if math.isfinite(value) and not 0.0 <= value <= 360.0:
            return (
                math.nan,
                f"{name} outside 0-360 degrees",
                f"{name} {value:g} outside 0-360 degrees",
            )
    tolerance = item.strike_tolerance_deg
    if item.convention == "dip_direction":
        if not math.isfinite(dip_direction):
            return math.nan, "no dip direction", "no dip direction"
        if math.isfinite(strike):
            off = abs(90.0 - _axial_difference(dip_direction, strike))
            if off > tolerance:
                return (
                    math.nan,
                    "strike not perpendicular to the dip direction",
                    (
                        f"strike {strike:g} is {off:.0f} degrees from perpendicular to the dip "
                        f"direction {dip_direction:g}"
                    ),
                )
        return dip_direction % 360.0, "", ""
    if not math.isfinite(strike):
        return math.nan, "no strike", "no strike"
    expected = (strike + 90.0) % 360.0
    if math.isfinite(dip_direction):
        off = abs((dip_direction - expected + 180.0) % 360.0 - 180.0)
        if off > tolerance:
            return (
                math.nan,
                "dip direction off the right-hand rule",
                (
                    f"dip direction {dip_direction:g} is {off:.0f} degrees from the right-hand rule's "
                    f"{expected:g} for strike {strike:g}"
                ),
            )
    return expected, "", ""


def _grid_correction(item: MeasurementLayer, frame, epsg: int) -> np.ndarray:
    """What is added to each recorded azimuth to measure it from grid north."""

    return azimuth_correction(
        item.azimuth_reference, item.declination_deg, frame.geometry.x, frame.geometry.y, epsg
    )


def _text(value) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return ""
    return str(value).strip()


def read_measurements(spec: StructureSpec, base: Path, epsg: int) -> Measurements:
    """Every declared measurement layer's and trench log's attitudes in ``epsg``, as grid dip
    direction and dip."""

    import geopandas as gpd
    from shapely.geometry import Point

    kept: list[dict[str, Any]] = []
    geometries = []
    set_aside: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    for item in spec.measurements:
        identifier_kind = (item.identifier or "").removesuffix("_id")
        frame, files, merging = _read_layer(item, base, epsg, kind=identifier_kind)
        if len(frame) and not frame.geom_type.isin(["Point"]).all():
            raise ValueError(f"{item.title}: a measurement layer holds single points")
        kinds, undeclared = _types(item, frame)
        source_type = (
            frame[_column(frame, item.type.field)].map(_text)
            if not isinstance(item.type, str)
            else pd.Series(item.type, index=frame.index)
        )
        fields = {
            name: frame[_column(frame, getattr(item, name))].tolist()
            if getattr(item, name) is not None
            else [None] * len(frame)
            for name in ("dip", "dip_direction", "strike")
        }
        identifiers = (
            frame[_column(frame, item.identifier)].map(_text).tolist()
            if item.identifier
            else [""] * len(frame)
        )
        correction = _grid_correction(item, frame, epsg)
        read = reasons = 0
        for position, row in enumerate(frame.itertuples(index=False)):
            if not kinds.iloc[position]:
                continue
            read += 1
            recorded = {
                name: _number(fields[name][position]) for name in ("dip", "dip_direction", "strike")
            }
            provenance = {
                "source_title": item.title,
                "source_file": row.source_file,
                "source_layer": row.source_layer,
                "source_row": int(row.source_row),
                "identifier": identifiers[position],
                "source_type": source_type.iloc[position],
                "recorded_dip_direction": _text(fields["dip_direction"][position]),
                "recorded_strike": _text(fields["strike"][position]),
                "recorded_dip": _text(fields["dip"][position]),
            }
            direction, check, reason = _attitude(
                item, recorded["dip_direction"], recorded["strike"], recorded["dip"]
            )
            if reason:
                reasons += 1
                set_aside.append({**provenance, "check": check, "reason": reason})
                continue
            grid = (direction + float(correction[position])) % 360.0
            point = row.geometry
            kept.append(
                {
                    **provenance,
                    "type": kinds.iloc[position],
                    "dip_direction_deg": round(grid, 2),
                    "dip_deg": recorded["dip"],
                    "strike_deg": round(float(plane_strike(grid)), 2),
                    "easting": float(point.x),
                    "northing": float(point.y),
                    "convention": item.convention,
                    "azimuth_reference": item.azimuth_reference,
                    "azimuth_correction_deg": round(float(correction[position]), 3),
                    "georeference": "recorded",
                    "position_sd_m": math.nan,
                }
            )
            geometries.append(point)
        sources.append(
            {
                "title": item.title,
                "kind": "measurements",
                "files": len(files),
                "rows": len(frame),
                **merging,
                "rows_of_declared_types": read,
                "kept": read - reasons,
                "set_aside": reasons,
                "undeclared_type_values": dict(sorted(undeclared.items())),
                "convention": item.convention,
                "azimuth_reference": item.azimuth_reference,
                "declination_deg": item.declination_deg,
                "declination_basis": item.declination_basis,
                "basis": item.basis,
            }
        )
    trench_rows, trench_sources = _trench_planes(spec, base, epsg)
    kept += trench_rows
    geometries += [Point(row["easting"], row["northing"]) for row in trench_rows]
    sources += trench_sources
    for number, row in enumerate(kept, start=1):
        row["measurement_id"] = f"M{number:04d}"
    measured = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.DataFrame(kept, columns=list(MEASUREMENT_COLUMNS)),
        geometry=geometries,
        crs=f"EPSG:{epsg}",
    )
    return Measurements(measured, pd.DataFrame(set_aside, columns=list(SET_ASIDE_COLUMNS)), sources)


def read_traces(spec: StructureSpec, base: Path, epsg: int) -> Traces:
    """Every declared trace layer's lines of declared types, in ``epsg``."""

    import geopandas as gpd

    frames = []
    sources = []
    for item in spec.traces:
        frame, files, merging = _read_layer(item, base, epsg, kind="")
        lines = frame.geom_type.isin(["LineString", "MultiLineString"])
        if not lines.all():
            raise ValueError(f"{item.title}: a trace layer holds lines, not {set(frame.geom_type)}")
        kinds, undeclared = _types(item, frame)
        source_type = (
            frame[_column(frame, item.type.field)].map(_text)
            if not isinstance(item.type, str)
            else pd.Series(item.type, index=frame.index)
        )
        declared = kinds.astype(bool)
        part = frame.loc[declared, ["geometry", "source_file", "source_row"]].assign(
            type=kinds[declared], source_type=source_type[declared], source_title=item.title
        )
        frames.append(part)
        sources.append(
            {
                "title": item.title,
                "kind": "traces",
                "files": len(files),
                "rows": len(frame),
                **merging,
                "kept": int(declared.sum()),
                "length_km": round(float(part.length.sum()) / 1000.0, 3),
                "undeclared_type_values": dict(sorted(undeclared.items())),
                "basis": item.basis,
            }
        )
    columns = ["type", "source_type", "source_title", "source_file", "source_row", "geometry"]
    if not frames:
        empty = gpd.GeoDataFrame(columns=columns, geometry="geometry", crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
        return Traces(empty, sources)
    merged = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
    return Traces(merged[columns], sources)


def _trench_planes(spec: StructureSpec, base: Path, epsg: int):
    """The measured planes of the declared trench logs as measurement rows, each at its chainage
    along its trench, and per source what was read. A plane whose code the source's layout gives
    no structure type is counted by its code and not read, as a layer's undeclared values are."""

    from mining_pipeline.core.geology import trench_logs

    if not spec.trench_logs:
        return [], []
    read = trench_logs.read_trench_logs(spec.trench_logs, base, epsg)
    rows: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    for source in spec.trench_logs:
        own = [trench for trench in read.trenches if trench.source == source.title]
        frames = [trench_logs.measured_planes(trench) for trench in own]
        frame = pd.concat(
            [item for item in frames if len(item)]
            or [pd.DataFrame(columns=trench_logs.PLANE_COLUMNS)],
            ignore_index=True,
        )
        typed = frame["structure_type"].fillna("").astype(str).ne("")
        for row in frame[typed].to_dict("records"):
            rows.append(
                {
                    "type": row["structure_type"],
                    "source_type": row["code"],
                    "dip_direction_deg": row["dip_direction_deg"],
                    "dip_deg": row["dip_deg"],
                    "strike_deg": row["strike_deg"],
                    "easting": row["easting"],
                    "northing": row["northing"],
                    "recorded_dip_direction": f"{row['recorded_dip_direction']:g}",
                    "recorded_strike": "",
                    "recorded_dip": f"{row['dip_deg']:g}",
                    "convention": "dip_direction",
                    "azimuth_reference": source.azimuth_reference,
                    "azimuth_correction_deg": row["azimuth_correction_deg"],
                    "identifier": f"{row['trench_id']} at {row['chainage_m']:g} m",
                    "source_title": source.title,
                    "source_file": row["source_file"],
                    "source_layer": row["source_layer"],
                    "source_row": int(row["source_row"]),
                    "georeference": row["georeference"],
                    "position_sd_m": math.nan
                    if row["position_sd_m"] is None
                    else float(row["position_sd_m"]),
                }
            )
        record = next(item for item in read.sources if item["title"] == source.title)
        sources.append(
            {
                "title": source.title,
                "kind": "trench_logs",
                "files": record["files"],
                "refused": [item for item in read.refused if item["source"] == source.title],
                "trenches": [trench.trench_id for trench in own],
                "not_placed": record["not_placed"],
                "one_chainage": record["one_chainage"],
                "rows": len(frame),
                "kept": int(typed.sum()),
                "undeclared_type_values": dict(sorted(Counter(frame.loc[~typed, "code"]).items())),
                "georeference": source.georeference,
                "azimuth_reference": source.azimuth_reference,
                "declination_deg": source.declination_deg,
                "declination_basis": source.declination_basis,
                "basis": source.basis,
            }
        )
    return rows, sources
