"""The text and table pages of the drill and trench packages, A4 landscape within the margins of
the packages' page frame (``package_frame``), in a fixed-width font so the columns of a summary
and of a table line up."""

from __future__ import annotations

import textwrap

import matplotlib.pyplot as plt

from mining_pipeline.products import package_frame as frame
from mining_pipeline.products.drill_package_sections import A4L
from mining_pipeline.products.map_sheets import fit_width

__all__ = ["fitted_text_page", "table_pages", "text_page", "text_pages"]

#: Where a text page's lines start: one line of the heading below the top margin.
TEXT_TOP = frame.TOP - frame.y_room(frame.HEADING_SIZE * frame.LINE_SPACING / 72) - 0.02
#: The largest share of a page's lines that :func:`text_pages` folds onto the page before
#: rather than set alone: at most 15 % more lines, so the font keeps at least 87 % of its size.
FOLD_SHARE = 0.15


def text_page(title: str, lines: list[str], size: float = 7.4):
    fig = plt.figure(figsize=A4L)
    heading = fig.text(frame.LEFT, frame.TOP, title, fontsize=frame.HEADING_SIZE,
                       fontweight="bold", va="top")  # fmt: skip
    fit_width(fig, heading, right=frame.RIGHT, smallest=8.0)
    fig.text(frame.LEFT, TEXT_TOP, "\n".join(lines), fontsize=size, va="top",
             family="DejaVu Sans Mono")  # fmt: skip
    return fig


def fitted_text_page(title: str, lines: list[str], size: float = 7.0, per_page: int = 58):
    """One text page holding every line: at ``size`` where there are no more than ``per_page``,
    else in a font made smaller in proportion, so the lines take the height ``per_page`` lines
    take at ``size``, which :func:`text_pages` fills. For a page that must stand on one sheet,
    a hole's design page."""

    return text_page(title, lines, size * min(1.0, per_page / max(len(lines), 1)))


def text_pages(title: str, lines: list[str], per_page: int = 58, size: float = 7.0) -> list:
    """``lines`` on pages of ``per_page`` lines. The lines of a last page holding no more than
    :data:`FOLD_SHARE` of a page are set on the page before it instead, in a font smaller in
    proportion (:func:`fitted_text_page`), so no page holds a line or two alone."""

    starts = list(range(0, max(1, len(lines)), per_page))
    if len(starts) > 1 and len(lines) - starts[-1] <= per_page * FOLD_SHARE:
        starts.pop()
    ends = [*starts[1:], len(lines)]
    return [
        fitted_text_page(
            title if k == 0 else f"{title} (continued)", lines[start:end], size, per_page
        )
        for k, (start, end) in enumerate(zip(starts, ends, strict=True))
    ]


def table_pages(title, columns, rows, size=5.8, figsize=A4L, subtitle="") -> list:
    """A table drawn as text in columns, each cell wrapped to its column; rows run on to further
    pages. The columns' widths are shares of the page's width between its margins, so a table
    runs from the left margin to the right whatever its widths add up to."""

    pages = []
    line_h = size * 1.32 / 72 / figsize[1]
    across = frame.RIGHT - frame.LEFT
    total = sum(width for _, width, _ in columns) or 1.0
    widths = [width * across / total for _, width, _ in columns]
    # DejaVu Sans Mono advances 0.602 em per character; two characters are kept free between columns.
    chars = [max(4, int(width * figsize[0] * 72 / (size * 0.602)) - 2) for width in widths]

    def wrapped(row):
        return [
            textwrap.wrap(str(row.get(key, "")), c) or [""]
            for (_, _, key), c in zip(columns, chars, strict=True)
        ]

    header = [textwrap.wrap(h, c) for (h, _, _), c in zip(columns, chars, strict=True)]
    queue = [wrapped(r) for r in rows]
    page = 0
    while queue or page == 0:
        page += 1
        fig = plt.figure(figsize=figsize)
        heading = fig.text(
            frame.LEFT,
            frame.TOP,
            title + (f" (page {page})" if page > 1 else ""),
            fontsize=frame.HEADING_SIZE,
            fontweight="bold",
            va="top",
        )
        fit_width(fig, heading, right=frame.RIGHT, smallest=8.0)
        y, x = 0.925, frame.LEFT
        if subtitle:
            # Wrapped by the widths the font gives its words, so no line runs past the margin.
            lines = frame.wrap(subtitle, across * figsize[0], 7).split("\n")
            fig.text(frame.LEFT, 0.952, "\n".join(lines), fontsize=7, va="top")
            y = min(y, 0.952 - len(lines) * 7 * 1.25 / 72 / figsize[1] - 0.008)
        for h_lines, width in zip(header, widths, strict=True):
            fig.text(
                x,
                y,
                "\n".join(h_lines),
                fontsize=size,
                fontweight="bold",
                va="top",
                family="DejaVu Sans Mono",
            )
            x += width
        y -= max(len(h) for h in header) * line_h + 0.006
        fig.add_artist(
            plt.Line2D(
                [frame.LEFT, frame.RIGHT],
                [y + 0.003, y + 0.003],
                color="black",
                lw=0.6,
                transform=fig.transFigure,
            )
        )
        while queue:
            cells = queue[0]
            height = max(len(c) for c in cells) * line_h + 0.006
            if y - height < frame.BOTTOM:
                break
            x = frame.LEFT
            for cell, width in zip(cells, widths, strict=True):
                fig.text(x, y, "\n".join(cell), fontsize=size, va="top", family="DejaVu Sans Mono")
                x += width
            y -= height
            fig.add_artist(
                plt.Line2D(
                    [frame.LEFT, frame.RIGHT],
                    [y + 0.003, y + 0.003],
                    color="0.75",
                    lw=0.4,
                    transform=fig.transFigure,
                )
            )
            queue.pop(0)
        pages.append(fig)
        if not queue:
            break
    return pages
