"""A withheld hole reaches nothing that predicts it, and a training hole's support is read as
the source will meet undrilled ground (the calibration programme's CAL-02 and CAL-03)."""

import dataclasses
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.hole_evidence import HoleEvidence
from tests.test_grade_model import GRID, HOLES, _evidence, _holdout_case, _settings, _terrain


def _flipped(evidence: HoleEvidence, hole: str) -> HoleEvidence:
    """``evidence`` with ``hole``'s assays turned over: its vein reads barren and its wall
    rock mineralised, so every outcome of that hole changes."""

    composites = evidence.composites.copy()
    mine = composites.hole_id == hole
    composites.loc[mine, "value"] = np.where(composites.loc[mine, "value"] > 10.0, 1.0, 50.0)
    return dataclasses.replace(evidence, composites=composites)


def _case(tmp_path, evidence, *, support, isolation, objectives=None):
    holdout: dict[str, Any] = {"fold_realisations": 4, "position_draws": 2, "isolation": isolation}
    if objectives is not None:
        holdout["objectives"] = objectives
    ctx, shared = _holdout_case(tmp_path, evidence, holdout)
    ctx.spec["targets"]["calibration"] = {"support": support}
    return ctx, shared


# Columns that carry the outcome itself, which the flip changes by construction.
OUTCOME = ("favour", "mineralised")


@pytest.mark.parametrize(
    ("support", "isolation"), [("in_sample", "shared"), ("cross_fitted", "complete")]
)
def test_turning_a_withheld_hole_s_assays_over_leaves_everything_that_predicts_it(
    tmp_path, support, isolation
):
    from mining_pipeline.engine.workflows import drill_holdout

    base = _evidence()
    flipped = _flipped(base, "H1")
    tables = []
    for evidence in (base, flipped):
        ctx, shared = _case(tmp_path, evidence, support=support, isolation=isolation)
        tables.append(drill_holdout.holdout_predictions(ctx, evidence, shared))
    before, after = (table[table.hole_id == "H1"].reset_index(drop=True) for table in tables)
    assert (before.mineralised != after.mineralised).any()
    predicting = [column for column in before.columns if column not in OUTCOME]
    pd.testing.assert_frame_equal(before[predicting], after[predicting])
    # The other folds learn from H1, so the flip reaches them: the comparison can see a change.
    others = [table[table.hole_id != "H1"].reset_index(drop=True) for table in tables]
    assert not others[0]["reliability_grade_model"].equals(others[1]["reliability_grade_model"])


def test_cross_fitted_grade_support_at_a_hole_does_not_read_that_hole():
    from mining_pipeline.core.interpretation import evidence_sources

    spec = _settings()
    full = {
        "seed": 3,
        "grade_model": spec,
        "targets": {
            "sources": {
                "downhole": {
                    "groups": {},
                    "elements": {"Ag": {"threshold": 10.0, "width_log10": 0.25}},
                },
                "grade_model": {"reliability": 0.6, "fit_prior_count": 10},
            }
        },
    }
    below = np.ones(GRID.count, dtype=bool)
    found = {}
    for name, evidence in (("base", _evidence()), ("flipped", _flipped(_evidence(), "H2"))):
        intervals = evidence_sources.outcome_intervals(
            evidence,
            {"sources": full["targets"]["sources"], "calibration": {"outcome_sources": ["assay"]}},
        )
        cells = evidence_sources.interval_cells(
            evidence, intervals, GRID, terrain=_terrain, draws=2, rng=np.random.default_rng(1)
        )
        in_sample = evidence_sources.grade_evidence(
            full, evidence, GRID, terrain=_terrain, below=below, intervals=intervals, cells=cells
        ).support
        crossed = evidence_sources.cross_fitted_support(
            full,
            evidence,
            GRID,
            intervals,
            cells,
            terrain=_terrain,
            resolve=lambda value: value,
            below=below,
        )["grade_model"]
        found[name] = (intervals.hole_id.to_numpy() == "H2", in_sample, crossed)
    mine, in_sample, crossed = found["base"]
    _, in_sample_flipped, crossed_flipped = found["flipped"]
    assert in_sample is not None and in_sample_flipped is not None
    # In-sample, H2's support is kriged without its composites but with the score transform
    # they helped fit, so turning them over moves it; cross-fitted, nothing of H2 reaches it.
    assert not np.array_equal(in_sample[mine], in_sample_flipped[mine])
    np.testing.assert_array_equal(crossed[mine], crossed_flipped[mine])
    assert crossed[mine].any()


