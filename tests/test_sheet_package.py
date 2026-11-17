"""Sheets drawn once, each a PNG and a page of one PDF; a linked copy is never written through."""

from __future__ import annotations

import os

import numpy as np
import pytest
from pypdf import PdfReader

from mining_pipeline.products import map_sheets, sheet_package
from mining_pipeline.products.sheet_package import Sheet


def _sheet(label: str):
    def draw():
        figure = map_sheets.new_sheet()
        figure.text(0.5, 0.5, label)
        return figure

    return draw


def test_each_sheet_is_a_numbered_png_and_a_page_with_its_footer(tmp_path):
    drawn: list[str] = []

    def describe(sheet):
        drawn.append(sheet.name)
        return {"order": len(drawn)}

    pages = sheet_package.write_sheets(
        [Sheet("Summary", _sheet("a")), Sheet("Plan", _sheet("b"))],
        tmp_path,
        tmp_path / "Area_Package.pdf",
        file_name=sheet_package.numbered("Area"),
        title="Area: test",
        footer=lambda file: f"footer of {file}",
        describe=describe,
    )
    assert pages == [
        {"page": 1, "sheet": "Summary", "file": "Area_01_Summary.png", "order": 1},
        {"page": 2, "sheet": "Plan", "file": "Area_02_Plan.png", "order": 2},
    ]
    assert all((tmp_path / page["file"]).is_file() for page in pages)
    reader = PdfReader(tmp_path / "Area_Package.pdf")
    assert len(reader.pages) == 2
    assert "footer of Area_02_Plan.png" in reader.pages[1].extract_text()
    assert reader.metadata is not None and reader.metadata.title == "Area: test"


def test_a_document_redraws_its_sheets_in_its_own_order(tmp_path):
    path = tmp_path / "Area_Detail.pdf"
    sheet_package.write_document(
        [Sheet("Plan", _sheet("b")), Sheet("Summary", _sheet("a"))],
        path,
        footer=lambda sheet: f"sheet {sheet.name}",
    )
    reader = PdfReader(path)
    assert [page.extract_text().split("sheet ")[-1].strip() for page in reader.pages] == [
        "Plan",
        "Summary",
    ]


def test_a_sheet_replaces_a_hard_linked_file_without_changing_the_other_copy(tmp_path):
    original = tmp_path / "other_run" / "Sheet.png"
    original.parent.mkdir()
    original.write_bytes(b"the other run's sheet")
    linked = tmp_path / "Sheet.png"
    os.link(original, linked)
    sheet_package.save_sheet(_sheet("new")(), linked)
    assert original.read_bytes() == b"the other run's sheet"
    assert linked.read_bytes().startswith(b"\x89PNG")


def test_a_failed_save_keeps_the_sheet_that_was_there(tmp_path):
    sheet = tmp_path / "Sheet.png"
    sheet.write_bytes(b"the earlier sheet")

    class Broken:
        def savefig(self, *args, **kwargs):
            raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        sheet_package.save_sheet(Broken(), sheet)
    assert sheet.read_bytes() == b"the earlier sheet"


def test_a_missing_value_reads_as_a_dash_on_every_sheet():
    from mining_pipeline.products import magnetics_package

    assert map_sheets.format_value(None) == "-"
    assert map_sheets.format_value(float("nan")) == "-"
    assert magnetics_package._number(float("nan"), 1) == "-"
    assert magnetics_package._number(12.34, 1) == "12.3"


def test_names_and_frames():
    assert sheet_package.safe_name("Urtiin Gol / K-15", "area") == "Urtiin_Gol_K-15"
    assert sheet_package.safe_name("  //  ", "area") == "area"
    assert sheet_package.padded((0, 100, 0, 50), 0.1) == pytest.approx((-10, 110, -10, 60))


@pytest.mark.parametrize("ground", [(0, 4000, 0, 500), (0, 300, 0, 2500), (10, 20, 30, 40)])
@pytest.mark.parametrize("portrait", [False, True])
def test_a_map_over_its_panels_frame_fills_the_panel_whatever_the_shape_of_its_ground(
    ground, portrait
):
    from tests.helpers.sheets import panels_of

    rect = (0.06, 0.1, 0.5, 0.7)
    figure = map_sheets.new_sheet(portrait=portrait)
    frame = sheet_package.to_panel(ground, rect, figure.get_size_inches())
    axes = figure.add_axes(rect)
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="C")
    (panel,) = panels_of(figure)
    assert not panel.shrunk
    # The ground drawn for stays whole and in the middle; only its short side grows.
    west, east, south, north = ground
    assert frame[0] <= west and frame[1] >= east and frame[2] <= south and frame[3] >= north
    assert (frame[0] + frame[1]) / 2 == pytest.approx((west + east) / 2)
    assert (frame[2] + frame[3]) / 2 == pytest.approx((south + north) / 2)
    assert (frame[1] - frame[0] == pytest.approx(east - west)) or (
        frame[3] - frame[2] == pytest.approx(north - south)
    )


def test_a_section_grows_along_its_line_or_down_never_back_or_up():
    long = sheet_package.to_aspect((0, 3000, 500, 800), 2.0, anchor="NW")
    assert long == pytest.approx((0, 3000, -700, 800))
    short = sheet_package.to_aspect((0, 300, 500, 800), 2.0, anchor="NW")
    assert short == pytest.approx((0, 600, 500, 800))
    with pytest.raises(ValueError, match="anchor"):
        sheet_package.to_aspect((0, 1, 0, 1), 1.0, anchor="SE")


def test_a_frames_hillshade_is_computed_once(monkeypatch, tmp_path):
    calls = []

    def shade(terrain, frame, epsg):
        calls.append(frame)
        return np.ones((2, 2))

    monkeypatch.setattr(map_sheets, "frame_hillshade", shade)
    frames = sheet_package.FrameShade(tmp_path / "dem.tif", 32649)
    assert frames((0.0, 1.0, 0.0, 1.0)) is frames((0.0, 1.0, 0.0, 1.0))
    assert len(calls) == 1
    assert sheet_package.FrameShade(None, 32649)((0.0, 1.0, 0.0, 1.0)) is None


def test_an_unrecorded_inversion_state_reads_as_a_dash():
    from mining_pipeline.products.inversion_figures import _stated

    assert _stated(None, ".0f") == "-"
    assert _stated(float("nan"), ",.0f") == "-"
    assert _stated(True, ".0f") == "-"
    assert _stated(12, ".0f") == "12"
    assert _stated(1234.5, ",.0f") == "1,234"
