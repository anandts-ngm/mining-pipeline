"""Raw acquisition parsing, independent of normalized storage and processing."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

#: A GSM-19 record's clock passes midnight when a reading's time of day falls this far below the
#: last one; the base and walking readers both apply it. Smaller steps back are not a new day:
#: Nudengiin Khar's Walk_007_0804.txt repeats a half-second time at 09:32:34 and Walk_006_0816.txt
#: replays three readings 28 s ahead around a garbled transfer at 01:10, and moving either file's
#: later readings to the next day would correct them by the next day's base record. Instrument
#: time is UTC, so a record started before 08:00 in Mongolia passes UTC midnight.
MIDNIGHT_STEP = timedelta(hours=12)

_ROMAN_MONTHS = {
    "I": 1,
    "II": 2,
    "III": 3,
    "IV": 4,
    "V": 5,
    "VI": 6,
    "VII": 7,
    "VIII": 8,
    "IX": 9,
    "X": 10,
    "XI": 11,
    "XII": 12,
}


def _read_base_file_raw(path: Path, pd, *, record_date: tuple[str, str] | None = None):
    """A base file's readings; ``record_date`` is a declared (ISO date, basis) for a GSM-19W
    record whose header carries the wrong day (see ``CampaignSettings.base_record_dates``)."""

    if path.suffix.casefold() != ".parquet" and _is_gsm19w(path):
        return _parse_gsm19w(path, pd, record_date=record_date)
    if record_date is not None:
        raise MagneticCampaignError(
            f"base_record_dates names {path.name}, which is not a GSM-19W record; only a "
            "GSM-19W record keeps its day apart from its times"
        )
    if path.suffix.casefold() == ".parquet":
        frame = pd.read_parquet(path)
    else:
        separator = "\t" if path.suffix.casefold() == ".txt" else ","
        try:
            frame = pd.read_csv(path, sep=separator)
        except (pd.errors.EmptyDataError, pd.errors.ParserError) as exc:
            raise MagneticCampaignError(
                f"base file {path.name} has an unreadable table format: {exc}"
            ) from exc
    frame = frame.copy()

    def clock_basis(value):
        try:
            timestamp = pd.Timestamp(value)
        except TypeError, ValueError:
            return "invalid source timestamp"
        return (
            "explicit UTC offset in timestamp_utc"
            if timestamp.tzinfo is not None
            else "naive timestamp_utc interpreted as UTC (unverified assumption)"
        )

    inferred_basis = (
        frame["timestamp_utc"].map(clock_basis)
        if "timestamp_utc" in frame
        else "missing timestamp_utc"
    )
    if "base_time_basis" in frame:
        frame["base_time_basis"] = frame["base_time_basis"].where(
            frame["base_time_basis"].fillna("").astype(str).str.strip().ne(""), inferred_basis
        )
    else:
        frame["base_time_basis"] = inferred_basis
    if "base_reconciliation" not in frame:
        frame["base_reconciliation"] = "normalized base input"
    frame["_base_format"] = "normalized"
    return frame


_GSM_HEADER_DATE = re.compile(r"(\d{1,2})\s*([IVX]+)\s*(\d{2}|\d{4})\s*$")


def gsm_header_date(line: str) -> datetime | None:
    """Acquisition date from a GEM ``/ID n file NNsurvey.xx  DD MON YY`` header line.

    A base file whose first bytes were lost in the field keeps ``file 15survey.b   10 XI 25``
    without the ``/ID`` prefix, so the survey-file token is accepted as the anchor as well.
    Returns ``None`` for every other line.
    """

    text = line.strip()
    # ``/ID 1 file 01survey.wm  02 XI 25`` normally; a file that lost its first bytes keeps only
    # ``file 15survey.b   10 XI 25`` or ``file 08      .b   02 IX 26`` (the instrument pads the
    # survey name with spaces), so any line that opens with the file token is also accepted.
    if not re.match(r"^(?:/ID\b|file\s)", text):
        return None
    match = _GSM_HEADER_DATE.search(text)
    if match is None:
        return None
    day, roman_month, year = match.groups()
    year_number = int(year)
    if year_number < 100:
        year_number += 2000 if year_number < 70 else 1900
    try:
        return datetime(year_number, _ROMAN_MONTHS[roman_month.upper()], int(day), tzinfo=UTC)
    except (KeyError, ValueError) as exc:
        raise MagneticCampaignError(f"invalid GSM-19 acquisition date in header: {text!r}") from exc


#: How far into a file the GSM-19W ``/time nT sq`` header is looked for. A base record downloaded
#: from the instrument opens with the directory of every file in its memory, so the header moves
#: down as the memory fills: line 8 on 15 October 2026 at Nergui Undur, line 101 on 19 October with
#: 40 files stored. Up to 999 files, at two or three lines each, stay within this.
_GSM_HEADER_SEARCH_LINES = 5_000


def has_gsm19w_header(path: Path) -> bool:
    """Whether a text file is a stationary GEM GSM-19W record: its ``/time nT sq`` column header.

    The header is distinctive on its own; a file that lost its ``/Gem Systems`` banner (seen in
    the field) is still a base record. Campaign discovery and the base reader both ask this.
    """

    header = re.compile(r"(?i)^/time\s+nT\s+sq\s*$")
    try:
        with path.open("r", encoding="utf-8-sig", errors="replace") as source:
            for number, line in enumerate(source):
                if number >= _GSM_HEADER_SEARCH_LINES:
                    break
                if header.match(line):
                    return True
    except OSError:
        return False
    return False


def _is_gsm19w(path: Path) -> bool:
    return path.suffix.casefold() == ".bas" or has_gsm19w_header(path)


_PATH_DATE = re.compile(r"(20\d\d)[._-](\d{2})[._-](\d{2})")


_PATH_MONTH_DAY = re.compile(r"(?<!\d)(\d{2})[._-](\d{2})(?!\d)")


def gsm_date_from_path(path: Path) -> tuple[datetime, str] | None:
    """The acquisition date a headerless GEM file carries only in its folder or file name.

    Field crews save the base record straight from the instrument display without the ``/ID``
    banner; the day then lives in the folder (``2026.09.06``) or the file name
    (``Proton magnetometer09.06.txt``, year from the nearest dated folder). Returns the date
    and the basis it rests on, or None when nothing in the path names a day.
    """

    for part in reversed(path.parts):
        match = _PATH_DATE.search(part)
        if match:
            year, month, day = (int(v) for v in match.groups())
            try:
                return datetime(year, month, day, tzinfo=UTC), f"folder or file name {part!r}"
            except ValueError:
                continue
    year_match = next(
        (re.search(r"20\d\d", part) for part in reversed(path.parts) if re.search(r"20\d\d", part)),
        None,
    )
    month_day = _PATH_MONTH_DAY.search(path.stem)
    if year_match and month_day:
        month, day = (int(v) for v in month_day.groups())
        try:
            return datetime(
                int(year_match.group(0)), month, day, tzinfo=UTC
            ), f"file name {path.name!r} with the year of its folder"
        except ValueError:
            return None
    return None


def _parse_gsm19w(path: Path, pd, *, record_date: tuple[str, str] | None = None):
    """A GSM-19 base record's rows: time of day, field and signal quality under ``/time nT sq``.

    A row without those three columns, or whose time is not a time of day or whose field is not
    a number, is a corrupted serial transfer: Nudengiin Khar's Base_0820.txt fuses two times into
    ``080107.080237.0`` and cuts rows to ``08`` or ``0 99`` eight times among 6,740 rows. Such a
    row is skipped and listed with its reason in ``frame.attrs["rejected_records"]``, as the
    walking reader does, so the rest of the day's record still corrects the survey.

    A reading whose time of day falls more than ``MIDNIGHT_STEP`` below the last one is on the
    next day, so a record that runs past UTC midnight keeps its later readings in order.

    A declared ``record_date`` (ISO day, basis) replaces the header's day for the whole record.
    It is refused for a record whose headers name more than one day, because one declared day
    cannot place a record that spans several.
    """

    declared = None
    if record_date is not None:
        declared = datetime.fromisoformat(record_date[0]).replace(tzinfo=UTC)
    date = declared
    header_days: set[datetime] = set()
    previous: datetime | None = None
    date_basis = "GSM-19W instrument date/time interpreted as UTC (unverified clock assumption)"
    reading = False
    rows = []
    rejected: list[dict] = []
    with path.open("r", encoding="utf-8-sig", errors="replace") as source:
        for line_number, raw_line in enumerate(source, start=1):
            line = raw_line.strip()
            header_date = gsm_header_date(line)
            if header_date is not None:
                header_days.add(header_date)
                if declared is None:
                    date = header_date
                previous = None
                reading = False
                continue
            if re.match(r"(?i)^/?Gem\s+Systems\s+GSM-", line):
                # Terminal downloads can repeat the instrument banner after the last reading.
                reading = False
                continue
            if re.match(r"(?i)^/time\s+nT\s+sq", line):
                reading = True
                continue
            if not reading or not line or line.startswith("/"):
                continue
            values = re.split(r"\s+", line)
            if date is None:
                inferred = gsm_date_from_path(path)
                if inferred is None:
                    raise MagneticCampaignError(
                        f"base file {path.name} has GSM-19W rows but no dated /ID header "
                        "and no date in its folder or file name"
                    )
                date, where = inferred
                date_basis = (
                    f"no dated /ID header; day taken from the {where}, instrument time "
                    "interpreted as UTC (unverified clock assumption)"
                )
            try:
                if len(values) < 3:
                    raise MagneticCampaignError(
                        f"base file {path.name} has a GSM-19W row without its time, nT and sq"
                    )
                timestamp = _gsm_timestamp(date, values[0], path)
                if previous is not None and timestamp < previous - MIDNIGHT_STEP:
                    timestamp += timedelta(days=1)
                try:
                    magnetic = float(values[1])
                except ValueError as exc:
                    raise MagneticCampaignError(
                        f"base file {path.name} has a malformed GSM-19W field row: {line}"
                    ) from exc
            except MagneticCampaignError as exc:
                rejected.append(
                    {
                        "source_line": line_number,
                        "raw_text": raw_line.rstrip("\r\n"),
                        "reason": str(exc),
                    }
                )
                continue
            previous = timestamp
            rows.append((timestamp, magnetic, values[2]))
    if not rows:
        unreadable = (
            f"; {len(rejected)} unreadable row(s), the first: {rejected[0]['reason']}"
            if rejected
            else ""
        )
        raise MagneticCampaignError(
            f"base file {path.name} contains no GSM-19W field rows{unreadable}"
        )
    if record_date is not None:
        if len(header_days) > 1:
            raise MagneticCampaignError(
                f"base_record_dates declares one day for {path.name}, whose headers name "
                + ", ".join(sorted(day.date().isoformat() for day in header_days))
            )
        header = ", ".join(day.date().isoformat() for day in header_days) or "none"
        date_basis = (
            f"declared day {record_date[0]} in place of the header day ({header}): "
            f"{record_date[1]}; instrument time interpreted as UTC (unverified clock assumption)"
        )
    frame = pd.DataFrame(rows, columns=["timestamp_utc", "mag_nt", "base_quality_code"])
    frame["base_time_basis"] = date_basis
    frame["base_reconciliation"] = "single GSM-19W time series"
    frame["_base_format"] = "gsm19w"
    frame.attrs["rejected_records"] = rejected
    return frame


def fraction_microseconds(fraction: str) -> int:
    """The microseconds of a time's decimal fraction of a second, read digit for digit.

    Read through a binary float, a tick just below its decimal value loses one microsecond
    (0.0157 s reads 15,699 us). Digits past the sixth, below a microsecond, are dropped, as a
    ``datetime`` holds none. ``fraction`` holds digits only, or nothing.
    """

    return int((fraction or "0")[:6].ljust(6, "0"))


def _gsm_timestamp(date: datetime, token: str, path: Path) -> datetime:
    whole, _, fraction = token.strip().partition(".")
    # Some GSM-19T exports retain a redundant leading zero when the hour reaches 10.
    if len(whole) == 7 and whole.startswith("0"):
        whole = whole[1:]
    whole = whole.zfill(6)
    if len(whole) != 6 or not whole.isdigit() or (fraction and not fraction.isdigit()):
        raise MagneticCampaignError(f"base file {path.name} has an invalid GSM-19W time: {token}")
    hour, minute, second = (int(whole[:2]), int(whole[2:4]), int(whole[4:]))
    microsecond = fraction_microseconds(fraction)
    try:
        return date.replace(hour=hour, minute=minute, second=second, microsecond=microsecond)
    except ValueError as exc:
        raise MagneticCampaignError(
            f"base file {path.name} has an invalid GSM-19W time: {token}"
        ) from exc
