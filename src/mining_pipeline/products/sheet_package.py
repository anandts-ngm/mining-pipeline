"""A package of sheets: drawn one at a time, each saved as a PNG and as a page of one PDF.

The magnetics, DC/IP, drillhole, mineral-system and drill design packages are each a list of
named sheets. Every sheet is drawn once, given its footer, written as a PNG and added to the
package's PDF, and the package's facts list the pages. Keeping that loop here keeps the packages
writing their files alike; what a sheet shows stays with its product. Nothing here computes a
scientific quantity.
"""

from __future__ import annotations

import io
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.products import map_sheets
from mining_pipeline.products.geology_map import GeologyMap, check_areas

if TYPE_CHECKING:
    from mining_pipeline.products.satellite_background import Background

__all__ = [
    "AreaOutline",
    "FrameShade",
    "PresentationSpec",
    "Sheet",
    "numbered",
    "padded",
    "run_folder",
    "safe_name",
    "save_sheet",
    "to_aspect",
    "to_panel",
    "write_document",
    "write_sheets",
]


@dataclass(frozen=True)
class Sheet:
    """One page of a package: its name and how to draw it."""

    name: str
    draw: Callable[[], Any]


class AreaOutline(BaseModel):
    """A named outline drawn on a package's maps: a vector file and, where it holds several, its
    layer.

    ``feature`` takes one feature of the layer by its position, counting from 1, for areas
    delivered as unnamed outlines of one layer: Nudengiin Khar's six detailed areas are the six
    polygons of one KMZ folder, named only by their order in it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    path: str = Field(min_length=1)
    layer: str | None = None
    feature: int | None = Field(default=None, ge=1)


class ProvenanceRegister(BaseModel):
    """A licence's governance folder, whose file inventory and intake manifests record where each
    file in the archive was pulled from, and the folder their archive paths are relative to."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    folder: str = Field(min_length=1)
    root: str = Field(min_length=1)


