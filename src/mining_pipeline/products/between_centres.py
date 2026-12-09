"""Grids drawn between the centres of their cells: a display, not values.

Every grid a product draws is drawn cell for cell (``image_kinds``), except where the owner has
agreed otherwise. On 2 December 2026 the owner agreed that grids whose cells are finer than what
they resolve are drawn between the centres of their cells on the package sheets, so that their
pages no longer show the grid as blocks the ground does not hold: the deposit maps (50 m cells,
each the centre of a 250 m window) and the geochemical zonation's surfaces (kriged on cells a
quarter of the station spacing), and the same day the continuous geophysical grids, the magnetic
fields and their transforms (``magnetic_grids``), which are interpolated surfaces already. Each
such grid's raster is kept in its package beside the drawing: its cells are the values, and
every number a product quotes is read from them. Nothing contours them: the sheets draw them as
images alone, and the 3-D view draws no outline of an interpolated field (the owner's decisions
of 9 December 2026).

How a grid is drawn (:func:`fine`). Each cell is split into ``factor`` by ``factor`` squares,
each drawn at the bilinear interpolation of the four cell centres around it (Press et al. 2007,
Numerical Recipes, section 3.6), its weights taken over those of the four centres that hold a
value. Between four mapped centres that is bilinear interpolation; along the edge of the mapped
cells it runs in line with the edge centres, and in a corner it is the corner cell's own value,
so the drawing reaches the edge of the mapped cells without a step. A diagonal centre is used
only where one of the two centres beside it is mapped as well, so nothing is drawn across the
corner of two unmapped cells, and a square in an unmapped cell is blank. Every drawn value lies
between the values of the cells around it: each peak and low drawn is a cell's own.

The rules and their reasons are the processing standard's (``map_display``, read by
:func:`display_standard`).
"""

from __future__ import annotations

from functools import cache

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

__all__ = ["STANDARD_KEY", "MapDisplay", "display_standard", "fine"]

#: The section of the processing standard holding the rules.
STANDARD_KEY = "map_display"


class MapDisplay(BaseModel):
    """The processing standard's rules for drawing grids between their cell centres."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    interpolation: str
    subdivision_max: int = Field(ge=1)


@cache
def display_standard() -> MapDisplay:
    """The processing standard's ``map_display`` section as shipped with the code."""

    from mining_pipeline.core.processing_standard import processing_standard

    return MapDisplay.model_validate(processing_standard()[STANDARD_KEY]["specification"])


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
