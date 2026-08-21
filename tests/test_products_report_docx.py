"""The declarative Word writer renders exactly what it was declared.

Read back with python-docx rather than trusted: the writer exists so five phases stop rendering
by hand, and the guarantee they trade that control for is that nothing is dropped or reordered.
"""

from __future__ import annotations

import pytest
from docx import Document

from mining_pipeline.products.report_docx import (
    Bullets,
    PageBreak,
    Paragraph,
    Report,
    Section,
    Table,
    write_report,
)


def test_every_block_kind_survives_the_round_trip(tmp_path):
    report = Report(
        title="Phase X Report",
        subtitle=("Project: A / B  |  run r-1",),
        sections=(
            Section(
                heading="Findings",
                blocks=(
                    Paragraph("One plain paragraph."),
                    Bullets(("first", "second")),
                    Table(header=("Element", "Value"), rows=(("Cu", "42"), ("Mo", "7"))),
                ),
            ),
            Section(heading="Per-target sheets", blocks=(PageBreak(), Paragraph("Target T-1."))),
        ),
    )
    path = write_report(report, tmp_path / "nested" / "report.docx")
    assert path.is_file()

    document = Document(str(path))
    texts = [p.text for p in document.paragraphs if p.text]
    assert texts[0] == "Phase X Report"
    assert texts[1] == "Project: A / B  |  run r-1"
    assert "Findings" in texts and "One plain paragraph." in texts
    assert "first" in texts and "second" in texts
    assert texts.index("Findings") < texts.index("One plain paragraph.")

    table = document.tables[0]
    assert [cell.text for cell in table.rows[0].cells] == ["Element", "Value"]
    assert [cell.text for cell in table.rows[1].cells] == ["Cu", "42"]
    assert [cell.text for cell in table.rows[2].cells] == ["Mo", "7"]


def test_bullets_carry_the_list_style(tmp_path):
    report = Report(title="T", sections=(Section("S", (Bullets(("only item",)),)),))
    path = write_report(report, tmp_path / "r.docx")
    document = Document(str(path))
    bullet = next(p for p in document.paragraphs if p.text == "only item")
    assert bullet.style is not None
    assert bullet.style.name == "List Bullet"


def test_a_ragged_table_fails_where_it_was_built_not_at_render():
    with pytest.raises(ValueError, match="row 1 has 1 cell"):
        Table(header=("a", "b"), rows=(("x", "y"), ("short",)))
    with pytest.raises(ValueError, match="at least one header column"):
        Table(header=(), rows=())
