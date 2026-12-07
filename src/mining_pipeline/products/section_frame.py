"""The frame of a true-scale section page in the map-sheet packages: the IP packages' line pages
(``products.ip_package``) and the line sheets (``products.line_sheets``).

Such a page gives its panels the sheet's whole width (the owner's report of 4 December 2026 that
the drill package's panels filled 58 % of its page, which set the same layout for these pages):
no column of notes stands beside them. What every page of a package draws is said once, on the
package's notes sheets ahead of the sections (``package_outputs.text_sheets``); a page keeps
what is its own in a key row under its station axis (:func:`key`); its true scale, coordinate
system and elevation datum stand in that axis's label (:func:`axis_words`); and where the page
draws where its line lies, that plan stands at the top right, in the band of the page's titles,
which the titles leave free, or, where the line's ground needs more height than the band has,
reaching down from it beside the panels' names and colour bars (:func:`band_rect`), its title
left of it (:func:`band_title`). The page keeps the titles and footer every map-sheet package
draws (``map_sheets.titles``, ``map_sheets.footer``), and nothing on it crosses their margins.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path

from mining_pipeline.products import map_sheets, package_frame

__all__ = [
    "BAR_IN",
    "FOOTER_IN",
    "KEY_SIZE",
    "LEFT",
    "RIGHT",
    "TOP_IN",
    "axis_words",
    "band_height_in",
    "band_rect",
    "band_title",
    "bar_words",
    "datum_words",
    "key",
    "key_height_in",
    "key_lines",
    "panel_slots",
]

#: The sheet, A4 landscape, in inches.
SIZE = map_sheets.SHEET_SIZE_IN
#: The page's left and right edges, as fractions of its width: where the titles and footer start,
#: and as far in from the right.
LEFT, RIGHT = 0.04, 0.96
#: From the top of the page to the top of its first panel (or its title): below the project and
#: the sheet's title, which ``map_sheets.titles`` sets to about 0.87 in.
TOP_IN = 1.0
#: The foot of the page kept for its footer, which ``map_sheets.footer`` sets 0.2 in up in 7 pt
#: type, its top about 0.31 in up.
FOOTER_IN = 0.34
#: The foot of the titles' band below the page's top, clear of the first panel, its title and
#: the bearings of its ends: a plan in the band reaches from the page's top margin to here.
BAND_FOOT_IN = 0.84
#: The room between a plan in the band and its title (and scale bar) left of it.
CAPTION_GAP_IN = 0.06
#: The room right of a panel for its colour bar, the bar's ticks and its label beside them.
BAR_IN = package_frame.BAR_IN
#: The type of a key row and of a panel's title.
KEY_SIZE = 6.0
TITLE_SIZE = 7.0


def band_height_in() -> float:
    """The height of a plan in the titles' band: from the page's top margin
    (``map_sheets.TITLE_TOP_IN``) to the band's foot."""

    return BAND_FOOT_IN - map_sheets.TITLE_TOP_IN


def band_rect(width_in: float, height_in: float | None = None) -> tuple[float, float, float, float]:
    """A plan of ``width_in`` by ``height_in`` inches (the band's height unless given) at the
    top right of the page, as (left, bottom, width, height) fractions of the page: its top on
    the top of the page's title, so nothing of it crosses the page's top margin; one taller than
    the band reaches down beside the panels, which then leave it room. Its title stands left of
    it (:func:`band_title`): over it, it stood 2 mm from the page's top edge, where most
    printers print nothing (the documents audit of 5 December 2026)."""

    high_in = band_height_in() if height_in is None else height_in
    across, high = width_in / SIZE[0], high_in / SIZE[1]
    top = 1.0 - map_sheets.TITLE_TOP_IN / SIZE[1]
    return (RIGHT - across, top - high, across, high)


def band_title(figure, rect, text: str, size: float):
    """The title of the plan at ``rect`` (:func:`band_rect`) left of the plan, its top on the
    plan's top, in the row of the project's title; returns it."""

    x = rect[0] - CAPTION_GAP_IN / SIZE[0]
    return figure.text(x, rect[1] + rect[3], text, fontsize=size, ha="right", va="top")


