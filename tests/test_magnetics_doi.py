"""Depth-of-investigation helpers are pure numpy and must behave without SimPEG present."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.inversion import (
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

    from mining_pipeline.core.magnetics.inversion import _doi_reference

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

    from mining_pipeline.core.magnetics.inversion import _scalar_inversion, _survey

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


def test_a_skipped_inversion_always_says_why_even_when_the_skip_is_deliberate():
    """A provisional campaign declines `auto` on purpose. It used to decline it in silence.

    The CLI default is `--inversion auto`, and the gate accepts only `scalar` and `both` for a
    provisional campaign - deliberately, because an hour of inversion on corrections that are
    not production-accepted is a cost and a product people over-read. But the branch that
    recorded the skip tested those same two modes, so the default wrote rasters, an atlas and a
    QGIS project, reported "Magnetic campaign completed" and exited 0 with no inversion and
    nothing in the manifest saying so.
    """

    import inspect

    from mining_pipeline.core.magnetics import workflow
    from mining_pipeline.core.magnetics.workflow import _inversion_execution_allowed as allowed

    # The gate itself is unchanged: only an explicit mode inverts a provisional campaign.
    for mode in ("scalar", "both"):
        assert allowed(production=False, terrain_complete=True, mode=mode)
        assert not allowed(production=False, terrain_complete=False, mode=mode)
    assert not allowed(production=False, terrain_complete=True, mode="auto")
    assert not allowed(production=False, terrain_complete=True, mode="off")
    assert allowed(production=True, terrain_complete=False, mode="auto")

    # What changed: every skip that is not an explicit "off" records a gap naming its reason.
    source = inspect.getsource(workflow.process_campaign)
    start = source.index('elif settings.inversion_mode != "off":')
    branch = source[start : source.index("target_coverage = ", start)]
    assert "complete terrain surface" in branch
    assert "--inversion both" in branch
    assert 'state.checks["inversion_completed"] = False' in branch
    # The old branch only fired for the two explicit modes, which is how `auto` stayed silent.
    assert 'in {"scalar", "both"}' not in branch


def test_auto_and_both_ask_the_inverter_for_the_same_two_models():
    """`auto` reaching the inverter means scalar and vector, so the wording must not imply less."""

    import inspect

    from mining_pipeline.core.magnetics import inversion

    source = inspect.getsource(inversion.run_inversions)
    assert 'mode in {"auto", "both"}' in source
