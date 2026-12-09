"""QField capture databases, unioned into one field dataset.

A recon campaign does not arrive as one file. Each geologist syncs their own device, so the
record is a pile of dated per-person archives, and alongside them sits a periodically compiled
master. Neither is sufficient on its own: the master is a snapshot that stops at the day it was
compiled, and the per-device captures only hold what that person walked. Reading one and calling
it the campaign silently discards the rest.

The two shapes also disagree about their own column names - the master renamed ``observation_id``
to ``obs_id`` and quietly fixed a ``rock_discription`` typo that the field template still carries.
Aliasing them onto one vocabulary here is what lets everything downstream ask a single question
of the whole campaign.
"""

from __future__ import annotations

import itertools
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core.datasets.ingestion import IngestFailure

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import geopandas as gpd

__all__ = [
    "CANONICAL_COLUMNS",
    "FieldCapture",
    "FieldDataset",
    "FieldMappingError",
    "IngestFailure",
    "discover_captures",
    "is_capture_archive",
    "layer_kind",
    "read_campaign",
]


class FieldMappingError(Exception):
    """The capture set cannot be read as QField output."""

    def __init__(
        self,
        message: str,
        *,
        ingest_failures: tuple[IngestFailure, ...] = (),
    ) -> None:
        super().__init__(message)
        self.ingest_failures = ingest_failures


#: Canonical column name -> the spellings found across template versions. Order is preference:
#: whichever alias a layer actually carries is renamed to the first entry.
CANONICAL_COLUMNS: dict[str, tuple[str, ...]] = {
    "observation_id": ("observation_id", "obs_id"),
    "planned_point_id": ("planned_point_id", "planned_obs_id"),
    "rock_description": ("rock_description", "rock_discription"),
}

#: The layer kinds a capture may contribute. Anything unrecognised is carried through untouched
#: under its own name rather than dropped, so a new template version degrades to "extra layer"
#: instead of to silent data loss.
_KINDS: tuple[str, ...] = (
    "observation",
    "sample",
    "structure",
    "track",
    "plan_route",
    "plan_point",
    "license_boundary",
)

#: Everything that is not a word: date stamps, ordinals, separators.
_NON_WORD = re.compile(r"[^a-z]+")


def _tokens(name: str) -> list[str]:
    """The words in a layer name, with dates, ordinals and separators discarded.

    Capture layers are named by whoever made them that morning, so the same thing arrives as
    ``route_0610``, ``route_20260608``, ``qfield_plan_route`` and ``Structure2_20260602``. What
    survives stripping the numbers is the part that carries meaning.
    """

    return [token for token in _NON_WORD.split(name.strip().casefold()) if token]


def layer_kind(name: str) -> str | None:
    """Map a layer name onto a canonical kind, or ``None`` if it is not one of ours."""

    tokens = _tokens(name)
    if not tokens:
        return None
    joined = "_".join(tokens)
    if joined in _KINDS:
        return joined
    words = set(tokens)
    if "license" in words and "boundary" in words:
        return "license_boundary"
    # A trench (shurf) point is not a planned traverse station; keep it out of both.
    if "shurf" in words:
        return None
    if "route" in words:
        return "plan_route"
    if words & {"point", "points"}:
        return "plan_point"
    for kind in ("observation", "sample", "structure", "track"):
        if kind in words:
            return kind
    return None


@dataclass(frozen=True)
class FieldCapture:
    """One capture database, and where it came from."""

    archive: Path
    inner_path: str
    #: Device owner, taken from the archive name (``20260610_11AZ`` -> ``AZ``).
    geologist: str
    is_master: bool

    @property
    def uri(self) -> str:
        """A GDAL path that reads the database in place, without expanding the archive."""

        return f"/vsizip/{self.archive.as_posix()}/{self.inner_path}"

    @property
    def label(self) -> str:
        return f"{self.archive.stem}:{Path(self.inner_path).name}"


