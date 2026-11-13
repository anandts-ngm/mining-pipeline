"""The MKL solver factorizes a symmetric DC system as a symmetric matrix.

The nodal DC system matrix is symmetric positive definite, so its Cholesky factors are half the
LU factors the nonsymmetric factorization keeps. The system here is the one a joint 3-D model
solves: an octree with hanging nodes, ground under air nine orders of magnitude more resistive.
"""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.ip import inversion_3d
from mining_pipeline.core.ip.contracts import Settings3D
from mining_pipeline.core.ip.geometry import build_dc_survey
from tests.test_ip_inversion_3d import _pole_pole_frame

pytest.importorskip("pypardiso")


@pytest.fixture(scope="module")
def dc_system():
    """The system matrix and the source terms of two short lines on their joint 3-D mesh."""

    from simpeg import maps
    from simpeg.electromagnetics.static import resistivity as dc

    frame = _pole_pole_frame({"T1": 0.0, "T2": 60.0})
    facts = [{"line_id": line, "electrode_spacing_m": 25.0} for line in ("T1", "T2")]
    mesh, active, _topo, _cell, _depth = inversion_3d._build_mesh(
        frame,
        inversion_3d._electrodes(frame),
        lambda e, n: np.full(np.shape(np.atleast_1d(e)), 800.0),
        Settings3D(padding_m=250.0, min_depth_m=80.0),
        facts,
    )
    survey, _order = build_dc_survey(frame, inversion_3d._locations(frame))
    survey.drape_electrodes_on_topography(
        mesh, active, topo_cell_cutoff="top", shift_horizontal=False
    )
    simulation = dc.Simulation3DNodal(mesh, survey=survey, sigmaMap=maps.IdentityMap(mesh))
    simulation.model = np.where(active, 1.0 / 200.0, 1e-8)
    matrix = simulation.getA().tocsr()
    sources = np.asarray(simulation.getRHS(), dtype=float)
    assert not active.all() and matrix.shape[0] == mesh.n_nodes
    return matrix, sources


def test_a_dc_system_takes_the_cholesky_factorization_and_gives_the_nonsymmetric_solution(
    dc_system,
):
    from mining_pipeline.core.ip.linear_solver import (
        NONSYMMETRIC,
        POSITIVE_DEFINITE,
        MKLRealSolver,
        is_symmetric,
    )

    matrix, sources = dc_system
    assert is_symmetric(matrix)
    symmetric = MKLRealSolver(matrix)
    nonsymmetric = MKLRealSolver(matrix, factorization=NONSYMMETRIC)
    try:
        assert symmetric.factorization == POSITIVE_DEFINITE
        assert nonsymmetric.factorization == NONSYMMETRIC
        assert symmetric.T is symmetric
        potentials, reference = symmetric * sources, nonsymmetric * sources
        scale = np.abs(reference).max()
        # Two factorizations of one system agree to rounding (1e-15 of the largest potential
        # where this was written), and each leaves a residual of the same order.
        assert np.abs(potentials - reference).max() <= 1e-12 * scale
        for solution in (potentials, reference):
            residual = np.abs(matrix @ solution - sources).max()
            assert residual <= 1e-12 * np.abs(sources).max()
        # Half the factors, so less memory: the reason for the symmetric factorization.
        assert symmetric.factor_memory_bytes() < 0.85 * nonsymmetric.factor_memory_bytes()
    finally:
        symmetric.clean()
        nonsymmetric.clean()


def test_a_matrix_that_is_not_symmetric_keeps_the_nonsymmetric_factorization(dc_system):
    from scipy.sparse.linalg import spsolve

    from mining_pipeline.core.ip.linear_solver import (
        NONSYMMETRIC,
        POSITIVE_DEFINITE,
        MKLRealSolver,
        is_symmetric,
    )

    matrix, sources = dc_system
    skewed = matrix.copy()
    row = int(np.flatnonzero(np.diff(skewed.indptr) > 1)[0])
    column = int(skewed.indices[skewed.indptr[row] : skewed.indptr[row + 1]].max())
    assert column > row
    # One entry above the diagonal a part in a million off its mirror image: far more than
    # rounding leaves, far less than the solve would show.
    skewed[row, column] *= 1.0 + 1e-6
    assert not is_symmetric(skewed)
    solver = MKLRealSolver(skewed)
    try:
        assert solver.factorization == NONSYMMETRIC
        expected = spsolve(skewed.tocsc(), sources[:, 0])
        assert np.abs(solver * sources[:, 0] - expected).max() <= 1e-10 * np.abs(expected).max()
    finally:
        solver.clean()
    with pytest.raises(ValueError, match="needs a symmetric matrix"):
        MKLRealSolver(skewed, factorization=POSITIVE_DEFINITE)
    with pytest.raises(ValueError, match="factorization is one of"):
        MKLRealSolver(matrix, factorization="cholesky")


def test_a_symmetric_matrix_that_is_not_positive_definite_is_still_solved():
    from scipy.sparse import csr_matrix

    from mining_pipeline.core.ip.linear_solver import INDEFINITE, MKLRealSolver

    # Symmetric with eigenvalues of both signs, which Cholesky cannot factorize.
    dense = np.array([[2.0, 1.0, 0.0], [1.0, -3.0, 0.5], [0.0, 0.5, 1.0]])
    rhs = np.array([1.0, 2.0, 3.0])
    solver = MKLRealSolver(csr_matrix(dense))
    try:
        assert solver.factorization == INDEFINITE
        np.testing.assert_allclose(solver * rhs, np.linalg.solve(dense, rhs), rtol=1e-12)
    finally:
        solver.clean()
