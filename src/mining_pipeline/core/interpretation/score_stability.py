"""How far the deposit-model ranking moves when its expert weights move.

The desktop score is a rubric. An expert assigned each criterion's weight and each deposit
model's affinity share, and nothing in the record tests those numbers against outcomes: no
drilled prospect, no held-out discovery, no blind review has calibrated them. Until such labels
exist, the honest statement is how much the leading model depends on the chosen numbers, and
that is what this module measures. It is not a probability or a calibration.
"""

from __future__ import annotations

import numpy as np

__all__ = ["SEED", "SPREAD", "deposit_model_stability"]

#: Each weight is drawn from [1 - SPREAD, 1 + SPREAD] times its nominal value. Half again either
#: way is wide enough to cover the disagreement between two reasonable experts over one rubric.
SPREAD = 0.5
#: Fixed so a rerun on the same evidence reports the same stability.
SEED = 1729


def deposit_model_stability(
    evidence,
    *,
    draws: int = 200,
    spread: float = SPREAD,
    seed: int = SEED,
) -> dict[str, float]:
    """Share of redrawn rubrics in which each candidate model comes out on top.

    Both the expert affinity shares (capped at their full weight) and each criterion's maximum
    points are redrawn. A model leading in nearly every draw leads because of its evidence; one
    that wins about as often as a rival leads because of the chosen numbers.
    """

    from mining_pipeline.core.interpretation.deposit_models import (
        DEPOSIT_MODEL_CRITERION_AFFINITY,
        deposit_model_total,
        score_deposit_models,
    )

    models = list(DEPOSIT_MODEL_CRITERION_AFFINITY)
    criteria = [item.criterion_id for item in evidence]
    rng = np.random.default_rng(seed)
    wins = dict.fromkeys(models, 0)
    for _ in range(draws):
        affinities = {
            model: {
                key: min(1.0, share * rng.uniform(1 - spread, 1 + spread))
                for key, share in DEPOSIT_MODEL_CRITERION_AFFINITY[model].items()
            }
            for model in models
        }
        scale = dict(zip(criteria, rng.uniform(1 - spread, 1 + spread, len(criteria)), strict=True))
        redrawn = [
            item._replace(max_points=max(1, round(item.max_points * scale[item.criterion_id])))
            for item in evidence
        ]
        scored = score_deposit_models(redrawn, affinities=affinities)
        totals = {model: deposit_model_total(rows) for model, rows in scored.items()}
        best = max(totals.values())
        # A draw where nothing scores has no leader, and a tie is shared rather than awarded.
        leaders = [model for model, total in totals.items() if total == best and best > 0]
        for model in leaders:
            wins[model] += 1 / len(leaders)
    return {model: round(count / draws, 3) for model, count in wins.items()}
