"""Raw acquisition parsing, independent of normalized storage and processing."""

from __future__ import annotations

import re
from pathlib import Path


def _has_token(text: str, tokens) -> bool:
    lowered = text.casefold()
    return any(token in lowered for token in tokens)


def hole_number(text) -> int | None:
    """The hole number in ``C24``, ``C-46``, ``DH-3694-24`` or ``Цооног-24``: the last integer."""

    if text is None:
        return None
    matches = re.findall(r"\d+", str(text))
    return int(matches[-1]) if matches else None


def _sheet_named(workbook, tokens) -> str | None:
    for name in workbook.sheet_names:
        if _has_token(name, tokens):
            return name
    return None


def _header_row(frame, token: str) -> int:
    """Index of the row whose first cell carries ``token`` (the real header under a title)."""

    for index in range(min(len(frame), 8)):
        if _has_token(str(frame.iloc[index, 0]), (token,)):
            return index
    return 0


def _read_register(path: Path):
    """Holes, lithology intervals and samples from a converted borehole register workbook.

    The workbook is read by position within each sheet after locating the header row, because
    the headers are Mongolian/Russian and the layout (hole id first, then the columns in the
    passport order) is what the converter guarantees. Numeric columns are coerced; text stays.
    """

    import pandas as pd

    with pd.ExcelFile(path) as workbook:
        holes = pd.DataFrame()
        lithology = pd.DataFrame()
        samples = pd.DataFrame()
        hole_sheet = _sheet_named(workbook, ("цооног", "hole", "collar", "register"))
        if hole_sheet is not None:
            raw = pd.read_excel(workbook, sheet_name=hole_sheet, header=None)
            header = _header_row(raw, "№") if not _has_token(str(raw.iloc[0, 0]), ("№",)) else 0
            table = pd.read_excel(workbook, sheet_name=hole_sheet, header=header)
            table = table.dropna(subset=[table.columns[1]])
            names = [
                "sequence",
                "hole_id",
                "area",
                "occurrence",
                "profile",
                "picket",
                "depth_m",
                "depth_note",
                "analyses",
                "ocr_status",
                "coordinate_status",
                "source_file",
                "drive_url",
                "note",
            ]
            holes = _rename_by_position(table, names, sheet=hole_sheet, row_offset=header + 2)
            holes["depth_m"] = pd.to_numeric(holes["depth_m"], errors="coerce")
            holes["hole_number"] = holes["hole_id"].map(hole_number)
        lith_sheet = _sheet_named(workbook, ("литологи", "litholog", "geology"))
        if lith_sheet is not None:
            raw = pd.read_excel(workbook, sheet_name=lith_sheet, header=None)
            header = _header_row(raw, "цооног")
            table = pd.read_excel(workbook, sheet_name=lith_sheet, header=header)
            table = table.dropna(subset=[table.columns[0]])
            lithology = _rename_by_position(
                table,
                [
                    "hole_id",
                    "sequence",
                    "from_m",
                    "to_m",
                    "thickness_m",
                    "description",
                    "qa_note",
                    "checked",
                ],
                sheet=lith_sheet,
                row_offset=header + 2,
            )
            for column in ("from_m", "to_m", "thickness_m"):
                lithology[column] = pd.to_numeric(lithology[column], errors="coerce")
            lithology["hole_number"] = lithology["hole_id"].map(hole_number)
        sample_sheet = _sheet_named(workbook, ("сорьц", "sample", "assay"))
        if sample_sheet is not None:
            raw = pd.read_excel(workbook, sheet_name=sample_sheet, header=None)
            header = _header_row(raw, "цооног")
            table = pd.read_excel(
                workbook, sheet_name=sample_sheet, header=None, skiprows=header + 2
            )
            table = table.dropna(subset=[table.columns[0]])
            samples = _rename_by_position(
                table,
                [
                    "hole_id",
                    "sample_id",
                    "from_m",
                    "to_m",
                    "length_m",
                    "cu_pct",
                    "mo_pct",
                    "pb_pct",
                    "zn_pct",
                    "w_pct",
                    "au_gpt",
                    "ag_gpt",
                    "mo_chem_pct",
                    "cu_chem_pct",
                    "method",
                    "ocr_raw",
                    "column_order",
                    "qa_note",
                    "checked",
                ],
                sheet=sample_sheet,
                row_offset=header + 3,
            )
            for column in samples.columns:
                if column.endswith(("_m", "_pct", "_gpt")):
                    samples[column] = pd.to_numeric(samples[column], errors="coerce")
            samples["hole_number"] = samples["hole_id"].map(hole_number)
        return holes, lithology, samples


def _rename_by_position(table, names, *, sheet=None, row_offset=0):
    import pandas as pd

    table = table.iloc[:, : len(names)].copy()
    table.columns = names[: table.shape[1]]
    for name in names[table.shape[1] :]:
        table[name] = pd.NA
    if sheet is not None:
        table["source_sheet"] = sheet
        table["source_row"] = table.index.to_numpy() + row_offset
    return table.reset_index(drop=True)
