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


#: name -> (builder, identity field)
BUILDERS = {
    "source_traceability": (_source_traceability, "traceability_id"),
    "boundary_validation": (_boundary_validation, "validation_id"),
    "georeference_record": (_georeference_record, "record_id"),
}

#: name -> (identity, SHA-256 of the record file bytes as written)
PINNED: dict[str, tuple[str, str]] = {
    "boundary_validation": (
        "f974a54543b73f14a0e4d63e3a540ecc7f4836ba1242769d09a8c1a659441ae0",
        "5d437c42e58a9877713b40b206b15ff73e67e23cfd1c2d40968dd294e79a2c1d",
    ),
    "georeference_record": (
        "a5d0f0192a18fb05c59917f7974bb9484563765dcc2e34d62c6c364a07dfc8c6",
        "00469fb6b049946fa6ab20faa0cb544b3f689c37c9970dd32275be45d015ceaf",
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


def test_load_rejects_duplicate_json_keys(tmp_path: Path) -> None:
    from mining_pipeline.core.datasets.sealed_records import load_record
    from mining_pipeline.core.datasets.source_traceability import Phase03SourceTraceability

    record = _source_traceability()
    text = record.model_dump_json(indent=2)
    path = tmp_path / "record.json"
    path.write_text(text[:-1] + ', "component": "x"\n}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="record is invalid"):
        load_record(
            path, Phase03SourceTraceability, error=RuntimeError, message="record is invalid"
        )


def test_write_once_records_keep_identical_files_and_refuse_different_ones(tmp_path: Path) -> None:
    from mining_pipeline.core.datasets.sealed_records import write_record

    path = tmp_path / "nested" / "record.json"
    record = _source_traceability()
    conflict = RuntimeError("already exists and differs")
    write_record(record, path, immutable=conflict)
    written = path.read_bytes()
    assert written == (record.model_dump_json(indent=2) + "\n").encode()

    write_record(record, path, immutable=conflict)
    assert path.read_bytes() == written
    with pytest.raises(RuntimeError, match="already exists and differs"):
        write_record(_georeference_record(), path, immutable=conflict)

    write_record(_georeference_record(), path)
    assert path.read_bytes() != written
