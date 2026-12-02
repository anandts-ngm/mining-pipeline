"""Grids drawn between the centres of their cells and contoured there: a display, not values.

Every grid a product draws is drawn cell for cell (``image_kinds``), except where the owner has
agreed otherwise. On 2 December 2026 the owner agreed that grids whose cells are finer than what
they resolve are drawn between the centres of their cells, so that their pages and views no
longer show the grid as blocks the ground does not hold: the deposit maps (50 m cells, each the
centre of a 250 m window) and the geochemical zonation's surfaces (kriged on cells a quarter of
the station spacing), and the same day the continuous geophysical grids, the magnetic fields
and their transforms (``magnetic_grids``), which are interpolated surfaces already. Each such
grid's raster is kept in its package beside the drawing: its cells are the values, and every
number a product quotes is read from them.

How a grid is drawn (:func:`fine`). Each cell is split into ``factor`` by ``factor`` squares,
each drawn at the bilinear interpolation of the four cell centres around it (Press et al. 2007,
Numerical Recipes, section 3.6), its weights taken over those of the four centres that hold a
value. Between four mapped centres that is bilinear interpolation; along the edge of the mapped
cells it runs in line with the edge centres, and in a corner it is the corner cell's own value,
so the drawing reaches the edge of the mapped cells without a step. A diagonal centre is used
only where one of the two centres beside it is mapped as well, so nothing is drawn across the
corner of two unmapped cells, and a square in an unmapped cell is blank. Every drawn value lies
between the values of the cells around it: each peak and low drawn is a cell's own.

How a grid is contoured (:func:`contour_lines`, :func:`band`, :func:`leading`). A line crosses a
side between two cell centres where linear interpolation between them reaches its level, the
marching-squares contouring of a gridded surface (Watson 1992, Contouring), as ``contourpy``
draws it. A square of four centres one of which is unmapped is contoured on the triangle of the
other three, and a square with two unmapped centres not at all, so no line enters an unmapped
cell and the lines stop at the outermost mapped centres, half a cell inside the drawn edge.

The levels and their reasons are the processing standard's (``map_display``, read by
:func:`display_standard`).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "STANDARD_KEY",
    "Contour",
    "MapDisplay",
    "band",
    "centre_axes",
    "contour_lines",
    "display_standard",
    "fine",
    "grid_levels",
    "leading",
    "nice_interval",
    "outline_layer",
]

#: The section of the processing standard holding the levels and rules.
STANDARD_KEY = "map_display"
#: The 3-D view draws contours as ribbons this share of its outlines' width, and the edges of
#: areas drawn between cell centres a little wider: contours lie many to a ground image, and at
#: the outlines' width they bury the image they contour (Nudengiin Khar's reduced to the pole,
#: 2 December 2026). Presentation only.
CONTOUR_LINE_WIDTH = 0.35
AREA_LINE_WIDTH = 0.6


class _Block(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DepositLevels(_Block):
    """The levels each deposit model's maps are contoured at."""

    #: Relative weights, between zero and one.
    weight_levels: tuple[float, ...] = Field(min_length=1)
    #: Bayes factors against barren ground, each greater than one; contoured at their log10.
    factor_levels: tuple[float, ...] = Field(min_length=1)


class ZonationLevels(_Block):
    """The levels a zonation's surfaces are contoured at."""

    #: Quantiles of a P50 surface's own mapped cells.
    cell_quantiles: tuple[float, ...] = Field(min_length=1)
    #: Fixed levels of the proximity index, beside its ``cell_quantiles`` above the median.
    index_levels: tuple[float, ...] = Field(min_length=1)
    #: Levels of an exceedance probability.
    probability_levels: tuple[float, ...] = Field(min_length=1)


class GridIntervals(_Block):
    """How a continuous geophysical grid's contour interval is chosen."""

    #: The steps of one decade an interval is chosen from.
    interval_steps: tuple[float, ...] = Field(min_length=1)
    #: The most intervals the grid's colour stretch may span.
    most_intervals: int = Field(ge=2)
    #: Every this many intervals a line is an index contour, drawn heavier and labelled; beyond
    #: the colour stretch only index contours are drawn.
    index_every: int = Field(ge=2)
    #: The 3-D view's lines are simplified within this share of a cell (Douglas-Peucker).
    scene_simplify_cells: float = Field(ge=0.0, le=1.0)


