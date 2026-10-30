"""A package of sheets: drawn one at a time, each saved as a PNG and as a page of one PDF.

The magnetics, DC/IP, drillhole, mineral-system and drill design packages are each a list of
named sheets. Every sheet is drawn once, given its footer, written as a PNG and added to the
package's PDF, and the package's facts list the pages. Keeping that loop here keeps the packages
writing their files alike; what a sheet shows stays with its product. Nothing here computes a
scientific quantity.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.products import map_sheets

__all__ = [
    "FrameShade",
    "Sheet",
    "numbered",
    "padded",
    "safe_name",
    "save_sheet",
    "write_document",
    "write_sheets",
]


@dataclass(frozen=True)
class Sheet:
    """One page of a package: its name and how to draw it."""

    name: str
    draw: Callable[[], Any]


def safe_name(text: str, fallback: str) -> str:
    """``text`` as a file-name part: runs of anything but letters, digits, ``_`` and ``-``
    become one ``_``; ``fallback`` when nothing is left."""

    return re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_") or fallback


def padded(frame, share: float) -> tuple[float, float, float, float]:
    """A (west, east, south, north) frame widened on every side by ``share`` of its longer
    side."""

    west, east, south, north = (float(value) for value in frame)
    pad = max(east - west, north - south) * share
    return (west - pad, east + pad, south - pad, north + pad)


@dataclass
class FrameShade:
    """The hillshade under a package's map frames, each frame's computed once."""

    terrain: Path | None
    epsg: int
    _frames: dict[tuple[float, ...], np.ndarray | None] = field(default_factory=dict, repr=False)

    def __call__(self, frame) -> np.ndarray | None:
        if self.terrain is None:
            return None
        key = tuple(round(value, 1) for value in frame)
        if key not in self._frames:
            self._frames[key] = map_sheets.frame_hillshade(self.terrain, frame, self.epsg)
        return self._frames[key]


def save_sheet(figure, destination: Path, *, dpi: int = map_sheets.SHEET_DPI) -> Path:
    """Write ``figure`` as a PNG at ``destination``.

    A file already there is removed first rather than written through: run folders are
    deduplicated with hard links, and writing into a linked file would change every copy.
    """

    destination.unlink(missing_ok=True)
    figure.savefig(destination, dpi=dpi, facecolor="white")
    return destination


def numbered(stem: str) -> Callable[[int, Sheet], str]:
    """File names ``<stem>_<NN>_<sheet>.png``, numbered in page order."""

    return lambda index, sheet: f"{stem}_{index:02d}_{sheet.name}.png"


def write_sheets(
    sheets: Sequence[Sheet],
    folder: Path,
    pdf_path: Path,
    *,
    file_name: Callable[[int, Sheet], str],
    title: str | None = None,
    footer: Callable[[str], str] | None = None,
    dpi: int = map_sheets.SHEET_DPI,
    describe: Callable[[Sheet], Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Draw every sheet once, save it as a PNG in ``folder`` and as a page of ``pdf_path``.

    ``footer`` gives a sheet's footer from its PNG's file name; ``describe`` adds what a page
    record should carry beyond its number, sheet and file, read right after the sheet is drawn.
    Returns one record per page, in order.
    """

    from matplotlib.backends.backend_pdf import PdfPages

    pages: list[dict[str, Any]] = []
    with PdfPages(pdf_path, metadata={"Title": title} if title else None) as pdf:
        for index, sheet in enumerate(sheets, start=1):
            destination = folder / file_name(index, sheet)
            figure = sheet.draw()
            if footer is not None:
                map_sheets.footer(figure, footer(destination.name))
            save_sheet(figure, destination, dpi=dpi)
            pdf.savefig(figure)
            record = {"page": index, "sheet": sheet.name, "file": destination.name}
            if describe is not None:
                record.update(describe(sheet))
            pages.append(record)
            _release(figure)
    return pages


def write_document(
    sheets: Sequence[Sheet],
    pdf_path: Path,
    *,
    title: str | None = None,
    footer: Callable[[Sheet], str] | None = None,
) -> None:
    """A PDF of ``sheets`` drawn again, for a document that gathers some of a package's
    sheets in its own order."""

    from matplotlib.backends.backend_pdf import PdfPages

    with PdfPages(pdf_path, metadata={"Title": title} if title else None) as pdf:
        for sheet in sheets:
            figure = sheet.draw()
            if footer is not None:
                map_sheets.footer(figure, footer(sheet))
            pdf.savefig(figure)
            _release(figure)


def _release(figure) -> None:
    """Free a sheet drawn through pyplot, which keeps every figure until it is closed; a sheet
    drawn on its own canvas is freed with its last reference."""

    if getattr(figure.canvas, "manager", None) is not None:
        import matplotlib.pyplot as plt

        plt.close(figure)
