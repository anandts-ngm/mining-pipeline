"""How each magnetic body stands to the IP bodies, and each IP body to the magnetic ones.

A pair of bodies, one magnetic and one chargeable, is:

* ``overlapping`` where cells of the chargeable body lie inside the magnetic body's cells;
* ``adjacent`` where they do not, but the gap between their nearest cell faces is at most the
  declared ``adjacent_distance_m``.

A body with no overlapping or adjacent partner is ``separate`` when the other method's models
constrain ground within that same distance of it and found no body there, and ``untested`` when
they do not: an IP line that never came near a magnetic body says nothing about it, and that is
not the same as saying it carries no sulphide. Overlap is counted between model cells as the
models were drawn; a 2.5-D zone shares only its own plane with a 3-D body, so the overlap is
the part of that plane inside the body, never a shared volume.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation.body_inventory import InventoryBody, ModelBodies

__all__ = ["RELATIONS", "RelationRule", "relate_bodies"]

RELATIONS = ("overlapping", "adjacent", "separate", "untested")
_RANK = {name: rank for rank, name in enumerate(RELATIONS)}


@dataclass(frozen=True)
class RelationRule:
    """The one distance that decides adjacency and coverage, with the reason it was chosen."""

    adjacent_distance_m: float
    basis: str

    def __post_init__(self) -> None:
        if not math.isfinite(self.adjacent_distance_m) or self.adjacent_distance_m < 0:
            raise ValueError("adjacent_distance_m must be a finite distance of zero or more")
        if not self.basis.strip():
            raise ValueError("the adjacency distance needs its basis")

    def statement(self) -> str:
        return (
            f"overlapping where cells of one body lie inside the other's; adjacent where the "
            f"gap between their nearest cell faces is at most {self.adjacent_distance_m:g} m; "
            f"separate where the other method constrains ground within {self.adjacent_distance_m:g} m "
            "and found no body; untested where it does not (" + self.basis + ")"
        )


def _tree(points: np.ndarray):
    from scipy.spatial import KDTree

    return KDTree(np.asarray(points, dtype=float))


def _bounds(points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    return points.min(axis=0), points.max(axis=0)


def _box_gap(a: tuple[np.ndarray, np.ndarray], b: tuple[np.ndarray, np.ndarray]) -> float:
    separation = np.maximum(0.0, np.maximum(a[0] - b[1], b[0] - a[1]))
    return float(np.linalg.norm(separation))


@dataclass
class _Indexed:
    body: InventoryBody
    model: ModelBodies
    bounds: tuple[np.ndarray, np.ndarray]
    tree: Any = None
    cells: np.ndarray | None = None

    def kd(self):
        if self.tree is None:
            self.tree = _tree(self.body.points)
        return self.tree

    def lattice_cells(self) -> np.ndarray:
        if self.cells is None:
            lattice = self.model.lattice
            if lattice is None:
                raise ValueError("only a 3-D body has lattice cells")
            self.cells = np.unique(lattice.locate(self.body.points))
        return self.cells


def _pair(magnetic: _Indexed, other: _Indexed, distance: float) -> dict[str, Any] | None:
    """The overlap and gap of one magnetic body and one chargeable body, or ``None`` if apart."""

    margin = (magnetic.body.cell + other.body.cell) / 2.0
    if _box_gap(magnetic.bounds, other.bounds) > distance + margin:
        return None
    lattice = magnetic.model.lattice
    shared = 0
    if lattice is not None:
        inside = np.isin(lattice.locate(other.body.points), magnetic.lattice_cells())
        shared = int(np.count_nonzero(inside))
    if shared:
        gap = 0.0
    else:
        nearest, _index = magnetic.kd().query(other.body.points, k=1)
        gap = max(0.0, float(np.min(nearest)) - margin)
    if not shared and gap > distance:
        return None
    return {
        "magnetic_body": magnetic.body.body_id,
        "ip_body": other.body.body_id,
        "magnetic_model": magnetic.body.model_key,
        "ip_model": other.body.model_key,
        "relation": "overlapping" if shared else "adjacent",
        "shared_ip_cells": shared,
        "shared_fraction_of_ip_body": shared / len(other.body.points),
        "gap_m": gap,
    }


def _constrained_points(model: ModelBodies, lower: np.ndarray, upper: np.ndarray) -> np.ndarray:
    """Centres of the model's interpretable cells inside a box: the ground it constrains."""

    if model.lattice is not None and model.owner is not None and model.keep is not None:
        lattice = model.lattice
        origin = np.asarray(lattice.origin, dtype=float)
        nz, ny, nx = lattice.shape
        start = np.clip(np.floor((lower - origin) / lattice.cell).astype(int), 0, [nx, ny, nz])
        stop = np.clip(np.ceil((upper - origin) / lattice.cell).astype(int), 0, [nx, ny, nz])
        owner = model.owner[start[2] : stop[2], start[1] : stop[1], start[0] : stop[0]]
        kept = (owner >= 0) & model.keep[np.maximum(owner, 0)]
        iz, iy, ix = np.nonzero(kept)
        return np.column_stack(
            (
                origin[0] + (ix + start[0] + 0.5) * lattice.cell,
                origin[1] + (iy + start[1] + 0.5) * lattice.cell,
                origin[2] + (iz + start[2] + 0.5) * lattice.cell,
            )
        )
    painted = model.painted
    if painted is None:
        return np.empty((0, 3))
    constrained = np.isfinite(painted["_v0"])
    elevation = np.broadcast_to(painted["elevation_axis"][:, None], constrained.shape)
    points = np.column_stack(
        (
            painted["easting"][constrained],
            painted["northing"][constrained],
            elevation[constrained],
        )
    )
    keep = (points >= lower).all(axis=1) & (points <= upper).all(axis=1)
    return points[keep]


