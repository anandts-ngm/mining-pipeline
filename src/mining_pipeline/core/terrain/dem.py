"""DEM terrain derivatives (hillshade, slope, aspect, curvature, relief, ruggedness).

Pure-numpy implementations (Horn's 3x3 method for gradients) with no heavy optional
dependency. Operators return masked arrays. Local products require a complete observed
neighborhood.
"""

from __future__ import annotations

import math

import numpy as np

_NBRS = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]


def _elevation(values: np.ndarray) -> np.ndarray:
    return np.ma.masked_invalid(np.ma.asarray(values, dtype="float64")).filled(np.nan)


def _box_sum(values: np.ndarray, radius: int) -> np.ndarray:
    padded = np.pad(values, radius, mode="constant")
    integral = np.pad(padded.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    rows, cols = values.shape
    size = 2 * radius + 1
    return (
        integral[size : size + rows, size : size + cols]
        - integral[:rows, size : size + cols]
        - integral[size : size + rows, :cols]
        + integral[:rows, :cols]
    )


def neighborhood_support(valid: np.ndarray, radius: int) -> np.ndarray:
    """Complete square support, with outside-raster cells treated as unobserved."""
    if radius < 0:
        raise ValueError("neighborhood radius must be non-negative")
    return _box_sum(np.asarray(valid, dtype=bool), radius) == (2 * radius + 1) ** 2


def _horn_gradients(z: np.ndarray, xres: float, yres: float) -> tuple[np.ndarray, np.ndarray]:
    """Horn's 3x3 gradients where the complete neighborhood is observed."""
    z = _elevation(z)
    supported = neighborhood_support(np.isfinite(z), 1)
    zp = np.pad(z, 1, mode="constant", constant_values=np.nan)
    a, b, c = zp[:-2, :-2], zp[:-2, 1:-1], zp[:-2, 2:]
    d, f = zp[1:-1, :-2], zp[1:-1, 2:]
    g, h, i = zp[2:, :-2], zp[2:, 1:-1], zp[2:, 2:]
    dzdx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8.0 * abs(xres))
    dzdy = ((g + 2 * h + i) - (a + 2 * b + c)) / (8.0 * abs(yres))
    return np.where(supported, dzdx, np.nan), np.where(supported, dzdy, np.nan)


def slope_degrees(
    z: np.ndarray, xres: float, yres: float, z_factor: float = 1.0
) -> np.ma.MaskedArray:
    dzdx, dzdy = _horn_gradients(z, xres, yres)
    rise_run = np.hypot(dzdx, dzdy) * z_factor
    return np.ma.masked_invalid(np.degrees(np.arctan(rise_run)).astype("float32"))


def aspect_degrees(z: np.ndarray, xres: float, yres: float) -> np.ma.MaskedArray:
    """Compass aspect in degrees (0=N, 90=E ...); flat cells -> -1."""
    dzdx, dzdy = _horn_gradients(z, xres, yres)
    aspect = np.degrees(np.arctan2(dzdy, -dzdx))
    aspect = np.where(
        aspect < 0, 90.0 - aspect, np.where(aspect > 90.0, 450.0 - aspect, 90.0 - aspect)
    )
    flat = (dzdx == 0) & (dzdy == 0)
    aspect = np.where(flat, -1.0, aspect)
    return np.ma.masked_invalid(aspect.astype("float32"))


def hillshade(
    z: np.ndarray,
    xres: float,
    yres: float,
    *,
    azimuth: float = 315.0,
    altitude: float = 45.0,
    z_factor: float = 1.0,
) -> np.ma.MaskedArray:
    """Shaded relief (masked 0-255 uint8); dark zero is a valid illumination value."""
    shaded = illumination_cosine(
        z, xres, yres, azimuth=azimuth, altitude=altitude, z_factor=z_factor
    ).filled(np.nan)
    return np.ma.array(
        np.clip(np.nan_to_num(shaded, nan=0.0) * 255.0, 0, 255).astype("uint8"),
        mask=~np.isfinite(shaded),
    )


def illumination_cosine(
    z: np.ndarray,
    xres: float,
    yres: float,
    *,
    azimuth: float,
    altitude: float,
    z_factor: float = 1.0,
) -> np.ma.MaskedArray:
    """Local surface-normal dot solar direction; not a reflectance correction or cast-shadow map."""
    if not (math.isfinite(azimuth) and 0 <= azimuth < 360 and 0 < altitude <= 90):
        raise ValueError("solar azimuth must be [0,360) and altitude (0,90] degrees")
    if not math.isfinite(z_factor) or z_factor <= 0:
        raise ValueError("vertical scale must be finite and positive")
    dzdx, dzdy = _horn_gradients(z, xres, yres)
    dzdx, dzdy = dzdx * z_factor, dzdy * z_factor
    bearing, elevation = math.radians(azimuth), math.radians(altitude)
    # Raster rows increase southward; the upward normal has north component +dz/drow.
    values = (
        (-dzdx * math.sin(bearing) + dzdy * math.cos(bearing)) * math.cos(elevation)
        + math.sin(elevation)
    ) / np.sqrt(1.0 + dzdx**2 + dzdy**2)
    return np.ma.masked_invalid(values)