@dataclass
class FieldDataset:
    """The merged campaign, one GeoDataFrame per kind."""

    layers: dict[str, gpd.GeoDataFrame] = field(default_factory=dict)
    captures: list[FieldCapture] = field(default_factory=list)
    #: Records dropped per kind because they genuinely repeated. QField resyncs do repeat a
    #: record; they are dropped but counted, because a rising count means a device is
    #: re-uploading rather than that the campaign grew.
    duplicates: dict[str, int] = field(default_factory=dict)
    #: Identifiers carried by records at more than one location. Both are kept - two places is
    #: two records - but a shared identifier is a field data-entry error that has to be visible,
    #: because every downstream join on that identifier will be ambiguous.
    identifier_conflicts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Per kind, each record replaced by a strictly newer edit of itself: the identifier, the
    #: capture and edit time kept, and the capture and edit time replaced.
    superseded_edits: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    #: Identifiers edited at one place into different versions with no strictly newer valid
    #: edit time among them. Every version is kept and flagged ``edit_conflict``: choosing one
    #: would be a guess about which observation the geologist meant.
    edit_conflicts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Per kind, records whose two spellings of one field carried different values; the folded
    #: column keeps the first, and the row here says what the other spelling said.
    alias_conflicts: dict[str, list[dict]] = field(default_factory=dict)
    #: Layer names found in a capture that this module does not recognise, with how many features
    #: each held. Recording them is the difference between "the campaign has no vein data" and
    #: "the vein data is in a layer nobody mapped".
    unrecognised_layers: dict[str, int] = field(default_factory=dict)
    #: Real archive/database/layer candidates that were discovered but could not be read.
    ingest_failures: list[IngestFailure] = field(default_factory=list)

    def count(self, kind: str) -> int:
        frame = self.layers.get(kind)
        return 0 if frame is None else len(frame)

    def reconciliation_notes(self) -> list[str]:
        """One line per kind for each decision about versions of a record a reader must see."""

        notes = [
            f"{kind}: {len(audits)} record(s) replaced by a later edit of themselves (edit times "
            "decide); the replaced versions are listed in the source inventory."
            for kind, audits in sorted(self.superseded_edits.items())
        ]
        notes += [
            f"{kind}: identifier(s) {', '.join(ids)} edited at one place into different versions "
            "with no later edit time; every version kept and flagged edit_conflict."
            for kind, ids in sorted(self.edit_conflicts.items())
        ]
        notes += [
            f"{kind}: {len(rows)} record(s) whose two spellings of one field disagree; the first "
            "value kept, both listed in the source inventory."
            for kind, rows in sorted(self.alias_conflicts.items())
        ]
        return notes


#: ``20260610_11AZ`` -> ``AZ``; ``20260613_SH`` -> ``SH``.
_GEOLOGIST = re.compile(r"([A-Za-z]{2,4})$")


def is_capture_archive(path: str | Path) -> bool:
    """Select QField database ZIPs while excluding their attachment-only sidecars."""

    candidate = Path(path)
    stem = candidate.stem.casefold()
    return (
        candidate.suffix.casefold() == ".zip"
        and not stem.endswith("_attachments")
        and not stem.startswith("delete")
    )


def _geologist_from(name: str) -> str:
    matched = _GEOLOGIST.search(Path(name).stem)
    return matched.group(1).upper() if matched else "UNKNOWN"


def _discover_captures(
    root: str | Path,
) -> tuple[list[FieldCapture], list[IngestFailure], int]:
    """Return capture databases, failed archives, and the archive candidate count."""

    root = Path(root)
    if not root.is_dir():
        raise FieldMappingError(f"QField capture root does not exist: {root}")
    found: list[FieldCapture] = []
    failures: list[IngestFailure] = []
    archive_count = 0
    for archive in sorted(path for path in root.rglob("*.zip") if is_capture_archive(path)):
        archive_count += 1
        try:
            with zipfile.ZipFile(archive) as bundle:
                inner = [n for n in bundle.namelist() if n.casefold().endswith(".gpkg")]
        except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
            failures.append(
                IngestFailure.from_exception(
                    archive,
                    input_kind="qfield_archive",
                    stage="open_archive",
                    error=exc,
                )
            )
            continue
        if not inner:
            failures.append(
                IngestFailure(
                    source=archive,
                    input_kind="qfield_archive",
                    stage="discover_database",
                    error="archive contains no GeoPackage",
                )
            )
        for name in sorted(inner):
            found.append(
                FieldCapture(
                    archive=archive,
                    inner_path=name,
                    geologist=_geologist_from(archive.name),
                    is_master="master" in Path(name).name.casefold(),
                )
            )
    return found, failures, archive_count


