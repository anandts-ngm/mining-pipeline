"""How far a heuristic score's ranking moves when its expert weights move.

The desktop scores are rubrics. An expert assigned each criterion's weight and each deposit
model's affinity share, and nothing in the record tests those numbers against outcomes: no
drilled prospect, no held-out discovery, no blind review has calibrated them. Until such labels
exist, the honest statement is how much a ranking depends on the chosen numbers, and that is
what this module measures.

Each weight is drawn independently from a band around its nominal value, the score recomputed,
and the ranking compared with the nominal one. One-at-a-time ablations then show which single
criterion a rank is most sensitive to. None of this is a probability or a calibration: a
prospect that keeps its class in every draw is robust to the weighting, not likely to be
mineralised.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import numpy as np

__all__ = [
    "DRAWS",
    "SEED",
    "SPREAD",
    "deposit_model_stability",
    "prospect_rank_stability",
    "weight_factors",
    "write_prospect_rank_stability",
]

#: Each weight is drawn from [1 - SPREAD, 1 + SPREAD] times its nominal value. Half again either
#: way is wide enough to cover the disagreement between two reasonable experts over one rubric.
SPREAD = 0.5
DRAWS = 500
#: Fixed so a rerun on the same evidence reports the same stability.
SEED = 1729
#: Two criteria present together in this share of the cells where either is present are probably
#: reading the same source, and are reported as such: summing both counts that evidence twice.
#: Overlap of presence is used rather than plain agreement, which two rare criteria reach by both
#: being absent almost everywhere.
CO_DEPENDENCE = 0.8
BASIS = (
    "Weights are expert-assigned heuristic priors, not calibrated against outcomes. Stability "
    "is measured by redrawing every weight within +/-{spread:.0%} of its nominal value "
    "({draws} seeded draws) and by removing one criterion at a time. It is not a probability."
)


def weight_factors(
    count: int, *, draws: int = DRAWS, spread: float = SPREAD, seed: int = SEED
) -> np.ndarray:
    """``(draws, count)`` multiplicative factors, each uniform within the spread."""

    if not 0 <= spread < 1:
        raise ValueError("spread must be in [0, 1) so every weight stays positive")
    return np.random.default_rng(seed).uniform(1 - spread, 1 + spread, size=(draws, count))


def _ranks(peaks: np.ndarray, areas: np.ndarray) -> np.ndarray:
    """1-based ranks per row of ``peaks`` (draws x prospects): score first, then area."""

    order = np.lexsort((-np.broadcast_to(areas, peaks.shape), -peaks), axis=-1)
    ranks = np.empty_like(order)
    rows = np.arange(order.shape[0])[:, None]
    ranks[rows, order] = np.arange(1, order.shape[1] + 1)
    return ranks


def prospect_rank_stability(
    member_scores: Sequence[np.ndarray],
    criteria: Sequence[str],
    *,
    ids: Sequence[str],
    areas: Sequence[float],
    classify: Callable[[float], str],
    top_k: int = 3,
    draws: int = DRAWS,
    spread: float = SPREAD,
    seed: int = SEED,
):
    """Rank, class and top-k stability of each prospect under redrawn criterion weights.

    ``member_scores`` holds, per prospect, its member cells' nominal points per criterion
    (cells x criteria). A prospect's score under a weighting is its best cell's weighted sum,
    exactly as the nominal score is its best cell's sum, so the geometry stays as delineated.
    """

    import pandas as pd

    count = len(criteria)
    if len(member_scores) != len(ids) or len(ids) != len(areas):
        raise ValueError("one member-score matrix, id and area is needed per prospect")
    if not len(ids):
        return pd.DataFrame(), {"prospects": 0}
    areas_array = np.asarray(areas, dtype=float)
    factors = weight_factors(count, draws=draws, spread=spread, seed=seed)

    def peaks_for(weightings: np.ndarray) -> np.ndarray:
        return np.column_stack([(weightings @ cells.T).max(axis=1) for cells in member_scores])

    nominal = peaks_for(np.ones((1, count)))[0]
    nominal_rank = _ranks(nominal[None, :], areas_array)[0]
    drawn = peaks_for(factors)
    drawn_rank = _ranks(drawn, areas_array)
    ablations = np.ones((count, count)) - np.eye(count)
    ablated_rank = _ranks(peaks_for(ablations), areas_array)

    rows = []
    for index, prospect_id in enumerate(ids):
        nominal_class = classify(float(nominal[index]))
        moved = np.abs(ablated_rank[:, index] - nominal_rank[index])
        sensitive = int(np.argmax(moved))
        rows.append(
            {
                "candidate_id": prospect_id,
                "nominal_rank": int(nominal_rank[index]),
                "nominal_class": nominal_class,
                "rank_p05": int(np.percentile(drawn_rank[:, index], 5, method="lower")),
                "rank_median": float(np.median(drawn_rank[:, index])),
                "rank_p95": int(np.percentile(drawn_rank[:, index], 95, method="higher")),
                "class_retained_fraction": round(
                    float(np.mean([classify(float(v)) == nominal_class for v in drawn[:, index]])),
                    3,
                ),
                "top_k_fraction": round(float(np.mean(drawn_rank[:, index] <= top_k)), 3),
                "rank_most_sensitive_to": str(criteria[sensitive]) if moved[sensitive] > 0 else "",
                "rank_without_that_criterion": int(ablated_rank[sensitive, index]),
            }
        )
    table = pd.DataFrame(rows)
    stacked = np.vstack([cells for cells in member_scores if len(cells)])
    present = stacked > 0
    pairs = []
    for left in range(count):
        for right in range(left + 1, count):
            a, b = present[:, left], present[:, right]
            if a.all() or b.all() or not a.any() or not b.any():
                continue
            overlap = float(np.sum(a & b) / np.sum(a | b))
            if overlap >= CO_DEPENDENCE:
                pairs.append(
                    {"criteria": [criteria[left], criteria[right]], "overlap": round(overlap, 3)}
                )
    summary = {
        "prospects": len(ids),
        "draws": draws,
        "spread": spread,
        "seed": seed,
        "top_k": top_k,
        "class_retained_in_90pct_of_draws": int((table["class_retained_fraction"] >= 0.9).sum()),
        "co_dependent_criteria": pairs,
        "co_dependence_basis": (
            f"both present in at least {CO_DEPENDENCE:.0%} of the member cells where either is; "
            "neither criterion is constant"
        ),
        "basis": BASIS.format(spread=spread, draws=draws),
        "not_assessed": [
            "held-out or spatially blocked validation (no independent outcome labels)",
            "grid-size and class-threshold sensitivity",
            "a null-terrain baseline",
        ],
    }
    return table, summary


def write_prospect_rank_stability(
    prospects: Sequence[Mapping],
    member_scores: Sequence[np.ndarray],
    criteria: Sequence[str],
    *,
    classify: Callable[[float], str],
    destination: Path,
) -> tuple[Path, Path]:
    """Write the stability table as CSV beside a JSON of its basis; returns both paths."""

    table, summary = prospect_rank_stability(
        member_scores,
        [key.removeprefix("score_") for key in criteria],
        ids=[str(row["candidate_id"]) for row in prospects],
        areas=[float(row["area_ha"]) for row in prospects],
        classify=classify,
    )
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(destination, index=False)
    basis = destination.with_suffix(".json")
    basis.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return destination, basis


def deposit_model_stability(
    evidence,
    *,
    observed_elements: Sequence[str] = (),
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
        scored = score_deposit_models(
            redrawn, observed_elements=observed_elements, affinities=affinities
        )
        totals = {model: deposit_model_total(rows) for model, rows in scored.items()}
        best = max(totals.values())
        # A draw where nothing scores has no leader, and a tie is shared rather than awarded.
        leaders = [model for model, total in totals.items() if total == best and best > 0]
        for model in leaders:
            wins[model] += 1 / len(leaders)
    return {model: round(count / draws, 3) for model, count in wins.items()}
