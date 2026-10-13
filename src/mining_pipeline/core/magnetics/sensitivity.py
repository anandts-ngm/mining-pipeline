"""Exact local vector sensitivity weights without a dense spherical Jacobian."""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from collections.abc import Callable
from typing import cast

import numpy as np
from numpy.typing import NDArray
from scipy import sparse
from simpeg import maps
from simpeg.potential_fields.magnetics.simulation import (
    NUMBA_FUNCTIONS_3D,
    Simulation3DIntegral,
)


def mapped_diagonal(gram, derivative, count: int):
    """diag(J.T W.T W J) of a cell-wise vector mapping, from each cell's Cartesian Gram.

    ``gram`` holds the six distinct entries (xx, yy, zz, xy, xz, yz) per cell; ``derivative``
    is the mapping's sparse derivative, whose 3x3 block per cell sits on the diagonals offset by
    whole multiples of ``count``.
    """

    result = np.empty((3, count), dtype=np.float64)
    for parameter in range(3):
        local = []
        for component in range(3):
            offset = (parameter - component) * count
            first = min(parameter, component) * count
            local.append(derivative.diagonal(offset)[first : first + count])
        dx, dy, dz = local
        result[parameter] = (
            gram[0] * dx**2
            + gram[1] * dy**2
            + gram[2] * dz**2
            + 2 * (gram[3] * dx * dy + gram[4] * dx * dz + gram[5] * dy * dz)
        )
    # Each quadratic form is nonnegative; cancellation can leave roundoff below zero.
    return np.maximum(result.reshape(-1), 0.0)


