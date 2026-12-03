"""A continuous grid as the 3-D view draws it: from its values, interpolated between its cell
centres, coloured through its palette and contoured where it is drawn.

On 3 December 2026 the owner reported that the view's magnetic grids read as pictures, not as the
continuous surfaces agreed on 2 December (``between_centres``). Each was a coloured image of its
cells which the graphics card magnified: its colours were blended between pixels in red, green and
blue, which across a rainbow palette makes colours the palette does not hold; its edge stepped
cell by cell; and its contours were a layer of ribbons apart from it. A surface
(``image_kinds.ImageKind.SURFACE``: the magnetic grids, the zonation's surfaces and the deposit
maps' continuous maps) therefore reaches the page as its values and the way to draw them, not as
colours:

- its cells' values (``scene_values.value_grid``: 16-bit steps over the grid's own range, of the
  log10 where its scale is logarithmic, ``NO_VALUE`` where a cell has none), which the status bar
  reads too;
- its palette as a table of ``RAMP_SIZE`` colours sampled evenly from the palette's start to its
  end, and its colour stretch (normalisation, least and greatest value);
- the levels its sheets contour it at, and how its sheets draw them (:class:`DrapeContours`).

The page (``viewer/scene_value_drape.ts``) interpolates the value at each screen pixel
bilinearly between the four cell centres around it, by the rule the sheets draw with
(``between_centres.fine``: the weights of the centres holding a value, a diagonal centre counted
only beside a mapped one), and only then colours it through the table. Mapping the colour after
interpolating the value keeps every colour drawn on the palette: it is the "interpolate scalars
before mapping" of scientific visualisation (Schroeder, Martin and Lorensen 2006, The
Visualization Toolkit, 4th edition, Kitware, chapter 6), where interpolating colours instead
blends them through colours the map does not hold (Moreland 2009, Diverging Color Maps for
Scientific Visualization, ISVC 2009, LNCS 5876). A cell centre is drawn in its own cell's colour
exactly, and nothing is drawn beyond the mapped cells: their edge is where the cells' validity,
interpolated the same way, falls to one half, half way between a mapped and an unmapped centre,
so it runs across the corners of the cell staircase. The contours are drawn by the same shader
where the interpolated value crosses each level, only within the mapped centres (on the triangle
of three where the fourth is unmapped, as ``contourpy`` contours them on the sheets), each line a
constant width on the screen measured with the value's screen-space derivatives
(OES_standard_derivatives) and anti-aliased over one pixel (Gustavson 2012, Procedural Textures
in GLSL, in Cozzi and Riccio, OpenGL Insights, CRC Press, chapter 7).

The steps resolve far finer than the palette: a grid's range is cut into 65,534 steps (of its
log10 on a logarithmic scale), so a step is 1/65,534 of the grid's whole range, while the
palette's table holds 256 colours across the colour stretch (``quantisation_share``). Nudengiin
Khar's surfaces of 3 December 2026 hold between 39 steps (the first vertical derivative, whose
range is 6.6 times its colour stretch) and 790 steps (a deposit model's relative weight) within
one colour of the table, so no step of the values shows as a step of colour.
"""

from __future__ import annotations

import base64
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.products import color_ramps
from mining_pipeline.products.image_kinds import ImageKind
from mining_pipeline.products.scene_values import value_grid

__all__ = [
    "MOST_LEVELS",
    "RAMP_SIZE",
    "DrapeContours",
    "drape_summary",
    "quantisation_share",
    "ramp_bytes",
    "surface_drape",
]

#: The colours of the palette's table: as many as a ground image's colours have levels.
RAMP_SIZE = 256
#: The most levels the page contours a surface at (the shader holds them in one array); a grid
#: whose sheets contour it at more is drawn without its contours, which its outline layer keeps.
MOST_LEVELS = 32
#: The normalisations the page draws from values: linear (``symmetric`` is linear about zero) and
#: logarithmic, drawn in the log10 its steps are cut in.
DRAWN_NORMALIZATIONS = ("linear", "symmetric", "log")


