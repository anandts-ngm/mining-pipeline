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


@dataclass(frozen=True)
class Part:
    """One part of a drawn page: a name to report it by and its drawn box, everything written
    round it included, (x0, y0, x1, y1) as fractions of the page."""

    name: str
    box: tuple[float, float, float, float]


def parts_of(figure) -> list[Part]:
    """The parts of a drawn ``figure`` that must not run into one another: its heading, each
    text and key written on the page, and each axes with its tick labels, titles and the colour
    bar drawn inside it."""

    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    page = figure.transFigure.inverted()
    children = {id(child) for axes in figure.axes for child in axes.child_axes}
    found = []
    heading = figure._suptitle
    if heading is not None and heading.get_text():
        found.append(("heading", heading))
    # A page's heading is its suptitle, which matplotlib also lists among its texts.
    found += [
        (f"text {text.get_text()[:40]!r}", text)
        for text in figure.texts
        if text.get_text() and text is not heading
    ]
    found += [(f"key {k}", legend) for k, legend in enumerate(figure.legends)]
    found += [
        (f"axes {axes.get_title(loc='left')[:40]!r}", axes)
        for axes in figure.axes
        if id(axes) not in children and axes.get_visible()
    ]
    parts = []
    for name, artist in found:
        box = artist.get_tightbbox(renderer).transformed(page)
        parts.append(Part(name, (box.x0, box.y0, box.x1, box.y1)))
    return parts


def collisions(parts: list[Part], tolerance: float = 0.001) -> list[tuple[str, str]]:
    """The pairs of ``parts`` whose boxes overlap by more than ``tolerance`` of the page each
    way, and each part that runs off the page, paired with ``"page edge"``."""

    out = []
    for i, a in enumerate(parts):
        x0, y0, x1, y1 = a.box
        if x0 < -tolerance or y0 < -tolerance or x1 > 1 + tolerance or y1 > 1 + tolerance:
            out.append((a.name, "page edge"))
        for b in parts[i + 1 :]:
            across = min(x1, b.box[2]) - max(x0, b.box[0])
            up = min(y1, b.box[3]) - max(y0, b.box[1])
            if across > tolerance and up > tolerance:
                out.append((a.name, b.name))
    return out


def record_parts(monkeypatch) -> dict[str, list[Part]]:
    """The parts (:func:`parts_of`) of every sheet saved through ``sheet_package.save_sheet``
    from now on, by file name."""

    from mining_pipeline.products import sheet_package

    sheets: dict[str, list[Part]] = {}
    original = sheet_package.save_sheet

    def saving(figure, destination, **kwargs):
        sheets[Path(destination).name] = parts_of(figure)
        return original(figure, destination, **kwargs)

    monkeypatch.setattr(sheet_package, "save_sheet", saving)
    return sheets


def beyond_margins(figure, footer: str, tolerance_in: float = 0.01) -> list[tuple[str, tuple]]:
    """The parts of a drawn landscape sheet ``figure`` that cross the margins its titles and
    footer keep, each with its box (x0, y0, x1, y1) in inches: left of the titles' left edge
    (``section_frame.LEFT``) or right of the right margin (``section_frame.RIGHT``), above the
    top of the project's title (``map_sheets.TITLE_TOP_IN``) or, but for the footer (the text
    starting ``footer``), in the foot kept for it (``section_frame.FOOTER_IN``). A part is a
    text, a key or a shape written on the page, or an axes with all it writes round itself and
    draws inside its clip."""

    from mining_pipeline.products import map_sheets, section_frame

    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    width, height = figure.get_size_inches()
    found = [
        (f"text {text.get_text()[:40]!r}", text, text.get_text().startswith(footer))
        for text in figure.texts
        if text.get_text()
    ]
    found += [(f"key {k}", legend, False) for k, legend in enumerate(figure.legends)]
    found += [
        (f"axes {axes.get_title(loc='left')[:40]!r}", axes, False)
        for axes in figure.axes
        if axes.get_visible()
    ]
    shapes = (*figure.artists, *figure.patches, *figure.lines)
    found += [(f"shape {type(shape).__name__}", shape, False) for shape in shapes]
    left, right = section_frame.LEFT * width, section_frame.RIGHT * width
    top = height - map_sheets.TITLE_TOP_IN
    out = []
    for name, artist, is_footer in found:
        box = artist.get_tightbbox(renderer)
        if box is None or (box.width == 0 and box.height == 0):
            continue
        x0, y0, x1, y1 = (value / figure.dpi for value in box.extents)
        floor = 0.0 if is_footer else section_frame.FOOTER_IN
        if (
            x0 < left - tolerance_in
            or x1 > right + tolerance_in
            or y1 > top + tolerance_in
            or y0 < floor - tolerance_in
        ):
            out.append((name, (round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3))))
    return out


def record_margins(monkeypatch, footer: str) -> dict[str, list[tuple[str, tuple]]]:
    """What crosses the page's margins (:func:`beyond_margins`) on every sheet saved through
    ``sheet_package.save_sheet`` from now on, by file name."""

    from mining_pipeline.products import sheet_package

    sheets: dict[str, list[tuple[str, tuple]]] = {}
    original = sheet_package.save_sheet

    def saving(figure, destination, **kwargs):
        sheets[Path(destination).name] = beyond_margins(figure, footer)
        return original(figure, destination, **kwargs)

    monkeypatch.setattr(sheet_package, "save_sheet", saving)
    return sheets
