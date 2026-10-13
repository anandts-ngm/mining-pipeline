"""Optional fast real-valued sparse solves behind the pymatsolver interface."""

from __future__ import annotations

import importlib.util
import os

import numpy as np
from pymatsolver import AvailableSolvers, Pardiso, SolverLU
from pymatsolver.solvers import Base
from scipy.sparse import csr_matrix


class MKLRealSolver(Base):
    """Adapt PyPardiso to SimPEG, retaining one factorization per system matrix."""

    def __init__(self, A, **kwargs):
        from pypardiso import PyPardisoSolver

        if np.iscomplexobj(A):
            raise ValueError("MKLRealSolver supports real DC/IP systems only")
        matrix = csr_matrix(A, dtype=np.float64)
        matrix.sum_duplicates()
        matrix.sort_indices()
        super().__init__(matrix, **kwargs)
        self._solver = PyPardisoSolver(mtype=11)
        library = self._solver.libmkl
        if library is None:
            raise RuntimeError("PyPardiso did not load the MKL library")
        # Each Fourier system otherwise repeats PyPardiso's recursive library search.
        os.environ.setdefault("PYPARDISO_MKL_RT", os.fsdecode(library._name))
        self._solver.factorize(matrix)

    def _solve_multiple(self, rhs):
        solver = self._solver
        if solver is None:
            raise RuntimeError("The linear solver has already been cleaned")
        return solver.solve(self.A, np.asarray(rhs, dtype=np.float64))

    _solve_single = _solve_multiple

    def transpose(self):
        return self if self.is_symmetric else type(self)(self.A.T, **self.get_attributes())

    def clean(self):
        solver = getattr(self, "_solver", None)
        if solver is not None:
            solver.free_memory(everything=True)
            self._solver = None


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
