from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Point, box

from mining_pipeline.core.datasets.evidence import (
    EvidenceExecutionMode,
    EvidenceLifecycleState,
    EvidenceManifestBinding,
    EvidenceOrigin,
    EvidenceRecord,
    EvidenceRole,
    EvidenceSourceKind,
    ResolvedEvidence,
)
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.run_records import SourcePhaseBinding
from mining_pipeline.core.datasets.sealed_records import write_record
from mining_pipeline.core.interpretation.deposit_models import (
    GeoreferenceAcceptanceBinding,
    Phase03ScientificHandoff,
    ScientificRecordBinding,
)
from mining_pipeline.core.interpretation.prospect_scoring import (
    CriterionScore,
    Phase04AuthoritativeError,
    Phase04Scorecard,
    ProspectScore,
    measure_and_rank_prospects,
)

TARGET_EPSG = 32647


def _evidence(tmp_path: Path) -> tuple[ResolvedEvidence, ...]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    definitions = (
        (
            "EV-GEOLOGY",
            "geology_units_50k_polygon",
            "geology_units_50k_polygon",
            EvidenceRole.GEOLOGY,
            [box(0, 0, 100, 100)],
        ),
        (
            "EV-STRUCTURE",
            "faults_structures_line",
            "faults_structures_line",
            EvidenceRole.STRUCTURE,
            [LineString([(0, 50), (200, 50)])],
        ),
        (
            "EV-OCCURRENCE",
            "mineral_occurrences_point",
            "mineral_occurrences_point",
            EvidenceRole.OCCURRENCE,
            [Point(25, 25)],
        ),
        (
            "EV-ALTERATION",
            "alteration_zones_polygon",
            None,
            EvidenceRole.ALTERATION_SUPPORT,
            [box(10, 10, 90, 90)],
        ),
    )
    result = []
    for evidence_id, layer, target, role, geometry in definitions:
        artifact = tmp_path / f"{evidence_id}.gpkg"
        geo_frame = cast(Any, gpd.GeoDataFrame)
        geo_frame(
            {"source_id": [evidence_id]},
            geometry=geometry,
            crs=f"EPSG:{TARGET_EPSG}",
        ).to_file(artifact, layer=layer, driver="GPKG")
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
            limitations=("Accepted Phase 03 evidence.",),
        )
        result.append(
            ResolvedEvidence(
                manifest_id="a" * 64,
                manifest_sha256="c" * 64,
                catalog_entry_id="d" * 64,
                record=record,
                artifact=artifact,
            )
        )
    return tuple(sorted(result, key=lambda item: item.record.evidence_id))


def _handoff(path: Path, evidence: tuple[ResolvedEvidence, ...]) -> Phase03ScientificHandoff:
    source = SourcePhaseBinding(
        phase_id="03",
        source_run_id="phase03-run",
        source_manifest_sha256="e" * 64,
        source_phase_sha256="f" * 64,
    )
    handoff = Phase03ScientificHandoff.create(
        phase03_source=source,
        boundary_acceptance=ScientificRecordBinding(
            record_id="1" * 64,
            file_sha256="2" * 64,
        ),
        georeference_acceptances=(
            GeoreferenceAcceptanceBinding(
                acceptance_id="3" * 64,
                acceptance_file_sha256="4" * 64,
                source_sha256="5" * 64,
                derivative_sha256="6" * 64,
            ),
        ),
        evidence_manifest_bindings=(
            EvidenceManifestBinding(
                manifest_id="a" * 64,
                manifest_sha256="c" * 64,
                catalog_entry_id="d" * 64,
            ),
        ),
        accepted_evidence_ids=tuple(item.record.evidence_id for item in evidence),
        accepted_evidence_roles=tuple(
            sorted({item.record.evidence_role for item in evidence}, key=lambda item: item.value)
        ),
        deposit_model_assessment=ScientificRecordBinding(
            record_id="7" * 64,
            file_sha256="8" * 64,
        ),
        deposit_model_critique=ScientificRecordBinding(
            record_id="9" * 64,
            file_sha256="a" * 64,
        ),
        deposit_model_review=ScientificRecordBinding(
            record_id="b" * 64,
            file_sha256="c" * 64,
        ),
        unresolved_gaps=("Field confirmation",),
        limitations=("Desktop support evidence only.",),
        handed_off_by="Project Geologist",
        handoff_authorization_id="geologist-authorization",
        handed_off_at=datetime(2026, 7, 27, 8, 0, tzinfo=UTC),
        decision="accepted-for-phase04-input",
    )
    write_record(handoff, path)
    return handoff


def _criterion_scores(
    handoff: Phase03ScientificHandoff,
    *,
    strong: bool,
) -> tuple[CriterionScore, ...]:
    values = {
        "geology": (20 if strong else 15, ("EV-GEOLOGY",)),
        "occurrence": (15 if strong else 10, ("EV-OCCURRENCE",)),
        "geochemistry": (0, ()),
        "remote_sensing": (15 if strong else 10, ("EV-ALTERATION",)),
        "structure": (10 if strong else 8, ("EV-STRUCTURE",)),
        "deposit_model_fit": (
            10 if strong else 7,
            (handoff.deposit_model_assessment.record_id,),
        ),
        "access": (0, ()),
        "confidence": (5, (handoff.handoff_id,)),
    }
    return tuple(
        CriterionScore(
            criterion_id=criterion,
            awarded_points=values[criterion][0],
            rationale=f"Human judgment for {criterion}.",
            evidence_ids=values[criterion][1],
            data_gap=values[criterion][0] == 0,
        )
        for criterion in values
    )


