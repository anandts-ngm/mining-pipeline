"""Sealed-record identities and on-disk bytes stay fixed across the shared record base.

Every digest below was computed by the per-module implementations that preceded
``core.datasets.sealed_records``. A record already written by a run carries one of these
identities, so a refactor that changed any of them would orphan every historical record.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def _hex(character: str) -> str:
    return character * 64


def _source_traceability() -> BaseModel:
    from mining_pipeline.core.datasets.source_traceability import (
        Phase03SourceBinding,
        Phase03SourceTraceability,
    )

    records = tuple(
        Phase03SourceBinding(
            input_no=number,
            evidence_group="G01",
            filename=f"source_{number}.csv",
            file_type="csv",
            methodology_action="Read the register",
            source_run_id="run-00",
            source_relative_path=f"G01/source_{number}.csv",
            source_sha256=_hex("a"),
            source_size_bytes=number * 10,
        )
        for number in (3, 7)
    )
    return Phase03SourceTraceability.create(
        phase03_run_id="run-03",
        phase00_source_run_id="run-00",
        records=records,
        component="artsat.phase03.source-traceability-v1",
    )


def _evidence_record():
    from mining_pipeline.core.datasets.evidence import (
        EvidenceExecutionMode,
        EvidenceLifecycleState,
        EvidenceOrigin,
        EvidenceRecord,
        EvidenceRole,
        EvidenceSourceKind,
    )

    return EvidenceRecord(
        evidence_id="EV-1",
        source_kind=EvidenceSourceKind.PIPELINE_RUN,
        source_run_id="run-02",
        source_authority_path="run_manifest.json",
        source_authority_sha256=_hex("b"),
        artifact_path="phases/02/alteration.gpkg",
        artifact_sha256=_hex("c"),
        artifact_size_bytes=10,
        layer_name="alteration",
        evidence_role=EvidenceRole.ALTERATION_SUPPORT,
        origin=EvidenceOrigin.DETERMINISTIC_PIPELINE,
        lifecycle_state=EvidenceLifecycleState.SEALED_SUPPORT_EVIDENCE,
        eligible_phases=("03", "04"),
        eligible_modes=(
            EvidenceExecutionMode.LEGACY_COMPARATOR,
            EvidenceExecutionMode.SUPPORT_EVIDENCE,
        ),
        limitations=("Support evidence only",),
    )


def _evidence_manifest() -> BaseModel:
    from mining_pipeline.core.datasets.evidence import EvidenceManifest

    return EvidenceManifest.create(records=(_evidence_record(),))


def _catalog_entry() -> BaseModel:
    from mining_pipeline.core.datasets.evidence import EvidenceCatalogEntry, EvidenceManifest

    manifest = _evidence_manifest()
    assert isinstance(manifest, EvidenceManifest)
    return EvidenceCatalogEntry.create(
        previous_entry_sha256=None,
        manifest_id=manifest.manifest_id,
        manifest_sha256=_hex("d"),
        registered_at=NOW,
        registered_by="tester",
        registration_reason="Pin the sealed identity",
        authorization_record_id=None,
    )


def _boundary_validation() -> BaseModel:
    from mining_pipeline.engine.workflows.boundary_validation import (
        BoundaryCrsValidation,
        BoundaryTopologyValidation,
        BoundaryValidationRecord,
        BoundFileIdentity,
        BufferValidation,
        RegisteredBoundarySource,
    )

    return BoundaryValidationRecord.create(
        processing_run_id="run-01",
        source_run_id="run-00",
        source=RegisteredBoundarySource(
            input_no=1,
            evidence_group="G01",
            filename="boundary.shp",
            external_file_id="drive-1",
            registered_external_size_bytes=5,
        ),
        source_artifact=BoundFileIdentity(path="G01/boundary.shp", sha256=_hex("1"), size_bytes=5),
        source_sidecars=(
            BoundFileIdentity(path="G01/boundary.dbf", sha256=_hex("2"), size_bytes=6),
        ),
        source_container_format="shp",
        crs=BoundaryCrsValidation(
            source_epsg=4326,
            configured_source_epsg=4326,
            source_crs_evidence="reader-reported",
            source_crs_matches_configuration=True,
            source_coordinates_finite=True,
            source_coordinate_domain_valid=True,
            target_epsg=32647,
            derivative_epsg=32647,
            target_crs_matches_configuration=True,
            reprojection_applied=True,
        ),
        topology=BoundaryTopologyValidation(
            source_feature_count=1,
            derivative_feature_count=1,
            source_geometry_types=("Polygon",),
            derivative_geometry_types=("MultiPolygon",),
            source_empty_feature_count=0,
            derivative_empty_feature_count=0,
            source_invalid_feature_count=0,
            derivative_invalid_feature_count=0,
            source_overlapping_feature_pair_count=0,
            derivative_overlapping_feature_pair_count=0,
            total_area_square_metres=1000.5,
            total_perimeter_metres=130.25,
        ),
        boundary_derivative=BoundFileIdentity(
            path="03/boundary.gpkg", sha256=_hex("3"), size_bytes=7, layer_name="license_boundary"
        ),
        buffer_derivative=BoundFileIdentity(
            path="03/buffers.gpkg", sha256=_hex("4"), size_bytes=8, layer_name="project_buffers"
        ),
        requested_buffer_distances_metres=(500, 1000),
        buffers=tuple(
            BufferValidation(
                distance_metres=distance,
                feature_count=1,
                empty_feature_count=0,
                invalid_feature_count=0,
                contains_boundary=True,
                area_square_metres=area,
                perimeter_metres=perimeter,
            )
            for distance, area, perimeter in ((500, 2000.0, 200.0), (1000, 3000.0, 260.0))
        ),
        software_versions=("fiona==1", "shapely==2"),
        deterministic_status="complete",
        limitations=("Not an acceptance decision.",),
    )


def _local_intake() -> BaseModel:
    from mining_pipeline.engine.workflows.local_evidence_intake import (
        LocalEvidenceIntakeAuthority,
        LocalEvidenceSourceFile,
    )

    prefix = "intakes/intake-1"
    return LocalEvidenceIntakeAuthority.create(
        intake_id="intake-1",
        created_at=NOW,
        imported_by="tester",
        import_reason="Pin the sealed identity",
        source_format="shapefile",
        source_layer="faults",
        source_files=tuple(
            LocalEvidenceSourceFile(
                relative_path=f"{prefix}/source/faults{suffix}", sha256=_hex("5"), size_bytes=3
            )
            for suffix in (".dbf", ".prj", ".shp", ".shx")
        ),
        authority_relative_path=f"{prefix}/intake_authority.json",
        artifact_relative_path=f"{prefix}/artifact/evidence.gpkg",
        artifact_sha256=_hex("6"),
        artifact_size_bytes=9,
        artifact_layer="evidence",
        conversion="shapefile-to-gpkg-v1",
        limitations=("Digitised by hand",),
    )


def _georeference_record() -> BaseModel:
    from mining_pipeline.core.datasets.sealed_records import FileIdentity
    from mining_pipeline.core.spatial.georeference import (
        GcpMeasurement,
        GeoreferenceMeasurementStatus,
        GeoreferenceRecord,
        ResidualSummary,
    )

    return GeoreferenceRecord.create(
        recorded_by="tester",
        processing_run_id="run-01",
        source_run_id="run-00",
        source=FileIdentity(path="maps/scan.tif", sha256=_hex("7"), size_bytes=11),
        derivative=FileIdentity(path="maps/scan_utm.tif", sha256=_hex("8"), size_bytes=12),
        proposed_source_crs="EPSG:4326",
        source_crs_evidence=("map legend",),
        target_epsg=32647,
        transformation="affine",
        resampling="nearest",
        gcps=(
            GcpMeasurement(
                gcp_id="G1",
                source_pixel_x=1.5,
                source_pixel_y=2.5,
                target_x=500000.0,
                target_y=5100000.0,
                residual_x_metres=3.0,
                residual_y_metres=4.0,
                residual_metres=5.0,
                evidence_source="survey",
            ),
        ),
        residual_summary=ResidualSummary(
            gcp_count=1, rmse_metres=5.0, mean_residual_metres=5.0, maximum_residual_metres=5.0
        ),
        spatial_distribution_findings=("One control point",),
        status=GeoreferenceMeasurementStatus.MEASURED,
        limitations=("Single control point",),
    )


def _georeference_review() -> BaseModel:
    from mining_pipeline.core.spatial.georeference import (
        GeoreferenceRecord,
        GeoreferenceReviewAttestation,
        GeoreferenceReviewDecision,
        GeoreferenceReviewerRole,
    )

    record = _georeference_record()
    assert isinstance(record, GeoreferenceRecord)
    return GeoreferenceReviewAttestation.create(
        record_id=record.record_id,
        record_file_sha256=_hex("9"),
        source_sha256=record.source.sha256,
        derivative_sha256=record.derivative.sha256,
        processing_run_id=record.processing_run_id,
        reviewer="Reviewer",
        reviewer_role=GeoreferenceReviewerRole.GEOSPATIAL_REVIEWER,
        reviewer_authorization_id="AUTH-1",
        reviewed_at=NOW,
        decision=GeoreferenceReviewDecision.ACCEPTED,
        rationale="Aligned with the base map",
        visual_alignment_findings=("Roads align",),
    )


def _georeference_acceptance() -> BaseModel:
    from mining_pipeline.core.spatial.georeference import (
        GeoreferenceAcceptanceRecord,
        GeoreferenceRecord,
    )

    record = _georeference_record()
    assert isinstance(record, GeoreferenceRecord)
    return GeoreferenceAcceptanceRecord.create(
        record_id=record.record_id,
        record_file_sha256=_hex("9"),
        processing_run_id=record.processing_run_id,
        source=record.source,
        derivative=record.derivative,
        accepted_attestation_ids=(_hex("a"), _hex("b")),
        accepted_at=NOW,
    )


def _aster(format_version: str) -> BaseModel:
    from mining_pipeline.core.datasets.sealed_records import FileIdentity
    from mining_pipeline.core.remote_sensing.aster_readiness import (
        AsterRasterValidation,
        AsterReadinessRecord,
        AsterReadinessStatus,
        AsterSubdatasetInspection,
    )

    return AsterReadinessRecord.create(
        format_version=format_version,
        source_run_id="run-00",
        processing_run_id="run-02",
        source=FileIdentity(path="G07/aster.hdf", sha256=_hex("c"), size_bytes=13),
        target_epsg=32647,
        gdal_version="GDAL 3.9.0",
        source_opened=True,
        subdatasets=(
            AsterSubdatasetInspection(
                logical_name="VNIR_Swath:ImageData1",
                description="VNIR band 1",
                width=10,
                height=12,
                band_types=("Byte",),
                geolocation_evidence=("gcps",),
            ),
        ),
        required_logical_subdatasets=("VNIR_Swath:ImageData1",),
        required_subdatasets_present=True,
        geolocation_evidence_complete=True,
        reprojection_test_passed=True,
        outputs=(
            AsterRasterValidation(
                artifact=FileIdentity(path="aster/b01.tif", sha256=_hex("d"), size_bytes=14),
                epsg=32647,
                width=5,
                height=6,
                band_count=1,
                nodata_values=(0.0,),
                finite_pixel_count=30,
            ),
        ),
        status=AsterReadinessStatus.READY,
        findings=("Checks passed.",),
        limitations=("Technical readiness only.",),
    )


def _deposit_assessment(format_version: str) -> BaseModel:
    from mining_pipeline.core.datasets.evidence import EvidenceManifestBinding
    from mining_pipeline.core.interpretation.deposit_models import (
        DEPOSIT_MODEL_SCORING_CRITERIA,
        DepositModelAssessment,
        DepositModelCriterionScore,
        DepositModelEvidenceGroup,
        EvidenceRelationship,
    )

    scores = tuple(
        DepositModelCriterionScore(
            criterion_id=criterion_id,
            criterion=criterion,
            max_points=maximum,
            proposed_points=maximum / 2 if index == 0 else 0,
            evidence_ids=("EV-1",) if index == 0 else (),
            rationale="Assembled evidence" if index == 0 else "No evidence assembled",
            missing=index != 0,
        )
        for index, (criterion_id, criterion, maximum) in enumerate(DEPOSIT_MODEL_SCORING_CRITERIA)
    )
    legacy = format_version == "1.0.0"
    return DepositModelAssessment.create(
        format_version=format_version,
        phase03_run_id="run-03",
        candidate_model="Au-Cu hydrothermal vein",
        evidence_manifest_bindings=(
            EvidenceManifestBinding(
                manifest_id=_hex("e"), manifest_sha256=_hex("f"), catalog_entry_id=_hex("0")
            ),
        ),
        evidence_groups=(
            DepositModelEvidenceGroup(
                group_id="GR-1",
                relationship=EvidenceRelationship.SUPPORTING,
                evidence_ids=("EV-1",),
                source_scale="1:50000",
                source_date="1972",
                correlation_basis="One map sheet",
                confidence_basis="Mapped contacts",
            ),
        ),
        selected_evidence_ids=("EV-1",),
        missing_evidence=("drilling",),
        confidence_basis="Desk study",
        limitations=("Not ore proof",),
        recommended_validation=("Field mapping",),
        criterion_scores=() if legacy else scores,
        draft_score=None if legacy else sum(item.proposed_points for item in scores),
    )


def _deposit_critique() -> BaseModel:
    from mining_pipeline.core.interpretation.deposit_models import (
        CritiqueConclusion,
        CritiqueOrigin,
        DepositModelCritique,
    )

    return DepositModelCritique.create(
        assessment_id=_hex("1"),
        assessment_file_sha256=_hex("2"),
        phase03_run_id="run-03",
        critic="Critic",
        origin=CritiqueOrigin.HUMAN_INDEPENDENT,
        critic_authorization_id="AUTH-2",
        critiqued_at=NOW,
        conclusion=CritiqueConclusion.SUPPORTED,
        findings=("Consistent with mapping",),
    )


def _deposit_review() -> BaseModel:
    from mining_pipeline.core.interpretation.deposit_models import (
        DepositModelReview,
        ScientificReviewDecision,
    )

    return DepositModelReview.create(
        assessment_id=_hex("1"),
        assessment_file_sha256=_hex("2"),
        critique_id=_hex("3"),
        critique_file_sha256=_hex("4"),
        phase03_run_id="run-03",
        reviewer="Geologist",
        reviewer_authorization_id="AUTH-3",
        reviewed_at=NOW,
        decision=ScientificReviewDecision.ACCEPTED,
        accepted_model="Au-Cu hydrothermal vein",
        accepted_confidence="Moderate",
        rationale="Supported by mapping",
    )


def _handoff() -> BaseModel:
    from mining_pipeline.core.datasets.evidence import EvidenceManifestBinding, EvidenceRole
    from mining_pipeline.core.datasets.run_records import SourcePhaseBinding
    from mining_pipeline.core.interpretation.deposit_models import (
        GeoreferenceAcceptanceBinding,
        Phase03ScientificHandoff,
        ScientificRecordBinding,
    )

    def binding(character: str) -> ScientificRecordBinding:
        return ScientificRecordBinding(record_id=_hex(character), file_sha256=_hex("5"))

    return Phase03ScientificHandoff.create(
        phase03_source=SourcePhaseBinding(
            phase_id="03",
            source_run_id="run-03",
            source_manifest_sha256=_hex("6"),
            source_phase_sha256=_hex("7"),
        ),
        boundary_acceptance=binding("8"),
        georeference_acceptances=(
            GeoreferenceAcceptanceBinding(
                acceptance_id=_hex("9"),
                acceptance_file_sha256=_hex("a"),
                source_sha256=_hex("b"),
                derivative_sha256=_hex("c"),
            ),
        ),
        evidence_manifest_bindings=(
            EvidenceManifestBinding(
                manifest_id=_hex("e"), manifest_sha256=_hex("f"), catalog_entry_id=_hex("0")
            ),
        ),
        accepted_evidence_ids=("EV-1", "EV-2"),
        accepted_evidence_roles=tuple(
            sorted(
                (
                    EvidenceRole.ALTERATION_SUPPORT,
                    EvidenceRole.GEOLOGY,
                    EvidenceRole.OCCURRENCE,
                    EvidenceRole.STRUCTURE,
                ),
                key=lambda item: item.value,
            )
        ),
        deposit_model_assessment=binding("1"),
        deposit_model_critique=binding("2"),
        deposit_model_review=binding("3"),
        unresolved_gaps=("No drilling",),
        limitations=("Desk study",),
        handed_off_by="Geologist",
        handoff_authorization_id="AUTH-4",
        handed_off_at=NOW,
        decision="accepted-for-phase04-input",
    )


def _scorecard() -> BaseModel:
    from mining_pipeline.core.interpretation.prospect_scoring import (
        CRITERION_MAXIMA,
        CriterionScore,
        Phase04Scorecard,
        ProspectScore,
    )

    return Phase04Scorecard.create(
        prospect_source_sha256=_hex("d"),
        prospect_layer="prospects",
        reviewer="Geologist",
        reviewer_authorization_id="AUTH-5",
        reviewed_at=NOW,
        geometry_review_decision="accepted",
        scores=(
            ProspectScore(
                prospect_id="P1",
                scores=tuple(
                    CriterionScore(
                        criterion_id=criterion,
                        awarded_points=maximum // 2,
                        rationale="Measured overlap",
                        evidence_ids=("EV-1",),
                        data_gap=False,
                    )
                    for criterion, maximum in CRITERION_MAXIMA
                ),
                dominant_deposit_model="Au-Cu hydrothermal vein",
                model_confidence="Moderate",
                missing_model_evidence=(),
                validation_priority="High",
                confidence="Low",
                limitations=("Desk study",),
                data_gaps=(),
                next_action="Map and sample",
            ),
        ),
        limitations=("Expert judgement",),
    )


#: name -> (builder, identity field)
BUILDERS = {
    "source_traceability": (_source_traceability, "traceability_id"),
    "evidence_manifest": (_evidence_manifest, "manifest_id"),
    "evidence_catalog_entry": (_catalog_entry, "entry_id"),
    "boundary_validation": (_boundary_validation, "validation_id"),
    "local_intake": (_local_intake, "authority_id"),
    "georeference_record": (_georeference_record, "record_id"),
    "georeference_review": (_georeference_review, "attestation_id"),
    "georeference_acceptance": (_georeference_acceptance, "acceptance_id"),
    "aster_1_1_0": (lambda: _aster("1.1.0"), "readiness_id"),
    "aster_1_0_0": (lambda: _aster("1.0.0"), "readiness_id"),
    "deposit_assessment_1_1_0": (lambda: _deposit_assessment("1.1.0"), "assessment_id"),
    "deposit_assessment_1_0_0": (lambda: _deposit_assessment("1.0.0"), "assessment_id"),
    "deposit_critique": (_deposit_critique, "critique_id"),
    "deposit_review": (_deposit_review, "review_id"),
    "phase03_handoff": (_handoff, "handoff_id"),
    "phase04_scorecard": (_scorecard, "scorecard_id"),
}

#: name -> (identity, SHA-256 of the record file bytes as written)
PINNED: dict[str, tuple[str, str]] = {
    "aster_1_0_0": (
        "064ff86b65fcf85347510409fb7e698558b056a62519578a4832662abad3cae7",
        "3f25145ae387b321825e70a23e422d0f8187553e1d1e4a02cf3d697440ee8597",
    ),
    "aster_1_1_0": (
        "17f8ccf7214c5c47460becb5fe30c92851bce21676045d9f0c235dd5f7287bb9",
        "8ba92749fbb38a2fd46416a9b309c1cba829d9a04f6ee2ce7190a48dc5137073",
    ),
    "boundary_validation": (
        "f974a54543b73f14a0e4d63e3a540ecc7f4836ba1242769d09a8c1a659441ae0",
        "5d437c42e58a9877713b40b206b15ff73e67e23cfd1c2d40968dd294e79a2c1d",
    ),
    "deposit_assessment_1_0_0": (
        "69ba96f3c565560daecf28249a2ee075c919e03ce2127c42119b939361345af3",
        "fde3c43991013021c9a7c3444b003debf492580bc96beb55c738ac01943fbbd5",
    ),
    "deposit_assessment_1_1_0": (
        "e200bfa9e73ca97cf473cf7b781694bf29bfb01895f5f96acedd07c4ae55a4dd",
        "f3c436da7debe8af680578871d3e75b409ad8df4a81764f08320980482e02304",
    ),
    "deposit_critique": (
        "541b2314da22a40dd31646e31d8db0b759b201e2e119c48ce64150750988cf15",
        "8ba65c9b42aa02cee79f9ae89d9024f6e1324f6753e77b205039b51acd89f1e8",
    ),
    "deposit_review": (
        "b32c2f975c85e5c0925d570766150fe47b2544a8950f8c08a7fc4dc345337707",
        "9672052cdf6bd0b1077bacc4721ce75a6ad3dd1f404e5bd68b2b09795777bc55",
    ),
    "evidence_catalog_entry": (
        "81673d2bbde0af9354dfcbf4dbcde3f56837076e2ec259cf4cdb96f8dc2033cd",
        "ebfb6bfec49b79aaf1425967d44d87ef92c544805a89f7c4c5aa5b72649fe141",
    ),
    "evidence_manifest": (
        "655f43d9ce2aca0c3f3c8a13ae53e0a6a74589975608992f189579c64af25b06",
        "ebf1606fa359c41d0c67760c8df57cb18a02d021788f395abb05c542c7d983f1",
    ),
    "georeference_acceptance": (
        "7e5865b65e564a7d55fd5c83314dd7c140e0b4dc483dace29ce5a3a9960d8fa8",
        "950757ca520b4ab0e3e5de2d5a97e9583cd0db4da04bcdb47209d0822458c5cb",
    ),
    "georeference_record": (
        "a5d0f0192a18fb05c59917f7974bb9484563765dcc2e34d62c6c364a07dfc8c6",
        "00469fb6b049946fa6ab20faa0cb544b3f689c37c9970dd32275be45d015ceaf",
    ),
    "georeference_review": (
        "35f405c482172dfbb5f197fd899eb73337f6e39ba8c93833fc4d78f1b2f168eb",
        "6fecb6dfd2ed78315b84553a27d3b507334e0f7c32d8ac223eae435505d854c0",
    ),
    "local_intake": (
        "a5b84bf84d18f65b82a2dca754c7ec19566b6574e9d35f00090a1bb95b410eb2",
        "21e285208afa1ee750c042017cc320ff660e5dac4548ac783d18052124673335",
    ),
    "phase03_handoff": (
        "5d76fe19918715d1ff7a2ab6f8bd3824d5e31a4d988397c86fc7dfffd3705506",
        "ea36bce428b6b7e87c12fc0cf155f4865b32761099f3e6131a72d3723177039b",
    ),
    "phase04_scorecard": (
        "e8fb486c4ccc6abcde5a554d63844b946400a9b470fa2af2064e5f31c9ec012e",
        "ae2bf9bc7e8fa374642e611eb8832b8c4e837e28081ab58f0cc5174a442b3ea3",
    ),
    "source_traceability": (
        "3f2311d192f2ac3ca1099715d997deed12d8bb71b561b167f94751869517b2a2",
        "c9b0a7f7895463f090a9aa7a75d2cc0189816580534bc5e743b8599543d0e552",
    ),
}


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_sealed_identity_and_file_bytes_are_unchanged(name: str) -> None:
    builder, identity_field = BUILDERS[name]
    record = builder()
    payload = record.model_dump_json(indent=2) + "\n"
    assert (getattr(record, identity_field), hashlib.sha256(payload.encode()).hexdigest()) == (
        PINNED[name]
    )
    assert type(record).model_validate_json(payload) == record


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_sealed_identity_must_match_the_recorded_content(name: str) -> None:
    builder, identity_field = BUILDERS[name]
    record = builder()
    document = json.loads(record.model_dump_json())
    document[identity_field] = "0" * 64
    with pytest.raises(ValidationError, match="identity is invalid"):
        type(record).model_validate(document)


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_sealed_records_refuse_unvalidated_construction(name: str) -> None:
    record = BUILDERS[name][0]()
    with pytest.raises(TypeError, match="unsupported"):
        type(record).model_construct()


def test_aster_1_0_0_identity_excludes_the_later_output_count() -> None:
    from mining_pipeline.core.datasets.fingerprints import sha256_value
    from mining_pipeline.core.remote_sensing.aster_readiness import AsterReadinessRecord

    record = _aster("1.0.0")
    assert isinstance(record, AsterReadinessRecord)
    document = record.model_dump(mode="python", exclude={"readiness_id", "expected_output_count"})
    assert record.readiness_id == sha256_value(document)
    assert record.readiness_id != sha256_value(
        record.model_dump(mode="python", exclude={"readiness_id"})
    )


def test_load_rejects_duplicate_json_keys(tmp_path: Path) -> None:
    from mining_pipeline.core.datasets.source_traceability import (
        Phase03SourceTraceError,
        load_phase03_source_traceability,
    )

    record = _source_traceability()
    text = record.model_dump_json(indent=2)
    path = tmp_path / "record.json"
    path.write_text(text[:-1] + ', "component": "x"\n}', encoding="utf-8")
    with pytest.raises(Phase03SourceTraceError, match="record is invalid"):
        load_phase03_source_traceability(path)


def test_write_once_records_keep_identical_files_and_refuse_different_ones(tmp_path: Path) -> None:
    from mining_pipeline.core.datasets.sealed_records import write_record

    path = tmp_path / "nested" / "scorecard.json"
    record = _scorecard()
    conflict = RuntimeError("already exists and differs")
    write_record(record, path, immutable=conflict)
    written = path.read_bytes()
    assert written == (record.model_dump_json(indent=2) + "\n").encode()

    write_record(record, path, immutable=conflict)
    assert path.read_bytes() == written
    with pytest.raises(RuntimeError, match="already exists and differs"):
        write_record(_deposit_review(), path, immutable=conflict)

    write_record(_deposit_review(), path)
    assert path.read_bytes() != written
