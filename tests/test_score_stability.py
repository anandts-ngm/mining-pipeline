"""A heuristic ranking reports how far it moves when its expert weights move, and nothing more."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.interpretation import score_stability as ss


def _classify(score: float) -> str:
    return "A" if score >= 75 else "B" if score >= 55 else "C" if score >= 35 else "D"


def _rank(member_scores, ids, areas):
    return ss.prospect_rank_stability(
        member_scores, ["geology", "geochem"], ids=ids, areas=areas, classify=_classify
    )


def test_a_lead_owed_to_one_criterion_is_found_by_removing_that_criterion():
    # P1 leads on geology alone; P2 has only geochemistry, five points behind.
    table, _summary = _rank(
        [np.array([[40.0, 0.0]]), np.array([[0.0, 35.0]])], ids=["P1", "P2"], areas=[1.0, 1.0]
    )
    first = table.set_index("candidate_id").loc["P1"]
    assert first["nominal_rank"] == 1
    assert first["rank_most_sensitive_to"] == "geology"
    assert first["rank_without_that_criterion"] == 2
    # Five points in forty is inside the redrawn band, so the order does flip in some draws.
    assert first["rank_p95"] == 2 and 0 < first["top_k_fraction"] <= 1


def test_a_prospect_ahead_on_every_criterion_keeps_its_place_under_any_weighting():
    table, summary = _rank(
        [np.array([[40.0, 40.0]]), np.array([[5.0, 5.0]])], ids=["P1", "P2"], areas=[1.0, 1.0]
    )
    first = table.set_index("candidate_id").loc["P1"]
    assert (first["rank_p05"], first["rank_p95"]) == (1, 1)
    # 80 points with +/-50 % weights spans 40-120: always class A or B, never lower.
    assert first["nominal_class"] == "A"
    assert 0 < first["class_retained_fraction"] < 1
    assert summary["basis"].startswith("Weights are expert-assigned heuristic priors")


def test_ties_in_score_fall_to_the_larger_prospect_as_the_nominal_ranking_does():
    table, _summary = _rank(
        [np.array([[30.0, 0.0]]), np.array([[30.0, 0.0]])], ids=["small", "large"], areas=[1, 5]
    )
    ranks = table.set_index("candidate_id")["nominal_rank"]
    assert (ranks["large"], ranks["small"]) == (1, 2)


def test_the_same_seed_reports_the_same_stability():
    scores = [np.array([[20.0, 15.0], [10.0, 0.0]]), np.array([[0.0, 30.0]])]
    first, _ = _rank(scores, ids=["P1", "P2"], areas=[2.0, 1.0])
    second, _ = _rank(scores, ids=["P1", "P2"], areas=[2.0, 1.0])
    assert first.equals(second)


def test_criteria_present_in_the_same_cells_are_reported_as_one_source_counted_twice():
    together = np.array([[20.0, 15.0, 0.0], [20.0, 15.0, 0.0], [0.0, 0.0, 10.0], [0.0, 0.0, 0.0]])
    _table, summary = ss.prospect_rank_stability(
        [together],
        ["geology", "structure", "geochem"],
        ids=["P1"],
        areas=[1.0],
        classify=_classify,
    )
    pairs = [tuple(item["criteria"]) for item in summary["co_dependent_criteria"]]
    # Geology and structure appear only together; geochemistry is rare but never shares a cell,
    # so its co-absence with them must not pass for agreement.
    assert pairs == [("geology", "structure")]


def test_the_spread_must_keep_every_weight_positive():
    with pytest.raises(ValueError, match="spread"):
        ss.weight_factors(3, spread=1.0)


def test_deposit_model_leadership_shares_sum_to_one_only_when_something_scored():
    from mining_pipeline.core.interpretation.deposit_models import (
        DEPOSIT_MODEL_SCORING_CRITERIA,
        CriterionEvidence,
    )

    def evidence(present: bool):
        return [
            CriterionEvidence(key, label, points, ("E1",) if present else (), int(present), "test")
            for key, label, points in DEPOSIT_MODEL_SCORING_CRITERIA
        ]

    shares = ss.deposit_model_stability(evidence(True), observed_elements=("Cu", "Au"))
    assert sum(shares.values()) == pytest.approx(1.0, abs=1e-6)
    assert all(0 <= share <= 1 for share in shares.values())
    assert set(ss.deposit_model_stability(evidence(False)).values()) == {0.0}
