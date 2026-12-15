"""Core pXRF of drill holes: every reading with its instrument, and one scale for each hole.

Drill core is read by more than one handheld instrument (an Olympus/Evident Vanta and a Bruker
at Nergui Undur), each in its own calibration. Their readings are never averaged together: each
reading keeps its instrument and mode as its method. Where both instruments read the same
depths, the pairs measure, per element, how one instrument's scale relates to the other's
(:func:`instrument_pairs`, :func:`instrument_relation`). One continuous series per hole is then
put on a declared reference instrument's scale (:func:`reference_series`): the reference's own
readings where it read the core, and another instrument's readings, converted by that relation
and flagged, only where the reference did not. An element whose pairs do not support a
conversion is left out of the reference-scale series and stays on its own instrument's scale.

The conversion is the median ratio of the paired readings, as the surface pXRF infill converts
a pXRF population to the laboratory's scale (:func:`~mining_pipeline.core.geochemistry.geochem
.median_ratio_conversion`). When laboratory assays of the core return they can be declared the
reference in the same way, and both instruments then convert to them.

Each file's instrument is identified from its own content (:func:`identify_instrument`), never
from its name: several files are named after neither instrument. A field team's files of one
hole repeat each other (partial exports, consolidated workbooks, CSV and Google-sheet copies),
so every reading is identified by its instrument, serial number, reading number and time, and
a reading met again in a later listed file is recorded as that file's duplicate and not read
twice (:func:`hole_readings`).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.drilling.drillholes import point_supports
from mining_pipeline.core.geochemistry.geochem import median_ratio_conversion

__all__ = [
    "BRUKER",
    "DUPLICATE_COLUMNS",
    "READING_COLUMNS",
    "SERIES_COLUMNS",
    "VANTA",
    "CorePXRF",
    "CorePXRFSource",
    "HolePXRF",
    "InstrumentIdentity",
    "ScaleSpec",
    "core_pxrf_sources",
    "hole_readings",
    "identify_instrument",
    "instrument_pairs",
    "instrument_relation",
    "read_core_pxrf",
    "reference_series",
]

VANTA = "Vanta"
BRUKER = "Bruker"

#: Columns of the long readings table: one row per reading and element.
READING_COLUMNS = [
    "hole_id",
    "instrument",
    "mode",
    "serial",
    "reading_id",
    "reading_number",
    "measured_at",
    "sample_id",
    "depth_m",
    "element",
    "value_ppm",
    "censored",
    "detection_limit_ppm",
    "error_ppm",
    "raw_value",
    "reported_unit",
    "source_file",
    "source_sheet",
    "source_record",
]

#: Columns of a Bruker export each reading keeps, and the field each becomes. The sample is in
#: ``ID`` where the operator typed it there, with only the project prefix in ``Name``, and in
#: ``Name`` where ``ID`` was left blank; ``ID`` is read first and ``Name`` fills its blanks.
#: Both are also kept as typed, because an operator may instead put a project tag in ``ID``
#: and the sample in ``Name`` (:func:`_bruker_samples`).
BRUKER_METADATA: dict[str, str | tuple[str, ...]] = {
    "ID": ("sample_code", "bruker_id"),
    "Name": ("sample_code", "bruker_name"),
    "DateTime": "measured_at",
    "Application": "application",
    "Method": "method",
    "Operator": "operator",
}


def _bruker_samples(readings: pd.DataFrame, sample_depth: Callable[[Any], float | None]):
    """Each Bruker reading's sample: ``Name`` where it names a depth and ``ID`` does not.

    The ZHDH2603 export of 4 November 2026 has the tag 'TR26' in ``ID`` and 'ZHDH2603-38.4' in
    ``Name``; read ID-first, its shots would name no hole.
    """

    def depth(value) -> float | None:
        return sample_depth(value) if pd.notna(value) and str(value).strip() else None

    chosen = [
        name if depth(identity) is None and depth(name) is not None else code
        for code, identity, name in zip(
            readings["sample_code"], readings["bruker_id"], readings["bruker_name"], strict=True
        )
    ]
    return pd.Series(chosen, index=readings.index, dtype=object)


@dataclass(frozen=True)
class CorePXRFSource:
    """One declared core pXRF file of a recent hole.

    ``sheet`` names the sheet that holds the readings where it is not the first: a field team's
    consolidated workbook opens on a summary. ``depth_range_m`` keeps only readings from its
    first depth up to (not including) its second. ``instrument`` is the instrument the file is
    declared to hold; the file's own content must say the same. A table that states no unit
    (a Bruker export) is read only with its ``native_unit`` and the ``unit_basis`` for it.
    """

    path: Any
    sheet: str | None = None
    depth_range_m: tuple[float, float] | None = None
    instrument: str | None = None
    native_unit: str | None = None
    unit_basis: str | None = None

    def keeps(self, depth: float) -> bool:
        if self.depth_range_m is None:
            return True
        start, end = self.depth_range_m
        return start <= depth < end


_SOURCE_KEYS = {"path", "sheet", "depth_range_m", "instrument", "native_unit", "unit_basis"}


def core_pxrf_sources(recent: dict[str, Any]) -> list[CorePXRFSource]:
    """A recent hole's ``core_pxrf`` entries, each a path or an object.

    An object takes ``path`` and optionally ``sheet``, ``depth_range_m`` (``[from, to]``),
    ``instrument`` and, for a table that states no unit, ``native_unit`` with its
    ``unit_basis``.
    """

    sources = []
    for entry in recent.get("core_pxrf", []):
        if not isinstance(entry, dict):
            sources.append(CorePXRFSource(entry))
            continue
        unknown = set(entry) - _SOURCE_KEYS
        if unknown or "path" not in entry:
            raise ValueError(
                f"{recent.get('hole_id')}: a core_pxrf object takes path, sheet and "
                f"depth_range_m, instrument, native_unit and unit_basis; got {sorted(entry)}"
            )
        window = entry.get("depth_range_m")
        if window is not None:
            start, end = (float(value) for value in window)
            if not (math.isfinite(start) and math.isfinite(end) and start < end):
                raise ValueError(
                    f"{recent.get('hole_id')}: depth_range_m must run from a shallower to a "
                    f"deeper depth; got {window}"
                )
            window = (start, end)
        if bool(entry.get("native_unit")) != bool(entry.get("unit_basis")):
            raise ValueError(
                f"{recent.get('hole_id')} {entry['path']}: a native_unit is declared with its "
                "unit_basis, the evidence for it"
            )
        instrument = entry.get("instrument")
        if instrument is not None and instrument not in (VANTA, BRUKER):
            raise ValueError(
                f"{recent.get('hole_id')} {entry['path']}: instrument is {VANTA} or {BRUKER}; "
                f"got {instrument!r}"
            )
        sources.append(
            CorePXRFSource(
                entry["path"],
                entry.get("sheet"),
                window,
                instrument,
                entry.get("native_unit"),
                entry.get("unit_basis"),
            )
        )
    return sources


@dataclass(frozen=True)
class InstrumentIdentity:
    """Which kind of instrument wrote a file (``family``), the serial numbers it names, its
    modes and the evidence in the file for them."""

    family: str
    serials: tuple[str, ...]
    modes: tuple[str, ...]
    evidence: str


def instrument_label(family: str, serial: str) -> str:
    """An instrument as the readings name it: its family and, where the file records one, its
    serial number. Two units of one family are two instruments, each in its own calibration."""

    return f"{family} {serial}" if serial else family


def _text(values) -> list[str]:
    return [
        str(value).strip()
        for value in values
        if value is not None and pd.notna(value) and str(value).strip()
    ]


def _distinct(values) -> tuple[str, ...]:
    return tuple(dict.fromkeys(_text(values)))


def _serial(value) -> str:
    text = str(value).strip()
    return text[:-2] if text.endswith(".0") and text[:-2].isdigit() else text


def reading_modes(readings: pd.DataFrame, instrument: str) -> list[str]:
    """Each reading's instrument mode: a Vanta method and the beams it ran, or a Bruker
    application and its method."""

    blank = pd.Series("", index=readings.index)
    methods = readings.get("method", blank)
    if instrument == VANTA:
        beams = pd.DataFrame(
            {
                column: pd.to_numeric(readings[column], errors="coerce")
                for column in ("real_time_1", "real_time_2", "real_time_3")
                if column in readings
            },
            index=readings.index,
        )
        counts = (beams > 0).sum(axis=1) if len(beams.columns) else pd.Series(0, readings.index)
        return [
            " ".join([*_text([method]), *([f"{count}-beam"] if count else [])])
            for method, count in zip(methods, counts, strict=True)
        ]
    applications = readings.get("application", blank)
    return [
        " ".join(_text([application, method]))
        for application, method in zip(applications, methods, strict=True)
    ]


def identify_instrument(export, *, dialect: str) -> InstrumentIdentity:
    """The instrument a file's own content names: its layout, serial number and modes.

    ``dialect`` is how the file was read: ``pairs`` for the raw Olympus/Evident Vanta export
    (``<El> Concentration`` and ``<El> Error1s`` per element, ``Instrument Serial Num``,
    ``Method Name`` and the beam times ``Real Time 1-3``) and ``table`` for an element table
    keyed by ``File #``, which is a Bruker export where it carries the Bruker ``Application``
    and ``Method`` columns. A file that shows neither cannot be attributed and is refused.
    """

    readings = export.readings
    if dialect == "pairs":
        serials = _distinct(readings.get("instrument_serial", ()))
        if serials:
            modes = tuple(dict.fromkeys(reading_modes(readings, VANTA)))
            beams = [
                column.replace("real_time_", "Real Time ")
                for column in ("real_time_1", "real_time_2", "real_time_3")
                if column in readings and readings[column].notna().any()
            ]
            return InstrumentIdentity(
                VANTA,
                tuple(_serial(value) for value in serials),
                modes,
                "Olympus/Evident Vanta raw export: '<El> Concentration' and '<El> Error1s' "
                f"columns, Instrument Serial Num {', '.join(_serial(v) for v in serials)}, "
                f"Method Name {', '.join(_distinct(readings.get('method', ()))) or 'blank'}"
                + (f", beam times {', '.join(beams)}" if beams else ""),
            )
    if dialect == "table":
        applications = _distinct(readings.get("application", ()))
        if applications:
            methods = _distinct(readings.get("method", ()))
            errors = "reported_error" in export.results and bool(
                export.results.reported_error.notna().any()
            )
            return InstrumentIdentity(
                BRUKER,
                (),
                tuple(dict.fromkeys(reading_modes(readings, BRUKER))),
                "Bruker handheld export: element table keyed by 'File #' with 'Application' "
                f"{', '.join(applications)} and 'Method' {', '.join(methods) or 'blank'}"
                + (", '<El> Err' columns" if errors else "")
                + "; the export carries no serial number",
            )
    from mining_pipeline.core.geochemistry.pxrf_readers import PXRFError

    raise PXRFError(
        f"{Path(export.source).name}: its content names no instrument (no Vanta serial number "
        "with Concentration/Error1s columns, no Bruker Application column)"
    )


def _read_source(source: CorePXRFSource, path: Path):
    """The file's readings and how they were read: as a Vanta export unless it declares the
    native unit of an element table that states none."""

    from mining_pipeline.core.geochemistry import pxrf_readers

    if source.native_unit is None:
        return pxrf_readers.read_vanta_export(path, sheet=source.sheet), "pairs"
    return (
        pxrf_readers._read_native_element_table(
            path,
            native_unit=source.native_unit,
            sheet_name=source.sheet,
            metadata_columns=BRUKER_METADATA,
        ),
        "table",
    )


#: Copies of one reading keep its number but not always its time to the second (one export
#: rounds the seconds, another truncates them), so readings of one instrument and number taken
#: within this many seconds of each other are one reading.
SAME_READING_SECONDS = 120.0


@dataclass
class HolePXRF:
    """One hole's core pXRF: every distinct reading, the copies left out and what each file
    gave.

    ``readings`` follows :data:`READING_COLUMNS` plus ``reading_identity``. ``duplicates``
    names, per copy of a reading met again (in a later listed file, or later in the same file),
    the copy that was kept and whether the two agree. ``sources`` has one row per declared
    file with its instrument, the evidence for it, and its counts. ``partial_shots`` lists the
    partial shots set aside because a full shot read the same depth (:func:`partial_shots`).
    """

    readings: pd.DataFrame
    duplicates: pd.DataFrame
    sources: list[dict[str, Any]] = field(default_factory=list)
    partial_shots: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(columns=PARTIAL_COLUMNS)
    )


PARTIAL_COLUMNS = [
    "hole_id",
    "instrument",
    "reading_id",
    "sample_id",
    "depth_m",
    "mode",
    "full_mode",
    "source_file",
    "source_sheet",
    "source_record",
]
DUPLICATE_COLUMNS = [
    "hole_id",
    "instrument",
    "reading_identity",
    "sample_id",
    "depth_m",
    "kept_file",
    "kept_sheet",
    "kept_record",
    "kept_sample_id",
    "duplicate_file",
    "duplicate_sheet",
    "duplicate_record",
    "elements_compared",
    "elements_differing",
    "largest_relative_difference",
]


def hole_readings(
    recent: dict[str, Any],
    *,
    resolve: Callable[[Any], Path],
    notes: list[str],
    sample_depth: Callable[[Any], float | None],
) -> HolePXRF:
    """Every distinct core reading of a recent hole's declared files, all elements, in ppm.

    A file's readings of the hole are those whose sample id contains ``pxrf_id_token`` (one
    text, or a list of the spellings the files write the hole with) and whose depth (read from
    the end of the id) lies in the file's ``depth_range_m``; control
    readings are left out. With ``pxrf_rock_element`` declared, a shot that reads that element
    below detection (or not at all) missed the core and is left out with a note. A reading is
    identified by its instrument, serial number, reading number and time
    (:data:`SAME_READING_SECONDS`); met again, in a later listed file or later in the same
    file, it is recorded as a duplicate of the first copy and read once.
    """

    from mining_pipeline.core.geochemistry.pxrf_readers import PXRFError

    hole = str(recent["hole_id"])
    frames, sources = [], []
    for order, source in enumerate(core_pxrf_sources(recent)):
        path = resolve(source.path)
        try:
            export, dialect = _read_source(source, path)
            identity = identify_instrument(export, dialect=dialect)
        except PXRFError as error:
            # A declared file that is not a readable pXRF export, or whose content names no
            # instrument, gives no reading; the run goes on and says so.
            notes.append(f"{hole} core pXRF {path.name}: not read: {error}")
            sources.append(
                {"hole_id": hole, "file": path.name, "path": str(path), "not_read": str(error)}
            )
            continue
        if source.instrument is not None and source.instrument != identity.family:
            raise ValueError(
                f"{hole} core pXRF {path.name} is declared {source.instrument} but its content "
                f"is a {identity.family} export ({identity.evidence})"
            )
        frame, counts = _file_readings(
            export, identity, recent, source, sample_depth=sample_depth, notes=notes, path=path
        )
        # A reader keys a reading by its file's content and row, so two declared copies of one
        # file, or two sheets of one workbook, would share keys: each declared source keys its
        # own readings.
        frames.append(
            frame.assign(file_order=order, reading_key=f"{order}:" + frame.reading_key.astype(str))
        )
        sources.append(
            {
                "file_order": order,
                "hole_id": hole,
                "file": path.name,
                "path": str(path),
                "sheet": source.sheet or "",
                "depth_range_m": list(source.depth_range_m) if source.depth_range_m else None,
                "instrument": identity.family,
                "serials": list(identity.serials),
                "modes": list(identity.modes),
                "instrument_evidence": identity.evidence,
                "native_unit": source.native_unit,
                "unit_basis": source.unit_basis,
                **counts,
            }
        )
    columns = [*READING_COLUMNS, "reading_identity"]
    if not frames:
        return HolePXRF(pd.DataFrame(columns=columns), pd.DataFrame(columns=DUPLICATE_COLUMNS))
    every = _identified(pd.concat(frames, ignore_index=True))
    readings, duplicates = _without_copies(every)
    partial = partial_shots(readings)
    if len(partial):
        notes.append(
            f"{hole} core pXRF: {len(partial)} partial shot(s) set aside where a full shot of "
            f"the same instrument read the same depth, at "
            f"{', '.join(f'{d:g}' for d in partial.depth_m)} m"
        )
    aside = readings[readings.reading_id.isin(partial.reading_id)]
    readings = readings[~readings.reading_id.isin(partial.reading_id)]
    # Counted per declared source, not per file name: one workbook may be declared twice.
    kept = readings.groupby("file_order").reading_key.nunique()
    copied = every[~every.reading_key.isin(readings.reading_key) & ~every.reading_key.isin(
        aside.reading_key
    )].groupby("file_order").reading_key.nunique()  # fmt: skip
    set_aside = aside.groupby("file_order").reading_key.nunique()
    for record in sources:
        if "not_read" in record:
            continue
        order = record.pop("file_order")
        record["readings_kept"] = int(kept.get(order, 0))
        record["readings_already_read"] = int(copied.get(order, 0))
        record["partial_shots_set_aside"] = int(set_aside.get(order, 0))
    return HolePXRF(readings[columns].reset_index(drop=True), duplicates, sources, partial)


def partial_shots(readings: pd.DataFrame) -> pd.DataFrame:
    """The partial shots a full shot of the same instrument repeated at their depth.

    A Vanta method runs its beams one after another, and a shot stopped before its last beam
    is recorded with fewer beams than the method's full shots (its mode says ``1-beam`` where
    they say ``3-beam``); the method's full count is the most beams any of its shots ran. Most
    partial shots agree with the full shot at the same depth, but some read values no core
    holds (two of ZHDH2601's at 316.5 and 318.0 m read 33-37 % Ag where the full shots read
    8-9 ppm), so where a full shot read the same depth the partial one is set aside. A partial
    shot alone at its depth is the only reading there and is kept.
    """

    shots = readings.drop_duplicates("reading_id")
    beams = pd.to_numeric(shots["mode"].astype(str).str.extract(r"(\d+)-beam$")[0], errors="coerce")
    shots = shots.assign(
        beams=beams,
        method=shots["mode"].astype(str).str.replace(r"\s*\d+-beam$", "", regex=True),
        depth_key=shots.depth_m.round(3),
    )
    shots = shots[shots.beams.notna()]
    if shots.empty:
        return pd.DataFrame(columns=PARTIAL_COLUMNS)
    full = shots.groupby(["instrument", "method"]).beams.transform("max")
    complete = shots[shots.beams == full]
    covered = set(zip(complete.instrument, complete.depth_key, strict=True))
    partial = shots[
        (shots.beams < full).to_numpy(bool)
        & np.array(
            [(i, d) in covered for i, d in zip(shots.instrument, shots.depth_key, strict=True)],
            dtype=bool,
        )
    ]
    full_mode = complete.drop_duplicates(["instrument", "method"]).set_index(
        ["instrument", "method"]
    )["mode"]
    return partial.assign(
        full_mode=[
            full_mode.get((i, m), "")
            for i, m in zip(partial.instrument, partial.method, strict=True)
        ]
    )[PARTIAL_COLUMNS].reset_index(drop=True)


def _file_readings(export, identity, recent, source, *, sample_depth, notes, path):
    """One file's readings of the hole, long (one row per reading and element)."""

    hole = str(recent["hole_id"])
    readings = export.readings
    if {"bruker_id", "bruker_name"} <= set(readings.columns):
        readings = readings.assign(sample_code=_bruker_samples(readings, sample_depth))
    field_rows = readings[readings.control_kind.isin(["field", "unknown"])]
    depth = pd.to_numeric(field_rows["sample_code"].map(sample_depth), errors="coerce")
    declared = recent["pxrf_id_token"]
    tokens = [declared] if isinstance(declared, str) else list(declared)
    codes = field_rows["sample_code"].astype(str)
    named = np.zeros(len(field_rows), dtype=bool)
    for token in tokens:
        named |= codes.str.contains(token, regex=False).to_numpy(bool)
    belongs = named & depth.notna().to_numpy(bool)
    within = np.array([pd.notna(value) and source.keeps(float(value)) for value in depth], bool)
    chosen_rows = belongs & within
    keep = field_rows[chosen_rows].assign(depth_m=depth.to_numpy(float)[chosen_rows])
    counts = {
        "rows": len(readings),
        "control_rows": int(len(readings) - len(field_rows)),
        "other_hole_or_undated_rows": int(len(field_rows) - int(belongs.sum())),
        "outside_depth_range_rows": int(belongs.sum() - len(keep)),
        "missed_core_rows": 0,
    }
    results = export.results[~export.results.missing.astype(bool)]
    rock = recent.get("pxrf_rock_element")
    if rock:
        # Every rock carries this element above the instrument's limit, so a shot that reads
        # it below detection did not read core (a misfire or a shot into air) and its other
        # values are not grades either.
        read_rock = results[(results.element == rock) & ~results.censored.astype(bool)]
        misfired = keep[~keep.reading_key.isin(read_rock.reading_key)]
        if len(misfired):
            notes.append(
                f"{hole} core pXRF {path.name}: {len(misfired)} shot(s) without {rock} above "
                f"detection left out at {', '.join(f'{d:g}' for d in misfired.depth_m)} m"
            )
        counts["missed_core_rows"] = len(misfired)
        keep = keep[keep.reading_key.isin(read_rock.reading_key)]
    blank = pd.Series(None, index=keep.index, dtype=object)
    serials = [_serial(v) if pd.notna(v) else "" for v in keep.get("instrument_serial", blank)]
    numbers = [_serial(v) if pd.notna(v) else "" for v in keep.get("reading_number", blank)]
    times = keep.get("measured_at", blank)
    read_time = pd.to_datetime(
        pd.Series([str(v).strip() if pd.notna(v) else None for v in times], dtype=object),
        errors="coerce",
        format="mixed",
    )
    meta = pd.DataFrame(
        {
            "reading_key": keep.reading_key.to_numpy(),
            "hole_id": hole,
            "instrument": [instrument_label(identity.family, serial) for serial in serials],
            "mode": reading_modes(keep, identity.family),
            "serial": serials,
            "reading_number": numbers,
            "measured_at": [str(value).strip() if pd.notna(value) else "" for value in times],
            "read_time": read_time.to_numpy(),
            "sample_id": keep.sample_code.astype(str).to_numpy(),
            "depth_m": keep.depth_m.to_numpy(float),
            "source_file": path.name,
            "source_sheet": keep.get("source_sheet", blank).astype(str).to_numpy(),
            "source_record": keep.get("source_record", blank).to_numpy(),
            # An instrument numbers its readings afresh after an export is cleared, so a
            # number identifies a reading only with the time it was taken; a reading without
            # a time is identified by its own file and row.
            "number_key": [
                "|".join((identity.family, serial, number)) if number and pd.notna(time) else None
                for serial, number, time in zip(serials, numbers, read_time, strict=True)
            ],
        }
    )
    chosen = results.drop(
        columns=["source_sheet", "source_record", "source_column"], errors="ignore"
    ).merge(meta, on="reading_key")
    censored = chosen.censored.astype(bool)
    missing = pd.Series(np.nan, index=chosen.index)
    error = pd.to_numeric(chosen.get("error_1s_ppm", missing), errors="coerce")
    if identity.family == BRUKER and "reported_error" in chosen:
        # The Bruker '<El> Err' is in the element's own unit; its confidence level is not
        # stated, so it is carried as reported, scaled to ppm.
        error = pd.to_numeric(chosen.reported_error, errors="coerce") * pd.to_numeric(
            chosen.unit_to_ppm_scale, errors="coerce"
        )
    frame = chosen.assign(
        value_ppm=pd.to_numeric(chosen.concentration_ppm, errors="coerce").where(~censored),
        censored=censored,
        detection_limit_ppm=pd.to_numeric(chosen.detection_limit_ppm, errors="coerce").where(
            censored
        ),
        error_ppm=error,
        raw_value=chosen.get("raw_value", missing).astype("string").fillna(""),
        reported_unit=chosen.get("reported_unit", missing).astype("string").fillna(""),
    )
    frame = frame[frame.value_ppm.notna() | frame.censored]
    keys = [column for column in READING_COLUMNS if column != "reading_id"]
    return frame[["reading_key", *keys, "read_time", "number_key"]], counts