def _score(
    prospect_id: str,
    handoff: Phase03ScientificHandoff,
    *,
    strong: bool,
) -> ProspectScore:
    return ProspectScore(
        prospect_id=prospect_id,
        scores=_criterion_scores(handoff, strong=strong),
        dominant_deposit_model="Porphyry Cu-Au",
        model_confidence="preliminary-moderate",
        missing_model_evidence=("Field confirmation",),
        validation_priority="high" if strong else "medium",
        confidence="moderate",
        limitations=("Desktop ranking is not proof of mineralization.",),
        data_gaps=("Access evidence unavailable", "Geochemistry evidence unavailable"),
        next_action="Qualified expert review and field validation.",
    )


def test_positive_score_requires_exact_evidence_identity() -> None:
    with pytest.raises(ValueError, match="positive criterion"):
        CriterionScore(
            criterion_id="geology",
            awarded_points=5,
            rationale="Unsupported.",
            evidence_ids=(),
            data_gap=False,
        )


def _ranking_inputs(tmp_path):
    evidence = _evidence(tmp_path / "evidence")
    handoff = _handoff(tmp_path / "historical-handoff.json", evidence)
    prospects_path = tmp_path / "reviewed-prospects.gpkg"
    cast(Any, gpd.GeoDataFrame)(
        {"prospect_id": ["P-001", "P-002"]},
        geometry=[box(0, 0, 100, 100), box(110, 0, 210, 100)],
        crs=f"EPSG:{TARGET_EPSG}",
    ).to_file(prospects_path, layer="reviewed_prospects", driver="GPKG")
    scorecard = Phase04Scorecard.create(
        prospect_source_sha256=sha256_file(prospects_path),
        prospect_layer="reviewed_prospects",
        reviewer="Recorded Project Geologist",
        reviewer_authorization_id="recorded-source-authorization",
        reviewed_at=datetime(2026, 7, 27, 10, 0, tzinfo=UTC),
        geometry_review_decision="accepted",
        scores=(_score("P-001", handoff, strong=True), _score("P-002", handoff, strong=False)),
        limitations=("Scores are attributed judgments over exact reviewed geometry.",),
    )
    scorecard_path = tmp_path / "scorecard.json"
    write_record(scorecard, scorecard_path)
    return {
        "prospect_path": prospects_path,
        "prospect_layer": "reviewed_prospects",
        "scorecard_path": scorecard_path,
        "evidence": evidence,
        "target_epsg": TARGET_EPSG,
        "supporting_record_ids": (handoff.handoff_id, handoff.deposit_model_assessment.record_id),
    }


def test_reviewed_scoring_preserves_measurements_and_attributed_judgments_without_activation(
    tmp_path,
):
    inputs = _ranking_inputs(tmp_path)
    result = measure_and_rank_prospects(**inputs)
    assert list(result.ranked.prospect_id) == ["P-001", "P-002"]
    assert list(result.ranked.total_score) == [75, 55]
    assert list(result.ranked.prospect_class) == ["A", "B"]
    first = result.measurements.iloc[0]
    assert first.area_m2 == pytest.approx(10_000)
    assert first.perimeter_m == pytest.approx(400)
    assert first.geology_overlap_area_m2 == pytest.approx(10_000)
    assert first.structure_overlap_length_m == pytest.approx(100)
    assert first.occurrence_point_count == 1
    assert not first["geochemical-anomaly_available"]
    assert set(result.ranked.reviewer) == {"Recorded Project Geologist"}
    assert "not proof of mineralization" in result.ranked.iloc[0].limitations
    assert result.evidence_manifest_bindings[0].manifest_id == "a" * 64
    assert not list(tmp_path.glob("*activation*"))


@pytest.mark.parametrize("changed", ["prospect_path", "scorecard_path", "evidence"])
def test_reviewed_scoring_rejects_changed_selected_bytes(tmp_path, changed):
    inputs = _ranking_inputs(tmp_path)
    path = inputs[changed][0].artifact if changed == "evidence" else inputs[changed]
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises((Phase04AuthoritativeError, ValueError)):
        measure_and_rank_prospects(**inputs)


def test_reviewed_scoring_requires_explicit_verified_support_records(tmp_path):
    inputs = _ranking_inputs(tmp_path)
    inputs["supporting_record_ids"] = ()
    with pytest.raises(Phase04AuthoritativeError, match="outside the selected inputs"):
        measure_and_rank_prospects(**inputs)


def test_reviewed_scoring_rejects_nonmetric_geographic_measurements(tmp_path):
    inputs = _ranking_inputs(tmp_path)
    inputs["target_epsg"] = 4326
    with pytest.raises(Phase04AuthoritativeError, match="projected metre CRS"):
        measure_and_rank_prospects(**inputs)
