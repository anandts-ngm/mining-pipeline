"""Word reports, declared as data and rendered in one place.

A phase report is a title, a provenance line, and a handful of sections holding paragraphs,
bullet lists and tables. Before this module each phase built that with raw ``python-docx`` calls,
which meant the geological content - the part a reviewer reads - was buried inside rendering
noise, and every phase re-decided details like whether a table gets a header row or how a save
handles a ``Path``.

The report is described with the small vocabulary below and rendered by :func:`write_report`.
Content stays in the phase, where the judgement lives; nothing here inspects or interprets what
it is asked to write.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "Bullets",
    "PageBreak",
    "Paragraph",
    "Report",
    "Section",
    "Table",
    "write_report",
]


@dataclass(frozen=True)
class Paragraph:
    text: str


@dataclass(frozen=True)
class Bullets:
    items: tuple[str, ...]


@dataclass(frozen=True)
class Table:
    """A header row and body rows. Every row must be as wide as the header.

    Enforced at construction rather than at render, so a ragged table fails where the content
    was assembled - next to the loop that built it - instead of inside the writer.
    """

    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]

    def __post_init__(self) -> None:
        if not self.header:
            raise ValueError("a table needs at least one header column")
        width = len(self.header)
        for index, row in enumerate(self.rows):
            if len(row) != width:
                raise ValueError(
                    f"table row {index} has {len(row)} cell(s) against {width} header column(s)"
                )


@dataclass(frozen=True)
class PageBreak:
    """One item per page - the shape of a per-target or per-prospect sheet."""


Block = Paragraph | Bullets | Table | PageBreak


@dataclass(frozen=True)
class Section:
    heading: str
    blocks: tuple[Block, ...] = ()
    level: int = 2


@dataclass(frozen=True)
class Report:
    """A complete report: title, provenance line(s), then sections in reading order."""

    title: str
    #: Paragraphs directly under the title - project, licence, run identity. Kept apart from
    #: sections because every report carries them and a reviewer expects them first.
    subtitle: tuple[str, ...] = ()
    sections: tuple[Section, ...] = field(default_factory=tuple)


def write_report(report: Report, path: str | Path) -> Path:
    """Render ``report`` to ``path``, creating parent directories.

    ``python-docx`` is imported lazily, matching how every optional heavy dependency is handled
    in ``core/``.
    """

    from docx import Document

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    document = Document()
    document.add_heading(report.title, level=1)
    for line in report.subtitle:
        document.add_paragraph(line)
    for section in report.sections:
        document.add_heading(section.heading, level=section.level)
        for block in section.blocks:
            _render_block(document, block)
    document.save(str(path))
    return path


def _render_block(document, block: Block) -> None:
    match block:
        case Paragraph(text=text):
            document.add_paragraph(text)
        case Bullets(items=items):
            for item in items:
                document.add_paragraph(item, style="List Bullet")
        case Table(header=header, rows=rows):
            table = document.add_table(rows=1, cols=len(header))
            for index, label in enumerate(header):
                table.rows[0].cells[index].text = label
            for row in rows:
                cells = table.add_row().cells
                for index, value in enumerate(row):
                    cells[index].text = value
        case PageBreak():
            document.add_page_break()
        case _:  # pragma: no cover - the Block union is closed
            raise TypeError(f"unsupported report block: {type(block).__name__}")
