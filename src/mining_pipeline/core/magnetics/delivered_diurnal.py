"""The contractor's diurnal correction set beside the campaign's own base records.

A contractor's compiled table of the survey (``acquisition.NOT_READ_PROCESSED``) is never read as
acquisition. Where it carries the raw field beside the diurnal-corrected field, its rows are
matched to the campaign's readings, and the correction the contractor applied to each reading is
compared, day by day and base record by base record, with the campaign's base records at the
same time. The comparison is a QA check: it changes no reading, correction or product.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.core.magnetics.delivered_columns import RECOGNISED_COLUMNS, normalised

if TYPE_CHECKING:
    from mining_pipeline.core.magnetics.contracts import CampaignSettings, ProcessingState

#: A table row is a reading's when its position lies within this distance on each axis, its raw
#: field within ``FIELD_TOLERANCE_NT`` and, where the table carries times, its time within
#: ``TIME_TOLERANCE_S``. They allow a table rounded to 0.1 m, 0.1 nT and 1 s, and little more, so
#: the next reading 10 Hz along a flight line, a few decimetres on, rarely qualifies as well.
POSITION_TOLERANCE_M = 0.05
FIELD_TOLERANCE_NT = 0.05
TIME_TOLERANCE_S = 0.5
#: A reading with two table rows within tolerance whose corrections differ by more than this is
#: left unmatched, since either row could be its own (a walker standing still repeats a position
#: and a field).
CORRECTION_TOLERANCE_NT = 0.02
#: The fewest matched readings a day's group needs before its correction is compared.
MIN_MATCHED_READINGS = 50
#: A base record, at its own day or moved whole days, is a candidate for a group only where it
#: spans at least this share of the group's matched readings.
MIN_RECORD_SHARE = 0.5
#: A base record matches the contractor's correction when their median difference is within this.
AGREEMENT_NT = 1.0
#: The record the campaign used stays the best match unless another is closer by more than this:
#: records that agree more closely cannot be told apart by the correction.
DISTINCT_NT = 0.5
#: The contractor's datum is one constant when the groups holding ``CONSTANT_SHARE`` of the matched
#: readings lie within ``DATUM_CONSTANT_NT`` of the groups' median datum.
DATUM_CONSTANT_NT = 0.5
CONSTANT_SHARE = 0.9
DAY_S = 86_400.0

#: What the source provenance says of a processing table the comparison read.
QA_READ = "read only for the comparison of the contractor's diurnal correction"

AGREES = "agrees"
OTHER_RECORD = "matches another record"
NO_CLOSE_RECORD = "no record within the agreement limit"
NO_RECORD = "no base record covers it"
TOO_FEW = "too few matched readings"


#: The campaign manifest key and ``ProcessingState.comparisons`` name of the comparison.
NAME = "delivered_diurnal_check"


def check_campaign(
    inputs, state: ProcessingState, base, settings: CampaignSettings, observations, walked
) -> None:
    """Compare the delivered processing tables under a campaign's roots with its base records.

    ``observations`` are the survey's corrected readings and ``walked`` its walking campaign
    (``ground.GroundCampaign``) or None; a ground-only survey's readings are its walking
    campaign's, and are compared once. The comparison is kept in ``state.comparisons`` for the
    QA/QC workbook and the campaign manifest, and its summary and checks join the run's; nothing
    is recorded when no such table lies under the roots.
    """

    from mining_pipeline.core.magnetics import acquisition

    tables = [path for path, why in inputs.not_read if why == acquisition.NOT_READ_PROCESSED]
    if not tables:
        return
    frames = [observations]
    if walked is not None and walked.observations is not observations:
        frames.append(walked.observations)
    comparison = compare_delivered_diurnal(tables, frames, base, settings)
    state.comparisons[NAME] = comparison
    state.metrics.update(comparison.metrics)
    state.checks.update(comparison.checks)


def mark_read(provenance: Sequence[dict], state: ProcessingState) -> None:
    """Name the comparison beside each table it read in the source provenance.

    Processing still reads nothing from such a table, so its row keeps the ``not read`` role and
    reason that discovery gave it.
    """

    comparison = state.comparisons.get(NAME)
    if comparison is None:
        return
    compared = {str(path.resolve()) for path in comparison.read_paths}
    for row in provenance:
        if row.get("role") == "not read" and row.get("source_path") in compared:
            row["read_for_qa"] = QA_READ


@dataclass(frozen=True)
class DiurnalComparison:
    """The tables read, each day's comparison and the summary the run records."""

    tables: tuple[dict, ...]
    days: tuple[dict, ...]
    metrics: dict[str, Any]
    checks: dict[str, bool]
    read_paths: tuple[Path, ...]

    def sheets(self) -> dict[str, Any]:
        """The QA/QC workbook's sheets of the comparison: its groups and its tables."""

        import pandas as pd

        return {
            "diurnal_check_days": pd.DataFrame(list(self.days)),
            "diurnal_check_tables": pd.DataFrame(list(self.tables)),
        }

    def manifest(self) -> dict[str, Any]:
        return {
            "method": METHOD,
            "tolerances": {
                "position_m": POSITION_TOLERANCE_M,
                "field_nt": FIELD_TOLERANCE_NT,
                "time_s": TIME_TOLERANCE_S,
                "agreement_nt": AGREEMENT_NT,
                "distinct_nt": DISTINCT_NT,
                "datum_constant_nt": DATUM_CONSTANT_NT,
                "datum_constant_share": CONSTANT_SHARE,
                "min_matched_readings": MIN_MATCHED_READINGS,
            },
            "summary": self.metrics,
            "checks": self.checks,
            "tables": list(self.tables),
            "days": list(self.days),
        }


