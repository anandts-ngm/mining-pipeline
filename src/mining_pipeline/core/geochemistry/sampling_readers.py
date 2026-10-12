"""Raw acquisition parsing, independent of normalized storage and processing."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from mining_pipeline.core.geochemistry import sample_ids
from mining_pipeline.core.geochemistry.pxrf_readers import classify_reading, csv_source_records


class RockSamplingError(Exception):
    """The workbook is not a readable sampling record."""


_JOURNAL_COLUMNS: dict[str, str] = {
    "Master Sample ID": "sample_id_raw",
    "QA_QC": "qa_qc",
    "Date": "date",
    "Sampler": "sampler",
    "Easting": "easting",
    "Northing": "northing",
    "RL": "elevation",
    "Sample weight kg": "weight_kg",
    "Sample mode (chip/channel)": "mode",
    "Outcrop/trench ID": "outcrop_id",
    "Channel width cm": "channel_width_cm",
    "From m": "from_m",
    "To m": "to_m",
    "Length m": "length_m",
    "Lithology": "lithology",
    "Alteration": "alteration",
    "Mineralization": "mineralization",
    "Structural orientation": "structure",
    "Continuity note": "continuity",
    "Photo IDs": "photo_ids",
    "Dispatch batch": "batch",
    "Lab": "lab",
    "Requested analysis": "requested_analysis",
    "Checked by": "checked_by",
    "Validation status": "validation_status",
    "Remarks": "remarks",
}


_JOURNAL_SHEETS: tuple[tuple[str, str], ...] = (
    ("06_Цэглэн", "Rock chip"),
    ("07_Ховилон", "Channel"),
)


_JOURNAL_SHEET_ALIASES: tuple[tuple[str, str], ...] = (
    ("01_rock_chip", "Rock chip"),
    ("01_rock_channel", "Channel"),
)


_NUMERIC = (
    "easting",
    "northing",
    "elevation",
    "weight_kg",
    "channel_width_cm",
    "from_m",
    "to_m",
    "length_m",
)


_CSV_JOURNAL_COLUMNS: dict[str, str] = {
    "sample_id": "sample_id_raw",
    "easting": "easting",
    "northing": "northing",
    "utm_x": "easting",
    "utm_y": "northing",
    "height": "elevation",
    "rl": "elevation",
    "sample_type": "mode",
    "rock_type": "lithology",
    "lithology": "lithology",
    "alteration": "alteration",
    "mineralization": "mineralization",
    "length_m": "length_m",
    "description": "remarks",
    "program_id": "batch",
}


def _header_row(frame, marker: str, *, error: type[Exception] = RockSamplingError) -> int:
    for index in range(min(8, len(frame))):
        if any(str(value).strip().casefold() == marker.casefold() for value in frame.iloc[index]):
            return index
    raise error(f"no header row carries {marker!r} in the first eight rows")


def _identifier_text(value):
    return str(value) if str(value).strip() else None


def read_journal_sheet(
    workbook, sheet: str, aliases: Mapping[str, str], *, error: type[Exception] = RockSamplingError
):
    """One journal sheet: its recognised columns renamed, every identified row and its Excel row.

    Headers match trimmed and case-insensitively; the header row is the first of eight that
    carries ``Master Sample ID``. Identifiers are re-read as text because measurement
    missing-value handling would otherwise erase a literal sample name such as ``NA`` or ``NULL``.
    Returns the frame and, per tidy column, the header it was read from.
    """

    import pandas as pd

    raw = pd.read_excel(workbook, sheet_name=sheet, header=None)
    header = _header_row(raw, "Master Sample ID", error=error)
    frame = pd.read_excel(workbook, sheet_name=sheet, header=header)
    folded = {name.casefold(): target for name, target in aliases.items()}
    columns = {
        name: folded[str(name).strip().casefold()]
        for name in frame.columns
        if str(name).strip().casefold() in folded
    }
    identifiers = [name for name, target in columns.items() if target == "sample_id_raw"]
    lexical = pd.read_excel(
        workbook,
        sheet_name=sheet,
        header=header,
        usecols=identifiers,
        keep_default_na=False,
        dtype=str,
    )
    for name in lexical:
        frame[name] = lexical[name].map(_identifier_text)
    frame = frame[list(columns)].rename(columns=columns)
    frame["source_record"] = frame.index + header + 2
    return frame.dropna(subset=["sample_id_raw"]), {
        target: str(name) for name, target in columns.items()
    }


def read_csv_journal(path: Path, aliases: Mapping[str, str], *, error: type[Exception]):
    """A delivered CSV journal, parsed from one byte snapshot of the file.

    Returns the raw table; its recognised columns renamed, with each row's logical CSV record
    and the raw table's index; and the bytes that were parsed, so provenance can hash exactly
    what was read. Identifiers are kept as written, as in :func:`read_journal_sheet`.
    """

    from io import BytesIO

    import pandas as pd

    try:
        content = path.resolve().read_bytes()
        headers = pd.read_csv(BytesIO(content), nrows=0).columns
        identifiers = [
            name for name in headers if aliases.get(str(name).strip().casefold()) == "sample_id_raw"
        ]
        raw = pd.read_csv(
            BytesIO(content),
            low_memory=False,
            converters=dict.fromkeys(identifiers, _identifier_text),
        )
    except (OSError, UnicodeError, pd.errors.ParserError) as exc:
        raise error(f"{path.name} is not a readable CSV journal") from exc
    available = {str(column).strip().casefold(): column for column in raw.columns}
    columns = {
        available[source]: target for source, target in aliases.items() if source in available
    }
    journal = raw[list(columns)].rename(columns=columns)
    journal["source_record"] = csv_source_records(path, len(raw), content=content)
    return raw, journal, content


def _read_sampling_journal(path: str | Path):
    """Both journal sheets as one tidy register, one row per sample.

    Adds ``sample_id`` (normalised), ``control_kind`` from the shared classifier - the journal
    types its inline controls as ``Dub`` and by OREAS code - and ``source_sheet`` so a row can
    be traced to the page it was written on.
    """

    import pandas as pd

    path = Path(path)
    if path.suffix.casefold() == ".csv":
        raw, journal, _ = read_csv_journal(path, _CSV_JOURNAL_COLUMNS, error=RockSamplingError)
        missing = {"sample_id_raw", "easting", "northing"} - set(journal.columns)
        if missing:
            raise RockSamplingError(f"{path.name} lacks CSV journal columns {sorted(missing)}")
        journal = journal.dropna(subset=["sample_id_raw"]).copy()
        for column in _JOURNAL_COLUMNS.values():
            if column not in journal.columns:
                journal[column] = None
        available = {str(column).strip().casefold(): column for column in raw.columns}
        structure_columns = [
            available[name] for name in ("strike", "dip_direction", "dip") if name in available
        ]
        if structure_columns:
            journal["structure"] = raw.loc[journal.index, structure_columns].apply(
                lambda row: "; ".join(
                    f"{column}={value}"
                    for column, value in row.items()
                    if pd.notna(value) and str(value).strip()
                ),
                axis=1,
            )
        journal["source_sheet"] = "csv"
        for column in _NUMERIC:
            journal[column] = pd.to_numeric(journal[column], errors="coerce")
        journal["sample_id"] = journal["sample_id_raw"].map(
            lambda value: sample_ids.normalise(str(value))
        )
        journal["control_kind"] = journal["qa_qc"].map(lambda value: classify_reading(value).value)
        return journal.reset_index(drop=True)
    try:
        workbook = pd.ExcelFile(path)
    except (OSError, ValueError) as exc:
        raise RockSamplingError(f"{path.name} is not a readable workbook") from exc
    with workbook:
        available = set(workbook.sheet_names)
        selected = [item for item in _JOURNAL_SHEETS if item[0] in available]
        if not selected:
            selected = [item for item in _JOURNAL_SHEET_ALIASES if item[0] in available]
        if not selected:
            expected = ", ".join(
                repr(sheet) for sheet, _ in (*_JOURNAL_SHEETS, *_JOURNAL_SHEET_ALIASES)
            )
            raise RockSamplingError(f"{path.name} has none of the sampling sheets {expected}")

        frames = []
        for sheet, default_mode in selected:
            frame, _ = read_journal_sheet(workbook, sheet, _JOURNAL_COLUMNS)
            for column in _JOURNAL_COLUMNS.values():
                if column not in frame.columns:
                    frame[column] = None
            frame["mode"] = frame["mode"].fillna(default_mode)
            frame["source_sheet"] = sheet
            frames.append(frame)
    journal = pd.concat(frames, ignore_index=True)
    for column in _NUMERIC:
        journal[column] = pd.to_numeric(journal[column], errors="coerce")
    # Excel hands back a column of Timestamps under `object` dtype when any cell is blank or
    # text, and GDAL cannot type that - it fails writing the layer with "Cannot cast
    # DatetimeArray to dtype timedelta64". The reader owns the dtype, so it settles it here
    # rather than leaving every downstream writer to guess.
    if "date" in journal.columns:
        journal["date"] = pd.to_datetime(journal["date"], errors="coerce")
    journal["sample_id"] = journal["sample_id_raw"].map(lambda v: sample_ids.normalise(str(v)))
    journal["control_kind"] = journal["qa_qc"].map(lambda v: classify_reading(v).value)
    return journal