class MapDisplay(_Block):
    """The processing standard's rules for drawing grids between their cell centres."""

    interpolation: str
    subdivision_max: int = Field(ge=1)
    deposit_maps: DepositLevels
    zonation: ZonationLevels
    continuous_grids: GridIntervals


@cache
def display_standard() -> MapDisplay:
    """The processing standard's ``map_display`` section as shipped with the code."""

    from mining_pipeline.core.processing_standard import processing_standard

    return MapDisplay.model_validate(processing_standard()[STANDARD_KEY]["specification"])


@dataclass(frozen=True)
class Contour:
    """The lines (or, for :func:`band`, the area) of one level of a grid."""

    level: float
    geometry: Any


def centre_axes(shape: tuple[int, int], transform) -> tuple[np.ndarray, np.ndarray]:
    """The eastings of a grid's columns and the northings of its rows, at their centres, row 0
    first, on a north-up ``transform``."""

    rows, columns = shape
    x = transform.c + (np.arange(columns) + 0.5) * transform.a
    y = transform.f + (np.arange(rows) + 0.5) * transform.e
    return x, y


def fine(values, factor: int, *, log: bool = False) -> np.ndarray:
    """``values`` drawn between their cell centres on squares ``factor`` to a cell side.

    Each square takes the bilinear weights of the four centres around it over those that hold a
    value (a diagonal centre counting only where one of the two centres beside it holds one);
    a square in a cell holding no value is NaN. With ``log`` the values are interpolated as
    their log10 (a field drawn on a logarithmic scale), a value not above zero counting as
    none. At an odd ``factor`` the middle square of a cell is that cell's own value.
    """

    if int(factor) != factor or factor < 1:
        raise ValueError("a cell is split into a whole number of squares, at least one")
    factor = int(factor)
    values = np.asarray(values, dtype=float)
    if values.ndim != 2:
        raise ValueError("a grid to draw between its centres has rows and columns")
    if log:
        with np.errstate(divide="ignore", invalid="ignore"):
            field = np.where(values > 0, np.log10(np.where(values > 0, values, 1.0)), np.nan)
    else:
        field = values
    if factor == 1:
        return np.where(np.isfinite(field), values, np.nan)
    rows, columns = field.shape
    padded = np.pad(field, 1, constant_values=np.nan)
    known = np.isfinite(padded)
    filled = np.where(known, padded, 0.0)

    def at(dy: int, dx: int, array):
        return array[1 + dy : 1 + dy + rows, 1 + dx : 1 + dx + columns]

    own = at(0, 0, known)
    out = np.full((rows * factor, columns * factor), np.nan)
    offsets = (np.arange(factor) + 0.5) / factor - 0.5
    for a, ty in enumerate(offsets):
        dy, wy = (1 if ty > 0 else -1), abs(float(ty))
        for b, tx in enumerate(offsets):
            dx, wx = (1 if tx > 0 else -1), abs(float(tx))
            beside = at(dy, 0, known) | at(0, dx, known)
            total = np.zeros((rows, columns))
            weight = np.zeros((rows, columns))
            # The extremes of the centres used, which the drawing may not pass by rounding.
            lowest = np.full((rows, columns), np.inf)
            highest = np.full((rows, columns), -np.inf)
            for sy, sx, share, usable in (
                (0, 0, (1 - wy) * (1 - wx), at(0, 0, known)),
                (dy, 0, wy * (1 - wx), at(dy, 0, known)),
                (0, dx, (1 - wy) * wx, at(0, dx, known)),
                (dy, dx, wy * wx, at(dy, dx, known) & beside),
            ):
                if share == 0.0:
                    continue
                total += np.where(usable, share * at(sy, sx, filled), 0.0)
                weight += np.where(usable, share, 0.0)
                lowest = np.where(usable, np.minimum(lowest, at(sy, sx, filled)), lowest)
                highest = np.where(usable, np.maximum(highest, at(sy, sx, filled)), highest)
            with np.errstate(divide="ignore", invalid="ignore"):
                mean = np.clip(total / weight, lowest, highest)
                drawn = np.where(own & (weight > 0), mean, np.nan)
            out[a::factor, b::factor] = drawn
    if log:
        with np.errstate(over="ignore"):
            return np.power(10.0, out)
    return out