METHOD = (
    "Rows of the contractor's processed table are matched to the campaign's retained readings by "
    "position and raw field (and time and line where the table carries them). The contractor's "
    "correction of each matched reading (corrected minus raw field) plus a base record's field "
    "at that time is the contractor's datum when the record is the one the contractor used. For "
    "each day and base record the campaign used (and the readings it left uncorrected, judged "
    "against the records it used that day), every base record is tried at its own time and "
    "whole days either side of it, wherever it spans the readings; the record whose field leaves "
    "the steadiest datum is the contractor's. The datum is one constant when the groups holding "
    "nine tenths of the matched readings agree on it, else each record's own. Differences are "
    "the contractor's implied base field (datum minus correction) less the base record's field "
    "at the same time."
)


def compare_delivered_diurnal(
    tables: Sequence[Path],
    observations: Sequence[Any],
    base,
    settings: CampaignSettings,
    *,
    base_records=None,
) -> DiurnalComparison:
    """Compare the diurnal correction in delivered processing ``tables`` with the campaign's
    base records.

    ``observations`` are frames of the campaign's corrected readings (``timestamp_utc``,
    ``easting_m``, ``northing_m``, ``mag_nt``, ``diurnal_corrected_nt`` and, where it has them,
    ``line_id``); ``base`` is the merged base series the campaign corrected them with, or None.
    ``base_records`` are the base records tried against the contractor's correction, a frame of
    ``timestamp_utc``, ``mag_nt`` and ``base_source`` like ``base``; by default those of ``base``,
    which holds every record a campaign reads. A different set judges a placement the campaign
    would refuse, such as two records placed on one day by stale headers.
    A table that cannot be read or matched is reported, never raised.
    """

    readings = _readings(observations, base)
    declared = dict(settings.delivered_table_columns)
    records: list[dict] = []
    frames = []
    span = (float(readings["t"].min()), float(readings["t"].max())) if len(readings) else (0.0, 0.0)
    for path in tables:
        record, frame = _read_table(Path(path), declared, settings.target_epsg, span)
        records.append(record)
        if frame is not None:
            frames.append(frame.assign(table=len(records) - 1))
    matched = np.empty(0, dtype=int), np.empty(0, dtype=float)
    ambiguous = 0
    for record in records:
        record["repeated_rows"] = record["matched_rows"] = 0
    if frames:
        combined, repeated = _without_repeats(frames)
        for index, count in repeated.items():
            records[index]["repeated_rows"] = int(count)
        matched, ambiguous, by_table = _match(readings, combined)
        for index, count in by_table.items():
            records[index]["matched_rows"] = int(count)
        if "t" in combined and combined["t"].isna().any():
            for record in records:
                if record["time"].endswith("taken as UTC"):
                    record["time"] += "; not used, since another table has no times"
    readings["correction"] = np.nan
    readings.loc[matched[0], "correction"] = matched[1]
    days = _compare_days(readings, _record_series(base if base_records is None else base_records))
    compared = [row for row in days if row["status"] not in (TOO_FEW, NO_RECORD)]
    compared_days = {row["day"] for row in compared}
    disagreeing_days = {row["day"] for row in compared if row["status"] != AGREES}
    flagged = [row for row in days if row["flagged"]]
    datum = next((row["datum_model"] for row in days if row["datum_model"]), None)
    constant = next((row["datum_nt"] for row in days if row["datum_model"] == "constant"), None)
    metrics: dict[str, Any] = {
        "delivered_diurnal_tables": len(records),
        "delivered_diurnal_tables_compared": sum(1 for r in records if r["status"] == "compared"),
        "delivered_diurnal_readings": len(readings),
        "delivered_diurnal_readings_matched": len(matched[0]),
        "delivered_diurnal_matched_fraction": (
            round(len(matched[0]) / len(readings), 4) if len(readings) else 0.0
        ),
        "delivered_diurnal_readings_ambiguous": ambiguous,
        "delivered_diurnal_datum": datum or "not determined",
        "delivered_diurnal_datum_nt": constant,
        "delivered_diurnal_days_compared": len(compared_days),
        "delivered_diurnal_days_agreeing": len(compared_days - disagreeing_days),
        "delivered_diurnal_days_flagged": json.dumps(
            [f"{row['day']} ({row['best_record']})" for row in flagged]
        ),
    }
    checks = {"delivered_diurnal_correction_compared": bool(compared)}
    if compared:
        checks["delivered_diurnal_correction_agrees"] = not disagreeing_days
    return DiurnalComparison(
        tables=tuple(records),
        days=tuple(days),
        metrics=metrics,
        checks=checks,
        read_paths=tuple(
            Path(path) for path, record in zip(tables, records, strict=True) if record["read"]
        ),
    )


