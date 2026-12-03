"""The text and table pages of the drill and trench packages, A4 landscape, in a fixed-width font
so the columns of a summary and of a table line up."""

from __future__ import annotations

import textwrap

import matplotlib.pyplot as plt

from mining_pipeline.products.drill_package_sections import A4L

__all__ = ["fitted_text_page", "table_pages", "text_page", "text_pages"]


def text_page(title: str, lines: list[str], size: float = 7.4):
    fig = plt.figure(figsize=A4L)
    fig.text(0.04, 0.96, title, fontsize=12, fontweight="bold", va="top")
    fig.text(0.04, 0.91, "\n".join(lines), fontsize=size, va="top", family="DejaVu Sans Mono")
    return fig


def fitted_text_page(title: str, lines: list[str], size: float = 7.0, per_page: int = 58):
    """One text page holding every line: at ``size`` where there are no more than ``per_page``,
    else in a font made smaller in proportion, so the lines take the height ``per_page`` lines
    take at ``size``, which :func:`text_pages` fills. For a page that must stand on one sheet,
    a hole's design page."""

    return text_page(title, lines, size * min(1.0, per_page / max(len(lines), 1)))


def text_pages(title: str, lines: list[str], per_page: int = 58, size: float = 7.0) -> list:
    pages = []
    for start in range(0, max(1, len(lines)), per_page):
        heading = title if start == 0 else f"{title} (continued)"
        pages.append(text_page(heading, lines[start : start + per_page], size=size))
    return pages


def table_pages(title, columns, rows, size=5.8, figsize=A4L, subtitle="") -> list:
    """A table drawn as text in columns, each cell wrapped to its column; rows run on to further
    pages."""

    pages = []
    line_h = size * 1.32 / 72 / figsize[1]
    # DejaVu Sans Mono advances 0.602 em per character; two characters are kept free between columns.
    chars = [max(4, int(width * figsize[0] * 72 / (size * 0.602)) - 2) for _, width, _ in columns]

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
        fig.text(
            0.02,
            0.975,
            title + (f" (page {page})" if page > 1 else ""),
            fontsize=11,
            fontweight="bold",
            va="top",
        )
        y, x = 0.925, 0.02
        if subtitle:
            # About 0.55 em a character, so the subtitle wraps within the page.
            across = int(0.96 * figsize[0] * 72 / (7 * 0.55))
            lines = [line for part in subtitle.splitlines() for line in textwrap.wrap(part, across)]
            fig.text(0.02, 0.952, "\n".join(lines), fontsize=7, va="top")
            y = min(y, 0.952 - len(lines) * 7 * 1.25 / 72 / figsize[1] - 0.008)
        for h_lines, (_, width, _) in zip(header, columns, strict=True):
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
                [0.02, 0.98],
                [y + 0.003, y + 0.003],
                color="black",
                lw=0.6,
                transform=fig.transFigure,
            )
        )
        while queue:
            cells = queue[0]
            height = max(len(c) for c in cells) * line_h + 0.006
            if y - height < 0.03:
                break
            x = 0.02
            for cell, (_, width, _) in zip(cells, columns, strict=True):
                fig.text(x, y, "\n".join(cell), fontsize=size, va="top", family="DejaVu Sans Mono")
                x += width
            y -= height
            fig.add_artist(
                plt.Line2D(
                    [0.02, 0.98],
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
