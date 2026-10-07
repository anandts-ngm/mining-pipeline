"""Source RHS lifetime must preserve the pinned DC/IP numerical operators."""

from __future__ import annotations

import gc
import weakref
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest


@pytest.fixture
def toy_problem():
    from discretize import TensorMesh
    from pymatsolver import SolverLU
    from simpeg import maps
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    from mining_pipeline.core.ip.contracts import Settings3D
    from mining_pipeline.core.ip.geometry import ip_survey_from

    mesh = TensorMesh([[(10.0, 3)]] * 3, origin="CCN")
    receiver = dc.receivers.Pole(np.array([[-5.0, -5.0, 0.0], [5.0, -5.0, 0.0]]))
    survey = dc.Survey(
        [
            dc.sources.Pole([receiver], np.array([-10.0, 5.0, 0.0])),
            dc.sources.Pole(
                [dc.receivers.Pole(np.array([[-5.0, -5.0, 0.0], [5.0, -5.0, 0.0]]))],
                np.array([10.0, 5.0, 0.0]),
            ),
        ]
    )
    ip_survey = ip_survey_from(survey)
    sigma = np.full(mesh.n_cells, 0.01)
    sigma[13] *= 1.2
    simulator = dc.Simulation3DNodal(
        mesh, survey=survey, sigmaMap=maps.IdentityMap(mesh), solver=SolverLU
    )
    resistance = simulator.dpred(sigma)
    assert simulator.Ainv is not None
    simulator.Ainv.clean()
    ip_simulator = ip.Simulation3DNodal(
        mesh,
        survey=ip_survey,
        sigma=sigma,
        etaMap=maps.IdentityMap(mesh),
        solver=SolverLU,
    )
    eta = np.full(mesh.n_cells, 0.025)
    eta[13] *= 1.5
    chargeability = ip_simulator.dpred(eta)
    assert ip_simulator.Ainv is not None
    ip_simulator.Ainv.clean()
    frame = pd.DataFrame({"r_ohm": resistance, "m_mv_v": chargeability * 1000})
    settings = Settings3D(
        linear_solver="scipy",
        max_iterations=4,
        max_cg_iterations=5,
        data_loss="huber",
        doi=True,
    )
    return mesh, np.ones(mesh.n_cells, dtype=bool), survey, ip_survey, frame, settings


@pytest.mark.parametrize("kind", ["dc", "ip"])
def test_public_three_dimensional_solver_releases_rhs_before_dense_jacobian(
    monkeypatch, toy_problem, kind
):
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    from mining_pipeline.core.ip.inversion import solve_models

    original_fields = dc.Simulation3DNodal.fields
    original_get_j = dc.Simulation3DNodal.getJ
    caches = {}
    checked = []

    def observed_fields(self, *args, **kwargs):
        result = original_fields(self, *args, **kwargs)
        caches[id(self)] = weakref.ref(self._q)
        return result

    def observed_get_j(self, model, f=None):
        self.model = model
        if getattr(self, "_Jmatrix", None) is None and f is None:
            f = self.fields(model)
        if isinstance(self, ip.Simulation3DNodal) == (kind == "ip"):
            gc.collect()
            assert self._q is None, "source RHS remains alive at dense Jacobian allocation"
            assert caches[id(self)]() is None, "a field or solver still aliases source RHS"
            checked.append(type(self).__name__)
        return original_get_j(self, model, f=f)

    monkeypatch.setattr(dc.Simulation3DNodal, "fields", observed_fields)
    monkeypatch.setattr(dc.Simulation3DNodal, "getJ", observed_get_j)
    mesh, active, survey, ip_survey, frame, settings = toy_problem
    solve_models(mesh, active, survey, ip_survey, frame, frame, settings, 100.0)
    assert checked


