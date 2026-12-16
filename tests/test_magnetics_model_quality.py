"""Scientific regression checks for magnetic units, uncertainty and model qualification."""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics import constraints, units
from mining_pipeline.core.magnetics import depth_of_investigation as doi
from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.core.magnetics.model_quality import doi_pair_usable, fit_quality
from mining_pipeline.core.reference_doi import TRADE_OFF_FITS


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

    from mining_pipeline.core.inversion_directives import TargetMisfitIRLS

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


@pytest.mark.parametrize(
    ("cycles", "count", "reason"),
    [(0, 0, "target_misfit"), (3, 3, "irls_cycle_limit"), (3, 2, "irls_converged")],
)
def test_a_fit_allowed_no_irls_cycles_does_not_end_on_their_limit(
    monkeypatch, cycles, count, reason
):
    from simpeg.directives import UpdateIRLS

    from mining_pipeline.core.inversion_directives import TargetMisfitIRLS

    monkeypatch.setattr(UpdateIRLS, "stopping_criteria", lambda self: True)
    directive = TargetMisfitIRLS(max_irls_iterations=cycles)
    directive.metrics.irls_iteration_count = count
    assert directive.stopping_criteria()
    assert directive.stop_reason == reason


@pytest.mark.parametrize(
    ("cycles", "status", "reason"),
    [
        (0, "FIT_TARGET_REACHED", "objective_settled"),
        (1, "IRLS_CYCLE_LIMIT", "irls_cycle_limit"),
    ],
)
def test_mvi_without_sparse_cycles_is_the_smooth_cartesian_model(cycles, status, reason):
    from mining_pipeline.core.magnetics.model_quality import (
        mvi_model_stage,
        settings_fit_quality,
    )
    from mining_pipeline.core.magnetics.solvers import _vector_inversion
    from tests.helpers.magnetics import synthetic_block

    mesh, active, prepared = synthetic_block()
    settings = CampaignSettings(target_epsg=32649, inversion_irls_iterations=cycles)
    diagnostics: dict = {}
    vector, predicted, _sensitivity = _vector_inversion(
        mesh, active, prepared, diagnostics=diagnostics, settings=settings
    )
    stage = mvi_model_stage(diagnostics)
    quality = settings_fit_quality(
        settings, prepared["observed"], predicted, prepared["uncertainty"], stage
    )
    assert quality["status"] == status and quality["stop_reason"] == reason
    assert diagnostics["spherical"]["ran"] is bool(cycles)
    # Before a sparse stage the Cartesian fit is left where its cooling crossed the target;
    # as the model itself it is converged at the trade-off that puts it there.
    assert diagnostics["cartesian"]["stop_reason"] == (
        "target_misfit" if cycles else "objective_settled"
    )
    assert diagnostics["cartesian"]["trade_off"]["rule"] == (
        "cooled_to_target" if cycles else "landed_at_target"
    )
    assert diagnostics["cartesian"]["history"]["phi_d"]
    assert vector.shape == (int(active.sum()), 3) and np.isfinite(vector).all()
    if cycles:
        assert stage is diagnostics["spherical"] and stage["irls_cycles"] == 1
        return
    assert stage is diagnostics["cartesian"]
    assert "smooth Cartesian fit is the model" in diagnostics["spherical"]["reason"]
    # The prediction is the smooth model's own: its misfit is the one the Cartesian stage
    # was converged at, its target.
    misfit = float(np.sum(((prepared["observed"] - predicted) / prepared["uncertainty"]) ** 2))
    assert misfit == pytest.approx(stage["phi_d"], rel=1e-6)
    assert misfit == pytest.approx(len(predicted), rel=0.11)
    with pytest.raises(ValueError, match="amplitude bound"):
        _vector_inversion(
            mesh, active, prepared, settings=settings, amplitude_upper=np.ones(int(active.sum()))
        )


