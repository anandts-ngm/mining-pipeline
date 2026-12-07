"""The page frame of the drill and trench design packages: every page A4 landscape with one set
of margins and a heading across its top, and on a figure page the figure on the left and what
explains it on the right.

A figure page (a plan, a structure map, the drilled holes' logs) draws its figure in the figure
area, which is as wide on every such page, and its key, notes and text in the column beside it,
so the figures of one kind are as wide from page to page and no key lies under a figure. The
column is :data:`COLUMN`, the figure area :data:`FIGURE`.

A true-scale section page (a long section, a hole's section) has no column: its panels take the
page's whole width (:data:`SECTION_AREA`), so they are drawn at the largest scale the page
allows, and what they share with the package's other sections is said once, on a notes page
ahead of them. Its key lies in a row under its panels (:func:`key_row`) or in a slot of its own.

Room is kept beside each panel for what is drawn round it (its axes' tick labels and names, its
colour bar, its title), as :data:`Y_AXIS_IN`, :data:`X_AXIS_IN`, :data:`BAR_IN` and
:func:`title_room` say. Everything written in that room or in the column is wrapped and fitted
by measuring the text with the page's own renderer rather than by counting characters: a title,
a colour bar's label, a key or a note that would not fit its room is set in smaller type until
it does, so nothing a page writes runs into anything else.

The map-sheet packages' true-scale section pages (the IP packages' line pages and the line
sheets) are laid out by ``products.section_frame``, which takes this measuring and fitting
(:func:`wrap`, :func:`key_row`, :func:`stack`) within those packages' own titles and footer.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Any

from matplotlib.font_manager import FontProperties
from matplotlib.textpath import text_to_path
from matplotlib.transforms import Bbox

__all__ = [
    "BAR_IN",
    "BAR_WIDTH_IN",
    "BOTTOM",
    "COLUMN",
    "CONTENT_TOP",
    "FIGURE",
    "FIGURE_RIGHT",
    "HINTING_MARGIN",
    "KEY_ROW_IN",
    "LEFT",
    "PAGE",
    "RIGHT",
    "SECTION_AREA",
    "TITLE_SIZE",
    "TICK_IN",
    "TOP",
    "X_AXIS_IN",
    "Y_AXIS_IN",
    "colour_bar",
    "fit_bar_label",
    "fit_text",
    "fit_title",
    "heading",
    "key_row",
    "legend_block",
    "shrunk",
    "stack",
    "text_block",
    "text_width_in",
    "title_room",
    "wrap",
    "wrap_within",
]

#: The page, A4 landscape, in inches.
PAGE = (11.69, 8.27)
#: The margins, as fractions of the page's width (left, right) and height (top, bottom).
LEFT, RIGHT = 0.03, 0.985
TOP, BOTTOM = 0.975, 0.03
#: The heading: bold, in at most this many lines across the page.
HEADING_SIZE = 11.0
HEADING_LINES = 2
#: matplotlib's spacing of the lines of a text, as a multiple of its size.
LINE_SPACING = 1.2
#: The column's left edge and the space kept between it and the figure area.
COLUMN_LEFT = 0.745
GUTTER = 0.015
FIGURE_RIGHT = COLUMN_LEFT - GUTTER
#: Where a page's content starts below its heading of :data:`HEADING_LINES` lines.
CONTENT_TOP = TOP - HEADING_LINES * HEADING_SIZE * LINE_SPACING / 72 / PAGE[1] - 0.015
#: The figure area and the column (left, bottom, width, height as fractions of the page). The
#: figure area holds the figure with its axes' labels and colour bars.
FIGURE = (LEFT, BOTTOM, FIGURE_RIGHT - LEFT, CONTENT_TOP - BOTTOM)
COLUMN = (COLUMN_LEFT, BOTTOM, RIGHT - COLUMN_LEFT, CONTENT_TOP - BOTTOM)
#: A true-scale section page's area, the whole width between the margins.
SECTION_AREA = (LEFT, BOTTOM, RIGHT - LEFT, CONTENT_TOP - BOTTOM)
#: The room a key row under a section's panels takes (:func:`key_row`): three rows of entries
#: at 6 pt with the space above them; a key needing more is set in smaller type.
KEY_ROW_IN = 0.42

# The room kept round a panel, in inches, measured on the type the packages draw them in: the
# elevation or northing tick labels (5.6-5.8 pt, up to seven digits) and the axis name (6.2 pt)
# to its left take 0.45 in; the tick labels and the axis name below it 0.33 in; a colour bar
# with its tick labels (5.5 pt) and three lines of its label (6 pt) 0.77 in. Each is kept with a
# little to spare.
Y_AXIS_IN = 0.48
X_AXIS_IN = 0.36
BAR_IN = 0.9
#: The room an axis's tick marks take outside its panel where it writes no tick labels.
TICK_IN = 0.07
#: The colour bar's own width and its distance from its panel.
BAR_WIDTH_IN = 0.11
BAR_PAD_IN = 0.06
#: The room a colour bar's tick labels and their ticks take beside it.
BAR_TICKS_IN = 0.3
#: A panel's title.
TITLE_SIZE = 6.4
TITLE_PAD_PT = 4.0
#: The smallest type a fitted text is set in, as a share of the size it was asked in.
SMALLEST = 0.7
#: How much wider than the font's own (unhinted) width a line is taken to be. A package saves
#: its pages at the resolution it is asked for (300 dpi unless told otherwise), and the font's
#: hinting rounds each letter's advance to whole pixels there, so the same line draws a few per
#: cent wider or narrower at each resolution: about its unhinted width at 300 dpi, up to 7 %
#: wider at 200 dpi (DejaVu Sans Mono at 5.6 pt; DejaVu Sans about 2 %). Measured unhinted with
#: this margin, a line fits its room at 200 dpi and above.
HINTING_MARGIN = 1.08


def x_room(inches: float) -> float:
    """``inches`` across the page, as a fraction of its width."""

    return inches / PAGE[0]


def y_room(inches: float) -> float:
    """``inches`` up the page, as a fraction of its height."""

    return inches / PAGE[1]


def title_room(lines: int, size: float = TITLE_SIZE) -> float:
    """The height a panel's title of ``lines`` lines takes above it, as a fraction of the page."""

    return y_room((lines * size * LINE_SPACING + TITLE_PAD_PT + 2.0) / 72)


