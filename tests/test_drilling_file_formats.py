"""The core pXRF and drilling-sheet readers take every form the field teams save their files in.

A Vanta export arrives comma- or tab-separated, sometimes without its header row, and any sheet
may arrive as OpenDocument (``.ods``, Google Sheets' export) as well as Excel. Each fixture is a
small synthetic file in one of those forms beside a twin in the plain form, which must read the
same; a file that still cannot be read is refused with its reason, and the database lists it.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling import core_pxrf
from mining_pipeline.core.drilling.register_readers import read_interval_table, sample_depth
from mining_pipeline.core.geochemistry import pxrf_readers
from mining_pipeline.core.geochemistry.pxrf_readers import (
    VANTA_LAYOUTS,
    PXRFError,
    VantaLayout,
    VantaLayoutError,
    read_vanta_export,
)

THREE_BEAM = VANTA_LAYOUTS[0]


def _export(layout: VantaLayout, depths, *, seed=3, hole="H1") -> pd.DataFrame:
    """Readings in ``layout``'s columns, as the instrument writes them, one per depth."""

    rng = np.random.default_rng(seed)
    times = pd.date_range("2026-10-05 18:06:09", periods=len(depths), freq="150s")
    frame = pd.DataFrame(index=range(len(depths)), columns=layout.columns, dtype=object)
    frame["Instrument Serial Num"] = 801119
    frame["Reading #"] = np.arange(47, 47 + len(depths))
    frame["Date"] = [f"{time.month}/{time.day}/{time.year}" for time in times]
    frame["Time"] = [time.strftime("%H:%M:%S") for time in times]
    frame["Method Name"] = layout.method
    frame["User Factor Name"] = "OREAS"
    frame["Test Label"] = frame["Reading #"]
    frame["Collimation Status"] = "No"
    frame[" Units"] = "PPM"
    for element in layout.elements.split():
        values = np.round(rng.lognormal(np.log(200.0), 0.8, len(depths)))
        frame[f"{element} Concentration"] = values
        frame[f"{element} Error1s"] = np.round(values * 0.05 + 1.0)
        frame[f"{element} User Factor Slope"] = 1
        frame[f"{element} User Factor Offset"] = 0
    frame["Mo Concentration"] = frame["Mo Concentration"].astype(object)
    frame.loc[1, "Mo Concentration"] = "<LOD"
    frame["Sample ID"] = [f"NU26-{hole}-{depth:05.1f}" for depth in depths]
    frame["Project No."] = "NU26-DT"
    frame["Sample Type"] = "Core"
    frame["Operator"] = "MS"
    for beam in range(1, layout.beams + 1):
        frame[f"Real Time {beam}"] = 40
    return frame


def _same_readings(one, other) -> None:
    columns = ["sample_code", "measured_at", "instrument_serial", "reading_number", "method"]
    pd.testing.assert_frame_equal(
        one.readings[columns].astype(str).reset_index(drop=True),
        other.readings[columns].astype(str).reset_index(drop=True),
    )
    values = ["element", "concentration_ppm", "censored", "detection_limit_ppm", "raw_value"]
    pd.testing.assert_frame_equal(
        one.results[values].reset_index(drop=True), other.results[values].reset_index(drop=True)
    )


def test_a_tab_separated_vanta_export_reads_as_its_comma_separated_twin(tmp_path):
    frame = _export(THREE_BEAM, [0.0, 2.4, 3.4])
    commas, tabs = tmp_path / "commas.csv", tmp_path / "tabs.csv"
    frame.to_csv(commas, index=False)
    frame.to_csv(tabs, index=False, sep="\t")
    assert pxrf_readers.csv_dialect(tabs) == ("\t", 0)
    tabbed = read_vanta_export(tabs)
    _same_readings(tabbed, read_vanta_export(commas))
    assert tabbed.readings.source_record.tolist() == [2, 3, 4]
    assert len(tabbed.results.element.unique()) == len(THREE_BEAM.elements.split())


