"""A field team's Bruker workbook: one result per sample, completed from its sheet of readings.

The Nergui Undur teams compile their Bruker exports into one workbook. A located sheet holds the
result chosen for each sample, with its surveyed position. A measurement sheet holds every
instrument reading with the calibration it was taken in (``Application`` and ``Method``) and, in
some workbooks, its non-detects written as ``< LOD``. The located sheet writes a non-detect as a
blank cell, the same blank it writes for an element the reading did not report, so only the
measurement sheet can tell the two apart. Each located result is matched to its reading by
``File #`` and, where both sheets name it, by the export file (``Эх файл``), because a new export
can restart the numbering.

A located result whose ``File #`` names several readings (Urtiin Gol's corrected "302-303 mean")
is the team's combination of them. It takes their calibration where they share one, and its
cells are left as the team wrote them.

Every located result must find its reading, or each of the readings it names. One that cannot,
because its reading was recorded elsewhere, is accepted only where the caller declares it in
``unmatched_readings`` with the reason; otherwise the two sheets are taken not to describe the
same readings and the workbook is refused.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core.geochemistry.pxrf_readers import (
    _SOURCE_ROW,
    PXRFError,
    VantaExport,
    _read_native_element_table,
    _source_frame,
)

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    from collections.abc import Collection

__all__ = ["named_readings", "read_bruker_workbook"]

#: Measurement-sheet columns carried onto each located reading, and the field each becomes.
_MEASUREMENT_FIELDS: dict[str, str] = {"Application": "application", "Method": "method"}

_EXPORT_FILE = "Эх файл"


def named_readings(file_number: object) -> tuple[int, ...]:
    """The reading numbers a located ``File #`` names.

    A number names one reading. Text names the readings it lists, a hyphen joining the first and
    last of a run: "302-303 mean" names 302 and 303, "36, 288" names 36 and 288.
    """

    text = str(file_number).strip()
    try:
        value = float(text)
    except ValueError:
        numbers: list[int] = []
        for first, last in re.findall(r"(\d+)(?:\s*-\s*(\d+))?", text):
            start, stop = int(first), int(last or first)
            numbers.extend(range(start, stop + 1) if start <= stop else (start, stop))
        return tuple(numbers)
    return (int(value),) if value.is_integer() else ()


def read_bruker_workbook(
    path: str | Path,
    *,
    sheet: str,
    measurement_sheet: str,
    projected_epsg: int | None = None,
    native_unit: str | None = None,
    metadata_columns: dict[str, str] | None = None,
    blank_below_detection: Collection[str] = (),
    unmatched_readings: dict[str, str] | None = None,
) -> VantaExport:
    """The located sheet's results, with calibration and non-detects from the measurement sheet.

    A located number must equal its reading's number, and a located blank may only stand for a
    blank or a ``<`` entry there. A result with no reading must be declared, by sample, in
    ``unmatched_readings``; a declaration naming a sample that has its reading is refused too,
    and so is a pair of sheets with no reading in common. ``measurement_records`` names the
    measurement-sheet rows each result was matched to.
    """

    import numpy as np
    import pandas as pd

    path = Path(path)
    declared = dict(unmatched_readings or {})
    export = _read_native_element_table(
        path,
        projected_epsg=projected_epsg,
        native_unit=native_unit,
        sheet_name=sheet,
        metadata_columns=metadata_columns,
        combined_rows=True,
        blank_below_detection=blank_below_detection,
    )
    try:
        measured = _source_frame(
            pd.read_excel(path, sheet_name=measurement_sheet), measurement_sheet
        )
    except Exception as exc:  # noqa: BLE001 - surfaced as the reader's domain error
        raise PXRFError(f"cannot read sheet {measurement_sheet!r} of {path.name}: {exc}") from exc
    if "File #" not in measured.columns:
        raise PXRFError(f"sheet {measurement_sheet!r} of {path.name} has no 'File #' column")
    numbers = pd.to_numeric(measured["File #"], errors="coerce")
    measured = measured[numbers.notna()].reset_index(drop=True)
    readings = export.readings.copy()
    by_export = _EXPORT_FILE in measured.columns and readings["export_file"].notna().any()

    def export_of(value) -> str | None:
        return str(value).strip() if by_export and pd.notna(value) else None

    keys = [
        (int(number), export_of(name))
        for number, name in zip(
            numbers.dropna().astype(float),
            measured[_EXPORT_FILE] if by_export else [None] * len(measured),
            strict=True,
        )
    ]
    position = {key: index for index, key in enumerate(keys)}
    if len(position) != len(keys):
        repeated = sorted(
            {key for key in keys if keys.count(key) > 1},
            key=lambda key: (key[0], key[1] is not None, key[1] or ""),
        )[:3]
        raise PXRFError(
            f"sheet {measurement_sheet!r} of {path.name} names one reading more than once: "
            f"{repeated}"
        )

    rows: list[tuple[int, ...] | None] = []
    for number, name in zip(readings["reading_number"], readings["export_file"], strict=True):
        named = named_readings(number) if pd.notna(number) else ()
        found = tuple(position.get((reading, export_of(name))) for reading in named)
        complete = bool(found) and all(index is not None for index in found)
        rows.append(tuple(int(index) for index in found if index is not None) if complete else None)
    matched = np.array([row is not None for row in rows])
    samples = readings["sample_code"].astype("string")
    unmatched = sorted(str(sample) for sample in samples[~matched].fillna("<no sample id>"))
    undeclared = [sample for sample in unmatched if sample not in declared]
    if undeclared:
        raise PXRFError(
            f"{path.name}: {len(undeclared)} result(s) on sheet {sheet!r} have no reading on "
            f"sheet {measurement_sheet!r} ({undeclared[:5]}); declare each with its reason"
        )
    stale = sorted(set(declared) - set(unmatched))
    if stale:
        raise PXRFError(f"{path.name}: declared without a reading but matched or absent: {stale}")
    if not matched.any():
        raise PXRFError(
            f"{path.name}: no result on sheet {sheet!r} is on sheet {measurement_sheet!r}"
        )

    record_numbers = measured[_SOURCE_ROW].to_numpy()
    readings["measurement_records"] = [
        None if row is None else ";".join(str(record_numbers[index]) for index in row)
        for row in rows
    ]
    for column, field in _MEASUREMENT_FIELDS.items():
        if column not in measured.columns:
            continue
        cells = measured[column]
        shared = []
        for row in rows:
            values = cells.iloc[list(row)] if row is not None else pd.Series(dtype=object)
            text = values.dropna().astype(str).str.strip()
            shared.append(
                text.iloc[0] if len(text) == len(values) > 0 and text.nunique() == 1 else pd.NA
            )
        current = (
            readings[field] if field in readings.columns else pd.Series(pd.NA, index=readings.index)
        )
        readings[field] = current.where(current.notna(), pd.Series(shared, index=readings.index))

    # Cells are completed only where a result is one reading: a mean of several has no single
    # cell on the measurement sheet to compare with.
    single = {
        key: row[0]
        for key, row in zip(readings["reading_key"], rows, strict=True)
        if row and len(row) == 1
    }
    results = export.results.copy()
    row = results["reading_key"].map(single).to_numpy(dtype=float)
    elements = [element for element in results["element"].unique() if element in measured]
    for element in elements:
        here = (results["element"] == element).to_numpy() & ~np.isnan(row)
        if not here.any():
            continue
        cells = measured[element].to_numpy()[row[here].astype(int)]
        text = pd.Series(cells).map(lambda v: str(v).strip() if pd.notna(v) else "")
        below = text.str.startswith("<").to_numpy()
        number = pd.to_numeric(pd.Series(cells), errors="coerce").to_numpy(dtype=float)
        located = results.loc[here, "reported_value"].to_numpy(dtype=float)
        blank = results.loc[here, "raw_value"].isna().to_numpy()
        stated_below = results.loc[here, "reported_below_detection"].to_numpy(dtype=bool)
        conflict = np.isfinite(located) & ~np.isclose(located, number, rtol=1e-9, atol=1e-12)
        conflict |= (blank | stated_below) & np.isfinite(number)
        if conflict.any():
            at = int(np.argmax(conflict))
            first = results.loc[here].iloc[at]
            raise PXRFError(
                f"{path.name}: sheet {sheet!r} and sheet {measurement_sheet!r} disagree on "
                f"{element} of reading {first['reading_key']} "
                f"(located {first['raw_value']!r}, measured {text.iloc[at]!r})"
            )
        censor = blank & below & results.loc[here, "unit_to_ppm_scale"].notna().to_numpy()
        index = results.index[here][censor]
        source = measured.iloc[row[here][censor].astype(int)]
        results.loc[index, "censored"] = True
        results.loc[index, "missing"] = False
        results.loc[index, "reported_below_detection"] = True
        results.loc[index, "censoring_basis"] = "measurement_sheet"
        results.loc[index, "raw_value"] = text[censor].to_numpy()
        results.loc[index, "source_sheet"] = measurement_sheet
        results.loc[index, "source_record"] = source[_SOURCE_ROW].to_numpy()
    return VantaExport(source=path, readings=readings, results=results)