def test_each_hole_s_cross_fitted_support_comes_from_sources_built_without_it(monkeypatch):
    from mining_pipeline.core.interpretation import evidence_sources, source_calibration

    holes = ["A", "B", "C", "D"]
    intervals = pd.DataFrame({"hole_id": np.repeat(holes, 3)})
    # Each interval's draws land in the cell numbered by its hole, so a stand-in source can
    # tell which hole it is read at.
    cells = np.repeat(np.arange(len(holes)), 3)[:, None].repeat(2, axis=1)
    built = []

    def drilled_sources(spec, holes_, grid, *, exclude_holes, **_):
        built.append(frozenset(exclude_holes))
        return [SimpleNamespace(name="structure", without=frozenset(exclude_holes))], {}

    def unit_masses(source, cells, *, reliability, active=None):
        read_at = {holes[int(cell)] for cell in np.unique(cells)}
        assert len(read_at) == 1
        # Support one where the source was built without the hole it is read at.
        return np.full(len(cells), float(read_at <= source.without)), np.zeros(len(cells))

    monkeypatch.setattr(evidence_sources, "drilled_sources", drilled_sources)
    monkeypatch.setattr(source_calibration, "unit_masses", unit_masses)
    spec = {
        "seed": 1,
        "targets": {"sources": {"structure": {"reliability": 0.5, "fit_prior_count": 20}}},
    }
    no_holes: Any = SimpleNamespace()
    support = evidence_sources.cross_fitted_support(
        spec,
        no_holes,
        GRID,
        intervals,
        cells,
        terrain=_terrain,
        resolve=lambda value: value,
        below=np.ones(GRID.count, dtype=bool),
        exclude_holes=("B",),
    )["structure"]
    # B is withheld: it has no support and every build leaves it out as well.
    assert support.tolist() == [1.0] * 3 + [0.0] * 3 + [1.0] * 6
    assert sorted(map(sorted, built)) == [["A", "B"], ["B", "C"], ["B", "D"]]


def _log_evidence(observed_h1, *, unscored=frozenset()):
    """Six scenarios, four holes of five logged samples in three classes, scenario 0 always
    right, so the logs' weights forecast a held-out hole better than equal weights do."""

    from mining_pipeline.core.geology.scenario_weighting import (
        LogEvidence,
        LoggedClasses,
        drill_log_likelihood,
    )

    rng = np.random.default_rng(4)
    holes = np.repeat(["H1", "H2", "H3", "H4"], 5)
    observed = rng.integers(0, 3, len(holes))
    observed[:5] = observed_h1
    predicted = rng.integers(0, 3, (6, 2, len(holes)))
    predicted[0] = observed
    logged = LoggedClasses(hole=holes, observed=observed, length_m=np.full(len(holes), 2.0))
    ll = drill_log_likelihood(
        predicted, logged, categories=3, error_by_hole=0.1, correlation_length_m=5.0
    )
    return LogEvidence(predicted, logged, ll, 3, 0.2, frozenset(unscored))


def test_a_hole_s_logs_neither_weigh_nor_choose_the_weights_of_its_own_fold():
    from mining_pipeline.core.geology.scenario_weighting import (
        held_out_scores,
        leave_one_hole_out,
        posterior_weights,
        weights_without,
    )

    first = _log_evidence([0, 1, 2, 0, 1])
    second = _log_evidence([2, 2, 2, 2, 2])
    # With nothing left out the weights are the run's: its decision and its posterior.
    loo = leave_one_hole_out(
        first.predicted, first.logged, first.log_likelihood, categories=3, minimum_ess_fraction=0.2
    )
    held = held_out_scores(loo)
    assert held["weighted"] < held["equal"]
    weights, applied = weights_without(first, ())
    assert applied
    np.testing.assert_array_equal(
        weights, posterior_weights(first.log_likelihood, minimum_ess_fraction=0.2)[0]
    )
    # H1's logs move the run's weights, but not those of the fold that withholds H1.
    assert not np.array_equal(weights_without(second, ())[0], weights)
    np.testing.assert_array_equal(
        weights_without(first, ("H1",))[0], weights_without(second, ("H1",))[0]
    )