def _width_pt(text: str, size: float, font: dict[str, Any]) -> float:
    """The width of ``text`` in points as the font draws it unhinted, widened by
    :data:`HINTING_MARGIN`."""

    width, _, _ = text_to_path.get_text_width_height_descent(
        text, FontProperties(size=size, **font), ismath=False
    )
    return width * HINTING_MARGIN


def text_width_in(text: str, size: float, **font) -> float:
    """The width of a line of ``text`` in type of ``size`` points, in inches, as
    :func:`_width_pt` measures it."""

    return _width_pt(text, size, font) / 72.0


#: Where a line may break: at a space or a tab. A no-break space holds the words beside it
#: together, as an instrument's name and its serial number or a map unit's code.
_BREAKS = re.compile(r"[ \t]+")
_NO_BREAK = "\xa0\u202f"
#: Where a word too wide for its line is broken, by preference: after a separator in a path or a
#: name, or at a no-break space, rather than between two letters.
_BREAK_AFTER = frozenset("/\\_-,;:" + _NO_BREAK)


def wrap(text: str, width_in: float, size: float, **font) -> str:
    """``text`` wrapped to ``width_in`` inches in type of ``size`` points, each of its lines on
    its own, by the widths the font gives them (:func:`_width_pt`), at spaces alone; a word
    wider than the width stands on a line of its own. ``font`` are ``FontProperties``
    (``family``, ``weight``)."""

    return "\n".join(_wrapped(text, width_in * 72.0, size, font, within=False))


def wrap_within(text: str, width_in: float, size: float, **font) -> str:
    """``text`` wrapped as :func:`wrap` wraps it, with no line wider than ``width_in``: a word
    wider than the width is broken after its last separator that leaves a part within it (a
    slash, underscore, hyphen, comma, colon or no-break space), else after its last letter that
    does."""

    return "\n".join(_wrapped(text, width_in * 72.0, size, font, within=True))


def _wrapped(text: str, limit: float, size: float, font: dict[str, Any], *, within: bool):
    out: list[str] = []
    for paragraph in text.split("\n"):
        line = ""
        for word in _BREAKS.split(paragraph):
            if not word:
                continue
            joined = f"{line} {word}" if line else word
            if _width_pt(joined, size, font) <= limit:
                line = joined
                continue
            if line:
                out.append(line)
            line = word
            while within and len(line) > 1 and _width_pt(line, size, font) > limit:
                cut = _break(line, limit, size, font)
                out.append(line[:cut].rstrip(_NO_BREAK))
                line = line[cut:].lstrip(_NO_BREAK)
        out.append(line)
    return out


