"""Bounded sensitivities conserve the public DC/IP inverse and physical operators."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from tests.helpers.ip import toy_problem as _toy_fixture

toy_problem = _toy_fixture


def test_each_public_reference_fit_initializes_weights_at_its_own_model(monkeypatch, toy_problem):
    from simpeg.electromagnetics.static import resistivity as dc

    from mining_pipeline.core.ip.inversion import solve_models

    original = dc.Simulation3DNodal.getJtJdiag
    models = []

    def check_model(self, model, *args, **kwargs):
        if getattr(self, "_gtgdiag", None) is not None:
            np.testing.assert_array_equal(
                self.model,
                model,
                err_msg="reference-fit sensitivity weights used a previous fit's cached model",
            )
        models.append(np.asarray(model).copy())
        return original(self, model, *args, **kwargs)

    monkeypatch.setattr(dc.Simulation3DNodal, "getJtJdiag", check_model)
    mesh, active, survey, ip_survey, frame, settings = toy_problem
    solve_models(mesh, active, survey, ip_survey, frame, frame, settings, 100.0)
    assert len(models) > 6


def test_requested_bounded_public_inverse_never_allocates_the_full_jacobian(
    monkeypatch, toy_problem
):
    from mining_pipeline.core.ip.inversion import solve_models

    mesh, active, survey, ip_survey, frame, settings = toy_problem
    bounded = replace(settings, sensitivity_mode="bounded", sensitivity_batch_rows=1)
    original_zeros = np.zeros
    allocations = []

    def prohibit_full_jacobian(shape, *args, **kwargs):
        if isinstance(shape, tuple) and shape == (int(active.sum()), survey.nD):
            raise AssertionError("requested bounded mode allocated the full dense Jacobian")
        allocations.append(shape)
        return original_zeros(shape, *args, **kwargs)

    monkeypatch.setattr(np, "zeros", prohibit_full_jacobian)
    fitted = solve_models(mesh, active, survey, ip_survey, frame, frame, bounded, 100.0)
    assert fitted.dc.model.shape == fitted.ip.model.shape == (int(active.sum()),)
    assert fitted.dc.predicted.shape == fitted.ip.predicted.shape == (survey.nD,)
    assert np.isfinite(fitted.dc.sensitivity).all()
    assert np.isfinite(fitted.ip.sensitivity).all()
    assert fitted.doi_metadata.keys() == {"dc", "ip"}
    assert allocations


@pytest.mark.parametrize("kind", ["dc", "ip"])
@pytest.mark.parametrize("solver_name", ["scipy", "auto"])
def test_bounded_jacobian_products_diagonal_and_derivative_match_pinned_solver(
    toy_problem, tmp_path, kind, solver_name
):
    from scipy.sparse import diags
    from simpeg import maps

    from mining_pipeline.core.ip.linear_solver import select_solver
    from mining_pipeline.core.ip.simulations import simulation_classes

    mesh, _, survey, ip_survey, _, _ = toy_problem
    kwargs = (
        {"survey": survey, "sigmaMap": maps.ExpMap(mesh)}
        if kind == "dc"
        else {
            "survey": ip_survey,
            "sigma": np.full(mesh.n_cells, 0.01),
            "etaMap": maps.IdentityMap(mesh),
        }
    )
    dense_class = simulation_classes(3)[kind == "ip"]
    bounded_class = simulation_classes(3, sensitivity_mode="bounded")[kind == "ip"]
    dense = dense_class(mesh, solver=select_solver(solver_name), storeJ=True, **kwargs)
    bounded = bounded_class(
        mesh,
        solver=select_solver(solver_name),
        storeJ=True,
        sensitivity_batch_rows=1,
        sensitivity_directory=tmp_path,
        **kwargs,
    )
    model = np.full(mesh.n_cells, np.log(0.01) if kind == "dc" else 0.025)
    direction = np.random.default_rng(23).normal(size=mesh.n_cells)
    data_vector = np.array([0.3, -0.2, 0.7, 0.1])
    try:
        expected = dense.getJ(model)
        operator = bounded.getJ(model)
        assert operator.shape == expected.shape and operator.dtype == np.float64
        np.testing.assert_allclose(operator @ np.eye(model.size), expected, rtol=1e-12, atol=1e-14)
        assert bounded._q is None
        for name, vector in (("Jvec", direction), ("Jtvec", data_vector)):
            np.testing.assert_allclose(
                getattr(bounded, name)(model, vector),
                getattr(dense, name)(model, vector),
                rtol=1e-12,
                atol=1e-14,
            )
        left = data_vector @ bounded.Jvec(model, direction)
        right = direction @ bounded.Jtvec(model, data_vector)
        assert left == pytest.approx(right, rel=1e-12, abs=1e-14)
        # This exceeds SimPEG's model-cache np.allclose tolerance; a smaller
        # perturbation can compare cached fields rather than the PDE derivative.
        epsilon = 1e-3
        finite_difference = (
            bounded.dpred(model + epsilon * direction) - bounded.dpred(model - epsilon * direction)
        ) / (2 * epsilon)
        np.testing.assert_allclose(
            bounded.Jvec(model, direction), finite_difference, rtol=2e-5, atol=1e-9
        )
        for weights in (np.array([0.5, 2.0, 1.0, 3.0]), np.array([1.0, 0.2, 3.0, 0.5])):
            raw_j = dense.getJ(model)
            effective_weights = weights * (dense._scale if kind == "ip" else 1.0)
            expected_diagonal = np.einsum("i,ij,ij->j", effective_weights**2, raw_j, raw_j)
            np.testing.assert_allclose(
                bounded.getJtJdiag(model, W=diags(weights)),
                expected_diagonal,
                rtol=1e-12,
                atol=1e-14,
            )
        current = bounded.getJ(model)
        directory = current.directory
        changed = model + 0.01 * direction
        replacement = bounded.getJ(changed)
        if kind == "dc":
            assert replacement is not current and not directory.exists()
            with pytest.raises(ValueError, match="closed"):
                current @ direction
        else:
            assert replacement is current
            bounded.sigma = np.full(mesh.n_cells, 0.012)
            replacement = bounded.getJ(changed)
            fresh = dense_class(
                mesh,
                survey=ip_survey,
                sigma=bounded.sigma,
                etaMap=maps.IdentityMap(mesh),
                solver=select_solver(solver_name),
                storeJ=True,
            )
            try:
                np.testing.assert_allclose(
                    replacement @ direction,
                    fresh.getJ(changed) @ direction,
                    rtol=1e-12,
                    atol=1e-14,
                )
            finally:
                fresh.Ainv.clean()
            assert not directory.exists()
    finally:
        bounded.close_sensitivities()
        for simulation in (dense, bounded):
            if simulation.Ainv is not None:
                simulation.Ainv.clean()
    assert list(tmp_path.iterdir()) == []


def _assert_records_close(new, old, rtol: float) -> None:
    """Two records alike in shape, their numbers equal to ``rtol``."""

    if isinstance(old, dict):
        assert new.keys() == old.keys()
        for key, value in old.items():
            _assert_records_close(new[key], value, rtol)
    elif isinstance(old, list):
        assert len(new) == len(old)
        for new_item, old_item in zip(new, old, strict=True):
            _assert_records_close(new_item, old_item, rtol)
    elif isinstance(old, float):
        assert new == pytest.approx(old, rel=rtol, abs=1e-10)
    else:
        assert new == old


@pytest.mark.parametrize("loss", ["l2", "huber"])
@pytest.mark.parametrize("solver_name", ["scipy", "auto"])
def test_public_eight_fits_and_distinct_doi_match_dense(
    toy_problem, monkeypatch, tmp_path, loss, solver_name
):
    from mining_pipeline.core.ip import inversion

    mesh, active, survey, ip_survey, frame, settings = toy_problem
    settings = replace(settings, data_loss=loss, linear_solver=solver_name)
    fits = []
    original = inversion.solve

    def capture(*args, **kwargs):
        result = original(*args, **kwargs)
        fits.append((kwargs["kind"], result))
        return result

    monkeypatch.setattr(inversion, "solve", capture)
    expected = inversion.solve_models(
        mesh, active, survey, ip_survey, frame, frame, settings, 100.0
    )
    expected_fits = fits.copy()
    fits.clear()
    current = inversion.solve_models(
        mesh,
        active,
        survey,
        ip_survey,
        frame,
        frame,
        replace(
            settings,
            sensitivity_mode="bounded",
            sensitivity_batch_rows=1,
            sensitivity_directory=str(tmp_path),
        ),
        100.0,
    )
    # The two storages sum the Jacobian products in different orders, and each reference fit
    # starts from the last: after some twenty fits the models and indices differ by a few parts
    # in 10^7. A misfit is a sum of residuals the fit has nearly cancelled, so it carries that
    # rounding about ten times magnified.
    rtol, misfit_rtol = 1e-6, 1e-5
    # Each quantity: the base fit, a fit cooled for the pair's trade-off, then each reference
    # fit converged at the trade-offs its search tried. Both storages take the same fits.
    kinds = [kind for kind, _ in fits]
    assert kinds == sorted(kinds) and kinds.count("dc") >= 4 and kinds.count("ip") >= 4
    assert [kind for kind, _ in expected_fits] == kinds
    for index, ((old_kind, old), (new_kind, new)) in enumerate(
        zip(expected_fits, fits, strict=True)
    ):
        assert old_kind == new_kind
        for name in ("model", "predicted", "sensitivity"):
            np.testing.assert_allclose(
                getattr(new, name),
                getattr(old, name),
                rtol=rtol,
                atol=1e-10,
                err_msg=f"stage={index} quantity={name}",
            )
        assert old.metadata.keys() == new.metadata.keys()
        for key, value in old.metadata.items():
            if key == "history":
                for history_key in value:
                    np.testing.assert_allclose(
                        new.metadata[key][history_key],
                        value[history_key],
                        rtol=misfit_rtol,
                        atol=1e-10,
                    )
            elif isinstance(value, float):
                assert new.metadata[key] == pytest.approx(value, rel=misfit_rtol, abs=1e-10)
            elif key == "trade_off":
                # The search for the trade-off records the misfits and trade-offs it tried.
                _assert_records_close(new.metadata[key], value, misfit_rtol)
            else:
                assert new.metadata[key] == value
    for name in ("dc_doi", "ip_doi", "dc_uncertainty", "ip_uncertainty"):
        np.testing.assert_allclose(
            getattr(current, name), getattr(expected, name), rtol=rtol, atol=1e-10, equal_nan=True
        )
    for name in ("dc", "ip"):
        assert current.doi_metadata[name]["usable"] == expected.doi_metadata[name]["usable"]
    assert current.dc_floor == expected.dc_floor
    assert list(tmp_path.iterdir()) == []


def test_geometry_mutation_and_interrupted_assembly_fail_closed(toy_problem, tmp_path, monkeypatch):
    from simpeg import maps

    from mining_pipeline.core.ip.sensitivities import DiskSensitivity
    from mining_pipeline.core.ip.simulations import simulation_classes

    mesh, _, survey, _, _, _ = toy_problem
    cls = simulation_classes(3, sensitivity_mode="bounded")[0]
    simulation = cls(
        mesh,
        survey=survey,
        sigmaMap=maps.ExpMap(mesh),
        storeJ=True,
        sensitivity_batch_rows=1,
        sensitivity_directory=tmp_path,
    )
    model = np.full(mesh.n_cells, np.log(0.01))
    try:
        matrix = simulation.getJ(model)
        survey.source_list[0].receiver_list[0].locations[0, 0] += 0.25
        with pytest.raises(ValueError, match="geometry changed"):
            simulation.getJ(model)
        assert not matrix.directory.exists()
    finally:
        simulation.close_sensitivities()
        if simulation.Ainv is not None:
            simulation.Ainv.clean()
    assert list(tmp_path.iterdir()) == []
    simulation = cls(
        mesh,
        survey=survey,
        sigmaMap=maps.ExpMap(mesh),
        storeJ=True,
        sensitivity_batch_rows=1,
        sensitivity_directory=tmp_path,
    )

    def interrupted(*args, **kwargs):
        raise OSError("controlled disk interruption")

    monkeypatch.setattr(DiskSensitivity, "append", interrupted)
    try:
        with pytest.raises(OSError, match="disk interruption"):
            simulation.getJ(model)
    finally:
        simulation.close_sensitivities()
        if simulation.Ainv is not None:
            simulation.Ainv.clean()
    assert list(tmp_path.iterdir()) == []


def test_public_fit_failure_removes_owned_store_and_preserves_unrelated_bytes(
    toy_problem, tmp_path, monkeypatch
):
    from mining_pipeline.core.ip import inversion

    unrelated = tmp_path / "unrelated.bin"
    unrelated.write_bytes(b"keep")
    mesh, active, survey, ip_survey, frame, settings = toy_problem

    def interrupted(simulation, *args, **kwargs):
        simulation.getJ(np.full(mesh.n_cells, np.log(0.01)))
        raise RuntimeError("controlled fit failure")

    monkeypatch.setattr(inversion, "solve", interrupted)
    with pytest.raises(RuntimeError, match="fit failure"):
        inversion.solve_models(
            mesh,
            active,
            survey,
            ip_survey,
            frame,
            frame,
            replace(settings, sensitivity_mode="bounded", sensitivity_directory=str(tmp_path)),
            100.0,
        )
    assert list(tmp_path.iterdir()) == [unrelated]
    assert unrelated.read_bytes() == b"keep"


def test_corrupted_owned_block_is_rejected_without_loading_unbounded_file(tmp_path):
    from mining_pipeline.core.ip.sensitivities import DiskSensitivity

    matrix = DiskSensitivity((3, 5), 2, directory=tmp_path)
    try:
        matrix.append(np.arange(10.0).reshape(2, 5))
        matrix.append(np.arange(5.0).reshape(1, 5))
        matrix.finish()
        first = next(matrix.directory.glob("*.bin"))
        with first.open("ab") as stream:
            stream.write(b"unexpected")
        with pytest.raises(ValueError, match="block changed"):
            matrix @ np.ones(5)
    finally:
        matrix.close()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"sensitivity_mode": "unknown"},
        {"sensitivity_batch_rows": 0},
        {"sensitivity_batch_rows": True},
        {"sensitivity_batch_rows": 1.5},
        {"sensitivity_directory": "not-an-existing-ip-directory"},
    ],
)
def test_bounded_settings_reject_unsupported_or_invalid_options(kwargs):
    from mining_pipeline.core.ip.contracts import Settings3D

    with pytest.raises(ValueError, match="sensitivity"):
        Settings3D(**kwargs)


def test_bounded_settings_and_adapter_invalidate_checkpoint_identity():
    from mining_pipeline.core.datasets.code_identity import static_dependency_records
    from mining_pipeline.core.ip.checkpoints import fingerprint
    from mining_pipeline.core.ip.contracts import Settings3D

    source = Path(__file__).resolve().parents[1] / "src/mining_pipeline"
    records = static_dependency_records(("mining_pipeline.core.ip.inversion",), package_root=source)
    assert "mining_pipeline.core.ip.sensitivities" in {record.module for record in records}
    dense = Settings3D()
    bounded = replace(dense, sensitivity_mode="bounded")
    assert fingerprint(dense, [np.arange(3.0)]) != fingerprint(bounded, [np.arange(3.0)])
    assert fingerprint(bounded, [np.arange(3.0)]) != fingerprint(
        replace(bounded, sensitivity_batch_rows=1), [np.arange(3.0)]
    )


@pytest.mark.parametrize("delta", [1e-7, 0.01])
@pytest.mark.parametrize("kind", ["dc", "ip"])
def test_cache_tolerance_matches_pinned_getj_and_products(toy_problem, tmp_path, delta, kind):
    from simpeg import maps

    from mining_pipeline.core.ip.linear_solver import select_solver
    from mining_pipeline.core.ip.simulations import simulation_classes

    mesh, _, survey, ip_survey, _, _ = toy_problem
    kwargs = (
        {"survey": survey, "sigmaMap": maps.ExpMap(mesh)}
        if kind == "dc"
        else {
            "survey": ip_survey,
            "sigma": np.full(mesh.n_cells, 0.01),
            "etaMap": maps.IdentityMap(mesh),
        }
    )
    dense = simulation_classes(3)[kind == "ip"](
        mesh, storeJ=True, solver=select_solver("scipy"), **kwargs
    )
    bounded = simulation_classes(3, sensitivity_mode="bounded")[kind == "ip"](
        mesh,
        storeJ=True,
        solver=select_solver("scipy"),
        sensitivity_batch_rows=2,
        sensitivity_directory=tmp_path,
        **kwargs,
    )
    model = np.full(mesh.n_cells, np.log(0.01) if kind == "dc" else 0.025)
    direction = np.linspace(-1.0, 1.0, mesh.n_cells)
    vector = np.arange(1.0, 5.0)
    try:
        dense.getJ(model)
        old = bounded.getJ(model)
        changed = model + delta
        np.testing.assert_allclose(
            bounded.getJ(changed) @ direction,
            dense.getJ(changed) @ direction,
            rtol=1e-12,
            atol=1e-14,
        )
        assert (bounded.getJ(changed) is old) == (kind == "ip" or delta == 1e-7)
        for method, argument in (("Jvec", direction), ("Jtvec", vector)):
            np.testing.assert_allclose(
                getattr(bounded, method)(changed, argument),
                getattr(dense, method)(changed, argument),
                rtol=1e-12,
                atol=1e-14,
            )
        np.testing.assert_allclose(
            bounded.getJtJdiag(changed), dense.getJtJdiag(changed), rtol=1e-12, atol=1e-14
        )
    finally:
        bounded.close_sensitivities()
        for simulation in (dense, bounded):
            if simulation.Ainv is not None:
                simulation.Ainv.clean()


@pytest.mark.parametrize("kind", ["dc", "ip"])
def test_in_place_operator_mutation_rebuilds_against_fresh_physics(toy_problem, tmp_path, kind):
    from simpeg import maps

    from mining_pipeline.core.ip.linear_solver import select_solver
    from mining_pipeline.core.ip.simulations import simulation_classes

    mesh, _, survey, ip_survey, _, _ = toy_problem
    kwargs = (
        {"survey": survey, "sigmaMap": maps.ExpMap(mesh)}
        if kind == "dc"
        else {
            "survey": ip_survey,
            "sigma": np.full(mesh.n_cells, 0.01),
            "etaMap": maps.IdentityMap(mesh),
        }
    )
    cls = simulation_classes(3, sensitivity_mode="bounded")[kind == "ip"]
    simulation = cls(
        mesh, storeJ=True, solver=select_solver("scipy"), sensitivity_directory=tmp_path, **kwargs
    )
    model = np.full(mesh.n_cells, np.log(0.01) if kind == "dc" else 0.025)
    direction = np.linspace(-1.0, 1.0, mesh.n_cells)
    try:
        previous = simulation.getJ(model)
        if kind == "dc":
            model[:] += 0.02
        else:
            simulation.sigma[:] *= 1.2
            kwargs["sigma"] = simulation.sigma.copy()
        current = simulation.getJ(model)
        fresh = simulation_classes(3)[kind == "ip"](
            mesh, storeJ=True, solver=select_solver("scipy"), **kwargs
        )
        try:
            np.testing.assert_allclose(
                current @ direction, fresh.getJ(model) @ direction, rtol=1e-12, atol=1e-14
            )
            np.testing.assert_allclose(
                simulation.Jvec(model, direction),
                fresh.Jvec(model, direction),
                rtol=1e-12,
                atol=1e-14,
            )
        finally:
            fresh.Ainv.clean()
        assert current is not previous and not previous.directory.exists()
    finally:
        simulation.close_sensitivities()
        if simulation.Ainv is not None:
            simulation.Ainv.clean()


@pytest.mark.parametrize("data_type", ["volt", "apparent_resistivity"])
def test_bounded_mixed_arrays_match_analytic_halfspace_and_constant_ip(tmp_path, data_type):
    from discretize import TreeMesh
    from simpeg import maps

    from mining_pipeline.core.ip.geometry import build_dc_survey, ip_survey_from
    from mining_pipeline.core.ip.linear_solver import select_solver
    from mining_pipeline.core.ip.simulations import simulation_classes
    from tests.helpers.ip import mixed_readings

    frame = mixed_readings()
    mesh = TreeMesh([[(5.0, 256)]] * 3, origin=[-500.0, -600.0, -1280.0], diagonal_balance=True)
    locations = {end: np.c_[frame[f"x_{end}"], np.zeros((len(frame), 2))] for end in "abmn"}
    survey, order = build_dc_survey(frame, locations)
    electrodes = np.vstack(
        [locations["a"], locations["m"], locations["b"][:3], locations["n"][[0, 2]]]
    )
    mesh.refine_points(electrodes, level=-1, padding_cells_by_level=[4, 4, 3], finalize=False)
    mesh.finalize()
    for source in survey.source_list:
        for receiver in source.receiver_list:
            receiver.data_type = data_type
    survey.set_geometric_factor()
    dc_cls, ip_cls = simulation_classes(3, sensitivity_mode="bounded")
    dc_sim = dc_cls(
        mesh,
        survey=survey,
        sigmaMap=maps.IdentityMap(mesh),
        storeJ=True,
        solver=select_solver("scipy"),
        sensitivity_batch_rows=1,
        sensitivity_directory=tmp_path,
    )
    ip_sim = ip_cls(
        mesh,
        survey=ip_survey_from(survey),
        sigma=np.full(mesh.n_cells, 1 / 120.0),
        etaMap=maps.IdentityMap(mesh),
        storeJ=True,
        solver=select_solver("scipy"),
        sensitivity_batch_rows=1,
        sensitivity_directory=tmp_path,
    )

    def inverse_distance(first, second):
        distances = np.abs(frame[first].to_numpy() - frame[second].to_numpy())
        return np.divide(1.0, distances, out=np.zeros_like(distances), where=distances != 0)

    factor = (
        inverse_distance("x_a", "x_m")
        - np.where(frame.remote_n, 0, inverse_distance("x_a", "x_n"))
        - np.where(frame.remote_b, 0, inverse_distance("x_b", "x_m"))
        + np.where(frame.remote_b | frame.remote_n, 0, inverse_distance("x_b", "x_n"))
    )
    analytical = (
        120.0 * factor[order] / (2 * np.pi) if data_type == "volt" else np.full(len(frame), 120.0)
    )
    try:
        conductivity = np.full(mesh.n_cells, 1 / 120.0)
        np.testing.assert_allclose(dc_sim.dpred(conductivity), analytical, rtol=0.08)
        np.testing.assert_allclose(ip_sim.dpred(np.full(mesh.n_cells, 0.015)), 0.015, rtol=0.02)
        direction = np.random.default_rng(7).normal(0, 0.001, mesh.n_cells)
        epsilon = 1e-3
        derivative = dc_sim.Jvec(conductivity, direction)
        difference = (
            dc_sim.dpred(conductivity + epsilon * direction)
            - dc_sim.dpred(conductivity - epsilon * direction)
        ) / (2 * epsilon)
        np.testing.assert_allclose(derivative, difference, rtol=2e-5, atol=1e-9)
        data_vector = np.linspace(-0.2, 0.4, survey.nD)
        assert data_vector @ dc_sim.Jvec(conductivity, direction) == pytest.approx(
            direction @ dc_sim.Jtvec(conductivity, data_vector), rel=1e-11, abs=1e-12
        )
    finally:
        for simulation in (dc_sim, ip_sim):
            simulation.close_sensitivities()
            if simulation.Ainv is not None:
                simulation.Ainv.clean()
    assert list(tmp_path.iterdir()) == []


def test_path_directory_is_serializable_and_public_checkpoints_resume(
    toy_problem, tmp_path, monkeypatch
):
    import json
    from dataclasses import asdict

    from mining_pipeline.core.ip import inversion
    from mining_pipeline.core.ip.checkpoints import fingerprint

    mesh, active, survey, ip_survey, frame, settings = toy_problem
    settings = replace(settings, sensitivity_mode="bounded", sensitivity_directory=tmp_path)
    assert settings.sensitivity_directory == str(tmp_path.resolve())
    json.dumps(asdict(settings), allow_nan=False)
    assert fingerprint(settings, [active])
    directory = tmp_path / "checkpoints"
    result = inversion.solve_models(
        mesh, active, survey, ip_survey, frame, frame, settings, 100.0, checkpoint_dir=directory
    )

    def unexpected_fit(*args, **kwargs):
        raise AssertionError("Unchanged six-fit checkpoints were not reused")

    monkeypatch.setattr(inversion, "solve", unexpected_fit)
    cached = inversion.solve_models(
        mesh, active, survey, ip_survey, frame, frame, settings, 100.0, checkpoint_dir=directory
    )
    np.testing.assert_array_equal(cached.dc.model, result.dc.model)
    np.testing.assert_array_equal(cached.ip.model, result.ip.model)
    np.testing.assert_array_equal(cached.dc_doi, result.dc_doi)
    np.testing.assert_array_equal(cached.ip_doi, result.ip_doi)
    assert not list(tmp_path.glob("mining-ip-sensitivity-*"))


@pytest.mark.parametrize("kind", ["dc", "ip"])
def test_mutable_mapping_invalidates_owned_operator(toy_problem, tmp_path, kind):
    from scipy.sparse import eye
    from simpeg import maps

    from mining_pipeline.core.ip.linear_solver import select_solver
    from mining_pipeline.core.ip.simulations import simulation_classes

    mesh, _, survey, ip_survey, _, _ = toy_problem
    mapping = maps.LinearMap(eye(mesh.n_cells, format="csr"))
    kwargs = (
        {"survey": survey, "sigmaMap": mapping}
        if kind == "dc"
        else {"survey": ip_survey, "sigma": np.full(mesh.n_cells, 0.01), "etaMap": mapping}
    )
    cls = simulation_classes(3, sensitivity_mode="bounded")[kind == "ip"]
    simulation = cls(
        mesh, storeJ=True, solver=select_solver("scipy"), sensitivity_directory=tmp_path, **kwargs
    )
    model = np.full(mesh.n_cells, 0.01 if kind == "dc" else 0.025)
    direction = np.linspace(-1.0, 1.0, mesh.n_cells)
    try:
        previous = simulation.getJ(model)
        mapping.A.data[:] *= 1.1
        current = simulation.getJ(model)
        fresh = simulation_classes(3)[kind == "ip"](
            mesh, storeJ=True, solver=select_solver("scipy"), **kwargs
        )
        try:
            np.testing.assert_allclose(
                current @ direction, fresh.getJ(model) @ direction, rtol=1e-12, atol=1e-14
            )
        finally:
            fresh.Ainv.clean()
        assert current is not previous and not previous.directory.exists()
    finally:
        simulation.close_sensitivities()
        if simulation.Ainv is not None:
            simulation.Ainv.clean()
