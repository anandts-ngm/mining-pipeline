"""Sheets drawn once, each a PNG and a page of one PDF; a linked copy is never written through."""

from __future__ import annotations

import os
from typing import Any

import numpy as np
import pandas as pd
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


def pdf_image_sizes(path) -> list[tuple[int, int]]:
    """The width and height in pixels of every image a PDF's pages draw, page by page."""

    sizes = []
    for page in PdfReader(path).pages:
        resources: Any = page["/Resources"]
        objects = resources.get("/XObject") or {}
        for item in objects.values():
            image = item.get_object()
            if image.get("/Subtype") == "/Image":
                sizes.append((int(image["/Width"]), int(image["/Height"])))
    return sizes


def _smooth_image_sheet():
    """A sheet made as the drill package makes its figures, at Matplotlib's default 100 dpi,
    with a smoothly drawn image filling a 4 by 2 inch panel: rasterised when the page is
    written, at whatever resolution the writer asks for."""

    from matplotlib.figure import Figure

    figure = Figure(figsize=map_sheets.SHEET_SIZE_IN, dpi=100)
    axes = figure.add_axes(
        (0.1, 0.1, 4 / map_sheets.SHEET_SIZE_IN[0], 2 / map_sheets.SHEET_SIZE_IN[1])
    )
    axes.set_axis_off()
    axes.imshow(np.random.default_rng(1).random((5, 9)), interpolation="bilinear", aspect="auto")
    return figure


def test_a_packages_pdf_pages_carry_its_png_resolution(tmp_path):
    """The drill package writes its PNGs at 300 dpi; its PDF pages carried their images at the
    figures' default 100 dpi until the writer passed its resolution on."""

    sheet_package.write_sheets(
        [Sheet("Plan", _smooth_image_sheet)], tmp_path, tmp_path / "Package.pdf",
        file_name=sheet_package.numbered("Drill"), dpi=300,
    )  # fmt: skip
    sheet_package.write_document(
        [Sheet("Plan", _smooth_image_sheet)], tmp_path / "Document.pdf", dpi=300
    )
    for pdf in ("Package.pdf", "Document.pdf"):
        ((width, height),) = pdf_image_sizes(tmp_path / pdf)
        assert width == pytest.approx(4 * 300, abs=2) and height == pytest.approx(2 * 300, abs=2)


