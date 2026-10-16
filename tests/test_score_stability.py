"""A heuristic ranking reports how far it moves when its expert weights move, and nothing more."""

from __future__ import annotations

import pytest

from mining_pipeline.core.interpretation import score_stability as ss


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

    shares = ss.deposit_model_stability(evidence(True))
    assert sum(shares.values()) == pytest.approx(1.0, abs=1e-6)
    assert all(0 <= share <= 1 for share in shares.values())
    assert set(ss.deposit_model_stability(evidence(False)).values()) == {0.0}