@pytest.mark.parametrize("solver_name", ["scipy", "auto"])
@pytest.mark.parametrize("kind", ["dc", "ip"])
def test_source_cache_lifecycle_preserves_operators_and_model_invalidation(
    monkeypatch, toy_problem, solver_name, kind
):
    from simpeg import maps
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    from mining_pipeline.core.ip.linear_solver import select_solver
    from mining_pipeline.core.ip.simulations import simulation_classes

    mesh, _, survey, ip_survey, _, _ = toy_problem
    solver = select_solver(solver_name)
    original_class = dc.Simulation3DNodal if kind == "dc" else ip.Simulation3DNodal
    cached_class = simulation_classes(3)[kind == "ip"]
    kwargs = (
        {"survey": survey, "sigmaMap": maps.ExpMap(mesh)}
        if kind == "dc"
        else {
            "survey": ip_survey,
            "sigma": np.full(mesh.n_cells, 0.01),
            "etaMap": maps.IdentityMap(mesh),
        }
    )
    baseline: Any = original_class(mesh, solver=solver, storeJ=True, **kwargs)
    current: Any = cached_class(mesh, solver=solver, storeJ=True, **kwargs)
    model = np.full(mesh.n_cells, np.log(0.01) if kind == "dc" else 0.025)
    references, field_calls = [], []
    original_fields = dc.Simulation3DNodal.fields

    def observed_fields(self, *args, **kw):
        fields = original_fields(self, *args, **kw)
        if self is current:
            assert not np.shares_memory(fields._fields["phiSolution"], self._q)
            references.append(weakref.ref(self._q))
            field_calls.append(fields)
        return fields

    monkeypatch.setattr(dc.Simulation3DNodal, "fields", observed_fields)
    try:
        previous_j = baseline.getJ(model).copy()
        current_j = current.getJ(model).copy()
        assert current_j.tobytes() == previous_j.tobytes()
        assert current._q is None
        gc.collect()
        assert references and all(ref() is None for ref in references)
        current_fields = field_calls[-1]
        current_factor = current.Ainv
        rhs = current.getRHS()
        expected_rhs = baseline.getRHS()
        assert rhs.tobytes() == expected_rhs.tobytes()
        held_reference = weakref.ref(rhs)
        calls = len(field_calls)
        same_j = current.getJ(model)
        assert len(field_calls) == calls
        assert current.Ainv is current_factor
        assert current._q is None and held_reference() is not None
        assert current_fields._fields["phiSolution"].shape == rhs.shape
        del rhs
        gc.collect()
        assert held_reference() is None
        if kind == "ip":
            before_prediction = baseline.forward(model, f=baseline._f)
            after_prediction = current.forward(model, f=current._f)
        else:
            before_prediction = baseline.dpred(model)
            after_prediction = current.dpred(model, f=current_fields)
        assert before_prediction.tobytes() == after_prediction.tobytes()
        direction = np.linspace(-0.1, 0.1, mesh.n_cells)
        data_direction = np.array([0.3, -0.2, 0.7, 0.1])
        for function, value in (("Jvec", direction), ("Jtvec", data_direction)):
            previous = getattr(baseline, function)(model, value)
            present = getattr(current, function)(model, value)
            assert previous.tobytes() == present.tobytes()
        from scipy.sparse import diags

        weights = diags([0.5, 2.0, 1.0, 3.0])
        assert (
            baseline.getJtJdiag(model, W=weights).tobytes()
            == current.getJtJdiag(model, W=weights).tobytes()
        )
        calls = len(field_calls)
        changed = model + (0.01 if kind == "dc" else 0.002) * direction
        previous = baseline.getJ(changed)
        current_changed = current.getJ(changed)
        assert previous.tobytes() == current_changed.tobytes()
        if kind == "dc":
            assert len(field_calls) == calls + 1
            assert current_changed is not same_j
        else:
            assert len(field_calls) == calls
            assert current_changed is same_j
        assert current._q is None
        assert baseline.getRHS().tobytes() == current.getRHS().tobytes()
    finally:
        for simulation in (baseline, current):
            if simulation.Ainv is not None:
                simulation.Ainv.clean()


@pytest.mark.parametrize("loss", ["l2", "huber"])
@pytest.mark.parametrize("solver_name", ["scipy", "auto"])
def test_public_six_fits_directives_and_doi_are_byte_identical(
    monkeypatch, toy_problem, loss, solver_name
):
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    from mining_pipeline.core.ip import inversion
    from mining_pipeline.core.ip.simulations import simulation_classes

    mesh, active, survey, ip_survey, frame, settings = toy_problem
    settings = replace(settings, data_loss=loss, linear_solver=solver_name)
    fits = []
    original_solve = inversion.solve

    def observed_solve(*args, **kwargs):
        fit = original_solve(*args, **kwargs)
        fits.append((kwargs["kind"], fit))
        return fit

    monkeypatch.setattr(inversion, "solve", observed_solve)
    monkeypatch.setattr(
        inversion, "simulation_classes", lambda _: (dc.Simulation3DNodal, ip.Simulation3DNodal)
    )
    previous = inversion.solve_models(
        mesh, active, survey, ip_survey, frame, frame, settings, 100.0
    )
    previous_fits = fits.copy()
    fits.clear()
    monkeypatch.setattr(inversion, "simulation_classes", simulation_classes)
    present = inversion.solve_models(mesh, active, survey, ip_survey, frame, frame, settings, 100.0)
    assert len(fits) == len(previous_fits) == 6
    assert [kind for kind, _ in fits] == ["dc", "dc", "dc", "ip", "ip", "ip"]
    for (old_kind, old), (new_kind, new) in zip(previous_fits, fits, strict=True):
        assert old_kind == new_kind
        for name in ("model", "predicted", "sensitivity"):
            assert getattr(old, name).tobytes() == getattr(new, name).tobytes()
        assert old.metadata == new.metadata
    for name in ("dc_doi", "ip_doi", "dc_uncertainty", "ip_uncertainty"):
        assert getattr(previous, name).tobytes() == getattr(present, name).tobytes()
    assert previous.doi_metadata == present.doi_metadata
    assert previous.dc_floor == present.dc_floor


def test_three_dimensional_classes_are_cached_without_capturing_simulations():
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    from mining_pipeline.core.ip.simulations import simulation_classes

    assert simulation_classes(2) == (dc.Simulation2DNodal, ip.Simulation2DNodal)
    assert simulation_classes(3) is simulation_classes(3)
    with pytest.raises(ValueError, match="2-D or 3-D"):
        simulation_classes(1)
    for cls in simulation_classes(3):
        assert cls.getJ.__closure__ and all(
            isinstance(cell.cell_contents, type) for cell in cls.getJ.__closure__
        )


def test_source_cache_adapter_is_in_numerical_checkpoint_dependency_closure():
    from mining_pipeline.core.datasets.code_identity import static_dependency_records

    source = Path(__file__).resolve().parents[1] / "src/mining_pipeline"
    records = static_dependency_records(("mining_pipeline.core.ip.inversion",), package_root=source)
    assert "mining_pipeline.core.ip.simulations" in {record.module for record in records}