def test_a_vanta_export_without_its_header_row_reads_under_its_known_layout(tmp_path):
    frame = _export(THREE_BEAM, [0.0, 2.4, 3.4, 4.4])
    whole, bare = tmp_path / "whole.csv", tmp_path / "bare.csv"
    frame.to_csv(whole, index=False)
    frame.to_csv(bare, index=False, header=False)
    read = read_vanta_export(bare)
    _same_readings(read, read_vanta_export(whole))
    # No header row: the first record is the first reading.
    assert read.readings.source_record.tolist() == [1, 2, 3, 4]
    mo = read.results[read.results.element == "Mo"]
    assert mo.censored.tolist() == [False, True, False, False]
    # A trailing separator leaves a blank field on every row, which the layout allows.
    trailing = tmp_path / "trailing.csv"
    trailing.write_text(
        "".join(line + ",\n" for line in bare.read_text(encoding="utf-8").splitlines()),
        encoding="utf-8",
    )
    _same_readings(read_vanta_export(trailing), read)


def test_a_headerless_export_no_single_layout_holds_is_refused_with_its_reason(
    tmp_path, monkeypatch
):
    frame = _export(THREE_BEAM, [0.0, 2.4])
    narrow = tmp_path / "narrow.csv"
    frame.drop(columns="Real Time 3").to_csv(narrow, index=False, header=False)
    with pytest.raises(VantaLayoutError, match="fit no known Vanta export layout"):
        read_vanta_export(narrow)
    renamed = tmp_path / "renamed.csv"
    frame.assign(**{"Method Name": "Mining Plus"}).to_csv(renamed, index=False, header=False)
    with pytest.raises(VantaLayoutError, match="method Mining Plus"):
        read_vanta_export(renamed)
    # Two layouts of one method and width whose elements stand in another order leave which
    # column holds which element unknown.
    elements = THREE_BEAM.elements.split()
    swapped = VantaLayout(
        THREE_BEAM.method,
        " ".join([elements[1], elements[0], *elements[2:]]),
        3,
        "a second firmware's header",
    )
    monkeypatch.setattr(pxrf_readers, "VANTA_LAYOUTS", (THREE_BEAM, swapped))
    bare = tmp_path / "bare.csv"
    frame.to_csv(bare, index=False, header=False)
    with pytest.raises(VantaLayoutError, match="fit 2 known Vanta layouts"):
        read_vanta_export(bare)
    # Through the reader that tries every dialect, the layout is still the reason given.
    with pytest.raises(VantaLayoutError):
        pxrf_readers._read_pxrf(bare)


def test_a_file_the_readers_still_cannot_take_is_listed_with_its_reason(tmp_path):
    frame = _export(THREE_BEAM, [0.0, 2.4, 3.4])
    frame.to_csv(tmp_path / "bare.csv", index=False, header=False)
    frame.drop(columns="Real Time 3").to_csv(tmp_path / "narrow.csv", index=False, header=False)
    recent = {
        "hole_id": "H1",
        "pxrf_id_token": "H1",
        "pxrf_maximum_spacing_m": 1.0,
        "core_pxrf": ["bare.csv", "narrow.csv"],
    }
    notes: list[str] = []
    core = core_pxrf.read_core_pxrf(
        [recent],
        resolve=lambda value: tmp_path / value,
        notes=notes,
        sample_depth=sample_depth,
        scale=None,
    )
    assert core.readings.reading_id.nunique() == 3
    (skipped,) = core.summary()["files_not_read"]
    assert (skipped["hole_id"], skipped["file"]) == ("H1", "narrow.csv")
    assert "fit no known Vanta export layout" in skipped["reason"]
    assert any(note.startswith("H1 core pXRF narrow.csv: not read:") for note in notes)