def discover_captures(root: str | Path) -> list[FieldCapture]:
    """Every readable GeoPackage candidate inside QField archives below ``root``."""

    captures, _, _ = _discover_captures(root)
    return captures


def _canonicalise(frame: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    renames: dict[str, str] = {}
    for canonical, aliases in CANONICAL_COLUMNS.items():
        if canonical in frame.columns:
            continue
        for alias in aliases:
            if alias in frame.columns:
                renames[alias] = canonical
                break
    return frame.rename(columns=renames) if renames else frame


def read_campaign(root: str | Path, *, target_epsg: int | None = None) -> FieldDataset:
    """Read and union every capture below ``root``.

    The master and the per-device captures are unioned rather than reconciled: on this campaign
    their identifier ranges do not intersect at all, because the master stops where the later
    field days begin. Deduplication is by identifier and only removes a record that genuinely
    repeats, which is a device resync artefact rather than two observations.
    """

    import geopandas as gpd
    import pandas as pd

    captures, failures, archive_count = _discover_captures(root)
    if not captures:
        if failures:
            summary = "; ".join(failure.note() for failure in failures[:3])
            raise FieldMappingError(
                f"no QField capture database could be discovered from {archive_count} archive "
                f"candidate(s); {len(failures)} failed: {summary}",
                ingest_failures=tuple(failures),
            )
        raise FieldMappingError(f"no QField archives found below {root}")

    collected: dict[str, list[gpd.GeoDataFrame]] = {}
    duplicates: dict[str, int] = {}
    unrecognised: dict[str, int] = {}
    conflicts: dict[str, tuple[str, ...]] = {}
    readable_layers = 0
    for capture in captures:
        try:
            names = gpd.list_layers(capture.uri)["name"].tolist()
        except Exception as exc:  # noqa: BLE001 - record failure but retain other captures
            failures.append(
                IngestFailure.from_exception(
                    capture.archive,
                    input_kind="qfield_database",
                    stage="list_layers",
                    error=exc,
                    layer=capture.inner_path,
                )
            )
            continue
        if not names:
            failures.append(
                IngestFailure(
                    source=capture.archive,
                    input_kind="qfield_database",
                    stage="list_layers",
                    layer=capture.inner_path,
                    error="GeoPackage contains no layers",
                )
            )
            continue
        for name in names:
            kind = layer_kind(name)
            if kind is None:
                try:
                    skipped = gpd.read_file(capture.uri, layer=name)
                except Exception as exc:  # noqa: BLE001 - retain exact unreadable layer
                    unrecognised[name] = unrecognised.get(name, 0)
                    failures.append(
                        IngestFailure.from_exception(
                            capture.archive,
                            input_kind="qfield_layer",
                            stage="read_layer",
                            error=exc,
                            layer=name,
                        )
                    )
                else:
                    readable_layers += 1
                    unrecognised[name] = unrecognised.get(name, 0) + len(skipped)
                continue
            try:
                frame = gpd.read_file(capture.uri, layer=name)
            except Exception as exc:  # noqa: BLE001 - retain exact unreadable layer
                failures.append(
                    IngestFailure.from_exception(
                        capture.archive,
                        input_kind="qfield_layer",
                        stage="read_layer",
                        error=exc,
                        layer=name,
                    )
                )
                continue
            if not isinstance(frame, gpd.GeoDataFrame) or "geometry" not in frame.columns:
                readable_layers += 1
                label = f"{name} (attribute table)"
                unrecognised[label] = unrecognised.get(label, 0) + len(frame)
                continue
            try:
                if target_epsg is not None and frame.crs is None:
                    raise ValueError(
                        f"spatial layer has no declared CRS; cannot transform it to "
                        f"EPSG:{target_epsg}"
                    )
                if frame.empty:
                    readable_layers += 1
                    continue
                frame = _canonicalise(frame)
                frame["source_capture"] = capture.label
                frame["source_geologist"] = capture.geologist
                frame["source_is_master"] = capture.is_master
                if target_epsg is not None:
                    frame = frame.to_crs(epsg=target_epsg)
            except Exception as exc:  # noqa: BLE001 - a read layer still may be unusable
                failures.append(
                    IngestFailure.from_exception(
                        capture.archive,
                        input_kind="qfield_layer",
                        stage="normalise_layer",
                        error=exc,
                        layer=name,
                    )
                )
                continue
            readable_layers += 1
            collected.setdefault(kind, []).append(frame)

    if not readable_layers:
        summary = "; ".join(failure.note() for failure in failures[:3])
        raise FieldMappingError(
            f"none of {len(captures)} QField capture database(s) could be parsed; "
            f"{len(failures)} failed layer/database read(s): {summary}",
            ingest_failures=tuple(failures),
        )

    layers: dict[str, gpd.GeoDataFrame] = {}
    superseded: dict[str, list[dict[str, str]]] = {}
    edit_conflicts: dict[str, tuple[str, ...]] = {}
    alias_conflicts: dict[str, list[dict]] = {}
    for kind, frames in collected.items():
        merged = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            pd.concat(frames, ignore_index=True), crs=frames[0].crs, geometry="geometry"
        )
        merged, disagreements = _fold_case_variant_columns(merged, kind)
        if disagreements:
            alias_conflicts[kind] = disagreements
        result = _deduplicate(merged, kind)
        merged = result.frame
        if result.dropped:
            duplicates[kind] = result.dropped
        if result.superseded:
            superseded[kind] = result.superseded
        if result.conflicts:
            edit_conflicts[kind] = result.conflicts
        shared = _shared_identifiers(merged, kind)
        if shared:
            conflicts[kind] = shared
        layers[kind] = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            merged, crs=frames[0].crs, geometry="geometry"
        )

    return FieldDataset(
        layers=layers,
        captures=captures,
        duplicates=duplicates,
        identifier_conflicts=conflicts,
        superseded_edits=superseded,
        edit_conflicts=edit_conflicts,
        alias_conflicts=alias_conflicts,
        unrecognised_layers=unrecognised,
        ingest_failures=failures,
    )


