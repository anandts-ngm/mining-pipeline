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
the row aside, because one of the two numbers is wrong and the row does not say which; a strike
written as the dip direction turned 180 degrees is its own check. One entry slip is recovered by
a stated rule, never by editing the source: a dip beyond 90 that is a strike of the recorded dip
direction, beside a strike field holding a dip, is read with the two fields swapped, and the row
records the correction (:data:`SWAPPED`).

Every reading is converted to the dip direction and dip of the plane, the dip direction measured
clockwise from grid north of the project's coordinate system. A row whose numbers cannot be
read, lie outside their range or contradict each other is set aside with its reason. A row that
names no structure, its type field empty or of a value the declaration does not name, is counted
by its value and not read: as "no attitude" where it holds no attitude number, a station or a
pattern symbol, and as an undeclared type where it does. An empty type field may be declared as
a type (:data:`BLANK`), so an attitude whose source does not say what it is can be read as
``undifferentiated``. Every kept row keeps its source file, layer, row, identifier and the
values as recorded.

A field record synced twice with different edits and the same edit time keeps both versions
(``field_mapping._deduplicate``). Versions that agree on the type and the attitude are one
pole. Versions that differ give a pole each under the method of record; under the declaration's
``attitude_versions`` ``withheld`` (laid from the processing standard, :func:`load`; audit
STR-01, a change of method the owner has not approved) they give none, set aside until a
geologist's adjudication (:class:`Adjudication`) names the version that holds.

A trace layer (:class:`TraceLayer`) is a line layer of mapped structures (faults, veins,
contacts, dykes, bedding form lines), each with its declared type.

Trench logs (``trench_logs``, :class:`~mining_pipeline.core.geology.trench_logs.TrenchLogSource`)
add their veins' and structures' attitudes, each at its chainage along its trench, flagged by
the trench's georeference and its position uncertainty; the other rows are ``recorded`` points.
The planes of one type in one trench that repeat one recorded attitude are one reading, kept as
one row with the number of drawn planes it stands for (``merged_rows``).
"""

from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Literal, Self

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
    "Adjudication",
    "TYPES",
    "MeasurementLayer",
    "Measurements",
    "SourceLayer",
    "StructureSpec",
    "TraceLayer",
    "Traces",
    "ValueTypes",
    "declared_types",
    "grid_convergence",
    "load",
    "plane_strike",
    "read_measurements",
    "read_source",
    "read_traces",
    "source_paths",
    "undeclared_values",
    "value_label",
]

MEASUREMENT_COLUMNS = (
    "measurement_id", "type", "source_type", "dip_direction_deg", "dip_deg", "strike_deg",
    "easting", "northing", "recorded_dip_direction", "recorded_strike", "recorded_dip",
    "convention", "azimuth_reference", "azimuth_correction_deg", "field_correction",
    "merged_rows", "identifier", "source_title", "source_file", "source_layer", "source_row",
    "georeference", "position_sd_m",
)  # fmt: skip
#: What a type field's empty value is declared as: ``"undifferentiated": [""]`` reads the rows
#: whose type field is empty, an attitude whose source does not say what it is.
BLANK = ""
#: How a row's correction is recorded where its dip and strike were entered in each other's fields.
SWAPPED = "dip and strike fields swapped on entry"
#: The check of a version of a field record withheld because its versions differ.
VERSIONS_DIFFER = "versions of one record differ in type or attitude"
#: How close an adjudication's dip direction and dip must lie to a version's, in degrees; the
#: readings are kept to two decimals.
ADJUDICATION_TOLERANCE_DEG = 0.01
SET_ASIDE_COLUMNS = (
    "source_title", "source_file", "source_layer", "source_row", "identifier", "source_type",
    "recorded_dip_direction", "recorded_strike", "recorded_dip", "check", "reason",
)  # fmt: skip


class ValueTypes[T: str](BaseModel):
    """The field holding each row's type and which of its values name each type ``T`` (a
    structure type here, a kind of the 3-D view's geology layers in ``products.scene_geology``),
    which a refusal calls by ``_named``. Values are matched with surrounding spaces ignored;
    :data:`BLANK` names the empty field."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    _named: ClassVar[str] = "type"

    field: str = Field(min_length=1)
    values: dict[T, tuple[str, ...]]

    @model_validator(mode="after")
    def _one_type_per_value(self) -> Self:
        seen = Counter(value.strip() for values in self.values.values() for value in values)
        repeated = sorted(value for value, count in seen.items() if count > 1)
        if repeated:
            raise ValueError(f"values naming more than one {self._named}: {repeated}")
        if not seen:
            raise ValueError("a type field must name at least one value")
        return self