def terrain_ruggedness_index(z: np.ndarray) -> np.ma.MaskedArray:
    """Riley (1999) Terrain Ruggedness Index: sqrt(sum of squared 8-neighbour diffs)."""
    zp = np.pad(_elevation(z), 1, mode="constant", constant_values=np.nan)
    rows, cols = z.shape
    center = zp[1:-1, 1:-1]
    ss = np.zeros_like(center)
    for dr, dc in _NBRS:
        nb = zp[1 + dr : 1 + dr + rows, 1 + dc : 1 + dc + cols]
        ss += (nb - center) ** 2
    return np.ma.masked_invalid(np.sqrt(ss).astype("float32"))


def _box_mean(z: np.ndarray, radius: int) -> np.ma.MaskedArray:
    """Mean over a square window of side ``2 * radius + 1``.

    Uses a summed-area table so cost is independent of the window size: the structural windows the
    methodology asks for reach 100 px at 0.5 m, where a naive per-cell loop is unusable.
    """

    values = _elevation(z)
    valid = np.isfinite(values)
    supported = neighborhood_support(valid, radius)
    # Zero is only an arithmetic placeholder; incomplete windows remain masked.
    total = _box_sum(np.where(valid, values, 0.0), radius)
    return np.ma.array(total / float((2 * radius + 1) ** 2), mask=~supported)


def local_relief(z: np.ndarray, radius: int) -> np.ma.MaskedArray:
    """Elevation minus its neighbourhood mean.

    At a small radius this is the topographic position index; at a larger one the same measure is
    the local relief model, which is why both are computed here. Positive is locally high (ridge,
    scarp crest, resistant outcrop), negative locally low (gully, valley, recessive unit).
    """

    return (_elevation(z) - _box_mean(z, radius)).astype("float32")


def roughness(z: np.ndarray) -> np.ma.MaskedArray:
    """Wilson (2007) roughness: the elevation range across the 3x3 neighbourhood."""

    padded = np.pad(_elevation(z), 1, mode="constant", constant_values=np.nan)
    rows, cols = z.shape
    stack = np.stack(
        [
            padded[1 + dr : 1 + dr + rows, 1 + dc : 1 + dc + cols]
            for dr in (-1, 0, 1)
            for dc in (-1, 0, 1)
        ]
    )
    return np.ma.masked_invalid((stack.max(axis=0) - stack.min(axis=0)).astype("float32"))


def _square(xres: float, yres: float) -> bool:
    return math.isclose(abs(xres), abs(yres), rel_tol=1e-9)


def curvature(
    z: np.ndarray, xres: float, yres: float
) -> tuple[np.ma.MaskedArray, np.ma.MaskedArray]:
    """Zevenbergen-Thorne (1987) profile and plan curvature (float32, flat cells -> 0).

    The operator as written divides both axes by one cell size, so it is defined on square
    cells only; on a 10 x 30 m cell one mean size would skew and rotate the curvature, so such
    a grid is refused rather than read."""
    if not _square(xres, yres):
        raise ValueError(f"curvature needs square cells, not {abs(xres)} x {abs(yres)} m")
    cell = abs(xres)
    z = _elevation(z)
    supported = neighborhood_support(np.isfinite(z), 1)
    zp = np.pad(z, 1, mode="constant", constant_values=np.nan)
    z1, z2, z3 = zp[:-2, :-2], zp[:-2, 1:-1], zp[:-2, 2:]
    z4, z5, z6 = zp[1:-1, :-2], zp[1:-1, 1:-1], zp[1:-1, 2:]
    z7, z8, z9 = zp[2:, :-2], zp[2:, 1:-1], zp[2:, 2:]
    d = ((z4 + z6) / 2.0 - z5) / cell**2
    e = ((z2 + z8) / 2.0 - z5) / cell**2
    f = (-z1 + z3 + z7 - z9) / (4.0 * cell**2)
    g = (-z4 + z6) / (2.0 * cell)
    h = (z2 - z8) / (2.0 * cell)
    denom = g**2 + h**2
    with np.errstate(divide="ignore", invalid="ignore"):
        prof = np.where(denom > 0, -2.0 * (d * g**2 + e * h**2 + f * g * h) / denom, 0.0)
        plan = np.where(denom > 0, 2.0 * (d * h**2 + e * g**2 - f * g * h) / denom, 0.0)
    return (
        np.ma.array(prof.astype("float32"), mask=~supported),
        np.ma.array(plan.astype("float32"), mask=~supported),
    )
