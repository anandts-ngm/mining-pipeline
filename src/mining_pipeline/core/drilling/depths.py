"""Distinguish measured depth, collar-relative vertical drop and local ground cover."""

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.interval_logs import hole_positions


def depth_profile(hole, depths, terrain):
    depths = np.asarray(depths, float)
    if (
        depths.ndim != 1
        or not np.isfinite(depths).all()
        or (depths < 0).any()
        or (depths > hole["depth_m"]).any()
    ):
        raise ValueError("depth samples must be finite and within the recorded path")
    positions = hole_positions(hole, depths)
    if positions is None:
        raise ValueError("depth inspection requires a located trajectory")
    xyz = np.asarray(positions, float)
    ground = np.asarray(terrain(xyz[:, 0], xyz[:, 1]), float)
    if ground.shape != depths.shape or not np.isfinite(ground).all():
        raise ValueError("terrain does not cover every trajectory sample")
    return pd.DataFrame(
        {
            "downhole_m": depths,
            "easting": xyz[:, 0],
            "northing": xyz[:, 1],
            "elevation_m": xyz[:, 2],
            "local_ground_elevation_m": ground,
            "vertical_drop_from_collar_m": float(hole["z"]) - xyz[:, 2],
            "depth_below_local_ground_m": ground - xyz[:, 2],
            "horizontal_offset_m": np.hypot(xyz[:, 0] - hole["e"], xyz[:, 1] - hole["n"]),
        }
    )