def _generator(values, transform, *, log: bool = False):
    """The contour generator of ``values`` (row 0 first) at their cell centres, or ``None``
    where the grid is too small to contour."""

    import contourpy

    values = np.asarray(values, dtype=float)
    if values.ndim != 2 or min(values.shape) < 2:
        return None
    if log:
        with np.errstate(divide="ignore", invalid="ignore"):
            values = np.where(values > 0, np.log10(np.where(values > 0, values, 1.0)), np.nan)
    x, y = centre_axes(values.shape, transform)
    if y[0] > y[-1]:
        values, y = values[::-1], y[::-1]
    if x[0] > x[-1]:
        values, x = values[:, ::-1], x[::-1]
    if not np.isfinite(values).any():
        return None
    return contourpy.contour_generator(
        x,
        y,
        np.ma.masked_invalid(values),
        name="serial",
        corner_mask=True,
        line_type="Separate",
        fill_type="OuterOffset",
    )


def contour_lines(
    values, transform, levels: Sequence[float], *, log: bool = False
) -> list[Contour]:
    """The lines of ``values`` at each of ``levels`` (in the values' own unit; with ``log``
    contoured on their log10), between cell centres and never into an unmapped cell; a level the
    grid does not cross gives no :class:`Contour`."""

    from shapely.geometry import LineString, MultiLineString

    generator = _generator(values, transform, log=log)
    if generator is None:
        return []
    found = []
    for level in levels:
        at = math.log10(level) if log else float(level)
        if log and level <= 0:
            continue
        parts = [
            LineString(points)
            for points in generator.lines(at)
            if len(points) > 1 and np.ptp(points, axis=0).any()
        ]
        if parts:
            found.append(Contour(float(level), MultiLineString(parts)))
    return found


def band(values, transform, lower: float, upper: float = math.inf, *, log: bool = False):
    """The ground where ``values``, interpolated between cell centres, lie at or above ``lower``
    and below ``upper``, as one (Multi)Polygon, empty where there is none."""

    import shapely
    from shapely.geometry import Polygon

    generator = _generator(values, transform, log=log)
    if generator is None:
        return Polygon()
    if log:
        lower = math.log10(lower) if lower > 0 else -math.inf
        upper = math.log10(upper) if upper > 0 and math.isfinite(upper) else upper
    finite = np.asarray(values, dtype=float)
    finite = finite[np.isfinite(finite)]
    low = float(lower) if math.isfinite(lower) else float(np.min(finite)) - 1.0
    parts = []
    points, offsets = generator.filled(low, float(upper))
    for vertices, rings in zip(points, offsets, strict=True):
        loops = [vertices[start:end] for start, end in zip(rings[:-1], rings[1:], strict=True)]
        polygon = Polygon(loops[0], loops[1:])
        if not polygon.is_empty and polygon.area > 0:
            parts.append(polygon if polygon.is_valid else shapely.make_valid(polygon))
    if not parts:
        return Polygon()
    return shapely.union_all(parts)


def leading(stack, transform) -> list[Any]:
    """Where each layer of ``stack`` (layers by rows by columns) is the largest, each layer's
    values interpolated between cell centres: for each layer the ground where it is above every
    layer before it and at least every layer after it, so two neighbouring layers share the line
    where their interpolated values are equal and ground where they tie goes to the earlier, as
    ``numpy.argmax`` gives it. A cell where any layer is NaN takes part in none."""

    import shapely
    from shapely.geometry import Polygon

    stack = np.asarray(stack, dtype=float)
    unknown = ~np.isfinite(stack).all(axis=0)
    finite = stack[np.isfinite(stack)]
    # Equal up to rounding: a difference this small is a tie.
    tie = 1e-12 * max(1.0, float(np.abs(finite).max()) if finite.size else 1.0)
    regions = []
    for first in range(len(stack)):
        region = None
        for other in range(len(stack)):
            if other == first:
                continue
            difference = np.where(unknown, np.nan, stack[first] - stack[other])
            # A filled contour holds the values above its lower level, so the earlier layer's
            # band starts just below zero and takes the ties.
            ahead = band(difference, transform, -tie if other > first else tie)
            region = ahead if region is None else shapely.intersection(region, ahead)
            if region.is_empty:
                break
        if region is None:
            region = band(np.where(unknown, np.nan, stack[first]), transform, -math.inf)
        regions.append(Polygon() if region.is_empty else _polygons(region))
    return regions


def _polygons(geometry):
    """The polygonal part of ``geometry``: an intersection of areas may leave lines and points
    where they touch."""

    import shapely
    from shapely.geometry import MultiPolygon, Polygon

    if isinstance(geometry, Polygon | MultiPolygon):
        return geometry
    parts = [
        part for part in getattr(geometry, "geoms", []) if isinstance(part, Polygon | MultiPolygon)
    ]
    return shapely.union_all(parts) if parts else Polygon()