def test_a_sheets_pdf_holds_its_grid_cell_for_cell_over_the_hillshade(tmp_path):
    """A 1,751 by 1,668 grid on a panel some 1,400 pixels wide lost a fifth of its rows and
    columns in the PDF as in the PNG; the PDF now holds every cell, and the hillshade beneath
    it is an image of its own that shows wherever the grid is clear."""

    import pypdfium2

    rows, columns = 1668, 1751
    grid = np.zeros((rows, columns, 4), dtype=np.uint8)
    grid[..., 0], grid[:, columns // 2 :, 3] = 200, 255
    frame = (0.0, float(columns), 0.0, float(rows))
    drawn = []

    def draw():
        figure = map_sheets.new_sheet()
        axes = figure.add_axes((0.05, 0.05, 0.6, 0.85))
        axes.set_xlim(frame[0], frame[1])
        axes.set_ylim(frame[2], frame[3])
        map_sheets.draw_relief(axes, map_sheets.Relief(np.full((10, 10), 0.5), frame), frame)
        map_sheets.draw_cells(axes, grid, frame, zorder=1)
        drawn.append(axes)
        return figure

    pdf = tmp_path / "Map.pdf"
    sheet_package.write_sheets(
        [Sheet("Map", draw)], tmp_path, pdf, file_name=sheet_package.numbered("Area")
    )
    assert (columns, rows) in pdf_image_sizes(pdf)
    # The hillshade is a picture, resampled bilinearly; the grid is data, drawn at its cells.
    assert [image.get_interpolation() for image in drawn[0].get_images()] == ["bilinear", "none"]
    page = pypdfium2.PdfDocument(str(pdf))[0].render(scale=1.0).to_pil().convert("RGB")
    box = drawn[0].get_position()

    def colour(fraction: float) -> tuple[int, ...]:
        x = (box.x0 + fraction * box.width) * page.width
        y = (1.0 - (box.y0 + 0.5 * box.height)) * page.height
        return tuple(page.getpixel((int(x), int(y))))

    assert colour(0.75) == pytest.approx((200, 0, 0), abs=3)
    grey = colour(0.25)
    assert grey[0] == grey[1] == grey[2] and 100 < grey[0] < 160


def test_a_panel_gives_a_cell_the_pixels_its_size_allows():
    """The zonation's relative kriging variance inset, 0.21 by 0.24 of the sheet, gave a 12.1 m
    cell 0.7 pixels over 8.5 km of ground; the full map beside it gives the same cell 1.7."""

    frame = (0.0, 8_500.0, 0.0, 6_000.0)
    assert map_sheets.cell_pixels((0.60, 0.40, 0.21, 0.24), frame, 12.1) == pytest.approx(
        0.70, abs=0.01
    )
    assert map_sheets.cell_pixels((0.05, 0.09, 0.50, 0.80), frame, 12.1) == pytest.approx(
        1.66, abs=0.01
    )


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
        def findobj(self, *args, **kwargs):
            return []

        def savefig(self, *args, **kwargs):
            raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        sheet_package.save_sheet(Broken(), sheet)
    assert sheet.read_bytes() == b"the earlier sheet"


def test_a_missing_value_reads_as_a_dash_on_every_sheet():
    from mining_pipeline.products import magnetics_package_notes

    assert map_sheets.format_value(None) == "-"
    assert map_sheets.format_value(float("nan")) == "-"
    assert magnetics_package_notes._number(float("nan"), 1) == "-"
    assert magnetics_package_notes._number(12.34, 1) == "12.3"


@pytest.mark.parametrize(
    "printed",
    [
        "BT1TR-DB03 (also drilled by nan)",
        "mean nan m",
        "ratio inf",
        "None",
        "costs {'per_m_usd': None}, costs basis",
        "attitude types ['vein', 'fault']",
        "run r1 (C:\\MINING_PIPELINE_WORK\\nudengiin_khar\\runs\\r1)",
        "D:/data/run",
        "\\\\server\\share\\run",
        "MINING_PIPELINE_WORK/nergui_undur/specs/x.json",
    ],
)
def test_a_sheet_printing_a_value_never_set_or_a_local_folder_is_refused(tmp_path, printed):
    figure = map_sheets.new_sheet()
    axes = figure.add_axes((0.1, 0.1, 0.5, 0.5))
    axes.set_title(printed)
    with pytest.raises(ValueError, match="sheet Plan.png prints"):
        sheet_package.save_sheet(figure, tmp_path / "Plan.png")
    assert not (tmp_path / "Plan.png").exists()
    with pytest.raises(ValueError, match="sheet Plan prints"):
        sheet_package.write_document([Sheet("Plan", _sheet(printed))], tmp_path / "Plan.pdf")


@pytest.mark.parametrize(
    "printed",
    [
        "None of the holes reaches the body",
        "Costs: none, as the specification declares no price",
        "Nanjing, Financial, finance",
        "EPSG:32649; 1:5,000; https://asterweb.jpl.nasa.gov/",
        "Line AJ-1-L1 (Altan Jim): 2.5-D model, 10:53",
        "Өндөр Үүл ө ү",
    ],
)
def test_words_that_only_look_like_them_are_drawn(tmp_path, printed):
    assert sheet_package.unreadable_text(_sheet(printed)()) == []


def test_a_table_cell_with_nothing_in_it_reads_as_no_words():
    from mining_pipeline.core.drilling.package_models import text

    frame = pd.DataFrame([{"hole": "BT1-01", "trench": "A"}, {"hole": None, "trench": "B"}])
    assert [text(row["hole"]) for row in frame.to_dict("records")] == ["BT1-01", ""]
    assert text(float("nan")) == text(pd.NA) == text(None) == ""
    assert text(" DH-3 ") == "DH-3" and text(12) == "12"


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


def test_a_frames_hillshade_is_computed_once(monkeypatch, tmp_path):
    calls = []

    def shade(terrain, frame, epsg):
        calls.append(frame)
        return map_sheets.Relief(np.ones((2, 2)), frame)

    monkeypatch.setattr(map_sheets, "terrain_relief", shade)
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


def test_a_map_page_has_one_title_format_one_arrow_and_keys_only_what_its_map_draws():
    """Every package's map page is titled the project, then the place and what it shows; it
    draws the one filled arrow named "grid north"; and its key lists the licence and the areas
    only where its map shows them (consistency audit of 7 December 2026, F12, F17 and F18)."""

    from shapely.geometry import box

    licence = box(0.0, 0.0, 10_000.0, 10_000.0)
    near, far = box(1_000.0, 1_000.0, 3_000.0, 3_000.0), box(50_000.0, 0.0, 52_000.0, 2_000.0)
    page = sheet_package.map_page(
        "Nudengiin Khar licence", "Reduced to the pole (nT)", (500.0, 4_000.0, 500.0, 4_000.0),
        epsg=32649, place="Altan Jim", boundary=[licence], areas=[("Near", near), ("Far", far)],
    )  # fmt: skip
    sheet_package.side_column(page)
    texts = [text.get_text() for text in page.figure.texts]
    assert texts[:2] == ["Nudengiin Khar licence", "Altan Jim: Reduced to the pole (nT)"]
    assert texts.count("grid north") == 1 and texts.count("N") == 1
    (legend,) = page.figure.legends
    # The frame lies inside the licence, whose line it never shows, and the far area is off it.
    assert [text.get_text() for text in legend.get_texts()] == [map_sheets.AREAS_KEY]
    assert [name for name, _ in page.areas] == ["Near"]

    edge = sheet_package.map_page(
        "Project", "Grid", (-500.0, 4_000.0, -500.0, 4_000.0), epsg=32649, boundary=[licence]
    )
    sheet_package.side_column(edge)
    (legend,) = edge.figure.legends
    assert [text.get_text() for text in legend.get_texts()] == [map_sheets.LICENCE_KEY]
    assert map_sheets.sheet_title("Grid") == "Grid"


def test_a_key_too_long_for_the_side_column_is_set_smaller_and_ends_above_the_notes_floor():
    from matplotlib.lines import Line2D

    from mining_pipeline.products import color_ramps

    def keyed(count: int):
        page = sheet_package.map_page(
            "Project", "Grid", (0.0, 1_000.0, 0.0, 1_000.0), epsg=32649
        )  # fmt: skip
        entries = [Line2D([], [], marker="o", ls="", label=f"Population {n}\nits laboratory")
                   for n in range(count)]  # fmt: skip
        scale = color_ramps.resolve_scale(
            color_ramps.quantity_style("concentration_ppm", unit="ppm"), np.geomspace(1, 100, 50)
        )
        sheet_package.side_column(page, colour_scale=scale, key=entries)
        (legend,) = page.figure.legends
        extent = legend.get_window_extent(page.figure.canvas.get_renderer())
        return legend, extent.transformed(page.figure.transFigure.inverted()).y0

    short, _ = keyed(2)
    assert short.get_texts()[0].get_fontsize() == sheet_package.KEY_SIZES[0]
    long, lowest = keyed(9)
    assert long.get_texts()[0].get_fontsize() < sheet_package.KEY_SIZES[0]
    assert lowest >= sheet_package.NOTES_BOTTOM
