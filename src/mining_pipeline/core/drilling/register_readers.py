"""Raw acquisition parsing, independent of normalized storage and processing."""

from __future__ import annotations

import re
from pathlib import Path

from mining_pipeline.core.datasets.values import grouped_float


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


#: The converted borehole-register layout: which sheet holds each table, the token that marks
#: its header row, and its columns in order. A register with another layout declares its own
#: (see :func:`_read_register`); this one is the converter's guaranteed passport order.
DEFAULT_REGISTER_LAYOUT = {
    "holes": {
        "sheet_tokens": ["цооног", "hole", "collar", "register"],
        "header_marker": "№",
        "names": [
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
        ],
    },
    "lithology": {
        "sheet_tokens": ["литологи", "litholog", "geology"],
        "header_marker": "цооног",
        "names": [
            "hole_id",
            "sequence",
            "from_m",
            "to_m",
            "thickness_m",
            "description",
            "qa_note",
            "checked",
        ],
    },
    "samples": {
        "sheet_tokens": ["сорьц", "sample", "assay"],
        "header_marker": "цооног",
        "names": [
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
    },
}


def _layout(columns, table: str) -> dict:
    declared = dict(DEFAULT_REGISTER_LAYOUT[table])
    declared.update((columns or {}).get(table, {}))
    return declared


def _columns_from_layout(table, layout, *, sheet: str, row_offset: int):
    """Canonical columns from a sheet: by declared header text where given, else by position."""

    import pandas as pd

    headers = layout.get("headers")
    if not headers:
        return _rename_by_position(table, list(layout["names"]), sheet=sheet, row_offset=row_offset)
    found = {}
    for name, candidates in headers.items():
        wanted = [str(candidate).casefold() for candidate in candidates]
        match = next(
            (
                column
                for column in table.columns
                if any(text in " ".join(str(column).split()).casefold() for text in wanted)
            ),
            None,
        )
        found[name] = table[match] if match is not None else pd.NA
    out = pd.DataFrame(found, index=table.index)
    out["source_sheet"] = sheet
    out["source_row"] = table.index.to_numpy() + row_offset
    return out.reset_index(drop=True)


def _read_register(path: Path, columns: dict | None = None):
    """Holes, lithology intervals and samples from a converted borehole register workbook.

    By default the workbook is read by position within each sheet after locating the header
    row, because the headers are Mongolian/Russian and the layout (hole id first, then the
    columns in the passport order) is what the converter guarantees. ``columns`` overrides that
    per table (``holes``, ``lithology``, ``samples``): its ``sheet_tokens``, its
    ``header_marker``, and either ``names`` in column order or ``headers`` mapping each canonical
    name to header texts. Numeric columns are coerced; text stays.
    """

    import pandas as pd

    from mining_pipeline.core.datasets.spreadsheets import open_workbook

    with open_workbook(path) as workbook:
        holes = pd.DataFrame()
        lithology = pd.DataFrame()
        samples = pd.DataFrame()
        layout = _layout(columns, "holes")
        hole_sheet = _sheet_named(workbook, layout["sheet_tokens"])
        if hole_sheet is not None:
            raw = pd.read_excel(workbook, sheet_name=hole_sheet, header=None)
            marker = layout["header_marker"]
            first = str(raw.iloc[0, 0])
            header = _header_row(raw, marker) if not _has_token(first, (marker,)) else 0
            table = pd.read_excel(workbook, sheet_name=hole_sheet, header=header)
            holes = _columns_from_layout(table, layout, sheet=hole_sheet, row_offset=header + 2)
            holes = holes[holes.hole_id.notna()].reset_index(drop=True)
            holes["depth_m"] = pd.to_numeric(holes["depth_m"], errors="coerce")
            holes["hole_number"] = holes["hole_id"].map(hole_number)
        layout = _layout(columns, "lithology")
        lith_sheet = _sheet_named(workbook, layout["sheet_tokens"])
        if lith_sheet is not None:
            raw = pd.read_excel(workbook, sheet_name=lith_sheet, header=None)
            header = _header_row(raw, layout["header_marker"])
            table = pd.read_excel(workbook, sheet_name=lith_sheet, header=header)
            lithology = _columns_from_layout(table, layout, sheet=lith_sheet, row_offset=header + 2)
            lithology = lithology[lithology.hole_id.notna()].reset_index(drop=True)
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
        layout = _layout(columns, "samples")
        sample_sheet = _sheet_named(workbook, layout["sheet_tokens"])
        if sample_sheet is not None:
            raw = pd.read_excel(workbook, sheet_name=sample_sheet, header=None)
            header = _header_row(raw, layout["header_marker"])
            if layout.get("headers"):
                table = pd.read_excel(workbook, sheet_name=sample_sheet, header=header)
                samples = _columns_from_layout(
                    table, layout, sheet=sample_sheet, row_offset=header + 2
                )
            else:
                # The converted register puts a units row under the header, so the values start
                # two rows below it and the columns are taken in their guaranteed order.
                table = pd.read_excel(
                    workbook, sheet_name=sample_sheet, header=None, skiprows=header + 2
                )
                samples = _columns_from_layout(
                    table, layout, sheet=sample_sheet, row_offset=header + 3
                )
            samples = samples[samples.hole_id.notna()].reset_index(drop=True)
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

    from mining_pipeline.core.datasets.spreadsheets import open_workbook

    with open_workbook(path) as workbook:
        raw = pd.read_excel(workbook, sheet_name=sheet, header=None)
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
        table = pd.read_excel(workbook, sheet_name=sheet, header=header)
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
        "finished": column("finished"),
    }
    missing = [name for name in ("hole_id", "easting", "northing") if wanted[name] is None]
    if missing:
        raise ValueError(f"{path.name}:{sheet} lacks collar columns {missing}")
    frame = pd.DataFrame(
        {name: table[source] if source is not None else pd.NA for name, source in wanted.items()}
    )
    frame = frame[frame["hole_id"].notna() & frame["hole_id"].astype(str).str.strip().ne("")]
    for name in (
        "easting",
        "northing",
        "elevation_m",
        "azimuth_deg",
        "dip_deg",
        "planned_depth_m",
        "drilled_depth_m",
    ):
        # A set-out typed by hand can be text with its digits grouped ("671 289.0").
        frame[name] = pd.to_numeric(frame[name].map(grouped_float), errors="coerce")
    frame["hole_id"] = frame["hole_id"].astype(str).str.strip()
    frame["source_sheet"] = sheet
    return frame[frame[["easting", "northing"]].notna().all(axis=1)].reset_index(drop=True)