def test_complete_isolation_weighs_each_fold_without_its_hole_and_skips_holes_that_shaped_the_models(
    monkeypatch, tmp_path
):
    from mining_pipeline.core.geology.scenario_weighting import weights_without
    from mining_pipeline.engine.workflows import drill_holdout
    from mining_pipeline.engine.workflows.drill_targeting import Context

    evidence = _log_evidence([0, 1, 2, 0, 1])
    intervals = pd.DataFrame(
        {
            "hole_id": ["H1", "H2", "H3"],
            "from_m": 0.0,
            "to_m": 2.0,
            "favour": [0.9, 0.1, 0.2],
            "mineralised": [True, False, False],
        }
    )
    seen = {}

    def target_model(ctx, holes, shared, *, label, geology_weights=None, **_):
        seen[label] = geology_weights
        return {
            "model": SimpleNamespace(
                belief_mean=np.array([0.5]),
                persistence=np.array([0.5]),
                target=np.array([[True]]),
                weights=np.array([1.0]),
                below_ground=np.ones(1, bool),
                draws={},
            ),
            "fits": [],
            "sources": [],
        }

    monkeypatch.setattr(drill_holdout, "target_model", target_model)
    monkeypatch.setattr(drill_holdout, "_path_cells", lambda *_: np.zeros((2, 1), dtype=int))
    holes: Any = SimpleNamespace(positions=lambda: dict.fromkeys(("H1", "H2", "H3")))
    geology = {"log_evidence": evidence, "conditioning_holes": ["H3"]}
    shared: Any = SimpleNamespace(intervals=intervals, geology=geology)
    for isolation in ("complete", "shared"):
        seen.clear()
        ctx = Context(
            spec={
                "seed": 1,
                "holdout": {"fold_realisations": 2, "position_draws": 2, "isolation": isolation},
                "targets": {"sources": {}},
            },
            spec_dir=tmp_path,
            output=tmp_path,
            rng=np.random.default_rng(0),
        )
        table = drill_holdout.holdout_predictions(ctx, holes, shared)
        if isolation == "complete":
            # H3's logs pinned the models every fold shares, so it is not held out.
            assert sorted(table.hole_id.unique()) == ["H1", "H2"]
            for hole in ("H1", "H2"):
                np.testing.assert_array_equal(
                    seen[f"_fold_{hole}"], weights_without(evidence, (hole,))[0]
                )
        else:
            assert sorted(table.hole_id.unique()) == ["H1", "H2", "H3"]
            assert all(weights is None for weights in seen.values())


