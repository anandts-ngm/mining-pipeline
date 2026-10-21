"""The furniture every A4 PNG map sheet shares, drawn onto a figure its caller lays out.

Magnetic grids and geochemical zonation surfaces are different quantities on the same kind of
page: an A4 landscape sheet at 200 dpi with the licence boundary, grid lines labelled in the
project CRS, a scale bar, a grid-north arrow, a colour bar drawn exactly as the map was coloured
and a column of notes. Keeping that furniture in one place keeps the sheets of every product
reading alike. Nothing here computes a scientific quantity.
"""

from __future__ import annotations

import math
import textwrap

import numpy as np

from mining_pipeline.products import color_ramps, pdf_map

__all__ = [
    "BACKGROUND",
    "BOUNDARY_COLOUR",
    "SHEET_DPI",
    "SHEET_SIZE_IN",
    "draw_outline",
    "exterior",
    "format_value",
    "graticule",
    "north_arrow",
    "plain_log_ticks",
    "ramp_bar",
    "scale_bar",
    "wrapped",
]

#: A4 landscape at 200 dots per inch.
SHEET_SIZE_IN = (11.69, 8.27)
SHEET_DPI = 200
BOUNDARY_COLOUR = "#bf0d0d"
#: The map panel's background where a grid has no value, as on the PDF map sheets.
BACKGROUND = "#f7f7f7"


def exterior(geometry):
    """``geometry`` with its holes closed, so only its outer edge is drawn."""

    from shapely.geometry import MultiPolygon, Polygon

    if isinstance(geometry, Polygon):
        return Polygon(geometry.exterior)
    if isinstance(geometry, MultiPolygon):
        return MultiPolygon([Polygon(part.exterior) for part in geometry.geoms])
    return geometry


def draw_outline(axes, geometry, *, colour: str, width: float, dashes=None) -> None:
    from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon

    if geometry is None or geometry.is_empty:
        return
    if isinstance(geometry, Polygon):
        rings = [geometry.exterior, *geometry.interiors]
    elif isinstance(geometry, MultiPolygon):
        rings = [ring for part in geometry.geoms for ring in (part.exterior, *part.interiors)]
    elif isinstance(geometry, LineString):
        rings = [geometry]
    elif isinstance(geometry, MultiLineString):
        rings = list(geometry.geoms)
    else:
        return
    for ring in rings:
        x, y = ring.xy
        line = axes.plot(x, y, color=colour, lw=width, zorder=3)[0]
        if dashes is not None:
            line.set_dashes(dashes)


def graticule(axes, frame, epsg: int, *, labelsize: float = 7) -> None:
    """Grid lines and coordinate labels at the interval the PDF map sheets use."""

    interval = pdf_map.nice_distance(max(frame[1] - frame[0], frame[3] - frame[2]) / 6)
    eastings = np.arange(math.ceil(frame[0] / interval), math.floor(frame[1] / interval) + 1)
    northings = np.arange(math.ceil(frame[2] / interval), math.floor(frame[3] / interval) + 1)
    axes.set_xticks(eastings * interval, [f"{value * interval:.0f} E" for value in eastings])
    axes.set_yticks(northings * interval, [f"{value * interval:.0f} N" for value in northings])
    axes.tick_params(labelsize=labelsize, length=3)
    for label in axes.get_yticklabels():
        label.set_rotation(90)
        label.set_verticalalignment("center")
    axes.grid(color="#9a9a9a", lw=0.35, alpha=0.6, zorder=2)
    axes.set_axisbelow(False)
    axes.set_xlabel(f"Easting (m), EPSG:{epsg}", fontsize=labelsize + 0.5)
    axes.set_ylabel("Northing (m)", fontsize=labelsize + 0.5)


def scale_bar(axes, frame) -> None:
    from matplotlib.patches import Rectangle

    span = max(frame[1] - frame[0], frame[3] - frame[2])
    distance = pdf_map.nice_distance(span / 5)
    x0 = frame[0] + (frame[1] - frame[0]) * 0.04
    y0 = frame[2] + (frame[3] - frame[2]) * 0.04
    height = span * 0.008
    axes.add_patch(
        Rectangle(
            (x0 - span * 0.01, y0 - span * 0.022),
            distance + span * 0.05,
            height + span * 0.04,
            facecolor="white",
            alpha=0.8,
            edgecolor="none",
            zorder=4,
        )
    )
    for index in range(4):
        axes.add_patch(
            Rectangle(
                (x0 + index * distance / 4, y0),
                distance / 4,
                height,
                facecolor="black" if index % 2 == 0 else "white",
                edgecolor="black",
                lw=0.6,
                zorder=5,
            )
        )
    for offset, text in ((0.0, "0"), (distance, pdf_map.format_distance(distance))):
        axes.text(x0 + offset, y0 - span * 0.004, text, fontsize=7, ha="center", va="top", zorder=5)


