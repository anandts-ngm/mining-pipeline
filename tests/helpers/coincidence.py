"""A magnetic and a joint 3-D IP run over the same ground, each a regular model of 25 m cells
with one block of high values, for the coincidence volumes and the certainty of the 3-D view."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import numpy as np

CELL = 25.0
#: Cells along x, y and z; the models' top is ``SHAPE[2]`` cells above their origin.
SHAPE = (16, 16, 12)
Block = tuple[tuple[int, int], tuple[int, int], tuple[int, int]]


def _grid(origin: tuple[float, float, float]):
    import pyvista as pv

    grid = pv.ImageData(
        dimensions=tuple(n + 1 for n in SHAPE), spacing=(CELL, CELL, CELL), origin=origin
    )
    centres = np.asarray(grid.cell_centers().points, dtype=float)
    index = np.floor((centres - np.asarray(origin)) / CELL + 1e-9).astype(int)
    return grid, centres, index


def inside(index: np.ndarray, block: Block) -> np.ndarray:
    """The cells (whole cells from the model's corner) of a block, inclusive at both ends."""

    held = np.ones(len(index), dtype=bool)
    for axis, (low, high) in enumerate(block):
        held &= (index[:, axis] >= low) & (index[:, axis] <= high)
    return held


def magnetic_run(
    root: Path,
    origin: tuple[float, float, float],
    block: Block,
    *,
    members: Callable[[np.ndarray, np.ndarray], list[np.ndarray]] | None = None,
    mvi: tuple[list[Block], Block | None] | None = None,
) -> Path:
    """A models-only magnetic run of one ground-magnetic scope: 0.06 SI in ``block``, 0.001 SI
    around it, resolved everywhere, with its body levels at 0.01 and 0.05 SI. ``members`` gives
    the sensitivity ensemble's members from the cells' indices and the base model's values; the
    run then also keeps their cell-wise least and greatest value, as a run whose every member
    was accepted does. ``mvi`` adds the scope's MVI model of the same readings on the same mesh:
    an amplitude of 0.06 SI in each of its blocks and 0.001 SI around them, resolved everywhere
    but in its second item's block, which lies outside its depth of investigation."""

    scope = "block_GROUND_B01"
    folder = root / "inversion" / scope
    folder.mkdir(parents=True)
    grid, centres, index = _grid(origin)
    values = np.where(inside(index, block), 0.06, 0.001)
    top = origin[2] + SHAPE[2] * CELL
    grid.cell_data["susceptibility_si"] = values
    grid.cell_data["depth_below_surface_m"] = top - centres[:, 2]
    grid.cell_data["sensitivity_doi_index"] = np.full(len(centres), 0.1)
    grid.cell_data["in_core"] = np.ones(len(centres))
    if members is not None:
        stack = np.stack(members(index, values))
        for number, member in enumerate(stack, start=1):
            grid.cell_data[f"susceptibility_si_member_{number:02d}"] = member
        grid.cell_data["susceptibility_si_ensemble_min"] = stack.min(axis=0)
        grid.cell_data["susceptibility_si_ensemble_max"] = stack.max(axis=0)
    grid.cast_to_unstructured_grid().save(
        str(folder / f"{scope}_Scalar_Susceptibility_Model_v01.vtu")
    )
    record = {
        "mesh": {"depth_core_m": 250.0},
        "depth_core_m": 250.0,
        "body_absolute_levels_si": [0.01, 0.05],
        "depth_of_investigation": {"status": "ESTIMATED", "basis": "sensitivity", "threshold": 0.2},
        "model_quality": {"scalar": {"status": "FIT_TARGET_REACHED"}},
    }
    if mvi is not None:
        blocks, unread = mvi
        vector, _centres, _index = _grid(origin)
        held = np.logical_or.reduce([inside(index, item) for item in blocks])
        vector.cell_data["magnetization_amplitude_si"] = np.where(held, 0.06, 0.001)
        vector.cell_data["depth_below_surface_m"] = top - centres[:, 2]
        vector.cell_data["sensitivity_doi_index"] = np.where(
            inside(index, unread) if unread is not None else False, 0.9, 0.1
        )
        vector.cell_data["in_core"] = np.ones(len(centres))
        vector.cast_to_unstructured_grid().save(
            str(folder / f"{scope}_MVI_Sparse_Spherical_Model_v01.vtu")
        )
        record["mvi_depth_of_investigation"] = record["depth_of_investigation"]
        record["model_quality"]["mvi"] = {"status": "FIT_TARGET_REACHED"}
    (folder / f"{scope}_Inversion_Metadata_v01.json").write_text(
        json.dumps(record), encoding="utf-8"
    )
    return root


def joint_ip_run(
    root: Path,
    origin: tuple[float, float, float],
    block: Block,
    *,
    epsg: int,
    graded: bool = False,
) -> Path:
    """A joint 3-D IP run: 20 mV/V in ``block`` (with ``graded``, 20 mV/V more for each cell east
    of the model's corner, so the block's values rise eastwards), 2 mV/V around it, resolved
    everywhere, its recorded chargeable threshold 10 mV/V and its chargeability shell at it, as
    its run draws one."""

    from mining_pipeline.core.magnetics import bodies

    scope = root / "inversion" / "IP_3D"
    scope.mkdir(parents=True)
    grid, centres, index = _grid(origin)
    peak = 20.0 + (20.0 * index[:, 0] if graded else 0.0)
    values = np.where(inside(index, block), peak, 2.0)
    top = origin[2] + SHAPE[2] * CELL
    grid.cell_data["chargeability_mv_v"] = values
    grid.cell_data["resistivity_ohm_m"] = np.full(len(centres), 300.0)
    grid.cell_data["depth_below_surface_m"] = top - centres[:, 2]
    grid.cell_data["doi_ip_index"] = np.full(len(centres), 0.1)
    grid.cell_data["doi_dc_index"] = np.full(len(centres), 0.1)
    grid.cell_data["in_core"] = np.ones(len(centres))
    grid.cast_to_unstructured_grid().save(str(scope / "IP_3D_Chargeability_Model_v01.vtu"))
    record = {
        "scope": "IP_3D",
        "dc": {"status": "FIT_TARGET_REACHED"},
        "ip": {"status": "FIT_TARGET_REACHED"},
        "settings": {"doi": True},
        "depth_core_m": 250.0,
        "lines": [{"line_id": "T1"}],
        "chargeable_threshold_mv_v": 10.0,
        "depth_of_investigation": {
            "threshold": 0.4,
            "basis": {"dc": "reference_pair", "ip": "reference_pair"},
            "ip": {"usable": True},
            "dc": {"usable": True},
        },
    }
    (scope / "IP_3D_Inversion_Metadata_v01.json").write_text(json.dumps(record), encoding="utf-8")
    bodies.write_scope_bodies(
        centres=centres,
        widths=np.full_like(centres, CELL),
        quantities={"chargeability": values},
        output_dir=scope,
        scope="IP_3D",
        cell=CELL,
        epsg=epsg,
        terrain_of=lambda e, n: np.full(np.shape(e), top),
        absolute_levels_si=(10.0,),
        level_unit="mV/V",
    )
    return root