def axis_words(along: str, denominator: float, epsg: int, datum: str) -> str:
    """The station axis's label: what it measures, then the page's true scale, its coordinate
    system and the datum of its elevations."""

    return (
        f"{along}; true scale 1:{denominator:,.0f}, on A4, no vertical exaggeration; "
        f"EPSG:{epsg}, elevations {datum}"
    )


def datum_words(metadata: dict) -> str:
    """The datum of a DC/IP line's elevations, from its run's record (``vertical_datum``) and
    the terrain its stations stand on (``terrain_source``), for :func:`axis_words`."""

    datum = metadata.get("vertical_datum")
    words = f"above {datum}" if datum else "as recorded"
    if metadata.get("terrain_source"):
        words += f" ({Path(str(metadata['terrain_source'])).stem})"
    return words


def key_height_in(lines: int, size: float = KEY_SIZE) -> float:
    """The height a key row of ``lines`` lines of ``size`` points takes, with the space above it."""

    return 0.06 + lines * size * package_frame.LINE_SPACING / 72.0 if lines else 0.0


def key_lines(handles: Sequence, texts: Sequence[str] = (), size: float = KEY_SIZE) -> int:
    """How many lines :func:`key` sets ``handles`` and ``texts`` on across the page between its
    margins at ``size`` points: the handles in as many columns as their widest label leaves room
    for (``package_frame.key_row``), then each text wrapped to the row's width."""

    room = (RIGHT - LEFT) * SIZE[0]
    lines = 0
    if handles:
        # A column's symbol, the space after it and before the next column, and the legend's
        # border, in ems, as ``package_frame.key_row`` measures them.
        entry, border = 4.8 * size / 72.0, 0.8 * size / 72.0
        widest = max(package_frame.text_width_in(h.get_label(), size) for h in handles) + entry
        columns = max(1, min(len(handles), int((room - border) // widest)))
        lines += math.ceil(len(handles) / columns)
    wrapped = [package_frame.wrap(text, room, size) for text in texts if text]
    return lines + sum(text.count("\n") + 1 for text in wrapped)


def key(figure, box: Sequence[float], handles: list, texts: Sequence[str] = ()) -> list:
    """A page's key row in ``box`` (left, bottom, width, height as fractions of the page): the
    symbols of ``handles`` in a row of columns (``package_frame.key_row``), then each of
    ``texts`` wrapped to the row's width, all set smaller together until they fit the box."""

    blocks = [package_frame.key_row(handles, KEY_SIZE)] if handles else []
    blocks += [package_frame.text_block(text, KEY_SIZE) for text in texts if text]
    return package_frame.stack(figure, box, blocks, gap=0.004)


def panel_slots(count: int, *, key_in: float, axis_in: float = package_frame.X_AXIS_IN):
    """``count`` panels stacked across the page's width, each under a one-line title, sharing
    the height left between the titles' band and the station axis, the key row and the footer
    under the last; the panels above the last write no station labels. Returns each slot as
    (left, top, width, height) fractions of the page, the form ``ip_section_display.line_views``
    places panels in."""

    width, height = SIZE
    title = package_frame.title_room(1, TITLE_SIZE) * package_frame.PAGE[1] / height
    tick = package_frame.TICK_IN / height
    left = LEFT + package_frame.Y_AXIS_IN / width
    across = RIGHT - BAR_IN / width - left
    top = 1.0 - TOP_IN / height - title
    bottom = (FOOTER_IN + key_in + axis_in) / height
    each = (top - bottom - (count - 1) * (tick + title)) / count
    return [(left, top - index * (each + tick + title), across, each) for index in range(count)]


def bar_words(bar, text: str, length_in: float, *, size: float = 5.8, lines: int = 3) -> None:
    """A colour bar's label beside its ticks, wrapped to the bar's length in at most ``lines``
    lines, in smaller type where it would need more."""

    value = size
    for value in package_frame.shrunk(size):
        if package_frame.wrap(text, length_in, value).count("\n") < lines:
            break
    bar.set_ylabel(package_frame.wrap(text, length_in, value), fontsize=value, labelpad=3)