def test_an_mvi_record_is_read_at_the_stage_that_made_its_model():
    from mining_pipeline.core.magnetics.model_quality import mvi_model_stage
    from mining_pipeline.products.inversion_figures import _history_of

    cartesian = {"stop_reason": "target_misfit", "history": {"phi_d": [90.0, 8.0]}}
    spherical = {"stop_reason": "irls_cycle_limit", "history": {"phi_d": [8.0, 7.0]}}
    smooth = {"cartesian": cartesian, "spherical": {"ran": False, "reason": "no cycles"}}
    sparse = {"cartesian": cartesian, "spherical": {"ran": True, **spherical}}
    assert mvi_model_stage(smooth) is cartesian
    assert mvi_model_stage(sparse) is sparse["spherical"]
    # Records from before the spherical stage could be skipped say nothing of whether it ran,
    # and the oldest hold its entries at their top level.
    assert mvi_model_stage({"cartesian": cartesian, "spherical": spherical}) is spherical
    assert mvi_model_stage(spherical) is spherical
    assert _history_of({"convergence": {"mvi": smooth}}, "mvi")["phi_d"] == [90.0, 8.0]
    assert _history_of({"convergence": {"mvi": sparse}}, "mvi")["phi_d"] == [8.0, 7.0]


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


@pytest.mark.parametrize("underfit", [None, "cooled", "reference"])
def test_scalar_doi_excludes_padding_and_withholds_an_underfit_pair(monkeypatch, underfit):
    from shapely.geometry import box

    runs = []

    def smooth(mesh, active, prepared, reference, *, diagnostics, beta=None, **kwargs):
        runs.append((reference, beta))
        misfit = underfit == "cooled" or (underfit == "reference" and reference > 0)
        diagnostics[f"reference_{reference:g}"] = {
            "phi_d": 100.0 if misfit else 4.0,
            "iteration_limit_reached": False,
            "beta": 3.0,
        }
        # Agrees at the top of the column, follows the reference at its bottom and in padding.
        return np.full(4, 0.01) + reference * np.array([0.0, 0.3, 1.0, 1.0])

    monkeypatch.setattr(doi, "_doi_smooth_run", smooth)
    # A column of three 10 m cells under the survey and one padding cell beside it.
    mesh = SimpleNamespace(
        cell_centers=np.array(
            [[0.0, 0.0, -5.0], [0.0, 0.0, -15.0], [0.0, 0.0, -25.0], [100.0, 0.0, -5.0]]
        ),
        h_gridded=np.array([[10.0] * 3] * 3 + [[80.0] * 3]),
    )
    prepared = {"observed": np.zeros(4), "topography": np.array([[0.0, 0.0, 0.0]])}
    fields, metadata = doi.estimate_scalar_doi(
        mesh,
        np.ones(4, dtype=bool),
        prepared,
        settings=CampaignSettings(target_epsg=32649, depth_of_investigation=True),
        lower=0.0,
        upper=1.0,
        footprint=box(-10.0, -10.0, 10.0, 10.0),
        core_depth_m=20.0,
    )
    if underfit == "cooled":
        # A trade-off that never fitted the data makes no pair, so the pair is not run.
        assert runs == [(0.0, None)]
        assert fields == {} and metadata["status"] == "NOT_ESTIMATED"
    elif underfit == "reference":
        # The reference fit spends every trial trade-off without reaching the target misfit.
        assert len(metadata["trade_off"]["second"]["fits"]) == TRADE_OFF_FITS
        assert fields == {} and metadata["status"] == "NOT_ESTIMATED"
        assert "converged reference fit" in metadata["reason"]
    else:
        # The zero-reference fit is cooled; each fit then converges at the trade-off that puts
        # it at the target misfit, which these stand-in fits reach at the first one tried.
        assert runs == [(0.0, None), (0.0, pytest.approx(3.0)), (0.01, pytest.approx(3.0))]
        assert metadata["bottom_ratio"] == pytest.approx(1.0)
        assert fields["doi_index"].tolist() == pytest.approx([0.0, 0.3, 1.0, 1.0])
        # Only the core counts: half its volume is constrained, and constraint is lost at 10 m.
        assert metadata["constrained_fraction"] == pytest.approx(0.5)
        assert metadata["doi_depth_m"] == 10.0


