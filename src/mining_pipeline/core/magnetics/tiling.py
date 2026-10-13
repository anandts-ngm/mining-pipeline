"""Tiled magnetic forward operators: each tile of readings on its own coarsened global mesh.

A dense prism sensitivity is readings x cells. For ten thousand averaged readings over four
hundred thousand cells it does not fit in memory, so SimPEG recomputes it for every product and
a vector inversion takes hours. A reading barely sees cells kilometres away, so each tile of
readings gets a local octree with the global mesh's origin and base cell, refined only under the
tile and a buffer around it and coarse beyond. Every local cell is then a union of global cells:
the projection from the global model is exact volume averaging and each global cell lands in
exactly one local cell of each tile, which keeps the sensitivity diagonal exact.

The global model map (identity, or spherical for vector inversions) is applied once, before
the projection, because averaging amplitudes and angles across cells would be wrong; only
Cartesian magnetisation can be averaged.
"""

from __future__ import annotations

import hashlib
import warnings
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np
from scipy import sparse
from simpeg import maps
from simpeg.meta import MetaSimulation

__all__ = ["Tile", "TiledSimulation", "plan_tiles", "tile_kernel_entries", "tiled_simulation"]


@dataclass(frozen=True)
class Tile:
    """One tile: the readings it holds (indices into the prepared observations) and its mesh."""

    rows: np.ndarray
    mesh: object
    projection: maps.TileMap

    @property
    def local_cells(self) -> int:
        return int(self.projection.local_active.sum())


def plan_tiles(
    mesh,
    active,
    locations,
    topography,
    *,
    size_m: float,
    buffer_m: float,
    components: int,
    minimum_readings: int = 20,
    ground_level_offset: int | None = 2,
) -> list[Tile]:
    """Square tiles of ``size_m`` over the readings, each with its own coarsened mesh.

    A tile holding fewer than ``minimum_readings`` joins the nearest larger tile, so no local
    mesh is refined around a handful of edge readings. Each local mesh is refined like the
    global one (two cells per octree level around the ground) over the tile's ground points and
    any within ``buffer_m`` of it, so sources just across a tile edge keep full resolution.
    Everywhere else the ground is followed by cells ``2**ground_level_offset`` base cells wide.
    On the Zuun regional scope (1 km tiles, 250 m buffer, offset 2) the tiled prediction of the
    untiled MVI model differed by 0.5 nT RMS against a 2 nT noise floor, with a 44.6 GiB kernel
    reduced to 6.6 GiB.
    """

    from discretize import TreeMesh

    xy = np.asarray(locations, dtype=float)[:, :2]
    ground = np.asarray(topography, dtype=float)
    origin = xy.min(axis=0)
    keys = np.floor((xy - origin) / size_m).astype(np.int64)
    unique, label = np.unique(keys, axis=0, return_inverse=True)
    label = label.reshape(-1)
    counts = np.bincount(label, minlength=len(unique))
    centres = np.array([xy[label == k].mean(axis=0) for k in range(len(unique))])
    large = np.flatnonzero(counts >= minimum_readings)
    if not len(large):
        large = np.array([int(np.argmax(counts))])
    for small in np.flatnonzero(counts < minimum_readings):
        if small in large:
            continue
        nearest = large[np.argmin(np.hypot(*(centres[large] - centres[small]).T))]
        label[label == small] = nearest
    tiles = []
    for k in np.unique(label):
        rows = np.flatnonzero(label == k)
        low = xy[rows].min(axis=0) - buffer_m
        high = xy[rows].max(axis=0) + buffer_m
        near = np.all((ground[:, :2] >= low) & (ground[:, :2] <= high), axis=1)
        local = TreeMesh(mesh.h, origin=mesh.origin, diagonal_balance=True)
        if ground_level_offset is not None:
            # Far cells that straddle the ground average magnetisation with air, lifting the
            # source towards the readings; a bounded cell size along all the ground limits that.
            local.refine_surface(
                ground, level=local.max_level - ground_level_offset, finalize=False
            )
        local.refine_surface(ground[near], padding_cells_by_level=[2, 2], finalize=True)
        projection = maps.TileMap(mesh, active, local, components=components)
        tiles.append(Tile(rows=rows, mesh=local, projection=projection))
    return tiles