@dataclass(frozen=True)
class DrapeContours:
    """The contours the page draws over a surface, as its sheets draw them: each level (in the
    grid's own unit) and whether it is drawn heavier (an index contour, or a sheet's strongest
    level), each line in ``colour`` (``heavier_colour`` for a heavier one) where ``colouring`` is
    ``fixed``, or in the colour its level takes on the grid's palette where it is ``scale``, over
    a ``halo`` where one is given, dashed below ``dashed_below`` or everywhere where ``dashed``.
    ``interval``, ``heavier_interval`` and ``outer_interval`` (beyond the colour stretch) are the
    spacings of evenly spaced levels and ``unit`` their unit as the sheets write it after a
    number; the legend states them."""

    levels: tuple[float, ...]
    heavier: tuple[bool, ...]
    colouring: str = "fixed"
    colour: str = "#3d3d3d"
    heavier_colour: str = "#111111"
    halo: str | None = None
    dashed_below: float | None = None
    dashed: bool = False
    interval: float | None = None
    heavier_interval: float | None = None
    outer_interval: float | None = None
    unit: str = ""

    def __post_init__(self):
        if len(self.levels) != len(self.heavier):
            raise ValueError("each contour level says whether it is drawn heavier")
        if self.colouring not in ("fixed", "scale"):
            raise ValueError("contours are drawn in fixed colours or their levels' colours")
        if not all(math.isfinite(level) for level in self.levels):
            raise ValueError("contour levels are finite")

    def record(self, *, log: bool) -> dict[str, Any] | None:
        """The page's record of the contours, the levels in order; ``None`` where there are none
        or more than the page holds. On a logarithmic scale a level not above zero has no line."""

        pairs = sorted(
            (float(level), bool(heavier))
            for level, heavier in zip(self.levels, self.heavier, strict=True)
            if not log or level > 0
        )
        if not pairs or len(pairs) > MOST_LEVELS:
            return None
        return {
            "levels": [level for level, _ in pairs],
            "heavier": [heavier for _, heavier in pairs],
            "colouring": self.colouring,
            "colour": list(color_ramps.hex_to_rgb(self.colour)),
            "heavier_colour": list(color_ramps.hex_to_rgb(self.heavier_colour)),
            "halo": list(color_ramps.hex_to_rgb(self.halo)) if self.halo else None,
            "dashed_below": self.dashed_below,
            "dashed": bool(self.dashed),
            "interval": self.interval,
            "heavier_interval": self.heavier_interval,
            "outer_interval": self.outer_interval,
            "unit": self.unit,
        }


def ramp_bytes(palette: str) -> bytes:
    """The palette as ``RAMP_SIZE`` red, green and blue bytes, sampled evenly from its start to
    its end (``color_ramps.lut``); the page interpolates linearly between them."""

    return color_ramps.lut(palette, RAMP_SIZE).astype(np.uint8).tobytes()


def quantisation_share(step: float, normalization: str, minimum: float, maximum: float) -> float:
    """How much of one colour of the palette's table one ``step`` of a value grid spans: the
    step over the colour stretch (``minimum`` to ``maximum`` under ``normalization``) divided by
    the table's ``RAMP_SIZE`` - 1 steps, in the space the steps are cut in (log10 for a
    logarithmic scale)."""

    if normalization == "log":
        span = math.log10(maximum) - math.log10(minimum)
    else:
        span = maximum - minimum
    return float(step) / (span / (RAMP_SIZE - 1))


def surface_drape(
    values,
    extent,
    scale: color_ramps.ColorScale,
    *,
    contours: DrapeContours | None = None,
    key: str | None = None,
) -> dict[str, Any]:
    """A surface's own fields as a ground image: ``values`` (north row first, one cell a pixel,
    NaN where a cell has none) over ``extent`` (west, south, east, north), drawn by the page on
    ``scale`` between the cell centres with ``contours``; ``key`` names it for the outline layer
    of its contours (``contours_of``), which the page leaves undrawn while it draws them itself.

    The record carries no picture: the page colours the values itself. A grid whose values would
    not fit one of the page's assets, or on a scale the page does not draw from values, is a
    coloured image as before (``scene_compose.ground_image``), magnified linearly."""

    from mining_pipeline.products.scene_compose import ground_image

    grid = np.asarray(values, dtype=float)
    log = scale.normalization == "log"
    record = (
        value_grid(grid, scale.unit, space="log10" if log else "linear")
        if scale.normalization in DRAWN_NORMALIZATIONS
        else None
    )
    if record is None:
        return ground_image(
            color_ramps.colourize(grid, scale),
            extent,
            kind=ImageKind.SURFACE,
            values=grid,
            unit=scale.unit,
        )
    height, width = grid.shape
    west, south, east, north = (float(value) for value in extent)
    drape: dict[str, Any] = {
        "palette": color_ramps.PALETTE_NAMES[scale.palette],
        "ramp": base64.b64encode(ramp_bytes(scale.palette)).decode("ascii"),
        "normalization": scale.normalization,
        "minimum": float(scale.minimum),
        "maximum": float(scale.maximum),
    }
    drawn = contours.record(log=log) if contours is not None else None
    if drawn is not None:
        drape["contours"] = drawn
    if key:
        drape["key"] = str(key)
    return {
        "pixels": [int(width), int(height)],
        "cell_m": [(east - west) / width, (north - south) / height],
        "image_kind": ImageKind.SURFACE.value,
        "interpolation": ImageKind.SURFACE.texture_filter,
        "classes": False,
        "values": record,
        "value_drape": drape,
    }


def drape_summary(drape: dict[str, Any]) -> dict[str, Any] | None:
    """What the scene's facts say of how the page draws a ground image from its values: its
    palette, normalisation and stretch, the step of its values as a share of one colour of the
    palette's table, and its contours' levels; ``None`` for an image drawn from its colours."""

    record = drape.get("value_drape")
    values = drape.get("values")
    if not isinstance(record, dict) or not isinstance(values, dict):
        return None
    contours = record.get("contours") or {}
    return {
        "palette": record["palette"],
        "normalization": record["normalization"],
        "minimum": record["minimum"],
        "maximum": record["maximum"],
        "step_share_of_a_colour": quantisation_share(
            values["step"], record["normalization"], record["minimum"], record["maximum"]
        ),
        "contour_levels": list(contours.get("levels") or []),
    }
