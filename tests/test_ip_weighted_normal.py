"""Weighted electrical Hessians retain physical scaling with one bounded traversal."""

from __future__ import annotations

from typing import Any, cast

import numpy as np
import pytest
from scipy.sparse import csr_matrix

from tests.helpers.ip import toy_problem as _toy_fixture

toy_problem = _toy_fixture


@pytest.mark.parametrize("kind", ["dc", "ip"])
def test_huber_hessian_reads_each_verified_block_once(toy_problem, tmp_path, monkeypatch, kind):
    from simpeg import data, maps

    from mining_pipeline.core.ip.misfit import HuberDataMisfit
    from mining_pipeline.core.ip.sensitivities import DiskSensitivity
    from mining_pipeline.core.ip.simulations import simulation_classes

    mesh, _, dc_survey, ip_survey, _, _ = toy_problem
    survey = dc_survey if kind == "dc" else ip_survey
    kwargs = (
        {"sigmaMap": maps.ExpMap(mesh)}
        if kind == "dc"
        else {"sigma": np.full(mesh.n_cells, 0.01), "etaMap": maps.IdentityMap(mesh)}
    )
    cls = simulation_classes(3, sensitivity_mode="bounded")[kind == "ip"]
    simulation = cls(
        mesh,
        survey=survey,
        storeJ=True,
        sensitivity_batch_rows=1,
        sensitivity_directory=tmp_path,
        **kwargs,
    )
    model = np.full(mesh.n_cells, np.log(0.01) if kind == "dc" else 0.025)
    try:
        predicted = simulation.dpred(model)
        observations = data.Data(survey, dobs=predicted - 0.001, standard_deviation=0.001)
        misfit = HuberDataMisfit(data=observations, simulation=simulation)
        fields = simulation.fields(model)
        reads = []
        original = DiskSensitivity.blocks

        def counted(self):
            for rows, block in original(self):
                reads.append(rows)
                yield rows, block

        monkeypatch.setattr(DiskSensitivity, "blocks", counted)
        result = misfit.deriv2(model, np.ones(mesh.n_cells), f=fields)
        assert np.isfinite(result).all()
        assert len(reads) == survey.nD
    finally:
        simulation.close_sensitivities()
        if simulation.Ainv is not None:
            simulation.Ainv.clean()


@pytest.mark.parametrize("kind", ["dc", "ip"])
@pytest.mark.parametrize("loss", ["l2", "huber"])
@pytest.mark.parametrize("mode", ["dense", "bounded"])
@pytest.mark.parametrize("diagonal", [True, False])
def test_electrical_hessian_matches_independent_dense_algebra(
    toy_problem, tmp_path, kind, loss, mode, diagonal
):
    from pymatsolver import SolverLU
    from simpeg import data, maps
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    from mining_pipeline.core.ip.misfit import HuberDataMisfit, L2DataMisfit
    from mining_pipeline.core.ip.simulations import simulation_classes

    mesh, _, dc_survey, ip_survey, _, _ = toy_problem
    survey = dc_survey if kind == "dc" else ip_survey
    kwargs = (
        {"sigmaMap": maps.ExpMap(mesh)}
        if kind == "dc"
        else {"sigma": np.full(mesh.n_cells, 0.01), "etaMap": maps.IdentityMap(mesh)}
    )
    extra = (
        {"sensitivity_batch_rows": 1, "sensitivity_directory": tmp_path}
        if mode == "bounded"
        else {}
    )
    cls = simulation_classes(3, sensitivity_mode=mode)[kind == "ip"]
    simulation = cls(mesh, survey=survey, storeJ=True, solver=SolverLU, **extra, **kwargs)
    reference_cls = dc.Simulation3DNodal if kind == "dc" else ip.Simulation3DNodal
    reference = reference_cls(mesh, survey=survey, storeJ=True, solver=SolverLU, **kwargs)
    model = np.full(mesh.n_cells, np.log(0.01) if kind == "dc" else 0.025)
    try:
        predicted = simulation.dpred(model)
        sigma = np.array([0.002, 0.005, 0.003, 0.004])
        observations = data.Data(
            survey,
            dobs=predicted - sigma * np.array([0.4, -3.0, 2.0, -0.1]),
            standard_deviation=sigma,
        )
        misfit_cls = HuberDataMisfit if loss == "huber" else L2DataMisfit
        misfit = misfit_cls(data=observations, simulation=simulation)
        weights = np.diag(1 / sigma)
        if not diagonal:
            weights[0, 1] = 17
            weights[2, 0] = -11
        misfit.W = csr_matrix(weights)
        reference.dpred(model)
        jacobian = reference.getJ(model)
        if kind == "ip":
            jacobian = cast(Any, reference)._scale[:, None] * jacobian
        residual = weights @ (predicted - observations.dobs)
        curvature = (
            np.minimum(1, 1.5 / np.maximum(np.abs(residual), 1e-30))
            if loss == "huber"
            else np.ones(survey.nD)
        )
        weighted = weights @ jacobian
        hessian = 2 * weighted.T @ np.diag(curvature) @ weighted
        vector = np.random.default_rng(714).normal(size=mesh.n_cells)
        fields = simulation.fields(model)
        np.testing.assert_allclose(
            misfit.deriv2(model, vector, f=fields), hessian @ vector, rtol=2e-12, atol=1e-10
        )
        operator = misfit.deriv2(model, f=fields)
        directions = np.c_[vector, -vector, np.ones(mesh.n_cells)]
        np.testing.assert_allclose(
            operator @ directions, hessian @ directions, rtol=2e-12, atol=1e-10
        )
        adjoint_vector = np.random.default_rng(715).normal(size=mesh.n_cells)
        assert adjoint_vector @ (operator @ vector) == pytest.approx(
            vector @ (operator @ adjoint_vector), rel=2e-12, abs=1e-10
        )
        assert vector @ (operator @ vector) >= 0
    finally:
        if mode == "bounded":
            simulation.close_sensitivities()
        for item in (simulation, reference):
            if item.Ainv is not None:
                item.Ainv.clean()