def _fold_case_variant_columns(frame, kind: str = ""):
    """Coalesce columns whose names differ only in case into one. Returns the frame and the
    records whose spellings disagreed.

    Captures made on different mornings spell the same field ``Route_ID``, ``Route_id`` and
    ``route_ID``. Concatenating them yields three sparse columns, and a GeoPackage cannot hold
    them: field names there are case-insensitive, so writing the second one fails with
    ``FieldError: Error adding field``. Folding has to happen before deduplication as well as
    before writing, because three spellings of one value look like three different payloads to a
    content comparison.

    Usually a record populates only the spelling its own capture used, but one layer can carry
    two names that become one after aliasing (the template's ``Observation_ID`` beside the
    master's ``obs_id``, renamed ``observation_id``). Values are coalesced first-non-null, the
    canonical spelling kept as the column name, and any record whose spellings disagree is
    returned rather than resolved in silence.
    """

    import pandas as pd

    groups: dict[str, list[str]] = {}
    for column in frame.columns:
        if column == "geometry":
            continue
        groups.setdefault(str(column).casefold(), []).append(column)
    duplicated = {key: names for key, names in groups.items() if len(names) > 1}
    if not duplicated:
        return frame, []
    canonical = {name.casefold(): name for name in CANONICAL_COLUMNS}
    identifier = f"{kind}_id"
    disagreements: list[dict] = []
    for folded, names in duplicated.items():
        keep = next((n for n in names if n == canonical.get(folded)), names[0])
        values = frame[names]
        filled = values.notna()
        for position in range(len(frame)):
            present = {n: values.iloc[position][n] for n in names if filled.iloc[position][n]}
            if len({repr(v) for v in present.values()}) > 1:
                identity = next(
                    (
                        frame.iloc[position][n]
                        for n in groups.get(identifier.casefold(), [])
                        if pd.notna(frame.iloc[position][n])
                    ),
                    None,
                )
                disagreements.append(
                    {
                        "column": keep,
                        "record": None if identity is None else str(identity),
                        "values": {n: str(v) for n, v in present.items()},
                        "source_capture": str(frame.iloc[position].get("source_capture", "")),
                    }
                )
        combined = frame[keep]
        for other in names:
            if other != keep:
                combined = combined.combine_first(frame[other])
        frame[keep] = combined
        frame = frame.drop(columns=[name for name in names if name != keep])
    return frame, disagreements


