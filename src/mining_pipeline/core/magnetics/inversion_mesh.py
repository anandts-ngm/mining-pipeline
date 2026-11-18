"""How a magnetic scope's octree follows the ground, so its tiles can follow it the same way.

The mesh holds cells of the model cell (the scope's core cell) for two cells around the
terrain and two cells of twice that size below them, then coarsens. A ground cell is one whose
centre lies below the terrain, so it can stand up to half its height above it: a walked sensor
2 m up then lies inside a ground cell for about four readings in ten on 25 m cells, and is
raised out of it by up to half a cell (``receiver_heights.py``). With
``inversion_surface_cell_m`` the cells within about one model cell of the terrain are split
further, ``levels`` halvings of the model cell, so the ground stands at most half a split cell
above the terrain and the sensor is raised by that much at most where it still lies inside one.
Below that layer the mesh is the unsplit mesh's.
"""

from __future__ import annotations

import math

import numpy as np

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

#: Cells of the model cell, then of twice its size, kept around the ground.
MODEL_CELL_PADDING = [2, 2]


def surface_levels(cell: float, surface_cell: float | None) -> int:
    """How many times the model ``cell`` is halved at the ground to reach ``surface_cell``."""

    if surface_cell is None:
        return 0
    ratio = float(cell) / float(surface_cell)
    levels = round(math.log2(ratio)) if ratio > 0 else 0
    if levels < 1 or not math.isclose(2.0**levels, ratio, rel_tol=1e-9):
        raise MagneticCampaignError(
            f"inversion_surface_cell_m {float(surface_cell):g} must be the model cell of "
            f"{float(cell):g} m halved one or more times"
        )
    return levels


def levels_of(mesh, model_cell_m: float | None) -> int:
    """How many times ``mesh`` halves its model cell at the ground: none without a model cell."""

    if not model_cell_m:
        return 0
    smallest = float(np.min(mesh.h_gridded))
    return max(round(math.log2(float(model_cell_m) / smallest)), 0)


def refine_ground(mesh, ground, *, levels: int, finalize: bool = True) -> None:
    """Refine ``mesh`` around the ground points ``ground`` as a scope's mesh is refined.

    ``mesh`` is built on the split cell (the model cell where ``levels`` is 0). The split cells
    are kept for ``2 ** (levels - 1)`` cells around the ground, about one model cell: under the
    Altan Jim bins (18 November 2026) nine in ten split cells lay within 23 m of the terrain at
    6.25 m and within 32 m at 12.5 m.
    """

    if not levels:
        mesh.refine_surface(ground, padding_cells_by_level=MODEL_CELL_PADDING, finalize=finalize)
        return
    mesh.refine_surface(
        ground,
        level=mesh.max_level - levels,
        padding_cells_by_level=MODEL_CELL_PADDING,
        finalize=False,
    )
    mesh.refine_surface(
        ground,
        level=mesh.max_level,
        padding_cells_by_level=[2 ** (levels - 1)],
        finalize=finalize,
    )


def surface_record(cell: float, surface_cell: float | None, mesh, active) -> dict:
    """What a scope's record says of how its ground cells were split."""

    sizes = np.asarray(mesh.h_gridded)[np.asarray(active, bool)]
    smallest = float(sizes.min()) if len(sizes) else float(cell)
    return {
        "surface_cell_m": None if surface_cell is None else float(surface_cell),
        "smallest_cell_m": smallest,
        "split_ground_cells": int(np.sum(np.isclose(sizes[:, 0], smallest)))
        if surface_cell is not None
        else 0,
        "rule": "cells within about one model cell of the terrain split to surface_cell_m; "
        "below them the model cell for two cells and twice it for two more"
        if surface_cell is not None
        else "model cells for two cells around the terrain and twice that for two more",
    }
