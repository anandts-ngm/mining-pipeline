"""The magnetic models' per-cell standard deviations from their linearised posteriors."""

from __future__ import annotations

import json

import numpy as np
import pytest

from mining_pipeline.core.linearised_posterior import simpeg_normal_operator
from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.core.magnetics.model_quality import held_at_bounds
from mining_pipeline.core.magnetics.posterior import (
    AMPLITUDE_RATIO,
    AMPLITUDE_SD,
    SUSCEPTIBILITY_RATIO,
    SUSCEPTIBILITY_SD,
    PosteriorHook,
    amplitude_sd,
)
from mining_pipeline.core.magnetics.solvers import _scalar_inversion, _vector_inversion
from tests.helpers.magnetics import placeable_original_support, synthetic_block

EPSG = 32649


def _noisy_block():
    mesh, active, prepared = synthetic_block()
    prepared["observed"] = prepared["observed"] + np.random.default_rng(11).normal(0.0, 1.0, 9)
    return mesh, active, prepared


def _settings(**values):
    return CampaignSettings(
        target_epsg=EPSG,
        inversion_irls_iterations=0,
        inversion_max_iterations=40,
        inversion_posterior_sd="both",
        **values,
    )


def test_the_scalar_posterior_is_the_inverse_of_the_hessian_the_fit_minimised():
    pytest.importorskip("simpeg")
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics.solvers import _survey

    mesh, active, prepared = _noisy_block()
    settings = _settings()
    hook = PosteriorHook(
        mesh, active, settings, held_of=lambda values: held_at_bounds(values, 0.0, 1.0)
    )
    exact = {}

    def on_fitted(problem, model):
        # The data term from a kernel of its own, the prior from the fit's regularisation with
        # the sensitivity weights and trade-off it ended with.
        survey, _data = _survey(prepared)
        kernel = magnetics.simulation.Simulation3DIntegral(
            survey=survey,
            mesh=mesh,
            chiMap=maps.IdentityMap(nP=int(active.sum())),
            active_cells=active,
            engine="choclo",
            store_sensitivities="ram",
        ).G
        weighted = np.asarray(kernel, float) / prepared["uncertainty"][:, None]
        prior = 0.5 * problem.beta * problem.reg.deriv2(model).toarray()
        exact["covariance"] = np.linalg.inv(weighted.T @ weighted + prior)
        exact["prior"] = np.linalg.inv(prior)
        operator = simpeg_normal_operator(problem, model)
        probe = np.random.default_rng(0).normal(size=(len(model), 3))
        # The fit holds its kernel in single precision.
        np.testing.assert_allclose(operator.data(probe), weighted.T @ (weighted @ probe), rtol=1e-4)
        hook(problem, model)

    _scalar_inversion(mesh, active, prepared, settings=settings, on_fitted=on_fitted)
    assert hook.estimate is not None
    # Six cells a side under a period of eight: every cell is its own colour, so the estimate
    # is the exact inverse.
    np.testing.assert_allclose(
        hook.estimate.standard_deviation, np.sqrt(np.diag(exact["covariance"])), rtol=1e-4
    )
    np.testing.assert_allclose(
        hook.estimate.prior_standard_deviation, np.sqrt(np.diag(exact["prior"])), rtol=1e-5
    )
    record = hook.estimate.record
    assert record["check"]["rms_relative_error_sd"] < 1e-5
    assert record["data_directions"]["rank"] <= 9
    assert hook.beta is not None and hook.beta > 0


def test_cells_under_the_sensors_are_better_resolved_than_deep_ones():
    mesh, active, prepared = _noisy_block()
    hook = PosteriorHook(
        mesh, active, _settings(), held_of=lambda values: held_at_bounds(values, 0.0, 1.0)
    )
    _scalar_inversion(mesh, active, prepared, settings=_settings(), on_fitted=hook)
    assert hook.estimate is not None
    depth = -mesh.cell_centers[active][:, 2]
    ratio = hook.estimate.ratio
    top, bottom = depth == depth.min(), depth == depth.max()
    centre = np.hypot(*mesh.cell_centers[active][:, :2].T) < 30.0
    # Nine readings 20 m above the top layer narrow its cells under them; the bottom layer,
    # 100 m down, is left nearly as the regularisation has it.
    assert np.median(ratio[top & centre]) < np.median(ratio[bottom & centre])
    assert np.median(ratio[bottom]) > 0.9


