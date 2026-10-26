"""A field team's Bruker workbook: one result per sample, completed from its sheet of readings.

The Nergui Undur teams compile their Bruker exports into one workbook. A located sheet holds the
result chosen for each sample, with its surveyed position. A measurement sheet holds every
instrument reading with the calibration it was taken in (``Application`` and ``Method``) and its
non-detects written as ``< LOD``. The located sheet writes a non-detect as a blank cell, the same
blank it writes for an element the reading did not report, so only the measurement sheet can tell
the two apart. Each located result is matched to its reading by ``File #`` and, where both sheets
name it, by the export file (``Эх файл``), because a new export can restart the numbering.

A located result whose ``File #`` names several readings (Urtiin Gol's corrected "302-303 mean")
is the team's combination of them. It is kept as it stands: there is no single reading to
complete it from, so its blanks stay unreported.
"""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.core.geochemistry.pxrf_readers import (
    _SOURCE_ROW,
    PXRFError,
    VantaExport,
    _read_native_element_table,
    _source_frame,
)

__all__ = ["read_bruker_workbook"]

#: Measurement-sheet columns carried onto each located reading, and the field each becomes.
_MEASUREMENT_FIELDS: dict[str, str] = {"Application": "application", "Method": "method"}

_EXPORT_FILE = "Эх файл"


def read_bruker_workbook(
    path: str | Path,
    *,
    sheet: str,
    measurement_sheet: str,
    projected_epsg: int | None = None,
    native_unit: str | None = None,
    metadata_columns: dict[str, str] | None = None,
) -> VantaExport:
    """The located sheet's results, with calibration and non-detects from the measurement sheet.

    A located number must equal its reading's number, and a located blank may only stand for a
    blank or a ``<`` entry there; anything else means the two sheets do not describe the same
    reading, and the workbook is refused rather than joined wrongly.
    """

    import numpy as np
    import pandas as pd

    path = Path(path)
    export = _read_native_element_table(
        path,
        projected_epsg=projected_epsg,
        native_unit=native_unit,
        sheet_name=sheet,
        metadata_columns=metadata_columns,
        combined_rows=True,
    )
    try:
        measured = _source_frame(
            pd.read_excel(path, sheet_name=measurement_sheet), measurement_sheet
        )
    except Exception as exc:  # noqa: BLE001 - surfaced as the reader's domain error
        raise PXRFError(f"cannot read sheet {measurement_sheet!r} of {path.name}: {exc}") from exc
    if "File #" not in measured.columns:
        raise PXRFError(f"sheet {measurement_sheet!r} of {path.name} has no 'File #' column")
    numbers = pd.to_numeric(measured["File #"], errors="coerce").astype(float)
    measured = measured[numbers.notna()].assign(_file=numbers[numbers.notna()])
    readings = export.readings.copy()
    keyed = pd.DataFrame(
        {"_file": pd.to_numeric(readings["reading_number"], errors="coerce").astype(float)},
        index=readings.index,
    )
    keys = ["_file"]
    if _EXPORT_FILE in measured.columns and readings["export_file"].notna().any():
        keys.append(_EXPORT_FILE)
        keyed[_EXPORT_FILE] = readings["export_file"].astype("string").str.strip()
        measured[_EXPORT_FILE] = measured[_EXPORT_FILE].astype("string").str.strip()
    repeated = measured[measured.duplicated(keys, keep=False)]
    if len(repeated):
        raise PXRFError(
            f"sheet {measurement_sheet!r} of {path.name} names one reading more than once: "
            f"{repeated[keys].drop_duplicates().head(3).to_dict('records')}"
        )
    measured = measured.reset_index(drop=True).rename_axis("_row").reset_index()
    rows = keyed.merge(measured[[*keys, "_row"]], on=keys, how="left")["_row"].to_numpy()
    matched = ~np.isnan(rows.astype(float))
    row_of = dict(zip(readings["reading_key"], rows, strict=True))
    for column, field in _MEASUREMENT_FIELDS.items():
        if column not in measured.columns:
            continue
        values = pd.Series(pd.NA, index=readings.index, dtype="object")
        values[matched] = measured[column].to_numpy()[rows[matched].astype(int)]
        current = readings[field] if field in readings.columns else values
        readings[field] = current.where(current.notna(), values)

    results = export.results.copy()
    row = results["reading_key"].map(row_of).to_numpy(dtype=float)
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
        results.loc[index, "raw_value"] = text[censor].to_numpy()
        results.loc[index, "source_sheet"] = measurement_sheet
        results.loc[index, "source_record"] = source[_SOURCE_ROW].to_numpy()
    return VantaExport(source=path, readings=readings, results=results)
