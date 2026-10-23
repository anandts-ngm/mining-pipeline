"""The magnetic QA/QC workbook keeps every text whole, however long."""

from __future__ import annotations

import json

import geopandas as gpd
import openpyxl
import pandas as pd
from shapely.geometry import LineString

from mining_pipeline.core.magnetics.contracts import ProcessingState
from mining_pipeline.products import magnetics as products
from mining_pipeline.products import workbooks

LIMIT = workbooks.EXCEL_CELL_CHARACTERS


def _workbook(tmp_path, state):
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["MAG-L001"], "block_id": ["B01"]},
        geometry=[LineString([(0, 0), (100, 0)])],
        crs=32649,
    )
    crossovers = pd.DataFrame({"line_a": ["MAG-L001"], "line_b": ["MAG-T001"]})
    path = products.write_workbook(
        tmp_path, "Test", state, lines, crossovers, [], [{"source_file": "a.magdata"}]
    )
    return openpyxl.load_workbook(path)


def _rejoined(book, sheet, cell):
    rows = list(book[workbooks.LONG_TEXT_SHEET].iter_rows(values_only=True))
    header, body = rows[0], [dict(zip(rows[0], row, strict=True)) for row in rows[1:]]
    assert header[-1] == "text"
    parts = [row for row in body if row["sheet"] == sheet and row["cell"] == cell]
    assert [row["part"] for row in parts] == list(range(1, parts[0]["parts"] + 1))
    assert all(len(row["text"]) <= LIMIT for row in parts)
    return "".join(row["text"] for row in parts)


def test_a_text_longer_than_a_cell_is_kept_whole_on_the_long_text_sheet(tmp_path):
    sources = json.dumps(
        [{"source": f"C:\\flights\\{index:04d}.magdata", "rows": index} for index in range(9_000)]
    )
    assert len(sources) > 7 * LIMIT
    # The gap's second part begins with "=", which openpyxl would otherwise store as a formula,
    # and a character beyond the BMP counts as two of Excel's characters.
    gap = "\U0001f4cd" + "g" * (LIMIT - 2) + "=SUM(A1)" + "h" * 20
    state = ProcessingState()
    state.metrics.update({"normalized_sources": sources, "short": "kept in place"})
    state.gaps.extend([gap, "a short gap"])

    book = _workbook(tmp_path, state)

    summary = {row[0]: row[1] for row in book["summary"].iter_rows(min_row=2, values_only=True)}
    assert summary["short"] == "kept in place"
    note = summary["normalized_sources"]
    assert f"{len(sources):,} characters" in note and workbooks.LONG_TEXT_SHEET in note
    row = next(
        index
        for index, cells in enumerate(book["summary"].iter_rows(values_only=True), start=1)
        if cells[0] == "normalized_sources"
    )
    assert f"summary!B{row}" in note
    assert _rejoined(book, "summary", f"B{row}") == sources

    assert book["data_gaps"]["A3"].value == "a short gap"
    assert _rejoined(book, "data_gaps", "A2") == gap
    long_text = book[workbooks.LONG_TEXT_SHEET]
    second = [row for row in long_text.iter_rows(min_row=2) if row[0].value == "data_gaps"][1]
    assert second[-1].value.startswith("=SUM") and second[-1].data_type == "s"
    keys = {cells[0]: cells[2] for cells in long_text.iter_rows(min_row=2, values_only=True)}
    assert keys == {"summary": "normalized_sources", "data_gaps": None}


def test_a_workbook_without_long_text_has_no_long_text_sheet(tmp_path):
    state = ProcessingState()
    state.metrics["short"] = "x" * LIMIT
    book = _workbook(tmp_path, state)
    assert workbooks.LONG_TEXT_SHEET not in book.sheetnames
    assert book["summary"]["B4"].value == "x" * LIMIT
