"""Deposit-model scoring and attributed historical scientific review records."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal, NamedTuple, Protocol

from pydantic import Field, model_validator

from mining_pipeline.core.datasets.evidence import (
    EvidenceManifestBinding,
    EvidenceRole,
    ResolvedEvidence,
    evidence_bindings,
)
from mining_pipeline.core.datasets.run_artifacts import sha256_file
from mining_pipeline.core.datasets.run_records import SourcePhaseBinding, validate_run_id
from mining_pipeline.core.datasets.sealed_records import (
    NonEmpty,
    SealedRecord,
    Sha256,
    StrictRecord,
    load_record,
    write_record,
)

DEPOSIT_MODEL_ASSESSMENT_FORMAT_VERSION = "1.1.0"
DEPOSIT_MODEL_CRITIQUE_FORMAT_VERSION = "1.0.0"
DEPOSIT_MODEL_REVIEW_FORMAT_VERSION = "1.0.0"
PHASE03_HANDOFF_FORMAT_VERSION = "1.0.0"
PHASE03_HANDOFF_RESOLVER = "buduunkhad.phase03.scientific-handoff-resolver-v1"
PHASE03_REQUIRED_EVIDENCE_ROLES = frozenset(
    {
        EvidenceRole.GEOLOGY,
        EvidenceRole.STRUCTURE,
        EvidenceRole.OCCURRENCE,
        EvidenceRole.ALTERATION_SUPPORT,
    }
)

#: The candidate deposit models the methodology carries, each with the confidence vocabulary the
#: source documents use for it. This is domain data rather than phase logic: Phase 03 proposes
#: against these models and Phase 04 ranks against them, so neither phase can own the list.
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

# Pathfinder elements that discriminate between models. Applied only to the geochemistry criterion
# and only to elements actually measured in the assembled anomaly attributes.
DEPOSIT_MODEL_ELEMENT_AFFINITY: dict[str, frozenset[str]] = {
    "Au-Cu hydrothermal vein": frozenset({"au", "ag", "cu", "as", "sb", "te"}),
    "Intrusion-related Cu-Au-Mo": frozenset({"cu", "mo", "au", "w", "bi", "re"}),
    "Skarn / contact metasomatic": frozenset({"w", "sn", "cu", "zn", "fe", "bi", "mo"}),
    "Polymetallic vein": frozenset({"pb", "zn", "ag", "ba", "cu", "sb", "mn"}),
    "VMS possibility": frozenset({"cu", "zn", "pb", "ni", "co", "ba", "pyrite"}),
    "Heavy mineral / placer": frozenset({"au", "sn", "ti", "zr", "cr", "pt", "w"}),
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
    observed_elements: Sequence[str] = (),
    affinities: Mapping[str, Mapping[str, float]] = DEPOSIT_MODEL_CRITERION_AFFINITY,
) -> dict[str, tuple[DepositModelCriterionScore, ...]]:
    """Score every candidate model against the rubric using only assembled evidence.

    Deterministic and reproducible: the same evidence always yields the same matrix. A criterion
    with no evidence is reported as missing at zero rather than estimated, so an unscored model is
    visibly unscored instead of quietly averaged. ``affinities`` exists so the rubric's own
    expert shares can be perturbed to measure how much the outcome depends on them.
    """

    measured = {value.strip().casefold() for value in observed_elements if value.strip()}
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
            weight = share
            note = ""
            if item.criterion_id == "historical-geochemistry" and measured:
                pathfinders = DEPOSIT_MODEL_ELEMENT_AFFINITY.get(model, frozenset())
                matched = sorted(measured & pathfinders)
                weight = share * (len(matched) / len(measured))
                note = (
                    f" Pathfinders matching {model}: {', '.join(matched)} of "
                    f"{len(measured)} measured."
                    if matched
                    else f" No measured element is a {model} pathfinder."
                )
            points = round(item.max_points * weight, 1)
            rows.append(
                DepositModelCriterionScore(
                    criterion_id=item.criterion_id,
                    criterion=item.criterion,
                    max_points=item.max_points,
                    proposed_points=points,
                    evidence_ids=tuple(sorted(set(item.evidence_ids))) if points > 0 else (),
                    rationale=(
                        f"{item.detail}; {item.criterion} carries {share:.0%} of its weight for "
                        f"{model}.{note}"
                    ),
                    missing=False,
                )
            )
        scored[model] = tuple(rows)
    return scored


def deposit_model_total(scores: Sequence[DepositModelCriterionScore]) -> float:
    return round(sum(item.proposed_points for item in scores), 1)


class Phase03ScienceError(RuntimeError):
    """A Phase 03 scientific record or one of its authorities cannot be trusted."""


class EvidenceResolver(Protocol):
    """Minimum authority-resolver interface needed to create a 03A assessment."""

    def resolve_selected(
        self,
        manifest_ids: tuple[str, ...] | list[str],
    ) -> tuple[ResolvedEvidence, ...]: ...


class EvidenceRelationship(StrEnum):
    SUPPORTING = "supporting"
    CONTRADICTING = "contradicting"


class DepositModelEvidenceGroup(StrictRecord):
    """Correlated evidence is grouped so one derivative family is counted once."""

    group_id: NonEmpty
    relationship: EvidenceRelationship
    evidence_ids: tuple[NonEmpty, ...] = Field(min_length=1)
    source_scale: NonEmpty
    source_date: NonEmpty
    correlation_basis: NonEmpty
    counted_once: Literal[True] = True
    confidence_basis: NonEmpty
    limitations: tuple[NonEmpty, ...] = ()

    @model_validator(mode="after")
    def _ordered_group(self) -> DepositModelEvidenceGroup:
        if tuple(sorted(set(self.evidence_ids))) != self.evidence_ids:
            raise ValueError("deposit-model evidence IDs must be unique and ordered")
        if tuple(sorted(set(self.limitations))) != self.limitations:
            raise ValueError("deposit-model group limitations must be unique and ordered")
        return self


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


class _DepositModelAssessmentIdentity(StrictRecord):
    format_version: Literal["1.0.0", "1.1.0"] = DEPOSIT_MODEL_ASSESSMENT_FORMAT_VERSION
    phase03_run_id: NonEmpty
    candidate_model: NonEmpty
    evidence_manifest_bindings: tuple[EvidenceManifestBinding, ...] = Field(min_length=1)
    evidence_groups: tuple[DepositModelEvidenceGroup, ...] = Field(min_length=1)
    selected_evidence_ids: tuple[NonEmpty, ...] = Field(min_length=1)
    missing_evidence: tuple[NonEmpty, ...]
    confidence_basis: NonEmpty
    limitations: tuple[NonEmpty, ...] = Field(min_length=1)
    recommended_validation: tuple[NonEmpty, ...] = Field(min_length=1)
    criterion_scores: tuple[DepositModelCriterionScore, ...] = ()
    draft_score: float | None = Field(default=None, ge=0, le=100)
    component: Literal["buduunkhad.phase03.deposit-model-assessment-v1"] = (
        "buduunkhad.phase03.deposit-model-assessment-v1"
    )

    @model_validator(mode="after")
    def _coherent_assessment(self) -> _DepositModelAssessmentIdentity:
        validate_run_id(self.phase03_run_id)
        manifest_ids = tuple(item.manifest_id for item in self.evidence_manifest_bindings)
        if tuple(sorted(set(manifest_ids))) != manifest_ids:
            raise ValueError("deposit-model evidence bindings must be unique and ordered")
        group_ids = tuple(item.group_id for item in self.evidence_groups)
        if tuple(sorted(set(group_ids))) != group_ids:
            raise ValueError("deposit-model evidence groups must be unique and ordered")
        grouped = tuple(
            sorted(
                evidence_id for group in self.evidence_groups for evidence_id in group.evidence_ids
            )
        )
        if (
            tuple(sorted(set(self.selected_evidence_ids))) != self.selected_evidence_ids
            or grouped != self.selected_evidence_ids
        ):
            raise ValueError(
                "deposit-model selected evidence must exactly match unique grouped evidence"
            )
        if not any(
            item.relationship is EvidenceRelationship.SUPPORTING for item in self.evidence_groups
        ):
            raise ValueError("deposit-model assessment requires supporting evidence")
        if self.format_version == "1.0.0":
            if self.criterion_scores:
                raise ValueError("legacy deposit-model assessments cannot contain criterion scores")
        else:
            expected = tuple(item[0] for item in DEPOSIT_MODEL_SCORING_CRITERIA)
            actual = tuple(item.criterion_id for item in self.criterion_scores)
            if actual != expected:
                raise ValueError(
                    "deposit-model assessment requires the exact eight-criterion rubric"
                )
            for score, (criterion_id, criterion, maximum) in zip(
                self.criterion_scores,
                DEPOSIT_MODEL_SCORING_CRITERIA,
                strict=True,
            ):
                if (
                    score.criterion_id != criterion_id
                    or score.criterion != criterion
                    or score.max_points != maximum
                ):
                    raise ValueError("deposit-model criterion identity or maximum is incorrect")
                if not set(score.evidence_ids) <= set(self.selected_evidence_ids):
                    raise ValueError("criterion score cites evidence outside the assessment")
            total = sum(item.proposed_points for item in self.criterion_scores)
            if self.draft_score is None or not abs(total - self.draft_score) <= 1e-9:
                raise ValueError("deposit-model draft score must equal the criterion total")
        for values, description in (
            (self.missing_evidence, "missing evidence"),
            (self.limitations, "limitations"),
            (self.recommended_validation, "recommended validation"),
        ):
            if tuple(sorted(set(values))) != values:
                raise ValueError(f"deposit-model {description} must be unique and ordered")
        return self


class DepositModelAssessment(SealedRecord, _DepositModelAssessmentIdentity):
    """A structured proposal; it contains no geologist acceptance."""

    identity_model = _DepositModelAssessmentIdentity
    identity_field = "assessment_id"
    identity_error = "deposit-model assessment identity is invalid"

    assessment_id: Sha256


class CritiqueOrigin(StrEnum):
    HUMAN_INDEPENDENT = "human-independent"


class CritiqueConclusion(StrEnum):
    SUPPORTED = "supported"
    CHALLENGED = "challenged"


class _DepositModelCritiqueIdentity(StrictRecord):
    format_version: Literal["1.0.0"] = DEPOSIT_MODEL_CRITIQUE_FORMAT_VERSION
    assessment_id: Sha256
    assessment_file_sha256: Sha256
    phase03_run_id: NonEmpty
    critic: NonEmpty
    origin: CritiqueOrigin
    critic_authorization_id: NonEmpty | None = None
    critiqued_at: datetime
    conclusion: CritiqueConclusion
    findings: tuple[NonEmpty, ...] = Field(min_length=1)
    limitations: tuple[NonEmpty, ...] = ()

    @model_validator(mode="after")
    def _independent_critique(self) -> _DepositModelCritiqueIdentity:
        validate_run_id(self.phase03_run_id)
        if self.critiqued_at.tzinfo is None or self.critiqued_at.utcoffset() is None:
            raise ValueError("critique time must be timezone-aware")
        if self.critiqued_at.utcoffset() != UTC.utcoffset(None):
            raise ValueError("critique time must be recorded in UTC")
        if self.critic_authorization_id is None:
            raise ValueError("human critique requires an authorization identity")
        if tuple(sorted(set(self.findings))) != self.findings:
            raise ValueError("critique findings must be unique and ordered")
        if tuple(sorted(set(self.limitations))) != self.limitations:
            raise ValueError("critique limitations must be unique and ordered")
        return self


class DepositModelCritique(SealedRecord, _DepositModelCritiqueIdentity):
    identity_model = _DepositModelCritiqueIdentity
    identity_field = "critique_id"
    identity_error = "deposit-model critique identity is invalid"

    critique_id: Sha256


class ScientificReviewDecision(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class _DepositModelReviewIdentity(StrictRecord):
    format_version: Literal["1.0.0"] = DEPOSIT_MODEL_REVIEW_FORMAT_VERSION
    assessment_id: Sha256
    assessment_file_sha256: Sha256
    critique_id: Sha256
    critique_file_sha256: Sha256
    phase03_run_id: NonEmpty
    reviewer: NonEmpty
    reviewer_role: Literal["project-geologist"] = "project-geologist"
    reviewer_authorization_id: NonEmpty
    reviewed_at: datetime
    decision: ScientificReviewDecision
    accepted_model: NonEmpty | None
    accepted_confidence: NonEmpty | None
    rationale: NonEmpty
    limitations: tuple[NonEmpty, ...] = ()

    @model_validator(mode="after")
    def _truthful_review(self) -> _DepositModelReviewIdentity:
        validate_run_id(self.phase03_run_id)
        if self.reviewed_at.tzinfo is None or self.reviewed_at.utcoffset() is None:
            raise ValueError("deposit-model review time must be timezone-aware")
        if self.reviewed_at.utcoffset() != UTC.utcoffset(None):
            raise ValueError("deposit-model review time must be recorded in UTC")
        accepted = self.decision is ScientificReviewDecision.ACCEPTED
        if accepted != bool(self.accepted_model and self.accepted_confidence):
            raise ValueError("accepted model and confidence exist only for an accepted review")
        if tuple(sorted(set(self.limitations))) != self.limitations:
            raise ValueError("deposit-model review limitations must be unique and ordered")
        return self


class DepositModelReview(SealedRecord, _DepositModelReviewIdentity):
    identity_model = _DepositModelReviewIdentity
    identity_field = "review_id"
    identity_error = "deposit-model review identity is invalid"

    review_id: Sha256


class GeoreferenceAcceptanceBinding(StrictRecord):
    acceptance_id: Sha256
    acceptance_file_sha256: Sha256
    source_sha256: Sha256
    derivative_sha256: Sha256


class ScientificRecordBinding(StrictRecord):
    record_id: Sha256
    file_sha256: Sha256


class _Phase03ScientificHandoffIdentity(StrictRecord):
    format_version: Literal["1.0.0"] = PHASE03_HANDOFF_FORMAT_VERSION
    phase03_source: SourcePhaseBinding
    boundary_acceptance: ScientificRecordBinding
    georeference_acceptances: tuple[GeoreferenceAcceptanceBinding, ...] = Field(min_length=1)
    evidence_manifest_bindings: tuple[EvidenceManifestBinding, ...] = Field(min_length=1)
    accepted_evidence_ids: tuple[NonEmpty, ...] = Field(min_length=1)
    accepted_evidence_roles: tuple[EvidenceRole, ...] = Field(min_length=1)
    deposit_model_assessment: ScientificRecordBinding
    deposit_model_critique: ScientificRecordBinding
    deposit_model_review: ScientificRecordBinding
    unresolved_gaps: tuple[NonEmpty, ...]
    limitations: tuple[NonEmpty, ...] = Field(min_length=1)
    handed_off_by: NonEmpty
    handoff_authorization_id: NonEmpty
    handed_off_at: datetime
    decision: Literal["accepted-for-phase04-input"]
    readiness_ids_resolved: tuple[
        Literal["METH-READY-004"],
        Literal["METH-READY-005"],
        Literal["METH-READY-006"],
    ] = ("METH-READY-004", "METH-READY-005", "METH-READY-006")
    resolver_component: Literal["buduunkhad.phase03.scientific-handoff-resolver-v1"] = (
        PHASE03_HANDOFF_RESOLVER
    )

    @model_validator(mode="after")
    def _coherent_handoff(self) -> _Phase03ScientificHandoffIdentity:
        if self.phase03_source.phase_id != "03":
            raise ValueError("scientific handoff must bind a sealed Phase 03 source")
        georef_ids = tuple(item.acceptance_id for item in self.georeference_acceptances)
        if tuple(sorted(set(georef_ids))) != georef_ids:
            raise ValueError("georeference acceptances must be unique and ordered")
        manifest_ids = tuple(item.manifest_id for item in self.evidence_manifest_bindings)
        if tuple(sorted(set(manifest_ids))) != manifest_ids:
            raise ValueError("evidence manifest bindings must be unique and ordered")
        if tuple(sorted(set(self.accepted_evidence_ids))) != self.accepted_evidence_ids:
            raise ValueError("accepted evidence IDs must be unique and ordered")
        if tuple(sorted(set(self.accepted_evidence_roles), key=lambda item: item.value)) != (
            self.accepted_evidence_roles
        ):
            raise ValueError("accepted evidence roles must be unique and ordered")
        if not set(self.accepted_evidence_roles) >= PHASE03_REQUIRED_EVIDENCE_ROLES:
            raise ValueError("scientific handoff lacks one or more required evidence roles")
        if tuple(sorted(set(self.unresolved_gaps))) != self.unresolved_gaps:
            raise ValueError("handoff gaps must be unique and ordered")
        if tuple(sorted(set(self.limitations))) != self.limitations:
            raise ValueError("handoff limitations must be unique and ordered")
        if self.handed_off_at.tzinfo is None or self.handed_off_at.utcoffset() is None:
            raise ValueError("handoff time must be timezone-aware")
        if self.handed_off_at.utcoffset() != UTC.utcoffset(None):
            raise ValueError("handoff time must be recorded in UTC")
        return self


class Phase03ScientificHandoff(SealedRecord, _Phase03ScientificHandoffIdentity):
    identity_model = _Phase03ScientificHandoffIdentity
    identity_field = "handoff_id"
    identity_error = "Phase 03 scientific handoff identity is invalid"

    handoff_id: Sha256


def create_deposit_model_assessment(
    *,
    phase03_run_id: str,
    resolver: EvidenceResolver,
    evidence_manifest_ids: tuple[str, ...],
    candidate_model: str,
    evidence_groups: tuple[DepositModelEvidenceGroup, ...],
    missing_evidence: tuple[str, ...],
    confidence_basis: str,
    limitations: tuple[str, ...],
    recommended_validation: tuple[str, ...],
    criterion_scores: tuple[DepositModelCriterionScore, ...],
    draft_score: float | None = None,
) -> DepositModelAssessment:
    resolved = resolver.resolve_selected(evidence_manifest_ids)
    selected_ids = tuple(
        sorted(evidence_id for group in evidence_groups for evidence_id in group.evidence_ids)
    )
    by_id = {item.record.evidence_id: item for item in resolved}
    if len(by_id) != len(resolved) or not set(selected_ids) <= set(by_id):
        raise Phase03ScienceError("deposit-model evidence does not resolve exactly")
    for evidence_id in selected_ids:
        item = by_id[evidence_id]
        item.verify_current_artifact()
        if "03" not in item.record.eligible_phases:
            raise Phase03ScienceError(
                f"deposit-model evidence is not eligible for Phase 03: {evidence_id}"
            )
    effective_score = (
        sum(item.proposed_points for item in criterion_scores)
        if draft_score is None
        else draft_score
    )
    return DepositModelAssessment.create(
        phase03_run_id=phase03_run_id,
        candidate_model=candidate_model,
        evidence_manifest_bindings=evidence_bindings(resolved),
        evidence_groups=tuple(sorted(evidence_groups, key=lambda item: item.group_id)),
        selected_evidence_ids=selected_ids,
        missing_evidence=tuple(sorted(set(missing_evidence))),
        confidence_basis=confidence_basis,
        limitations=tuple(sorted(set(limitations))),
        recommended_validation=tuple(sorted(set(recommended_validation))),
        criterion_scores=criterion_scores,
        draft_score=effective_score,
    )


def write_phase03_science_record(
    record: (
        DepositModelAssessment
        | DepositModelCritique
        | DepositModelReview
        | Phase03ScientificHandoff
    ),
    path: Path,
) -> Path:
    return write_record(
        record,
        path,
        immutable=Phase03ScienceError("Phase 03 science record already exists and differs"),
    )


def load_deposit_model_assessment(path: Path) -> DepositModelAssessment:
    return _load(path, DepositModelAssessment, "deposit-model assessment")


def load_deposit_model_critique(path: Path) -> DepositModelCritique:
    return _load(path, DepositModelCritique, "deposit-model critique")


def load_deposit_model_review(path: Path) -> DepositModelReview:
    return _load(path, DepositModelReview, "deposit-model review")


def load_phase03_scientific_handoff(path: Path) -> Phase03ScientificHandoff:
    return _load(path, Phase03ScientificHandoff, "Phase 03 scientific handoff")


def load_supporting_record(
    path: Path,
    *,
    kind: Literal["assessment", "critique", "review", "handoff"],
) -> ScientificRecordBinding:
    """Bind an explicitly typed historical record without issuing a new approval."""

    loaders = {
        "assessment": (load_deposit_model_assessment, "assessment_id"),
        "critique": (load_deposit_model_critique, "critique_id"),
        "review": (load_deposit_model_review, "review_id"),
        "handoff": (load_phase03_scientific_handoff, "handoff_id"),
    }
    loader, identity_field = loaders[kind]
    record = loader(path)
    return ScientificRecordBinding(
        record_id=getattr(record, identity_field),
        file_sha256=sha256_file(path),
    )


def _load[Record: StrictRecord](path: Path, model: type[Record], description: str) -> Record:
    return load_record(path, model, error=Phase03ScienceError, message=f"{description} is invalid")