def test_normal_product_rechecks_owned_block_hash_on_every_use(tmp_path):
    from mining_pipeline.core.ip.sensitivities import DiskSensitivity

    matrix = DiskSensitivity((3, 5), 2, directory=tmp_path)
    try:
        matrix.append(np.arange(10.0).reshape(2, 5))
        matrix.append(np.arange(5.0).reshape(1, 5))
        matrix.finish()
        matrix.weighted_normal_product(np.ones(5), np.ones(3))
        first = next(matrix.directory.glob("*.bin"))
        with first.open("r+b") as stream:
            stream.write(np.array([100.0], dtype=np.float64).tobytes())
        with pytest.raises(ValueError, match="block changed"):
            matrix.weighted_normal_product(np.ones(5), np.ones(3))
    finally:
        matrix.close()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("scaled", [False, True])
@pytest.mark.parametrize("robust", [False, True])
def test_ordered_normal_product_retains_original_floating_operations(tmp_path, scaled, robust):
    from mining_pipeline.core.ip.sensitivities import DiskSensitivity

    rng = np.random.default_rng(248)
    jacobian = rng.normal(size=(8, 17))
    vector = rng.normal(size=17)
    weights = 10.0 ** rng.uniform(-6, 6, size=8)
    scale = rng.normal(size=8) if scaled else None
    curvature = rng.uniform(0.001, 1, size=8) if robust else None
    matrix = DiskSensitivity(jacobian.shape, 2, directory=tmp_path)
    try:
        expected = np.zeros(17)
        precombined = np.zeros(17)
        for start in range(0, 8, 2):
            block = jacobian[start : start + 2]
            rows = slice(start, start + 2)
            matrix.append(block)
            projected = block @ vector
            if scale is not None:
                projected = scale[rows] * projected
            projected = weights[rows] * projected
            if curvature is not None:
                projected = curvature[rows] * projected
            projected = weights[rows] * projected
            if scale is not None:
                projected = scale[rows] * projected
            expected += block.T @ projected
            coefficient = weights[rows] ** 2
            if curvature is not None:
                coefficient *= curvature[rows]
            if scale is not None:
                coefficient *= scale[rows] ** 2
            precombined += block.T @ (coefficient * (block @ vector))
        matrix.finish()
        actual = matrix.weighted_normal_product(
            vector, weights, curvature=curvature, row_scale=scale
        )
        np.testing.assert_array_equal(actual, expected)
        assert not np.array_equal(precombined, expected)
    finally:
        matrix.close()


@pytest.mark.parametrize("kind", ["dc", "ip"])
def test_normal_product_invalidates_changed_physical_operator(toy_problem, tmp_path, kind):
    from pymatsolver import SolverLU
    from simpeg import maps

    from mining_pipeline.core.ip.simulations import simulation_classes

    mesh, _, dc_survey, ip_survey, _, _ = toy_problem
    survey = dc_survey if kind == "dc" else ip_survey
    kwargs = (
        {"sigmaMap": maps.ExpMap(mesh)}
        if kind == "dc"
        else {"sigma": np.full(mesh.n_cells, 0.01), "etaMap": maps.IdentityMap(mesh)}
    )
    cls = simulation_classes(3, sensitivity_mode="bounded")[kind == "ip"]
    simulation = cls(
        mesh,
        survey=survey,
        storeJ=True,
        solver=SolverLU,
        sensitivity_batch_rows=1,
        sensitivity_directory=tmp_path,
        **kwargs,
    )
    model = np.full(mesh.n_cells, np.log(0.01) if kind == "dc" else 0.025)
    fresh = None
    try:
        vector = np.random.default_rng(14).normal(size=mesh.n_cells)
        weights = np.arange(1.0, survey.nD + 1)
        simulation.JtWJvec(model, vector, weights)
        old_matrix = simulation.getJ(model)
        if kind == "ip":
            simulation.sigma[13] *= 1.7
        else:
            model[13] += 0.7
        actual = simulation.JtWJvec(model, vector, weights)
        assert simulation.getJ(model) is not old_matrix and old_matrix._closed
        dense_cls = simulation_classes(3)[kind == "ip"]
        if kind == "ip":
            kwargs["sigma"] = simulation.sigma.copy()
        fresh = dense_cls(mesh, survey=survey, storeJ=True, solver=SolverLU, **kwargs)
        fresh.dpred(model)
        matrix = fresh.getJ(model)
        if kind == "ip":
            matrix = fresh._scale[:, None] * matrix
        np.testing.assert_allclose(
            actual, matrix.T @ (weights**2 * (matrix @ vector)), rtol=2e-12, atol=1e-12
        )
        survey.source_list[0].location[0] += 1
        with pytest.raises(ValueError, match="geometry changed"):
            simulation.JtWJvec(model, vector, weights)
    finally:
        simulation.close_sensitivities()
        for item in (simulation, fresh):
            if item is not None and item.Ainv is not None:
                item.Ainv.clean()