def _break(word: str, limit: float, size: float, font: dict[str, Any]) -> int:
    """Where ``word``, wider than ``limit`` points, is broken (:func:`wrap_within`)."""

    low, high = 1, len(word) - 1
    while low < high:
        middle = (low + high + 1) // 2
        if _width_pt(word[:middle], size, font) <= limit:
            low = middle
        else:
            high = middle - 1
    # A separator too near the word's start would leave only a letter or two on its line.
    soft = max((index + 1 for index in range(low) if word[index] in _BREAK_AFTER), default=0)
    return soft if soft >= low // 2 else low


def wrap_cut(text: str, width_in: float, size: float, lines: int, **font) -> str:
    """``text`` wrapped to ``width_in`` inches in type of ``size`` points (:func:`wrap`) in at
    most ``lines`` lines, its last line ending in "..." where it needs more, after its last
    whole word that leaves room for it; a word wider than the width alone is cut to it."""

    rows = wrap(text, width_in, size, **font).split("\n")
    kept = rows[:lines]
    for index, row in enumerate(kept):
        more = index == len(kept) - 1 and len(rows) > lines
        if not more and text_width_in(row, size, **font) <= width_in:
            continue
        words = row.split()
        while len(words) > 1 and text_width_in(" ".join(words) + "...", size, **font) > width_in:
            words.pop()
        row = " ".join(words)
        while len(row) > 1 and text_width_in(f"{row}...", size, **font) > width_in:
            row = row[:-1].rstrip()
        kept[index] = f"{row}..."
    return "\n".join(kept)


def _lines(text: str, width_in: float, size: float, font: dict[str, Any]) -> int:
    return wrap(text, width_in, size, **font).count("\n") + 1


def shrunk(size: float):
    """The sizes to try, from ``size`` down to :data:`SMALLEST` of it."""

    step = max(0.1, round(size * 0.04, 2))
    value = size
    while value >= size * SMALLEST - 1e-9:
        yield value
        value -= step


def heading(fig, lines: Sequence[str] | str, *, size: float = HEADING_SIZE):
    """The page's heading (its ``suptitle``), bold, from the left margin to the right in at
    most :data:`HEADING_LINES` lines: ``lines`` joined into one line where that fits, else each
    wrapped to the page, in smaller type where they would need more lines."""

    parts = [lines] if isinstance(lines, str) else list(lines)
    across = (RIGHT - LEFT) * PAGE[0]
    font = {"weight": "bold"}
    text = " ".join(parts)
    for value in shrunk(size):
        if _lines(text, across, value, font) == 1:
            break
        split = "\n".join(wrap(part, across, value, **font) for part in parts)
        if split.count("\n") < HEADING_LINES:
            text = split
            break
    else:
        text = "\n".join(wrap(part, across, value, **font) for part in parts)
    return fig.suptitle(text, x=LEFT, y=TOP, ha="left", va="top", fontsize=value, fontweight="bold")


def fit_title(ax, text: str, width_in: float, lines: int, *, size: float = TITLE_SIZE) -> None:
    """``ax``'s title on its left, wrapped to ``width_in`` inches (the panel and its colour bar)
    in at most ``lines`` lines, which :func:`title_room` keeps above the panel; in smaller type
    where it would need more."""

    for value in shrunk(size):
        if _lines(text, width_in, value, {}) <= lines:
            break
    ax.set_title(wrap(text, width_in, value), fontsize=value, loc="left", pad=TITLE_PAD_PT)


def colour_bar(ax, rect: Sequence[float]):
    """The axes of the colour bar beside a panel at ``rect`` (as fractions of the page), as
    thick on the page whatever the panel's width."""

    across = rect[2] * PAGE[0]
    return ax.inset_axes((1.0 + BAR_PAD_IN / across, 0.0, BAR_WIDTH_IN / across, 1.0))


def fit_bar_label(bar, length_in: float, *, size: float = 6.0) -> None:
    """A colour bar's label wrapped to the bar's length (``length_in`` inches, its panel's
    height), each of its lines on its own, in at most as many lines as :data:`BAR_IN` keeps
    beside the bar's tick labels; in smaller type where it would need more."""

    text = bar.ax.get_ylabel()
    room = (BAR_IN - BAR_PAD_IN - BAR_WIDTH_IN - BAR_TICKS_IN) * 72.0
    for value in shrunk(size):
        if _lines(text, length_in, value, {}) * value * LINE_SPACING <= room:
            break
    bar.set_label(wrap(text, length_in, value), fontsize=value)


