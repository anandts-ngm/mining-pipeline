from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.evidence import (
    EvidenceExecutionMode,
    EvidenceLifecycleState,
    EvidenceOrigin,
    EvidenceRecord,
    EvidenceRole,
    EvidenceSourceKind,
    ResolvedEvidence,
)
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.interpretation.deposit_models import (
    DEPOSIT_MODEL_SCORING_CRITERIA,
    CritiqueConclusion,
    CritiqueOrigin,
    DepositModelAssessment,
    DepositModelCriterionScore,
    DepositModelCritique,
    DepositModelEvidenceGroup,
    DepositModelReview,
    EvidenceRelationship,
    Phase03ScienceError,
    ScientificReviewDecision,
    create_deposit_model_assessment,
    load_deposit_model_assessment,
    load_supporting_record,
    write_phase03_science_record,
)


class _Resolver:
    def __init__(self, resolved: tuple[ResolvedEvidence, ...]) -> None:
        self.resolved = resolved

    def resolve_selected(
        self,
        manifest_ids: tuple[str, ...] | list[str],
    ) -> tuple[ResolvedEvidence, ...]:
        assert manifest_ids == ("a" * 64,)
        return self.resolved


def _resolved_evidence(tmp_path: Path) -> tuple[ResolvedEvidence, ...]:
    definitions = (
        (
            "EV-GEOLOGY",
            "geology_units_50k_polygon",
            "geology_units_50k_polygon",
            EvidenceRole.GEOLOGY,
        ),
        (
            "EV-STRUCTURE",
            "faults_structures_line",
            "faults_structures_line",
            EvidenceRole.STRUCTURE,
        ),
        (
            "EV-OCCURRENCE",
            "mineral_occurrences_point",
            "mineral_occurrences_point",
            EvidenceRole.OCCURRENCE,
        ),
        (
            "EV-ALTERATION",
            "alteration_zones_polygon",
            None,
            EvidenceRole.ALTERATION_SUPPORT,
        ),
    )
    resolved = []
    for evidence_id, layer, target, role in definitions:
        artifact = tmp_path / f"{evidence_id}.gpkg"
        artifact.write_bytes(evidence_id.encode("ascii"))
        record = EvidenceRecord(
            evidence_id=evidence_id,
            source_kind=EvidenceSourceKind.PIPELINE_RUN,
            source_run_id="phase03-run",
            source_authority_path="run_manifest.json",
            source_authority_sha256="b" * 64,
            artifact_path=f"phases/03/{evidence_id}.gpkg",
            artifact_sha256=sha256_file(artifact),
            artifact_size_bytes=artifact.stat().st_size,
            layer_name=layer,
            target_layer_name=target,
            evidence_role=role,
            origin=EvidenceOrigin.DETERMINISTIC_PIPELINE,
            lifecycle_state=EvidenceLifecycleState.SEALED_SUPPORT_EVIDENCE,
            eligible_phases=("03",),
            eligible_modes=(EvidenceExecutionMode.SUPPORT_EVIDENCE,),
            authoritative_for_phase04=False,
            limitations=("Support evidence pending scientific handoff.",),
        )
        resolved.append(
            ResolvedEvidence(
                manifest_id="a" * 64,
                manifest_sha256="c" * 64,
                catalog_entry_id="d" * 64,
                record=record,
                artifact=artifact,
            )
        )
    return tuple(sorted(resolved, key=lambda item: item.record.evidence_id))


def _groups(resolved: tuple[ResolvedEvidence, ...]) -> tuple[DepositModelEvidenceGroup, ...]:
    return tuple(
        DepositModelEvidenceGroup(
            group_id=f"group-{item.record.evidence_role.value}",
            relationship=EvidenceRelationship.SUPPORTING,
            evidence_ids=(item.record.evidence_id,),
            source_scale="source-specific",
            source_date="recorded-in-source",
            correlation_basis=f"One {item.record.evidence_role.value} evidence family.",
            confidence_basis="Human-reviewed accepted evidence.",
        )
        for item in sorted(resolved, key=lambda item: item.record.evidence_role.value)
    )


def _criterion_scores(
    resolved: tuple[ResolvedEvidence, ...],
) -> tuple[DepositModelCriterionScore, ...]:
    evidence_by_role = {item.record.evidence_role: item.record.evidence_id for item in resolved}
    assignments = {
        "favorable-geology": (EvidenceRole.GEOLOGY, 15.0),
        "structure-contact": (EvidenceRole.STRUCTURE, 10.0),
        "known-occurrence": (EvidenceRole.OCCURRENCE, 12.0),
        "remote-sensing-alteration": (EvidenceRole.ALTERATION_SUPPORT, 8.0),
    }
    scores = []
    for criterion_id, criterion, maximum in DEPOSIT_MODEL_SCORING_CRITERIA:
        assignment = assignments.get(criterion_id)
        evidence_id = evidence_by_role.get(assignment[0]) if assignment else None
        points = assignment[1] if assignment and evidence_id else 0.0
        scores.append(
            DepositModelCriterionScore(
                criterion_id=criterion_id,
                criterion=criterion,
                max_points=maximum,
                proposed_points=points,
                evidence_ids=(evidence_id,) if evidence_id else (),
                rationale=(
                    "Exact accepted evidence supports a preliminary partial score."
                    if evidence_id
                    else "No accepted evidence was selected for this criterion."
                ),
                missing=evidence_id is None,
            )
        )
    return tuple(scores)


