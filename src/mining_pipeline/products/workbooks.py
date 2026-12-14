"""Excel workbooks: every table and every text kept whole however long, and one house style."""

from __future__ import annotations

import math
import re
from pathlib import Path

#: The most characters an Excel cell holds. openpyxl cuts a longer string to this length without
#: a word, so the workbook must never hand it one.
EXCEL_CELL_CHARACTERS = 32_767
#: The sheet holding, in parts, every text too long for its own cell; numbered, ``long_text
#: (2)``, when a table of the workbook already has the name.
LONG_TEXT_SHEET = "long_text"
#: The key of the long-text sheet's frame among its ``attrs``, by which it is styled.
_LONG_TEXT_MARK = "long_text_parts"
#: The most rows an Excel sheet holds, its header row among them.
EXCEL_SHEET_ROWS = 1_048_576
#: The most characters an Excel sheet's name holds, and the characters it may not hold.
EXCEL_SHEET_NAME_CHARACTERS = 31
_NOT_IN_SHEET_NAMES = re.compile(r"[\[\]:*?/\\]")


def _excel_length(text: str) -> int:
    """Excel counts UTF-16 code units, so a character beyond the BMP counts twice."""

    return len(text.encode("utf-16-le")) // 2


def _cell_parts(text: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    length = 0
    for character in text:
        width = 2 if ord(character) > 0xFFFF else 1
        if length + width > EXCEL_CELL_CHARACTERS:
            parts.append("".join(current))
            current, length = [], 0
        current.append(character)
        length += width
    parts.append("".join(current))
    return parts


def spill_long_text(tables):
    """Move every text too long for an Excel cell to the long-text sheet, whole and in order.

    The cell keeps a note of how long the text is and where it went. The long-text sheet gives
    each such text as consecutive rows (`part` 1 to `parts`) under the sheet and cell it came
    from, so joining one cell's parts in order gives back exactly the original text. One
    whole-area run wrote a 318,334-character list of normalized sources into a single summary
    cell, and every character past the limit was lost. The sheet takes a name no table has, so
    no table is displaced, and a row key too long for a cell is given by its length and SHA-256.
    """

    import pandas as pd
    from openpyxl.utils import get_column_letter

    long_text = _sheet_name(LONG_TEXT_SHEET, {str(name).casefold() for name in tables})
    rows = []
    spilled = {}
    for sheet_name, frame in tables.items():
        replaced = None
        for column_index, column in enumerate(frame.columns):
            values = frame[column]
            if values.dtype != object and not isinstance(values.dtype, pd.StringDtype):
                continue
            for row_index, value in enumerate(values):
                if not isinstance(value, str) or _excel_length(value) <= EXCEL_CELL_CHARACTERS:
                    continue
                if replaced is None:
                    replaced = frame.copy()
                cell = f"{get_column_letter(column_index + 1)}{row_index + 2}"
                parts = _cell_parts(value)
                # The row's first cell names it (the metric, the line), unless it is the text.
                key = frame.iloc[row_index, 0] if column_index else None
                rows.extend(
                    {
                        "sheet": sheet_name,
                        "cell": cell,
                        "row_key": None if key is None or pd.isna(key) else _row_key(key),
                        "column": str(column),
                        "characters": len(value),
                        "part": number,
                        "parts": len(parts),
                        "text": part,
                    }
                    for number, part in enumerate(parts, start=1)
                )
                replaced.iloc[row_index, column_index] = (
                    f"[{len(value):,} characters, more than one cell holds: the full text is in "
                    f"{len(parts)} parts on sheet {long_text}, under {sheet_name}!{cell}]"
                )
        spilled[sheet_name] = frame if replaced is None else replaced
    if rows:
        parts = pd.DataFrame(rows)
        parts.attrs[_LONG_TEXT_MARK] = True
        spilled[long_text] = parts
    return spilled


def _row_key(key) -> str:
    """A row's key as the long-text sheet gives it: itself, or, when longer than a cell holds
    (its own text then spilled under its cell), its length and SHA-256."""

    import hashlib

    text = str(key)
    if _excel_length(text) <= EXCEL_CELL_CHARACTERS:
        return text
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return f"[{len(text):,} characters, SHA-256 {digest}]"


def _sheet_name(wanted, taken: set[str], tail: str = "") -> str:
    """``wanted`` as a sheet name Excel takes, ending in ``tail``: the characters it may not hold
    replaced, cut to its length, and numbered, `` (2)``, where it would read as a name already
    ``taken`` (Excel ignores case), which it then joins."""

    base = _NOT_IN_SHEET_NAMES.sub("-", str(wanted)).strip("'") or "Sheet"
    count = 1
    while True:
        end = tail if count == 1 else f" ({count}){tail}"
        name = base[: EXCEL_SHEET_NAME_CHARACTERS - len(end)] + end
        if name.casefold() not in taken:
            taken.add(name.casefold())
            return name
        count += 1


def fit_sheets(tables):
    """``tables`` (sheet name -> DataFrame) as one workbook holds them, nothing left out: each
    name as Excel takes it (:func:`_sheet_name`), so two names alike in their first 31
    characters stay two sheets, and a table longer than a sheet holds continued on the sheets
    after it, each named for its place among them, `` (2 of 3)``. A name Excel already takes,
    and a table a sheet holds, are kept as they are."""

    rows = EXCEL_SHEET_ROWS - 1
    fitted, taken = {}, set()
    for wanted, frame in tables.items():
        sheets = max(1, math.ceil(len(frame) / rows))
        for k in range(sheets):
            tail = "" if sheets == 1 else f" ({k + 1} of {sheets})"
            part = frame if sheets == 1 else frame.iloc[k * rows : (k + 1) * rows]
            fitted[_sheet_name(wanted, taken, tail)] = part
    return fitted


def _table_name(sheet_name: str, taken: set[str]) -> str:
    """The name of the Excel table over ``sheet_name``, from its words, which Excel takes: only
    letters, digits, underscores and full stops, a letter or underscore first, and none
    ``taken`` (Excel ignores case), which it then joins."""

    base = "".join(part.title() for part in sheet_name.split("_")) + "Table"
    base = re.sub(r"[^A-Za-z0-9_.]", "", base)
    if not (base[:1].isalpha() or base[:1] == "_"):
        base = "_" + base
    name, count = base, 1
    while name.casefold() in taken:
        count += 1
        name = f"{base}{count}"
    taken.add(name.casefold())
    return name


#: Widths of the columns every workbook shares; a workbook adds its own.
_WIDTHS = {"metric": 46, "value": 70, "check": 46, "passed": 12, "text": 110}


def write_workbook(path: Path, tables, **style) -> Path:
    """Write ``tables`` (sheet name -> DataFrame) to ``path``, every table whole on the sheets it
    needs (:func:`fit_sheets`), long texts spilled whole, styled by :func:`style_workbook` with
    ``style``."""

    import pandas as pd

    tables = spill_long_text(fit_sheets(tables))
    with pd.ExcelWriter(path, engine="openpyxl") as workbook:
        for sheet_name, frame in tables.items():
            frame.to_excel(workbook, sheet_name=sheet_name, index=False)
        style_workbook(workbook, tables, **style)
    return path


#: The columns of a phase's QA/QC log, as its items give them (``QAQCItem.as_row``), and their
#: headings and widths.
QAQC_COLUMNS = {
    "item": ("QA/QC item", 42),
    "acceptance": ("Acceptance", 48),
    "decision": ("Decision", 12),
    "reviewer": ("Reviewer", 16),
    "date": ("Date", 12),
    "note": ("Note", 40),
}


def write_qaqc_log(path: Path, report) -> Path:
    """A phase's QA/QC log (``core.qaqc.QAQCReport``) as a workbook of one sheet, ``Phase <id>
    QAQC``: a row for each item, with its acceptance, decision, reviewer, date and note."""

    import pandas as pd

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame([item.as_row() for item in report.items], columns=list(QAQC_COLUMNS))
    frame.columns = [heading for heading, _ in QAQC_COLUMNS.values()]
    widths = dict(QAQC_COLUMNS.values())
    return write_workbook(path, {f"Phase {report.phase_id} QAQC": frame}, widths=widths)


def style_workbook(
    workbook,
    tables,
    *,
    widths: dict[str, int] | None = None,
    wrapped: frozenset[str] = frozenset(),
    row_heights: dict[str, int] | None = None,
    check_sheets: frozenset[str] = frozenset(),
):
    """Header, widths, number formats, an Excel table per sheet and pass/fail colours.

    ``widths`` sets named columns' widths (others fit their text, 12 to 24); ``wrapped``
    names the columns whose text wraps; ``row_heights`` gives a sheet's data rows a height;
    every sheet in ``check_sheets`` colours its second column green where TRUE and red where
    FALSE.
    """
    import pandas as pd
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo
    from pandas.api.types import is_float_dtype, is_integer_dtype

    header_fill = PatternFill("solid", fgColor="FF1F4E78")
    header_font = Font(bold=True, color="FFFFFFFF")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    header_border = Border(bottom=Side(style="thin", color="FF17365D"))
    passed_fill = PatternFill("solid", fgColor="FFC6EFCE")
    passed_font = Font(color="FF006100")
    open_fill = PatternFill("solid", fgColor="FFFFC7CE")
    open_font = Font(color="FF9C0006")
    preferred_widths = {**_WIDTHS, **(widths or {})}
    table_names: set[str] = set()
    for sheet_name, frame in tables.items():
        sheet = workbook.sheets[sheet_name]
        sheet.sheet_view.showGridLines = False
        sheet.freeze_panes = "A2"
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.orientation = "landscape"
        sheet.page_setup.fitToWidth = 1 if len(frame.columns) <= 8 else 2
        sheet.page_setup.fitToHeight = 0
        sheet.print_title_rows = "1:1"
        sheet.page_margins.left = 0.3
        sheet.page_margins.right = 0.3
        sheet.page_margins.top = 0.5
        sheet.page_margins.bottom = 0.5
        sheet.row_dimensions[1].height = 30
        for cell in sheet[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = header_alignment
            cell.border = header_border
        for column_index, column in enumerate(frame.columns):
            name = str(column)
            if name in preferred_widths:
                width = preferred_widths[name]
            else:
                values = (
                    frame[column].head(250).map(lambda value: "" if pd.isna(value) else str(value))
                )
                observed = max((len(value) for value in values.head(250)), default=0)
                width = min(max(len(name) + 2, observed + 2, 12), 24)
            excel_column = get_column_letter(column_index + 1)
            sheet.column_dimensions[excel_column].width = width
            wrap_text = name in wrapped or name == "text"
            for cell in sheet[excel_column][1:]:
                cell.alignment = Alignment(vertical="top", wrap_text=wrap_text)
                if is_integer_dtype(frame[column].dtype):
                    cell.number_format = "#,##0"
                elif is_float_dtype(frame[column].dtype):
                    cell.number_format = "#,##0.000"
        if len(frame) and len(frame.columns):
            table = Table(
                displayName=_table_name(sheet_name, table_names),
                ref=f"A1:{get_column_letter(len(frame.columns))}{len(frame) + 1}",
            )
            table.tableStyleInfo = TableStyleInfo(
                name="TableStyleMedium2",
                showFirstColumn=False,
                showLastColumn=False,
                showRowStripes=True,
                showColumnStripes=False,
            )
            sheet.add_table(table)
        if sheet_name in (row_heights or {}):
            for row_index in range(1, len(frame) + 1):
                sheet.row_dimensions[row_index + 1].height = (row_heights or {})[sheet_name]
        if frame.attrs.get(_LONG_TEXT_MARK):
            # A part can begin anywhere in its text, "=" included, and openpyxl stores a string
            # starting with "=" as a formula.
            text_column = get_column_letter(list(frame.columns).index("text") + 1)
            for cell in sheet[text_column][1:]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
        if sheet_name in check_sheets and len(frame):
            sheet.conditional_formatting.add(
                f"B2:B{len(frame) + 1}",
                CellIsRule(operator="equal", formula=["TRUE"], fill=passed_fill, font=passed_font),
            )
            sheet.conditional_formatting.add(
                f"B2:B{len(frame) + 1}",
                CellIsRule(operator="equal", formula=["FALSE"], fill=open_fill, font=open_font),
            )