def test_an_opendocument_vanta_export_reads_as_its_excel_twin(tmp_path):
    frame = _export(THREE_BEAM, [0.0, 2.4, 3.4])
    excel, opendocument = tmp_path / "export.xlsx", tmp_path / "export.ods"
    frame.to_excel(excel, index=False)
    frame.to_excel(opendocument, index=False)
    _same_readings(read_vanta_export(opendocument), read_vanta_export(excel))


def _write_ods(path, sheet: str, rows) -> None:
    """An OpenDocument sheet as Google Sheets saves one: each line of a cell a paragraph."""

    from odf.opendocument import OpenDocumentSpreadsheet
    from odf.table import Table, TableCell, TableRow
    from odf.text import P

    document = OpenDocumentSpreadsheet()
    table = Table(name=sheet)
    for values in rows:
        row = TableRow()
        for value in values:
            if value is None:
                cell = TableCell()
            elif isinstance(value, int | float):
                cell = TableCell(valuetype="float", value=value)
                cell.addElement(P(text=f"{value:g}"))
            else:
                cell = TableCell(valuetype="string")
                for line in str(value).split("\n"):
                    cell.addElement(P(text=line))
            row.addElement(cell)
        table.addElement(row)
    document.spreadsheet.addElement(table)
    document.save(str(path))


def test_a_bilingual_opendocument_shift_sheet_reads_as_its_excel_twin(tmp_path):
    from mining_pipeline.core.datasets.spreadsheets import open_workbook

    rows = [
        ["SHIFT DRILLING REPORT", None, None, None],
        ["Өрөм\nRig", "Цооног\nHole ID", "Эхэлсэн гүн (м)\nFrom", "Дууссан гүн (м)\nTo"],
        ["C-1800", "ZHDH-2612", 0, 74],
        ["C-1800", "DTDH-2603", 0, 11],
        ["C-1800", "ZHDH-2612", 74, 110.5],
    ]
    excel, opendocument = tmp_path / "shifts.xlsx", tmp_path / "shifts.ods"
    pd.DataFrame(rows).to_excel(excel, sheet_name="2", header=False, index=False)
    _write_ods(opendocument, "2", rows)
    with open_workbook(opendocument) as workbook:
        header = pd.read_excel(workbook, sheet_name="2", header=None).iloc[1].tolist()
    assert header[0] == "Өрөм\nRig"
    columns = {"rig": ["Rig"], "hole": ["Hole ID"], "from_m": ["From"], "to_m": ["To"]}
    read = {
        path.suffix: read_interval_table(path, "2", columns=columns, select={"hole": ["ZHDH-2612"]})
        for path in (excel, opendocument)
    }
    assert read[".ods"][["from_m", "to_m"]].to_numpy().tolist() == [[0.0, 74.0], [74.0, 110.5]]
    pd.testing.assert_frame_equal(read[".ods"], read[".xlsx"], check_dtype=False)


def test_a_declared_bruker_sheet_is_read_below_the_notes_it_opens_on(tmp_path):
    notes = [[f"note {index}", "text"] for index in range(15)]
    table = pd.DataFrame(
        {
            "File #": [501, 502],
            "Name": ["NU26-H1-1", "NU26-H1-2"],
            "Application": "GeoExploration",
            "Method": "Oxide3phase",
            "Cu": [0.02, 0.03],
            "Fe": [3.1, 2.9],
        }
    )
    path = tmp_path / "bruker.xlsx"
    with pd.ExcelWriter(path) as writer:
        pd.DataFrame(notes).to_excel(writer, sheet_name="Review", header=False, index=False)
        table.to_excel(writer, sheet_name="Review", index=False, startrow=len(notes) + 2)
    export = pxrf_readers._read_native_element_table(path, native_unit="%", sheet_name="Review")
    cu = export.results[export.results.element == "Cu"]
    assert cu.concentration_ppm.tolist() == pytest.approx([200.0, 300.0])
    # An undeclared sheet is still sought only near its top.
    with pytest.raises(PXRFError, match="no supported element table"):
        pxrf_readers._read_native_element_table(path, native_unit="%")
