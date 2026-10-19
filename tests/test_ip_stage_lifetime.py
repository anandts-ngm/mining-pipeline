"""Completed DC graphs must not overlap allocation of the IP simulation."""

from __future__ import annotations

import gc
import weakref
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest


@pytest.fixture
def toy_models(monkeypatch):
    from discretize import TensorMesh
    from simpeg import simulation
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    from mining_pipeline.core.ip.contracts import InversionSettings
    from mining_pipeline.core.ip.inversion import solve_models

    operator = np.array([[1.0, 0.3], [0.2, 1.0], [1.0, -0.2]])
    survey = simulation.LinearSimulation(G=operator).survey
    mesh = TensorMesh([[1.0, 1.0], [1.0]])
    active = np.ones(mesh.n_cells, dtype=bool)
    dc_reference = None
    alive_at_ip_allocation = []

    class SolverLinearSimulation(simulation.LinearSimulation):
        solver: type
        solver_opts: dict

    def linear_model(model_map, solver):
        model = SolverLinearSimulation(G=operator, model_map=model_map)
        model.solver = solver
        model.solver_opts = {}
        return model

    def conductivity_simulation(_mesh, *, sigmaMap, solver, **_kwargs):
        nonlocal dc_reference
        model = linear_model(sigmaMap, solver)
        dc_reference = weakref.ref(model)
        return model

    def chargeability_simulation(_mesh, *, etaMap, solver, **_kwargs):
        assert dc_reference is not None
        alive_at_ip_allocation.append(dc_reference() is not None)
        return linear_model(etaMap, solver)

    monkeypatch.setattr(dc, "Simulation2DNodal", conductivity_simulation)
    monkeypatch.setattr(ip, "Simulation2DNodal", chargeability_simulation)
    sigma = np.array([0.005, 0.02])
    eta = np.array([0.02, 0.06])
    frame = pd.DataFrame({"r_ohm": operator @ sigma, "m_mv_v": 1000 * (operator @ eta)})

    def run(doi):
        settings = InversionSettings(
            doi=doi,
            data_loss="huber",
            linear_solver="scipy",
            max_iterations=20,
            max_cg_iterations=5,
        )
        result = solve_models(mesh, active, survey, survey, frame, frame, settings, 100)
        np.testing.assert_allclose(result.dc.predicted, operator @ np.exp(result.dc.model))
        np.testing.assert_allclose(result.ip.predicted, operator @ result.ip.model)
        assert result.dc.metadata["status"] == result.ip.metadata["status"] == "FIT_TARGET_REACHED"
        assert result.dc.model.shape == result.ip.model.shape == (2,)
        assert np.isfinite(result.dc.sensitivity).all()
        assert np.isfinite(result.ip.sensitivity).all()
        if doi:
            # Three readings determine both cells, so neither pair falls back to its references
            # anywhere and Oldenburg & Li's bottom-of-mesh test refuses it.
            for name in ("dc", "ip"):
                record = result.doi_metadata[name]
                assert not record["usable"] and record["bottom_ratio"] < 0.2
            assert np.isnan(result.dc_doi).all() and np.isnan(result.ip_doi).all()
        else:
            assert np.isnan(result.dc_doi).all() and np.isnan(result.ip_doi).all()
        return result, alive_at_ip_allocation[-1]

    was_enabled = gc.isenabled()
    gc.collect()
    # SimPEG still executes its own explicit collection during model evaluations.
    gc.disable()
    try:
        yield run
    finally:
        if was_enabled:
            gc.enable()
        gc.collect()


@pytest.mark.parametrize("doi", [False, True])
def test_completed_dc_simulation_is_released_before_ip_allocation(toy_models, doi):
    _, dc_alive = toy_models(doi)
    assert not dc_alive, "completed DC inversion still retains its simulation at IP allocation"


@pytest.mark.parametrize("doi", [False, True])
def test_stage_collection_preserves_fits_and_doi_exactly(monkeypatch, toy_models, doi):
    from mining_pipeline.core.ip import inversion

    # Only disable the orchestration boundary; SimPEG's own gc module is unchanged.
    monkeypatch.setattr(inversion, "gc", SimpleNamespace(collect=lambda: 0), raising=False)
    previous, previous_dc_alive = toy_models(doi)
    monkeypatch.setattr(inversion, "gc", gc)
    current, current_dc_alive = toy_models(doi)
    assert previous_dc_alive and not current_dc_alive
    for name in ("dc", "ip"):
        old_fit, new_fit = getattr(previous, name), getattr(current, name)
        for field in ("model", "predicted", "sensitivity"):
            assert getattr(old_fit, field).tobytes() == getattr(new_fit, field).tobytes()
        assert old_fit.metadata == new_fit.metadata
    for field in ("dc_doi", "ip_doi", "dc_uncertainty", "ip_uncertainty"):
        assert getattr(previous, field).tobytes() == getattr(current, field).tobytes()
    assert previous.doi_metadata == current.doi_metadata
    assert previous.dc_floor == current.dc_floor
    assert previous.sparse_ip is current.sparse_ip is None
