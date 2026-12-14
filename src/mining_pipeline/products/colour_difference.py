"""Colour differences as a reader sees them: CIE L*a*b* (D65) of sRGB colours, the CIEDE2000
difference between them, and the colour nearest a given one that lies far enough from a set of
colours taken (:func:`distinct_colour`), with which a geological map's unit given another unit's
colour is set apart (``geology_map.unit_colours``, at ``color_ramps.GEOLOGY_DISTINCT``).
Computed in NumPy, so the products need no colour-science library at run time.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

from mining_pipeline.products import color_ramps

__all__ = ["ciede2000", "distinct_colour", "lab"]

#: The sRGB levels :func:`distinct_colour` searches, every fourth level and full intensity.
_SEARCH_LEVELS = np.unique(np.append(np.arange(0, 256, 4), 255))


def lab(colours) -> np.ndarray:
    """CIE L*a*b* (D65, 2 degree observer) of hex colours or of sRGB triples from 0 to 1, one
    row each."""

    rgb = np.asarray(
        [
            color_ramps.hex_to_rgb(colour) if isinstance(colour, str) else colour
            for colour in colours
        ],
        float,
    ).reshape(-1, 3)
    linear = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    to_xyz = np.array(
        [[0.412453, 0.357580, 0.180423], [0.212671, 0.715160, 0.072169],
         [0.019334, 0.119193, 0.950227]]
    )  # fmt: skip
    scaled = linear @ to_xyz.T / np.array([0.95047, 1.0, 1.08883])
    edge = (6 / 29) ** 3
    f = np.where(scaled > edge, np.cbrt(scaled), scaled / (3 * (6 / 29) ** 2) + 4 / 29)
    return np.stack(
        [116 * f[:, 1] - 16, 500 * (f[:, 0] - f[:, 1]), 200 * (f[:, 1] - f[:, 2])], axis=1
    )


def ciede2000(first: np.ndarray, second: np.ndarray) -> np.ndarray:
    """CIEDE2000 colour differences between rows of L*a*b* (:func:`lab`), broadcast against
    each other, after Sharma, Wu and Dalal (2005, Color Research and Application 30(1), 21-30)
    with the weights kL = kC = kH = 1."""

    first, second = np.broadcast_arrays(np.asarray(first, float), np.asarray(second, float))
    l1, a1, b1 = np.moveaxis(first, -1, 0)
    l2, a2, b2 = np.moveaxis(second, -1, 0)
    chroma = (np.hypot(a1, b1) + np.hypot(a2, b2)) / 2
    g = 0.5 * (1 - np.sqrt(chroma**7 / (chroma**7 + 25.0**7)))
    a1, a2 = (1 + g) * a1, (1 + g) * a2
    c1, c2 = np.hypot(a1, b1), np.hypot(a2, b2)
    h1 = np.degrees(np.arctan2(b1, a1)) % 360
    h2 = np.degrees(np.arctan2(b2, a2)) % 360
    achromatic = c1 * c2 == 0
    turn = h2 - h1
    turn = np.where(turn > 180, turn - 360, np.where(turn < -180, turn + 360, turn))
    turn = np.where(achromatic, 0.0, turn)
    hue_difference = 2 * np.sqrt(c1 * c2) * np.sin(np.radians(turn) / 2)
    lightness = (l1 + l2) / 2
    chroma = (c1 + c2) / 2
    total = h1 + h2
    hue = np.where(
        achromatic,
        total,
        np.where(
            np.abs(h1 - h2) <= 180, total / 2, np.where(total < 360, total + 360, total - 360) / 2
        ),
    )
    t = (
        1
        - 0.17 * np.cos(np.radians(hue - 30))
        + 0.24 * np.cos(np.radians(2 * hue))
        + 0.32 * np.cos(np.radians(3 * hue + 6))
        - 0.20 * np.cos(np.radians(4 * hue - 63))
    )
    rotation = 30 * np.exp(-(((hue - 275) / 25) ** 2))
    r_c = 2 * np.sqrt(chroma**7 / (chroma**7 + 25.0**7))
    s_l = 1 + 0.015 * (lightness - 50) ** 2 / np.sqrt(20 + (lightness - 50) ** 2)
    s_c = 1 + 0.045 * chroma
    s_h = 1 + 0.015 * chroma * t
    r_t = -np.sin(np.radians(2 * rotation)) * r_c
    dl, dc, dh = (l2 - l1) / s_l, (c2 - c1) / s_c, hue_difference / s_h
    return np.sqrt(dl**2 + dc**2 + dh**2 + r_t * dc * dh)


@lru_cache(maxsize=1)
def _search_grid() -> tuple[tuple[str, ...], np.ndarray]:
    """Every colour :func:`distinct_colour` may choose, as hex and as L*a*b*."""

    red, green, blue = np.meshgrid(_SEARCH_LEVELS, _SEARCH_LEVELS, _SEARCH_LEVELS, indexing="ij")
    triples = np.stack([red.ravel(), green.ravel(), blue.ravel()], axis=1)
    names = tuple("#{:02x}{:02x}{:02x}".format(*triple) for triple in triples)
    return names, lab(triples / 255.0)


def distinct_colour(colour: str, taken, *, distance: float) -> str:
    """The colour nearest ``colour`` (CIEDE2000) that lies ``distance`` or more from every colour
    in ``taken``, searched over sRGB at every fourth level; of two as near, the lower hex. It
    stays as close to the source map's colour as the other colours allow."""

    names, grid = _search_grid()
    used = lab(sorted({str(item).lower() for item in taken}))
    order = np.lexsort((np.arange(len(names)), ciede2000(grid, lab([colour]))))
    for start in range(0, len(order), 4096):
        chunk = order[start : start + 4096]
        far = (ciede2000(grid[chunk, None, :], used[None, :, :]) >= distance).all(axis=1)
        if far.any():
            return names[chunk[int(np.argmax(far))]]
    raise ValueError(f"no colour lies {distance} CIEDE2000 from every one of {sorted(taken)}")
