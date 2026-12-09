"""Every reading drawn as a mark of its own on a figure page, never painted into a coarser image.

An inversion's fit is judged reading by reading. Painted into an image of one pixel per bin,
the last reading into a bin hid the others: 68 % of Nudengiin Khar's IP readings (repeats of one
electrode set share a pseudo-location), and 57 % of Altan Jim's 2,731 magnetic observations
under 44 m bins where they lie 13.5 m apart. Here each reading is a filled rectangle at its own
place, sized so that none covers another, coloured by its value on its quantity's ramp
(``color_ramps``). Nothing here computes a scientific quantity.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from mining_pipeline.products import color_ramps

__all__ = [
    "MIN_LEVEL_PT",
    "Marks",
    "fill_axes",
    "fill_commands",
    "observation_marks",
    "pseudosection_marks",
    "ramp_colours",
    "scale_statement",
    "true_scale",
]

#: A mark's colour where its reading holds no value (a non-positive resistivity on a
#: logarithmic scale): a light grey, so where the reading lies still shows.
NO_VALUE = (0.85, 0.85, 0.85)
#: The smallest side a mark is drawn at on the page, in points (about one pixel at 200 dpi):
#: readings closer than this on the page overlap, and the later is drawn over the earlier.
MIN_MARK_PT = 0.36
#: The least height of one level of a pseudosection on the page, in points (5.6 pixels at
#: 200 dpi). A line far longer than it reaches deep would draw its levels as slivers at true
#: scale; it is then exaggerated until a level is this tall, and the panel says by how much.
#: Judgement: Nudengiin Khar's longest line, 1.5 km with levels 17.5 m apart, draws them 3.5
#: points tall at true scale and stays true; a 6 km line with 35 m levels would not.
MIN_LEVEL_PT = 2.0


@dataclass(frozen=True)
class Marks:
    """One rectangle per reading, in the readings' order, in ground units: the centre of each
    (``x``, ``y``; ``y`` grows upward on a map and downward with pseudo-depth) and its ``width``
    and ``height``."""

    x: np.ndarray
    y: np.ndarray
    width: np.ndarray
    height: np.ndarray

    def bounds(self) -> tuple[float, float, float, float]:
        """The (left, low, right, high) ground the marks cover."""

        return (
            float(np.min(self.x - self.width / 2)),
            float(np.min(self.y - self.height / 2)),
            float(np.max(self.x + self.width / 2)),
            float(np.max(self.y + self.height / 2)),
        )


def observation_marks(x, y) -> Marks:
    """A square for each observation at its position on a map, its side the distance to its
    nearest neighbour along the easting or the northing, whichever is greater, but no more than
    the median of that distance over all of them (the survey's spacing).

    Two squares no wider than the larger of their east and north separations never overlap, so
    every observation shows; one far from the rest is drawn at the survey's spacing.
    Observations at one position share it, and the later is drawn over the earlier.
    """

    from scipy.spatial import KDTree

    points = np.column_stack((np.asarray(x, float), np.asarray(y, float)))
    count = len(points)
    if count < 2:
        side = np.ones(count)
    else:
        distance, _index = KDTree(points).query(points, k=2, p=np.inf)
        nearest = distance[:, 1]
        apart = nearest[nearest > 0]
        spacing = float(np.median(apart)) if apart.size else 1.0
        side = np.minimum(nearest, spacing)
    return Marks(points[:, 0], points[:, 1], side, side.copy())


def pseudosection_marks(x, depth, *, order=None, tolerance: float = 0.01) -> Marks:
    """A rectangle for each reading at its pseudo-location (``x`` along the line, ``depth``
    below it) that touches but never covers its neighbours.

    Readings are at levels of pseudo-depth; a mark is as tall as the closest two levels are
    apart and as wide as the nearest other location on its level, so a dipole-dipole line's
    bricks, offset by half a station from one level to the next, tile without gaps. Readings
    at one pseudo-location (``tolerance`` metres apart or closer: repeats of one electrode set,
    or arrays that share a midpoint and a separation) split its rectangle into side-by-side
    strips, in ``order`` (the acquisition order, by default as given), so each still shows.
    """

    x = np.asarray(x, float)
    depth = np.asarray(depth, float)
    count = len(x)
    order = np.arange(count) if order is None else np.argsort(np.asarray(order), kind="stable")
    key_x = np.round(x / tolerance).astype(np.int64)
    key_z = np.round(depth / tolerance).astype(np.int64)
    sites, site_of = np.unique(np.column_stack((key_x, key_z)), axis=0, return_inverse=True)
    site_of = np.asarray(site_of).reshape(-1)
    site_x = sites[:, 0] * tolerance
    site_z = sites[:, 1] * tolerance
    levels = np.unique(site_z)
    height = float(np.min(np.diff(levels))) if len(levels) > 1 else 0.0
    gaps = [np.diff(np.sort(site_x[site_z == level])) for level in levels]
    pooled = np.concatenate(gaps) if gaps else np.zeros(0)
    typical = float(np.median(pooled)) if pooled.size else 0.0
    if typical <= 0:
        typical = height or 1.0
    if height <= 0:
        height = typical
    site_width = np.full(len(sites), typical)
    for level in levels:
        members = np.flatnonzero(site_z == level)
        if len(members) < 2:
            continue
        ranked = members[np.argsort(site_x[members])]
        spans = np.diff(site_x[ranked])
        nearest = np.minimum(np.r_[np.inf, spans], np.r_[spans, np.inf])
        site_width[ranked] = nearest
    mark_x = np.empty(count)
    mark_width = np.empty(count)
    for site in range(len(sites)):
        members = [index for index in order if site_of[index] == site]
        strip = site_width[site] / len(members)
        left = site_x[site] - site_width[site] / 2
        for position, index in enumerate(members):
            mark_x[index] = left + (position + 0.5) * strip
            mark_width[index] = strip
    return Marks(mark_x, site_z[site_of], mark_width, np.full(count, height))


def true_scale(
    span_x: float, span_y: float, width: float, height: float, *, level: float
) -> tuple[float, float]:
    """The points per metre across and up for ground ``span_x`` by ``span_y`` metres in a panel
    of at most ``width`` by ``height`` points, with levels ``level`` metres tall: one scale for
    both (true scale) where a level is at least ``MIN_LEVEL_PT`` tall, else the height
    stretched until it is (exaggerated), within the panel."""

    across = min(width / max(span_x, 1e-9), height / max(span_y, 1e-9))
    up = across
    if level * across < MIN_LEVEL_PT:
        up = max(across, min(MIN_LEVEL_PT / max(level, 1e-9), height / max(span_y, 1e-9)))
    return across, up


def ramp_colours(values, ramp: str, vmin: float, vmax: float) -> np.ndarray:
    """Each value's colour (0 to 1) on ``ramp`` stretched from ``vmin`` to ``vmax``, saturating
    beyond them, as the atlas images colour a grid; ``NO_VALUE`` where it holds none."""

    values = np.asarray(values, float)
    lookup = color_ramps.lut(ramp, 256).astype(float) / 255.0
    scaled = (values - vmin) / (vmax - vmin if vmax > vmin else 1.0)
    index = np.clip(np.round(np.nan_to_num(scaled) * 255.0), 0, 255).astype(int)
    colours = lookup[index]
    colours[~np.isfinite(values)] = NO_VALUE
    return colours


def fill_commands(left, bottom, width, height, colours) -> list[str]:
    """PDF commands filling each rectangle (page points: lower-left corner, width and height)
    with its own colour, in the order given, so a later mark lies over an earlier one; a run of
    marks of one colour is one fill. Widths and heights below ``MIN_MARK_PT`` are widened to it
    about their centre."""

    left, bottom = np.asarray(left, float), np.asarray(bottom, float)
    width, height = np.asarray(width, float), np.asarray(height, float)
    grow_x = np.maximum(MIN_MARK_PT - width, 0.0) / 2
    grow_y = np.maximum(MIN_MARK_PT - height, 0.0) / 2
    left, width = left - grow_x, width + 2 * grow_x
    bottom, height = bottom - grow_y, height + 2 * grow_y
    keys = np.round(np.asarray(colours, float) * 255).astype(int)
    commands: list[str] = []
    current = None
    for index in range(len(left)):
        key = tuple(int(value) for value in keys[index])
        if key != current:
            if current is not None:
                commands.append("f")
            commands.append(" ".join(f"{value / 255:.3f}" for value in key) + " rg")
            current = key
        commands.append(
            f"{left[index]:.2f} {bottom[index]:.2f} {width[index]:.2f} {height[index]:.2f} re"
        )
    if current is not None:
        commands.append("f")
    return commands


def fill_axes(axes, marks: Marks, colours, *, across: float, up: float) -> None:
    """The marks drawn into matplotlib ``axes`` whose data units are the marks' metres, each
    rectangle in its own colour in the order given, as :func:`fill_commands` fills a PDF page:
    one drawn at ``across`` and ``up`` points per metre narrower or shorter than ``MIN_MARK_PT``
    is widened to it about its centre."""

    from matplotlib.collections import PolyCollection

    width = np.maximum(marks.width, MIN_MARK_PT / max(across, 1e-12))
    height = np.maximum(marks.height, MIN_MARK_PT / max(up, 1e-12))
    left, right = marks.x - width / 2, marks.x + width / 2
    low, high = marks.y - height / 2, marks.y + height / 2
    corners = np.stack(
        (
            np.column_stack((left, low)),
            np.column_stack((right, low)),
            np.column_stack((right, high)),
            np.column_stack((left, high)),
        ),
        axis=1,
    )
    axes.add_collection(
        PolyCollection(
            list(corners), facecolors=np.asarray(colours, float), edgecolors="none",
            antialiased=False,
        )
    )  # fmt: skip


def scale_statement(across: float, up: float) -> str:
    """How a panel drawn at ``across`` and ``up`` points per metre is scaled, as it says so."""

    denominator = 72.0 / (0.0254 * across)
    rounded = 10 ** math.floor(math.log10(denominator) - 1)
    written = f"1:{round(denominator / rounded) * rounded:,.0f}"
    if math.isclose(up, across, rel_tol=1e-9):
        return f"true scale, {written}"
    return f"vertical exaggeration x{up / across:.1f}, {written} along the line"