def test_a_prior_declares_its_kind_and_basis_and_a_fold_local_one_counts_nothing_twice():
    from mining_pipeline.core.interpretation.evidence_sources import check_calibration
    from mining_pipeline.core.interpretation.source_calibration import (
        fit_reliability,
        prior_provenance,
    )

    assert prior_provenance("magnetics", {"reliability": 0.4}).prior_kind == "unrecorded"
    found = prior_provenance(
        "ip", {"fit_prior_count": 20, "prior": {"kind": "judgement", "basis": "the geologist's"}}
    )
    assert (found.prior_kind, found.prior_basis) == ("judgement", "the geologist's")
    for block, refusal in (
        ({"prior": {"kind": "hunch", "basis": "x"}}, "must be one of"),
        ({"prior": {"kind": "literature"}}, "basis in words"),
        ({"fit_prior_count": 20, "prior": {"kind": "fold_local", "basis": "x"}}, "twice"),
    ):
        with pytest.raises(ValueError, match=refusal):
            prior_provenance("structure", block)
    local = {"fit_prior_count": 0, "prior": {"kind": "fold_local", "basis": "the fold's drilling"}}
    assert prior_provenance("structure", local).prior_kind == "fold_local"
    check_calibration({"targets": {"sources": {"structure": {"reliability": 0.5, **local}}}})

    # A fold-local prior adds no pseudo-count: the fit is the intervals' own lift, counted once.
    support = np.array([1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    mineralised = np.array([1, 1, 0, 1, 0, 0, 0, 0, 0, 0], dtype=bool)
    fit = fit_reliability("structure", support, mineralised, declared=0.5, prior_count=0.0)
    base = mineralised.mean()
    assert fit.fitted == pytest.approx((2 / 3 - base) / (1 - base))
    assert fit.shares["prior_share"] == 0.0 and fit.support == pytest.approx(3.0)
    shrunk = fit_reliability("structure", support, mineralised, declared=0.5, prior_count=20.0)
    assert shrunk.shares["prior_share"] > 0.8


def test_calibration_settings_are_refused_where_they_cannot_be_made():
    from mining_pipeline.core.interpretation.evidence_sources import check_calibration
    from mining_pipeline.engine.workflows.drill_holdout import holdout_isolation

    downhole = {
        "downhole": {"groups": {"assayed": ["assay"]}, "elements": {}},
        "assayed": {"reliability": 0.6, "fit_prior_count": 20},
    }
    with pytest.raises(ValueError, match="own analyses"):
        check_calibration({"targets": {"sources": downhole}})
    check_calibration(
        {"targets": {"sources": downhole, "calibration": {"support": "cross_fitted"}}}
    )
    with pytest.raises(ValueError, match="calibration.support"):
        check_calibration({"targets": {"sources": {}, "calibration": {"support": "both"}}})
    assert holdout_isolation({}) == "shared"
    with pytest.raises(ValueError, match="holdout.isolation"):
        holdout_isolation({"isolation": "partial"})


def test_each_withheld_interval_is_scored_under_the_objective_its_distance_sets(tmp_path):
    from mining_pipeline.core.drilling.validation import collar_spacing, prediction_objectives
    from mining_pipeline.engine.workflows import drill_holdout

    spacing = collar_spacing(list(HOLES.values()))
    # H1, H5 and H6 lie 30 m apart, H3 and H4 60 m, H2 150 m from H5.
    assert spacing == pytest.approx(45.0)
    assert prediction_objectives(
        [10.0, 30.0, 60.0, 100.0, np.nan], spacing, infill_spacings=0.5, step_out_spacings=1.5
    ).tolist() == ["infill", "step-out", "step-out", "greenfield", "unclassified"]
    assert prediction_objectives([10.0], None, infill_spacings=0.5, step_out_spacings=1.5)[0] == (
        "unclassified"
    )

    rule = {"infill_spacings": 0.5, "step_out_spacings": 1.5}
    ctx, shared = _case(
        tmp_path, _evidence(), support="in_sample", isolation="shared", objectives=rule
    )
    table = drill_holdout.holdout_predictions(ctx, _evidence(), shared)
    distance = table.groupby("hole_id").distance_to_kept_hole_m
    # Vertical holes over the same depths: each interval is its collar's distance from the
    # nearest other collar.
    assert distance.min().to_dict() == pytest.approx(distance.max().to_dict())
    assert distance.min()["H1"] == pytest.approx(30.0)
    assert distance.min()["H3"] == pytest.approx(60.0)
    objectives = table.groupby("hole_id").objective.unique()
    assert objectives["H1"].tolist() == ["step-out"]
    assert objectives["H2"].tolist() == ["greenfield"]
    scores = drill_holdout.objective_scores(ctx, table)
    assert scores["rule"] == rule
    assert scores["step-out"]["holes"] == 5 and scores["greenfield"]["holes"] == 1


def test_a_hole_whose_logged_cover_pins_the_models_is_one_that_shaped_them():
    from mining_pipeline.core.geology.drill_ensemble import _cover_pins

    observations = [
        {"hole_id": "H1", "state": "accepted"},
        {"hole_id": "H2", "state": "withheld_conflict"},
        {"hole_id": "H3", "state": "accepted"},
    ]
    pinning = {"cover_model": {"holes_pinning": 2, "observations": observations}}
    assert _cover_pins(pinning) == {"H1", "H3"}
    # Where the cover's solve failed, no log pins it.
    failed = {"cover_model": {"holes_pinning": 0, "observations": observations}}
    assert _cover_pins(failed) == set()
    assert _cover_pins(None) == set()