def read_depth_log(path: Path, sheet: str):
    """A depth-interval log sheet: the first row naming ``From`` and ``To`` is the header.

    Logs prepend titles, keys and notes above the table, so the header is located rather than
    assumed. Rows without both depths are dropped; text columns are kept as they are.
    """

    import pandas as pd

    from mining_pipeline.core.datasets.spreadsheets import open_workbook

    def is_header(row) -> bool:
        cells = [str(value).strip().casefold() for value in row]
        return any(c.startswith("from") for c in cells) and any(c.startswith("to") for c in cells)

    with open_workbook(path) as workbook:
        raw = pd.read_excel(workbook, sheet_name=sheet, header=None)
        header = next((i for i in range(min(len(raw), 30)) if is_header(raw.iloc[i])), None)
        if header is None:
            raise ValueError(f"{path.name}:{sheet} has no From/To header row")
        table = pd.read_excel(workbook, sheet_name=sheet, header=header)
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
    # A logged interval cannot contain every other one. A row that does is the sheet's own check
    # that the intervals add up to the hole (the 2026 interval logs end with one); read as an
    # interval it would lay one description over the whole hole.
    whole = (table["from_m"] <= table["from_m"].min()) & (table["to_m"] >= table["to_m"].max())
    if whole.sum() < len(table):
        table = table[~whole]
    table["source_sheet"] = sheet
    table["source_row"] = table.index.to_numpy() + header + 2
    return table.reset_index(drop=True)


def _label(value) -> str:
    return (
        " ".join(str(value).split()).casefold() if value is not None and str(value) != "nan" else ""
    )


def _header_labels(raw, end: int, rows: int) -> list[tuple[str, set[str]]]:
    """Each column's header over ``rows`` rows ending at ``end``: the joined label, and every
    part a declared text may equal (each row's cell and each line of a bilingual cell).

    A cell merged across columns is read in its first column only, so a blank cell of every
    row but the last takes the label to its left, as the merge spans it.
    """

    import pandas as pd

    block = raw.iloc[end - rows + 1 : end + 1]
    labels = []
    for column in range(raw.shape[1]):
        parts, words = [], set()
        for offset in range(rows):
            row = block.iloc[offset]
            value = row.iloc[column]
            if offset < rows - 1 and pd.isna(value):
                left = row.iloc[:column].dropna()
                value = left.iloc[-1] if len(left) else None
            if value is None or pd.isna(value):
                continue
            text = str(value)
            parts.append(_label(text))
            words.add(_label(text))
            words.update(_label(line) for line in text.splitlines() if line.strip())
        labels.append((" ".join(part for part in parts if part), words))
    return labels


def _matched_columns(labels, columns: dict[str, list[str]]) -> dict[str, int] | None:
    """The column each canonical name takes: one whose whole header equals a declared text,
    else one with a part (a header row or a line of it) that does; ``None`` where any name
    finds none."""

    found = {}
    for name, texts in columns.items():
        wanted = [_label(text) for text in texts]
        index = next(
            (i for text in wanted for i, (whole, _) in enumerate(labels) if whole == text), None
        )
        if index is None:
            index = next(
                (i for text in wanted for i, (_, words) in enumerate(labels) if text in words),
                None,
            )
        if index is None:
            return None
        found[name] = index
    return found


