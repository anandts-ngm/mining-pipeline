"""Removing SimPEG's inversion overheads leaves every number of a fit unchanged."""

from __future__ import annotations

import contextlib
import gc
import sys
from dataclasses import replace

import numpy as np
import pytest
from simpeg import inverse_problem, maps, regularization

from mining_pipeline.core import simpeg_runtime
from mining_pipeline.core.simpeg_runtime import cache_constant_derivatives, without_evaluation_gc
from tests.helpers.ip import toy_problem as _toy_fixture

toy_problem = _toy_fixture


@pytest.fixture
def evaluation_collections(monkeypatch):
    """Collections requested from SimPEG's objective evaluations, by the real collector."""

    calls = []
    collect = gc.collect

    def counted(*args, **kwargs):
        if sys._getframe(1).f_code.co_name == "evalFunction":
            calls.append(1)
        return collect(*args, **kwargs)

    monkeypatch.setattr(gc, "collect", counted)
    return calls


@pytest.fixture
def plain_simpeg(monkeypatch):
    def disable():
        monkeypatch.setattr(simpeg_runtime, "cache_constant_derivatives", lambda reg: reg)
        monkeypatch.setattr(simpeg_runtime, "without_evaluation_gc", contextlib.nullcontext)

    return disable


def _linear_problem():
    from discretize import TensorMesh
    from simpeg import data_misfit, optimization, simulation

    mesh = TensorMesh([20])
    forward = simulation.LinearSimulation(
        mesh, G=np.random.default_rng(0).normal(size=(5, 20)), model_map=maps.IdentityMap()
    )
    observed = forward.make_synthetic_data(np.ones(20), noise_floor=1.0, add_noise=False)
    problem = inverse_problem.BaseInvProblem(
        data_misfit.L2DataMisfit(simulation=forward, data=observed),
        regularization.WeightedLeastSquares(mesh),
        optimization.ProjectedGNCG(cg_atol=1e-3, cg_rtol=0.0),
        print_version=False,
    )
    model = np.zeros(20)
    problem.startup(model)
    return problem, model


def test_simpeg_evaluations_collect_garbage_only_outside_the_context(evaluation_collections):
    problem, model = _linear_problem()
    problem.evalFunction(model)
    assert evaluation_collections, "SimPEG no longer collects per evaluation; drop the helper"
    evaluation_collections.clear()
    with without_evaluation_gc():
        problem.evalFunction(model)
    assert not evaluation_collections
    problem.evalFunction(model)
    assert evaluation_collections


def test_the_collector_is_restored_after_nested_uses_and_an_exception():
    original = inverse_problem.gc
    with pytest.raises(RuntimeError, match="fit failed"), without_evaluation_gc():
        with without_evaluation_gc():
            assert inverse_problem.gc.collect() == 0
        assert inverse_problem.gc is not original
        raise RuntimeError("fit failed")
    assert inverse_problem.gc is original


@pytest.fixture(scope="module")
def tree():
    from discretize import TreeMesh

    mesh = TreeMesh([[(10.0, 16)], [(10.0, 16)], [(10.0, 16)]], origin="CCN", diagonal_balance=True)
    mesh.refine_points(
        np.array([[0.0, 0.0, -50.0]]), level=-1, padding_cells_by_level=[1, 1], finalize=False
    )
    mesh.finalize()
    active = mesh.cell_centers[:, 2] < -20.0
    return mesh, active, int(active.sum())


def _scalar(mesh, active, count, *, mapping):
    return regularization.Sparse(
        mesh,
        active_cells=active,
        mapping=maps.IdentityMap(nP=count) if mapping else None,
        reference_model=np.zeros(count),
        norms=[1.0, 1.0, 1.0, 1.0],
    )


def _cartesian(mesh, active, count):
    wires = maps.Wires(("x", count), ("y", count), ("z", count))
    x, y, z = (
        regularization.WeightedLeastSquares(mesh, active_cells=active, mapping=getattr(wires, axis))
        for axis in "xyz"
    )
    return x + y + z


def _spherical(mesh, active, count):
    wires = maps.Wires(("amp", count), ("theta", count), ("phi", count))
    amplitude = regularization.Sparse(
        mesh,
        gradient_type="total",
        active_cells=active,
        mapping=wires.amp,  # ty: ignore[unresolved-attribute]
        norms=[0.0, 1.0, 1.0, 1.0],
        reference_model=np.zeros(3 * count),
    )
    angles = []
    for name in ("theta", "phi"):
        angle = regularization.Sparse(
            mesh,
            gradient_type="total",
            active_cells=active,
            mapping=getattr(wires, name),
            alpha_s=0.0,
            norms=[0.0, 1.0, 1.0, 1.0],
        )
        angle.units = "radian"
        angles.append(angle)
    return amplitude + angles[0] + angles[1]


def _terms(regularizer):
    if hasattr(regularizer, "objfcts"):
        for child in regularizer.objfcts:
            yield from _terms(child)
    else:
        yield regularizer


def _assert_identical(plain, cached, model, vector):
    assert cached(model) == plain(model)
    np.testing.assert_array_equal(cached.deriv(model), plain.deriv(model))
    np.testing.assert_array_equal(cached.deriv2(model, vector), plain.deriv2(model, vector))
    assert (cached.deriv2(model) != plain.deriv2(model)).nnz == 0