class PresentationSpec(BaseModel):
    """What a package draws beside its runs; every setting is presentation.

    ``terrain`` is the hillshade under the maps, ``boundary`` the licence and ``areas`` the named
    outlines; ``elements`` are the elements drawn and ``plan_margin_m`` the ground drawn around
    what a map shows. ``archive_root`` is the root the package's Sources give archive paths from,
    and ``provenance`` the governance folders that say where on Drive each file came from.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    terrain: str | None = None
    boundary: str | None = None
    areas: tuple[AreaOutline, ...] = ()
    geology: tuple[GeologyMap, ...] = ()
    elements: tuple[str, ...] = Field(min_length=1)
    plan_margin_m: float = Field(default=250.0, ge=0.0)
    archive_root: str | None = None
    provenance: tuple[ProvenanceRegister, ...] = ()

    @model_validator(mode="after")
    def _maps_name_declared_areas(self) -> Self:
        check_areas(self.geology, [area.name for area in self.areas])
        return self


def run_folder(folder: Path, operation: str, marker: str) -> tuple[Path, str]:
    """``folder``, the scientific folder of a finished ``operation`` run, and the run's id.

    The folder must hold ``marker``; an ``Operation_Facts.json`` beside it must name the
    operation. A sealed run's scientific folder is ``<run id>/phases/<phase>/scientific``; a
    folder outside that layout is its own id.
    """

    import json

    folder = Path(folder)
    facts = folder / "Operation_Facts.json"
    if facts.is_file():
        found = json.loads(facts.read_text(encoding="utf-8")).get("operation")
        if found != operation:
            raise ValueError(f"{folder} is a {found} run, not a {operation} run")
    if not (folder / marker).is_file():
        raise ValueError(f"{folder} is not a {operation} run: no {marker}")
    parents = folder.parents
    sealed = len(parents) >= 3 and parents[1].name == "phases"
    return folder, parents[2].name if sealed else folder.name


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


def to_aspect(frame, aspect: float) -> tuple[float, float, float, float]:
    """A (west, east, south, north) frame widened on its short side to width / height
    ``aspect``, centred where it was."""

    west, east, south, north = (float(value) for value in frame)
    width, height = east - west, north - south
    if width / height < aspect:
        grow = (height * aspect - width) / 2
        west, east = west - grow, east + grow
    else:
        grow = (width / aspect - height) / 2
        south, north = south - grow, north + grow
    return (west, east, south, north)


def to_panel(frame, rect, size=map_sheets.SHEET_SIZE_IN) -> tuple[float, float, float, float]:
    """A (west, east, south, north) frame widened (:func:`to_aspect`) to the shape of the map
    panel ``rect`` (left, bottom, width, height as fractions of a sheet ``size`` inches wide and
    high, by default A4 landscape).

    A map is drawn at one scale east and north, so over a frame of another shape its panel
    would shrink to the ground it shows and differ from sheet to sheet. Over this frame it
    fills its whole panel, and the extra ground shows around what the map is drawn for. A
    section is fitted to its panels by ``ip_section_display.line_views`` (along a line) or
    ``section_views`` instead, which keep its start and its top where they are.
    """

    width, height = size
    return to_aspect(frame, (rect[2] * width) / (rect[3] * height))


@dataclass
class FrameShade:
    """The ground under a package's map frames, each frame's computed once: the terrain's
    hillshade on its own cells (``map_sheets.Relief``), or, where the package draws a satellite
    ``background``, a ``map_sheets.Ground`` of the hillshade and the background.
    ``map_sheets.draw_relief`` draws either."""

    terrain: Path | None
    epsg: int
    background: Background | None = None
    _frames: dict[tuple[float, ...], Any] = field(default_factory=dict, repr=False)

    @property
    def credit(self) -> str | None:
        """The credit a sheet prints for its background, ``None`` without one."""

        return self.background.credit if self.background is not None else None

    def __call__(self, frame) -> map_sheets.Relief | map_sheets.Ground | None:
        if self.terrain is None and self.background is None:
            return None
        key = tuple(round(value, 1) for value in frame)
        if key not in self._frames:
            light = (
                map_sheets.terrain_relief(self.terrain, frame, self.epsg)
                if self.terrain is not None
                else None
            )
            ground = (
                self.background.ground(frame, self.epsg, light)
                if self.background is not None
                else None
            )
            self._frames[key] = light if ground is None else ground
        return self._frames[key]


#: What no sheet handed to people may print, each with what it is: a value never set, as Python
#: prints it (``nan``, ``inf``, ``None`` alone in a cell, a dictionary or list as it is held),
#: and a folder on the machine that drew the sheet (a drive or network path, or the root folders
#: the pipeline's work, inputs and remote checkout live in). Each is a wording fault in the code
#: that drew the sheet, so the sheet is refused rather than published.
UNREADABLE: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![\w.-])(?:nan|NaN|-?inf)(?!\w)"), "a missing number printed as nan or inf"),
    (
        re.compile(
            r"^\s*None\s*$|\{'[^']*': |': None\b|\['[^']*'[,\]]|\[None\b|None\]|\[\]|\{\}",
            re.MULTILINE,
        ),
        "a Python value printed as it is held",
    ),
    (
        re.compile(r"(?<![\w-])[A-Za-z]:[\\/](?=\S)|\\\\[\w.$-]+\\|\bMINING_PIPELINE_[A-Z]+"),
        "a folder on the machine that drew it",
    ),
)


def unreadable_text(figure) -> list[str]:
    """Every piece of text drawn on ``figure`` that prints what :data:`UNREADABLE` forbids,
    each with what it is."""

    from matplotlib.text import Text

    found = []
    for artist in figure.findobj(Text):
        text = artist.get_text()
        if not text or not artist.get_visible():
            continue
        for pattern, meaning in UNREADABLE:
            hit = pattern.search(text)
            if hit is not None:
                start = max(0, hit.start() - 40)
                found.append(f"{meaning}: ...{text[start : hit.end() + 40]}...")
    return found


def check_readable(figure, name: str) -> None:
    """Refuse a sheet whose text prints a value never set or a folder of the machine that drew
    it (:func:`unreadable_text`), naming the sheet and the text."""

    found = unreadable_text(figure)
    if found:
        raise ValueError(f"sheet {name} prints " + "; ".join(dict.fromkeys(found)))


def save_sheet(figure, destination: Path, *, dpi: int = map_sheets.SHEET_DPI) -> Path:
    """Write ``figure`` as a PNG at ``destination``, once its text is checked
    (:func:`check_readable`).

    The sheet is rendered in memory and then replaces the file (:func:`atomic_bytes`), so a
    failed save leaves the earlier sheet in place, and a file hard-linked into another run (run
    folders are deduplicated with hard links) is replaced rather than written through.
    """

    check_readable(figure, Path(destination).name)
    buffer = io.BytesIO()
    figure.savefig(buffer, format="png", dpi=dpi, facecolor="white")
    atomic_bytes(destination, buffer.getvalue())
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
    """Draw every sheet once, save it as a PNG in ``folder`` and as a page of ``pdf_path``, both at
    ``dpi``: a PDF page's images (a hillshade, a data raster that is not drawn cell for cell) are
    rasterised at the PNG's resolution, never the figure's default.

    ``footer`` gives a sheet's footer from its PNG's file name; ``describe`` adds what a page
    record should carry beyond its number, sheet and file, read right after the sheet is drawn.
    The PDF replaces the earlier one only once every page is drawn. Returns one record per page,
    in order.
    """

    from matplotlib.backends.backend_pdf import PdfPages

    pages: list[dict[str, Any]] = []
    document = io.BytesIO()
    with PdfPages(document, metadata={"Title": title} if title else None) as pdf:
        for index, sheet in enumerate(sheets, start=1):
            destination = folder / file_name(index, sheet)
            figure = sheet.draw()
            try:
                if footer is not None:
                    map_sheets.footer(figure, footer(destination.name))
                save_sheet(figure, destination, dpi=dpi)
                pdf.savefig(figure, dpi=dpi)
                record = {"page": index, "sheet": sheet.name, "file": destination.name}
                if describe is not None:
                    record.update(describe(sheet))
                pages.append(record)
            finally:
                _release(figure)
    atomic_bytes(pdf_path, document.getvalue())
    return pages


def write_document(
    sheets: Sequence[Sheet],
    pdf_path: Path,
    *,
    title: str | None = None,
    footer: Callable[[Sheet], str] | None = None,
    dpi: int = map_sheets.SHEET_DPI,
) -> None:
    """A PDF of ``sheets`` drawn again, for a document that gathers some of a package's
    sheets in its own order, its images at ``dpi`` as :func:`write_sheets` draws them."""

    from matplotlib.backends.backend_pdf import PdfPages

    document = io.BytesIO()
    with PdfPages(document, metadata={"Title": title} if title else None) as pdf:
        for sheet in sheets:
            figure = sheet.draw()
            try:
                if footer is not None:
                    map_sheets.footer(figure, footer(sheet))
                check_readable(figure, sheet.name)
                pdf.savefig(figure, dpi=dpi)
            finally:
                _release(figure)
    atomic_bytes(pdf_path, document.getvalue())


def _release(figure) -> None:
    """Free a sheet drawn through pyplot, which keeps every figure until it is closed; a sheet
    drawn on its own canvas is freed with its last reference."""

    if getattr(figure.canvas, "manager", None) is not None:
        import matplotlib.pyplot as plt

        plt.close(figure)