def _shared_identifiers(frame, kind: str) -> tuple[str, ...]:
    """Identifiers on records at more than one place. Same-place versions of one record are an
    edit conflict, reported as such, not this data-entry error."""

    key = f"{kind}_id"
    if key not in frame.columns:
        return ()
    places = frame[[key]].assign(_place=frame.geometry.to_wkb().map(repr)).dropna(subset=[key])
    counts = places.drop_duplicates()[key].value_counts()
    return tuple(str(value) for value in counts[counts > 1].index)


#: Columns this module adds. They differ between copies of the same record, so a content
#: comparison has to ignore them or nothing would ever match.
_PROVENANCE = ("source_capture", "source_geologist", "source_is_master", "edit_conflict")

#: Columns QGIS's Merge Vector Layers tool (``native:mergevectorlayers``, with its default "Add
#: source layer information") adds to every record it merges: ``layer``, the name the input layer
#: had in the QGIS project, and ``path``, that layer's data source. Daily capture layers each carry
#: the days before them, so one record merged from two of them arrives twice, differing only
#: there. They say where a copy came from, not what was observed.
MERGE_PROVENANCE = ("layer", "path")


def merge_provenance(frame) -> tuple[str, ...]:
    """The columns of ``frame`` that QGIS's merge tool added, or none.

    The tool adds the two together, and adds neither name where an input layer already has a
    field of that name in any case, so the pair spelled exactly as the tool spells it is what
    marks a merge.
    """

    return MERGE_PROVENANCE if all(name in frame.columns for name in MERGE_PROVENANCE) else ()


#: Columns that carry a record's edit time, most authoritative first.
_RECENCY_COLUMNS = ("updated_at", "created_at", "work_date")


def _instants(column):
    """Edit times as UTC instants, whatever mix of spellings a column holds.

    A device writes its clock time without a zone and the compiled master writes the same time
    with ``+00:00``. Parsed with the first row's format, every value spelled differently became
    "no time", so a zoned master edit could never be the newer one. Reading a bare time as UTC
    makes the two spellings one moment and orders bare times among themselves as before.
    """

    import pandas as pd

    return pd.to_datetime(column, errors="coerce", utc=True, format="mixed")


def _comparable(value):
    """A value as deduplication compares it.

    Every spelling of "nothing here" is one value: a device writes an empty photo field as
    NULL and the compiled master as NaN, and comparing their ``repr`` made a resync look like
    an edit. Numbers compare by value and text without surrounding blanks; anything else by its
    ``repr``, which keeps a BLOB column comparable without decoding it.
    """

    import math

    import numpy as np
    import pandas as pd

    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, float, np.integer, np.floating)):
        number = float(value)
        return None if math.isnan(number) else number
    try:
        if pd.isna(value):
            return None
    except TypeError, ValueError:
        pass
    return repr(value)


def _readings(frame) -> tuple[list[str], list[tuple]]:
    """The compared columns, and every row's values in them as :func:`_comparable` reads them,
    with times as instants.

    A column is read as times when it carries edit times, or when any copy stores it as a
    date-time: a device GeoPackage types a track's ``start_time`` while the compiled master
    writes the same moment as text.

    Plain tuples rather than a frame: pandas stores a missing value in a text column as NaN, so
    putting the readings back into a frame would undo reading every missing value as ``None``.
    """

    import datetime

    import pandas as pd

    ignored = {*_PROVENANCE, *merge_provenance(frame), "geometry"}
    columns = [column for column in frame.columns if column not in ignored]
    readings = []
    for column in columns:
        raw = frame[column].tolist()
        values = [_comparable(value) for value in raw]
        if column in _RECENCY_COLUMNS or any(isinstance(v, datetime.date) for v in raw):
            instants = _instants(frame[column]).tolist()
            values = [
                value if pd.isna(instant) else instant.isoformat()
                for value, instant in zip(values, instants, strict=True)
            ]
        readings.append(values)
    return columns, list(zip(*readings, strict=True)) if readings else [()] * len(frame)


def _recency_frame(frame):
    """The edit-time columns a frame carries, most authoritative first, as instants."""

    available = [column for column in _RECENCY_COLUMNS if column in frame.columns]
    return frame[available].apply(_instants)


