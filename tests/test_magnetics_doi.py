"""Depth-of-investigation helpers are pure numpy and must behave without SimPEG present."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.engine.workflows.magnetic_inversion import (
    depth_of_investigation_index,
    doi_depth_summary,
)


def test_doi_index_is_zero_where_models_agree_and_one_at_the_references():
    reference = 0.02
    agree = np.full(5, 0.007)
    index = depth_of_investigation_index(agree, agree, 0.0, reference)
    assert np.allclose(index, 0.0)

    # cells that fell back to their own reference differ by exactly the reference gap
    first = np.zeros(4)
    second = np.full(4, reference)
    assert np.allclose(depth_of_investigation_index(first, second, 0.0, reference), 1.0)

    # a difference larger than the reference gap is clipped, never > 1
    wild = depth_of_investigation_index(np.zeros(3), np.full(3, 5 * reference), 0.0, reference)
    assert np.all(wild == 1.0)


def test_doi_index_rejects_identical_references():
    with pytest.raises(MagneticCampaignError):
        depth_of_investigation_index(np.zeros(2), np.zeros(2), 0.01, 0.01)


def test_doi_depth_summary_finds_where_constraint_is_lost():
    # constrained (index 0.05) down to 120 m, unconstrained (0.9) below
    depth = np.repeat(np.arange(0.0, 300.0, 10.0), 4)
    doi = np.where(depth < 120.0, 0.05, 0.9)
    summary = doi_depth_summary(doi, depth, threshold=0.2, bin_m=20.0)
    assert summary["doi_depth_m"] == 120.0
    assert 0.35 < summary["constrained_fraction"] < 0.45
    assert summary["bins"] == 15


def test_doi_depth_summary_reports_full_constraint_as_none():
    depth = np.linspace(0.0, 250.0, 50)
    doi = np.full_like(depth, 0.01)
    summary = doi_depth_summary(doi, depth, threshold=0.2, bin_m=25.0)
    assert summary["doi_depth_m"] is None
    assert summary["constrained_fraction"] == 1.0


def test_doi_depth_summary_ignores_non_finite_cells():
    depth = np.array([10.0, 20.0, np.nan, 40.0])
    doi = np.array([0.1, np.nan, 0.1, 0.9])
    summary = doi_depth_summary(doi, depth, threshold=0.2, bin_m=15.0)
    assert summary["constrained_fraction"] == 0.5  # two valid cells, one constrained


def test_campaign_settings_default_doi_off():
    settings = CampaignSettings(target_epsg=32647)
    assert settings.depth_of_investigation is False
    # None means "take the second reference from the recovered model", which is the only way
    # the pair stays on the scale the data support; a constant cannot know that in advance.
    assert settings.doi_reference_susceptibility_si is None
    assert 0 < settings.doi_threshold < 1


def test_the_doi_reference_tracks_the_model_it_is_testing():
    """A reference far above everything the model recovered saturates the index at 1.

    Nergui Undur is the case in point: susceptibility median 0.00075 SI, p99 0.0175, against a
    fixed 0.02 SI reference. Both runs get pulled 27x further than the model ever goes, their
    difference approaches the full reference separation everywhere, and the index reports the
    whole block unconstrained regardless of what the data say.
    """

    import numpy as np

    from mining_pipeline.engine.workflows.magnetic_inversion import _doi_reference

    model = np.concatenate([np.full(900, 0.00075), np.linspace(0.001, 0.055, 100)])
    settings = CampaignSettings(target_epsg=32647)

    reference = _doi_reference(model, settings)

    assert reference is not None
    assert reference == pytest.approx(float(np.percentile(model, 90.0)))
    # On the scale of the model, not orders above it.
    assert float(np.median(model)) < reference <= float(np.max(model))
    # An explicit setting still wins, for a survey where the operator knows better.
    fixed = CampaignSettings(target_epsg=32647, doi_reference_susceptibility_si=0.02)
    assert _doi_reference(model, fixed) == 0.02
    # Nothing recovered, or a scale down at the solver's own noise: say nothing rather than
    # divide one near-zero by another and report the whole block unconstrained.
    assert _doi_reference(np.array([np.nan, np.nan]), settings) is None
    assert _doi_reference(np.zeros(100), settings) is None
    flat = np.concatenate([np.zeros(999), [1.0]])  # p90 is 0 against a max of 1
    assert _doi_reference(flat, settings) is None


def test_two_reference_models_give_a_doi_field_on_a_synthetic_block():
    """The real pair of inversions: zero reference vs constant reference, same data."""

    pytest.importorskip("simpeg")
    from discretize import TensorMesh
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    from mining_pipeline.engine.workflows.magnetic_inversion import _scalar_inversion, _survey

    mesh = TensorMesh([[(20.0, 6)], [(20.0, 6)], [(20.0, 5)]], x0=(-60, -60, -100))
    active = mesh.cell_centers[:, 2] < 0
    count = int(active.sum())
    east, north = np.meshgrid((-40.0, 0.0, 40.0), (-40.0, 0.0, 40.0))
    locations = np.column_stack((east.ravel(), north.ravel(), np.full(9, 20.0)))
    prepared = {
        "locations": locations,
        "observed": np.zeros(9),
        "uncertainty": np.ones(9),
        "amplitude": 59_200.0,
        "inclination": 69.0,
        "declination": -8.8,
    }
    survey, _data = _survey(prepared)
    simulation = magnetics.simulation.Simulation3DIntegral(
        survey=survey,
        mesh=mesh,
        chiMap=maps.IdentityMap(nP=count),
        active_cells=active,
        engine="choclo",
    )
    centres = mesh.cell_centers[active]
    true_model = np.zeros(count)
    true_model[
        (np.abs(centres[:, 0]) <= 20) & (np.abs(centres[:, 1]) <= 20) & (centres[:, 2] >= -60)
    ] = 0.03
    prepared["observed"] = simulation.dpred(true_model)

    reference = 0.02
    first, _p1, _s1 = _scalar_inversion(mesh, active, prepared)
    second, _p2, _s2 = _scalar_inversion(
        mesh,
        active,
        prepared,
        reference_model=np.full(count, reference),
        initial_model=np.full(count, reference),
    )
    assert not np.allclose(first, second), "the reference model must actually steer the fit"

    doi = depth_of_investigation_index(first, second, 0.0, reference)
    assert doi.shape == (count,)
    assert np.isfinite(doi).all() and doi.min() >= 0.0 and doi.max() <= 1.0

    summary = doi_depth_summary(doi, -centres[:, 2], threshold=0.2, bin_m=20.0)
    assert 0.0 <= summary["constrained_fraction"] <= 1.0
    assert summary["bins"] >= 5
    assert summary["doi_depth_m"] is None or 0.0 <= summary["doi_depth_m"] <= 100.0


def test_inversion_execution_respects_explicit_off_and_rejects_unknown_modes():
    from mining_pipeline.engine.workflows.magnetics import _inversion_execution_allowed as allowed

    assert not allowed(terrain_complete=True, mode="off")
    assert not allowed(terrain_complete=False, mode="off")
    with pytest.raises(MagneticCampaignError, match="Unsupported inversion mode"):
        allowed(terrain_complete=True, mode="vector")


@pytest.mark.parametrize("mode", ["auto", "both"])
def test_auto_and_both_ask_the_inverter_for_the_same_two_models(tmp_path, monkeypatch, mode):
    import pandas as pd
    from discretize import TensorMesh

    from mining_pipeline.core.magnetics import numerical_inversion as driver
    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.engine.workflows import magnetic_inversion as inversion

    mesh = TensorMesh([[10], [10], [10]])
    active = np.ones(mesh.nC, bool)
    frame = pd.DataFrame({"line_id": ["L1", "L2"]})
    prepared = {
        "observed": np.zeros(2),
        "uncertainty": np.ones(2),
        "locations": np.array([[5.0, 5.0, 20.0], [5.0, 6.0, 20.0]]),
        "topography": np.array([[5.0, 5.0, 10.0]]),
        "indices": np.arange(2),
    }
    calls = []

    class VectorReached(Exception):
        pass

    def scalar(*args, **kwargs):
        calls.append("scalar")
        return np.ones(mesh.nC), np.zeros(2), np.ones(mesh.nC)

    def vector(*args, **kwargs):
        calls.append("vector")
        raise VectorReached

    monkeypatch.setattr(
        driver, "_regional_inversion_scopes", lambda *a: ([("test", frame, 50, False, None)], ())
    )
    monkeypatch.setattr(driver, "_prepare", lambda *a: prepared)
    monkeypatch.setattr(driver, "_mesh_resolution", lambda *a, **k: (10.0, 20.0, 20.0))
    monkeypatch.setattr(driver, "_mesh", lambda *a: (mesh, active))
    monkeypatch.setattr(driver.cache, "solver_identity", lambda *a, **k: {})
    monkeypatch.setattr(driver.cache, "prepared_digest", lambda *a: "digest")
    monkeypatch.setattr(driver.constraint_models, "build_for_scope", lambda *a, **k: None)
    monkeypatch.setattr(driver, "estimate_scalar_doi", lambda *a, **k: ({}, {"status": "DISABLED"}))
    monkeypatch.setattr(driver, "_write_residuals", lambda *a, **k: tmp_path / "residuals.parquet")
    monkeypatch.setattr(driver, "_scalar_inversion", scalar)
    monkeypatch.setattr(driver, "_vector_inversion", vector)
    with pytest.raises(VectorReached):
        inversion.run_inversions(
            frame, None, tmp_path, CampaignSettings(target_epsg=32649), mode=mode
        )
    assert calls == ["scalar", "vector"]
