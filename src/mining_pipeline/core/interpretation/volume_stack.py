"""Where several kinds of evidence coincide in the ground, and where they only appear to.

A magnetic body, a chargeable zone, a favourable lithology and a soil anomaly over the same
ground is the case for a drill hole. Counting how many of them land in each voxel is the
obvious way to find that, and it is wrong, because the four do not describe the same kind of
space:

* a magnetic inversion is a **volume** - it has a value everywhere inside its mesh;
* an IP line inverted in 2.5-D is a **section** - it has values on one vertical plane and
  says nothing about ground off the line, at any depth;
* soil geochemistry is a **surface** - it has no depth information whatsoever;
* a geological model is a volume, but only inside its own extent.

Stack those naively and a soil sample is projected three hundred metres down, an IP zone is
smeared sideways across ground no electrode ever saw, and a cell reports four agreeing
datasets where only two could have spoken. A coincidence count reads as corroboration, so
that overstatement is worse than a missing product.

So every cell carries two numbers. ``present`` is how many kinds of evidence assert something
there; ``support`` is how many *could*, given where each kind is entitled to speak. Two of two
is strong and two of four is weak, and a bare "2" hides which one you have. The invariant that
makes this hold - a surface layer supports one cell per column at the terrain, a section layer
only cells near its own line - is enforced when a layer is built, not left to the caller.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np

__all__ = [
    "EvidenceVolume",
    "VoxelGrid",
    "coincidence_summary",
    "section_layer",
    "stack_evidence",
    "surface_layer",
    "topmost_ground",
    "volume_layer",
]

Dimensionality = Literal["volume", "section", "surface"]


@dataclass(frozen=True)
class VoxelGrid:
    """A regular block model: an origin at a cell corner, one cell size, a shape in cells."""

    origin: tuple[float, float, float]
    cell: float
    shape: tuple[int, int, int]

    @property
    def count(self) -> int:
        return int(self.shape[0] * self.shape[1] * self.shape[2])

    def centres(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Cell-centre coordinates along each axis, in metres."""

        axes = [
            self.origin[axis] + (np.arange(self.shape[axis]) + 0.5) * self.cell for axis in range(3)
        ]
        return axes[0], axes[1], axes[2]

    def empty(self) -> np.ndarray:
        return np.zeros(self.shape, dtype=bool)

    def top_layer(self) -> np.ndarray:
        """The grid's own top slice, which is the ground only if the grid was built to it.

        A grid cut from an inversion mesh reaches well above the terrain - the octree is
        padded upwards - so its top slice is air. Use :func:`topmost_ground` whenever a
        terrain mask is available; this is the right answer only for a grid whose last
        layer is the surface by construction.
        """

        mask = self.empty()
        mask[:, :, -1] = True
        return mask


@dataclass(frozen=True)
class EvidenceVolume:
    """One kind of evidence: where it asserts something, and where it may assert anything.

    ``support`` is the larger claim and the more important one. A layer whose support is
    everywhere is asserting that it could have spoken about every cell in the model, which
    for a surface sample or a single section is false.
    """

    name: str
    dimensionality: Dimensionality
    present: np.ndarray
    support: np.ndarray

    def __post_init__(self) -> None:
        if self.present.shape != self.support.shape:
            raise ValueError(f"{self.name}: present and support must share a shape")
        outside = self.present & ~self.support
        if outside.any():
            raise ValueError(
                f"{self.name}: {int(outside.sum())} cell(s) assert evidence outside the ground "
                "this layer supports, which would report a coincidence nothing could have seen"
            )


def volume_layer(name: str, present: np.ndarray, support: np.ndarray) -> EvidenceVolume:
    """Evidence with a value everywhere inside its own extent - an inversion, a model."""

    return EvidenceVolume(
        name=name,
        dimensionality="volume",
        present=np.asarray(present, bool),
        support=np.asarray(support, bool),
    )


