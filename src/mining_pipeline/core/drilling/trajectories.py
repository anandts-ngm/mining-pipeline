"""Measured-depth trajectories in a metre-based grid; dip is positive down."""

import math

import numpy as np


def minimum_curvature(collar, stations, depths):
    """Integrate spherical arcs between measured directions, then the last tangent.

    Stations contain depth_m, azimuth_deg (grid north) and dip_deg_below_horizontal.
    A station at zero is required: no unmeasured collar direction is invented.
    """
    origin = np.asarray(collar, dtype=float)
    requested = np.asarray(depths, dtype=float)
    if origin.shape != (3,) or not np.isfinite(origin).all():
        raise ValueError("collar must contain three finite grid coordinates")
    if requested.ndim != 1 or not np.isfinite(requested).all() or (requested < 0).any():
        raise ValueError("measured depths must be finite and nonnegative")
    values = np.asarray(
        [[s[k] for k in ("depth_m", "azimuth_deg", "dip_deg_below_horizontal")] for s in stations],
        dtype=float,
    )
    if not len(values) or not np.isfinite(values).all():
        raise ValueError("at least one finite survey station is required")
    md, azimuth, dip = values.T
    if md[0] != 0 or (np.diff(md) <= 0).any():
        raise ValueError("survey depths must start at zero and strictly increase")
    if (np.abs(dip) > 90).any() or ((azimuth < 0) | (azimuth >= 360)).any():
        raise ValueError("survey angles are outside their declared range")
    azimuth, dip = np.deg2rad(azimuth), np.deg2rad(dip)
    directions = np.column_stack(
        (np.cos(dip) * np.sin(azimuth), np.cos(dip) * np.cos(azimuth), -np.sin(dip))
    )
    angles = np.arccos(np.clip(np.sum(directions[:-1] * directions[1:], axis=1), -1, 1))
    if (angles > math.pi - 1e-6).any():
        raise ValueError("opposed survey directions do not define a unique spherical arc")

    def displacement(index, length):
        if index == len(md) - 1 or angles[index] < 1e-8:
            return length * directions[index]
        angle = angles[index]
        fraction = length / (md[index + 1] - md[index])
        perpendicular = (directions[index + 1] - math.cos(angle) * directions[index]) / math.sin(
            angle
        )
        swept = fraction * angle
        radius = (md[index + 1] - md[index]) / angle
        return radius * (
            math.sin(swept) * directions[index] + (1 - math.cos(swept)) * perpendicular
        )

    positions = [origin]
    for i, length in enumerate(np.diff(md)):
        positions.append(positions[-1] + displacement(i, length))
    result = []
    for depth in requested:
        index = min(int(np.searchsorted(md, depth, side="right")) - 1, len(md) - 1)
        result.append(positions[index] + displacement(index, depth - md[index]))
    return np.asarray(result).reshape((-1, 3))
