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

Every local mesh spans the whole global mesh, so each tile's projection touches every global
cell. A tile keeps that projection as one local index and one volume fraction per global cell,
shared by the model components, and the products over all tiles run as parallel loops. Sparse
projection matrices, one per tile and component, held about 12 GiB for the whole-Zuun vector
fit and their per-tile products, run one tile at a time, took most of each iteration.
"""

from __future__ import annotations

import hashlib
import warnings
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

import numba
import numpy as np
from numba.typed import List
from scipy import sparse
from simpeg import maps
from simpeg.meta import MetaSimulation
from simpeg.props import HasModel

__all__ = ["Tile", "TiledSimulation", "plan_tiles", "tile_kernel_entries", "tiled_simulation"]

#: Global cells handled together by one thread of the adjoint projection.
_BLOCK_CELLS = 4096

# numba.prange is declared as a class but is a range at run time; typed as such so the loops
# type-check. Numba recognises the same object inside compiled functions.
_prange = cast(Callable[[int], range], numba.prange)


@dataclass(frozen=True)
class Tile:
    """One tile: the readings it holds (indices into the prepared observations), its mesh,
    and where every global active cell lands in that mesh.

    ``cell`` is the index, among the local active cells, of the local cell containing each
    global active cell; ``weight`` is the fraction of that local cell's volume the global cell
    fills. A local cell's value is the volume average of the global cells it contains.
    """

    rows: np.ndarray
    mesh: object
    local_active: np.ndarray
    cell: np.ndarray
    weight: np.ndarray

    @property
    def local_cells(self) -> int:
        return int(np.count_nonzero(self.local_active))


def _projection(local, centres, volumes):
    """(local active mask, local index, volume fraction) of the global active cells.

    The same averaging as SimPEG's ``TileMap``, and the same arithmetic, so the projected
    models are identical: each local value is the sum, in global cell order, of the global
    values times ``(1 / local volume) * global volume``.
    """

    containing = np.asarray(local.get_containing_cells(centres), dtype=np.int64)
    local_active = np.zeros(local.n_cells, dtype=bool)
    local_active[containing] = True
    index = np.cumsum(local_active) - 1
    weight = (1.0 / np.asarray(local.cell_volumes)[containing]) * volumes
    return local_active, index[containing].astype(np.int32), weight


@numba.njit(parallel=True)
def _gather(values, cells, weights, starts, sizes, components, out):
    """``out`` (zeroed, every tile's local vector end to end) += each tile's projection of
    ``values`` (the global vector, component blocks end to end)."""

    count = values.shape[0] // components
    for tile in _prange(len(cells)):
        cell = cells[tile]
        weight = weights[tile]
        for component in range(components):
            base = starts[tile] + component * sizes[tile]
            offset = component * count
            for index in range(count):
                out[base + cell[index]] += weight[index] * values[offset + index]


@numba.njit(parallel=True)
def _scatter(local, cells, weights, starts, sizes, components, out):
    """``out`` (zeroed, the global vector) += the adjoint projection of every tile's local
    vector, tile by tile in order, so each global value sums its tiles in a fixed order."""

    count = out.shape[0] // components
    for block in _prange((count + _BLOCK_CELLS - 1) // _BLOCK_CELLS):
        first = block * _BLOCK_CELLS
        last = min(count, first + _BLOCK_CELLS)
        for tile in range(len(cells)):
            cell = cells[tile]
            weight = weights[tile]
            for component in range(components):
                base = starts[tile] + component * sizes[tile]
                offset = component * count
                for index in range(first, last):
                    out[offset + index] += weight[index] * local[base + cell[index]]


class _Projections:
    """The volume-averaging projections of a set of tiles, applied to all of them at once."""

    def __init__(self, tiles: list[Tile], components: int):
        self.components = int(components)
        self.count = len(tiles[0].cell)
        self.sizes = np.array([tile.local_cells for tile in tiles], dtype=np.int64)
        lengths = self.components * self.sizes
        self.starts = np.concatenate(([0], np.cumsum(lengths)[:-1])).astype(np.int64)
        self.bounds = [(int(s), int(s + n)) for s, n in zip(self.starts, lengths, strict=True)]
        self.total = int(lengths.sum())
        self.cells = List([tile.cell for tile in tiles])
        self.weights = List([tile.weight for tile in tiles])

    def forward(self, values):
        out = np.zeros(self.total)
        _gather(
            np.ascontiguousarray(values, dtype=np.float64),
            self.cells,
            self.weights,
            self.starts,
            self.sizes,
            self.components,
            out,
        )
        return out

    def adjoint(self, local):
        out = np.zeros(self.components * self.count)
        _scatter(
            np.ascontiguousarray(local, dtype=np.float64),
            self.cells,
            self.weights,
            self.starts,
            self.sizes,
            self.components,
            out,
        )
        return out


def plan_tiles(
    mesh,
    active,
    locations,
    topography,
    *,
    size_m: float,
    buffer_m: float,
    minimum_readings: int = 20,
    ground_level_offset: int | None = 2,
    surface_levels: int = 0,
) -> list[Tile]:
    """Square tiles of ``size_m`` over the readings, each with its own coarsened mesh.

    A tile holding fewer than ``minimum_readings`` joins the nearest larger tile, so no local
    mesh is refined around a handful of edge readings. Each local mesh is refined like the
    global one (``inversion_mesh.refine_ground``, its ground cells split ``surface_levels``
    times as the global mesh's are) over the tile's ground points and any within ``buffer_m``
    of it, so sources just across a tile edge keep full resolution. Everywhere else the ground
    is followed by cells ``2**ground_level_offset`` model cells wide.
    On the Zuun regional scope (1 km tiles, 250 m buffer, offset 2) the tiled prediction of the
    untiled MVI model differed by 0.5 nT RMS against a 2 nT noise floor, with a 44.6 GiB kernel
    reduced to 6.6 GiB.
    """

    from discretize import TreeMesh

    from mining_pipeline.core.magnetics.inversion_mesh import refine_ground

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
    cell_centres = np.asarray(mesh.cell_centers)[active]
    cell_volumes = np.asarray(mesh.cell_volumes)[active]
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
                ground,
                level=local.max_level - ground_level_offset - surface_levels,
                finalize=False,
            )
        refine_ground(local, ground[near], levels=surface_levels)
        local_active, cell, weight = _projection(local, cell_centres, cell_volumes)
        tiles.append(
            Tile(rows=rows, mesh=local, local_active=local_active, cell=cell, weight=weight)
        )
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
    """The global map, then one tile's volume-averaging projection.

    SimPEG's MetaSimulation needs one mapping per simulation; the tiled simulation's own model
    update and Jacobian products project every tile at once instead of calling these.
    """

    def __init__(self, tile: Tile, shared: _GlobalMap, components: int):
        self._tile = _Projections([tile], components)
        super().__init__(nP=self._tile.components * self._tile.count)
        self._shared = shared

    @property
    def shape(self):
        return (self._tile.total, self._tile.components * self._tile.count)

    def _transform(self, m):
        return self._tile.forward(self._shared.transform(m))

    def deriv(self, m, v=None):
        operator = _TileDerivative(self._tile, self._shared.derivative(m))
        return operator if v is None else operator @ v


class _TileDerivative:
    """A tile's projection after the global map's derivative, applied without forming it."""

    def __init__(self, tile: _Projections, derivative, adjoint: bool = False):
        self.tile = tile
        self.derivative = derivative
        self.adjoint = adjoint
        local, global_ = tile.total, tile.components * tile.count
        self.shape = (global_, local) if adjoint else (local, global_)

    def __matmul__(self, x):
        if self.adjoint:
            return self.derivative.T @ self.tile.adjoint(x)
        return self.tile.forward(self.derivative @ x)

    @property
    def T(self):
        return _TileDerivative(self.tile, self.derivative, not self.adjoint)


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
        self._projections = _Projections(tiles, components)
        self._count = self._projections.count
        mappings = [_GlobalThenTile(tile, self._shared, components) for tile in tiles]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            super().__init__(simulations, mappings)
        self._grams = OrderedDict()
        self._gram_builds = 0

    @property
    def model(self):
        return self._model

    @model.setter
    def model(self, value):
        # SimPEG's rule for when a model counts as new, then every tile's local model at once.
        updated = HasModel.model.fset(self, value)
        if not updated:
            return
        if value is None:
            for sim in self.simulations:
                sim.model = None
            return
        local = self._projections.forward(self._shared.transform(self._model))
        for sim, (start, stop) in zip(self.simulations, self._projections.bounds, strict=True):
            sim.model = local[start:stop]

    # Every local simulation is built in ``tiled_simulation`` with an identity map and total
    # field readings only, so its Jacobian is its kernel G, which SimPEG multiplies in the
    # kernel's own precision. The products below make the same calls on G, without the
    # identity-map derivative SimPEG rebuilds for every tile and product.
    def Jvec(self, m, v, f=None):
        self.model = m
        local = self._projections.forward(self._shared.derivative(self.model) @ v)
        return np.concatenate(
            [
                np.asarray(sim.G @ local[start:stop].astype(sim.sensitivity_dtype, copy=False))
                for sim, (start, stop) in zip(
                    self.simulations, self._projections.bounds, strict=True
                )
            ]
        )

    def Jtvec(self, m, v, f=None):
        self.model = m
        local = np.empty(self._projections.total)
        for index, (sim, (start, stop)) in enumerate(
            zip(self.simulations, self._projections.bounds, strict=True)
        ):
            part = v[self._data_offsets[index] : self._data_offsets[index + 1]]
            local[start:stop] = sim.G.T @ part.astype(sim.sensitivity_dtype, copy=False)
        return self._shared.derivative(self.model).T @ self._projections.adjoint(local)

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
        for index, (sim, tile) in enumerate(zip(self.simulations, self._tiles, strict=True)):
            part = weights[self._data_offsets[index] : self._data_offsets[index + 1]]
            if self._components == 3:
                local = sim._build_cell_gram(np.ascontiguousarray(part))
            else:
                local = np.atleast_2d(sim.getJtJdiag(sim.model, W=sparse.diags(np.sqrt(part))))
            gram += local[:, tile.cell] * tile.weight**2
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
            "active_cells": tile.local_active,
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
