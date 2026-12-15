"""Where a magnetic body and a chargeable body hold the same ground, counted cell by cell.

Both bodies are cells of the body inventory's lattices
(:func:`~mining_pipeline.core.interpretation.body_inventory.volume_inventory`): each model is
painted on cubes of ``target_table.CELL_M`` (25 m) standing on its own cells
(``bodies.build_regular_grid``), so a body keeps the ground its model puts it in. Two models'
meshes are offset from each other by up to a cell, and so are their lattices: the overlap of two
bodies is counted on the magnetic model's lattice, which is not resampled, each chargeable cell
moved to the magnetic cell that reads it (:func:`reframed`) and the chargeable model read at each
magnetic cell's centre.

* A magnetic body is one of the inventory's base bodies: its model masked to the ground it
  interprets (its judged depth of investigation, the 25th-percentile sensitivity floor, the depth
  core, cells its fit held at a bound left out) and cut at the 90th percentile of what is left,
  or at the model's floor where that is higher (``target_table.magnetic_level_floor``: the lowest
  fixed body level its run was given, 0.01 SI in the standard). It is the body, the level and the
  identifier the drill calculation and the deposit hypotheses read.
* A chargeable body is a face-connected region of a joint 3-D model's chargeability at or above
  the chargeable threshold its run recorded for the fit (``chargeable_threshold_mv_v``: the level
  nine tenths of the fit's resolved volume lies at or below), inside the same kind of mask, which
  the deposit evidence reads as chargeable ground (``deposit_sources.ip_volume_cells``).

A coincidence is the cells one magnetic body and one chargeable body share, kept in face-connected
pieces of at least ``MIN_BODY_CELLS`` cells: a smaller piece is a couple of cells, as it is for a
body.

The two representations of one magnetic scope, the scalar susceptibility and the MVI amplitude,
are compared the same way, cell by cell on each body's own lattice
(:func:`representation_overlap`): for each base body, the share of its cells the other model's
base bodies hold, the share where the other model reaches its own body level, and the share the
other does not interpret. Both models fit the same readings, so agreement between them is not
independent corroboration and disagreement is no veto (audit finding MAG-03); the shares are a
record beside each body and nothing selects or weighs by them.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation.body_inventory import ModelBodies
from mining_pipeline.core.interpretation.inventory_volumes import VolumeModel
from mining_pipeline.core.interpretation.target_table import MIN_BODY_CELLS

__all__ = [
    "Coincidence",
    "LatticeBody",
    "PaintedModel",
    "REPRESENTATION_OVERLAP",
    "chargeable_bodies",
    "coincidences",
    "inventory_bodies",
    "reframed",
    "representation_overlap",
    "representation_shares",
]


@dataclass(frozen=True)
class PaintedModel:
    """A model as the inventory painted it: ``model`` and its inventory ``result`` (lattice,
    each lattice cell's model cell and the interpretable mask), named by ``label``."""

    label: str
    model: VolumeModel
    result: ModelBodies

    @property
    def cell(self) -> float:
        if self.result.lattice is None:
            raise ValueError(f"{self.label}: the inventory painted no lattice")
        return self.result.lattice.cell

    @property
    def anchor(self) -> np.ndarray:
        """The lower corner of the model's lattice, from which its cells are counted."""

        if self.result.lattice is None:
            raise ValueError(f"{self.label}: the inventory painted no lattice")
        return np.asarray(self.result.lattice.origin, dtype=float)

    def _centres(self, index: np.ndarray, anchor=None) -> np.ndarray:
        """The centres of the cells ``index`` (whole cells along x, y and z from ``anchor``, the
        model's own lattice corner where none is given)."""

        start = self.anchor if anchor is None else np.asarray(anchor, dtype=float)
        return start + (np.asarray(index, float) + 0.5) * self.cell

    def _owners_at(self, points: np.ndarray) -> np.ndarray:
        """The model cell each point lies in as the model was painted (that of the lattice cell
        holding it); -1 where none was."""

        lattice, owner = self.result.lattice, self.result.owner
        if lattice is None or owner is None:
            raise ValueError(f"{self.label}: the inventory painted no lattice")
        flat = lattice.locate(points)
        found = np.full(len(flat), -1, dtype=np.int64)
        found[flat >= 0] = owner.ravel()[flat[flat >= 0]]
        return found

    def _owners(self, index: np.ndarray, anchor=None) -> np.ndarray:
        """The model cell each cell (``index``, counted from ``anchor``) was painted from, read at
        the cell's centre; -1 where none was."""

        return self._owners_at(self._centres(index, anchor))

    def values(self, index: np.ndarray, anchor=None) -> np.ndarray:
        """The model's value in each cell it interprets, NaN in every other cell; the cells are
        counted from ``anchor`` (the model's own lattice corner where none is given)."""

        return self.values_at(self._centres(index, anchor))

    def values_at(self, points, *, field: str | None = None, keep=None) -> np.ndarray:
        """The model's field ``field`` (its own where none is given) at each of ``points``
        (easting, northing, elevation), read from the model cell it was painted from, where
        ``keep`` (one flag per model cell; the ground the model interprets where none is given)
        admits that cell; NaN elsewhere."""

        owners = self._owners_at(np.asarray(points, dtype=float).reshape(-1, 3))
        admitted = np.asarray(self.result.keep if keep is None else keep, dtype=bool)
        values = np.asarray(self.model.arrays[field or self.model.field], dtype=float)
        held = owners >= 0
        held[held] = admitted[owners[held]]
        out = np.full(len(owners), np.nan)
        out[held] = values[owners[held]]
        return out

    def inside_doi(self, index: np.ndarray, anchor=None) -> np.ndarray | None:
        """Whether each cell (counted from ``anchor``, as :meth:`values` counts them) lies
        inside the depth of investigation the model is judged by (``judged`` at its
        ``doi_threshold``); ``None`` for a model judged by none."""

        if self.model.judged is None:
            return None
        owners = self._owners(index, anchor)
        doi = np.asarray(self.model.arrays[self.model.dois[self.model.judged]], dtype=float)
        inside = np.zeros(len(owners), dtype=bool)
        held = owners >= 0
        found = doi[owners[held]]
        inside[held] = np.isfinite(found) & (found >= 0) & (found <= self.model.doi_threshold)
        return inside


@dataclass(frozen=True)
class LatticeBody:
    """One body's cells (``index``: whole cells along x, y and z from the lower corner of
    ``painted``'s lattice) of ``painted``, cut at ``level`` for the reason ``level_basis``
    gives."""

    body_id: str
    painted: PaintedModel
    level: float
    level_basis: str
    index: np.ndarray

    @property
    def cells(self) -> int:
        return len(self.index)

    def field(self, margin: int = 2) -> tuple[np.ndarray, tuple[float, float, float], float]:
        """The body as one field to contour at 1: in each cell its model's value over the body's
        level, on a (z, y, x) grid around the body ``margin`` cells wide, with the grid's lower
        corner and cell. A cell of another body of the model, at or above the level, and a cell
        the model does not interpret are blank, which a contour counts as below the level, so the
        surface wraps this body alone and crosses between cells where its model falls below its
        level."""

        return _field(
            self.index,
            self.painted.cell,
            lambda index: self.painted.values(index) / self.level,
            margin,
            self.painted.anchor,
        )


def _field(
    index: np.ndarray,
    cell: float,
    ratio: Callable[[np.ndarray], np.ndarray],
    margin: int,
    anchor,
) -> tuple[np.ndarray, tuple[float, float, float], float]:
    """``ratio`` (a field that is at least 1 in exactly the cells of ``index`` and of other
    bodies) on a (z, y, x) grid around ``index`` ``margin`` cells wide, every cell of another body
    blank; with the grid's lower corner and ``cell``. The cells are counted from ``anchor``."""

    low = index.min(axis=0) - margin
    shape = index.max(axis=0) - low + 1 + margin
    nx, ny, nz = (int(size) for size in shape)
    iz, iy, ix = np.meshgrid(np.arange(nz), np.arange(ny), np.arange(nx), indexing="ij")
    grid = ratio(np.column_stack((ix.ravel(), iy.ravel(), iz.ravel())) + low).reshape(nz, ny, nx)
    own = np.zeros((nz, ny, nx), dtype=bool)
    local = index - low
    own[local[:, 2], local[:, 1], local[:, 0]] = True
    grid = np.where(own | ~(grid >= 1.0), grid, np.nan)
    corner = np.asarray(anchor, dtype=float) + low * cell
    return grid, (float(corner[0]), float(corner[1]), float(corner[2])), cell


def _index(points: np.ndarray, cell: float, anchor) -> np.ndarray:
    """Whole cells along x, y and z from ``anchor`` of lattice cell centres."""

    offsets = (np.asarray(points, float) - np.asarray(anchor, float)) / cell
    return np.rint(offsets - 0.5).astype(np.int64)


def reframed(body: LatticeBody, anchor) -> np.ndarray:
    """``body``'s cells counted on the lattice of its cell whose lower corner is ``anchor``.

    Each cell moves by the whole cells that make it the cell of that lattice which reads it: a
    lattice reads another model at its own cells' centres (:meth:`PaintedModel.values`), so its
    cell ``i`` reads the body's cell holding that centre, and the body's cell is counted as
    ``i``. Lattices offset by less than half a cell keep every cell's count; by more, every cell
    moves on by one. One rule both ways keeps the cells counted and the values read together.
    """

    offset = (body.painted.anchor - np.asarray(anchor, dtype=float)) / body.painted.cell
    return body.index + np.ceil(offset - 0.5).astype(np.int64)


def inventory_bodies(painted: PaintedModel) -> list[LatticeBody]:
    """The inventory's base bodies of a model, at the level it drew them: for a magnetic model
    the bodies the drill calculation and the deposit hypotheses read, for a chargeability fit
    the bodies the deposit hypotheses score."""

    level = painted.result.level
    if level is None:
        return []
    basis = str(painted.result.facts.get("level_set_by") or "percentile")
    return [
        LatticeBody(
            body.body_id,
            painted,
            float(level),
            f"the 90th percentile of the interpretable model, or its floor where higher "
            f"(set by the {basis})",
            _index(body.points, body.cell, painted.anchor),
        )
        for body in painted.result.bodies
    ]


def chargeable_bodies(painted: PaintedModel, threshold: float) -> list[LatticeBody]:
    """The face-connected regions of a chargeability model's interpretable cells at or above
    the chargeable ``threshold`` its run recorded, largest first, each of at least
    ``MIN_BODY_CELLS`` cells. They are numbered as the inventory numbers bodies, after the
    model's prefix and ``CT`` (chargeable threshold), so they are not taken for the
    inventory's own bodies of the model, which are cut at its 90th percentile."""

    from mining_pipeline.core.interpretation.target_geometry import connected_bodies

    result = painted.result
    if result.lattice is None or result.owner is None or result.keep is None:
        raise ValueError(f"{painted.label}: the inventory painted no lattice")
    if not (math.isfinite(threshold) and threshold > 0):
        raise ValueError(f"{painted.label}: a chargeable threshold must be positive")
    owner, keep = result.owner, np.asarray(result.keep, dtype=bool)
    values = np.asarray(painted.model.arrays[painted.model.field], dtype=float)
    grid = np.full(owner.shape, np.nan)
    painted_cells = owner >= 0
    grid[painted_cells] = np.where(keep[owner[painted_cells]], values[owner[painted_cells]], np.nan)
    lattice = result.lattice
    return [
        LatticeBody(
            f"{painted.model.prefix}CT{rank:02d}",
            painted,
            float(threshold),
            "the chargeable threshold the run recorded for the fit",
            _index(lattice.centres(mask), lattice.cell, painted.anchor),
        )
        for rank, mask in enumerate(
            connected_bodies(grid, threshold, min_cells=MIN_BODY_CELLS), start=1
        )
    ]


@dataclass(frozen=True)
class Coincidence:
    """The cells (``index``, counted on the magnetic body's lattice) a magnetic and a chargeable
    body share, in ``pieces`` face-connected pieces."""

    magnetic: LatticeBody
    chargeable: LatticeBody
    index: np.ndarray
    pieces: int

    @property
    def cell(self) -> float:
        return self.magnetic.painted.cell

    @property
    def anchor(self) -> np.ndarray:
        return self.magnetic.painted.anchor

    @property
    def centres(self) -> np.ndarray:
        """Its cells' centres (easting, northing, elevation)."""

        return self.anchor + (self.index + 0.5) * self.cell

    def facts(self, terrain_of: Callable | None = None) -> dict[str, Any]:
        """Its volume, the depth of its top below ``terrain_of`` (the shallowest top face of its
        cells below the ground at each cell's centre, never above the ground), the share of each
        body it holds and the share of its cells inside both models' depths of investigation.
        That share is 1 wherever both models are judged by a depth of investigation, since each
        body is drawn inside its own; it is ``None`` where a model is judged by none."""

        cell, centres = self.cell, self.centres
        depth = None
        if terrain_of is not None:
            ground = np.asarray(terrain_of(centres[:, 0], centres[:, 1]), float)
            tops = ground - (centres[:, 2] + cell / 2.0)
            if np.isfinite(tops).any():
                depth = max(0.0, float(np.nanmin(tops)))
        magnetic = self.magnetic.painted.inside_doi(self.index, self.anchor)
        chargeable = self.chargeable.painted.inside_doi(self.index, self.anchor)
        both = (
            None
            if magnetic is None or chargeable is None
            else float(np.count_nonzero(magnetic & chargeable)) / len(self.index)
        )
        return {
            "cells": len(self.index),
            "cell_m": cell,
            "volume_m3": len(self.index) * cell**3,
            "pieces": self.pieces,
            "depth_to_top_m": depth,
            "elevation_top_m": float(centres[:, 2].max() + cell / 2.0),
            "magnetic_share": len(self.index) / self.magnetic.cells,
            "chargeable_share": len(self.index) / self.chargeable.cells,
            "inside_both_doi_share": both,
        }

    def field(self, margin: int = 2) -> tuple[np.ndarray, tuple[float, float, float], float]:
        """The ground both models mark, as one field to contour at 1: in each cell the smaller of
        the magnetic value over its body's level and the chargeability over its threshold, on a
        (z, y, x) grid around the coincidence ``margin`` cells wide, with the grid's lower
        corner and cell. The field is at least 1 in exactly the cells both bodies hold, so a
        surface at 1 crosses between cells where the first of the two fields falls below its
        level. A cell of another coincidence, of a body no coincidence was kept for, or that
        either model does not interpret is blank, which a contour counts as below the level."""

        def joint(index: np.ndarray) -> np.ndarray:
            magnetic = self.magnetic.painted.values(index, self.anchor) / self.magnetic.level
            chargeable = self.chargeable.painted.values(index, self.anchor) / self.chargeable.level
            with np.errstate(invalid="ignore"):
                found = np.fmin(magnetic, chargeable)
                found[~(np.isfinite(magnetic) & np.isfinite(chargeable))] = np.nan
            return found

        return _field(self.index, self.cell, joint, margin, self.anchor)


def _cell_keys(left: np.ndarray, right: np.ndarray) -> tuple[np.ndarray, np.ndarray, Any, Any]:
    """One integer per cell of ``left`` and of ``right`` (rows of whole-cell indices), the same
    for the same cell, with the lower corner and span of the box holding both."""

    low = np.minimum(left.min(axis=0), right.min(axis=0))
    span = np.maximum(left.max(axis=0), right.max(axis=0)) - low + 1

    def key(index: np.ndarray) -> np.ndarray:
        shifted = index - low
        return (shifted[:, 0] * span[1] + shifted[:, 1]) * span[2] + shifted[:, 2]

    return key(left), key(right), low, span


def _within(index: np.ndarray, other: np.ndarray) -> np.ndarray:
    """Whether each cell of ``index`` is one of ``other``'s."""

    if not (len(index) and len(other)):
        return np.zeros(len(index), dtype=bool)
    mine, theirs, _low, _span = _cell_keys(index, other)
    return np.isin(mine, theirs)


def _shared(left: np.ndarray, right: np.ndarray) -> np.ndarray:
    """The cells (rows of whole-cell indices) both ``left`` and ``right`` hold."""

    mine, theirs, low, span = _cell_keys(left, right)
    keys = np.intersect1d(mine, theirs)
    z = keys % span[2]
    y = (keys // span[2]) % span[1]
    x = keys // (span[2] * span[1])
    return np.column_stack((x, y, z)) + low


def _pieces(index: np.ndarray) -> list[np.ndarray]:
    """The face-connected pieces of a set of cells of at least ``MIN_BODY_CELLS`` cells."""

    from mining_pipeline.core.interpretation.target_geometry import connected_bodies

    low = index.min(axis=0)
    local = index - low
    nx, ny, nz = (int(size) for size in local.max(axis=0) + 1)
    grid = np.full((nz, ny, nx), np.nan)
    grid[local[:, 2], local[:, 1], local[:, 0]] = 1.0
    found = []
    for mask in connected_bodies(grid, 1.0, min_cells=MIN_BODY_CELLS):
        iz, iy, ix = np.nonzero(mask)
        found.append(np.column_stack((ix, iy, iz)) + low)
    return found


def coincidences(
    magnetic: Sequence[LatticeBody], chargeable: Sequence[LatticeBody]
) -> list[Coincidence]:
    """Every magnetic body's coincidence with every chargeable body it shares at least one piece
    of ``MIN_BODY_CELLS`` face-connected cells with, largest first, counted on the magnetic
    body's lattice (:func:`reframed`). The two models' lattices must have the same cell, as
    every inventory lattice has."""

    found = []
    for left in magnetic:
        for right in chargeable:
            if not (left.cells and right.cells):
                continue
            if not math.isclose(left.painted.cell, right.painted.cell):
                raise ValueError(
                    f"{left.painted.label} and {right.painted.label} are painted on different "
                    "cells, so their cells cannot be compared"
                )
            other = reframed(right, left.painted.anchor)
            if (left.index.max(axis=0) < other.min(axis=0)).any() or (
                other.max(axis=0) < left.index.min(axis=0)
            ).any():
                continue
            shared = _shared(left.index, other)
            if len(shared) < MIN_BODY_CELLS:
                continue
            pieces = _pieces(shared)
            if pieces:
                found.append(Coincidence(left, right, np.vstack(pieces), len(pieces)))
    found.sort(key=lambda item: -len(item.index))
    return found


#: What every body's ``representation`` record says it is.
REPRESENTATION_OVERLAP = (
    "the scalar and MVI models of one scope fit the same readings under different assumptions "
    "(induced magnetisation along the inducing field, or a vector free in direction), so "
    "neither is the truth, their agreement is not independent corroboration and their "
    "disagreement is no veto. For each base body: the share of its cells the other model's base "
    "bodies, drawn at its own nominal level, hold (share_in_other_bodies, with their ids); the "
    "share where the other model reaches that level (share_above_other_level); and the share "
    "the other does not interpret (share_outside_other_support), which is unobserved there, not "
    "negative. Counted on the body's own 25 m lattice, the other model read at each cell's "
    "centre. A record only: nothing selects or weighs bodies by it."
)


def representation_shares(left: PaintedModel, right: PaintedModel) -> dict[str, dict[str, Any]]:
    """For each base body of ``left``, how far ``right``, the other representation of the same
    readings, holds its cells: the share of its cells inside ``right``'s base bodies and which
    bodies those are, the share where ``right`` reaches its own body level, and the share
    ``right`` does not interpret. Each body's cells are counted on its own lattice and ``right``
    is read at their centres (:func:`reframed`, :meth:`PaintedModel.values`)."""

    if not math.isclose(left.cell, right.cell):
        raise ValueError(
            f"{left.label} and {right.label} are painted on different cells, so their cells "
            "cannot be compared"
        )
    others = inventory_bodies(right)
    level = right.result.level
    placed = [(other.body_id, reframed(other, left.anchor)) for other in others]
    found: dict[str, dict[str, Any]] = {}
    for body in inventory_bodies(left):
        held = np.zeros(body.cells, dtype=bool)
        holders = []
        for other_id, index in placed:
            inside = _within(body.index, index)
            if inside.any():
                holders.append(other_id)
                held |= inside
        values = right.values(body.index, left.anchor)
        read = np.isfinite(values)
        found[body.body_id] = {
            "other_model": right.label,
            "cells": body.cells,
            "share_in_other_bodies": float(held.mean()),
            "other_bodies": holders,
            "other_level": None if level is None else float(level),
            "share_above_other_level": None
            if level is None
            else float(np.count_nonzero(read & (values >= level)) / body.cells),
            "share_outside_other_support": float(np.count_nonzero(~read) / body.cells),
        }
    return found


def representation_overlap(
    magnetic: Sequence[tuple[VolumeModel, ModelBodies]],
) -> dict[str, dict[str, Any]]:
    """:func:`representation_shares` both ways for every scope whose scalar and MVI models were
    both drawn, keyed by body id; a body of a scope with one model has no record."""

    by_scope: dict[str, dict[str, PaintedModel]] = {}
    for model, result in magnetic:
        if result.lattice is not None:
            by_scope.setdefault(model.scope, {})[model.tag] = PaintedModel(model.key, model, result)
    found: dict[str, dict[str, Any]] = {}
    for painted in by_scope.values():
        if {"SCALAR", "MVI"} <= painted.keys():
            found.update(representation_shares(painted["SCALAR"], painted["MVI"]))
            found.update(representation_shares(painted["MVI"], painted["SCALAR"]))
    return found
