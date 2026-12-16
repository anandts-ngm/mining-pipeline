"""The magnetic models' members on the drill calculation's voxel grid
(``geophysics.magnetics``).

Each accepted ensemble member of every listed block is read inside its inversion's core, its
depth-of-investigation threshold and its sensitivity floor, under the rules every member reader
shares (:mod:`~mining_pipeline.core.interpretation.geophysical_members`): held to its block's
physical floor where the specification asks, and bounded by a body test where it cannot see.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache
from mining_pipeline.core.interpretation.body_tests import magnetic_block_test
from mining_pipeline.core.interpretation.geophysical_members import (
    _BoundPiece,
    _pooled_bound,
    _states,
    magnetic_least,
)
from mining_pipeline.core.interpretation.posterior_weight import (
    estimate_check,
    posterior_reading,
    read_posterior,
)
from mining_pipeline.core.interpretation.target_model import cell_centres, ground_of_cells
from mining_pipeline.core.interpretation.target_sources import GridMember
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

__all__ = ["magnetic_members"]


def magnetic_members(
    spec: dict[str, Any],
    grid: VoxelGrid,
    ground: np.ndarray,
    *,
    resolve: Callable[[Any], Path],
    active: np.ndarray | None = None,
    posterior: str = "information",
    cache: BodyTestCache | None = None,
    floored: bool = False,
    negatives: str = "value",
    posterior_unknown: str = "doi_only",
) -> dict[str, Any]:
    """Every accepted magnetic ensemble member resampled onto the grid with its support.

    A cell is supported where it lies inside the inversion's core, below ground, above the
    stated depth limit, inside the depth-of-investigation threshold and above the sensitivity
    floor. Every model is judged against its own DOI: members against the sensitivity DOI, a
    base model without members against the DOI its run judged it by. Runs from before the
    sensitivity DOI hold only the scalar reference-model DOI, which ``doi_from_replace`` lends
    to their vector models. ``spec`` is the specification's ``geophysics.magnetics`` block.

    Each block's physical floor is the lowest fixed body level its run was given
    (``target_table.magnetic_level_floor``, the floor the body inventory draws its bodies at).
    Held to it (``floored``, ``geophysical_members.physical_floor_reading``), only a cell a
    member sees at or above it and above the member's median in the block may be a target
    (``geophysical_members.magnetic_least``, ``GridMember.positive``) and is read; a cell under
    it (``GridMember.below_floor``) or above it without standing out is no target, and counts
    against one only through the body test. A block whose record holds no levels has no floor,
    and its members are held to standing out alone. Either way each scope records its floor,
    each member's background and least target, and how many cells it sees in each state.

    With a ``body_test`` block every member also bounds the cells inside its model and above the
    depth limit that it cannot see (within ``active``, where given), and, held to the floor,
    those it sees that may not be a target: a cube ``body_test.body_size_m`` on a side centred on
    each, magnetised along the inducing field for a scalar model and in any direction for a
    vector one, and held to the floor never weaker than the member's least target, tested
    against the block's readings. With ``negatives`` ``detection``
    (``detection_capability.NEGATIVE_SUPPORT``) the cells a member reads are tested too, as its
    ``detection``.

    With ``posterior`` ``information`` (the specification's ``geophysics.posterior``) a model
    holding its base fit's posterior ratio (the susceptibility's, or the MVI amplitude's) gives
    every member of it the information of each cell, and with ``verified_information`` only
    where its estimate's check verified it (``posterior_weight.read_posterior``); each scope's
    record says whether it was read. ``cache`` (the drill calculation's :class:`BodyTestCache`) keeps the blocks' body tests
    for its sensitivity variants.
    """

    import glob

    import pyvista as pv

    from mining_pipeline.core.interpretation.target_table import LevelFloor, magnetic_level_floor
    from mining_pipeline.core.magnetics.bodies import scope_metadata
    from mining_pipeline.core.magnetics.model_quality import IN_CORE, held_cells
    from mining_pipeline.core.magnetics.posterior import AMPLITUDE_RATIO, SUSCEPTIBILITY_RATIO
    from mining_pipeline.core.sensitivity_doi import recorded_core, sensitivity_floor

    posterior_reading({"posterior": posterior})
    cache = BodyTestCache() if cache is None else cache
    ratio_fields = {"scalar": SUSCEPTIBILITY_RATIO, "mvi": AMPLITUDE_RATIO}
    centres = cell_centres(grid)
    depth = ground_of_cells(grid, ground) - centres[:, 2]
    merged: dict[tuple[str, str], tuple[np.ndarray, ...]] = {}
    weighed: set[tuple[str, str]] = set()
    body_test = spec.get("body_test")
    tested: dict[tuple[str, str], list[_BoundPiece]] = {}
    scopes = []
    for item in spec["models"]:
        for path in sorted(glob.glob(str(resolve(item["pattern"])))):
            mesh = pv.read(path)
            if item["quantity"] not in mesh.cell_data:
                continue
            index = np.asarray(mesh.find_containing_cell(centres)).reshape(-1)
            inside = index >= 0
            safe = np.maximum(index, 0)
            support = inside & (depth > 0) & (depth <= float(spec["maximum_depth_m"]))
            doi_mesh = mesh
            own_doi = {"doi_index", "sensitivity_doi_index"} & set(mesh.cell_data.keys())
            if item.get("doi_from_replace") and not own_doi:
                old, new = item["doi_from_replace"]
                doi_path = Path(path.replace(old, new))
                doi_mesh = pv.read(doi_path) if doi_path.is_file() else mesh
            doi_masks = {
                name: np.where(
                    inside,
                    np.asarray(doi_mesh.cell_data[name], dtype=float)[safe]
                    <= float(spec["doi_threshold"]),
                    False,
                )
                for name in ("doi_index", "sensitivity_doi_index")
                if name in doi_mesh.cell_data
            }
            # A model that marks its core is read inside it alone: the padding of its mesh is not
            # ground its readings cover.
            if IN_CORE in mesh.cell_data:
                in_core = np.asarray(mesh.cell_data[IN_CORE], dtype=float) > 0
                support &= np.where(inside, in_core[safe], False)
            sensitivity_field = item.get("sensitivity_field")
            if sensitivity_field and sensitivity_field in mesh.cell_data:
                sensitivity = np.asarray(mesh.cell_data[sensitivity_field], dtype=float)
                sizes = mesh.compute_cell_sizes(length=False, area=False, volume=True)
                # The floor is a share of the model's core by volume, as every other reader of
                # the model takes it, so the padding cannot move it.
                floor = sensitivity_floor(
                    sensitivity,
                    np.abs(np.asarray(sizes.cell_data["Volume"], dtype=float)),
                    float(spec["sensitivity_percentile"]),
                    recorded_core(mesh.cell_data, scope_metadata(Path(path).parent)),
                )
                support &= np.where(inside, sensitivity[safe] >= floor, False)
            # A block whose ensemble kept no member still has its base model: one reading, not
            # none.
            fields = sorted(
                name for name in mesh.cell_data if name.startswith(f"{item['quantity']}_member_")
            ) or [item["quantity"]]
            # The base model is judged against its own DOI (the reference pair where one was
            # usable). No member had a reference pair of its own, so members are judged against
            # the sensitivity DOI, which a linear inversion shares with every member.
            members = fields != [item["quantity"]]
            preference = (
                ("sensitivity_doi_index", "doi_index")
                if members
                else ("doi_index", "sensitivity_doi_index")
            )
            doi_field = next((name for name in preference if name in doi_masks), None)
            if doi_field is not None:
                support = support & doi_masks[doi_field]
            # The quantities a drill specification reads are in SI (``*_si``); any other is an
            # amplitude in A/m, whose floor is the SI floor times the inducing field. A floor that
            # cannot be put in the model's unit is refused where it would be applied and only
            # recorded as missing where it would not.
            try:
                floor = magnetic_level_floor(
                    scope_metadata(Path(path).parent),
                    "SI" if str(item["quantity"]).endswith("_si") else "A/m",
                )
            except ValueError as error:
                if floored:
                    raise
                floor = LevelFloor(None, str(error))
            read = {
                name: np.where(inside, np.asarray(mesh.cell_data[name], dtype=float)[safe], np.nan)
                for name in fields
            }
            seen_by = {name: support & np.isfinite(values) for name, values in read.items()}
            typical = {
                name: float(np.median(read[name][seen])) if seen.any() else float("nan")
                for name, seen in seen_by.items()
            }
            least = {name: magnetic_least(floor.value, typical[name]) for name in fields}
            below_by = {
                name: seen_by[name] & (read[name] < floor.value)
                if floor.value is not None
                else np.zeros(grid.count, dtype=bool)
                for name in fields
            }
            positive_by = {name: seen_by[name] & (read[name] >= least[name]) for name in fields}
            block_test = None
            if body_test:
                open_ = inside & (depth > 0) & (depth <= float(spec["maximum_depth_m"]))
                if negatives != "detection":
                    open_ &= ~support
                if floored and negatives != "detection":
                    # A cell a member sees that may not be a target is tested as one it cannot
                    # see.
                    open_ |= np.logical_or.reduce(
                        [seen_by[name] & ~positive_by[name] for name in fields]
                    )
                if active is not None:
                    open_ &= np.asarray(active, dtype=bool)
                open_cells = np.flatnonzero(open_)
                block_test = magnetic_block_test(
                    path,
                    item["kind"],
                    body_test,
                    centres,
                    centres[:, 2] + depth,
                    open_cells,
                    cache,
                )
                for name in fields:
                    tested.setdefault((item["kind"], name), []).append(
                        _BoundPiece(
                            open_cells,
                            0.0,
                            block_test["estimate"],
                            block_test["information"],
                            least=least[name] if floored else -np.inf,
                        )
                    )
            ratio_field = ratio_fields.get(item["kind"], "")
            ratio = estimate = None
            if posterior != "ignore" and ratio_field in mesh.cell_data:
                ratio = np.where(
                    inside, np.asarray(mesh.cell_data[ratio_field], dtype=float)[safe], np.nan
                )
                estimate = estimate_check(scope_metadata(Path(path).parent), item["kind"])
            marked = held_cells(dict(mesh.cell_data.items()), item["quantity"])
            information, posterior_record = read_posterior(
                posterior,
                ratio_field,
                ratio,
                support,
                estimate,
                held=None if marked is None else np.where(inside, marked[safe], False),
                unknown=posterior_unknown,
            )
            states = []
            for name in fields:
                values = read[name]
                ok = seen_by[name]
                positive = positive_by[name]
                states.append(_states(ok, positive, below_by[name]))
                # One realisation uses member n of every block, so blocks are merged per member;
                # where blocks overlap, the first block listed keeps its cells.
                value, kept, weight, floor_of, may, under = merged.setdefault(
                    (item["kind"], name),
                    (
                        np.full(grid.count, np.nan),
                        np.zeros(grid.count, dtype=bool),
                        np.ones(grid.count),
                        np.full(grid.count, -np.inf),
                        np.zeros(grid.count, dtype=bool),
                        np.zeros(grid.count, dtype=bool),
                    ),
                )
                fresh = ok & ~kept
                value[fresh] = values[fresh]
                if information is not None:
                    weight[fresh] = information[fresh]
                    weighed.add((item["kind"], name))
                if floored:
                    floor_of[fresh] = least[name]
                    may[fresh] = positive[fresh]
                    under[fresh] = below_by[name][fresh]
                kept |= fresh
            scopes.append(
                {
                    "path": path,
                    "kind": item["kind"],
                    "members": len(fields),
                    "supported_cells": int(support.sum()),
                    "doi_field": doi_field,
                    "doi_borrowed": doi_mesh is not mesh,
                    "floor": floor.value,
                    "floor_basis": floor.basis,
                    "physical_floor_applied": floored,
                    "background_per_member": [typical[name] for name in fields],
                    "least_target_per_member": [least[name] for name in fields],
                    "cell_states_per_member": states,
                    "posterior": posterior_record,
                    **({"body_test": block_test["record"]} if block_test is not None else {}),
                }
            )
    out: dict[str, list] = {"scalar": [], "mvi": []}
    for (kind, name), (value, kept, weight, floor_of, may, under) in sorted(merged.items()):
        bound = detection = None
        if body_test and kept.any():
            # The body's contrast is measured from the member's typical value where it can see.
            typical = float(np.median(value[kept]))
            pieces = [
                _BoundPiece(
                    piece.cells,
                    typical,
                    piece.estimate,
                    piece.information,
                    least=piece.least,
                )
                for piece in tested.get((kind, name), [])
            ]
            reads = kept & may if floored else kept
            bound = _pooled_bound(pieces, reads)
            if negatives == "detection":
                detection = _pooled_bound(pieces, ~reads)
        member_weight = weight if (kind, name) in weighed else None
        out[kind].append(
            GridMember(
                f"{kind}:{name}",
                value,
                kept,
                bound,
                weight=member_weight,
                detection=detection,
                **({"least": floor_of, "positive": may, "below_floor": under} if floored else {}),
            )
        )
    return {"members": out, "scopes": scopes}
