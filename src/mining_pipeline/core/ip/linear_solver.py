"""Optional fast real-valued sparse solves behind the pymatsolver interface."""

from __future__ import annotations

import importlib.util
import os

import numpy as np
from pymatsolver import AvailableSolvers, Pardiso, SolverLU
from pymatsolver.solvers import Base
from scipy.sparse import csr_matrix, triu

#: MKL Pardiso's matrix types for the three factorizations a real system can take.
POSITIVE_DEFINITE = "symmetric positive definite"
INDEFINITE = "symmetric indefinite"
NONSYMMETRIC = "nonsymmetric"
_MATRIX_TYPES = {POSITIVE_DEFINITE: 2, INDEFINITE: -2, NONSYMMETRIC: 11}
#: How far two mirrored entries may differ, as a fraction of the matrix's largest entry, and
#: still be one value. A nodal DC system is the product G' M G, symmetric by construction, and
#: the systems of the joint 3-D meshes measured are symmetric to the last bit; the tolerance
#: allows mirrored sums taken in another order to differ by rounding (about 1e-16). Anything
#: larger is a matrix that is not symmetric, which takes the nonsymmetric factorization.
SYMMETRY_TOLERANCE = 1e-13


def is_symmetric(matrix, *, tolerance: float = SYMMETRY_TOLERANCE) -> bool:
    """Whether a sparse ``matrix`` equals its transpose to within ``tolerance`` of its largest
    entry."""

    difference = abs(matrix - matrix.T)
    if difference.nnz == 0:
        return True
    return bool(difference.max() <= tolerance * abs(matrix).max())


class MKLRealSolver(Base):
    """Adapt PyPardiso to SimPEG, retaining one factorization per system matrix.

    A symmetric system (``is_symmetric``) is factorized from its upper triangle: by Cholesky
    where it is positive definite, as a nodal DC system with its mixed boundary condition is,
    and else as a symmetric indefinite system. That takes about half the factors of the
    nonsymmetric LU factorization, which a matrix that is not symmetric still takes.
    ``factorization`` names the one in use, and ``factorization="nonsymmetric"`` asks for LU
    whatever the matrix.
    """

    def __init__(self, A, *, factorization: str | None = None, **kwargs):
        from pypardiso.pardiso_wrapper import PyPardisoError

        if np.iscomplexobj(A):
            raise ValueError("MKLRealSolver supports real DC/IP systems only")
        if factorization not in (None, *_MATRIX_TYPES):
            raise ValueError(f"factorization is one of {', '.join(_MATRIX_TYPES)}")
        matrix = csr_matrix(A, dtype=np.float64)
        matrix.sum_duplicates()
        matrix.sort_indices()
        super().__init__(matrix, **kwargs)
        self._solver = None
        if factorization is None:
            kinds = (
                (POSITIVE_DEFINITE, INDEFINITE, NONSYMMETRIC)
                if is_symmetric(matrix)
                else (NONSYMMETRIC,)
            )
        elif factorization != NONSYMMETRIC and not is_symmetric(matrix):
            raise ValueError(f"a {factorization} factorization needs a symmetric matrix")
        else:
            kinds = (factorization,)
        for position, kind in enumerate(kinds):
            try:
                self._factorize(matrix, kind)
            except PyPardisoError:
                # Cholesky stops at a pivot that is not positive and the indefinite
                # factorization at one it cannot pivot around; the next kind assumes less.
                self.clean()
                if position == len(kinds) - 1:
                    raise
            else:
                break

    def _factorize(self, matrix, kind: str) -> None:
        from pypardiso import PyPardisoSolver

        self.factorization = kind
        # Pardiso reads a symmetric matrix as its upper triangle, row by row.
        self._system = matrix if kind == NONSYMMETRIC else triu(matrix, format="csr")
        self._solver = PyPardisoSolver(mtype=_MATRIX_TYPES[kind])
        library = self._solver.libmkl
        if library is None:
            raise RuntimeError("PyPardiso did not load the MKL library")
        # Each Fourier system otherwise repeats PyPardiso's recursive library search.
        os.environ.setdefault("PYPARDISO_MKL_RT", os.fsdecode(library._name))
        self._solver.factorize(self._system)
        if kind != NONSYMMETRIC:
            # The factors are of the matrix its upper triangle mirrors, whose transpose is itself.
            self.is_symmetric = True

    def _solve_multiple(self, rhs):
        solver = self._solver
        if solver is None:
            raise RuntimeError("The linear solver has already been cleaned")
        return solver.solve(self._system, np.asarray(rhs, dtype=np.float64))

    _solve_single = _solve_multiple

    def transpose(self):
        return self if self.is_symmetric else type(self)(self.A.T, **self.get_attributes())

    def clean(self):
        solver = getattr(self, "_solver", None)
        if solver is not None:
            solver.free_memory(everything=True)
            self._solver = None

    def factor_memory_bytes(self) -> int:
        """The peak memory MKL reports for this factorization, analysis included: the larger of
        the analysis peak and the analysis' permanent memory plus the factors'."""

        solver = self._solver
        if solver is None:
            raise RuntimeError("The linear solver has already been cleaned")
        analysis_peak, permanent, factors = (int(solver.get_iparm(i)) for i in (15, 16, 17))
        return 1024 * max(analysis_peak, permanent + factors)


def select_solver(name="auto", *, dimension: int | None = None):
    """The sparse solver for ``name``; ``auto`` prefers MKL Pardiso, except on 2-D meshes.

    A 2.5-D line system has a few thousand nodes. There, Pardiso's thread start-up costs more
    than the solve: one ZN-L7 DC/IP inversion took 41.8 s with Pardiso on all threads, 32.6 s
    on four, and 25.5 s with single-threaded SuperLU, which also leaves the other cores to the
    lines and ensemble members running beside it.
    """

    if name == "scipy" or (name == "auto" and dimension == 2):
        return SolverLU
    if AvailableSolvers.get("Pardiso", False):
        return Pardiso
    if importlib.util.find_spec("pypardiso") is not None:
        return MKLRealSolver
    if name == "pardiso":
        raise ValueError(
            "Pardiso requested but unavailable; install the ip-fast optional dependencies"
        )
    return SolverLU
