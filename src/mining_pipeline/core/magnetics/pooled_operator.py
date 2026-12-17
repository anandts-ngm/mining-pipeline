"""The pooled forward operator of block-averaged bins (``pooled_bins.py``) as SimPEG
simulations: SimPEG's own Choclo total-field kernels evaluated at each bin's readings and
projected onto the bins, for the scalar and the vector (MVI) fits, tiled or not."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from typing import cast

import numpy as np
from scipy import sparse
from simpeg.potential_fields.magnetics.simulation import (
    NUMBA_FUNCTIONS_3D,
    Simulation3DIntegral,
)

from mining_pipeline.core.magnetics.pooled_bins import BLOCK_BYTES, PooledReadings
from mining_pipeline.core.magnetics.sensitivity import TmiVectorSimulation

#: SimPEG's constant of the prism kernel, 1 / (4 pi).
_CONSTANT = 1.0 / (4.0 * np.pi)


def tmi_simulation(kind: str, options: dict, readings: PooledReadings | None = None):
    """The total-field simulation of a fit: SimPEG's integral simulation at the survey's
    receivers (the exact Cartesian Gram sensitivity, ``TmiVectorSimulation``, for an MVI fit),
    or, given ``readings``, its pooled counterpart, whose survey is the bins'."""

    if readings is None:
        if kind == "vector":
            return TmiVectorSimulation(model_type="vector", **options)
        return Simulation3DIntegral(**options)
    if kind == "vector":
        return PooledVectorSimulation(readings=readings, model_type="vector", **options)
    return PooledScalarSimulation(readings=readings, **options)