def north_arrow(figure, *, x: float = 0.935, y: float = 0.375, height: float = 0.07) -> None:
    """A grid-north arrow at figure position ``x``, ``y``, clear of the data."""

    from matplotlib.patches import Polygon

    half_width = height * 0.3 * SHEET_SIZE_IN[1] / SHEET_SIZE_IN[0]
    figure.add_artist(
        Polygon(
            [(x, y + height), (x - half_width, y), (x, y + height * 0.25), (x + half_width, y)],
            closed=True,
            transform=figure.transFigure,
            facecolor="black",
            edgecolor="black",
            lw=0.6,
        )
    )
    figure.text(x, y + height * 1.08, "N", ha="center", va="bottom", fontsize=12, weight="bold")
    figure.text(x, y - 0.008, "grid north", ha="center", va="top", fontsize=6.5)


def ramp_bar(
    figure,
    colour_scale: color_ramps.ColorScale,
    rect,
    *,
    title: str,
    size=7.5,
    horizontal: bool = False,
):
    """The colour ramp exactly as a map was coloured, with its axis in the scale's normalization.

    A logarithmic scale gets a logarithmic axis, so each tick sits where its value is coloured.
    Returns the axes.
    """

    from matplotlib.ticker import MaxNLocator

    bar = figure.add_axes(rect)
    low, high = colour_scale.minimum, colour_scale.maximum
    logarithmic = colour_scale.normalization == "log"
    ramp = np.geomspace(low, high, 257) if logarithmic else np.linspace(low, high, 257)
    image = color_ramps.colourize(ramp[None, :] if horizontal else ramp[::-1, None], colour_scale)
    bar.imshow(
        image,
        extent=(0.0, 1.0, 0.0, 1.0),
        origin="upper",
        aspect="auto",
        interpolation="nearest",
        transform=bar.transAxes,
    )
    value_axis = bar.xaxis if horizontal else bar.yaxis
    if horizontal:
        bar.set_yticks([])
    else:
        bar.set_xticks([])
        bar.yaxis.tick_right()
        bar.yaxis.set_label_position("right")
    if logarithmic:
        (bar.set_xscale if horizontal else bar.set_yscale)("log")
        plain_log_ticks(value_axis, low, high)
    else:
        value_axis.set_major_locator(
            MaxNLocator(nbins=8, symmetric=colour_scale.normalization == "symmetric")
        )
    (bar.set_xlim if horizontal else bar.set_ylim)(low, high)
    if colour_scale.center is not None:
        (bar.axvline if horizontal else bar.axhline)(colour_scale.center, color="black", lw=0.8)
    bar.tick_params(labelsize=size)
    bar.set_title(title, fontsize=size + 1, loc="left", pad=6)
    return bar


def plain_log_ticks(axis, low: float, high: float) -> None:
    """Ticks on a logarithmic axis labelled as plain numbers (0.5, 2, 50), not powers of ten.

    Over less than a factor of five the 1-2-5 steps leave one tick or none, so every integer
    multiple of a power of ten is ticked instead.
    """

    from matplotlib.ticker import FuncFormatter, LogLocator, MaxNLocator, NullFormatter

    ratio = high / low if low > 0 else float("inf")
    if ratio < 2.0:
        # Within a factor of two even the integer multiples leave one tick; evenly spaced
        # values read correctly there because the axis is nearly linear.
        axis.set_major_locator(MaxNLocator(nbins=5))
    else:
        subs = tuple(float(v) for v in range(1, 10)) if ratio < 5.0 else (1.0, 2.0, 5.0)
        axis.set_major_locator(LogLocator(base=10.0, subs=subs, numticks=12))
    axis.set_major_formatter(FuncFormatter(lambda value, _position: f"{value:g}"))
    axis.set_minor_formatter(NullFormatter())


def format_value(value) -> str:
    if value is None or not math.isfinite(float(value)):
        return "n/a"
    magnitude = abs(float(value))
    if magnitude >= 100:
        return f"{float(value):,.0f}"
    if magnitude >= 1:
        return f"{float(value):.2f}"
    return f"{float(value):.3g}"


def wrapped(
    figure, notes, *, x: float, y: float, width: int, bottom: float, size: float = 7.5
) -> None:
    """Notes from ``y`` down to ``bottom``, wrapped to ``width`` characters at ``size``.

    Notes that would run past ``bottom`` are set smaller, with proportionally more characters
    to a line so the column keeps its width, as the PDF figure notes are. A caveat then stays
    whole on the sheet; only what does not fit at the smallest size is cut, and the cut is
    marked.
    """

    for scale in (1.0, 0.92, 0.85, 0.78):
        step = size * scale * 1.45 / (SHEET_SIZE_IN[1] * 72)
        # Each line with the height it takes: half a line more after the end of every note.
        lines = [
            (line, step * (1.5 if index == len(block) - 1 else 1.0))
            for block in (textwrap.wrap(str(note), round(width / scale)) for note in notes)
            for index, line in enumerate(block)
        ]
        if y - sum(height for _line, height in lines) + step * 0.5 >= bottom:
            break
    for position, (line, height) in enumerate(lines):
        if y - step < bottom:
            break
        cut = position + 1 < len(lines) and y - step - height < bottom
        figure.text(x, y, "..." if cut else line, fontsize=size * scale, va="top", color="#222222")
        y -= height