def test_the_vector_posterior_holds_each_cells_component_covariance():
    mesh, active, prepared = _noisy_block()
    settings = _settings()
    hook = PosteriorHook(
        mesh,
        active,
        settings,
        held_of=lambda values: held_at_bounds(np.abs(values).max(axis=1), 0.0, 10.0),
        components=3,
    )
    exact = {}

    def on_fitted(problem, model):
        operator = simpeg_normal_operator(problem, model)
        data = operator.data(np.eye(len(model)))
        exact["covariance"] = np.linalg.inv(0.5 * (data + data.T) + operator.prior.toarray())
        hook(problem, model)

    vector, _predicted, _sensitivity = _vector_inversion(
        mesh, active, prepared, settings=settings, on_fitted=on_fitted
    )
    assert hook.estimate is not None
    cells = int(active.sum())
    for cell in (0, 50, cells - 1):
        rows = [cell, cells + cell, 2 * cells + cell]
        expected = exact["covariance"][np.ix_(rows, rows)]
        np.testing.assert_allclose(
            hook.estimate.blocks[cell], expected, rtol=1e-4, atol=1e-4 * np.diag(expected).max()
        )
    spread, _weak = amplitude_sd(hook.estimate.blocks, vector)
    assert np.isfinite(spread).all() and (spread > 0).all()


def test_the_amplitude_spread_follows_the_magnetisation_direction():
    blocks = np.array([np.diag([4.0, 9.0, 16.0])] * 3)
    vector = np.array([[2.0, 0.0, 0.0], [0.0, 0.0, -3.0], [0.0, 0.0, 0.0]])
    spread, weak = amplitude_sd(blocks, vector)
    # Along x the amplitude's variance is the x component's; with no magnetisation it is the
    # root of the trace, the expected length of a vector of that covariance.
    np.testing.assert_allclose(spread, [2.0, 4.0, np.sqrt(29.0)])
    # The second and third cells' amplitudes lie under their standard deviations.
    assert weak == 2


def test_the_settings_refuse_an_unknown_posterior_model():
    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

    with pytest.raises(MagneticCampaignError, match="inversion_posterior_sd"):
        CampaignSettings(target_epsg=EPSG, inversion_posterior_sd="mvi")


@pytest.fixture
def scope_run(tmp_path, monkeypatch):
    """A whole scope inverted with the posterior as ``mode`` asks, written under ``tmp_path``."""

    pytest.importorskip("simpeg")
    import pandas as pd

    from mining_pipeline.core.magnetics import numerical_inversion as driver

    east, north = np.meshgrid(np.arange(0.0, 201.0, 25.0), np.arange(0.0, 201.0, 25.0))
    locations = np.column_stack((east.ravel(), north.ravel(), np.full(east.size, 30.0)))
    topography = np.column_stack((east.ravel(), north.ravel(), np.zeros(east.size)))
    mesh, active = driver._mesh(locations, topography, 25.0, 100.0)
    count = len(locations)
    prepared = {
        "locations": locations,
        "topography": topography,
        "observed": 20.0 * np.exp(-((east.ravel() - 100) ** 2 + (north.ravel() - 100) ** 2) / 5e3),
        "uncertainty": np.full(count, 2.0),
        "amplitude": 59_200.0,
        "inclination": 69.0,
        "declination": -8.8,
        "indices": np.arange(count),
        "selection": "synthetic",
        "original_observation_sha256": "synthetic",
        "removed_median_nt": 0.0,
    }
    frame = pd.DataFrame({"line_id": np.repeat(np.arange(9), 9)})
    monkeypatch.setattr(
        "mining_pipeline.core.magnetics.inversion_scopes._regional_inversion_scopes",
        lambda *a: ([("test", frame, 100.0, True, None)], ()),
    )
    monkeypatch.setattr(driver, "_prepare", lambda *a, **k: dict(prepared))
    monkeypatch.setattr(driver, "_mesh_resolution", lambda *a, **k: (25.0, 25.0, 30.0))
    monkeypatch.setattr(driver, "_mesh", lambda *a: (mesh, active))
    monkeypatch.setattr(driver.cache, "solver_identity", lambda *a, **k: None)
    monkeypatch.setattr(driver.cache, "prepared_digest", lambda *a, **k: "digest")
    monkeypatch.setattr(driver.constraint_models, "build_for_scope", lambda *a, **k: None)
    monkeypatch.setattr(driver, "write_residuals", lambda *a, **k: tmp_path / "residuals.parquet")
    monkeypatch.setattr(
        driver, "original_support", placeable_original_support(tmp_path / "members.parquet")
    )

    def run(mode, scopes="all"):
        folder = tmp_path / f"{mode}-{scopes}"
        settings = CampaignSettings(
            target_epsg=EPSG,
            doi_method="sensitivity",
            depth_of_investigation=True,
            inversion_max_iterations=6,
            inversion_irls_iterations=0,
            inversion_posterior_sd=mode,
            inversion_posterior_scopes=scopes,
        )
        driver.run_inversions(
            frame, None, folder, settings, mode="both", render_products=lambda *a, **k: ()
        )
        return folder / "test"

    return run