def tile_kernel_entries(tiles: list[Tile], components: int) -> int:
    """Total dense sensitivity entries over all tiles."""

    return int(sum(len(tile.rows) * tile.local_cells * components for tile in tiles))


class _GlobalMap:
    """The global model map shared by every tile, with its derivative cached per model."""

    def __init__(self, mapping):
        self.mapping = mapping
        self._model = None
        self._transform = None
        self._derivative = None

    def _refresh(self, m):
        if self._model is None or not np.array_equal(self._model, m):
            self._model = np.array(m, copy=True)
            self._transform = self.mapping * m
            self._derivative = sparse.csr_matrix(self.mapping.deriv(m))

    def transform(self, m):
        self._refresh(m)
        return self._transform

    def derivative(self, m):
        self._refresh(m)
        return self._derivative


class _GlobalThenTile(maps.IdentityMap):
    """The global map, then one tile's volume-averaging projection."""

    def __init__(self, projection: sparse.spmatrix, shared: _GlobalMap):
        super().__init__(nP=projection.shape[1])
        self._projection = sparse.csr_matrix(projection)
        self._shared = shared

    @property
    def shape(self):
        return self._projection.shape

    def _transform(self, m):
        return self._projection @ self._shared.transform(m)

    def deriv(self, m, v=None):
        operator = _Product(self._projection, self._shared.derivative(m))
        return operator if v is None else operator @ v


class _Product:
    """``left @ right`` applied without forming it: the product of a tile projection and the
    global map's derivative would hold the full global block structure once per tile."""

    def __init__(self, left, right):
        self.left = left
        self.right = right
        self.shape = (left.shape[0], right.shape[1])

    def __matmul__(self, x):
        return self.left @ (self.right @ x)

    @property
    def T(self):
        return _Product(self.right.T, self.left.T)


