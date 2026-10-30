"""``spatial.georeference-record``: the measured ground control of a scan georeferenced elsewhere."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Annotated, cast

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from mining_pipeline.engine.workflows.operation_support import ScientificOperation

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.workflows.operations import OperationPhase
    from mining_pipeline.phases.base import RunContext

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GroundControlPoint(_Parameters):
    gcp_id: Text
    source_pixel_x: float = Field(allow_inf_nan=False)
    source_pixel_y: float = Field(allow_inf_nan=False)
    target_x: float = Field(allow_inf_nan=False)
    target_y: float = Field(allow_inf_nan=False)
    residual_x_metres: float = Field(allow_inf_nan=False)
    residual_y_metres: float = Field(allow_inf_nan=False)
    evidence_source: Text


class GeoreferenceRecording(_Parameters):
    source_id: Text
    proposed_source_crs: Text | None = None
    source_crs_evidence: tuple[Text, ...] = ()
    transformation: Text
    resampling: Text
    gcps: tuple[GroundControlPoint, ...] = ()
    spatial_distribution_findings: tuple[Text, ...] = Field(min_length=1)
    limitations: tuple[Text, ...] = Field(min_length=1)
    # A scan georeferenced outside the pipeline has no producing run; saying so is truthful,
    # inventing a run identity would not be.
    source_run_id: Text = "not-produced-by-a-pipeline-run"
    actor: Text


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.core.spatial import georeference

    settings = cast(GeoreferenceRecording, operation.settings)
    source, derivative = operation.path("source"), operation.path("derivative")
    record = georeference.create_georeference_record(
        processing_run_id=ctx.run_id,
        source_run_id=settings.source_run_id,
        source_root=source.parent,
        source_path=source,
        derivative_root=derivative.parent,
        derivative_path=derivative,
        proposed_source_crs=settings.proposed_source_crs,
        source_crs_evidence=settings.source_crs_evidence,
        target_epsg=ctx.config.target_epsg,
        transformation=settings.transformation,
        resampling=settings.resampling,
        gcps=tuple(
            georeference.GcpMeasurement(
                **point.model_dump(),
                residual_metres=math.hypot(point.residual_x_metres, point.residual_y_metres),
            )
            for point in settings.gcps
        ),
        spatial_distribution_findings=settings.spatial_distribution_findings,
        limitations=settings.limitations,
        recorded_by=settings.actor,
    )
    path = georeference.write_georeference_record(
        record, output / f"{settings.source_id}_Georeference_Record.json"
    )
    return {
        "source_id": settings.source_id,
        "record": path.name,
        "record_id": record.record_id,
        "status": record.status.value,
        "residual_summary": record.residual_summary,
        "recorded_by": record.recorded_by,
        "qualification": "Measured ground-control residuals; the record implies no "
        "acceptance or review of the georeferenced map.",
        "limitations": list(record.limitations),
    }


OPERATION = ScientificOperation(
    id="spatial.georeference-record",
    phase_id="01",
    run=_run,
    input_keys=("source", "derivative"),
    parameter_model=GeoreferenceRecording,
    required_outputs=("*_Georeference_Record.json",),
)