def test_a_scope_writes_the_fields_and_records_them_and_changes_no_model(scope_run):
    import pyvista as pv

    without, with_posterior = scope_run("off"), scope_run("both")
    for stem, fields in (
        ("Scalar_Susceptibility", (SUSCEPTIBILITY_SD, SUSCEPTIBILITY_RATIO)),
        ("MVI_Sparse_Spherical", (AMPLITUDE_SD, AMPLITUDE_RATIO)),
    ):
        before = pv.read(next(without.glob(f"test_{stem}_Model_v01.vtu"))).cell_data
        after = pv.read(next(with_posterior.glob(f"test_{stem}_Model_v01.vtu"))).cell_data
        assert not set(fields) & set(before)
        # The posterior is an added field: every field the run wrote before is written again
        # with the same values.
        for name in before:
            np.testing.assert_array_equal(np.asarray(after[name]), np.asarray(before[name]))
        spread, ratio = (np.asarray(after[name]) for name in fields)
        inside = np.isfinite(spread)
        assert inside.any() and (spread[inside] > 0).all()
        assert (ratio[inside] <= 1.0 + 1e-9).all()
    metadata = json.loads(
        (with_posterior / "test_Inversion_Metadata_v01.json").read_text(encoding="utf-8")
    )
    record = metadata["linearised_posterior"]
    for kind, field in (("scalar", SUSCEPTIBILITY_SD), ("mvi", AMPLITUDE_SD)):
        assert record[kind]["field"] == field
        assert record[kind]["beta"] > 0 and record[kind]["core"]["cells"] > 0
        estimate = record[kind]["estimate"]
        assert estimate["check"]["cells"] > 0 and estimate["ignores"]
    assert record["mvi"]["estimate"]["components"] == 3
    assert record["scalar"]["bounds_span"] == pytest.approx(1.0)
    plain = json.loads((without / "test_Inversion_Metadata_v01.json").read_text(encoding="utf-8"))
    assert "linearised_posterior" not in plain


def test_a_scope_that_is_no_declared_area_says_why_it_has_no_posterior(scope_run):
    import pyvista as pv

    from mining_pipeline.core.magnetics.inversion_scopes import POSTERIOR_AREAS_ONLY

    # The fixture's scope is a regional block, not a declared inversion area.
    folder = scope_run("both", scopes="areas")
    for stem, fields in (
        ("Scalar_Susceptibility", (SUSCEPTIBILITY_SD, SUSCEPTIBILITY_RATIO)),
        ("MVI_Sparse_Spherical", (AMPLITUDE_SD, AMPLITUDE_RATIO)),
    ):
        written = pv.read(next(folder.glob(f"test_{stem}_Model_v01.vtu"))).cell_data
        assert not set(fields) & set(written)
    metadata = json.loads((folder / "test_Inversion_Metadata_v01.json").read_text(encoding="utf-8"))
    assert metadata["linearised_posterior"] == {
        "status": "NOT_ESTIMATED",
        "reason": POSTERIOR_AREAS_ONLY,
    }
    # The scope's settings record the request and the rule that withheld it.
    assert metadata["settings"]["inversion_posterior_sd"] == "both"
    assert metadata["settings"]["inversion_posterior_scopes"] == "areas"


def test_only_a_declared_area_s_scope_takes_the_posterior_under_areas():
    from dataclasses import replace

    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
    from mining_pipeline.core.magnetics.inversion_scopes import (
        POSTERIOR_AREAS_ONLY,
        Scope,
        posterior_withheld,
    )

    settings = CampaignSettings(
        target_epsg=EPSG, inversion_posterior_sd="scalar", inversion_posterior_scopes="areas"
    )
    block = Scope("block_B01", None, 400.0, True, None, settings=settings)
    area = replace(block, name="block_Sant", area={"name": "Sant"})
    assert posterior_withheld(block) == POSTERIOR_AREAS_ONLY
    assert posterior_withheld(area) is None
    # Every scope takes it under ``all``, and none is withheld where none is asked for.
    for changed in (
        {"inversion_posterior_scopes": "all"},
        {"inversion_posterior_sd": "off"},
    ):
        assert posterior_withheld(replace(block, settings=replace(settings, **changed))) is None
    with pytest.raises(MagneticCampaignError, match="inversion_posterior_scopes"):
        CampaignSettings(target_epsg=EPSG, inversion_posterior_scopes="blocks")
