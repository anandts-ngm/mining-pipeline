"""Proximity between model cells in three dimensions, measured between cell centres in easting,
northing and elevation.

Halo ground is a magnetic low beside a magnetic high: low ground lying close to high ground.
It is what the models show, not an alteration halo, which only geological evidence (logged or
mapped alteration, assays) can show; a magnetite-destructive shell is one hypothesis for it. The
deposit evidence (``geophysical_levels.magnetic_background``) and the drill calculation
(``target_sources.halo_values``) both mark it, by this one rule (:func:`halo`): a low cell is
halo ground where the centre of a high cell lies within the distance of its own centre, the
distance included. Both take high and low ground by :func:`high_ground` and :func:`low_ground`;
the drill calculation's low is at or below its level unless its ``targets.halo_ground.low`` is
``below``, the deposit evidence's. Distances are taken in elevation, never in depth below
ground: under sloping ground two cells at one depth can lie far apart, and two cells at
different depths side by side.
A model cell near a body is one whose centre lies within the distance of one of the body's
cubes, measured to the cube itself (:func:`within_cubes`).
"""

from __future__ import annotations

import numpy as np

__all__ = ["halo", "high_ground", "low_ground", "reach_of", "within", "within_cubes"]

#: How far past a distance a centre may lie and still count as within it: a lattice puts centres
#: at exact multiples of its cell, which floating point need not reproduce exactly.
_TOLERANCE = 1e-9


def reach_of(distance_m: float) -> float:
    """The farthest a centre may lie and count as within ``distance_m``: the distance itself,
    widened by the tolerance a lattice's floating-point centres need."""

    return float(distance_m) * (1.0 + _TOLERANCE) + _TOLERANCE


def within(points: np.ndarray, sources: np.ndarray, distance_m: float) -> np.ndarray:
    """Which of ``points`` (n, 3) lie within ``distance_m`` of any of ``sources`` (m, 3), the
    distance included."""

    points = np.asarray(points, dtype=float).reshape(-1, 3)
    sources = np.asarray(sources, dtype=float).reshape(-1, 3)
    if not len(points) or not len(sources):
        return np.zeros(len(points), dtype=bool)
    from scipy.spatial import KDTree

    reach = reach_of(distance_m)
    distance, _ = KDTree(sources).query(points, k=1, distance_upper_bound=reach)
    return np.isfinite(distance)


def within_cubes(
    points: np.ndarray, centres: np.ndarray, half_side: float, distance_m: float
) -> np.ndarray:
    """Which of ``points`` (n, 3) lie within ``distance_m`` of any of the cubes, square to the
    axes with half side ``half_side``, centred at ``centres`` (m, 3), the distance included and
    measured to the cube itself (``|max(|p - c| - h, 0)|``).

    It is the rule of nearness to a body (``geophysical_levels._near``) since the owner's
    decision of 15 December 2026. A sphere of ``distance_m`` plus half a cell about each centre,
    the rule before it, is exact along a face's normal but falls short of the cube's
    neighbourhood off its edges and corners by up to ``(sqrt(3) - 1)`` half sides (audit finding
    GEO-06). A cube holds the ball of radius ``h`` about its centre and lies inside the ball of
    radius ``h * sqrt(3)``, so a point whose nearest centre lies within ``distance_m + h`` is
    within, one farther than ``distance_m + h * sqrt(3)`` from every centre is not, and only
    those between are measured.
    """

    points = np.asarray(points, dtype=float).reshape(-1, 3)
    centres = np.asarray(centres, dtype=float).reshape(-1, 3)
    found = np.zeros(len(points), dtype=bool)
    if not len(points) or not len(centres):
        return found
    from scipy.spatial import KDTree

    reach = reach_of(distance_m)
    half = float(half_side)
    outer = reach + half * np.sqrt(3.0)
    origin = centres.mean(axis=0)
    tree = KDTree(centres - origin)
    nearest, _ = tree.query(points - origin, k=1, distance_upper_bound=outer)
    found[nearest <= reach + half] = True
    between = np.flatnonzero(np.isfinite(nearest) & ~found)
    for index, near in zip(
        between, tree.query_ball_point(points[between] - origin, outer), strict=True
    ):
        gap = np.maximum(np.abs(centres[near] - points[index]) - half, 0.0)
        found[index] = bool((np.einsum("ij,ij->i", gap, gap) <= reach * reach).any())
    return found


def high_ground(values: np.ndarray, keep: np.ndarray, level: float, low_level: float) -> np.ndarray:
    """The cells of ``keep`` that are high ground beside which a halo may lie: at or above
    ``level`` and above ``low_level``, so high and low ground never share a cell and a model
    without contrast, whose two levels coincide on a plateau, has no high ground (audit DRL-04).
    """

    values = np.asarray(values, dtype=float)
    return np.asarray(keep, dtype=bool) & (values >= level) & (values > low_level)


def low_ground(
    values: np.ndarray, keep: np.ndarray, level: float, *, inclusive: bool = False
) -> np.ndarray:
    """The cells of ``keep`` that are low ground: strictly below ``level``, the deposit
    evidence's definition (``geophysical_levels.magnetic_background``), or at or below it with
    ``inclusive``, the drill calculation's method of record (``target_sources.HaloGround``)."""

    values = np.asarray(values, dtype=float)
    low = values <= level if inclusive else values < level
    return np.asarray(keep, dtype=bool) & low


def halo(points: np.ndarray, high: np.ndarray, low: np.ndarray, distance_m: float) -> np.ndarray:
    """The cells of ``points`` (n, 3: easting, northing, elevation) that are halo ground: low
    (``low``) and within ``distance_m`` of a high cell (``high``)."""

    points = np.asarray(points, dtype=float).reshape(-1, 3)
    high, low = np.asarray(high, dtype=bool), np.asarray(low, dtype=bool)
    found = np.zeros(len(points), dtype=bool)
    if high.any() and low.any():
        found[np.flatnonzero(low)[within(points[low], points[high], distance_m)]] = True
    return found
