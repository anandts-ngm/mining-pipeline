"""Required schedule rows and qualifications remain visible on continuation pages."""

from __future__ import annotations

import geopandas as gpd
import pytest
from pypdf import PdfReader
from shapely.geometry import Point

from mining_pipeline.products import target_report, targeting_report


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


def _schedule(path, heading):
    return [page for page in _pages(path) if heading in page[0]]


def _assert_rows(pages, identifiers):
    text = "\n".join(page[0] for page in pages)
    for identifier in identifiers:
        assert text.count(identifier) == 1, f"Schedule omitted or duplicated {identifier}"
        positions = [item for _, items in pages for item in items if identifier in item[0]]
        assert len(positions) == 1
        assert 70 <= positions[0][2] <= 515, f"{identifier} is outside the printable schedule"


def test_public_pick_schedule_preserves_all_25_rows(tmp_path):
    identifiers = [f"PICK-{i:03}" for i in range(25)]
    report = target_report.write_target_report(
        tmp_path / "picks.pdf",
        title="Literal picks",
        subtitle="No inversion implied",
        picks=[{"anomaly_id": item, "rank": i + 1} for i, item in enumerate(identifiers)],
    )
    _assert_rows(_schedule(report.path, "2-D map anomalies - picks"), identifiers)
    assert report.picks == 25
    assert report.pages == len(PdfReader(report.path).pages)


def test_public_zone_schedule_preserves_all_40_rows_inside_page(tmp_path):
    identifiers = [f"ZONE-{i:03}" for i in range(40)]
    report = target_report.write_target_report(
        tmp_path / "zones.pdf",
        title="Literal sections",
        subtitle="2.5-D",
        zones=[{"target_id": item, "line_id": "L1"} for item in identifiers],
    )
    _assert_rows(_schedule(report.path, "IP chargeable zones - 2.5-D sections"), identifiers)
    assert report.zones == 40
    assert len(_schedule(report.path, "IP chargeable zones - 2.5-D sections")) > 1


def test_public_sampling_schedule_preserves_all_35_sites_and_page_totals(tmp_path):
    identifiers = [f"SITE-{i:03}" for i in range(35)]
    source = tmp_path / "sites.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "rank": list(range(1, 36)),
            "easting": [600_000 + i * 10 for i in range(35)],
            "northing": [5_000_000 + i * 10 for i in range(35)],
            "nearest_sample_id": identifiers,
        },
        geometry=[Point(600_000 + i * 10, 5_000_000 + i * 10) for i in range(35)],
        crs=32649,
    ).to_file(source, layer="rock_chip_target", driver="GPKG")
    report = targeting_report.write_targeting_report(
        tmp_path / "sampling.pdf",
        project_name="Literal sampling",
        run_id="pagination",
        crs_label="EPSG:32649",
        targets=source,
    )
    pages = _pages(report.path)
    _assert_rows([page for page in pages if "target schedule" in page[0]], identifiers)
    assert report.targets == 35
    assert report.pages == len(pages) > 5
    for number, (text, _) in enumerate(pages, 1):
        assert f"Page {number} of {len(pages)}" in text


def test_public_long_detail_and_basis_continue_with_all_qualifications_visible(tmp_path):
    qualification = " ".join(f"Qualification-{i:03} must remain inspectable." for i in range(120))
    report = target_report.write_target_report(
        tmp_path / "long.pdf",
        title="Literal detail",
        subtitle="Qualifications",
        bodies=[
            {
                "target_id": "B01-MVI-01",
                "level_basis": qualification,
                "decision_use": "diagnostic_only",
                "decision_basis": qualification,
                "depth_caveat": qualification,
            }
        ],
        basis=[qualification],
        detail_limit=1,
    )
    pages = _pages(report.path)
    for _text, positions in pages:
        for token, _x, y, _size in positions:
            assert 28 <= y <= 565, f"Text outside printable bounds: {token[:80]} at {y}"
    text = "\n".join(page[0] for page in pages)
    assert "Qualification-119" in text
    assert report.detail_sheets == ("B01-MVI-01",)
    assert report.pages == len(pages)
    for number, (text, _) in enumerate(pages, 1):
        assert f"Page {number}" in text


def test_existing_overlap_pagination_preserves_40_qualified_rows(tmp_path):
    identifiers = [f"BODY-{i:03}" for i in range(40)]
    report = target_report.write_target_report(
        tmp_path / "overlap.pdf",
        title="Literal overlap",
        subtitle="Preservation",
        overlaps=[
            {
                "volume_target_id": item,
                "section_target_id": f"IP-{i:03}",
                "line_id": "L1",
                "decision_use": "diagnostic_only",
                "decision_basis": "Recorded fit missed its target; this is a diagnostic intersection.",
            }
            for i, item in enumerate(identifiers)
        ],
        detail_limit=0,
    )
    _assert_rows(_schedule(report.path, "MVI / IP overlap"), identifiers)
    assert report.overlaps == 40


