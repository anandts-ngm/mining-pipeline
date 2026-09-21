"""Scientific regression checks for magnetic units, uncertainty and model qualification."""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics import constraints, units
from mining_pipeline.core.magnetics import depth_of_investigation as doi
from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.core.magnetics.model_quality import doi_pair_usable, fit_quality


@pytest.mark.parametrize(
    ("column", "value", "expected"),
    [("susceptibility_si", 2.0, 2.0), ("susceptibility_x1e-3_si", 0.2, 0.0002)],
)
def test_declared_units_override_magnitude(tmp_path, column, value, expected):
    path = tmp_path / "susceptibility.csv"
    pd.DataFrame({"x": [1.0], "y": [2.0], column: [value]}).to_csv(path, index=False)
    result = constraints.read_constraint_points(path, epsg=32649)
    assert result["susceptibility_si"].iloc[0] == pytest.approx(expected)


def test_ambiguous_or_conflicting_units_are_not_guessed():
    ambiguous = pd.DataFrame({"chi": [2.0]})
    with pytest.raises(ValueError, match="requires declared"):
        constraints.susceptibility_values(ambiguous, "chi")
    ambiguous["units"] = "1e-3 SI"
    result, scaled = constraints.susceptibility_values(ambiguous, "chi")
    assert result.iloc[0] == 0.002 and scaled
    conflicting = ambiguous.rename(columns={"chi": "susceptibility_si"})
    with pytest.raises(ValueError, match="conflicting"):
        constraints.susceptibility_values(conflicting, "susceptibility_si")


def test_high_susceptibility_constraints_are_not_clipped_to_default_bounds(tmp_path):
    path = tmp_path / "susceptibility.csv"
    pd.DataFrame({"x": [0.0], "y": [0.0], "susceptibility_si": [2.0]}).to_csv(path, index=False)
    mesh = SimpleNamespace(cell_centers=np.array([[0.0, 0.0, -5.0]]))
    result = constraints.build_for_scope(
        mesh,
        np.array([True]),
        (path,),
        epsg=32649,
        terrain_of=lambda x, y: np.zeros_like(x),
        cell=10.0,
        core_depth_m=100.0,
    )
    assert result is not None
    assert result.reference[0] == 2.0
    assert result.lower[0] == 1.0 and result.upper[0] == 3.0


def test_parallel_remanence_cannot_be_separated_from_induction_by_projection():
    field = units.field_unit_vector(60.0, 10.0)
    # A known synthetic remanence aligned with the field has zero perpendicular component.
    total = (0.01 + 0.05) * field
    products = units.vector_products(total[None, :], 50_000.0, 60.0, 10.0)
    assert products["parallel_si"][0] == pytest.approx(0.06)
    assert products["perpendicular_si"][0] == pytest.approx(0.0, abs=1e-12)
    assert products["transverse_ratio"][0] == pytest.approx(0.0, abs=1e-12)
    assert "induced_si" not in products and "remanent_si" not in products


def test_zero_magnetization_has_no_direction():
    products = units.vector_products(np.zeros((3, 3)), 50_000.0, 60.0, 10.0)
    assert np.all(products["amplitude_si"] == 0)
    for name in ("inclination_deg", "declination_deg", "angle_to_field_deg", "transverse_ratio"):
        assert np.isnan(products[name]).all()


@pytest.mark.parametrize(
    ("residual", "limit", "status"),
    [
        (1.0, False, "FIT_TARGET_REACHED"),
        (3.0, False, "MISFIT_ABOVE_TARGET"),
        (0.5, True, "ITERATION_LIMIT"),
        (np.nan, False, "INVALID_NUMERICS"),
    ],
)
def test_fit_quality_does_not_confuse_stopping_with_a_usable_fit(residual, limit, status):
    result = fit_quality([residual], [0.0], [1.0], {"iteration_limit_reached": limit})
    assert result["status"] == status
    assert fit_quality([1.0], [0.0], [0.0], {})["status"] == "INVALID_NUMERICS"