def section_layer(
    name: str,
    present: np.ndarray,
    *,
    grid: VoxelGrid,
    line_easting: np.ndarray,
    line_northing: np.ndarray,
    half_width_m: float,
    min_elevation_m: float | None = None,
) -> EvidenceVolume:
    """Evidence on one vertical plane, supported only within ``half_width_m`` of its line.

    A 2.5-D inversion has no width. Giving it one is unavoidable - a voxel model has to put
    it somewhere - but the width is a declared tolerance, not a finding, and beyond it the
    layer supports nothing. ``min_elevation_m`` cuts support off below the deepest ground
    the line's own data reached, so a zone is not counted against ground the survey never
    resolved. It is an elevation rather than a depth because the only surface a voxel grid
    knows is its own top slice, and on a grid cut from an inversion mesh that is air.
    """

    from shapely.geometry import LineString, MultiPoint

    eastings, northings, elevations = grid.centres()
    mesh_e, mesh_n = np.meshgrid(eastings, northings, indexing="ij")
    line = np.column_stack(
        (np.asarray(line_easting, dtype=float), np.asarray(line_northing, dtype=float))
    )
    if len(line) < 2:
        raise ValueError(f"{name}: a section needs at least two line vertices")
    # Distance to the line itself, not to its vertices. A survey line is recorded as a
    # handful of stations, and measuring to the nearest one would support blobs around each
    # station and abandon the ground between them - which is exactly where it walked.
    corridor = LineString(line).buffer(float(half_width_m))
    points = MultiPoint(np.column_stack((mesh_e.ravel(), mesh_n.ravel())))
    inside = np.array([corridor.covers(point) for point in points.geoms])
    column = inside.reshape(mesh_e.shape)
    support = np.repeat(column[:, :, None], grid.shape[2], axis=2)
    if min_elevation_m is not None:
        support[:, :, elevations < float(min_elevation_m)] = False
    return EvidenceVolume(
        name=name,
        dimensionality="section",
        present=np.asarray(present, bool) & support,
        support=support,
    )


def topmost_ground(mask: np.ndarray) -> np.ndarray:
    """The highest cell of each column that ``mask`` calls ground; nothing where it has none.

    The ground is where a surface sample was taken, and on a grid cut from an inversion mesh
    it is nowhere near the top of the grid. A terrain mask is the only thing that knows the
    difference, so a surface layer given one puts its evidence at the terrain instead.
    """

    ground = np.asarray(mask, bool)
    if ground.ndim != 3:
        raise ValueError("a ground mask is a 3-D array of cells")
    top = np.zeros(ground.shape, dtype=bool)
    # argmax over the reversed depth axis is the highest True cell in each column.
    highest = ground.shape[2] - 1 - np.argmax(ground[:, :, ::-1], axis=2)
    rows, columns = np.nonzero(ground.any(axis=2))
    top[rows, columns, highest[rows, columns]] = True
    return top


def surface_layer(
    name: str,
    present_columns: np.ndarray,
    *,
    grid: VoxelGrid,
    below_ground: np.ndarray | None = None,
    sampled_columns: np.ndarray | None = None,
) -> EvidenceVolume:
    """Evidence sampled at the ground and nowhere else.

    ``present_columns`` is a 2-D map of columns that carry an anomaly. It is lifted into one
    cell per column: a soil sample is a statement about the surface, and carrying it down a
    column would manufacture depth the sampling never had.

    ``below_ground`` is the terrain mask that says which cell that is. Without it the grid's
    own top slice is taken as the ground, which is true only of a grid built to the terrain;
    an anomaly placed in the air above the ground coincides with nothing and reads as a
    dataset that found nothing.

    ``sampled_columns`` is where the survey actually took a sample. Omitting it claims the
    survey covered every column in the grid, and where two samples clip the corner of a
    block that turns 2 of 2 agreeing into 2 of 3 over the whole block - a soil survey
    reported as having looked at ground it never visited and found nothing there.
    """

    columns = np.asarray(present_columns, bool)
    if columns.shape != grid.shape[:2]:
        raise ValueError(f"{name}: a surface map must match the grid's plan shape")
    if below_ground is None:
        support = grid.top_layer()
    else:
        ground = np.asarray(below_ground, bool)
        if ground.shape != grid.shape:
            raise ValueError(f"{name}: a ground mask must match the grid's shape")
        support = topmost_ground(ground)
    if sampled_columns is not None:
        sampled = np.asarray(sampled_columns, bool)
        if sampled.shape != grid.shape[:2]:
            raise ValueError(f"{name}: a sampled map must match the grid's plan shape")
        unsampled = int(np.count_nonzero(columns & ~sampled))
        if unsampled:
            raise ValueError(
                f"{name}: {unsampled} column(s) carry an anomaly where the survey took no "
                "sample, so the anomaly and the coverage disagree about the same ground"
            )
        support = support & sampled[:, :, None]
    # A column the grid holds no ground for cannot carry its sample anywhere, and dropping
    # one quietly would lose evidence in the one direction this module exists to prevent.
    homeless = int(np.count_nonzero(columns & ~support.any(axis=2)))
    if homeless:
        raise ValueError(
            f"{name}: {homeless} anomalous column(s) sit over ground this grid does not "
            "reach, so their samples have nowhere to go; clip the map or extend the grid"
        )
    present = support & columns[:, :, None]
    return EvidenceVolume(name=name, dimensionality="surface", present=present, support=support)