class TypeField(ValueTypes[StructureType]):
    """The field holding each row's structure type and which of its values name each type."""

    _named: ClassVar[str] = "structure type"


class SourceLayer(BaseModel):
    """One declared vector source: a layer of a file, or of every file a pattern matches below a
    folder, read by :func:`read_source`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1)
    path: str = Field(min_length=1)
    layer: str | None = None
    #: Every file below ``path`` matching this pattern is read and the copies of one record
    #: (device resyncs, extracted archives) are kept once, as QField captures are unioned.
    glob: str | None = None
    #: What the source is: field compass readings, attitudes digitised from a map, and so on.
    basis: str = ""


class _Layer(SourceLayer):
    type: StructureType | TypeField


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


class Adjudication(BaseModel):
    """A geologist's choice of the version that holds of a field record whose versions differ
    in type or attitude, read under ``attitude_versions`` ``withheld``. The version is named as
    the reading lists it under ``versions_differing_attitude``: the measurement layer's title,
    the record's identifier, and the version's type and grid dip direction and dip."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1)
    identifier: str = Field(min_length=1)
    type: StructureType
    dip_direction_deg: float = Field(ge=0.0, le=360.0)
    dip_deg: float = Field(ge=0.0, le=90.0)
    #: Who chose the version, and from what (the field book, a photograph, a revisit).
    basis: str = Field(min_length=1)