def _header(path: Path) -> tuple[list[str], str]:
    """A delimited table's column names and its separator, read from its first non-empty line."""

    with path.open("r", encoding="utf-8-sig", errors="replace") as source:
        line = next((text for text in source if text.strip()), "")
    if ";" in line:
        separator = ";"
    elif "\t" in line:
        separator = "\t"
    elif "," in line:
        separator = ","
    else:
        separator = r"\s+"
    names = line.strip().split() if separator == r"\s+" else line.rstrip("\r\n").split(separator)
    return [name.strip() for name in names], separator


def _columns(names: list[str], declared: Mapping[str, Sequence[str]]):
    """Each role's column position and how it was found, declared names first."""

    found: dict[str, tuple[int, str]] = {}
    folded = {name.strip().casefold(): index for index, name in enumerate(names)}
    for role, alternatives in declared.items():
        for name in alternatives:
            if name.strip().casefold() in folded:
                found[role] = (folded[name.strip().casefold()], "declared")
                break
    spelt = {normalised(name): index for index, name in enumerate(names)}
    for role, spellings in RECOGNISED_COLUMNS.items():
        if role in found:
            continue
        for spelling in spellings:
            if spelling in spelt:
                found[role] = (spelt[spelling], "recognised")
                break
    return found


def _read_table(path: Path, declared, epsg: int, span: tuple[float, float]):
    """One delivered table's report record and its usable rows (x, y, raw, correction and
    optionally t and line), or None for the rows when the table cannot be compared."""

    import pandas as pd

    from mining_pipeline.core.datasets.fingerprints import sha256_file

    record: dict[str, Any] = {
        "table": path.name,
        "path": str(path.resolve()),
        "sha256": sha256_file(path),
        "bytes": path.stat().st_size,
        "read": False,
        "rows": 0,
        "usable_rows": 0,
        "columns": "",
        "coordinates": "",
        "time": "",
        "line": "",
        "status": "",
    }
    try:
        names, separator = _header(path)
    except OSError as exc:
        record["status"] = f"not compared: the table could not be opened ({exc})"
        return record, None
    found = _columns(names, declared)
    record["columns"] = "; ".join(
        f"{role}={names[index]} ({basis})" for role, (index, basis) in sorted(found.items())
    )
    projected = {"easting", "northing"} <= set(found)
    geographic = {"longitude", "latitude"} <= set(found)
    if not {"raw", "corrected"} <= set(found) or not (projected or geographic):
        record["status"] = "not compared: no column names " + " and ".join(
            need
            for need, present in (
                ("a raw field", "raw" in found),
                ("a diurnal-corrected field", "corrected" in found),
                ("a position", projected or geographic),
            )
            if not present
        )
        return record, None
    roles = [
        "raw",
        "corrected",
        *(("easting", "northing") if projected else ("longitude", "latitude")),
    ]
    roles += [role for role in ("time", "date", "line") if role in found]
    positions = sorted({found[role][0] for role in roles})
    try:
        # ``index_col=False``: a row with one field more than the header (a trailing separator)
        # would otherwise turn the first column into the index and shift every name by one.
        frame = pd.read_csv(
            path,
            sep=separator,
            header=0,
            usecols=positions,
            index_col=False,
            skipinitialspace=True,
            # A stray text row makes a column mixed; it is read whole and coerced below.
            low_memory=False,
            encoding="utf-8-sig",
            encoding_errors="replace",
            engine="c",
        )
    except (OSError, ValueError, pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
        record["status"] = f"not compared: the table could not be read ({exc})"
        return record, None
    record["read"] = True
    by_position = dict(zip(positions, frame.columns, strict=True))
    column = {role: frame[by_position[found[role][0]]] for role in roles}
    record["rows"] = len(frame)
    raw = pd.to_numeric(column["raw"], errors="coerce").to_numpy(float)
    corrected = pd.to_numeric(column["corrected"], errors="coerce").to_numpy(float)
    if projected:
        x = pd.to_numeric(column["easting"], errors="coerce").to_numpy(float)
        y = pd.to_numeric(column["northing"], errors="coerce").to_numpy(float)
        record["coordinates"] = f"easting and northing, taken in the campaign CRS EPSG:{epsg}"
    else:
        from pyproj import Transformer

        x, y = Transformer.from_crs(4326, epsg, always_xy=True).transform(
            pd.to_numeric(column["longitude"], errors="coerce").to_numpy(float),
            pd.to_numeric(column["latitude"], errors="coerce").to_numpy(float),
        )
        record["coordinates"] = f"longitude and latitude (WGS 84), projected to EPSG:{epsg}"
    rows = pd.DataFrame(
        {"x": x, "y": y, "raw": raw, "correction": corrected - raw}, index=frame.index
    )
    if "time" in found:
        seconds, record["time"] = _table_times(column, found, names, span)
        if seconds is not None:
            rows["t"] = seconds
    else:
        record["time"] = "no time column"
    if "line" in found:
        rows["line"] = column["line"].astype("string").str.strip().to_numpy(object)
        record["line"] = (
            f"{names[found['line'][0]]}: a reading's line keeps its prevailing table line"
        )
    else:
        record["line"] = "no line column"
    rows = rows.dropna(subset=["x", "y", "raw", "correction"])
    record["usable_rows"] = len(rows)
    record["status"] = "compared"
    return record, rows


def _table_times(column, found, names, span):
    """A table's times as UTC epoch seconds, or None with the reason they are not used."""

    import pandas as pd

    time_name = names[found["time"][0]]
    if "date" in found:
        text = column["date"].astype(str).str.strip() + " " + column["time"].astype(str).str.strip()
        label = f"{names[found['date'][0]]} with {time_name}"
    elif found["time"][1] == "recognised" and normalised(time_name) == "time":
        return None, f"{time_name} not used: a time of day without a date column"
    else:
        text = column["time"].astype(str).str.strip()
        label = time_name
    stamps = pd.to_datetime(text, utc=True, errors="coerce")
    unread = stamps.isna().to_numpy()
    if unread.any():
        return None, f"{label} not used: {int(unread.sum())} of its values are not a date and time"
    seconds = stamps.dt.as_unit("ns").astype("int64").to_numpy().astype(float) / 1e9
    if not ((seconds >= span[0] - DAY_S) & (seconds <= span[1] + DAY_S)).any():
        return None, f"{label} not used: its times do not overlap the campaign's readings"
    return seconds, f"{label}, taken as UTC"


def _without_repeats(frames):
    """The tables' rows with every repeat of an earlier row dropped, and how many rows each table
    repeated: a table delivered whole and again in parts is one set of rows."""

    import pandas as pd

    combined = pd.concat(frames, ignore_index=True)
    subset = [name for name in ("x", "y", "raw", "correction", "t") if name in combined]
    repeated_mask = combined.duplicated(subset=subset, keep="first")
    repeated = combined.loc[repeated_mask, "table"].value_counts().to_dict()
    return combined.loc[~repeated_mask].reset_index(drop=True), repeated


def _match(readings, table):
    """The matched readings' positions and the contractor's correction of each, the readings left
    unmatched because more than one row could be theirs, and the rows matched per table."""

    from scipy.spatial import KDTree

    # Times decide a match only when every row has one: a row without a time could not match.
    use_time = "t" in table and bool(table["t"].notna().all())
    names = ["x", "y", "raw", *(["t"] if use_time else [])]
    scale = np.array(
        [
            1.0 / POSITION_TOLERANCE_M,
            1.0 / POSITION_TOLERANCE_M,
            1.0 / FIELD_TOLERANCE_NT,
            *([1.0 / TIME_TOLERANCE_S] if use_time else []),
        ]
    )
    rows = table.dropna(subset=names).reset_index(drop=True)
    if rows.empty or readings.empty:
        return (np.empty(0, dtype=int), np.empty(0, dtype=float)), 0, {}
    tree = KDTree(rows[names].to_numpy(float) * scale)
    query = readings[names].to_numpy(float) * scale
    # The Chebyshev norm on axes scaled by their tolerances holds every axis to its own tolerance.
    _distance, index = tree.query(query, k=2, p=np.inf, distance_upper_bound=1.0 + 1e-9)
    count = len(rows)
    first, second = index[:, 0], index[:, 1]
    found = first < count
    correction = rows["correction"].to_numpy(float)
    rival = found & (second < count)
    rival[rival] = (
        np.abs(correction[first[rival]] - correction[second[rival]]) > CORRECTION_TOLERANCE_NT
    )
    keep = found & ~rival
    # One table row is one reading's: a row that two readings both reach is neither's.
    taken = np.bincount(first[keep], minlength=count)
    keep[keep] = taken[first[keep]] == 1
    if "line" in rows:
        kept = np.flatnonzero(keep)
        consistent = _line_consistent(
            readings["line_id"].to_numpy(object)[kept], rows["line"].to_numpy(object)[first[kept]]
        )
        keep[kept[~consistent]] = False
    ambiguous = int((found & ~keep).sum())
    positions = np.flatnonzero(keep)
    by_table = rows["table"].to_numpy(int)[first[positions]]
    tables, counts = np.unique(by_table, return_counts=True)
    return (
        (positions, correction[first[positions]]),
        ambiguous,
        {int(table): int(n) for table, n in zip(tables, counts, strict=True)},
    )


def _line_consistent(campaign_lines: np.ndarray, table_lines: np.ndarray) -> np.ndarray:
    """Whether each match keeps its campaign line's prevailing table line; a reading whose table
    row lies on another line is a different pass over the same spot. A match without a line on
    either side (a table without a line column beside one with it) is kept."""

    import pandas as pd

    frame = pd.DataFrame({"campaign": campaign_lines, "table": table_lines})
    lined = (frame["campaign"].notna() & frame["table"].notna()).to_numpy(bool)
    counts = frame.loc[lined].groupby(["campaign", "table"]).size().reset_index(name="n")
    prevailing = (
        counts.sort_values("n", ascending=False, kind="stable")
        .drop_duplicates("campaign")
        .set_index("campaign")["table"]
    )
    expected = frame["campaign"].map(prevailing)
    return ~lined | (frame["table"] == expected).fillna(False).to_numpy(bool)


def _readings(observations: Sequence[Any], base):
    """The campaign's readings with their epoch time, position, raw field, line, UTC day and the
    base record that corrected each ("" where none did)."""

    import pandas as pd

    from mining_pipeline.core.magnetics.corrections import epoch_seconds

    parts = []
    for frame in observations:
        if frame is None or len(frame) == 0:
            continue
        parts.append(
            pd.DataFrame(
                {
                    "t": epoch_seconds(frame["timestamp_utc"]),
                    "x": frame["easting_m"].to_numpy(float),
                    "y": frame["northing_m"].to_numpy(float),
                    "raw": pd.to_numeric(frame["mag_nt"], errors="coerce").to_numpy(float),
                    "line_id": (
                        frame["line_id"].astype(object).to_numpy()
                        if "line_id" in frame
                        else np.full(len(frame), None, dtype=object)
                    ),
                    "base_corrected": frame["diurnal_corrected_nt"].notna().to_numpy(),
                }
            )
        )
    columns = ["t", "x", "y", "raw", "line_id", "base_corrected", "day", "used"]
    if not parts:
        return pd.DataFrame(columns=columns)
    readings = pd.concat(parts, ignore_index=True).dropna(subset=["t", "x", "y", "raw"])
    readings = readings.reset_index(drop=True)
    readings["day"] = pd.to_datetime(readings["t"], unit="s", utc=True).dt.strftime("%Y-%m-%d")
    readings["used"] = ""
    if base is not None and len(base) and readings["base_corrected"].any():
        order = np.argsort(epoch_seconds(base["timestamp_utc"]), kind="stable")
        base_time = epoch_seconds(base["timestamp_utc"])[order]
        sources = base["base_source"].astype(str).to_numpy(object)[order]
        times = readings["t"].to_numpy(float)
        insertion = np.searchsorted(base_time, times)
        left = np.clip(insertion - 1, 0, len(base_time) - 1)
        right = np.clip(insertion, 0, len(base_time) - 1)
        nearest = np.where(
            np.abs(times - base_time[left]) <= np.abs(base_time[right] - times), left, right
        )
        corrected = readings["base_corrected"].to_numpy(bool)
        used = np.full(len(readings), "", dtype=object)
        used[corrected] = sources[nearest[corrected]]
        readings["used"] = used
    return readings[columns]


def _record_series(base) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """Each base record's own times and field. A time two identical copies share is named for
    both, so each record keeps every reading it holds."""

    from mining_pipeline.core.magnetics.corrections import epoch_seconds

    if base is None or not len(base):
        return {}
    frame = base[["timestamp_utc", "mag_nt", "base_source"]].copy()
    frame["t"] = epoch_seconds(frame["timestamp_utc"])
    frame["record"] = frame["base_source"].astype(str).str.split(";")
    frame = frame.explode("record")
    series = {}
    for name, part in frame.groupby("record", sort=True):
        part = part.sort_values("t")
        if len(part) >= 2:
            series[str(name)] = (part["t"].to_numpy(float), part["mag_nt"].to_numpy(float))
    return series


@dataclass(frozen=True)
class _Fit:
    record: str
    shift_days: int
    covered: int
    datum_nt: float
    median_nt: float
    p90_nt: float


def _fit(times, corrections, series, shift: int, datum: float | None) -> _Fit | None:
    """How well one base record, moved ``shift`` whole days, explains a group's corrections.

    The record is read wherever it spans a reading, across gaps of any length: the question is
    which record the contractor's correction follows, and a contractor may bridge gaps the
    campaign does not (Nudengiin Khar's Base_0820.txt has gaps of up to 415 s where garbled rows
    were skipped; the campaign leaves the readings in them uncorrected, the contractor
    interpolated).
    """

    record_time, record_field = series[1]
    query = times - shift * DAY_S
    covered = (query >= record_time[0]) & (query <= record_time[-1])
    count = int(covered.sum())
    if count < max(MIN_MATCHED_READINGS, MIN_RECORD_SHARE * len(times)):
        return None
    # The contractor corrected ``raw + (datum - base)``, so the correction plus the field of the
    # record it used is the same datum for every reading.
    implied = corrections[covered] + np.interp(query[covered], record_time, record_field)
    level = float(np.median(implied)) if datum is None else datum
    difference = np.abs(implied - level)
    return _Fit(
        record=series[0],
        shift_days=shift,
        covered=count,
        datum_nt=level,
        median_nt=float(np.median(difference)),
        p90_nt=float(np.percentile(difference, 90)),
    )


def _fits(times, corrections, records, datum: float | None) -> list[_Fit]:
    fits = []
    for name, (record_time, record_field) in records.items():
        first = math.floor((times.min() - record_time[-1]) / DAY_S)
        last = math.ceil((times.max() - record_time[0]) / DAY_S)
        for shift in range(first, last + 1):
            fit = _fit(times, corrections, (name, (record_time, record_field)), shift, datum)
            if fit is not None:
                fits.append(fit)
    return fits


def _best(fits: list[_Fit], own: set[str]) -> tuple[_Fit | None, _Fit | None]:
    """The record that best explains a group's corrections, and the fit of the campaign's own
    record for it (the best of ``own`` at its own day)."""

    candidates = [fit for fit in fits if fit.shift_days == 0 and fit.record in own]
    own_fit = min(candidates, key=lambda fit: fit.median_nt) if candidates else None
    if not fits:
        return None, own_fit
    best = min(fits, key=lambda fit: (fit.median_nt, -fit.covered, fit.shift_days != 0, fit.record))
    if own_fit is not None and own_fit.median_nt <= best.median_nt + DISTINCT_NT:
        best = own_fit
    return best, own_fit


@dataclass
class _Group:
    """The matched readings of one day that the campaign corrected with one base record, or left
    uncorrected (``used`` empty).

    ``own`` names the records the group is judged against: the record it was corrected with, or,
    for readings left uncorrected, every record the campaign used that day, since the question is
    whether the contractor corrected the day with a record the campaign gave another day.
    """

    day: str
    used: str
    readings: int
    times: np.ndarray
    corrections: np.ndarray
    own: set[str]
    best: _Fit | None = None
    own_fit: _Fit | None = None

    def compare(self, records, datum: float | None) -> None:
        fits = _fits(self.times, self.corrections, records, datum)
        self.best, self.own_fit = _best(fits, self.own)


def _compare_days(readings, records) -> list[dict]:
    """One row per day and base record the campaign used."""

    def names(used) -> set[str]:
        return set(filter(None, str(used).split(";")))

    by_day = readings.groupby("day")["used"].unique()
    groups = []
    for (day, used), group in readings.groupby(["day", "used"], sort=True):
        matched = group.loc[group["correction"].notna()]
        groups.append(
            _Group(
                day=str(day),
                used=str(used),
                readings=len(group),
                times=matched["t"].to_numpy(float),
                corrections=matched["correction"].to_numpy(float),
                own=names(used) or set().union(*(names(other) for other in by_day[day])),
            )
        )
    for group in groups:
        if len(group.times) >= MIN_MATCHED_READINGS and records:
            group.compare(records, None)
    constant = _constant_datum(groups)
    if constant is not None:
        # Held to one datum, a record from another day can no longer absorb a level difference,
        # so the records are compared again against it.
        for group in groups:
            if group.best is not None:
                group.compare(records, constant)
    close = any(group.best is not None and group.best.median_nt <= AGREEMENT_NT for group in groups)
    model = "constant" if constant is not None else ("per record" if close else None)
    return [_day_row(group, records, model) for group in groups]


def _constant_datum(groups: list[_Group]) -> float | None:
    """The contractor's one datum, where the groups holding ``CONSTANT_SHARE`` of the readings
    matched to a record agree on it within ``DATUM_CONSTANT_NT``; None otherwise.

    The share, rather than every group, decides because a short, quiet group can be matched by
    another day's record whose free datum absorbs the level difference.
    """

    close = [
        (g.best, len(g.times))
        for g in groups
        if g.best is not None and g.best.median_nt <= AGREEMENT_NT
    ]
    if not close:
        return None
    level = float(np.median([fit.datum_nt for fit, _count in close]))
    total = sum(count for _fit, count in close)
    steady = sum(count for fit, count in close if abs(fit.datum_nt - level) <= DATUM_CONSTANT_NT)
    return round(level, 2) if steady >= CONSTANT_SHARE * total else None


def _day_row(group: _Group, records, model: str | None) -> dict:
    best, own = group.best, group.own_fit
    used = group.used or "none"
    matched = len(group.times)
    if matched < MIN_MATCHED_READINGS:
        status = TOO_FEW
    elif best is None:
        status = NO_RECORD
    elif best.median_nt > AGREEMENT_NT:
        status = NO_CLOSE_RECORD
    elif best is own:
        status = AGREES
    else:
        status = OTHER_RECORD
    placed = _day_of(float(np.median(records[best.record][0]))) if best is not None else None
    row = {
        "day": group.day,
        "campaign_record": used,
        "readings": group.readings,
        "matched": matched,
        "matched_fraction": round(matched / group.readings, 4) if group.readings else 0.0,
        "campaign_record_median_nt": _rounded(own.median_nt if own else None),
        "campaign_record_p90_nt": _rounded(own.p90_nt if own else None),
        "best_record": best.record if best else None,
        "best_record_campaign_day": placed,
        "best_record_shift_days": best.shift_days if best else None,
        "best_median_nt": _rounded(best.median_nt if best else None),
        "best_p90_nt": _rounded(best.p90_nt if best else None),
        "datum_nt": _rounded(best.datum_nt if best else None),
        "datum_model": model if best is not None else None,
        "status": status,
        "flagged": status == OTHER_RECORD,
    }
    row["finding"] = _finding(row)
    return row


def _finding(row: dict) -> str:
    status, used = row["status"], row["campaign_record"]
    if status == TOO_FEW:
        return f"{row['matched']} of {row['readings']} readings matched the contractor's table."
    if status == NO_RECORD:
        return "No base record covers the matched readings."
    best = (
        f"{row['best_record']} (median {row['best_median_nt']:.2f} nT, 90th percentile "
        f"{row['best_p90_nt']:.2f} nT)"
    )
    if status == AGREES and used == "none":
        return (
            f"The contractor's correction matches {best}, which the campaign used that day; the "
            "campaign left these readings uncorrected, in gaps of that record wider than it "
            "interpolates across."
        )
    if status == AGREES:
        return f"The contractor's correction matches {best}, the record the campaign used."
    if status == NO_CLOSE_RECORD:
        return (
            f"No base record matches the contractor's correction within {AGREEMENT_NT:.1f} nT; "
            f"the closest is {best}."
        )
    shift = row["best_record_shift_days"]
    moved = (
        f", {abs(shift)} day{'s' if abs(shift) != 1 else ''} "
        f"{'after' if shift > 0 else 'before'} the day the campaign placed it on "
        f"({row['best_record_campaign_day']})"
        if shift
        else ""
    )
    campaign = (
        "the campaign corrected these readings with no base record"
        if used == "none"
        else f"the campaign used {used}"
        + (
            f" (median {row['campaign_record_median_nt']:.2f} nT)"
            if row["campaign_record_median_nt"] is not None
            else ""
        )
    )
    return f"The contractor's correction matches {best}{moved}; {campaign}."


def _day_of(seconds: float) -> str:
    import pandas as pd

    return pd.Timestamp(seconds, unit="s", tz="UTC").strftime("%Y-%m-%d")


def _rounded(value: float | None) -> float | None:
    return None if value is None or not math.isfinite(value) else round(float(value), 3)