def _model_chain(tmp_path: Path, resolved: tuple[ResolvedEvidence, ...]):
    assessment = create_deposit_model_assessment(
        phase03_run_id="phase03-run",
        resolver=_Resolver(resolved),
        evidence_manifest_ids=("a" * 64,),
        candidate_model="Porphyry Cu-Au",
        evidence_groups=_groups(resolved),
        missing_evidence=("Field confirmation",),
        confidence_basis="Multiple independent accepted evidence roles.",
        limitations=("Desktop interpretation is not proof of mineralization.",),
        recommended_validation=("Qualified field validation",),
        criterion_scores=_criterion_scores(resolved),
    )
    assessment_path = tmp_path / "assessment.json"
    write_phase03_science_record(assessment, assessment_path)
    critique = DepositModelCritique.create(
        assessment_id=assessment.assessment_id,
        assessment_file_sha256=sha256_file(assessment_path),
        phase03_run_id=assessment.phase03_run_id,
        critic="Independent Critic",
        origin=CritiqueOrigin.HUMAN_INDEPENDENT,
        critic_authorization_id="independent-critic-authorization",
        critiqued_at=datetime(2026, 7, 27, 6, 0, tzinfo=UTC),
        conclusion=CritiqueConclusion.CHALLENGED,
        findings=("Field confirmation remains missing.",),
    )
    critique_path = tmp_path / "critique.json"
    write_phase03_science_record(critique, critique_path)
    review = DepositModelReview.create(
        assessment_id=assessment.assessment_id,
        assessment_file_sha256=sha256_file(assessment_path),
        critique_id=critique.critique_id,
        critique_file_sha256=sha256_file(critique_path),
        phase03_run_id=assessment.phase03_run_id,
        reviewer="Project Geologist",
        reviewer_authorization_id="geologist-authorization",
        reviewed_at=datetime(2026, 7, 27, 7, 0, tzinfo=UTC),
        decision=ScientificReviewDecision.ACCEPTED,
        accepted_model="Porphyry Cu-Au",
        accepted_confidence="preliminary-moderate",
        rationale="Accepted as a desktop exploration model with explicit limitations.",
    )
    review_path = tmp_path / "review.json"
    write_phase03_science_record(review, review_path)
    return assessment_path, critique_path, review_path


def test_model_chain_separates_proposal_critique_and_geologist_decision(tmp_path: Path) -> None:
    resolved = _resolved_evidence(tmp_path)
    assessment_path, critique_path, review_path = _model_chain(tmp_path, resolved)

    assert assessment_path.is_file()
    assert critique_path.is_file()
    assert review_path.is_file()
    assessment = load_deposit_model_assessment(assessment_path)
    assert assessment.format_version == "1.1.0"
    assert len(assessment.criterion_scores) == 8
    assert assessment.draft_score == 45
    review_binding = load_supporting_record(review_path, kind="review")
    assert review_binding.file_sha256 == sha256_file(review_path)
    assert len(review_binding.record_id) == 64
    with pytest.raises(Phase03ScienceError, match="invalid"):
        load_supporting_record(review_path, kind="assessment")


def test_legacy_deposit_model_assessment_remains_readable(tmp_path: Path) -> None:
    resolved = _resolved_evidence(tmp_path)
    assessment_path, _critique_path, _review_path = _model_chain(tmp_path, resolved)
    current = load_deposit_model_assessment(assessment_path)
    values = current.model_dump(
        mode="python",
        exclude={"assessment_id", "criterion_scores"},
    )
    values["format_version"] = "1.0.0"
    legacy = DepositModelAssessment.create(**values)
    legacy_path = tmp_path / "legacy-assessment.json"
    write_phase03_science_record(legacy, legacy_path)

    loaded = load_deposit_model_assessment(legacy_path)
    assert loaded.format_version == "1.0.0"
    assert loaded.criterion_scores == ()


def test_model_assessment_rejects_double_counted_evidence(tmp_path: Path) -> None:
    resolved = _resolved_evidence(tmp_path)
    duplicate = resolved[0].record.evidence_id
    groups = (
        DepositModelEvidenceGroup(
            group_id="group-a",
            relationship=EvidenceRelationship.SUPPORTING,
            evidence_ids=(duplicate,),
            source_scale="1:50,000",
            source_date="unknown",
            correlation_basis="same derivative family",
            confidence_basis="reviewed",
        ),
        DepositModelEvidenceGroup(
            group_id="group-b",
            relationship=EvidenceRelationship.SUPPORTING,
            evidence_ids=(duplicate,),
            source_scale="1:50,000",
            source_date="unknown",
            correlation_basis="same derivative family",
            confidence_basis="reviewed",
        ),
    )

    with pytest.raises(ValueError, match="selected evidence"):
        create_deposit_model_assessment(
            phase03_run_id="phase03-run",
            resolver=_Resolver(resolved),
            evidence_manifest_ids=("a" * 64,),
            candidate_model="Porphyry Cu-Au",
            evidence_groups=groups,
            missing_evidence=(),
            confidence_basis="reviewed",
            limitations=("support evidence only",),
            recommended_validation=("field validation",),
            criterion_scores=_criterion_scores(resolved),
        )


def test_model_assessment_requires_exact_eight_criterion_rubric(tmp_path: Path) -> None:
    resolved = _resolved_evidence(tmp_path)
    with pytest.raises(ValueError, match="exact eight-criterion rubric"):
        create_deposit_model_assessment(
            phase03_run_id="phase03-run",
            resolver=_Resolver(resolved),
            evidence_manifest_ids=("a" * 64,),
            candidate_model="Porphyry Cu-Au",
            evidence_groups=_groups(resolved),
            missing_evidence=("Field confirmation",),
            confidence_basis="reviewed",
            limitations=("support evidence only",),
            recommended_validation=("field validation",),
            criterion_scores=_criterion_scores(resolved)[:-1],
        )