def _order_by_recency(frame):
    """Most recently edited first, so that keeping the first copy keeps the current one.

    Concatenation order is archive filename order, which is not chronology. Keeping the first
    copy of an edited record therefore kept the *pre-edit* version: a correction made on the 13th
    lost to the original synced on the 10th, and was counted as a duplicate rather than an edit.
    """

    recency = _recency_frame(frame)
    if not len(recency.columns):
        return frame
    sort_columns = [f"_recency_{i}" for i in range(len(recency.columns))]
    ranked = frame.assign(
        **{name: recency[c] for name, c in zip(sort_columns, recency.columns, strict=True)}
    )
    ranked = ranked.sort_values(sort_columns, ascending=False, na_position="last", kind="stable")
    return ranked.drop(columns=sort_columns)


@dataclass(frozen=True)
class Deduplication:
    """A deduplicated layer and what deduplication decided about each repeat."""

    frame: gpd.GeoDataFrame
    #: Records not kept: exact repeats, copies merged into the record they repeat, and versions
    #: replaced by a strictly newer edit.
    dropped: int
    superseded: list[dict[str, str]]
    #: Identifiers kept as several flagged versions because no edit time orders them.
    conflicts: tuple[str, ...]
    #: Records not kept because they repeat a kept record in everything but the columns QGIS's
    #: merge tool added (:data:`MERGE_PROVENANCE`): the identifier, and each one's capture and
    #: merge columns (``kept_merge_layer``, ``copy_merge_layer`` and so on).
    merge_copies: list[dict[str, str]] = field(default_factory=list)


def _strictly_newer(first, second) -> bool:
    """True when ``first`` was demonstrably edited after ``second``.

    The edit-time columns are read in order of authority; the first one in which both carry a
    valid time decides, and an equal time passes the decision to the next. Two versions with no
    shared valid time are not ordered at all: a missing time is not an old one.
    """

    import pandas as pd

    for value_first, value_second in zip(first, second, strict=True):
        if pd.isna(value_first) or pd.isna(value_second):
            continue
        if value_first != value_second:
            return value_first > value_second
    return False


def _agree(first: tuple, second: tuple) -> bool:
    """No column in which both versions hold a value and the values differ."""

    return all(a is None or b is None or a == b for a, b in zip(first, second, strict=True))


def _fill_gaps(frame, row: int, donors, columns, readings) -> None:
    """Give ``row`` each value it lacks from the first of ``donors`` that holds one."""

    for position, column in enumerate(columns):
        if readings[row][position] is not None:
            continue
        donor = next((other for other in donors if readings[other][position] is not None), None)
        if donor is None:
            continue
        value = frame.at[donor, column]
        try:
            frame.at[row, column] = value
        except TypeError, ValueError:
            # A column read as empty floats or as text refuses a value of another kind.
            frame[column] = frame[column].astype(object)
            frame.at[row, column] = value