class StructureSpec(BaseModel):
    """A licence's structure declaration. Paths are relative to the declaration's folder."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    measurements: tuple[MeasurementLayer, ...] = ()
    traces: tuple[TraceLayer, ...] = ()
    trench_logs: tuple[TrenchLogSource, ...] = ()
    #: What a field record whose versions differ in type or attitude gives: ``each`` (the
    #: method of record) a pole per version, ``withheld`` none until an adjudication names the
    #: version that holds. Its value is the processing standard's unless the declaration names
    #: it under ``standard_exceptions`` (:func:`load`).
    attitude_versions: Literal["each", "withheld"] = "each"
    adjudications: tuple[Adjudication, ...] = ()
    standard_exceptions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _unique_titles(self) -> Self:
        titles = [item.title for item in (*self.measurements, *self.traces, *self.trench_logs)]
        repeated = sorted({title for title in titles if titles.count(title) > 1})
        if repeated:
            raise ValueError(f"structure layers declared more than once: {repeated}")
        return self

    @model_validator(mode="after")
    def _adjudications_where_read(self) -> Self:
        if self.adjudications and self.attitude_versions != "withheld":
            raise ValueError("adjudications are read only under attitude_versions withheld")
        layers = {item.title for item in self.measurements}
        unknown = sorted({item.title for item in self.adjudications} - layers)
        if unknown:
            raise ValueError(f"adjudications name no declared measurement layer: {unknown}")
        named = Counter((item.title, item.identifier) for item in self.adjudications)
        repeated = sorted(key for key, count in named.items() if count > 1)
        if repeated:
            raise ValueError(f"records adjudicated more than once: {repeated}")
        return self


def load(path: Path) -> StructureSpec:
    """The structure declaration at ``path``, laid over the processing standard's
    ``structure_declaration`` section, so a licence changes its rule only under
    ``standard_exceptions`` with the reason."""

    from mining_pipeline.core.processing_standard import (
        STRUCTURE_DECLARATION,
        lay_standard,
        processing_standard,
    )

    document = json.loads(Path(path).read_text(encoding="utf-8"))
    standard = processing_standard()[STRUCTURE_DECLARATION]["specification"]
    return StructureSpec.model_validate(
        lay_standard(document, standard, label="structure declaration")
    )


def layer_files(item: SourceLayer, base: Path) -> list[Path]:
    """The files a source layer names: its path, or each file its glob matches beneath it."""

    root = beside(item.path, base)
    if item.glob is None:
        return [root]
    return sorted(path for path in root.glob(item.glob) if path.is_file())


def source_paths(spec: StructureSpec, base: Path) -> list[Path]:
    """Every file the declaration names, its glob patterns expanded, with the trench logs' and
    the layouts they are read by."""

    from mining_pipeline.core.geology import trench_logs

    found = [
        path for item in (*spec.measurements, *spec.traces) for path in layer_files(item, base)
    ]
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


def read_source(item: SourceLayer, base: Path, epsg: int, *, kind: str = ""):
    """A declared source's rows in ``epsg`` with ``source_file`` and ``source_row``, the files
    read, and what the merging of copies decided.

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

    files = layer_files(item, base)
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
    merging: dict[str, Any] = {
        "copies_dropped": 0, "merge_copies": [], "versions_replaced": [], "edit_conflicts": [],
    }  # fmt: skip
    if (item.glob is not None or merge_provenance(merged)) and len(merged):
        merged, _ = _fold_case_variant_columns(merged, kind)
        result = _deduplicate(merged, kind)
        merging = {
            "copies_dropped": result.dropped,
            "merge_copies": [_merge_copy(copy, root) for copy in result.merge_copies],
            "versions_replaced": [_merge_copy(version, root) for version in result.superseded],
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
    """A merge copy's or a replaced version's record with each capture written as its file,
    layer and row."""

    def where(capture: str) -> str:
        name, layer, row = capture.split("\t")
        return f"{root / name if name else root} | {layer} | row {row}"

    captures = ("kept_capture", "copy_capture", "replaced_capture")
    return {
        key: where(value) if key in captures and value else value for key, value in copy.items()
    }


def declared_types(declared: str | ValueTypes, frame) -> tuple[pd.Series, pd.Series]:
    """Each row's type as ``declared`` names it, one type for every row or a :class:`ValueTypes`
    reading a field (empty where its value is not declared), and its type value as recorded
    (:data:`BLANK` for an empty field)."""

    if isinstance(declared, str):
        return pd.Series(declared, index=frame.index), pd.Series(declared, index=frame.index)
    raw = frame[_column(frame, declared.field)].astype("string").str.strip().fillna(BLANK)
    lookup = {value.strip(): kind for kind, values in declared.values.items() for value in values}
    return raw.map(lambda value: lookup.get(value, "")).astype(str), raw.astype(str)


def undeclared_values(kinds: pd.Series, values: pd.Series) -> Counter:
    """How many rows hold each type value :func:`declared_types` names no type for, an empty
    field counted as ``(blank)``."""

    return Counter(value_label(value) for value in values[~kinds.astype(bool)])


def value_label(value: str) -> str:
    return "(blank)" if value == BLANK else value


def _number(value) -> float:
    if isinstance(value, str):
        value = value.strip()
    return as_float(value)


def _axial_difference(a: float, b: float) -> float:
    """The angle between two lines of azimuth ``a`` and ``b``, 0-90 degrees."""

    difference = abs(a - b) % 180.0
    return min(difference, 180.0 - difference)


@dataclass(frozen=True)
class _Reading:
    """A row's plane under its layer's convention: the recorded dip direction and the dip, with
    the correction applied to read them (:data:`SWAPPED`), or NaN with the check the row failed
    (the same words for every row that fails it) and the reason, which gives the row's values."""

    direction: float
    dip: float
    check: str = ""
    reason: str = ""
    correction: str = ""


def _failed(check: str, reason: str | None = None) -> _Reading:
    return _Reading(math.nan, math.nan, check, reason or check)


def _swapped(item: MeasurementLayer, dip_direction, strike, dip) -> bool:
    """Whether a row's dip and strike were entered in each other's fields: under the dip
    direction convention its dip field holds an azimuth beyond 90 that is a strike of the
    recorded dip direction (perpendicular to it within the tolerance) and its strike field a
    value within 0-90. Nudengiin Khar's NK26-304-1 records dip 325, strike 80 and dip direction
    55: 325 is the right-hand strike of a plane dipping towards 055, and 80 its dip."""

    return (
        item.convention == "dip_direction"
        and all(math.isfinite(value) for value in (dip_direction, strike, dip))
        and 90.0 < dip <= 360.0
        and 0.0 <= strike <= 90.0
        and 0.0 <= dip_direction <= 360.0
        and abs(90.0 - _axial_difference(dip_direction, dip)) <= item.strike_tolerance_deg
    )


def _attitude(item: MeasurementLayer, dip_direction, strike, dip) -> _Reading:
    """The recorded plane of a row under the layer's convention (:class:`_Reading`)."""

    correction = ""
    if _swapped(item, dip_direction, strike, dip):
        dip, strike, correction = strike, dip, SWAPPED
    if not math.isfinite(dip):
        return _failed("no dip")
    if not 0.0 <= dip <= 90.0:
        return _failed("dip outside 0-90 degrees", f"dip {dip:g} outside 0-90 degrees")
    for name, value in (("dip direction", dip_direction), ("strike", strike)):
        if math.isfinite(value) and not 0.0 <= value <= 360.0:
            return _failed(
                f"{name} outside 0-360 degrees", f"{name} {value:g} outside 0-360 degrees"
            )
    tolerance = item.strike_tolerance_deg
    if item.convention == "dip_direction":
        if not math.isfinite(dip_direction):
            return _failed("no dip direction")
        if math.isfinite(strike):
            off = abs(90.0 - _axial_difference(dip_direction, strike))
            # A strike written as the azimuth opposite the dip direction runs down the dip, not
            # along the strike line; which of the two numbers is meant the row does not say.
            if abs((strike - dip_direction) % 360.0 - 180.0) <= tolerance:
                return _failed(
                    "strike written as the dip direction plus or minus 180 degrees",
                    f"strike {strike:g} is the dip direction {dip_direction:g} turned "
                    f"{(strike - dip_direction) % 360.0:.0f} degrees",
                )
            if off > tolerance:
                return _failed(
                    "strike not perpendicular to the dip direction",
                    f"strike {strike:g} is {off:.0f} degrees from perpendicular to the dip "
                    f"direction {dip_direction:g}",
                )
        return _Reading(dip_direction % 360.0, dip, correction=correction)
    if not math.isfinite(strike):
        return _failed("no strike")
    expected = (strike + 90.0) % 360.0
    if math.isfinite(dip_direction):
        off = abs((dip_direction - expected + 180.0) % 360.0 - 180.0)
        if off > tolerance:
            return _failed(
                "dip direction off the right-hand rule",
                f"dip direction {dip_direction:g} is {off:.0f} degrees from the right-hand rule's "
                f"{expected:g} for strike {strike:g}",
            )
    return _Reading(expected, dip, correction=correction)


def _grid_correction(item: MeasurementLayer, frame, epsg: int) -> np.ndarray:
    """What is added to each recorded azimuth to measure it from grid north."""

    return azimuth_correction(
        item.azimuth_reference, item.declination_deg, frame.geometry.x, frame.geometry.y, epsg
    )


def _text(value) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return ""
    return str(value).strip()


def _agrees(row: dict[str, Any], adjudication: Adjudication) -> bool:
    turn = abs(row["dip_direction_deg"] - adjudication.dip_direction_deg) % 360.0
    return (
        row["type"] == adjudication.type
        and min(turn, 360.0 - turn) <= ADJUDICATION_TOLERANCE_DEG
        and abs(row["dip_deg"] - adjudication.dip_deg) <= ADJUDICATION_TOLERANCE_DEG
    )


def _set_aside_version(row: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        **{name: row[name] for name in SET_ASIDE_COLUMNS[:-2]},
        "check": VERSIONS_DIFFER,
        "reason": reason,
    }


def _one_pole_per_record(
    kept: list[dict[str, Any]],
    geometries: list,
    start: int,
    *,
    withheld: bool = False,
    adjudications: tuple[Adjudication, ...] = (),
):
    """Merge, in place from ``start``, the versions of one field record that agree on what was
    measured: one record is one observation, so versions whose edits changed only a note (synced
    twice with the same edit time, so neither replaces the other) give one pole, with
    ``merged_rows`` counting them. Versions whose type or attitude differ stay apart, as the
    record's alternatives, or under ``withheld`` give no pole: each is set aside, unless one of
    ``adjudications`` (this layer's) names the version that holds, which is kept once. Returns
    both lists of records, each with its captures and the differing ones with their versions,
    and the rows set aside."""

    def capture(row: dict[str, Any]) -> str:
        return f"{row['source_file']} | {row['source_layer']} | row {row['source_row']}"

    groups: dict[str, list[int]] = {}
    for index in range(start, len(kept)):
        label = kept[index].get("edit_record")
        if label is not None and label == label:
            groups.setdefault(str(label), []).append(index)
    one_attitude, differing, set_aside, drop = [], [], [], set()
    used: Counter = Counter()
    for indices in groups.values():
        measured = {
            (kept[i]["type"], kept[i]["dip_direction_deg"], kept[i]["dip_deg"]) for i in indices
        }
        identifier = kept[indices[0]]["identifier"]
        record = {"identifier": identifier, "captures": [capture(kept[i]) for i in indices]}
        if len(measured) == 1 and len(indices) > 1:
            kept[indices[0]]["merged_rows"] = len(indices)
            drop.update(indices[1:])
            one_attitude.append(record)
            continue
        if len(measured) == 1:
            continue
        record["versions"] = [
            {"type": t, "dip_direction_deg": direction, "dip_deg": dip}
            for t, direction, dip in sorted(measured)
        ]
        differing.append(record)
        if not withheld:
            continue
        chosen = [item for item in adjudications if item.identifier == identifier]
        holding = [i for i in indices if chosen and _agrees(kept[i], chosen[0])]
        if chosen and not holding:
            raise ValueError(
                f"the adjudication of {identifier} names no version of it: {record['versions']}"
            )
        if chosen:
            used[chosen[0]] += 1
            kept[holding[0]]["merged_rows"] = len(holding)
            drop.update(holding[1:])
            reason = f"a geologist adjudicated another version to hold ({chosen[0].basis})"
            record["resolution"] = "adjudicated"
        else:
            reason = (
                f"the versions of {identifier or 'the record'} differ in type or attitude; "
                "withheld until a geologist adjudicates which holds"
            )
            record["resolution"] = "withheld"
        for i in indices:
            if i not in holding:
                set_aside.append(_set_aside_version(kept[i], reason))
                drop.add(i)
    stale = sorted(item.identifier for item in adjudications if used[item] != 1)
    if withheld and stale:
        raise ValueError(
            f"adjudications name no record, or several, whose versions differ: {stale}"
        )
    for index in sorted(drop, reverse=True):
        del kept[index], geometries[index]
    return one_attitude, differing, set_aside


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
        frame, files, merging = read_source(item, base, epsg, kind=identifier_kind)
        if len(frame) and not frame.geom_type.isin(["Point"]).all():
            raise ValueError(f"{item.title}: a measurement layer holds single points")
        kinds, values = declared_types(item.type, frame)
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
        records = frame["edit_record"].tolist() if "edit_record" in frame else [None] * len(frame)
        first_kept = len(kept)
        read = reasons = 0
        corrected: list[str] = []
        no_attitude: Counter = Counter()
        untyped: Counter = Counter()
        for position, row in enumerate(frame.itertuples(index=False)):
            recorded = {
                name: _number(fields[name][position]) for name in ("dip", "dip_direction", "strike")
            }
            value = values.iloc[position]
            # A row naming no structure, its type empty or not declared, records a structure only
            # where it holds an attitude: QField writes every station, a lithology or a sample
            # point too, to the observation layer, and a map's pattern symbols share its dip
            # symbols' layer. A row naming a declared type without its numbers is set aside.
            if not any(math.isfinite(number) for number in recorded.values()) and (
                value == BLANK or not kinds.iloc[position]
            ):
                no_attitude[value_label(value)] += 1
                continue
            if not kinds.iloc[position]:
                untyped[value_label(value)] += 1
                continue
            read += 1
            provenance = {
                "source_title": item.title,
                "source_file": row.source_file,
                "source_layer": row.source_layer,
                "source_row": int(row.source_row),
                "identifier": identifiers[position],
                "source_type": value,
                "recorded_dip_direction": _text(fields["dip_direction"][position]),
                "recorded_strike": _text(fields["strike"][position]),
                "recorded_dip": _text(fields["dip"][position]),
            }
            reading = _attitude(
                item, recorded["dip_direction"], recorded["strike"], recorded["dip"]
            )
            if reading.reason:
                reasons += 1
                set_aside.append({**provenance, "check": reading.check, "reason": reading.reason})
                continue
            if reading.correction:
                corrected.append(identifiers[position] or f"row {int(row.source_row)}")
            grid = (reading.direction + float(correction[position])) % 360.0
            point = row.geometry
            kept.append(
                {
                    **provenance,
                    "type": kinds.iloc[position],
                    "dip_direction_deg": round(grid, 2),
                    "dip_deg": reading.dip,
                    "strike_deg": round(float(plane_strike(grid)), 2),
                    "easting": float(point.x),
                    "northing": float(point.y),
                    "convention": item.convention,
                    "azimuth_reference": item.azimuth_reference,
                    "azimuth_correction_deg": round(float(correction[position]), 3),
                    "field_correction": reading.correction,
                    "merged_rows": 1,
                    "georeference": "recorded",
                    "position_sd_m": math.nan,
                    "edit_record": records[position],
                }
            )
            geometries.append(point)
        one_attitude, differing, withheld = _one_pole_per_record(
            kept, geometries, first_kept,
            withheld=spec.attitude_versions == "withheld",
            adjudications=tuple(a for a in spec.adjudications if a.title == item.title),
        )  # fmt: skip
        set_aside += withheld
        sources.append(
            {
                "title": item.title,
                "kind": "measurements",
                "files": len(files),
                "rows": len(frame),
                **merging,
                "rows_of_declared_types": read,
                "kept": len(kept) - first_kept,
                "set_aside": reasons,
                "versions_one_attitude": one_attitude,
                "versions_differing_attitude": differing,
                "attitude_versions": spec.attitude_versions,
                "versions_withheld": len(withheld),
                "corrected": corrected,
                "no_attitude": dict(sorted(no_attitude.items())),
                "undeclared_type_values": dict(sorted(untyped.items())),
                "convention": item.convention,
                "azimuth_reference": item.azimuth_reference,
                "declination_deg": item.declination_deg,
                "declination_basis": item.declination_basis,
                "basis": item.basis,
            }
        )
    for row in kept:
        row.pop("edit_record", None)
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
        frame, files, merging = read_source(item, base, epsg)
        lines = frame.geom_type.isin(["LineString", "MultiLineString"])
        if not lines.all():
            raise ValueError(f"{item.title}: a trace layer holds lines, not {set(frame.geom_type)}")
        kinds, values = declared_types(item.type, frame)
        declared = kinds.astype(bool)
        undeclared = undeclared_values(kinds, values)
        part = frame.loc[declared, ["geometry", "source_file", "source_row"]].assign(
            type=kinds[declared], source_type=values[declared], source_title=item.title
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
    no structure type is counted by its code and not read, as a layer's undeclared values are.
    The planes of one type in one trench that repeat one recorded attitude are one row
    (:func:`_one_reading`)."""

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
        repeats: list[dict[str, Any]] = []
        keys = ["trench_id", "structure_type", "recorded_dip_direction", "dip_deg"]
        for _, group in frame[typed].groupby(keys, sort=False, dropna=False):
            readings = group.sort_values("chainage_m").to_dict("records")
            rows.append(_one_reading(readings, source))
            if len(readings) > 1:
                first = readings[0]
                repeats.append(
                    {
                        "trench": first["trench_id"], "type": first["structure_type"],
                        "recorded_dip_direction": first["recorded_dip_direction"],
                        "dip": first["dip_deg"],
                        "chainages_m": [row["chainage_m"] for row in readings],
                    }
                )  # fmt: skip
        merged = sum(len(repeat["chainages_m"]) - 1 for repeat in repeats)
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
                "kept": int(typed.sum()) - merged,
                "repeats_merged": merged,
                "repeated_readings": repeats,
                "undeclared_type_values": dict(sorted(Counter(frame.loc[~typed, "code"]).items())),
                "georeference": source.georeference,
                "azimuth_reference": source.azimuth_reference,
                "declination_deg": source.declination_deg,
                "declination_basis": source.declination_basis,
                "basis": source.basis,
            }
        )
    return rows, sources


def _one_reading(readings: list[dict[Any, Any]], source) -> dict[str, Any]:
    """One measurement row of the trench planes ``readings``, which repeat one recorded attitude
    of one type in one trench, at their mean position, its identifier naming every chainage.

    A wall log writes one compass reading on each fracture of a set it draws: Altan Jim's CH003
    writes 100/35 on five fractures 2.16-2.63 m along the trench and CH007 285/75 on three.
    Counted once per drawing, the five weighed one reading five times in every statistic of the
    joints, which assume independent measurements (Fisher, Lewis and Embleton 1987); repeats of
    one measurement are pseudoreplicates (Hurlbert 1984, Ecological Monographs 54, 187-211)."""

    first = readings[0]
    chainages = ", ".join(f"{row['chainage_m']:g}" for row in readings)
    return {
        "type": first["structure_type"],
        "source_type": first["code"],
        "dip_direction_deg": first["dip_direction_deg"],
        "dip_deg": first["dip_deg"],
        "strike_deg": first["strike_deg"],
        "easting": float(np.mean([row["easting"] for row in readings])),
        "northing": float(np.mean([row["northing"] for row in readings])),
        "recorded_dip_direction": f"{first['recorded_dip_direction']:g}",
        "recorded_strike": "",
        "recorded_dip": f"{first['dip_deg']:g}",
        "convention": "dip_direction",
        "azimuth_reference": source.azimuth_reference,
        "azimuth_correction_deg": first["azimuth_correction_deg"],
        "field_correction": "",
        "merged_rows": len(readings),
        "identifier": f"{first['trench_id']} at {chainages} m",
        "source_title": source.title,
        "source_file": first["source_file"],
        "source_layer": first["source_layer"],
        "source_row": int(first["source_row"]),
        "georeference": first["georeference"],
        "position_sd_m": math.nan
        if first["position_sd_m"] is None
        else float(first["position_sd_m"]),
    }
