"""The panels of the sheets a package saves, to check that each keeps its slot's size."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Panel:
    """One axes of a saved sheet: its title, whether it is drawn at one scale across and up,
    its slot (the rectangle it was given) and drawn box, both (left, bottom, width, height) in
    inches, the (x0, x1, y0, y1) it shows and the size of its page in inches."""

    sheet: str
    title: str
    equal: bool
    slot: tuple[float, float, float, float]
    drawn: tuple[float, float, float, float]
    limits: tuple[float, float, float, float]
    page: tuple[float, float]

    @property
    def shrunk(self) -> bool:
        return any(abs(a - b) > 0.01 for a, b in zip(self.slot, self.drawn, strict=True))


def record(monkeypatch) -> list[Panel]:
    """Every axes of every sheet saved through ``sheet_package.save_sheet`` from now on, read
    once the sheet is drawn, so an axes kept to one scale shows the box it was drawn in."""

    from mining_pipeline.products import sheet_package

    panels: list[Panel] = []
    original = sheet_package.save_sheet

    def saving(figure, destination, **kwargs):
        result = original(figure, destination, **kwargs)
        panels.extend(panels_of(figure, Path(destination).name))
        return result

    monkeypatch.setattr(sheet_package, "save_sheet", saving)
    return panels


def a4_landscape(pdf) -> bool:
    """Whether every page of the PDF at ``pdf`` is A4 landscape, 297 by 210 mm."""

    from pypdf import PdfReader

    return all(
        (
            round(float(page.mediabox.width) * 25.4 / 72),
            round(float(page.mediabox.height) * 25.4 / 72),
        )
        == (297, 210)
        for page in PdfReader(pdf).pages
    )


def panels_of(figure, sheet: str = "") -> list[Panel]:
    """The axes of a drawn ``figure``."""

    width, height = figure.get_size_inches()

    def inches(box) -> tuple[float, float, float, float]:
        return (box.x0 * width, box.y0 * height, box.width * width, box.height * height)

    figure.canvas.draw()
    return [
        Panel(
            sheet,
            axes.get_title(loc="left") or axes.get_title(),
            axes.get_aspect() not in ("auto",),
            inches(axes.get_position(original=True)),
            inches(axes.get_position(original=False)),
            (*axes.get_xlim(), *axes.get_ylim()),
            (float(width), float(height)),
        )
        for axes in figure.axes
    ]
