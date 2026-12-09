"""The inventory bodies a drill-target region meets.

A drill target is a region of cells on the drill calculation's grid; an inventory body is a set
of cell centres (``body_inventory``). The table relates each region to the bodies inside it or
within reach of it, with each body's summary beside it, and adds no evidence to the target.
"""

from __future__ import annotations

import math
from collections.abc import Mapping

import numpy as np

__all__ = ["REGION_BODY_COLUMNS", "bodies_in_regions"]

REGION_BODY_COLUMNS = (
    "region_id",
    "body_id",
    "kind",
    "shared_cells",
    "body_share_in_region",
    "region_share_in_body",
    "gap_m",
    "top_hypothesis",
    "hypothesis_summary",
    "relation",
    "rock_class_dominant",
    "shape",
    "dip_deg",
    "decision_use",
)
_SUMMARY_COLUMNS = REGION_BODY_COLUMNS[7:]


def bodies_in_regions(cells, regions: Mapping[str, np.ndarray], grid, *, reach_m: float = 0.0):
    """The inventory bodies inside, or within ``reach_m`` of, each drill-target region.

    ``cells`` are the inventory's body cell centres (``body_id``, ``kind``, ``easting``,
    ``northing``, ``elevation_m``) with each body's summary in ``cells.attrs["bodies"]``;
    ``regions`` map a region id to its flat cell indices on ``grid``. A body cell is shared
    where it falls in one of the region's cells. The table relates a drill target to the bodies
    it meets; it adds no evidence to the target.
    """

    import pandas as pd
    from scipy.spatial import KDTree

    from mining_pipeline.core.interpretation.target_model import grid_cell_index

    summary = cells.attrs.get("bodies", {})
    axes = np.meshgrid(*grid.centres(), indexing="ij")
    centres = np.column_stack([axis.ravel() for axis in axes])
    groups = {
        str(body): block[["easting", "northing", "elevation_m"]].to_numpy(float)
        for body, block in cells.groupby("body_id")
    }
    kinds = {str(key): value for key, value in cells.groupby("body_id")["kind"].first().items()}
    rows = []
    for region_id, region_cells in regions.items():
        region_cells = np.asarray(region_cells, dtype=np.int64)
        if not len(region_cells):
            continue
        tree = KDTree(centres[region_cells])
        for body_id, points in groups.items():
            flat = grid_cell_index(grid, points)
            inside = np.isin(flat, region_cells)
            gap = 0.0
            if not inside.any():
                distance, _index = tree.query(points, k=1, distance_upper_bound=reach_m + grid.cell)
                nearest = float(np.min(distance))
                if not math.isfinite(nearest):
                    continue
                gap = max(0.0, nearest - grid.cell / 2.0)
                if gap > reach_m:
                    continue
            facts = summary.get(body_id, {})
            rows.append(
                {
                    "region_id": region_id,
                    "body_id": body_id,
                    "kind": kinds.get(body_id),
                    "shared_cells": int(inside.sum()),
                    "body_share_in_region": float(inside.sum() / len(points)),
                    "region_share_in_body": float(len(np.unique(flat[inside])) / len(region_cells)),
                    "gap_m": gap,
                    **{key: facts.get(key) for key in _SUMMARY_COLUMNS},
                }
            )
    return pd.DataFrame(rows, columns=list(REGION_BODY_COLUMNS))