class TiledSimulation(MetaSimulation):
    """Tiles of one magnetic survey treated as one simulation of the global model.

    The local simulations hold their own kernels and work on Cartesian (or scalar) local models
    through an identity map; ``global_map`` turns the inversion's model into that Cartesian
    model once for all tiles. The sensitivity diagonal sums each tile's exact per-cell Gram on
    the global cells it averages, then applies the global map's derivative cell by cell.
    """

    def __init__(self, simulations, tiles: list[Tile], global_map, *, components: int):
        self._shared = _GlobalMap(global_map)
        self._components = int(components)
        self._tiles = tiles
        self._count = int(tiles[0].projection.P.shape[1] // components)
        mappings = [_GlobalThenTile(tile.projection.P, self._shared) for tile in tiles]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            super().__init__(simulations, mappings)
        self._assignments = [self._assignment(tile) for tile in tiles]
        self._grams = OrderedDict()
        self._gram_builds = 0

    def _assignment(self, tile: Tile):
        """(local cell, global cell, averaging weight) for every global active cell."""

        local_count = tile.local_cells
        first = sparse.coo_matrix(sparse.csr_matrix(tile.projection.P)[:local_count, : self._count])
        if len(first.col) != self._count or len(np.unique(first.col)) != self._count:
            raise ValueError("a tile projection must place every global cell in one local cell")
        return first.row, first.col, first.data

    @property
    def global_map(self):
        return self._shared.mapping

    @global_map.setter
    def global_map(self, mapping):
        self._shared.mapping = mapping
        self._shared._model = None
        self.model = None

    def _squared_weights(self, W):
        if W is None:
            return np.ones(self.survey.nD)
        diagonal = W.diagonal() if hasattr(W, "diagonal") else np.asarray(W)
        return np.asarray(diagonal, dtype=np.float64) ** 2

    def _global_gram(self, weights):
        rows = 6 if self._components == 3 else 1
        gram = np.zeros((rows, self._count))
        for index, sim in enumerate(self.simulations):
            part = weights[self._data_offsets[index] : self._data_offsets[index + 1]]
            if self._components == 3:
                local = sim._build_cell_gram(np.ascontiguousarray(part))
            else:
                local = np.atleast_2d(sim.getJtJdiag(sim.model, W=sparse.diags(np.sqrt(part))))
            cells, columns, values = self._assignments[index]
            gram[:, columns] += local[:, cells] * values**2
        return gram

    def getJtJdiag(self, m, W=None, f=None):
        self.model = m
        weights = self._squared_weights(W)
        key = hashlib.sha256(np.ascontiguousarray(weights).tobytes()).hexdigest()
        if key not in self._grams:
            if len(self._grams) == 2:
                self._grams.popitem(last=False)
            self._grams[key] = self._global_gram(weights)
            self._gram_builds += 1
        self._grams.move_to_end(key)
        gram = self._grams[key]
        if self._components == 1:
            return (self._shared.derivative(m).diagonal() ** 2) * gram[0]
        if type(self.global_map) is maps.IdentityMap:
            return gram[:3].reshape(-1).copy()
        from mining_pipeline.core.magnetics.sensitivity import mapped_diagonal

        return mapped_diagonal(gram, self._shared.derivative(m), self._count)

    @property
    def sensitivity_diagonal_metadata(self):
        return {
            "method": "EXACT_TMI_CELL_GRAM_TILED"
            if self._components == 3
            else "EXACT_SCALAR_DIAGONAL_TILED",
            "mapping": type(self.global_map).__name__,
            "tiles": len(self._tiles),
            "gram_builds": self._gram_builds,
            "scope": "Each global cell lies in exactly one local cell per tile, so summing the "
            "tiles' per-cell Grams on the global cells is exact for the tiled operator.",
        }


def tiled_simulation(tiles: list[Tile], prepared, *, kind: str, parameters: dict, global_map):
    """The tiled simulation of ``prepared``, its data in tile order, and that order.

    ``order`` lists the prepared observation indices in the simulation's data order, so a
    prediction ``p`` maps back as ``out[order] = p``.
    """

    from simpeg import data
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics.sensitivity import TmiVectorSimulation

    components = 3 if kind == "vector" else 1
    simulations = []
    for index, tile in enumerate(tiles):
        receiver = magnetics.receivers.Point(prepared["locations"][tile.rows], components=["tmi"])
        source = magnetics.sources.UniformBackgroundField(
            receiver_list=[receiver],
            amplitude=prepared["amplitude"],
            inclination=prepared["inclination"],
            declination=prepared["declination"],
        )
        local_parameters = dict(parameters)
        if "sensitivity_path" in local_parameters:
            path = str(local_parameters["sensitivity_path"])
            local_parameters["sensitivity_path"] = path.replace(".dat", f"_tile{index:03d}.dat")
        options = {
            "survey": magnetics.survey.Survey(source),
            "mesh": tile.mesh,
            "chiMap": maps.IdentityMap(nP=components * tile.local_cells),
            "active_cells": tile.projection.local_active,
            "engine": "choclo",
            **local_parameters,
        }
        simulations.append(
            TmiVectorSimulation(model_type="vector", **options)
            if kind == "vector"
            else magnetics.simulation.Simulation3DIntegral(**options)
        )
    simulation = TiledSimulation(simulations, tiles, global_map, components=components)
    order = np.concatenate([tile.rows for tile in tiles])
    observed = data.Data(
        simulation.survey,
        dobs=np.asarray(prepared["observed"])[order],
        standard_deviation=np.asarray(prepared["uncertainty"])[order],
    )
    return simulation, observed, order