def _covers(models: Sequence[ModelBodies], body: _Indexed, distance: float) -> list[str]:
    """The models that constrain ground within ``distance`` of the body."""

    found = []
    for model in models:
        cell = (
            model.lattice.cell
            if model.lattice is not None
            else float((model.painted or {}).get("cell", 0.0))
        )
        reach = distance + (body.body.cell + cell) / 2.0
        points = _constrained_points(model, body.bounds[0] - reach, body.bounds[1] + reach)
        if not len(points):
            continue
        nearest, _index = body.kd().query(points, k=1, distance_upper_bound=reach)
        if np.isfinite(nearest).any():
            found.append(model.key)
    return found


def relate_bodies(
    magnetic: Sequence[ModelBodies], electrical: Sequence[ModelBodies], rule: RelationRule
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Every overlapping or adjacent magnetic-chargeable pair, and each body's own relation.

    Returns ``(pairs, relations)``: ``relations`` maps each body id to its relation to the other
    method, its partners, the smallest gap and the models whose coverage made it separate.
    """

    distance = float(rule.adjacent_distance_m)
    magnetic_bodies = [
        _Indexed(body, model, (body.points.min(axis=0), body.points.max(axis=0)))
        for model in magnetic
        for body in model.bodies
    ]
    electrical_bodies = [
        _Indexed(body, model, (body.points.min(axis=0), body.points.max(axis=0)))
        for model in electrical
        for body in model.bodies
    ]
    pairs = [
        found
        for left in magnetic_bodies
        for right in electrical_bodies
        if (found := _pair(left, right, distance)) is not None
    ]
    relations: dict[str, dict[str, Any]] = {}
    for indexed, side, others in (
        *((item, "magnetic_body", electrical) for item in magnetic_bodies),
        *((item, "ip_body", magnetic) for item in electrical_bodies),
    ):
        partner_side = "ip_body" if side == "magnetic_body" else "magnetic_body"
        own = [pair for pair in pairs if pair[side] == indexed.body.body_id]
        if own:
            best = min(own, key=lambda pair: (_RANK[pair["relation"]], pair["gap_m"]))
            relation = best["relation"]
            covering: list[str] = []
        else:
            covering = _covers(others, indexed, distance)
            relation = "separate" if covering else "untested"
        relations[indexed.body.body_id] = {
            "relation": relation,
            "partners": sorted(
                {pair[partner_side] for pair in own if pair["relation"] == relation}
            ),
            "adjacent_partners": sorted(
                {pair[partner_side] for pair in own if pair["relation"] == "adjacent"}
            ),
            "gap_m": min((pair["gap_m"] for pair in own), default=None),
            "covering_models": covering,
            "rule": rule.statement(),
        }
    return pairs, relations