def _deduplicate(merged: gpd.GeoDataFrame, kind: str) -> Deduplication:
    """Collapse only records that genuinely repeat, and say what happened to the rest.

    Five cases have to be told apart, and the earliest rule conflated all of them.

    The master database is bundled verbatim into every archive synced after it was compiled, so
    whole layers arrive as exact copies - one per archive. Those must collapse, and the ones
    carrying no identifier at all (planned routes, the licence boundary) can only be collapsed on
    what they contain.

    Copies of one record (one identifier, one place) can also differ only where one of them is
    empty: the staging master adds derived columns that the device capture never had. Nothing in
    them disagrees, so they are one record carrying every value either copy holds. The edit time
    is one of the compared values, so a later edit that cleared a field is not a copy: it
    disagrees about when it was made, and the next rule decides it.

    A record edited on the device between syncs arrives twice with values that do disagree. That
    is one record, and the copy to keep is the later one - when a valid edit time shows which is
    later. The replaced version is listed with both captures and times, and gives the kept one
    nothing: its values are the ones the edit replaced.

    When nothing shows it - no edit time, the same time, a time on one copy only - choosing a
    version is a guess about which observation the geologist meant. Every version is kept,
    flagged ``edit_conflict``, and its identifier listed.

    But two records at *different places* under one identifier are two records, whatever the
    identifier says. On this campaign the observation and sample layers both carry the literal
    stub id ``BK26-`` and the structure layer ``BK26-S``, each shared by rows metres or kilometres
    apart. Collapsing on the identifier alone deleted real field measurements - a fault and a
    foliation reading among them - and reported the loss as a resync.

    The other way round, one record can arrive under two identifiers. QField stamps a record's
    ``created_at`` when it is made and keeps it through every later edit, so versions created at
    the same instant at the same place are one record whose identifier was edited between syncs:
    Nudengiin Khar's NK26-929, synced at 06:04 on 21 June 2026, is NK26-029 as corrected at 15:50,
    the same reading at the same point, and keying on the identifier alone counted it twice. Such
    versions are decided as the versions of one identifier are, and a replaced version lists the
    identifier it carried.

    A layer made with QGIS's Merge Vector Layers tool tags each record with the layer it was
    merged from (:data:`MERGE_PROVENANCE`). At Buduunkhad a device's daily structure layers
    each carried the days before them, so one reading was merged from two days' layers and
    arrived twice, identical but for those tags. Compared on its content it is one record; each
    copy dropped that way is listed with both records' tags.
    """

    import pandas as pd

    merged = _order_by_recency(merged).reset_index(drop=True)
    geometry_signature = merged.geometry.to_wkb().map(repr)
    columns, readings = _readings(merged)
    content = pd.Series(
        [f"{place}|{values!r}" for place, values in zip(geometry_signature, readings, strict=True)],
        index=merged.index,
    )
    key = f"{kind}_id"
    first: dict[str, int] = {}
    for row in range(len(merged)):
        first.setdefault(content[row], row)

    if not (key in merged.columns and merged[key].notna().any()):
        repeated = content.duplicated()
        twins = {int(row): first[content[row]] for row in merged.index[repeated]}
        return Deduplication(
            merged[~repeated].reset_index(drop=True),
            int(repeated.sum()),
            [],
            (),
            _merge_copies(merged, twins, repeated, key),
        )

    recency = _recency_frame(merged)
    # A frame with no edit-time column yields no tuples at all, not one empty tuple per row.
    times = (
        [tuple(row) for row in recency.itertuples(index=False)]
        if len(recency.columns)
        else [() for _ in range(len(merged))]
    )
    identified = merged[key].notna()
    drop = content.duplicated() & ~identified
    # Each record dropped as a copy, and the record it was dropped in favour of.
    twins = {int(row): first[content[row]] for row in merged.index[drop]}
    conflicting = []
    superseded: list[dict[str, str]] = []
    flagged = []
    kept = merged.copy()
    for positions in _records(merged, identified, key, geometry_signature, columns, readings):
        versions: dict[str, int] = {}
        for row in positions:  # most recently edited first
            if content[row] in versions:
                drop[row] = True  # an exact repeat of a version already kept
                twins[row] = versions[content[row]]
            else:
                versions[content[row]] = row
        if len(versions) == 1:
            continue
        newest, *others = list(versions.values())
        copies = [other for other in others if _agree(readings[newest], readings[other])]
        opposed = [other for other in others if other not in copies]
        copies_agree = all(
            _agree(readings[a], readings[b]) for i, a in enumerate(copies) for b in copies[i + 1 :]
        )
        if copies_agree and all(_strictly_newer(times[newest], times[o]) for o in opposed):
            _fill_gaps(kept, newest, copies, columns, readings)
            drop[others] = True
            twins.update(dict.fromkeys(copies, newest))
            for other in opposed:
                superseded.append(
                    {
                        "identifier": str(merged.at[newest, key]),
                        "replaced_identifier": str(merged.at[other, key]),
                        "kept_capture": str(merged.at[newest, "source_capture"])
                        if "source_capture" in merged
                        else "",
                        "kept_time": _first_time(merged, newest),
                        "replaced_capture": str(merged.at[other, "source_capture"])
                        if "source_capture" in merged
                        else "",
                        "replaced_time": _first_time(merged, other),
                    }
                )
        else:
            flagged.extend(versions.values())
            conflicting.append(str(merged.at[newest, key]))
    if flagged:
        kept["edit_conflict"] = False
        kept.loc[flagged, "edit_conflict"] = True
    copies = _merge_copies(merged, twins, drop, key)
    kept = kept[~drop].reset_index(drop=True)
    return Deduplication(kept, int(drop.sum()), superseded, tuple(sorted(set(conflicting))), copies)


