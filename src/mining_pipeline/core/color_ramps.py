"""Colour ramps shared by every map product, so one value reads as one colour everywhere.

A ramp is a tuple of ``(position, "#rrggbb")`` stops over 0-1. QGIS interpolates the same
stops in its raster shader, and the PDF renderer samples them through :func:`sample`, so a
score printed on paper and a pixel hovered in QGIS agree.
"""

from __future__ import annotations

import math

RGB = tuple[float, float, float]
Stop = tuple[float, str]

RAMPS: dict[str, tuple[Stop, ...]] = {
    # Low ground green through dry tan to bare rock and ridge.
    "terrain": (
        (0.0, "#1a4f2a"),
        (0.3, "#7fa653"),
        (0.55, "#d8c98a"),
        (0.8, "#9c6b3f"),
        (1.0, "#f2efe9"),
    ),
    # Flat to steep. Steep ground is where structure crops out, so it must read loudest.
    "slope": (
        (0.0, "#ffffcc"),
        (0.25, "#fed976"),
        (0.5, "#fd8d3c"),
        (0.75, "#e31a1c"),
        (1.0, "#800026"),
    ),
    # Signed residuals - white at zero, so a hollow and a rise are told apart at a glance.
    "diverging": (
        (0.0, "#2166ac"),
        (0.25, "#92c5de"),
        (0.5, "#f7f7f7"),
        (0.75, "#f4a582"),
        (1.0, "#b2182b"),
    ),
    # Magnitude with no sign.
    "intensity": (
        (0.0, "#440154"),
        (0.25, "#3b528b"),
        (0.5, "#21918c"),
        (0.75, "#5ec962"),
        (1.0, "#fde725"),
    ),
    # Compass direction: the ends must meet, or north reads as two different colours.
    "aspect": (
        (0.0, "#e41a1c"),
        (0.25, "#a6d854"),
        (0.5, "#1fbfc3"),
        (0.75, "#3b6fd4"),
        (1.0, "#e41a1c"),
    ),
    # Height above ground.
    "height": (
        (0.0, "#ffffe5"),
        (0.3, "#d9f0a3"),
        (0.6, "#78c679"),
        (0.85, "#238443"),
        (1.0, "#004529"),
    ),
    # Fixed 0-100 prospectivity score: Google's Turbo rainbow sampled every 5 points. Blue is
    # low and red is high, the perceived step per 5 points is close to even along the whole
    # ramp, and the same score is the same colour on every licence and in every product.
    "prospect_score": (
        (0.00, "#30123b"),
        (0.05, "#3d358b"),
        (0.10, "#4559cb"),
        (0.15, "#477bf2"),
        (0.20, "#3e9bfe"),
        (0.25, "#28bceb"),
        (0.30, "#19d5cd"),
        (0.35, "#20eaac"),
        (0.40, "#46f884"),
        (0.45, "#79fe59"),
        (0.50, "#a4fc3c"),
        (0.55, "#c3f134"),
        (0.60, "#e1dd37"),
        (0.65, "#f6c33a"),
        (0.70, "#fea431"),
        (0.75, "#fb7e21"),
        (0.80, "#f05b12"),
        (0.85, "#dd3d08"),
        (0.90, "#c32503"),
        (0.95, "#a11201"),
        (1.00, "#7a0403"),
    ),
    # Number of independent, spatially local evidence criteria at a cell. Kept visually
    # distinct from the score ramp because breadth and weighted prospectivity are not the same.
    "evidence_breadth": (
        (0.0, "#3b0f70"),
        (0.25, "#5c53a5"),
        (0.5, "#2f9eb3"),
        (0.75, "#55c667"),
        (1.0, "#fde725"),
    ),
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