def test_a_fixed_trade_off_fit_stops_only_once_its_data_misfit_settles():
    from mining_pipeline.core.inversion_directives import ObjectiveSettled

    problem = SimpleNamespace(beta=1.0, phi_d=0.0, phi_m=0.0, opt=SimpleNamespace())
    directive = ObjectiveSettled()
    directive._inversion = SimpleNamespace(invProb=problem)
    directive.initialize()
    stops = []
    # The regularisation is most of the objective: the objective changes by under 0.1 % while
    # the data misfit swings by a third, and only the last two iterations settle both.
    for phi_d, phi_m in (
        (4400.0, 450000.0),
        (6100.0, 448000.0),
        (3900.0, 450100.0),
        (3910.0, 450050.0),
    ):
        problem.phi_d, problem.phi_m, problem.opt.stopNextIteration = phi_d, phi_m, False
        directive.endIter()
        stops.append(problem.opt.stopNextIteration)
    assert stops == [False, False, False, True]


def _block_record(**overrides):
    """A block's inversion metadata, shaped as the campaign writes it since fit statuses exist."""

    record = {
        "fit": {"scalar_normalized_rmse": 1.07, "mvi_normalized_rmse": 1.10},
        "convergence": {
            "scalar": {"iteration_limit_reached": False},
            "mvi": {"spherical": {"iteration_limit_reached": False}},
        },
        "model_quality": {
            "scalar": {"status": "FIT_TARGET_REACHED"},
            "mvi": {"status": "FIT_TARGET_REACHED"},
        },
        "depth_of_investigation": {"status": "ESTIMATED", "threshold": 0.2},
        "mvi_depth_of_investigation": {
            "status": "NOT_ESTIMATED",
            "reason": "Scalar reference-model DOI does not establish vector-model resolution.",
        },
    }
    record.update(overrides)
    return record


def test_a_fitted_magnetic_model_supports_decisions_and_says_what_its_depth_rests_on():
    from mining_pipeline.core.magnetics.model_quality import magnetic_model_support

    scalar = magnetic_model_support(_block_record(), "scalar")
    vector = magnetic_model_support(_block_record(), "mvi")
    assert scalar.eligible and scalar.doi_state == "computed"
    assert vector.eligible and vector.doi_state == "not_estimated"
    assert "vector-model resolution" in vector.decision_basis


def test_a_magnetic_record_from_before_fit_statuses_is_judged_by_its_own_misfit():
    from mining_pipeline.core.magnetics.model_quality import magnetic_model_support

    # The 2026-09-16 Nergui Undur licence blocks: no model_quality, scalar NRMS 1.07, MVI 1.68.
    legacy = _block_record(fit={"scalar_normalized_rmse": 1.07, "mvi_normalized_rmse": 1.68})
    del legacy["model_quality"], legacy["mvi_depth_of_investigation"]
    scalar = magnetic_model_support(legacy, "scalar")
    vector = magnetic_model_support(legacy, "mvi")
    assert scalar.eligible and "derived from the recorded misfit" in scalar.fit_status
    assert not vector.eligible and "MISFIT_ABOVE_TARGET" in vector.fit_status
    assert vector.decision_use == "diagnostic_only"


@pytest.mark.parametrize(
    ("record", "kind", "eligible", "doi_state"),
    [
        (
            _block_record(model_quality={"scalar": {"status": "ITERATION_LIMIT"}}),
            "scalar",
            False,
            "computed",
        ),
        (
            _block_record(
                depth_of_investigation={"status": "NOT_ESTIMATED", "reason": "pair underfit"}
            ),
            "scalar",
            False,
            "failed",
        ),
        (
            _block_record(depth_of_investigation={"status": "NOT_ESTIMATED"}),
            "scalar",
            True,
            "disabled",
        ),
        (_block_record(depth_of_investigation=None), "scalar", False, "unrecorded"),
        (_block_record(fit={}, model_quality={}, convergence={}), "mvi", False, "not_estimated"),
    ],
)
def test_magnetic_decision_use_follows_the_fit_and_the_requested_doi(
    record, kind, eligible, doi_state
):
    from mining_pipeline.core.magnetics.model_quality import magnetic_model_support

    support = magnetic_model_support(record, kind)
    assert support.eligible is eligible
    assert support.doi_state == doi_state
    assert support.decision_basis