def stack_evidence(grid: VoxelGrid, layers: list[EvidenceVolume]):
    """One row per cell that any layer supports, with what asserts evidence there.

    Cells no layer can speak about are dropped rather than reported as zero coincidence: a
    row saying "nothing agrees here" over ground nobody surveyed is not a finding.
    """

    import pandas as pd

    if not layers:
        raise ValueError("a stack needs at least one evidence layer")
    for layer in layers:
        if layer.present.shape != grid.shape:
            raise ValueError(f"{layer.name}: shape {layer.present.shape} is not the grid's")
    support_count = np.sum([layer.support for layer in layers], axis=0)
    present_count = np.sum([layer.present for layer in layers], axis=0)
    keep = support_count > 0
    eastings, northings, elevations = grid.centres()
    mesh_e, mesh_n, mesh_z = np.meshgrid(eastings, northings, elevations, indexing="ij")
    table = {
        "easting_m": mesh_e[keep],
        "northing_m": mesh_n[keep],
        "elevation_m": mesh_z[keep],
        "present": present_count[keep].astype(int),
        "support": support_count[keep].astype(int),
    }
    for layer in layers:
        table[f"{layer.name}_present"] = layer.present[keep]
        table[f"{layer.name}_support"] = layer.support[keep]
    frame = pd.DataFrame(table)
    # The honest headline. A cell where every kind of evidence that could speak does is
    # corroborated; one where two of four do is a partial look, and the ratio says which.
    frame["agreement"] = frame["present"] / frame["support"]
    return frame


def coincidence_summary(table, layers: list[EvidenceVolume]) -> dict[str, object]:
    """What the stack found, stated so a partial look cannot read as a full one."""

    if table is None or not len(table):
        return {
            "cells": 0,
            "layers": [f"{layer.name} ({layer.dimensionality})" for layer in layers],
            "cells_by_present_and_support": [],
            "fully_agreeing_cells": 0,
            "max_support_anywhere": 0,
            "layer_count": len(layers),
            "cells_where_every_layer_could_speak": 0,
        }
    present = np.asarray(table["present"], dtype=int)
    support = np.asarray(table["support"], dtype=int)
    combinations, counts = np.unique(np.stack((present, support)), axis=1, return_counts=True)
    return {
        "cells": int(present.size),
        "layers": [f"{layer.name} ({layer.dimensionality})" for layer in layers],
        "cells_by_present_and_support": [
            {
                "present": int(combinations[0, index]),
                "support": int(combinations[1, index]),
                "cells": int(counts[index]),
            }
            for index in range(combinations.shape[1])
        ],
        "fully_agreeing_cells": int(np.count_nonzero((support > 1) & (present == support))),
        "max_support_anywhere": int(support.max()),
        "layer_count": len(layers),
        "cells_where_every_layer_could_speak": int(np.count_nonzero(support == len(layers))),
    }