def test_an_overlap_qualification_longer_than_a_page_remains_visible(tmp_path):
    qualification = " ".join(
        f"Overlap-qualification-{i:03} must remain inspectable." for i in range(120)
    )
    report = target_report.write_target_report(
        tmp_path / "long-overlap.pdf",
        title="Literal long overlap",
        subtitle="Qualification cannot be truncated",
        overlaps=[
            {
                "volume_target_id": "BODY-LONG",
                "section_target_id": "IP-LONG",
                "line_id": "L1",
                "decision_use": "diagnostic_only",
                "decision_basis": qualification,
            }
        ],
    )
    pages = _schedule(report.path, "MVI / IP overlap")
    _assert_rows(pages, ["BODY-LONG"])
    assert "Overlap-qualification-119" in " ".join(text for text, _ in pages)
    for _, positions in pages:
        assert all(28 <= y <= 565 for _, _, y, _ in positions)


@pytest.mark.parametrize("detail_limit", [0, 3])
def test_explicit_detail_selection_limit_remains_intentional(tmp_path, detail_limit):
    report = target_report.write_target_report(
        tmp_path / f"limited-{detail_limit}.pdf",
        title="Selected details",
        subtitle="All bodies remain in the register",
        bodies=[{"target_id": f"B01-MVI-{i:02}", "volume_m3": i} for i in range(20)],
        detail_limit=detail_limit,
    )
    assert len(report.detail_sheets) == detail_limit
    assert report.bodies == 20


@pytest.mark.parametrize("schedule", ["zones", "picks", "overlaps"])
def test_public_wide_identifier_glyphs_fit_their_actual_schedule_column(tmp_path, schedule):
    identifier = "W" * 17
    records = {
        "zones": [{"target_id": identifier, "line_id": "L1", "decision_use": "eligible"}],
        "picks": [{"anomaly_id": identifier}],
        "overlaps": [{"volume_target_id": identifier, "line_id": "L1"}],
    }
    report = target_report.write_target_report(
        tmp_path / f"wide-{schedule}.pdf",
        title="Wide glyphs",
        subtitle="Column containment",
        zones=records["zones"] if schedule == "zones" else [],
        picks=records["picks"] if schedule == "picks" else [],
        overlaps=records["overlaps"] if schedule == "overlaps" else [],
    )
    runs = [
        item for _, positions in _pages(report.path) for item in positions if set(item[0]) == {"W"}
    ]
    assert sum(len(text) for text, *_ in runs) == len(identifier)
    right = {"zones": 111, "picks": 115, "overlaps": 145}[schedule]
    # Helvetica's primary AFM advances W by 944 units per 1000-em. No kerning is emitted.
    assert all(x + len(text) * 0.944 * size <= right + 0.01 for text, x, _, size in runs)


@pytest.mark.parametrize(("source_text", "rendered"), [("W" * 68, "W" * 68), ("Ж" * 68, "Zh" * 68)])
def test_public_sampling_glyphs_and_transliteration_fit_without_truncation(
    tmp_path, source_text, rendered
):
    source = tmp_path / "sites.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "rank": [1],
            "easting": [600_000],
            "northing": [5_000_000],
            "nearest_sample_id": ["S01"],
            "nearest_sample_elements": [source_text],
        },
        geometry=[Point(600_000, 5_000_000)],
        crs=32649,
    ).to_file(source, layer="rock_chip_target", driver="GPKG")
    report = targeting_report.write_targeting_report(
        tmp_path / "sampling-wide.pdf",
        project_name="Wide glyphs",
        run_id="glyph-bounds",
        crs_label="EPSG:32649",
        targets=source,
    )
    runs = [
        item
        for _, positions in _pages(report.path)
        for item in positions
        if item[1] == 386 and set(item[0]) <= set(rendered)
    ]
    assert "".join(text for text, *_ in runs) == rendered
    # Independent primary Helvetica AFM advances for emitted ASCII glyphs.
    advances = {"W": 944, "Z": 611, "h": 556}
    assert all(
        x + sum(advances[char] for char in text) * size / 1000 <= 695.01
        for text, x, _, size in runs
    )


@pytest.mark.parametrize("where", ["basis", "labelled"])
def test_public_wide_paragraph_glyphs_fit_the_printable_region(tmp_path, where):
    paragraph = "W" * 200
    report = target_report.write_target_report(
        tmp_path / "wide-prose.pdf",
        title="Wide prose",
        subtitle="Bounded glyph advances",
        basis=[paragraph] if where == "basis" else [],
        bodies=[{"target_id": "B01-MVI-01", "level_basis": paragraph}]
        if where == "labelled"
        else [],
    )
    runs = [
        item for _, positions in _pages(report.path) for item in positions if set(item[0]) == {"W"}
    ]
    assert sum(len(text) for text, *_ in runs) == len(paragraph)
    assert all(x + len(text) * 0.944 * size <= 804.01 for text, x, _, size in runs)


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
