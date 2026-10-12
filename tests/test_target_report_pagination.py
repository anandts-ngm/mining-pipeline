"""Shared PDF pagination preserves text, identifiers and image resources."""

import pytest
from pypdf import PdfReader

from mining_pipeline.products import scientific_report as target_report


def _pages(path):
    reader = PdfReader(path)
    result = []
    for page in reader.pages:
        positions = []

        def collect(text, _cm, tm, _font, size, positions=positions):
            if text.strip():
                positions.append((text.strip(), tm[4], tm[5], size))

        text = page.extract_text(visitor_text=collect)
        result.append((text, positions))
    return result


def test_long_intro_continues_without_repeating_it_or_losing_glyphs(tmp_path):
    from mining_pipeline.products import pdf_map

    paragraph = "W" * 5000
    flow = target_report.PageFlow(
        lambda number: [pdf_map.pdf_text(48, 560, f"Page {number}", 10)],
        1,
        "Intro flow",
        columns=(("Identifier", 48), ("Value", 160)),
        intro=paragraph,
    )
    flow.row(("FINAL-ROW", "VALUE"))
    path = tmp_path / "intro.pdf"
    pdf_map.write_pdf_document(path, flow.pages(), page_width=842, page_height=595)
    pages = _pages(path)
    assert len(pages) > 1
    runs = [item for _, positions in pages for item in positions if set(item[0]) == {"W"}]
    assert sum(len(text) for text, *_ in runs) == len(paragraph)
    assert all(x + len(text) * 0.944 * size <= 804.01 for text, x, _, size in runs)
    assert sum("FINAL-ROW" in text for text, _ in pages) == 1
    assert all(70 <= y <= 515 for _, _, y, _ in runs)
    assert all("Identifier" not in text for text, _ in pages[:-1])
    assert pages[-1][0].index("Identifier") < pages[-1][0].index("FINAL-ROW")
    assert all(70 <= y <= 515 for text, _, y, _ in pages[-1][1] if text == "Identifier")


@pytest.mark.parametrize(
    "top,bottom,characters,leading,gap,size",
    [(500, 50, 118, 15, 9, 11), (495, 45, 112, 16, 8, 11), (517, 48, 122, 13, 7, 9)],
)
def test_character_reports_preserve_blank_spacing_and_floor_baselines(
    tmp_path, top, bottom, characters, leading, gap, size
):
    from mining_pipeline.products import pdf_map

    flow = target_report.PageFlow(
        lambda number: [pdf_map.pdf_text(40, 552, f"Page {number}", 12)],
        7,
        "",
        start_y=top,
        bottom=bottom,
    )
    flow.text("", characters=characters, leading=leading, gap=gap)
    flow.text("AFTER-BLANK", characters=characters, leading=leading, gap=gap)
    flow.y = bottom
    flow.text("AT-FLOOR", characters=characters, leading=leading, gap=gap, size=size)
    flow.text("NEXT-PAGE", characters=characters, leading=leading, gap=gap, size=size)
    path = tmp_path / "baseline.pdf"
    pdf_map.write_pdf_document(path, flow.pages(), page_width=842, page_height=595)
    pages = _pages(path)
    assert len(pages) == 2
    assert "Page 7" in pages[0][0] and "Page 8" in pages[1][0]
    positions = {text: y for _, items in pages for text, _, y, _ in items}
    assert positions["AFTER-BLANK"] == top - gap
    assert positions["AT-FLOOR"] == bottom
    assert positions["NEXT-PAGE"] == top


@pytest.mark.parametrize("oversized", [False, True])
def test_character_report_keeps_only_paragraphs_that_fit_a_fresh_page(tmp_path, oversized):
    from mining_pipeline.products import pdf_map

    words = [f"Q{index:02}" for index in range(40 if oversized else 2)]
    flow = target_report.PageFlow(
        lambda number: [pdf_map.pdf_text(40, 552, f"Page {number}", 12)],
        1,
        "",
        y=61,
        start_y=517,
        bottom=48,
    )
    flow.text(" ".join(words), characters=3, leading=13, gap=7, keep=True)
    path = tmp_path / "paragraph.pdf"
    pdf_map.write_pdf_document(path, flow.pages(), page_width=842, page_height=595)
    pages = _pages(path)
    text = " ".join(page[0] for page in pages)
    assert all(text.count(word) == 1 for word in words)
    assert all(48 <= y <= 517 for _, items in pages for word, _, y, _ in items if word in words)
    if oversized:
        assert "Q00" in pages[0][0] and "Q01" in pages[0][0]
        assert len(pages) == 3
    else:
        assert all(word not in pages[0][0] for word in words)
        assert all(word in pages[1][0] for word in words)


@pytest.mark.parametrize("forced", [False, True])
def test_profile_image_resources_stay_on_their_page(tmp_path, forced):
    from pypdf.generic import DictionaryObject

    from mining_pipeline.products import pdf_map

    flow = target_report.PageFlow(
        lambda number: [pdf_map.pdf_text(48, 560, f"Page {number}", 10)], 1, ""
    )
    flow.text("Model profile: depth in metres, with unresolved grade.")
    flow.images = {"Profile": pdf_map.PdfImage(1, 1, b"\xff\x00\x00")}
    flow.content.append("q 10 0 0 10 40 40 cm /Profile Do Q")
    if forced:
        flow.new_page()
    else:
        flow.y = 70
    flow.text("The scenario count is not a probability.")
    path = tmp_path / "profile.pdf"
    pdf_map.write_pdf_document(path, flow.pages(), page_width=842, page_height=595)
    reader = PdfReader(path)
    assert len(reader.pages) == 2
    for index, page in enumerate(reader.pages):
        resources = page["/Resources"]
        assert isinstance(resources, DictionaryObject)
        objects = resources["/XObject"]
        assert isinstance(objects, DictionaryObject)
        assert set(objects) == ({"/Profile"} if index == 0 else set())
    assert "depth in metres" in reader.pages[0].extract_text()
    assert "not a probability" in reader.pages[1].extract_text()
