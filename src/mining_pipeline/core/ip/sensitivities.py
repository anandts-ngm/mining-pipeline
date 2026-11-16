"""Exact float64 DC/IP sensitivities stored and applied in bounded row blocks."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

import numpy as np
from scipy.sparse import issparse
from scipy.sparse.linalg import LinearOperator


class DiskSensitivity(LinearOperator):
    """An owned, nonpersistent Jacobian; no operation reads more than one row block."""

    def __init__(self, shape, batch_rows, *, directory=None, fingerprint=""):
        self.batch_rows = batch_rows
        self.fingerprint = fingerprint
        self._temporary = TemporaryDirectory(prefix="mining-ip-sensitivity-", dir=directory)
        self.directory = Path(self._temporary.name)
        self._blocks = []
        self._rows = 0
        self._complete = False
        self._closed = False
        super().__init__(dtype=np.dtype("float64"), shape=shape)
        if shutil.disk_usage(self.directory).free < shape[0] * shape[1] * 8:
            self.close()
            raise OSError("Insufficient disk space for the bounded IP sensitivity matrix")

    def append(self, block):
        values = np.ascontiguousarray(block, dtype=np.float64)
        if (
            self._closed
            or self._complete
            or values.ndim != 2
            or values.shape[1] != self.shape[1]
            or not 0 < values.shape[0] <= self.batch_rows
            or self._rows + values.shape[0] > self.shape[0]
            or not np.isfinite(values).all()
        ):
            raise ValueError("Invalid or nonfinite bounded sensitivity block")
        path = self.directory / f"{len(self._blocks):08d}.bin"
        values.tofile(path)
        digest = hashlib.sha256(memoryview(values).cast("B")).hexdigest()
        self._blocks.append((self._rows, values.shape[0], path, digest))
        self._rows += values.shape[0]

    def finish(self):
        if self._closed or self._rows != self.shape[0]:
            raise ValueError("Bounded sensitivity rows do not cover every observation")
        self._complete = True

    def blocks(self):
        if self._closed or not self._complete:
            raise ValueError("Bounded sensitivity matrix is closed or incomplete")
        for start, rows, path, expected in self._blocks:
            count = rows * self.shape[1]
            if path.is_symlink() or path.stat().st_size != count * 8:
                raise ValueError("Bounded sensitivity block changed or is incomplete")
            values = np.fromfile(path, dtype=np.float64, count=count)
            if (
                values.size != rows * self.shape[1]
                or hashlib.sha256(memoryview(values).cast("B")).hexdigest() != expected
            ):
                raise ValueError("Bounded sensitivity block changed or is incomplete")
            yield slice(start, start + rows), values.reshape(rows, self.shape[1])

    def _matvec(self, x):
        result = np.empty(self.shape[0], dtype=np.float64)
        for rows, block in self.blocks():
            result[rows] = block @ np.asarray(x).reshape(-1)
        return result

    def _rmatvec(self, x):
        result = np.zeros(self.shape[1], dtype=np.float64)
        for rows, block in self.blocks():
            result += block.T @ np.asarray(x).reshape(-1)[rows]
        return result

    def weighted_normal_product(self, vector, weights, *, curvature=None, row_scale=None):
        """``J^T S J v`` with ``S`` the product of the weights, curvature and row scale on each
        reading. ``vector`` may be an ``(n, k)`` block, whose columns then share each pass over
        the stored blocks (``_weighted_normal_block``): a posterior's data term is applied to
        dozens of directions at once, and a pass reads the whole Jacobian from disk."""

        if np.ndim(vector) == 2:
            return self._weighted_normal_block(
                vector, weights, curvature=curvature, row_scale=row_scale
            )
        vector = np.asarray(vector, dtype=np.float64).reshape(-1)
        weights = np.asarray(weights, dtype=np.float64)
        if vector.shape != (self.shape[1],) or weights.shape != (self.shape[0],):
            raise ValueError("Normal-product vector and weights must match sensitivity dimensions")
        if not np.isfinite(vector).all() or not np.isfinite(weights).all():
            raise ValueError("Normal-product vector and weights must be finite")
        factors = [weights]
        if curvature is not None:
            factors.append(np.asarray(curvature, dtype=np.float64))
        factors.append(weights)
        if row_scale is not None:
            factors.insert(0, np.asarray(row_scale, dtype=np.float64))
            factors.append(factors[0])
        if any(
            factor.shape != weights.shape or not np.isfinite(factor).all() for factor in factors
        ):
            raise ValueError("Normal-product scaling must be finite and match every observation")
        result = np.zeros(self.shape[1], dtype=np.float64)
        for rows, block in self.blocks():
            projected = block @ vector
            # Truncated CG is sensitive to rounding; retain the original multiplication order.
            for factor in factors:
                projected = factor[rows] * projected
            result += block.T @ projected
        return result

    def _weighted_normal_block(self, vectors, weights, *, curvature=None, row_scale=None):
        """``weighted_normal_product`` of each column of ``vectors``, one pass over the blocks.

        The fits never call it: a column's result may differ from the single vector's in the
        last bits, since a matrix product sums in another order."""

        vectors = np.asarray(vectors, dtype=np.float64)
        scale = np.square(np.asarray(weights, dtype=np.float64))
        if curvature is not None:
            scale = scale * np.asarray(curvature, dtype=np.float64)
        if row_scale is not None:
            scale = scale * np.square(np.asarray(row_scale, dtype=np.float64))
        if vectors.shape[0] != self.shape[1] or scale.shape != (self.shape[0],):
            raise ValueError("Normal-product vectors and weights must match sensitivity dimensions")
        if not np.isfinite(vectors).all() or not np.isfinite(scale).all():
            raise ValueError("Normal-product vectors and weights must be finite")
        result = np.zeros(vectors.shape, dtype=np.float64)
        for rows, block in self.blocks():
            result += block.T @ (scale[rows, None] * (block @ vectors))
        return result

    def weighted_diagonal(self, weights):
        weights = np.asarray(weights, dtype=np.float64)
        if weights.shape != (self.shape[0],) or not np.isfinite(weights).all():
            raise ValueError("Sensitivity weights must be finite and match every observation")
        result = np.zeros(self.shape[1], dtype=np.float64)
        for rows, block in self.blocks():
            for row, weight in zip(block, weights[rows], strict=True):
                result += weight * (row * row)
        return result

    def close(self):
        self._closed = True
        self._temporary.cleanup()


def _array_digest(digest, values):
    array = np.ascontiguousarray(values)
    if array.dtype.hasobject:
        raise ValueError("Sensitivity identity must contain numerical arrays")
    digest.update(str((array.shape, array.dtype)).encode())
    digest.update(memoryview(array).cast("B"))


def _geometry_identity(simulation):
    digest = hashlib.sha256()
    digest.update(str((type(simulation.mesh).__name__, simulation.mesh.dim)).encode())
    for array in (simulation.mesh.cell_centers, simulation.mesh.h_gridded):
        _array_digest(digest, array)
    digest.update(str(simulation.bc_type).encode())
    if simulation.surface_faces is not None:
        _array_digest(digest, simulation.surface_faces)
    for source in simulation.survey.source_list:
        digest.update(type(source).__name__.encode())
        _array_digest(digest, source.location)
        _array_digest(digest, source.current)
        for receiver in source.receiver_list:
            digest.update(
                str(
                    (
                        type(receiver).__name__,
                        receiver.projField,
                        receiver.orientation,
                        receiver.data_type,
                    )
                ).encode()
            )
            _array_digest(digest, receiver.locations)
            if receiver.data_type == "apparent_resistivity":
                _array_digest(digest, receiver.geometric_factor[source])
    return digest.hexdigest()


def _operator_identity(simulation, model, is_ip):
    digest = hashlib.sha256()
    mapping = simulation.etaMap if is_ip else simulation.sigmaMap
    _array_digest(digest, simulation.sigma if is_ip else mapping * model)
    derivative = mapping.deriv(model)
    digest.update(str((type(mapping).__name__, mapping.shape)).encode())
    if issparse(derivative):
        derivative = derivative.tocsr()
        for array in (derivative.data, derivative.indices, derivative.indptr):
            _array_digest(digest, array)
    else:
        _array_digest(digest, derivative)
    return digest.hexdigest()


def assemble_sensitivity(simulation, model, fields, *, batch_rows, directory, fingerprint):
    if simulation._mini_survey is not None:
        raise ValueError(
            "Bounded sensitivity assembly requires the original, non-miniaturized survey"
        )
    matrix = DiskSensitivity(
        (simulation.survey.nD, model.size), batch_rows, directory=directory, fingerprint=fingerprint
    )
    try:
        # This is the pinned SimPEG adjoint assembly, slicing sparse receiver rows
        # before densification so neither J nor a full receiver RHS enters RAM.
        for source in simulation.survey.source_list:
            potential = fields[source, simulation._solutionType].copy()
            for receiver in source.receiver_list:
                projection = receiver.evalDeriv(source, simulation.mesh, fields)
                derivative = getattr(fields, f"_{receiver.projField}Deriv")
                for start in range(0, receiver.nD, batch_rows):
                    rhs = projection[start : start + batch_rows].toarray().T
                    df_du, df_dm = derivative(source, None, rhs, adjoint=True)
                    adjoint = simulation.Ainv * df_du
                    response = (
                        df_dm
                        - simulation.getADeriv(potential, adjoint, adjoint=True)
                        + simulation.getRHSDeriv(source, adjoint, adjoint=True)
                    )
                    matrix.append(np.asarray(response).reshape(model.size, -1).T)
        matrix.finish()
        return matrix
    except BaseException:
        matrix.close()
        raise


class BoundedSensitivityMixin:
    """Supply exact streamed products/diagonals to the existing SimPEG inversion."""

    _is_ip = False
    survey: Any
    _scale: Any

    def __init__(self, *args, sensitivity_batch_rows=64, sensitivity_directory=None, **kwargs):
        if type(sensitivity_batch_rows) is not int or sensitivity_batch_rows < 1:
            raise ValueError("sensitivity_batch_rows must be a positive integer")
        self.sensitivity_batch_rows = sensitivity_batch_rows
        self.sensitivity_directory = sensitivity_directory
        self._bounded_matrix = None
        self._bounded_geometry = None
        self._bounded_identity = None
        self._bounded_model = None
        self._bounded_diagonal_identity = None
        super().__init__(*args, **kwargs)

    def getJ(self, m, f=None):
        self.model = m
        geometry = _geometry_identity(self)
        if self._bounded_geometry is not None and geometry != self._bounded_geometry:
            self.close_sensitivities()
            raise ValueError(
                "Mesh or survey geometry changed; construct a fresh bounded simulation"
            )
        if (
            not self._is_ip
            and self._bounded_model is not None
            and not np.allclose(m, self._bounded_model)
            and getattr(self, "_Jmatrix", None) is not None
        ):
            # In-place mutation bypasses SimPEG's identity-based model setter.
            self.model = None
            self.model = m
            f = None
        # SimPEG invalidates a DC Jacobian when its model setter changes the
        # operator. Bind mapping changes to that assembly point, rather than
        # quietly tightening SimPEG's model-cache tolerance in this storage adapter.
        point = m if self._is_ip or self._bounded_model is None else self._bounded_model
        identity = _operator_identity(self, point, self._is_ip)
        if self._bounded_matrix is not None and (
            self._bounded_identity != identity or getattr(self, "_Jmatrix", None) is None
        ):
            changed_mapping = self._bounded_identity != identity
            self.close_sensitivities()
            identity = _operator_identity(self, m, self._is_ip)
            if self._is_ip:
                self.sigma = np.asarray(self.sigma).copy()
                self._f = None
                self.__dict__.pop("_scale", None)
                f = None
            elif changed_mapping:
                self.model = None
                self.model = m
                f = None
        if self._bounded_matrix is None:
            if f is None:
                f = self._f if self._is_ip else None
                if f is None:
                    # IP fields() calls forward()->getJ(); obtain its DC fields directly.
                    from simpeg.electromagnetics.static import resistivity as dc

                    f = dc.Simulation3DNodal.fields(cast(Any, self), None if self._is_ip else m)
                    if self._is_ip:
                        self._f = f
            self._q = None
            self._bounded_matrix = assemble_sensitivity(
                self,
                m,
                f,
                batch_rows=self.sensitivity_batch_rows,
                directory=self.sensitivity_directory,
                fingerprint=geometry + identity,
            )
            self._bounded_identity = identity
            self._bounded_geometry = _geometry_identity(self)
            self._bounded_model = np.asarray(m).copy()
            self._Jmatrix = self._bounded_matrix
        return self._bounded_matrix

    def getJtJdiag(self, m, W=None, f=None):
        matrix = self.getJ(m, f=f)
        weights = np.ones(self.survey.nD) if W is None else np.asarray(W.diagonal())
        if self._is_ip:
            weights = weights * self._scale
        weights = weights**2
        identity = hashlib.sha256(memoryview(np.ascontiguousarray(weights)).cast("B")).hexdigest()
        if getattr(self, "_gtgdiag", None) is None or self._bounded_diagonal_identity != identity:
            self._gtgdiag = matrix.weighted_diagonal(weights)
            self._bounded_diagonal_identity = identity
        return self._gtgdiag

    def JtWJvec(self, m, vector, weights, f=None, *, curvature=None):
        matrix = self.getJ(m, f=f)
        # IP stores the unscaled DC derivative; both sides require voltage normalization.
        return matrix.weighted_normal_product(
            vector, weights, curvature=curvature, row_scale=self._scale if self._is_ip else None
        )

    def close_sensitivities(self):
        matrix = self._bounded_matrix
        self._bounded_matrix = None
        self._Jmatrix = None
        self._gtgdiag = None
        self._bounded_identity = None
        self._bounded_model = None
        self._bounded_diagonal_identity = None
        if matrix is not None:
            matrix.close()
