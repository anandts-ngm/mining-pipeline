"""Spreadsheet workbooks opened through pandas, read alike in every format they are saved in.

A field team's sheet arrives as Excel (``.xlsx``, ``.xls``) or as OpenDocument (``.ods``, which
Google Sheets also exports), and a reader that finds its columns by header text must meet the
same text in either. :func:`open_workbook` opens any of them as a :class:`pandas.ExcelFile`.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

# pandas offers no public way to change how a format is read, so the OpenDocument reader is
# extended where pandas defines it; pandas-stubs do not describe that private module.
from pandas.io.excel._odfreader import ODFReader  # ty: ignore[unresolved-import]

__all__ = ["open_workbook"]


class _LinedODFReader(ODFReader):
    """pandas' OpenDocument reader with the line breaks inside a cell kept.

    OpenDocument writes each line of a cell as a paragraph of its own, or breaks a paragraph
    with a line-break element, and pandas joins the pieces with nothing between them. A
    bilingual header written 'Ээлж' over 'Shift' would then read 'ЭэлжShift' and match neither
    word, where the same cell saved as Excel reads 'Ээлж\\nShift'.
    """

    def _get_cell_string_value(self, cell) -> str:
        from odf.text import LineBreak, P

        if cell.qname == LineBreak().qname:
            return "\n"
        read = super()._get_cell_string_value
        paragraph = P().qname
        lines = [child for child in cell.childNodes if getattr(child, "qname", None) == paragraph]
        if len(lines) > 1:
            return "\n".join(read(line) for line in lines)
        return read(cell)


class _Workbook(pd.ExcelFile):
    # pandas picks the reader of each format from this table; only OpenDocument's differs.
    _engines = {**pd.ExcelFile._engines, "odf": _LinedODFReader}  # ty: ignore[unresolved-attribute]


def open_workbook(path: str | Path) -> pd.ExcelFile:
    """``path`` opened as a workbook for :func:`pandas.read_excel`, to be closed after use."""

    return _Workbook(path)