def _identified(readings: pd.DataFrame) -> pd.DataFrame:
    """Each reading's identity across files, in ``reading_identity`` and ``reading_id``.

    A reading with an instrument reading number and a time is identified by its instrument,
    serial and number and that time, copies within :data:`SAME_READING_SECONDS` counting as
    one reading; a number met again at another time is another reading (a counter that was
    reset). Any other reading is identified by its file and row alone.
    """

    per_reading = readings.drop_duplicates("reading_key")
    labels: dict[str, str] = {}
    numbered = per_reading[per_reading.number_key.notna()]
    for key, group in numbered.groupby("number_key", sort=False):
        anchors: list[tuple[pd.Timestamp, str]] = []
        ordered = group.sort_values(["file_order", "source_record"], kind="stable")
        for row in ordered.to_dict("records"):
            time = pd.Timestamp(row["read_time"])
            label = next(
                (
                    name
                    for anchor, name in anchors
                    if abs((time - anchor).total_seconds()) <= SAME_READING_SECONDS
                ),
                None,
            )
            if label is None:
                label = f"{key}|{time.strftime('%Y-%m-%dT%H:%M:%S')}"
                anchors.append((time, label))
            labels[str(row["reading_key"])] = label
    identity = readings.reading_key.map(labels)
    fallback = readings.source_file + ":" + readings.reading_key.astype(str)
    return readings.assign(reading_identity=identity, reading_id=identity.fillna(fallback))


