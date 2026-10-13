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
            # Some converted rows lost their thickness cell, so the rock description sits in the
            # thickness column and every later column is one to the left. A thickness that is
            # text, not a number, marks such a row; it is realigned and the shift recorded.
            thickness = pd.to_numeric(lithology["thickness_m"], errors="coerce")
            shifted = (
                thickness.isna()
                & lithology["thickness_m"].notna()
                & lithology["thickness_m"].map(lambda value: isinstance(value, str))
            )
            lithology["source_column_shift"] = shifted
            if shifted.any():
                lithology.loc[shifted, ["description", "qa_note", "checked"]] = lithology.loc[
                    shifted, ["thickness_m", "description", "qa_note"]
                ].to_numpy()
                lithology.loc[shifted, "thickness_m"] = pd.NA
            for column in ("from_m", "to_m", "thickness_m"):
                lithology[column] = pd.to_numeric(lithology[column], errors="coerce")
            derived = lithology["to_m"] - lithology["from_m"]
            lithology["thickness_m"] = lithology["thickness_m"].where(
                lithology["thickness_m"].notna(), derived
            )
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


def read_collar_sheet(path: Path, sheet: str):
    """Collars from a field collar workbook: hole, E, N, Z, azimuth, dip and depths.

    Columns are found by their header text, not position, because the field sheets carry the
    same fields in different orders. No coordinate reference is assumed here; the caller
    declares it, since the workbook states none.
    """

    import pandas as pd

    raw = pd.read_excel(path, sheet_name=sheet, header=None)
    header = next(
        (
            index
            for index in range(min(len(raw), 10))
            if any(str(value).strip().casefold() == "hole id" for value in raw.iloc[index])
        ),
        None,
    )
    if header is None:
        raise ValueError(f"{path.name}:{sheet} has no 'Hole Id' header row")
    table = pd.read_excel(path, sheet_name=sheet, header=header)
    lookup = {str(column).strip().casefold(): column for column in table.columns}

    def column(*names):
        # An exact header wins over a prefix, so "N" is never taken from "No".
        for name in names:
            if name in lookup:
                return lookup[name]
        for name in names:
            for key, original in lookup.items():
                if len(name) > 1 and key.startswith(name):
                    return original
        return None

    wanted = {
        "hole_id": column("hole id"),
        "easting": column("e"),
        "northing": column("n"),
        "elevation_m": column("z"),
        "azimuth_deg": column("azimuth"),
        "dip_deg": column("dip"),
        "planned_depth_m": column("plan depth"),
        "drilled_depth_m": column("drilled depth"),
        "started": column("started"),
    }
    missing = [name for name in ("hole_id", "easting", "northing") if wanted[name] is None]
    if missing:
        raise ValueError(f"{path.name}:{sheet} lacks collar columns {missing}")
    frame = pd.DataFrame(
        {name: table[source] if source is not None else pd.NA for name, source in wanted.items()}
    )
    frame = frame[frame["hole_id"].notna() & frame["hole_id"].astype(str).str.strip().ne("")]
    for name in ("easting", "northing", "elevation_m", "azimuth_deg", "dip_deg"):
        frame[name] = pd.to_numeric(frame[name], errors="coerce")
    for name in ("planned_depth_m", "drilled_depth_m"):
        frame[name] = pd.to_numeric(frame[name], errors="coerce")
    frame["hole_id"] = frame["hole_id"].astype(str).str.strip()
    frame["source_sheet"] = sheet
    return frame[frame[["easting", "northing"]].notna().all(axis=1)].reset_index(drop=True)


def read_depth_log(path: Path, sheet: str):
    """A depth-interval log sheet: the first row naming ``From`` and ``To`` is the header.

    Logs prepend titles, keys and notes above the table, so the header is located rather than
    assumed. Rows without both depths are dropped; text columns are kept as they are.
    """

    import pandas as pd

    raw = pd.read_excel(path, sheet_name=sheet, header=None)

    def is_header(row) -> bool:
        cells = [str(value).strip().casefold() for value in row]
        return any(c.startswith("from") for c in cells) and any(c.startswith("to") for c in cells)

    header = next((i for i in range(min(len(raw), 30)) if is_header(raw.iloc[i])), None)
    if header is None:
        raise ValueError(f"{path.name}:{sheet} has no From/To header row")
    table = pd.read_excel(path, sheet_name=sheet, header=header)
    renamed = {}
    for original in table.columns:
        key = " ".join(str(original).split()).casefold()
        if key.startswith("from") and "from_m" not in renamed.values():
            renamed[original] = "from_m"
        elif key.startswith("to") and "to_m" not in renamed.values():
            renamed[original] = "to_m"
    table = table.rename(columns=renamed)
    table["from_m"] = pd.to_numeric(table["from_m"], errors="coerce")
    table["to_m"] = pd.to_numeric(table["to_m"], errors="coerce")
    table = table[
        table["from_m"].notna() & table["to_m"].notna() & (table["to_m"] > table["from_m"])
    ]
    table["source_sheet"] = sheet
    table["source_row"] = table.index.to_numpy() + header + 2
    return table.reset_index(drop=True)


def sample_depth(sample_id) -> float | None:
    """Downhole depth written at the end of a core sample ID, e.g. ``NU26-ZHDH2601-295.5``.

    Core pXRF exports carry depth only inside the ID. The last number after the final hyphen is
    the depth; an ID without one gives ``None`` rather than a guessed depth.
    """

    if sample_id is None:
        return None
    match = re.search(r"-(\d+(?:\.\d+)?)\s*$", str(sample_id).strip())
    return float(match.group(1)) if match else None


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
