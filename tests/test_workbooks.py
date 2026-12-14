"""Every workbook the pipeline writes keeps every table whole (``products.workbooks``): two
sheet names alike in their first 31 characters stay two sheets, a name Excel refuses is made one
it takes, a table longer than a sheet holds continues on the sheets after it, and every sheet's
Excel table has a name Excel takes; a name and a table Excel already takes are written as they
were. A phase's QA/QC log is one of them."""

from __future__ import annotations

import openpyxl
import pandas as pd

from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.products import workbooks


def _tables(book) -> dict[str, list[str]]:
    return {sheet.title: sorted(sheet.tables) for sheet in book.worksheets}


def test_names_alike_in_their_first_31_characters_stay_two_sheets(tmp_path):
    long = "DTDH2601-EXTENSION-NORTH-WEST-FAR along hole"
    other = "DTDH2601-EXTENSION-NORTH-WEST-FAR intervals"
    assert long[:31] == other[:31]
    tables = {
        "Summary": pd.DataFrame({"hole": ["a"]}),
        long: pd.DataFrame({"from_m": [0.0, 2.5]}),
        other: pd.DataFrame({"from_m": [1.0]}),
        "summary": pd.DataFrame({"hole": ["b"]}),
        "A/B: [x]?": pd.DataFrame({"value": [1]}),
    }
    path = workbooks.write_workbook(tmp_path / "book.xlsx", tables)
    book = openpyxl.load_workbook(path)
    assert book.sheetnames == [
        "Summary",
        long[:31],
        other[:27] + " (2)",
        "summary (2)",
        "A-B- -x--",
    ]
    assert all(len(name) <= workbooks.EXCEL_SHEET_NAME_CHARACTERS for name in book.sheetnames)
    # Each sheet holds its own table, and its Excel table a name Excel takes.
    assert [row[0] for row in book[other[:27] + " (2)"].iter_rows(values_only=True)] == [
        "from_m",
        1.0,
    ]
    names = [name for found in _tables(book).values() for name in found]
    assert len(set(map(str.casefold, names))) == len(names) == 5
    assert all(name.replace("_", "").replace(".", "").isalnum() for name in names)


def test_names_and_tables_excel_takes_are_written_as_they_were(tmp_path):
    tables = {
        "summary": pd.DataFrame({"metric": ["a"], "value": [1]}),
        "qa_results": pd.DataFrame({"check": ["b"], "passed": [True]}),
    }
    book = openpyxl.load_workbook(workbooks.write_workbook(tmp_path / "book.xlsx", tables))
    assert _tables(book) == {"summary": ["SummaryTable"], "qa_results": ["QaResultsTable"]}


def test_a_table_longer_than_a_sheet_holds_continues_on_the_sheets_after_it(tmp_path, monkeypatch):
    monkeypatch.setattr(workbooks, "EXCEL_SHEET_ROWS", 4)
    readings = pd.DataFrame({"reading": range(7), "cu_ppm": [10.0 * k for k in range(7)]})
    tables = {"readings": readings, "samples": pd.DataFrame({"sample": ["A", "B", "C"]})}
    book = openpyxl.load_workbook(workbooks.write_workbook(tmp_path / "book.xlsx", tables))
    assert book.sheetnames == [
        "readings (1 of 3)",
        "readings (2 of 3)",
        "readings (3 of 3)",
        "samples",
    ]
    rows = [
        row
        for name in book.sheetnames[:3]
        for row in list(book[name].iter_rows(values_only=True))[1:]
    ]
    assert rows == list(readings.itertuples(index=False, name=None))


def test_a_phase_s_qaqc_log_is_written_whole_as_every_workbook_is(tmp_path):
    report = QAQCReport(phase_id="02", phase_name="Test")
    report.add("Inputs read", "every file", decision=Decision.PASS, reviewer="pipeline")
    note = "n" * (workbooks.EXCEL_CELL_CHARACTERS + 10)
    report.add("Gaps", "none open", note=note)
    path = workbooks.write_qaqc_log(tmp_path / "phase" / "Phase02_QAQC_Log.xlsx", report)
    book = openpyxl.load_workbook(path)
    assert book.sheetnames == ["Phase 02 QAQC", workbooks.LONG_TEXT_SHEET]
    rows = list(book["Phase 02 QAQC"].iter_rows(values_only=True))
    assert rows[0] == ("QA/QC item", "Acceptance", "Decision", "Reviewer", "Date", "Note")
    assert rows[1][:4] == ("Inputs read", "every file", "Pass", "pipeline")
    assert rows[2][2] == "Pending" and workbooks.LONG_TEXT_SHEET in rows[2][5]
    spilled = list(book[workbooks.LONG_TEXT_SHEET].iter_rows(values_only=True))
    assert "".join(row[-1] for row in spilled[1:]) == note


def test_a_table_named_like_the_long_text_sheet_keeps_its_name_and_columns(tmp_path):
    """A table of the long-text sheet's name lost its columns to the spilled parts (REP-16)."""

    ordinary = pd.DataFrame({"metric": ["a", "b"], "value": [1.0, 2.0]})
    long_key = "k" * (workbooks.EXCEL_CELL_CHARACTERS + 5)
    text = "t" * (workbooks.EXCEL_CELL_CHARACTERS + 10)
    tables = {
        workbooks.LONG_TEXT_SHEET: ordinary,
        "summary": pd.DataFrame({"key": [long_key], "text": [text]}),
    }

    book = openpyxl.load_workbook(workbooks.write_workbook(tmp_path / "book.xlsx", tables))

    spill = f"{workbooks.LONG_TEXT_SHEET} (2)"
    assert book.sheetnames == [workbooks.LONG_TEXT_SHEET, "summary", spill]
    kept = list(book[workbooks.LONG_TEXT_SHEET].iter_rows(values_only=True))
    assert kept == [("metric", "value"), ("a", 1), ("b", 2)]
    summary = list(book["summary"].iter_rows(values_only=True))
    assert f"on sheet {spill}, under summary!B2" in summary[1][1]
    parts = list(book[spill].iter_rows(values_only=True))
    header = parts[0]
    rows = [dict(zip(header, row, strict=True)) for row in parts[1:]]
    assert "".join(row["text"] for row in rows if row["cell"] == "B2") == text
    assert "".join(row["text"] for row in rows if row["cell"] == "A2") == long_key
    key = next(row["row_key"] for row in rows if row["cell"] == "B2")
    assert key.startswith(f"[{len(long_key):,} characters, SHA-256 ")
    assert len(key) < 100
