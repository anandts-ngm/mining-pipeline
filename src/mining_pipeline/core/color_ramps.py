"""The pipeline's colour standard: one ramp per kind of quantity, shared by every product.

Rasters are coloured by what they mean, not by which phase drew them:

* ``spectral`` - any unsigned low-to-high quantity: total magnetic intensity and its
  derivatives, analytic signal, prospectivity scores, evidence breadth, element concentrations,
  alteration ratios, slope, canopy height. This is the classic geophysics rainbow - the default
  magnetics colour table in Geosoft Oasis montaj, and the convention on Geoscience Australia and
  USGS survey sheets: cold blues for the lows, green and yellow through the middle, red for the
  highs, and magenta reserved for the peaks beyond red. A rainbow spends more distinguishable
  hues across the range than a one- or two-hue ramp, so a weak anomaly and a strong one can both
  be read from the same sheet, and blue-to-red matches how people already read low and high.
* ``diverging`` - signed quantities with a meaningful zero: residuals, reduced-to-pole fields,
  tilt and vertical derivatives. White at zero, so a hollow and a rise are told apart.
* ``terrain`` - elevation, in hypsometric tints.
* ``aspect`` - compass direction, on a hue wheel whose ends meet.
* Shaded relief and single-band imagery stay greyscale (``qgis_project.gray_style``).

A ramp is a tuple of ``(position, "#rrggbb")`` stops over 0-1. QGIS interpolates the same stops
in its raster shader, the PDF renderers sample them through :func:`sample` and :func:`lut`, so a
value printed on paper and a pixel hovered in QGIS agree, on every licence.
"""

from __future__ import annotations

import math

RGB = tuple[float, float, float]
Stop = tuple[float, str]

RAMPS: dict[str, tuple[Stop, ...]] = {
    # The geophysics rainbow. Eight equally spaced stops: indigo, blue, teal, green, yellow,
    # orange, red, magenta. Where a stretch is fixed (a 0-100 score) the top seventh is the
    # magenta "beyond red" band; where it is data-driven (a 2-98 percentile TMI stretch) the
    # peaks above the stretch clip into it.
    "spectral": (
        (0.0, "#210d70"),
        (1 / 7, "#1c5cc2"),
        (2 / 7, "#29adb8"),
        (3 / 7, "#5ccc59"),
        (4 / 7, "#d9e033"),
        (5 / 7, "#f58c1c"),
        (6 / 7, "#d92121"),
        (1.0, "#b826a1"),
    ),
    # Signed values - white at zero, deep blue and deep red at the symmetric limits.
    "diverging": (
        (0.0, "#053061"),
        (0.25, "#6ba1d9"),
        (0.5, "#f5f5f5"),
        (0.75, "#e6856b"),
        (1.0, "#66001f"),
    ),
    # Low ground green through dry tan to bare rock and ridge.
    "terrain": (
        (0.0, "#1a4f2a"),
        (0.3, "#7fa653"),
        (0.55, "#d8c98a"),
        (0.8, "#9c6b3f"),
        (1.0, "#f2efe9"),
    ),
    # Compass direction: the ends must meet, or north reads as two different colours.
    "aspect": (
        (0.0, "#e41a1c"),
        (0.25, "#a6d854"),
        (0.5, "#1fbfc3"),
        (0.75, "#3b6fd4"),
        (1.0, "#e41a1c"),
    ),
}

#: Which ramp a kind of quantity takes. Callers that know their quantity's role can look the
#: ramp name up here instead of naming it.
ROLES: dict[str, str] = {
    "magnitude": "spectral",
    "signed": "diverging",
    "elevation": "terrain",
    "direction": "aspect",
}


def hex_to_rgb(colour: str) -> RGB:
    value = colour.lstrip("#")
    if len(value) != 6:
        raise ValueError(f"expected #rrggbb, got {colour!r}")
    return (
        int(value[0:2], 16) / 255.0,
        int(value[2:4], 16) / 255.0,
        int(value[4:6], 16) / 255.0,
    )


def rgb_to_hex(colour: RGB) -> str:
    return "#" + "".join(f"{round(max(0.0, min(1.0, channel)) * 255):02x}" for channel in colour)


def stops(ramp: str | tuple[Stop, ...]) -> tuple[Stop, ...]:
    return RAMPS[ramp] if isinstance(ramp, str) else ramp


def sample(ramp: str | tuple[Stop, ...], position: float) -> RGB:
    """Linearly interpolate the ramp at ``position`` (clamped to 0-1), as it renders in QGIS."""

    if not math.isfinite(position):
        raise ValueError("ramp position must be finite")
    table = stops(ramp)
    position = max(table[0][0], min(table[-1][0], position))
    for (left_pos, left_hex), (right_pos, right_hex) in zip(table, table[1:], strict=False):
        if position <= right_pos:
            if right_pos == left_pos:
                return hex_to_rgb(right_hex)
            weight = (position - left_pos) / (right_pos - left_pos)
            left, right = hex_to_rgb(left_hex), hex_to_rgb(right_hex)
            return (
                left[0] + (right[0] - left[0]) * weight,
                left[1] + (right[1] - left[1]) * weight,
                left[2] + (right[2] - left[2]) * weight,
            )
    return hex_to_rgb(table[-1][1])


def sample_colours(ramp: str | tuple[Stop, ...], count: int) -> tuple[RGB, ...]:
    """``count`` evenly spaced samples, for legends that draw the ramp as a bar of segments."""

    if count < 2:
        raise ValueError("a ramp bar needs at least two samples")
    return tuple(sample(ramp, index / (count - 1)) for index in range(count))


def lut(ramp: str | tuple[Stop, ...], count: int = 256):
    """The ramp as a ``(count, 3)`` uint8 lookup table, for colouring arrays pixel by pixel."""

    import numpy as np

    colours = sample_colours(ramp, count)
    return np.clip(np.round(np.asarray(colours, dtype=float) * 255.0), 0, 255).astype(np.uint8)
