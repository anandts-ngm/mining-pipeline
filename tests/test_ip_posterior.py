"""The DC/IP models' per-cell standard deviations from their linearised posteriors."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import mining_pipeline.core.linearised_posterior as linearised_posterior
from mining_pipeline.core.ip.contracts import InversionSettings
from mining_pipeline.core.ip.results import (
    POSTERIOR_RATIO_CHARGEABILITY,
    POSTERIOR_RATIO_CONDUCTIVITY,
    POSTERIOR_SD_CHARGEABILITY,
    POSTERIOR_SD_CONDUCTIVITY,
)
from tests.helpers.ip import toy_problem as _toy_fixture

toy_problem = _toy_fixture

FIELDS = (
    POSTERIOR_SD_CONDUCTIVITY,
    POSTERIOR_RATIO_CONDUCTIVITY,
    POSTERIOR_SD_CHARGEABILITY,
    POSTERIOR_RATIO_CHARGEABILITY,
)


@pytest.fixture(scope="module")
def sections(tmp_path_factory):
    """One synthetic line inverted as a section without and with the posterior, and the
    operators the posterior was estimated from."""

    from mining_pipeline.core.ip.inversion_2d import invert_line
    from mining_pipeline.core.ip.readers import read_elrec_bin
    from tests.test_ip_inversion import _synthetic_line

    folder = tmp_path_factory.mktemp("posterior_line")
    _synthetic_line(folder)
    _metadata, readings = read_elrec_bin(next(folder.rglob("*.bin")))
    along = np.arange(-800.0, 1200.1, 25.0)
    topography = np.c_[along, 800.0 + 3.0 * np.sin(along / 120.0)]
    settings = InversionSettings(
        cell_fraction=0.5, min_depth_m=120.0, padding_m=600.0, doi=False, dc_relative_error=0.02
    )
    operators = []
    original = linearised_posterior.posterior_spread

    def capture(operator, centres, *args, **kwargs):
        operators.append((operator, kwargs.get("held"), np.asarray(centres)))
        return original(operator, centres, *args, **kwargs)

    plain = invert_line(readings.copy(), topography, line_id="S", settings=settings)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(linearised_posterior, "posterior_spread", capture)
        estimated = invert_line(
            readings.copy(),
            topography,
            line_id="S",
            settings=replace(settings, posterior_sd=True),
        )
    return plain, estimated, operators


def test_the_posterior_changes_no_model_and_adds_its_fields(sections):
    plain, estimated, _operators = sections
    assert not set(FIELDS) & set(plain.cells.columns)
    assert set(FIELDS) <= set(estimated.cells.columns)
    for column in plain.cells.columns:
        pd.testing.assert_series_equal(plain.cells[column], estimated.cells[column])
    pd.testing.assert_frame_equal(plain.readings, estimated.readings)
    assert "linearised_posterior" not in plain.metadata
    for kind in ("dc", "ip"):
        assert plain.metadata[kind] == estimated.metadata[kind]


def test_each_fits_posterior_is_the_exact_inverse_of_its_hessian(sections):
    _plain, estimated, operators = sections
    record = estimated.metadata["linearised_posterior"]
    cells = estimated.cells
    for (operator, held, centres), kind, field in zip(
        operators,
        ("dc", "ip"),
        (POSTERIOR_SD_CONDUCTIVITY, POSTERIOR_SD_CHARGEABILITY),
        strict=True,
    ):
        count = operator.prior.shape[0]
        data = operator.data(np.eye(count))
        free = ~np.asarray(held, bool)
        hessian = (0.5 * (data + data.T) + operator.prior.toarray())[np.ix_(free, free)]
        exact = np.full(count, np.nan)
        exact[free] = np.sqrt(np.diag(np.linalg.inv(hessian)))
        factor = 1.0 / np.log(10.0) if kind == "dc" else 1000.0
        assert estimated.metadata["mesh"]["active_cells"] == count
        # The cells table keeps the active cells of the core; each row is found by its centre.
        position = {(round(x, 3), round(z, 3)): i for i, (x, z) in enumerate(centres)}
        rows = [
            position[(round(x, 3), round(z, 3))]
            for x, z in zip(cells["along_m"], cells["elevation_m"], strict=True)
        ]
        error = cells[field].to_numpy() / (exact[rows] * factor) - 1.0
        # A cell the readings narrow strongly carries the prior's probing error enlarged by
        # its prior's variance over its posterior's: under 1 % here, 0.1 % typically.
        assert np.abs(error).max() < 0.01 and np.sqrt(np.mean(error**2)) < 2e-3
        estimate = record[kind]["estimate"]
        # Eighty-one readings: the data term is of rank 81 at most, and every direction is kept.
        assert estimate["data_directions"]["rank"] <= 81
        assert estimate["check"]["rms_relative_error_sd"] < 2e-3
        assert record[kind]["beta"] == estimated.metadata[kind]["beta"]


def test_a_prior_within_its_bounds_is_not_flagged_and_its_ratio_kept(sections):
    _plain, estimated, _operators = sections
    record = estimated.metadata["linearised_posterior"]
    # Cooled to a trade-off of 2e-4, the chargeability fit's regularisation read as a prior was
    # far wider than the 0 to 500 mV/V the fit may take. Its smoothest fit at the target holds a
    # prior well within them (``prior_scale`` flags a wider one, test_linearised_posterior).
    for kind in ("dc", "ip"):
        assert not record[kind]["prior_wider_than_bounds"] and "reading" not in record[kind]
    assert record["ip"]["core_prior_sd"]["p90"] < 0.2 * record["ip"]["bounds_span"]
    cells = estimated.cells
    for field in (POSTERIOR_RATIO_CONDUCTIVITY, POSTERIOR_RATIO_CHARGEABILITY):
        ratio = cells[field].to_numpy()
        assert np.nanmax(ratio) <= 1.0 + 1e-9 and np.nanmin(ratio) > 0
        shallow = cells["depth_m"] < 20
        deep = cells["depth_m"] > 80
        assert np.nanmedian(ratio[shallow]) < np.nanmedian(ratio[deep])


@pytest.fixture
def linear_models(monkeypatch):
    """``solve_models`` on a two-cell linear problem standing in for the DC and IP simulations,
    with every posterior estimate counted."""

    from discretize import TensorMesh
    from simpeg import simulation
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    from mining_pipeline.core.ip import inversion, solvers

    operator = np.array([[1.0, 0.3], [0.2, 1.0], [1.0, -0.2]])
    mesh = TensorMesh([[1.0, 1.0], [1.0]])
    active = np.ones(mesh.n_cells, dtype=bool)

    class SolverLinearSimulation(simulation.LinearSimulation):
        solver: type
        solver_opts: dict

    def linear(model_map, solver):
        model = SolverLinearSimulation(G=operator, model_map=model_map)
        model.solver, model.solver_opts = solver, {}
        return model

    monkeypatch.setattr(
        dc, "Simulation2DNodal", lambda _mesh, *, sigmaMap, solver, **_: linear(sigmaMap, solver)
    )
    monkeypatch.setattr(
        ip, "Simulation2DNodal", lambda _mesh, *, etaMap, solver, **_: linear(etaMap, solver)
    )
    estimates = []
    original = solvers.posterior

    def counted(*args, **kwargs):
        estimates.append(kwargs["kind"])
        return original(*args, **kwargs)

    monkeypatch.setattr(inversion, "posterior", counted)
    survey = simulation.LinearSimulation(G=operator).survey
    # A fit's checkpoint is keyed on its electrodes, which a linear survey does not have.
    for end in "abmn":
        setattr(survey, f"locations_{end}", np.zeros((3, 2)))
    frame = pd.DataFrame(
        {
            "r_ohm": operator @ np.array([0.005, 0.02]),
            "m_mv_v": 1000 * (operator @ np.array([0.02, 0.06])),
        }
    )

    def run(settings, checkpoint_dir=None):
        return inversion.solve_models(
            mesh, active, survey, survey, frame, frame, settings, 100,
            checkpoint_dir=checkpoint_dir,
        )  # fmt: skip

    return run, estimates


def _linear_settings(**values):
    return InversionSettings(
        doi=False, linear_solver="scipy", max_iterations=20, max_cg_iterations=5, **values
    )


def test_a_checkpointed_posterior_is_reused_and_the_fits_do_not_depend_on_it(
    linear_models, tmp_path
):
    from mining_pipeline.core.ip.checkpoints import fingerprint

    run, estimates = linear_models
    first = run(_linear_settings(posterior_sd=True), tmp_path)
    assert estimates == ["dc", "ip"]
    again = run(_linear_settings(posterior_sd=True), tmp_path)
    assert estimates == ["dc", "ip"], "a completed posterior is read back, not estimated again"
    for name in ("dc_posterior", "ip_posterior"):
        np.testing.assert_array_equal(getattr(first, name).blocks, getattr(again, name).blocks)
        np.testing.assert_array_equal(getattr(first, name).prior, getattr(again, name).prior)
    plain = run(_linear_settings(), tmp_path)
    assert plain.dc_posterior is None and plain.ip_posterior is None
    np.testing.assert_array_equal(plain.dc.model, first.dc.model)
    np.testing.assert_array_equal(plain.ip.model, first.ip.model)
    # Asking for the posterior, or for another of it, leaves the fits' checkpoint key as it was.
    arrays = [np.arange(3.0)]
    assert fingerprint(_linear_settings(), arrays) == fingerprint(
        _linear_settings(posterior_sd=True, posterior_period_cells=4, posterior_max_rank=10),
        arrays,
    )
    assert len(list(tmp_path.rglob("dc_posterior_*.npz"))) == 1


def test_a_checkpointed_posterior_of_other_settings_or_a_lowered_rank_is_not_reused(tmp_path):
    """NUM-02: a checkpoint is reused only where the estimate it holds is the one the requested
    settings give; one made at a rank memory lowered, or under other settings, is estimated
    again in both orders of cold and warm."""

    from types import SimpleNamespace

    from mining_pipeline.core.ip.checkpoints import cached_spread
    from mining_pipeline.core.linearised_posterior import PosteriorSettings, SpreadEstimate

    requested = SimpleNamespace(
        posterior_sd=True, posterior_max_rank=64, posterior_period_cells=8, posterior_check_cells=16
    )

    def estimate(used: int, max_rank: int = 64) -> SpreadEstimate:
        blocks = np.full((4, 1, 1), 0.2 if used >= 64 else 0.6)
        record = {
            "settings": PosteriorSettings(max_rank=max_rank).record(),
            "data_directions": {"rank_cap": {"settings": max_rank, "used": used}},
        }
        return SpreadEstimate(blocks, np.ones((4, 1, 1)), record)

    computed = []

    def compute(value):
        def run():
            computed.append(value)
            return value

        return run

    for stale in (estimate(32), estimate(64, max_rank=32)):
        folder = tmp_path / str(len(computed))
        cached_spread(folder, "key", "dc", requested, compute(stale))
        fresh = estimate(64)
        loaded = cached_spread(folder, "key", "dc", requested, compute(fresh))
        assert loaded is fresh and computed[-1] is fresh
        again = cached_spread(folder, "key", "dc", requested, compute(estimate(64)))
        np.testing.assert_array_equal(again.blocks, fresh.blocks)
        assert computed[-1] is fresh, "a valid checkpoint is reused, not estimated again"


def test_ensemble_members_estimate_no_posterior(monkeypatch):
    from mining_pipeline.core.ip import ensemble

    scenarios = []

    def members(payloads, _workers):
        scenarios.extend(payload[6] for payload in payloads)
        return []

    monkeypatch.setattr(ensemble, "_solve_members", members)
    with pytest.raises(StopIteration):
        ensemble.run(
            None, None, None, None, None, None,
            _linear_settings(posterior_sd=True), 100,
            baseline=None, checkpoint_dir=None,
        )  # fmt: skip
    assert scenarios and not any(scenario.posterior_sd for scenario in scenarios)


def test_a_joint_model_writes_each_fits_posterior_in_the_cells_it_owns():
    from discretize import TensorMesh

    from mining_pipeline.core.ip.inversion import ElectricalModels
    from mining_pipeline.core.ip.inversion_3d import _blank_chargeability, _model_fields
    from mining_pipeline.core.ip.solvers import FitResult
    from mining_pipeline.core.ip.volume_bodies import Charged, HeldCells
    from mining_pipeline.core.linearised_posterior import SpreadEstimate

    mesh = TensorMesh([[10.0] * 4, [10.0] * 2, [10.0] * 2])
    active = np.ones(mesh.n_cells, bool)
    count = mesh.n_cells

    def fit(value, spread):
        result = FitResult(np.full(count, value), np.zeros(1), np.ones(count), {})
        blocks = np.full((count, 1, 1), spread**2)
        return result, SpreadEstimate(blocks, 4.0 * blocks, {})

    dc, dc_posterior = fit(np.log(0.01), np.log(10.0) * 0.2)
    charged = []
    for spread in (0.003, 0.004):
        ip, ip_posterior = fit(0.02, spread)
        models = ElectricalModels(
            dc, ip, None, np.full(count, np.nan), np.full(count, np.nan), {},
            np.ones(1), np.ones(1), 1.0,
            dc_posterior=dc_posterior, ip_posterior=ip_posterior,
        )  # fmt: skip
        held = HeldCells("chargeability_at_bound", ("bounds_mv_v", (500.0,)), np.zeros(count, bool))
        group = SimpleNamespace(scope="IP_3D")
        charged.append(
            Charged(group, models, (None, ""), active, held, np.zeros(count), None, 8.0)  # ty: ignore[invalid-argument-type]
        )
    owner = np.where(mesh.cell_centers[:, 0] < 20.0, 1, 2)
    rho_held = HeldCells("resistivity_at_bound", ("bounds_ohm_m", ()), np.zeros(count, bool))
    fields = _model_fields(
        mesh, active, charged, owner, rho_held, np.zeros(count), active,
        SimpleNamespace(), np.full(count, 0.01),
    )  # fmt: skip
    np.testing.assert_allclose(fields[POSTERIOR_SD_CONDUCTIVITY], 0.2)
    np.testing.assert_allclose(fields[POSTERIOR_RATIO_CONDUCTIVITY], 0.5)
    np.testing.assert_allclose(fields[POSTERIOR_SD_CHARGEABILITY], np.where(owner == 1, 3.0, 4.0))
    np.testing.assert_allclose(fields[POSTERIOR_RATIO_CHARGEABILITY], 0.5)
    # A core cell under resistivity-only lines has no chargeability, nor its spread.
    blank = mesh.cell_centers[:, 0] > 30.0
    stored = _blank_chargeability(fields, blank)
    for name in (POSTERIOR_SD_CHARGEABILITY, POSTERIOR_RATIO_CHARGEABILITY):
        assert np.isnan(stored[name][blank]).all() and np.isfinite(stored[name][~blank]).all()
    assert np.isfinite(stored[POSTERIOR_SD_CONDUCTIVITY]).all()


def test_a_joint_models_posterior_is_the_same_from_a_jacobian_on_disk(toy_problem, tmp_path):
    from mining_pipeline.core.ip.inversion import solve_models

    mesh, active, survey, ip_survey, frame, settings = toy_problem
    settings = replace(settings, doi=False, posterior_sd=True, posterior_check_cells=4)
    dense = solve_models(mesh, active, survey, ip_survey, frame, frame, settings, 100.0)
    bounded = solve_models(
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
    # The stored Jacobian takes the posterior's directions a block at a time, the dense one
    # a direction at a time; the two sum in different orders.
    for name in ("dc_posterior", "ip_posterior"):
        expected, current = getattr(dense, name), getattr(bounded, name)
        assert expected is not None and current is not None
        np.testing.assert_allclose(current.blocks, expected.blocks, rtol=1e-5)
        np.testing.assert_allclose(current.prior, expected.prior, rtol=1e-5)


def test_a_stored_jacobian_applies_a_block_of_directions_in_one_pass(tmp_path):
    from mining_pipeline.core.ip.sensitivities import DiskSensitivity

    rng = np.random.default_rng(2)
    jacobian = rng.normal(size=(7, 11))
    weights, curvature, scale = (rng.uniform(0.5, 2.0, 7) for _ in range(3))
    vectors = rng.normal(size=(11, 4))
    matrix = DiskSensitivity(jacobian.shape, 3, directory=tmp_path)
    try:
        for start in range(0, 7, 3):
            matrix.append(jacobian[start : start + 3])
        matrix.finish()
        passes = []
        original = matrix.blocks
        matrix.blocks = lambda: passes.append(1) or original()  # ty: ignore[invalid-assignment]
        block = matrix.weighted_normal_product(
            vectors, weights, curvature=curvature, row_scale=scale
        )
        assert len(passes) == 1
        columns = np.column_stack(
            [
                matrix.weighted_normal_product(
                    vectors[:, k], weights, curvature=curvature, row_scale=scale
                )
                for k in range(4)
            ]
        )
    finally:
        matrix.close()
    np.testing.assert_allclose(block, columns, rtol=1e-12)
    expected = jacobian.T @ ((weights**2 * curvature * scale**2)[:, None] * (jacobian @ vectors))
    np.testing.assert_allclose(block, expected, rtol=1e-12)
