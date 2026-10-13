"""Measured georeferencing evidence bound to the exact source and derivative bytes."""

from __future__ import annotations

import math
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from mining_pipeline.core.datasets.sealed_records import (
    FileIdentity,
    NonEmpty,
    SealedRecord,
    Sha256,
    StrictRecord,
    capture_file_identity,
    load_record,
    write_record,
)

GEOREFERENCE_RECORD_FORMAT_VERSION = "1.1.0"
GEOREFERENCE_COMPONENT = "buduunkhad.phase03.georeference-evidence-v1"
_ARTIFACT = "georeference artifact"


class GeoreferenceError(RuntimeError):
    """A georeference record cannot be trusted."""


class GcpMeasurement(StrictRecord):
    gcp_id: NonEmpty
    source_pixel_x: float
    source_pixel_y: float
    target_x: float
    target_y: float
    residual_x_metres: float
    residual_y_metres: float
    residual_metres: float = Field(ge=0)
    evidence_source: NonEmpty

    @model_validator(mode="after")
    def _residual_is_derived(self) -> GcpMeasurement:
        expected = math.hypot(self.residual_x_metres, self.residual_y_metres)
        if not math.isclose(self.residual_metres, expected, rel_tol=1e-9, abs_tol=1e-6):
            raise ValueError("GCP residual magnitude is inconsistent")
        return self


class ResidualSummary(StrictRecord):
    gcp_count: int = Field(gt=0)
    rmse_metres: float = Field(ge=0)
    mean_residual_metres: float = Field(ge=0)
    maximum_residual_metres: float = Field(ge=0)


class GeoreferenceMeasurementStatus(StrEnum):
    MEASURED = "measured"
    INCOMPLETE = "incomplete"


class _GeoreferenceRecordIdentity(StrictRecord):
    format_version: Literal["1.1.0"] = GEOREFERENCE_RECORD_FORMAT_VERSION
    #: Who measured the control points, as stated by the caller. Recording it is attribution of
    #: the measurement only; it is not a review or an acceptance of the georeference.
    recorded_by: NonEmpty
    processing_run_id: NonEmpty
    source_run_id: NonEmpty
    source: FileIdentity
    derivative: FileIdentity
    proposed_source_crs: NonEmpty | None
    source_crs_evidence: tuple[NonEmpty, ...] = ()
    target_epsg: int = Field(gt=0)
    transformation: NonEmpty
    resampling: NonEmpty
    gcps: tuple[GcpMeasurement, ...] = ()
    residual_summary: ResidualSummary | None
    spatial_distribution_findings: tuple[NonEmpty, ...] = Field(min_length=1)
    status: GeoreferenceMeasurementStatus
    limitations: tuple[NonEmpty, ...] = Field(min_length=1)
    component: Literal["buduunkhad.phase03.georeference-evidence-v1"] = GEOREFERENCE_COMPONENT

    @model_validator(mode="after")
    def _coherent_measurements(self) -> _GeoreferenceRecordIdentity:
        ids = tuple(item.gcp_id for item in self.gcps)
        if tuple(sorted(set(ids))) != ids:
            raise ValueError("GCP identities must be unique and ordered")
        if tuple(sorted(set(self.source_crs_evidence))) != self.source_crs_evidence:
            raise ValueError("source CRS evidence must be unique and ordered")
        if tuple(sorted(set(self.spatial_distribution_findings))) != (
            self.spatial_distribution_findings
        ):
            raise ValueError("spatial-distribution findings must be unique and ordered")
        if tuple(sorted(set(self.limitations))) != self.limitations:
            raise ValueError("georeference limitations must be unique and ordered")
        if self.gcps:
            if self.residual_summary is None:
                raise ValueError("GCP measurements require a residual summary")
            residuals = tuple(item.residual_metres for item in self.gcps)
            expected_rmse = math.sqrt(sum(item * item for item in residuals) / len(residuals))
            if (
                self.residual_summary.gcp_count != len(self.gcps)
                or not math.isclose(
                    self.residual_summary.rmse_metres,
                    expected_rmse,
                    rel_tol=1e-9,
                    abs_tol=1e-6,
                )
                or not math.isclose(
                    self.residual_summary.mean_residual_metres,
                    sum(residuals) / len(residuals),
                    rel_tol=1e-9,
                    abs_tol=1e-6,
                )
                or not math.isclose(
                    self.residual_summary.maximum_residual_metres,
                    max(residuals),
                    rel_tol=1e-9,
                    abs_tol=1e-6,
                )
            ):
                raise ValueError("georeference residual summary is inconsistent")
        elif self.residual_summary is not None:
            raise ValueError("residual summary cannot exist without GCP measurements")
        complete = bool(
            self.proposed_source_crs
            and self.source_crs_evidence
            and self.gcps
            and self.residual_summary
        )
        expected = (
            GeoreferenceMeasurementStatus.MEASURED
            if complete
            else GeoreferenceMeasurementStatus.INCOMPLETE
        )
        if self.status is not expected:
            raise ValueError("georeference measurement status is inconsistent")
        return self


class GeoreferenceRecord(SealedRecord, _GeoreferenceRecordIdentity):
    identity_model = _GeoreferenceRecordIdentity
    identity_field = "record_id"
    identity_error = "georeference record identity is invalid"

    record_id: Sha256


def create_georeference_record(
    *,
    processing_run_id: str,
    source_run_id: str,
    source_root: Path,
    source_path: Path,
    derivative_root: Path,
    derivative_path: Path,
    proposed_source_crs: str | None,
    source_crs_evidence: tuple[str, ...],
    target_epsg: int,
    transformation: str,
    resampling: str,
    gcps: tuple[GcpMeasurement, ...],
    spatial_distribution_findings: tuple[str, ...],
    limitations: tuple[str, ...],
    recorded_by: str,
) -> GeoreferenceRecord:
    residuals = tuple(item.residual_metres for item in gcps)
    summary = (
        ResidualSummary(
            gcp_count=len(gcps),
            rmse_metres=math.sqrt(sum(item * item for item in residuals) / len(residuals)),
            mean_residual_metres=sum(residuals) / len(residuals),
            maximum_residual_metres=max(residuals),
        )
        if residuals
        else None
    )
    status = (
        GeoreferenceMeasurementStatus.MEASURED
        if proposed_source_crs and source_crs_evidence and gcps
        else GeoreferenceMeasurementStatus.INCOMPLETE
    )
    return GeoreferenceRecord.create(
        recorded_by=recorded_by,
        processing_run_id=processing_run_id,
        source_run_id=source_run_id,
        source=capture_file_identity(source_root, source_path, FileIdentity, description=_ARTIFACT),
        derivative=capture_file_identity(
            derivative_root, derivative_path, FileIdentity, description=_ARTIFACT
        ),
        proposed_source_crs=proposed_source_crs,
        source_crs_evidence=tuple(sorted(set(source_crs_evidence))),
        target_epsg=target_epsg,
        transformation=transformation,
        resampling=resampling,
        gcps=tuple(sorted(gcps, key=lambda item: item.gcp_id)),
        residual_summary=summary,
        spatial_distribution_findings=tuple(sorted(set(spatial_distribution_findings))),
        status=status,
        limitations=tuple(sorted(set(limitations))),
    )


def write_georeference_record(record: GeoreferenceRecord, path: Path) -> Path:
    return write_record(record, path)


def load_georeference_record(path: Path) -> GeoreferenceRecord:
    return load_record(
        path, GeoreferenceRecord, error=GeoreferenceError, message="georeference record is invalid"
    )