def read_interval_table(
    path: Path,
    sheet: str,
    *,
    columns: dict[str, list[str]],
    header_rows: int = 1,
    select: dict[str, list[str]] | None = None,
    factors: dict[str, float] | None = None,
    keep_undated: bool = False,
):
    """A depth-interval table whose columns are named, by their header text, by the caller.

    ``columns`` maps each canonical name to the header texts that name it, ``from_m`` and
    ``to_m`` among them. Texts are compared with whitespace collapsed and case ignored, against
    a column's whole header or against one of its parts: a header written over
    ``header_rows`` rows (with merged cells), or a bilingual cell with one language per line
    ("Эхэлсэн гүн (м)" over "From"). The header is the first block of rows in which every
    declared name finds its column; titles and notes above it are skipped.

    ``select`` keeps only rows whose named columns take one of the listed values, so one hole
    can be read from a sheet that reports several. ``factors`` multiplies the named numeric
    columns, for a sheet whose column states another unit than its header. A row without both
    depths is dropped unless ``keep_undated`` (sample tickets of control samples have none),
    and so is a row whose interval contains every other one, the sheet's closing total.
    """

    import pandas as pd

    from mining_pipeline.core.datasets.spreadsheets import open_workbook

    if not {"from_m", "to_m"} <= set(columns):
        raise ValueError("an interval table declares its from_m and to_m columns")
    with open_workbook(path) as workbook:
        raw = pd.read_excel(workbook, sheet_name=sheet, header=None)
    header, found = None, None
    for end in range(header_rows - 1, min(len(raw), 40)):
        found = _matched_columns(_header_labels(raw, end, header_rows), columns)
        if found is not None:
            header = end
            break
    if header is None or found is None:
        raise ValueError(
            f"{Path(path).name}:{sheet} has no header naming {sorted(columns)} by the declared "
            "texts"
        )
    body = raw.iloc[header + 1 :]
    table = pd.DataFrame({name: body.iloc[:, index].to_numpy() for name, index in found.items()})
    table["source_sheet"] = sheet
    table["source_row"] = body.index.to_numpy() + 1
    for name, values in (select or {}).items():
        if name not in table:
            raise ValueError(f"{Path(path).name}:{sheet}: select names undeclared column {name}")
        wanted = {_label(value) for value in values}
        table = table[table[name].map(_label).isin(wanted)]
    table = table.assign(
        from_m=pd.to_numeric(table.from_m, errors="coerce"),
        to_m=pd.to_numeric(table.to_m, errors="coerce"),
    )
    for name, factor in (factors or {}).items():
        table[name] = pd.to_numeric(table[name], errors="coerce") * float(factor)
    dated = table.from_m.notna() & table.to_m.notna() & (table.to_m > table.from_m)
    declared = [name for name in columns if name not in ("from_m", "to_m")]
    filled = table[declared].notna().any(axis=1) if declared else dated
    table = table[dated | (keep_undated & filled & table.from_m.isna() & table.to_m.isna())]
    intervals = table[table.from_m.notna()]
    if len(intervals) > 1:
        # A sheet's closing total spans every other interval and its length is theirs added
        # up. A row that only spans the others (a casing string around a shorter one, a
        # whole-hole run) is data and is kept.
        whole = (intervals.from_m <= intervals.from_m.min()) & (
            intervals.to_m >= intervals.to_m.max()
        )
        others = intervals[~whole]
        added = float((others.to_m - others.from_m).sum())
        span = float(intervals.to_m.max() - intervals.from_m.min())
        if len(others) and abs(added - span) <= max(0.05, 0.01 * span):
            table = table.drop(index=intervals.index[whole])
    return table.reset_index(drop=True)


def sample_depth(sample_id) -> float | None:
    """Downhole depth written at the end of a core sample ID, e.g. ``NU26-ZHDH2601-295.5``.

    Core pXRF exports carry depth only inside the ID. The last number after the final hyphen is
    the depth; an ID without one gives ``None`` rather than a guessed depth. A repeat shot is
    written with its count after the depth (``NU26-DTDH2605-181.4-1``), so a short whole number
    following a decimal depth, or a depth written with its unit, is that count, not the depth.
    A depth may carry its unit in either case (``NU26-ZHDH2601-295m``, ``-302.5M``).
    """

    if sample_id is None:
        return None
    text = str(sample_id).strip()
    repeat = re.search(r"-(\d+\.\d+)\s*[mM]?-\d{1,2}\s*$", text) or re.search(
        r"-(\d+(?:\.\d+)?)\s*[mM]-\d{1,2}\s*$", text
    )
    if repeat:
        return float(repeat.group(1))
    match = re.search(r"-(\d+(?:\.\d+)?)\s*[mM]?\s*$", text)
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