def test_doi_pair_requires_both_fits_and_unexhausted_budgets():
    good = {"phi_d": 100.0, "iteration_limit_reached": False}
    assert doi_pair_usable({"a": good, "b": good}, 100)
    assert not doi_pair_usable({"a": good, "b": {**good, "phi_d": 2000.0}}, 100)
    assert not doi_pair_usable({"a": good, "b": {**good, "iteration_limit_reached": True}}, 100)
    assert not doi_pair_usable({"a": good}, 100)


@pytest.mark.parametrize(("phi_d", "stopped", "beta"), [(200.0, False, 5.0), (105.0, True, 10.0)])
def test_irls_cycle_limit_does_not_finish_an_underfit_model(monkeypatch, phi_d, stopped, beta):
    from simpeg.directives import UpdateIRLS

    from mining_pipeline.core.magnetics.regularization import TargetMisfitIRLS

    optimizer = SimpleNamespace(stopNextIteration=False, maxIter=40)
    problem = SimpleNamespace(phi_d=phi_d, beta=10.0)
    monkeypatch.setattr(TargetMisfitIRLS, "opt", property(lambda self: optimizer))
    monkeypatch.setattr(TargetMisfitIRLS, "invProb", property(lambda self: problem))
    monkeypatch.setattr(TargetMisfitIRLS, "misfit_from_chi_factor", lambda self, chi: 100.0 * chi)
    monkeypatch.setattr(
        UpdateIRLS, "endIter", lambda self: setattr(optimizer, "stopNextIteration", True)
    )
    directive = TargetMisfitIRLS(cooling_factor=2.0)
    directive.endIter()
    assert optimizer.stopNextIteration is stopped
    assert problem.beta == beta
    assert optimizer.maxIter == 40


def test_doi_weights_octree_cell_volume_and_includes_last_depth_bin():
    result = doi.doi_depth_summary(
        np.array([0.1, 0.9]),
        np.array([10.0, 20.0]),
        threshold=0.2,
        bin_m=10.0,
        weights=np.array([8.0, 1.0]),
    )
    assert result["constrained_fraction"] == pytest.approx(8.0 / 9.0)
    assert result["doi_depth_m"] == 20.0


@pytest.mark.parametrize("underfit", [False, True])
def test_scalar_doi_excludes_padding_and_withholds_an_underfit_pair(monkeypatch, underfit):
    from shapely.geometry import box

    def smooth(mesh, active, prepared, reference, *, diagnostics, **kwargs):
        diagnostics[str(reference)] = {
            "phi_d": 100.0 if underfit else 4.0,
            "iteration_limit_reached": False,
        }
        return np.array([0.01, 0.01]) + np.array([0.0, reference])

    monkeypatch.setattr(doi, "_doi_smooth_run", smooth)
    mesh = SimpleNamespace(
        cell_centers=np.array([[0.0, 0.0, -5.0], [100.0, 0.0, -5.0]]),
        h_gridded=np.array([[10.0, 10.0, 10.0], [80.0, 80.0, 80.0]]),
    )
    prepared = {"observed": np.zeros(4), "topography": np.array([[0.0, 0.0, 0.0]])}
    fields, metadata = doi.estimate_scalar_doi(
        mesh,
        np.array([True, True]),
        prepared,
        settings=CampaignSettings(target_epsg=32649, depth_of_investigation=True),
        lower=0.0,
        upper=1.0,
        footprint=box(-10.0, -10.0, 10.0, 10.0),
        core_depth_m=20.0,
    )
    if underfit:
        assert fields == {} and metadata["status"] == "NOT_ESTIMATED"
    else:
        assert metadata["constrained_fraction"] == 1.0
        assert metadata["doi_depth_m"] is None
        assert fields["doi_index"].tolist() == pytest.approx([0.0, 1.0])