def _records(merged, identified, key: str, places, columns, readings) -> list[list[int]]:
    """The identified rows of ``merged`` grouped into records, each group's rows in their order
    in ``merged`` (most recently edited first).

    Rows are one record where they share an identifier at one place; the same identifier at
    another place is another record. Rows under different identifiers are one record where they
    were created at the same instant (``created_at``) at the same place and agree in every value
    but the identifier and the edit time: a record keeps the instant it was made whatever its
    identifier is later edited to. The agreement is required because a template can stamp one
    creation time on every record a bulk import makes, and two readings taken at one station
    are two records however close their times are. A value that holds the row's own identifier
    is compared with it written out: the form derives the sample number from the observation
    number (NK26-929-SS), so editing the one edits the other."""

    import pandas as pd

    parent = list(range(len(merged)))

    def root(row: int) -> int:
        while parent[row] != row:
            parent[row] = parent[parent[row]]
            row = parent[row]
        return row

    def join(rows) -> None:
        first, *others = rows
        for other in others:
            parent[root(other)] = root(first)

    named = (merged[key].astype(str) + "|" + places)[identified]
    for members in named.groupby(named).groups.values():
        join([int(row) for row in members])
    if "created_at" in columns:
        created = columns.index("created_at")
        compared = [
            position
            for position, column in enumerate(columns)
            if column not in (key, "updated_at", "created_at")
        ]
        stamps = pd.Series([reading[created] for reading in readings], index=merged.index)
        valid = identified & stamps.notna()
        instants = stamps[valid].astype(str) + "|" + places[valid]
        names = merged[key].astype(str)

        def own(row: int) -> tuple:
            name = names[row]
            return tuple(
                readings[row][i].replace(name, "\0") if isinstance(readings[row][i], str) else readings[row][i]
                for i in compared
            )  # fmt: skip

        for members in instants.groupby(instants).groups.values():
            rows = [int(row) for row in members]
            for first, other in itertools.combinations(rows, 2):
                if _agree(own(first), own(other)):
                    join([first, other])
    groups: dict[int, list[int]] = {}
    for row in merged.index[identified]:
        groups.setdefault(root(int(row)), []).append(int(row))
    return list(groups.values())


def _merge_copies(frame, twins: dict[int, int], drop, key: str) -> list[dict[str, str]]:
    """The dropped copies whose merge columns differ from the record kept in their place, one per
    kept record and merge source: the same merged file carried in several returns is one copy.

    A copy of a copy is traced to the record finally kept; a copy of a version a newer edit
    replaced is not listed here, because the replaced version is listed as superseded.
    """

    import pandas as pd

    columns = merge_provenance(frame)
    if not columns:
        return []

    def text(row: int, column: str) -> str:
        value = frame.at[row, column]
        return (
            "" if value is None or (not isinstance(value, str) and pd.isna(value)) else str(value)
        )

    found = []
    seen = set()
    for copy, twin in twins.items():
        while twin in twins:
            twin = twins[twin]
        merged_from = tuple(text(copy, c) for c in columns)
        if drop[twin] or merged_from == tuple(text(twin, c) for c in columns):
            continue
        if (twin, merged_from) in seen:
            continue
        seen.add((twin, merged_from))
        record = {
            "identifier": text(copy, key) if key in frame.columns else "",
            "kept_capture": text(twin, "source_capture") if "source_capture" in frame else "",
            "copy_capture": text(copy, "source_capture") if "source_capture" in frame else "",
        }
        for column in columns:
            record[f"kept_merge_{column}"] = text(twin, column)
            record[f"copy_merge_{column}"] = text(copy, column)
        found.append(record)
    return found


def _first_time(frame, row: int) -> str:
    """The most authoritative edit time a record carries, as written, or ``""``."""

    for column in _RECENCY_COLUMNS:
        if column in frame.columns and frame.at[row, column] == frame.at[row, column]:
            value = frame.at[row, column]
            if value is not None and str(value).strip():
                return str(value)
    return ""