def fit_text(fig, text: str, box: Sequence[float], *, size: float, **kwargs):
    """``text`` written from the top left of ``box`` (left, bottom, width, height as fractions
    of the page), wrapped to its width, in type of ``size`` points or smaller until it fits its
    height. ``kwargs`` go to ``fig.text``."""

    left, bottom, width, height = box
    font = {key: kwargs[key] for key in ("family", "weight") if key in kwargs}
    for value in shrunk(size):
        artist = fig.text(
            left, bottom + height, wrap(text, width * PAGE[0], value, **font),
            fontsize=value, va="top", **kwargs,
        )  # fmt: skip
        if _extent(fig, artist).y0 >= bottom - 1e-9:
            return artist
        artist.remove()
    return fig.text(left, bottom + height, wrap(text, width * PAGE[0], value, **font),
                    fontsize=value, va="top", **kwargs)  # fmt: skip


def _extent(fig, artist) -> Bbox:
    """Where ``artist`` lies on the page, as fractions of it."""

    return artist.get_tightbbox(fig.canvas.get_renderer()).transformed(fig.transFigure.inverted())


#: A block of a column: given the page, its left edge and top, its width (fractions of the
#: page) and the share of its type size to draw at, it draws itself from that top down and
#: returns what it drew.
Block = Callable[[Any, float, float, float, float], list[Any]]


def text_block(text: str | Callable[[float], str], size: float, **kwargs) -> Block:
    """A paragraph of the column wrapped to its width. ``text`` may be a function of the type
    size, for text set in fixed-width type that wraps itself to the width."""

    font = {key: kwargs[key] for key in ("family", "weight") if key in kwargs}

    def draw(fig, left, top, width, share):
        value = size * share
        words = wrap(text, width * PAGE[0], value, **font) if isinstance(text, str) else text(value)
        return [fig.text(left, top, words, fontsize=value, va="top", **kwargs)]

    return draw


def legend_block(handles: list, size: float, **kwargs) -> Block:
    """A key of the column, one entry a row, each label wrapped to the room its symbol leaves.
    ``kwargs`` go to ``fig.legend`` (a ``title``, ``frameon``)."""

    labels = [handle.get_label() for handle in handles]

    def draw(fig, left, top, width, share):
        value = size * share
        # The symbol, the space after it and the legend's border take this many ems of a row.
        ems = 2.0 + 0.8 + 2 * 0.4 + (1.0 if kwargs.get("frameon", True) else 0.0)
        room = width * PAGE[0] - ems * value / 72.0
        for handle, label in zip(handles, labels, strict=True):
            handle.set_label(wrap(label, room, value))
        legend = fig.legend(
            handles=handles, loc="upper left", bbox_to_anchor=(left, top),
            bbox_transform=fig.transFigure, borderaxespad=0.0, fontsize=value,
            title_fontsize=value * 1.1, alignment="left", **kwargs,
        )  # fmt: skip
        return [legend]

    return draw


def key_row(handles: list, size: float) -> Block:
    """A key across a section page under its panels: its entries in as many columns as the
    widest of them leaves room for, filled down each column, each label wrapped to its
    column."""

    labels = [handle.get_label() for handle in handles]

    def draw(fig, left, top, width, share):
        if not handles:
            return []
        value = size * share
        # A column's symbol, the space after it and the space before the next column, and the
        # legend's own border, in ems (matplotlib's defaults).
        entry, border = (2.0 + 0.8 + 2.0) * value / 72.0, 0.8 * value / 72.0
        room = width * PAGE[0] - border
        widest = max(text_width_in(label, value) for label in labels) + entry
        columns = max(1, min(len(labels), int(room // widest)))
        for handle, label in zip(handles, labels, strict=True):
            handle.set_label(wrap(label, room / columns - entry, value))
        legend = fig.legend(
            handles=handles, loc="upper left", bbox_to_anchor=(left, top), ncol=columns,
            bbox_transform=fig.transFigure, borderaxespad=0.0, fontsize=value, frameon=False,
        )  # fmt: skip
        return [legend]

    return draw


def stack(fig, box: Sequence[float], blocks: list[Block], *, gap: float = 0.012) -> list:
    """Draw ``blocks`` one below the other in ``box`` (left, bottom, width, height as fractions
    of the page), each measured where it is drawn, in smaller type all together until they fit
    the box's height and width. Returns what each block drew."""

    left, bottom, width, height = box
    share = 1.0
    while True:
        top, drawn = bottom + height, []
        for block in blocks:
            artists = block(fig, left, top, width, share)
            drawn.append(artists)
            boxes = [_extent(fig, artist) for artist in artists]
            top = min(found.y0 for found in boxes) - gap if boxes else top
            wide = max((found.x1 for found in boxes), default=left)
            if wide > left + width + 1e-3:
                top = -1.0
        if top + gap >= bottom - 1e-9 or share <= SMALLEST:
            return drawn
        for artists in drawn:
            for artist in artists:
                artist.remove()
        share = max(SMALLEST, share - 0.05)