def test_an_mvi_model_names_the_stage_that_made_it_in_its_file_and_its_record(tmp_path):
    """MAG-08: the vector model's file is named for the sparse spherical stage whatever ran, so
    the file itself and the scope's record carry the stage that made it, read the one way."""

    import pyvista as pv

    from mining_pipeline.core.magnetics.model_quality import MVI_STAGES, mvi_stage
    from mining_pipeline.core.magnetics.numerical_inversion import _write_model
    from tests.helpers.magnetics import synthetic_block

    cartesian = {"stop_reason": "target_misfit"}
    smooth = {"cartesian": cartesian, "spherical": {"ran": False, "reason": "no cycles"}}
    sparse = {"cartesian": cartesian, "spherical": {"ran": True, "stop_reason": "irls"}}
    assert mvi_stage(smooth) == "smooth_cartesian"
    assert mvi_stage(sparse) == "sparse_spherical"
    # Records from before the stage could be skipped ran it.
    assert mvi_stage({"cartesian": cartesian, "spherical": {"stop_reason": "irls"}}) == (
        "sparse_spherical"
    )
    assert mvi_stage({"stop_reason": "irls"}) == "sparse_spherical"
    assert set(MVI_STAGES) == {"smooth_cartesian", "sparse_spherical"}

    mesh, active, _prepared = synthetic_block()
    values = np.zeros(int(active.sum()))
    for stage in MVI_STAGES:
        path = _write_model(
            mesh,
            active,
            {"magnetization_amplitude_si": values},
            tmp_path / f"{stage}_MVI_Sparse_Spherical_Model_v01.vtu",
            32649,
            mvi_stage=stage,
        )
        model = pv.read(path)
        assert list(model.field_data["mvi_stage"]) == [stage]
        assert MVI_STAGES[stage] in list(model.field_data["mvi_stage_description"])[0]
    scalar = pv.read(
        _write_model(mesh, active, {"susceptibility_si": values}, tmp_path / "s.vtu", 32649)
    )
    assert "mvi_stage" not in scalar.field_data


def test_the_stage_that_made_an_mvi_model_is_read_from_its_scope_record(tmp_path):
    """MAG-08 (review of 16 December 2026): the MVI model's file keeps the sparse spherical
    stage's name whichever stage made it, so its readers name the stage from the scope's
    record: its ``mvi_model_stage``, else the stage its ``mvi`` description names (records
    written before the stage was named), else none. The 3-D view's amplitude shells carry it."""

    import json

    from mining_pipeline.core.magnetics.model_quality import MVI_DESCRIPTIONS, recorded_mvi_stage
    from mining_pipeline.products.scene_models import model_stage

    assert recorded_mvi_stage({"mvi_model_stage": "smooth_cartesian"}) == "smooth_cartesian"
    for stage, text in MVI_DESCRIPTIONS.items():
        assert recorded_mvi_stage({"mvi": text}) == stage
    assert recorded_mvi_stage({"mvi": "something else"}) is None
    assert recorded_mvi_stage({"mvi_model_stage": "unknown_stage"}) is None
    assert recorded_mvi_stage({}) is None

    scope = tmp_path / "AREA-01"
    scope.mkdir()
    model = scope / "AREA-01_MVI_Sparse_Spherical_Model_v01.vtu"
    model.write_bytes(b"")
    shell = {"quantity": "mvi_amplitude", "authoritative_vtu": {"path": str(model)}}
    assert model_stage(shell) is None
    (scope / "AREA-01_Inversion_Metadata_v01.json").write_text(
        json.dumps({"mvi": MVI_DESCRIPTIONS["smooth_cartesian"]}), encoding="utf-8"
    )
    assert model_stage(shell) == "smooth_cartesian"
    assert model_stage({**shell, "quantity": "susceptibility"}) is None