def outline_layer(
    name: str,
    entries: Sequence[tuple[str, str, str, Any]],
    *,
    simplify_m: float = 0.0,
    line_width: float = CONTOUR_LINE_WIDTH,
) -> dict[str, Any] | None:
    """A 3-D view outline layer (``scene_compose`` rings draped on the ground) of contours or
    areas drawn between cell centres: each entry (key, label, colour as hex, geometry) a class
    of its legend, its lines (a polygon's rings) the layer's rings, each simplified within
    ``simplify_m`` where that is above zero and its points rounded to the centimetre, drawn as
    ribbons ``line_width`` of the page's outline width. Hidden when the page opens; ``None`` where
    no entry draws a line."""

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.scene_compose import outline_rings

    classes = []
    rings = []
    for key, label, colour, geometry in entries:
        if geometry is None or geometry.is_empty:
            continue
        if simplify_m > 0:
            geometry = geometry.simplify(simplify_m, preserve_topology=False)
        drawn = [
            [[round(float(x), 2), round(float(y), 2)] for x, y in ring]
            for ring in outline_rings(geometry)
            if len(ring) > 1
        ]
        if not drawn:
            continue
        classes.append(
            {
                "key": key,
                "label": label,
                "colour": list(color_ramps.hex_to_rgb(colour)),
                "count": len(drawn),
            }
        )
        rings += [{"pts": points, "cls": key} for points in drawn]
    if not rings:
        return None
    return {
        "name": name,
        "title": name,
        "role": "interpretation",
        "classes": classes,
        "rings": rings,
        "line_width": float(line_width),
        "visible_default": False,
    }


def nice_interval(low: float, high: float, rule: GridIntervals | None = None) -> float | None:
    """The contour interval of a grid stretched from ``low`` to ``high``: the smallest of the
    rule's steps in any decade that spans the stretch in at most its ``most_intervals``;
    ``None`` for an empty stretch."""

    rule = rule or display_standard().continuous_grids
    span = float(high) - float(low)
    if not (math.isfinite(span) and span > 0):
        return None
    least = span / rule.most_intervals
    decade = 10.0 ** math.floor(math.log10(least))
    for scale in (decade, decade * 10.0):
        for step in sorted(rule.interval_steps):
            if step * scale >= least * (1 - 1e-12):
                return float(step * scale)
    return float(10.0 * decade * max(rule.interval_steps))


@dataclass(frozen=True)
class GridLevels:
    """The levels a continuous grid is contoured at: each level with whether it is an index
    contour, the interval within the colour stretch and the interval beyond it."""

    levels: tuple[float, ...]
    index: tuple[bool, ...]
    interval: float | None
    outer_interval: float | None


def grid_levels(values, low: float, high: float, rule: GridIntervals | None = None) -> GridLevels:
    """The levels a continuous grid is contoured at, by the processing standard's rule: every
    :func:`nice_interval` within the colour stretch (``low`` to ``high``), every
    ``index_every``-th of them, counted from zero, an index contour; beyond the stretch, out to
    the grid's own extremes, only index contours, every ``index_every`` intervals or every
    :func:`nice_interval` of the grid's whole range where that is wider. None where the stretch
    or the grid is empty."""

    rule = rule or display_standard().continuous_grids
    interval = nice_interval(low, high, rule)
    finite = np.asarray(values, dtype=float)
    finite = finite[np.isfinite(finite)]
    if interval is None or not finite.size:
        return GridLevels((), (), interval, None)
    lowest, highest = float(finite.min()), float(finite.max())
    outer = max(interval * rule.index_every, nice_interval(lowest, highest, rule) or 0.0)
    # Rounded to the interval's own precision, so a level reads 0.3, not 0.30000000000000004.
    digits = max(0, -math.floor(math.log10(interval)) + 3)
    found: dict[float, bool] = {}
    start, stop = max(low, lowest), min(high, highest)
    for step in range(math.ceil(start / interval - 1e-9), math.floor(stop / interval + 1e-9) + 1):
        found[round(step * interval, digits)] = step % rule.index_every == 0
    for step in range(math.ceil(lowest / outer - 1e-9), math.floor(highest / outer + 1e-9) + 1):
        level = round(step * outer, digits)
        if level < low or level > high:
            found[level] = True
    ordered = sorted(found)
    return GridLevels(tuple(ordered), tuple(found[level] for level in ordered), interval, outer)