def _without_copies(readings: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The first copy of each identified reading (first listed file, then first row), and the
    later copies left out with whether they agree."""

    identified = readings[readings.reading_identity.notna()].drop_duplicates("reading_key")
    ranked = identified.sort_values(["file_order", "source_record"], kind="stable")
    first = ranked.drop_duplicates("reading_identity").set_index("reading_identity").reading_key
    copies = ranked[~ranked.reading_key.isin(first.to_numpy())]
    by_key = dict(tuple(readings.groupby("reading_key", sort=False)))
    rows = []
    for copy in copies.to_dict("records"):
        kept = by_key[first[copy["reading_identity"]]]
        values = kept.set_index("element").value_ppm
        repeated = by_key[copy["reading_key"]].set_index("element").value_ppm
        common = values.index.intersection(repeated.index)
        a = values.reindex(common).to_numpy(float)
        b = repeated.reindex(common).to_numpy(float)
        both = np.isfinite(a) & np.isfinite(b)
        relative = np.abs(a[both] - b[both]) / np.maximum(np.abs(a[both]), 1e-12)
        differing = int((relative > 1e-6).sum() + (np.isfinite(a) != np.isfinite(b)).sum())
        differing += len(values.index.symmetric_difference(repeated.index))
        rows.append(
            {
                "hole_id": copy["hole_id"],
                "instrument": copy["instrument"],
                "reading_identity": copy["reading_identity"],
                "sample_id": copy["sample_id"],
                "depth_m": float(copy["depth_m"]),
                "kept_file": kept.source_file.iloc[0],
                "kept_sheet": kept.source_sheet.iloc[0],
                "kept_record": kept.source_record.iloc[0],
                "kept_sample_id": kept.sample_id.iloc[0],
                "duplicate_file": copy["source_file"],
                "duplicate_sheet": copy["source_sheet"],
                "duplicate_record": copy["source_record"],
                "elements_compared": len(common),
                "elements_differing": differing,
                "largest_relative_difference": float(relative.max()) if len(relative) else 0.0,
            }
        )
    kept_readings = readings[~readings.reading_key.isin(copies.reading_key)]
    return kept_readings, pd.DataFrame(rows, columns=DUPLICATE_COLUMNS)


class ScaleSpec(BaseModel):
    """How the core pXRF of several instruments is put on one instrument's scale.

    ``reference`` names the instrument (:func:`instrument_label`) whose readings stand as
    read; ``order`` lists every other instrument, in the order each fills core the instruments
    before it did not read. Another instrument's detected readings within ``pair_tolerance_m``
    of a detected reference reading of the same hole and element are pairs (each instrument's
    repeat shots at one depth taken by their median). An element is converted only where it
    has at least ``minimum_pairs`` pairs whose Spearman rank correlation reaches
    ``minimum_rank_correlation``, whose reduced-major-axis slope of log reference on log
    reading lies within a factor ``maximum_slope_factor`` of 1 (one ratio describes the pairs
    only where they are proportional), and whose log ratio scatters by at most
    ``maximum_log_sd`` (log10 units); otherwise it stays on its own instrument's scale and is
    reported.

    One factor for every hole assumes the instrument kept one calibration. Each hole with at
    least ``minimum_hole_pairs`` pairs gives its own factor, and where those factors differ by
    more than a factor ``maximum_hole_spread`` the pooled factor is not used: each hole is then
    converted only by its own pairs, under the same rules, and a hole without enough of them
    keeps the element on its own instrument.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    reference: str = Field(min_length=1)
    order: tuple[str, ...] = ()
    pair_tolerance_m: float = Field(ge=0)
    minimum_pairs: int = Field(gt=2)
    minimum_rank_correlation: float = Field(gt=-1, le=1)
    maximum_slope_factor: float = Field(gt=1)
    maximum_log_sd: float = Field(gt=0)
    minimum_hole_pairs: int = Field(gt=1)
    maximum_hole_spread: float = Field(gt=1)
    basis: str = Field(min_length=1)

    def ranked(self, instruments) -> list[str]:
        """The reference and the declared order; an instrument the scale does not place is
        refused, because where it stands among the others would be a guess."""

        unplaced = sorted(set(instruments) - {self.reference, *self.order})
        if unplaced or self.reference in self.order or len(set(self.order)) != len(self.order):
            raise ValueError(
                f"core_pxrf_scale places {self.reference} and then {list(self.order)}, each "
                f"once; the core pXRF was also read by {unplaced}"
            )
        return [self.reference, *self.order]


def _depth_medians(frame: pd.DataFrame) -> pd.DataFrame:
    """Each instrument's detected readings per hole, element and depth, repeat shots by median."""

    detected = frame[~frame.censored.astype(bool) & (frame.value_ppm > 0)]
    return (
        detected.groupby(["hole_id", "instrument", "element", "depth_m"], sort=True)
        .agg(
            value_ppm=("value_ppm", "median"),
            shots=("value_ppm", "size"),
            reading_ids=("reading_id", lambda ids: ";".join(map(str, ids))),
        )
        .reset_index()
    )


def instrument_pairs(readings: pd.DataFrame, scale: ScaleSpec) -> pd.DataFrame:
    """Every depth both the reference and another instrument read, per hole and element.

    Each other-instrument depth is paired with the nearest reference depth of the same hole and
    element within ``pair_tolerance_m``, and only where both readings are detections: a reading
    below detection gives no ratio. Returns one row per pair with both values.
    """

    columns = [
        "hole_id",
        "element",
        "instrument",
        "depth_m",
        "reading_ppm",
        "reading_shots",
        "reading_ids",
        "reference_depth_m",
        "reference_ppm",
        "reference_shots",
        "reference_ids",
        "log10_ratio",
    ]
    medians = _depth_medians(readings)
    reference = medians[medians.instrument == scale.reference]
    rows = []
    for (hole, instrument, element), block in medians[
        medians.instrument != scale.reference
    ].groupby(["hole_id", "instrument", "element"], sort=True):
        own = reference[(reference.hole_id == hole) & (reference.element == element)]
        if own.empty:
            continue
        depths = own.depth_m.to_numpy(float)
        matches = own.to_dict("records")
        for row in block.to_dict("records"):
            nearest = int(np.argmin(np.abs(depths - float(row["depth_m"]))))
            if abs(depths[nearest] - float(row["depth_m"])) > scale.pair_tolerance_m + 1e-9:
                continue
            match = matches[nearest]
            rows.append(
                {
                    "hole_id": hole,
                    "element": element,
                    "instrument": instrument,
                    "depth_m": float(row["depth_m"]),
                    "reading_ppm": float(row["value_ppm"]),
                    "reading_shots": int(row["shots"]),
                    "reading_ids": row["reading_ids"],
                    "reference_depth_m": float(match["depth_m"]),
                    "reference_ppm": float(match["value_ppm"]),
                    "reference_shots": int(match["shots"]),
                    "reference_ids": match["reading_ids"],
                    "log10_ratio": math.log10(float(match["value_ppm"]) / float(row["value_ppm"])),
                }
            )
    return pd.DataFrame(rows, columns=columns)


def instrument_relation(
    readings: pd.DataFrame, pairs: pd.DataFrame, scale: ScaleSpec
) -> pd.DataFrame:
    """Per instrument and element: the conversion its pairs measure, and whether it is used.

    Every element another instrument read is listed, paired or not, so an element without a
    conversion is reported rather than silently dropped. The first row (``hole_id`` empty) pools
    the pairs of every hole and lists each hole's own factor (``hole_factors``); where those
    disagree by more than ``maximum_hole_spread`` the pooled row is refused and a row per hole
    with pairs follows, each judged on that hole's pairs alone. Besides the median ratio and its
    scatter a row gives the Spearman rank correlation and the reduced-major-axis slope of log
    reference on log reading, which is 1 where one constant ratio describes the pairs over
    their whole range.
    """

    others = readings[readings.instrument != scale.reference]
    rows = []
    for (instrument, element), block in others.groupby(["instrument", "element"], sort=True):
        chosen = pairs[(pairs.instrument == instrument) & (pairs.element == element)]
        pooled = _relation_record(instrument, element, block, chosen, scale, hole_id="")
        own_factors = {
            str(hole): (float(10 ** own.log10_ratio.median()), len(own))
            for hole, own in chosen.groupby("hole_id", sort=True)
        }
        pooled["hole_factors"] = "; ".join(
            f"{hole} {factor:.3g} ({count})" for hole, (factor, count) in own_factors.items()
        )
        compared = [f for f, count in own_factors.values() if count >= scale.minimum_hole_pairs]
        pooled["hole_spread"] = max(compared) / min(compared) if len(compared) > 1 else math.nan
        if pooled["converted"] and pooled["hole_spread"] > scale.maximum_hole_spread:
            pooled["converted"] = False
            pooled["reason"] = (
                f"the holes' own factors differ by a factor {pooled['hole_spread']:.2f}, more "
                f"than {scale.maximum_hole_spread:g} ({pooled['hole_factors']}), so one factor "
                "does not hold for every hole; each hole is judged on its own pairs"
            )
            rows.append(pooled)
            rows += [
                _relation_record(
                    instrument,
                    element,
                    block[block.hole_id == hole],
                    chosen[chosen.hole_id == hole],
                    scale,
                    hole_id=hole,
                )
                for hole in own_factors
            ]
            continue
        rows.append(pooled)
    return pd.DataFrame(rows)


def _relation_record(
    instrument, element, block: pd.DataFrame, chosen: pd.DataFrame, scale: ScaleSpec, *, hole_id
) -> dict[str, Any]:
    from scipy.stats import spearmanr

    detected = block[~block.censored.astype(bool)]
    record: dict[str, Any] = {
        "instrument": instrument,
        "reference": scale.reference,
        "element": element,
        "hole_id": hole_id,
        "readings": int(block.reading_id.nunique()),
        "detected_readings": int(detected.reading_id.nunique()),
        "pairs": len(chosen),
        "holes": ";".join(sorted(chosen.hole_id.unique())) if len(chosen) else "",
        "factor": math.nan,
        "log_sd": math.nan,
        "scatter_factor": math.nan,
        "rank_correlation": math.nan,
        "rma_slope": math.nan,
        "reading_median_ppm": float(chosen.reading_ppm.median()) if len(chosen) else math.nan,
        "reference_median_ppm": float(chosen.reference_ppm.median()) if len(chosen) else math.nan,
        "hole_factors": "",
        "hole_spread": math.nan,
        "converted": False,
        "reason": "",
    }
    if len(chosen):
        conversion = median_ratio_conversion(chosen.reference_ppm, chosen.reading_ppm)
        record.update(
            factor=conversion.factor,
            log_sd=conversion.log_sd,
            scatter_factor=conversion.scatter_factor,
        )
    if len(chosen) >= 3:
        reference = np.log10(chosen.reference_ppm.to_numpy(float))
        reading = np.log10(chosen.reading_ppm.to_numpy(float))
        if np.ptp(reference) > 0 and np.ptp(reading) > 0:
            record["rank_correlation"] = float(spearmanr(reading, reference).statistic)
            correlation = float(np.corrcoef(reading, reference)[0, 1])
            record["rma_slope"] = float(np.sign(correlation) * np.std(reference) / np.std(reading))
    record["converted"], record["reason"] = _supported(record, scale)
    return record


def _supported(record: dict[str, Any], scale: ScaleSpec) -> tuple[bool, str]:
    if record["pairs"] < scale.minimum_pairs:
        return False, (
            f"{record['pairs']} depth(s) where both instruments detected it, fewer than the "
            f"{scale.minimum_pairs} a conversion needs"
        )
    rho = record["rank_correlation"]
    if not math.isfinite(rho) or rho < scale.minimum_rank_correlation:
        return False, (
            f"the paired readings do not rise together (Spearman {rho:.2f}, below "
            f"{scale.minimum_rank_correlation:g})"
        )
    slope = record["rma_slope"]
    if not (1 / scale.maximum_slope_factor <= slope <= scale.maximum_slope_factor):
        return False, (
            f"the pairs are not proportional, so no one ratio converts them (log-log slope "
            f"{slope:.2f}, outside {1 / scale.maximum_slope_factor:.2f}-"
            f"{scale.maximum_slope_factor:g})"
        )
    if record["log_sd"] > scale.maximum_log_sd:
        return False, (
            f"one ratio leaves a scatter of a factor {record['scatter_factor']:.2f} "
            f"(log10 sd {record['log_sd']:.3f}, above {scale.maximum_log_sd:g})"
        )
    return True, ""


SERIES_COLUMNS = [
    *READING_COLUMNS,
    "scale",
    "converted",
    "conversion_factor",
    "conversion_log_sd",
    "read_value_ppm",
]


Conversions = dict[tuple[str, str, str], tuple[float, float]]


def accepted_conversions(relation: pd.DataFrame) -> Conversions:
    """The conversions :func:`instrument_relation` accepts, by instrument, element and hole
    (empty for the pooled one), each its factor and log10 scatter."""

    return {
        (str(row["instrument"]), str(row["element"]), relation_hole(row.get("hole_id"))): (
            float(row["factor"]),
            float(row["log_sd"]),
        )
        for row in relation.to_dict("records")
        if bool(row["converted"])
    }


def relation_hole(value) -> str:
    # The pooled row's hole is empty, which a relation read back from its CSV holds as NaN.
    return "" if value is None or (isinstance(value, float) and math.isnan(value)) else str(value)


def conversion_of(
    conversions: Conversions, instrument: object, element: object, hole: object
) -> tuple[float, float] | None:
    """The conversion that puts ``instrument``'s ``element`` in ``hole`` on the reference's
    scale: the hole's own before the pooled one, or ``None`` where neither is accepted."""

    return conversions.get((str(instrument), str(element), str(hole))) or conversions.get(
        (str(instrument), str(element), "")
    )


def reference_series(
    readings: pd.DataFrame,
    relation: pd.DataFrame,
    *,
    ranked: Sequence[str],
    maximum_spacing_m: dict[str, float],
) -> pd.DataFrame:
    """One series per hole and element on the scale of ``ranked[0]``, the reference.

    The reference's readings stand as read. Within each hole and element, the core each
    reading stands for (halfway to its neighbours of the same instrument, no farther than the
    hole's declared widest spacing:
    :func:`~mining_pipeline.core.drilling.drillholes.point_supports`) is core that instrument
    read. The other instruments follow in ``ranked`` order, and each one's readings count only
    at depths outside the core the instruments before it read, converted by its element's
    relation where :func:`instrument_relation` accepts one (the hole's own before the pooled
    one), with ``converted`` set; an element without an accepted conversion contributes
    nothing, and leaves that core to the next
    instrument. A reading below detection is converted with its limit. ``read_value_ppm``
    keeps the value as read. No two instruments ever share a depth of the series.
    """

    reference = ranked[0]
    factors = accepted_conversions(relation)
    frames = []
    for (hole, element), block in readings.groupby(["hole_id", "element"], sort=True):
        starts, ends = np.zeros(0), np.zeros(0)
        for instrument in ranked:
            group = block[block.instrument == instrument]
            if group.empty:
                continue
            if instrument == reference:
                factor, log_sd = 1.0, 0.0
            elif (found := conversion_of(factors, instrument, element, hole)) is not None:
                factor, log_sd = found
            else:
                continue
            depth = group.depth_m.to_numpy(float)[:, None]
            covered = ((depth >= starts[None, :]) & (depth < ends[None, :])).any(axis=1)
            group = group[~covered]
            if group.empty:
                continue
            own_starts, own_ends = point_supports(
                group.depth_m.to_numpy(float), maximum_spacing_m=maximum_spacing_m[str(hole)]
            )
            starts, ends = np.r_[starts, own_starts], np.r_[ends, own_ends]
            frames.append(
                group.assign(
                    scale=reference,
                    converted=instrument != reference,
                    conversion_factor=factor,
                    conversion_log_sd=log_sd,
                    read_value_ppm=group.value_ppm,
                    value_ppm=group.value_ppm * factor,
                    detection_limit_ppm=group.detection_limit_ppm * factor,
                    error_ppm=group.error_ppm * factor,
                )
            )
    if not frames:
        return pd.DataFrame(columns=SERIES_COLUMNS)
    series = pd.concat(frames, ignore_index=True)
    return series.sort_values(["hole_id", "element", "depth_m"], kind="stable").reset_index(
        drop=True
    )[[column for column in SERIES_COLUMNS if column in series] + _extra(series)]


def _extra(frame: pd.DataFrame) -> list[str]:
    return [column for column in frame.columns if column not in SERIES_COLUMNS]


@dataclass
class CorePXRF:
    """The core pXRF of a set of recent holes: per instrument, related, and on one scale.

    ``readings`` holds every distinct reading of every hole on its own instrument's scale;
    ``series`` the one series per hole and element on ``reference``'s scale
    (:func:`reference_series`), or, where every hole was read by one instrument only, that
    instrument's readings as read. ``pairs`` and ``relation`` are empty where nothing needed
    converting. ``partial_shots`` lists the partial shots set aside (:func:`partial_shots`).
    ``maximum_spacing_m`` is each hole's declared widest spacing between readings.
    """

    readings: pd.DataFrame
    duplicates: pd.DataFrame
    sources: list[dict[str, Any]]
    pairs: pd.DataFrame
    relation: pd.DataFrame
    series: pd.DataFrame
    reference: str | None
    scale: ScaleSpec | None = None
    partial_shots: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(columns=PARTIAL_COLUMNS)
    )
    maximum_spacing_m: dict[str, float] = field(default_factory=dict)

    def series_without(self, hole: str) -> pd.DataFrame:
        """Every hole's series on the reference's scale with each conversion fitted on the
        other holes' readings and pairs alone, so a classifier tested on ``hole`` learns
        nothing of that hole from its conversion (the audit's ML-01): its readings of an
        instrument or element no other hole relates stay off the series. The series itself
        where nothing needed converting."""

        if self.scale is None or self.relation.empty:
            return self.series
        keep = self.readings.hole_id.astype(str) != str(hole)
        pairs = self.pairs[self.pairs.hole_id.astype(str) != str(hole)]
        relation = instrument_relation(self.readings[keep], pairs, self.scale)
        instruments = sorted(self.readings.instrument.dropna().unique())
        return reference_series(
            self.readings,
            relation,
            ranked=self.scale.ranked(instruments),
            maximum_spacing_m=self.maximum_spacing_m,
        )

    def summary(self) -> dict[str, Any]:
        counts = (
            self.readings.drop_duplicates(["hole_id", "instrument", "reading_id"])
            .groupby(["hole_id", "instrument"])
            .size()
            .reset_index(name="readings")
            .to_dict("records")
            if len(self.readings)
            else []
        )
        converted = (
            sorted(self.relation.loc[self.relation.converted.astype(bool), "element"].unique())
            if len(self.relation)
            else []
        )
        return {
            "reference": self.reference,
            "scale": None if self.scale is None else self.scale.model_dump(),
            "readings": {
                f"{row['hole_id']} {row['instrument']}": int(row["readings"]) for row in counts
            },
            "duplicate_copies": len(self.duplicates),
            "partial_shots_set_aside": len(self.partial_shots),
            "duplicate_copies_differing": (
                int((self.duplicates.elements_differing > 0).sum()) if len(self.duplicates) else 0
            ),
            "converted_elements": converted,
            "converted_readings": (
                int(self.series[self.series.converted.astype(bool)].reading_id.nunique())
                if len(self.series)
                else 0
            ),
            "files_not_read": [
                {"hole_id": record["hole_id"], "file": record["file"], "reason": record["not_read"]}
                for record in self.sources
                if "not_read" in record
            ],
        }


