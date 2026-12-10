"""Proximity between model cells in three dimensions, measured between cell centres in easting,
northing and elevation.

Halo ground is a magnetic low beside a magnetic high: low ground lying close to high ground.
It is what the models show, not an alteration halo, which only geological evidence (logged or
mapped alteration, assays) can show; a magnetite-destructive shell is one hypothesis for it. The
deposit evidence (``geophysical_levels.magnetic_background``) and the drill calculation
(``target_sources.halo_values``) both mark it, by this one rule (:func:`halo`): a low cell is
halo ground where the centre of a high cell lies within the distance of its own centre, the
distance included. Distances are taken in elevation, never in depth below ground: under sloping
ground two cells at one depth can lie far apart, and two cells at different depths side by side.
"""

from __future__ import annotations

import numpy as np

__all__ = ["halo", "within"]

#: How far past a distance a centre may lie and still count as within it: a lattice puts centres
#: at exact multiples of its cell, which floating point need not reproduce exactly.
_TOLERANCE = 1e-9


def within(points: np.ndarray, sources: np.ndarray, distance_m: float) -> np.ndarray:
    """Which of ``points`` (n, 3) lie within ``distance_m`` of any of ``sources`` (m, 3), the
    distance included."""

    points = np.asarray(points, dtype=float).reshape(-1, 3)
    sources = np.asarray(sources, dtype=float).reshape(-1, 3)
    if not len(points) or not len(sources):
        return np.zeros(len(points), dtype=bool)
    from scipy.spatial import KDTree

    reach = float(distance_m) * (1.0 + _TOLERANCE) + _TOLERANCE
    distance, _ = KDTree(sources).query(points, k=1, distance_upper_bound=reach)
    return np.isfinite(distance)


def halo(points: np.ndarray, high: np.ndarray, low: np.ndarray, distance_m: float) -> np.ndarray:
    """The cells of ``points`` (n, 3: easting, northing, elevation) that are halo ground: low
    (``low``) and within ``distance_m`` of a high cell (``high``)."""

    points = np.asarray(points, dtype=float).reshape(-1, 3)
    high, low = np.asarray(high, dtype=bool), np.asarray(low, dtype=bool)
    found = np.zeros(len(points), dtype=bool)
    if high.any() and low.any():
        found[np.flatnonzero(low)[within(points[low], points[high], distance_m)]] = True
    return found
