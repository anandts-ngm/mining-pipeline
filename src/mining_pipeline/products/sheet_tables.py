"""The tables the package sheets write as text: every cell wrapped within its column so no value
is cut short or runs into the next, the rows set a line apart and a row of several lines set
apart from its neighbours, and a table too long for one sheet paged by the height its rows take
as set.
"""

from __future__ import annotations

from mining_pipeline.products import map_sheets, package_frame

__all__ = [
    "HEADING_GAP",
    "TABLE_GUTTER_PT",
    "WRAPPED_ROW_GAP",
    "table",
    "table_height",
    "table_line",
    "table_pages",
    "table_rows",
]

#: The gap a table leaves between two rows where either takes more than one line, in lines, so
#: a row of several lines reads as one. Two rows of one line each are set a line apart.
WRAPPED_ROW_GAP = 0.3
#: The gap under a table's heading row, in lines.
HEADING_GAP = 0.4
#: The room a cell keeps clear before the next column, in points, beyond its text's width as
#: ``package_frame`` measures it (the font's unhinted width widened for hinting): the PDF sets
#: a line at its unhinted width and a 200 dpi PNG up to a few per cent wider, so a value
#: measured as Agg draws it ran into the next column in the PDF.
TABLE_GUTTER_PT = 3.0


def table_line(size: float) -> float:
    """The height of one line of a table in ``size`` point type, as a fraction of the sheet's."""

    return size * 1.45 / (map_sheets.SHEET_SIZE_IN[1] * 72)


def table_rows(rows, *, widths, size: float, bold_first: bool = True) -> list[tuple[str, ...]]:
    """Every cell of ``rows`` as :func:`table` sets it: wrapped within its column's width
    (``widths`` in fractions of the sheet's width) less :data:`TABLE_GUTTER_PT`, at its spaces
    where it can, so no value is ever cut short or runs into the next column. A line a value
    starts itself (a newline in it) stays a line of its own. Setting rows already set changes
    nothing."""

    rooms = [width * map_sheets.SHEET_SIZE_IN[0] - TABLE_GUTTER_PT / 72.0 for width in widths]
    set_rows = []
    for index, row in enumerate(rows):
        font = {"weight": "bold"} if index == 0 and bold_first else {}
        set_rows.append(
            tuple(
                package_frame.wrap_within(str(value), room, size, **font)
                for value, room in zip(row, rooms, strict=True)
            )
        )
    return set_rows


def _row_lines(rows) -> list[int]:
    return [max((str(cell).count("\n") + 1 for cell in row), default=1) for row in rows]


def _row_steps(rows, bold_first: bool) -> list[float]:
    """How far down each of ``rows``, as :func:`table_rows` sets them, moves the next, in lines:
    the heading its lines and :data:`HEADING_GAP`, a row its lines and, where it or the row
    after it takes more than one, :data:`WRAPPED_ROW_GAP`."""

    lines = _row_lines(rows)
    steps = []
    for index, count in enumerate(lines):
        if index == 0 and bold_first:
            steps.append(count + HEADING_GAP)
        elif index + 1 < len(lines) and max(count, lines[index + 1]) > 1:
            steps.append(count + WRAPPED_ROW_GAP)
        else:
            steps.append(float(count))
    return steps


def table_height(rows, *, size: float, bold_first: bool = True) -> float:
    """The height :func:`table` takes for ``rows`` as :func:`table_rows` sets them, as a
    fraction of the sheet's height."""

    return table_line(size) * sum(_row_steps(rows, bold_first))


def table_pages(rows, *, widths, size: float, room: float, first: float | None = None):
    """The body of ``rows`` (its first row the heading) as :func:`table_rows` sets it, in
    pages: on each as many whole rows as fit under the heading within ``room`` (``first`` on
    the first page), as a fraction of the sheet's height, and at least one."""

    heading, *body = table_rows(rows, widths=widths, size=size)
    pages: list[list[tuple[str, ...]]] = [[]]
    for row in body:
        limit = first if first is not None and len(pages) == 1 else room
        if pages[-1] and table_height([heading, *pages[-1], row], size=size) > limit:
            pages.append([])
        pages[-1].append(row)
    return pages


def table(figure, rows, *, x: float, y: float, widths, size: float, bold_first: bool = True):
    """A table set as text from figure position ``x``, ``y`` down, each cell wrapped within its
    column (:func:`table_rows`; ``widths`` in fractions of the sheet's width): the first row is
    the heading, in bold, unless not ``bold_first``. Each row is as tall as its longest cell;
    rows of one line are set a line apart, and a row of more is set apart from its neighbours
    by :data:`WRAPPED_ROW_GAP` of a line. Returns the ``y`` below the last row."""

    set_rows = table_rows(rows, widths=widths, size=size, bold_first=bold_first)
    steps = _row_steps(set_rows, bold_first)
    for index, (row, step) in enumerate(zip(set_rows, steps, strict=True)):
        weight = "bold" if index == 0 and bold_first else "normal"
        left = x
        for text, width in zip(row, widths, strict=True):
            figure.text(left, y, text, fontsize=size, va="top", fontweight=weight)
            left += width
        y -= table_line(size) * step
    return y