class _Pooled(Simulation3DIntegral):
    """The pooled forward operator: SimPEG's Choclo TMI kernels at the readings, projected onto
    the bins. Placed first in a simulation's bases; the simulation's survey holds the bins (its
    receivers count the data, and stand at the bins' centres)."""

    def __init__(self, *, readings: PooledReadings, block_bytes: int = BLOCK_BYTES, **kwargs):
        if int(block_bytes) < 8:
            raise ValueError("a pooled kernel block must hold at least one entry")
        self._readings = readings
        self._projection = readings.projection()
        self._block_bytes = int(block_bytes)
        super().__init__(**kwargs)
        if readings.bins != self.survey.nD:
            raise ValueError("pooled readings must cover every datum of the survey")
        for components, _receivers in self._get_components_and_receivers():
            if list(components) != ["tmi"]:
                raise NotImplementedError("only total-field data are pooled")

    def _choclo(self, name: str) -> Callable[..., None]:
        return cast(Callable[..., None], NUMBA_FUNCTIONS_3D[name]["tmi"][self.numba_parallel])

    @property
    def _columns(self) -> int:
        return int(self.nC) * (1 if self.model_type == "scalar" else 3)

    def _forward(self, model):
        nodes, cell_nodes = self._get_active_nodes()
        fields = np.zeros(len(self._readings.weights), dtype=np.float64)
        self._choclo("forward")(
            self._readings.positions,
            nodes,
            model,
            fields,
            cell_nodes,
            self.survey.source_field.b0,
            _CONSTANT,
            self.model_type == "scalar",
        )
        return np.asarray(self._projection @ fields).astype(self.sensitivity_dtype, copy=False)

    def _sensitivity_matrix_transpose_dot_vec(self, vector):
        nodes, cell_nodes = self._get_active_nodes()
        result = np.zeros(self._columns)
        self._choclo("gt_dot_v")(
            self._readings.positions,
            nodes,
            cell_nodes,
            self.survey.source_field.b0,
            _CONSTANT,
            self.model_type == "scalar",
            np.ascontiguousarray(self._projection.T @ np.asarray(vector, dtype=np.float64)),
            result,
        )
        return result

    def _sensitivity_matrix(self):
        shape = (int(self.survey.nD), self._columns)
        if self.store_sensitivities == "disk":
            matrix = np.memmap(
                self.sensitivity_path, shape=shape, dtype=self.sensitivity_dtype, mode="w+"
            )
        else:
            matrix = np.empty(shape, dtype=self.sensitivity_dtype)
        count = int(self.nC)
        for bins, cells, block in self._pooled_blocks():
            width = cells.stop - cells.start
            for axis in range(block.shape[1] // width):
                matrix[bins, cells.start + axis * count : cells.stop + axis * count] = block[
                    :, axis * width : (axis + 1) * width
                ]
        return matrix

    def _gtg_diagonal_without_building_g(self, weights):
        diagonal = np.zeros(self._columns)
        count = int(self.nC)
        weights = np.asarray(weights, dtype=np.float64)
        for bins, cells, block in self._pooled_blocks():
            width = cells.stop - cells.start
            part = np.einsum("i,ij,ij->j", weights[bins], block, block)
            for axis in range(block.shape[1] // width):
                diagonal[cells.start + axis * count : cells.stop + axis * count] += part[
                    axis * width : (axis + 1) * width
                ]
        return diagonal

    def _pooled_blocks(self) -> Iterator[tuple[slice, slice, np.ndarray]]:
        """The pooled kernel in blocks: (bins, active cells, the rows of those bins over those
        cells, float64), the cells' columns component by component as SimPEG lays them out.

        A block holds whole bins, as many as fit ``block_bytes`` with their readings' kernel; the
        cells are split, each block over its own compact nodes, only where the bin with the most
        readings would not fit over every cell. Neither split changes an entry: each is its
        bin's readings' kernel summed in their order by one sparse product.
        """

        nodes, cell_nodes = self._get_active_nodes()
        scalar = self.model_type == "scalar"
        components = 1 if scalar else 3
        kernel = self._choclo("sensitivity")
        starts = self._readings.starts
        positions, weights = self._readings.positions, self._readings.weights
        most = int(np.diff(starts).max())
        count = int(self.nC)
        cell_chunk = max(1, min(count, self._block_bytes // (8 * components * most)))
        for first_cell in range(0, count, cell_chunk):
            cells = slice(first_cell, min(first_cell + cell_chunk, count))
            if cell_chunk >= count:
                block_nodes, block_cells = nodes, cell_nodes
            else:
                unique, inverse = np.unique(cell_nodes[cells], return_inverse=True)
                block_nodes = np.ascontiguousarray(nodes[unique], dtype=np.float64)
                block_cells = inverse.reshape((-1, 8))
            width = components * (cells.stop - cells.start)
            capacity = max(1, self._block_bytes // (8 * width))
            first = 0
            while first < self._readings.bins:
                last = int(np.searchsorted(starts, starts[first] + capacity, side="right")) - 1
                last = min(max(last, first + 1), self._readings.bins)
                rows = slice(int(starts[first]), int(starts[last]))
                block = np.empty((rows.stop - rows.start, width), dtype=np.float64)
                kernel(
                    positions[rows],
                    block_nodes,
                    block,
                    block_cells,
                    self.survey.source_field.b0,
                    _CONSTANT,
                    scalar,
                )
                projection = sparse.csr_matrix(
                    (
                        weights[rows],
                        np.arange(rows.stop - rows.start),
                        starts[first : last + 1] - starts[first],
                    ),
                    shape=(last - first, rows.stop - rows.start),
                )
                yield slice(first, last), cells, np.asarray(projection @ block)
                del block
                first = last


class PooledScalarSimulation(_Pooled):
    """SimPEG's scalar integral simulation with each datum its bin's pooled response."""


class PooledVectorSimulation(_Pooled, TmiVectorSimulation):
    """The MVI simulation (exact Cartesian Gram sensitivities) with each datum its bin's pooled
    response."""

    def _geometry_identity(self):
        digest = hashlib.sha256(super()._geometry_identity().encode())
        digest.update(self._readings.identity().encode())
        return digest.hexdigest()

    def _build_cell_gram(self, weights):
        if self.store_sensitivities != "forward_only":
            return super()._build_cell_gram(weights)
        gram = np.zeros((6, self.nC), dtype=np.float64)
        for bins, cells, block in self._pooled_blocks():
            self._accumulate_gram(gram[:, cells], weights[bins], block)
            self._record_workspace(block.nbytes)
        return gram
