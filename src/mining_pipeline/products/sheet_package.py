"""A package of sheets: drawn one at a time, each saved as a PNG and as a page of one PDF.

The magnetics, DC/IP, drillhole, mineral-system and drill design packages are each a list of
named sheets. Every sheet is drawn once, given its footer, written as a PNG and added to the
package's PDF, and the package's facts list the pages. Keeping that loop here keeps the packages
writing their files alike; what a sheet shows stays with its product. Nothing here computes a
scientific quantity.

A map page (:func:`map_page`, :func:`side_column`) is the one layout of a map: the map large on
the left and a column on its right holding the colour bar, the key, the north arrow and the
notes. The magnetics, gamma-ray, geochemistry, satellite and deposit-map packages lay every map
out so, each drawing only its own content on it.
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
    "MAP_RECT",
    "SIDE_X",
    "AreaOutline",
    "FrameShade",
    "MapPage",
    "PresentationSpec",
    "Sheet",
    "map_page",
    "numbered",
    "padded",
    "run_folder",
    "safe_name",
    "save_sheet",
    "side_column",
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


# ---- the map page --------------------------------------------------------------------------------
#: Where a map page's map lies on the sheet (left, bottom, width, height): large on the left, as
#: the magnetics package's grid sheets drew it first, with the page's side column right of it.
#: Every map package lays its maps out so, and one licence lies at one size and place from
#: package to package.
MAP_RECT = (0.07, 0.11, 0.6, 0.76)
#: The side column: its left edge and top, level with the top of the map; the colour bar at its
#: top (left, bottom, width, height), and the left edge of the notes on its stretch beside it.
SIDE_X = 0.71
SIDE_TOP = 0.86
BAR_RECT = (0.715, 0.48, 0.028, 0.38)
BAR_NOTES_X = 0.805
#: The top of the key under the colour bar.
KEY_TOP = 0.43
#: The north arrow (its foot), right of the key, and how high its letter reaches: notes beside
#: it would run into it, so they stand above it or start under its words (:data:`NOTES_TOP`).
ARROW = (0.935, 0.375)
ARROW_REACH = 0.49
NOTES_TOP = 0.335
NOTES_BOTTOM = 0.075
NOTE_SIZE = 7.0
#: The key's type sizes, largest first. A key too long for the column at one size is set in the
#: next, so that it ends above the notes' floor (:data:`NOTES_BOTTOM`) and not off the sheet; the
#: smallest is kept however long the key.
KEY_SIZES = (8.0, 7.0, 6.0, 5.5)
#: About 58 characters of the sheet font at 7 pt span the column from :data:`SIDE_X` to the
#: page's edge; line identifiers and figures are wider than average text, and a wider wrap ran
#: them off the sheet. Beside the colour bar the notes have 30.
SIDE_CHARACTERS = 58
BAR_NOTE_CHARACTERS = 30


@dataclass
class MapPage:
    """A map page being drawn (:func:`map_page`): its figure, its map's axes, the frame the map
    shows (widened to the map's shape), and whether it draws the licence and which named areas,
    which its key lists and whose names are written once the page is drawn
    (:func:`side_column`)."""

    figure: Any
    axes: Any
    frame: tuple[float, float, float, float]
    licence: bool = False
    areas: tuple = ()


def map_page(
    project: str,
    title: str,
    frame,
    *,
    epsg: int,
    place: str | None = None,
    relief=None,
    boundary=(),
    areas=(),
    geology=(),
    geology_fill: bool = True,
) -> MapPage:
    """One A4 landscape map page: the project and ``title`` (for ``place``, where it is for one)
    at its top (``map_sheets.titles``), and the map of ``frame`` (west, east, south, north)
    widened to the map's shape (:func:`to_panel`), large on the left (:data:`MAP_RECT`), drawn by
    ``map_sheets.base_map`` on ``relief`` with the ``geology`` (filled, or its contacts where not
    ``geology_fill``), the licence ``boundary``, the named ``areas`` (name, geometry), the
    coordinate grid and the scale bar. The caller draws its own content on the map
    (``MapPage.axes``) and finishes the page with :func:`side_column`; its key lists the licence
    and the areas only where the map shows them."""

    from shapely.geometry import box

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, project, title, place=place)
    frame = to_panel(frame, MAP_RECT)
    boundary, areas = list(boundary), tuple(areas)
    axes = map_sheets.base_map(
        figure, MAP_RECT, frame, epsg=epsg, relief=relief, boundary=boundary, areas=areas,
        labels=False, geology=geology, geology_fill=geology_fill,
    )  # fmt: skip
    shown = box(frame[0], frame[2], frame[1], frame[3])
    return MapPage(
        figure,
        axes,
        frame,
        any(geometry.boundary.intersects(shown) for geometry in boundary),
        tuple((name, geometry) for name, geometry in areas if geometry.intersects(shown)),
    )


def side_column(
    page: MapPage,
    *,
    colour_scale=None,
    scale_title: str = "",
    scale_notes: Sequence[str] = (),
    key: Sequence[Any] = (),
    notes: Sequence[str] = (),
    status: str | None = None,
    below: float | None = None,
) -> float:
    """Finish a map page with its side column, right of the map, and return how high on the
    sheet the column's notes start, under the key, for a page that sets more there.

    At the top, where the page has one, the colour bar exactly as the map was coloured
    (``map_sheets.ramp_bar``, ``colour_scale`` titled ``scale_title``), with ``scale_notes`` on
    its stretch beside it; a page without one gives those notes first among its ``notes``. Under
    the bar, or at the top without one, or from ``below`` where the page has set a key of its
    own at the top (a class map's long key, in smaller type than this one), the key: the licence
    and the named areas as the map draws them (``map_sheets.outline_handles``), then the page's
    own entries ``key``. The north arrow stands right of the key, and the ``notes`` (empty ones
    left out) under both: those that fit whole above the arrow first, the rest under its words.
    A key too long for the column is set in smaller type (:data:`KEY_SIZES`).
    ``status`` is written at the bottom right. Last, the areas are named outside their outlines,
    clear of everything the map holds (``sheet_labels.name_areas``)."""

    from mining_pipeline.products import sheet_labels

    figure = page.figure
    notes = [str(note) for note in notes if note]
    top = SIDE_TOP if below is None else below
    if colour_scale is not None:
        map_sheets.ramp_bar(figure, colour_scale, BAR_RECT, title=scale_title)
        map_sheets.wrapped(
            figure, [str(note) for note in scale_notes if note], x=BAR_NOTES_X, y=SIDE_TOP,
            width=BAR_NOTE_CHARACTERS, bottom=BAR_RECT[1], size=NOTE_SIZE,
        )  # fmt: skip
        top = KEY_TOP
    else:
        notes = [str(note) for note in scale_notes if note] + notes
    handles = [*map_sheets.outline_handles(licence=page.licence, areas=bool(page.areas)), *key]
    lowest = top
    if handles:
        renderer = figure.canvas.get_renderer()
        for size in KEY_SIZES:
            legend = figure.legend(
                handles=handles, loc="upper left", bbox_to_anchor=(SIDE_X - 0.005, top),
                fontsize=size, frameon=False,
            )  # fmt: skip
            extent = legend.get_window_extent(renderer)
            lowest = extent.transformed(figure.transFigure.inverted()).y0
            if lowest >= NOTES_BOTTOM or size == KEY_SIZES[-1]:
                break
            legend.remove()
    map_sheets.north_arrow(figure, x=ARROW[0], y=ARROW[1])
    start = lowest - 0.015
    above = _fitting(figure, notes, start - ARROW_REACH) if start > ARROW_REACH else 0
    if above:
        map_sheets.wrapped(
            figure, notes[:above], x=SIDE_X, y=start, width=SIDE_CHARACTERS, bottom=ARROW_REACH,
            size=NOTE_SIZE,
        )  # fmt: skip
    map_sheets.wrapped(
        figure, notes[above:], x=SIDE_X, y=min(NOTES_TOP, start), width=SIDE_CHARACTERS,
        bottom=NOTES_BOTTOM, size=NOTE_SIZE,
    )  # fmt: skip
    if status:
        figure.text(map_sheets.RIGHT_MARGIN, 0.025, status, fontsize=7, color="#333333", ha="right")
    sheet_labels.name_areas(page.axes, page.areas, colour=map_sheets.AREA_COLOUR)
    return start


def _fitting(figure, notes: Sequence[str], room: float) -> int:
    """How many of ``notes``, from the first, fit whole in ``room`` (a share of the sheet's
    height) of the side column at its own size, as ``map_sheets.wrapped`` lays them out."""

    step = NOTE_SIZE * 1.45 / (figure.get_figheight() * 72)
    used = -step * 0.5
    for count, note in enumerate(notes):
        used += step * (len(map_sheets.wrap_note(note, SIDE_CHARACTERS)) + 0.5)
        if used > room:
            return count
    return len(notes)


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
