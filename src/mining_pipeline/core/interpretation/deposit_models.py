"""Deposit-model scoring against the 03A rubric from the evidence a run assembled."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import NamedTuple

from pydantic import Field, model_validator

from mining_pipeline.core.datasets.sealed_records import NonEmpty, StrictRecord

#: The candidate deposit models the methodology carries, each with the confidence vocabulary the
#: source documents use for it. This is domain data rather than phase logic.
DEPOSIT_MODELS: list[tuple[str, str]] = [
    ("Au-Cu hydrothermal vein", "High / Moderate / Low"),
    ("Intrusion-related Cu-Au-Mo", "Moderate"),
    ("Skarn / contact metasomatic", "Moderate / Low"),
    ("Polymetallic vein", "Moderate / Low"),
    ("VMS possibility", "Conceptual"),
    ("Heavy mineral / placer", "Contextual"),
]

DEPOSIT_MODEL_SCORING_CRITERIA: tuple[tuple[str, str, int], ...] = (
    ("favorable-geology", "Favorable geology / host lithology", 20),
    ("structure-contact", "Intrusive / contact / structure control", 15),
    ("known-occurrence", "Known mineral occurrence", 15),
    (
        "historical-geochemistry",
        "Historical geochemistry / shlich / stream sediment",
        15,
    ),
    ("metallogenic-context", "Metallogenic context", 10),
    ("remote-sensing-alteration", "ASTER/Sentinel alteration support", 10),
    ("field-pxrf", "Field mapping / pXRF support", 10),
    ("access-workability", "Access / workability", 5),
)

# How diagnostic each rubric criterion is for each candidate model, as a share of that criterion's
# maximum. A structurally controlled vein earns the full structure weight; a placer earns little
# from it. These shares express which evidence class discriminates which model — they are not
# probabilities, and they never create evidence: a criterion with nothing assembled scores zero
# for every model regardless of its share.
DEPOSIT_MODEL_CRITERION_AFFINITY: dict[str, dict[str, float]] = {
    "Au-Cu hydrothermal vein": {
        "favorable-geology": 0.8,
        "structure-contact": 1.0,
        "known-occurrence": 1.0,
        "historical-geochemistry": 1.0,
        "metallogenic-context": 0.8,
        "remote-sensing-alteration": 0.8,
        "field-pxrf": 1.0,
        "access-workability": 1.0,
    },
    "Intrusion-related Cu-Au-Mo": {
        "favorable-geology": 1.0,
        "structure-contact": 0.9,
        "known-occurrence": 0.9,
        "historical-geochemistry": 1.0,
        "metallogenic-context": 0.9,
        "remote-sensing-alteration": 1.0,
        "field-pxrf": 1.0,
        "access-workability": 1.0,
    },
    "Skarn / contact metasomatic": {
        "favorable-geology": 1.0,
        "structure-contact": 1.0,
        "known-occurrence": 0.8,
        "historical-geochemistry": 0.8,
        "metallogenic-context": 0.7,
        "remote-sensing-alteration": 0.7,
        "field-pxrf": 1.0,
        "access-workability": 1.0,
    },
    "Polymetallic vein": {
        "favorable-geology": 0.7,
        "structure-contact": 1.0,
        "known-occurrence": 0.9,
        "historical-geochemistry": 1.0,
        "metallogenic-context": 0.7,
        "remote-sensing-alteration": 0.5,
        "field-pxrf": 1.0,
        "access-workability": 1.0,
    },
    "VMS possibility": {
        "favorable-geology": 0.9,
        "structure-contact": 0.5,
        "known-occurrence": 0.6,
        "historical-geochemistry": 0.8,
        "metallogenic-context": 0.6,
        "remote-sensing-alteration": 0.5,
        "field-pxrf": 1.0,
        "access-workability": 1.0,
    },
    "Heavy mineral / placer": {
        "favorable-geology": 0.4,
        "structure-contact": 0.2,
        "known-occurrence": 0.5,
        "historical-geochemistry": 1.0,
        "metallogenic-context": 0.4,
        "remote-sensing-alteration": 0.3,
        "field-pxrf": 0.8,
        "access-workability": 1.0,
    },
}


class CriterionEvidence(NamedTuple):
    """What one 03A criterion actually has behind it after a run."""

    criterion_id: str
    criterion: str
    max_points: int
    evidence_ids: tuple[str, ...]
    feature_count: int
    detail: str

    @property
    def present(self) -> bool:
        return bool(self.evidence_ids) and self.feature_count > 0


def score_deposit_models(
    evidence: Sequence[CriterionEvidence],
    *,
    affinities: Mapping[str, Mapping[str, float]] = DEPOSIT_MODEL_CRITERION_AFFINITY,
) -> dict[str, tuple[DepositModelCriterionScore, ...]]:
    """Score every candidate model against the rubric using only assembled evidence.

    Deterministic and reproducible: the same evidence always yields the same matrix. A criterion
    with no evidence is reported as missing at zero rather than estimated, so an unscored model is
    visibly unscored instead of quietly averaged. ``affinities`` exists so the rubric's own
    expert shares can be perturbed to measure how much the outcome depends on them.
    """

    scored: dict[str, tuple[DepositModelCriterionScore, ...]] = {}
    for model, affinity in affinities.items():
        rows: list[DepositModelCriterionScore] = []
        for item in evidence:
            share = affinity.get(item.criterion_id, 0.0)
            if not item.present or share <= 0:
                rows.append(
                    DepositModelCriterionScore(
                        criterion_id=item.criterion_id,
                        criterion=item.criterion,
                        max_points=item.max_points,
                        proposed_points=0,
                        rationale=(
                            f"No evidence assembled for this criterion ({item.detail})."
                            if not item.present
                            else f"{item.criterion} is not diagnostic for {model}."
                        ),
                        missing=not item.present,
                    )
                )
                continue
            points = round(item.max_points * share, 1)
            rows.append(
                DepositModelCriterionScore(
                    criterion_id=item.criterion_id,
                    criterion=item.criterion,
                    max_points=item.max_points,
                    proposed_points=points,
                    evidence_ids=tuple(sorted(set(item.evidence_ids))) if points > 0 else (),
                    rationale=(
                        f"{item.detail}; {item.criterion} carries {share:.0%} of its weight for "
                        f"{model}."
                    ),
                    missing=False,
                )
            )
        scored[model] = tuple(rows)
    return scored


def deposit_model_total(scores: Sequence[DepositModelCriterionScore]) -> float:
    return round(sum(item.proposed_points for item in scores), 1)


class DepositModelCriterionScore(StrictRecord):
    """One explicit row of the adopted 100-point 03A rubric."""

    criterion_id: NonEmpty
    criterion: NonEmpty
    max_points: int = Field(gt=0)
    proposed_points: float = Field(ge=0)
    evidence_ids: tuple[NonEmpty, ...] = ()
    rationale: NonEmpty
    missing: bool

    @model_validator(mode="after")
    def _truthful_score(self) -> DepositModelCriterionScore:
        if self.proposed_points > self.max_points:
            raise ValueError("deposit-model criterion score exceeds its maximum")
        if tuple(sorted(set(self.evidence_ids))) != self.evidence_ids:
            raise ValueError("criterion evidence IDs must be unique and ordered")
        if self.missing and (self.proposed_points != 0 or self.evidence_ids):
            raise ValueError("missing deposit-model criteria must score zero with no evidence")
        if self.proposed_points > 0 and not self.evidence_ids:
            raise ValueError("positive deposit-model criterion scores require exact evidence IDs")
        return self