@pytest.mark.parametrize(
    "build,parameters",
    [
        (lambda mesh, active, count: _scalar(mesh, active, count, mapping=True), 1),
        (lambda mesh, active, count: _scalar(mesh, active, count, mapping=False), 1),
        (_cartesian, 3),
        (_spherical, 3),
    ],
    ids=["scalar-identity", "scalar-default-mapping", "cartesian-wires", "spherical-wires"],
)
def test_cached_terms_match_simpeg_through_irls_and_weight_updates(tree, build, parameters):
    mesh, active, count = tree
    plain, cached = (
        build(mesh, active, count),
        cache_constant_derivatives(build(mesh, active, count)),
    )
    rng = np.random.default_rng(1)
    vector = rng.normal(size=parameters * count)
    terms = list(_terms(cached))
    assert any(hasattr(term, "cell_gradient") for term in terms)
    for step in range(3):
        model = rng.uniform(-0.5, 1.0, parameters * count)
        _assert_identical(plain, cached, model, vector)
        # One derivative matrix serves every model: it is built once, not for every product.
        assert all(term.f_m_deriv(model) is term.f_m_deriv(-model) for term in terms)
        sensitivity = rng.uniform(0.1, 2.0, count)
        for regularizer in (plain, cached):
            for term in getattr(regularizer, "objfcts", [regularizer]):
                term.set_weights(sensitivity=sensitivity)
                if step and hasattr(term, "update_weights"):
                    term.update_weights(model)
        _assert_identical(plain, cached, model, vector)


def test_a_new_mapping_or_gradient_operator_is_not_served_from_the_cache(tree):
    mesh, active, count = tree
    wires = maps.Wires(("x", count), ("y", count))
    plain, cached = (
        regularization.WeightedLeastSquares(mesh, active_cells=active, mapping=wires.x)  # ty: ignore[unresolved-attribute]
        for _ in range(2)
    )
    cache_constant_derivatives(cached)
    rng = np.random.default_rng(2)
    model, vector = rng.normal(size=2 * count), rng.normal(size=2 * count)
    before = cached.deriv2(model, vector)
    for regularizer in (plain, cached):
        regularizer.mapping = wires.y  # ty: ignore[unresolved-attribute]
    _assert_identical(plain, cached, model, vector)
    assert not np.array_equal(cached.deriv2(model, vector), before)
    before = cached.deriv2(model, vector)
    # SimPEG holds each term's gradient operator in ``_cell_gradient``; a different operator
    # stands in for one rebuilt after the regularization mesh changed.
    for regularizer in (plain, cached):
        for term in _terms(regularizer):
            if hasattr(term, "cell_gradient"):
                term._cell_gradient = 2.0 * term.cell_gradient
    _assert_identical(plain, cached, model, vector)
    assert not np.array_equal(cached.deriv2(model, vector), before)


def _magnetic_problem():
    from discretize import TensorMesh
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics.solvers import _survey

    mesh = TensorMesh([[(20.0, 6)], [(20.0, 6)], [(20.0, 5)]], x0=(-60, -60, -100))
    active = mesh.cell_centers[:, 2] < 0
    count = int(active.sum())
    east, north = np.meshgrid((-40.0, 0.0, 40.0), (-40.0, 0.0, 40.0))
    prepared = {
        "locations": np.column_stack((east.ravel(), north.ravel(), np.full(9, 20.0))),
        "observed": np.zeros(9),
        "uncertainty": np.ones(9),
        "amplitude": 59_200.0,
        "inclination": 69.0,
        "declination": -8.8,
    }
    centres = mesh.cell_centers[active]
    body = np.where((np.abs(centres[:, :2]) <= 20).all(axis=1) & (centres[:, 2] >= -60), 0.03, 0)
    survey, _ = _survey(prepared)
    prepared["observed"] = magnetics.simulation.Simulation3DIntegral(
        survey=survey,
        mesh=mesh,
        chiMap=maps.IdentityMap(nP=count),
        active_cells=active,
        engine="choclo",
    ).dpred(body)
    return mesh, active, prepared


@pytest.mark.parametrize("kind", ["scalar", "vector"])
def test_magnetic_fits_are_bitwise_unchanged(kind, evaluation_collections, plain_simpeg):
    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.core.magnetics.solvers import _scalar_inversion, _vector_inversion

    mesh, active, prepared = _magnetic_problem()
    settings = CampaignSettings(
        target_epsg=32649, inversion_max_iterations=6, inversion_irls_iterations=3
    )
    solve = _scalar_inversion if kind == "scalar" else _vector_inversion
    fast = solve(mesh, active, prepared, settings=settings)
    assert not evaluation_collections
    plain_simpeg()
    plain = solve(mesh, active, prepared, settings=settings)
    assert evaluation_collections
    for fast_values, plain_values in zip(fast, plain, strict=True):
        np.testing.assert_array_equal(fast_values, plain_values)


def test_dc_ip_fits_are_bitwise_unchanged(toy_problem, evaluation_collections, plain_simpeg):
    from mining_pipeline.core.ip.inversion import solve_models

    mesh, active, survey, ip_survey, frame, settings = toy_problem
    settings = replace(settings, sparse_ip=True)
    fast = solve_models(mesh, active, survey, ip_survey, frame, frame, settings, 100.0)
    assert not evaluation_collections
    plain_simpeg()
    plain = solve_models(mesh, active, survey, ip_survey, frame, frame, settings, 100.0)
    assert evaluation_collections
    assert fast.sparse_ip is not None and plain.sparse_ip is not None
    for fast_fit, plain_fit in (
        (fast.dc, plain.dc),
        (fast.ip, plain.ip),
        (fast.sparse_ip, plain.sparse_ip),
    ):
        np.testing.assert_array_equal(fast_fit.model, plain_fit.model)
        np.testing.assert_array_equal(fast_fit.predicted, plain_fit.predicted)
        np.testing.assert_array_equal(fast_fit.sensitivity, plain_fit.sensitivity)
    np.testing.assert_array_equal(fast.dc_doi, plain.dc_doi)
    np.testing.assert_array_equal(fast.ip_doi, plain.ip_doi)
