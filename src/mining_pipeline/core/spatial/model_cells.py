"""The cells of a 3-D cell model (an inversion's octree or any mesh of cells) around a set of
points, as read from its VTK grid, for a drawing that interpolates between their centres.

A section cut from a 3-D model is drawn between the centres of the model's cells in three
dimensions (``products.section_interpolation.cut_cells``), so it needs more than the cells the
section cuts: the cells touching them, on either side of the section, whose tents stand over it,
and the cells touching those, which set how far those tents reach. :func:`cells_around` reads
them once from the loaded model, with their extents and values, while the reader reads each
point's own cell.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

__all__ = ["AROUND_CELLS", "CellsAround", "cell_boxes", "cells_around"]

#: A cell is read around a set of points where one lies within this many of its own widths (its
#: largest side) of its centre on every axis. Two rings of cells around each point are needed:
#: the cells touching the one holding it, and the cells touching those. Where cells touching one
#: another differ in size by at most a factor of two, as an octree's do, a cell of the second
#: ring lies at most six and a half of its own widths from the point: half its own width, and
#: the two cells on the way at most two and four of its widths.
AROUND_CELLS = 7.0


@dataclass(frozen=True)
class CellsAround:
    """Cells of one model around a set of points: their numbers in the model (``ids``, in
    ascending order), each cell's extent from its lowest corner (``low``) to its highest
    (``high``), easting, northing and elevation, and each field's value (``values``, NaN where
    the cell holds none)."""

    ids: np.ndarray
    low: np.ndarray
    high: np.ndarray
    values: dict[str, np.ndarray]

    @property
    def centre(self) -> np.ndarray:
        return (self.low + self.high) / 2.0

    def touching(self, tolerance: float = 1e-3) -> tuple[np.ndarray, np.ndarray]:
        """Which of these cells touch one another, sharing a face, an edge or a corner (neither
        lying more than ``tolerance`` metres beyond the other on any axis): for cell ``i`` its
        neighbours are ``indices[indptr[i]:indptr[i + 1]]``, positions among these cells."""

        from scipy.spatial import KDTree

        count = len(self.ids)
        extent = self.high - self.low
        centre = self.centre
        shapes, which = np.unique(np.round(extent, 6), axis=0, return_inverse=True)
        which = np.ravel(which)
        members = [np.flatnonzero(which == shape) for shape in range(len(shapes))]
        trees = [KDTree(centre[own]) for own in members]
        first, second = [], []
        # Cells of one shape at a time, so the search radius is each pair of shapes' own.
        for a in range(len(shapes)):
            for b in range(a, len(shapes)):
                reach = float(((shapes[a] + shapes[b]) / 2.0).max()) + tolerance
                near = trees[a].sparse_distance_matrix(
                    trees[b], reach, p=np.inf, output_type="ndarray"
                )
                first.append(members[a][near["i"]])
                second.append(members[b][near["j"]])
        i = np.concatenate(first) if first else np.zeros(0, int)
        j = np.concatenate(second) if second else np.zeros(0, int)
        apart = np.maximum(self.low[i] - self.high[j], self.low[j] - self.high[i])
        keep = (i != j) & (apart <= tolerance).all(axis=1)
        i, j = i[keep], j[keep]
        pairs = np.unique(np.c_[np.r_[i, j], np.r_[j, i]], axis=0)
        indptr = np.r_[0, np.cumsum(np.bincount(pairs[:, 0], minlength=count))]
        return indptr, pairs[:, 1]

    def local(self, ids) -> np.ndarray:
        """The position among these cells of each of the model's cells ``ids``, -1 where one is
        not among them."""

        ids = np.asarray(ids)
        if not len(self.ids):
            return np.full(ids.shape, -1)
        at = np.minimum(np.searchsorted(self.ids, ids), len(self.ids) - 1)
        return np.where(self.ids[at] == ids, at, -1)


def cell_boxes(mesh) -> tuple[np.ndarray, np.ndarray]:
    """Each cell's extent in a pyvista grid: its lowest and its highest corner (easting,
    northing, elevation). A model cell is a box, so its corners are its extent."""

    points = np.asarray(mesh.points, float)
    offsets = np.asarray(mesh.offset)
    corners = points[np.asarray(mesh.cell_connectivity)]
    starts = offsets[:-1]
    return (
        np.minimum.reduceat(corners, starts, axis=0),
        np.maximum.reduceat(corners, starts, axis=0),
    )


def cells_around(
    mesh, values: dict[str, np.ndarray], points, boxes=None, *, widths: float = AROUND_CELLS
) -> CellsAround:
    """The cells of ``mesh`` whose centre lies within ``widths`` of their own widths (the cell's
    largest side) of any of ``points`` (easting, northing, elevation) on every axis, with each of
    ``values``' fields (one value per cell of the mesh). ``boxes`` are the cells' extents
    (:func:`cell_boxes`) where the caller has read them already."""

    from scipy.spatial import KDTree

    points = np.asarray(points, float).reshape(-1, 3)
    points = points[np.isfinite(points).all(axis=1)]
    low, high = cell_boxes(mesh) if boxes is None else boxes
    empty = CellsAround(
        np.zeros(0, int), np.zeros((0, 3)), np.zeros((0, 3)),
        {name: np.zeros(0) for name in values},
    )  # fmt: skip
    if not len(points) or not len(low):
        return empty
    width = (high - low).max(axis=1)
    reach = widths * width
    # The cells whose reach can meet the points' extent at all, before measuring each.
    near = np.all(
        (high + reach[:, None] >= points.min(axis=0))
        & (low - reach[:, None] <= points.max(axis=0)),
        axis=1,
    )
    candidates = np.flatnonzero(near)
    if not len(candidates):
        return empty
    # A section's points lie a display pixel apart, far closer than a cell's width: measured from
    # one point per half of the smallest cell, each reach widened by the half that rounding may
    # move a point, the same cells are read at a fraction of the cost.
    grain = float(width[candidates].min()) / 2.0
    points = np.unique(np.round(points / grain), axis=0) * grain
    tree = KDTree(points)
    centre = (low[candidates] + high[candidates]) / 2.0
    keep = np.zeros(len(candidates), bool)
    # Cells of one width at a time, so each search stops at that width's own reach.
    for size in np.unique(width[candidates]):
        same = width[candidates] == size
        limit = widths * size + grain / 2.0
        distance, _ = tree.query(centre[same], p=np.inf, distance_upper_bound=limit * (1 + 1e-9))
        keep[same] = distance <= limit
    ids = candidates[keep]
    return CellsAround(
        ids=ids,
        low=low[ids],
        high=high[ids],
        values={name: np.asarray(field, float)[ids] for name, field in values.items()},
    )