def read_core_pxrf(
    recents: Sequence[dict[str, Any]],
    *,
    resolve: Callable[[Any], Path],
    notes: list[str],
    sample_depth: Callable[[Any], float | None],
    scale: ScaleSpec | None,
) -> CorePXRF:
    """The core pXRF of every recent hole that declares ``core_pxrf``, on one scale.

    Core read by more than one instrument needs ``scale``, the declared reference and the
    rules for converting another instrument to it; the relation pools the pairs of every hole,
    so it is measured once for the whole set.
    """

    for recent in recents:
        if recent.get("core_pxrf") and "pxrf_support_m" in recent:
            raise ValueError(
                f"{recent['hole_id']}: pxrf_support_m is replaced by pxrf_maximum_spacing_m, the "
                "widest spacing at which the core was read; each reading now stands for the core "
                "halfway to its neighbours"
            )
    holes = [
        hole_readings(recent, resolve=resolve, notes=notes, sample_depth=sample_depth)
        for recent in recents
        if recent.get("core_pxrf")
    ]
    readings = (
        pd.concat([hole.readings for hole in holes], ignore_index=True)
        if holes
        else (pd.DataFrame(columns=[*READING_COLUMNS, "reading_identity"]))
    )
    duplicates = (
        pd.concat([hole.duplicates for hole in holes], ignore_index=True)
        if holes
        else pd.DataFrame(columns=DUPLICATE_COLUMNS)
    )
    sources = [record for hole in holes for record in hole.sources]
    partial = (
        pd.concat([hole.partial_shots for hole in holes], ignore_index=True)
        if holes
        else pd.DataFrame(columns=PARTIAL_COLUMNS)
    )
    instruments = sorted(readings.instrument.dropna().unique())
    spacing = {
        str(recent["hole_id"]): float(recent["pxrf_maximum_spacing_m"])
        for recent in recents
        if recent.get("core_pxrf")
    }
    if scale is None:
        if len(instruments) > 1:
            raise ValueError(
                f"the core pXRF was read by {', '.join(instruments)}; declare "
                "holes.core_pxrf_scale with the reference instrument and the rules for "
                "converting the others to it, because two instruments are never averaged"
            )
        reference = instruments[0] if instruments else None
        series = readings.assign(
            scale=reference,
            converted=False,
            conversion_factor=1.0,
            conversion_log_sd=0.0,
            read_value_ppm=readings.value_ppm,
        )
        return CorePXRF(
            readings,
            duplicates,
            sources,
            pd.DataFrame(),
            pd.DataFrame(),
            series,
            reference,
            partial_shots=partial,
            maximum_spacing_m=spacing,
        )
    pairs = instrument_pairs(readings, scale)
    relation = instrument_relation(readings, pairs, scale)
    series = reference_series(
        readings, relation, ranked=scale.ranked(instruments), maximum_spacing_m=spacing
    )
    return CorePXRF(
        readings,
        duplicates,
        sources,
        pairs,
        relation,
        series,
        scale.reference,
        scale,
        partial_shots=partial,
        maximum_spacing_m=spacing,
    )