class TmiVectorSimulation(Simulation3DIntegral):
    """Preserve the prism forward operator and include its component cross terms.

    Spherical parameters mix the three Cartesian components within each cell. Their
    exact weighted Jacobian diagonal therefore needs the six distinct entries of
    each cell's Cartesian Gram matrix, rather than its three diagonal entries alone.
    Geometry is fixed for this simulation's lifetime, as it is for SimPEG's cached G.
    Separate weights retain separate Grams; nonlinear model changes only remap them.
    """

    def __init__(self, *, gram_block_bytes=64 * 2**20, **kwargs):
        super().__init__(**kwargs)
        if gram_block_bytes < 3 * np.dtype(np.float64).itemsize:
            raise ValueError("vector sensitivity workspace must hold at least one cell")
        self._gram_block_bytes = int(gram_block_bytes)
        self._cell_grams = OrderedDict()
        self._gram_builds = 0
        self._gram_peak_workspace_bytes = 0
        self._gram_peak_block_bytes = 0
        self._gram_peak_scratch_bytes = 0
        self._gram_peak_compact_geometry_bytes = 0
        self._gram_peak_workers = 0
        self._gram_geometry_sha256 = self._geometry_identity()

    def getJtJdiag(self, m, W=None, f=None):
        """Compute diag(J.T W.T W J) for the supported Cartesian/spherical TMI maps."""
        if (
            self.model_type != "vector"
            or self.engine != "choclo"
            or self.is_amplitude_data
            or type(self.chiMap) not in {maps.IdentityMap, maps.SphericalSystem}
            or any(
                list(components) != ["tmi"]
                for components, _ in self._get_components_and_receivers()
            )
        ):
            raise NotImplementedError(
                "exact cell-Gram sensitivities require Choclo TMI vector data and "
                "an IdentityMap or SphericalSystem mapping"
            )
        if self._geometry_identity() != self._gram_geometry_sha256:
            raise ValueError("fixed magnetic geometry changed; create a fresh simulation")
        self.model = m
        weights = self._squared_weights(W)
        key = hashlib.sha256(weights.tobytes()).hexdigest()
        if key not in self._cell_grams:
            # Evict before allocation so a third Gram cannot temporarily exceed the retained limit.
            if len(self._cell_grams) == 2:
                self._cell_grams.popitem(last=False)
            self._cell_grams[key] = self._build_cell_gram(weights)
            self._gram_builds += 1
            # Directives use error weights; published Cartesian sensitivity is unweighted.
            # Keeping these two identities prevents either request from rebuilding the other.
        self._cell_grams.move_to_end(key)
        gram = self._cell_grams[key]
        if type(self.chiMap) is maps.IdentityMap:
            return gram[:3].reshape(-1).copy()
        return self._mapped_diagonal(gram)

    def _squared_weights(self, W):
        if W is None:
            return np.ones(self.survey.nD, dtype=np.float64)
        if W.shape != (self.survey.nD, self.survey.nD):
            raise ValueError("magnetic sensitivity weights must match the survey")
        diagonal = np.asarray(W.diagonal(), dtype=np.float64)
        if sparse.issparse(W):
            off_diagonal = W - sparse.diags(diagonal)
            is_diagonal = not np.any(off_diagonal.data)
        else:
            is_diagonal = np.array_equal(W, np.diag(diagonal))
        if not is_diagonal or not np.isfinite(diagonal).all():
            raise ValueError("magnetic sensitivity weights must be finite and diagonal")
        return np.ascontiguousarray(diagonal**2)

    def _geometry_identity(self):
        digest = hashlib.sha256()
        nodes = (
            self.mesh.total_nodes if hasattr(type(self.mesh), "total_nodes") else self.mesh.nodes
        )
        for array in (
            nodes,
            self.mesh.cell_nodes,
            self.mesh.origin,
            *self.mesh.h,
            self.active_cells,
            self.survey.source_field.b0,
        ):
            values = np.ascontiguousarray(array)
            digest.update(str((values.shape, values.dtype.str)).encode())
            digest.update(memoryview(values).cast("B"))
        for components, receivers in self._get_components_and_receivers():
            values = np.ascontiguousarray(receivers, dtype="<f8")
            digest.update(str((list(components), values.shape)).encode())
            digest.update(memoryview(values).cast("B"))
        digest.update(str((self.engine, self.store_sensitivities, self.sensitivity_dtype)).encode())
        return digest.hexdigest()

    def _build_cell_gram(self, weights):
        gram = np.zeros((6, self.nC), dtype=np.float64)
        nodes, cell_nodes = self._get_active_nodes()
        for cells, row_chunk, tile_nodes, tile_cells in self._cell_tiles(nodes, cell_nodes):
            for first_row, block in self._kernel_blocks(cells, row_chunk, tile_nodes, tile_cells):
                self._accumulate_gram(
                    gram[:, cells], weights[first_row : first_row + len(block)], block
                )
                # Release the tile before the iterator allocates the next one.
                del block
        return gram

    @staticmethod
    def _accumulate_gram(gram, weights, block):
        gx, gy, gz = np.split(block, 3, axis=1)
        for index, (left, right) in enumerate(
            ((gx, gx), (gy, gy), (gz, gz), (gx, gy), (gx, gz), (gy, gz))
        ):
            gram[index] += np.einsum("i,ij,ij->j", weights, left, right, dtype=np.float64)

    def _cell_tiles(self, nodes, cell_nodes):
        if self.store_sensitivities != "forward_only":
            cell_chunk = min(self.nC, self._gram_block_bytes // 24)
            for first in range(0, self.nC, cell_chunk):
                cells = slice(first, min(first + cell_chunk, self.nC))
                yield (
                    cells,
                    max(1, self._gram_block_bytes // (24 * (cells.stop - cells.start))),
                    nodes,
                    cell_nodes,
                )
            return

        from numba import get_num_threads

        threads = get_num_threads() if self.numba_parallel else 1
        receivers = max(len(locations) for _, locations in self._get_components_and_receivers())
        index_size = np.dtype(np.intp).itemsize
        geometry_per_cell = 8 * (3 * 8 + index_size)
        scratch_per_cell_worker = 6 * 8 * 8
        small_scratch_per_worker = 8 * index_size
        workers = min(
            threads,
            receivers,
            (self._gram_block_bytes - geometry_per_cell)
            // (scratch_per_cell_worker + small_scratch_per_worker + 24),
        )
        if workers < 1:
            minimum = geometry_per_cell + scratch_per_cell_worker + small_scratch_per_worker + 24
            raise ValueError(
                "vector sensitivity workspace must hold at least one cell, "
                f"including Choclo kernel scratch ({minimum} bytes)"
            )
        cell_chunk = min(
            self.nC,
            (self._gram_block_bytes - workers * small_scratch_per_worker)
            // (geometry_per_cell + workers * (scratch_per_cell_worker + 24)),
        )
        for first in range(0, self.nC, cell_chunk):
            cells = slice(first, min(first + cell_chunk, self.nC))
            unique, inverse = np.unique(cell_nodes[cells], return_inverse=True)
            tile_nodes = np.ascontiguousarray(nodes[unique], dtype=np.float64)
            tile_cells = inverse.reshape((-1, 8))
            del unique, inverse
            fixed = tile_nodes.nbytes + tile_cells.nbytes
            scratch = 6 * len(tile_nodes) * 8 + 8 * tile_cells.dtype.itemsize
            row_bytes = 24 * len(tile_cells)
            if self._gram_block_bytes >= fixed + workers * (scratch + row_bytes):
                row_chunk = (self._gram_block_bytes - fixed - workers * scratch) // row_bytes
            else:
                row_chunk = (self._gram_block_bytes - fixed) // (scratch + row_bytes)
            # Above the actual thread count, more rows add output memory but no live workers.
            if row_chunk > workers and workers < min(threads, receivers):
                row_chunk = workers
            yield cells, max(1, row_chunk), tile_nodes, tile_cells

    def _record_workspace(self, block_bytes, scratch_bytes=0, geometry_bytes=0, workers=0):
        self._gram_peak_block_bytes = max(self._gram_peak_block_bytes, block_bytes)
        self._gram_peak_scratch_bytes = max(self._gram_peak_scratch_bytes, scratch_bytes)
        self._gram_peak_compact_geometry_bytes = max(
            self._gram_peak_compact_geometry_bytes, geometry_bytes
        )
        self._gram_peak_workers = max(self._gram_peak_workers, workers)
        self._gram_peak_workspace_bytes = max(
            self._gram_peak_workspace_bytes, block_bytes + scratch_bytes + geometry_bytes
        )

    def _kernel_blocks(self, cells: slice, row_chunk: int, nodes, cell_nodes):
        if self.store_sensitivities != "forward_only":
            matrix = self.G
            if not isinstance(matrix, np.ndarray):
                raise TypeError("stored magnetic kernel must be an array")
            matrix = cast(NDArray[np.float32 | np.float64], matrix)
            count = int(self.nC)
            first_cell, last_cell = int(cells.start), int(cells.stop)
            for first in range(0, int(self.survey.nD), row_chunk):
                rows = slice(first, min(first + row_chunk, int(self.survey.nD)))
                yield (
                    first,
                    np.concatenate(
                        [
                            matrix[
                                rows,
                                slice(first_cell + axis * count, last_cell + axis * count),
                            ]
                            for axis in range(3)
                        ],
                        axis=1,
                    ),
                )
                self._record_workspace(
                    (rows.stop - rows.start) * 3 * (last_cell - first_cell) * matrix.dtype.itemsize
                )
            return

        # Use the same Choclo prism kernel as G/Jvec/Jtvec, with bounded receiver/cell tiles.
        # No global G, spherical J, or per-parameter forward probes are needed.
        kernel = cast(
            Callable[..., None], NUMBA_FUNCTIONS_3D["sensitivity"]["tmi"][self.numba_parallel]
        )
        from numba import get_num_threads

        threads = get_num_threads() if self.numba_parallel else 1
        first_row = 0
        for _, receivers in self._get_components_and_receivers():
            for first in range(0, len(receivers), row_chunk):
                locations = receivers[first : first + row_chunk]
                block = np.empty((len(locations), 3 * (cells.stop - cells.start)), dtype=np.float64)
                kernel(
                    locations,
                    nodes,
                    block,
                    cell_nodes,
                    self.survey.source_field.b0,
                    1 / (4 * np.pi),
                    False,
                )
                workers = min(threads, len(locations))
                scratch = workers * (6 * len(nodes) * 8 + 8 * cell_nodes.dtype.itemsize)
                self._record_workspace(
                    block.nbytes, scratch, nodes.nbytes + cell_nodes.nbytes, workers
                )
                yield first_row + first, block
                del block
            first_row += len(receivers)

    def _mapped_diagonal(self, gram):
        return mapped_diagonal(gram, self.chiDeriv, int(self.nC))

    @property
    def sensitivity_diagonal_metadata(self):
        return {
            "method": "EXACT_TMI_CELL_GRAM",
            "mapping": type(self.chiMap).__name__,
            "geometry_sha256": self._gram_geometry_sha256,
            "weight_sha256": list(self._cell_grams),
            "gram_builds": self._gram_builds,
            "gram_cache_bytes": sum(value.nbytes for value in self._cell_grams.values()),
            "gram_cache_maximum_bytes": 2 * 6 * int(self.nC) * np.dtype(np.float64).itemsize,
            "kernel_workspace_limit_bytes": self._gram_block_bytes,
            "kernel_workspace_peak_bytes": self._gram_peak_workspace_bytes,
            "kernel_output_block_peak_bytes": self._gram_peak_block_bytes,
            "kernel_scratch_peak_bytes": self._gram_peak_scratch_bytes,
            "kernel_compact_geometry_peak_bytes": self._gram_peak_compact_geometry_bytes,
            "kernel_worker_peak_count": self._gram_peak_workers,
            "memory_scope": (
                "The exact-diagonal kernel-call limit includes its output block, compact node/cell arrays, "
                "and six float64 node arrays plus eight indices per live Choclo receiver worker. "
                "It excludes node-compaction temporaries, persistent float64 Grams (up to 96 bytes per cell), "
                "mapping derivatives, retained G, mesh, other forward/Jacobian kernels and other solver state."
            ),
            "scope": "Fixed simulation mesh, active cells, TMI acquisition and forward precision; two weight identities.",
        }
