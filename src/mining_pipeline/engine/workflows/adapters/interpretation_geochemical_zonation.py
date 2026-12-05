"""``interpretation.geochemical-zonation``: metal ratios mapped, vectored and screened."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    native_path,
    refuse_parameters,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.engine.workflows import geochemical_zonation

    refuse_parameters(operation, "geochemical zonation options belong in its native source_spec")
    return geochemical_zonation.execute(
        native_path(operation),
        output,
        data_prefix=ctx.config.data_prefix,
        project_name=ctx.config.project.name,
        run_id=ctx.run_id,
        assay_run=operation.path("assay_run", optional=True),
        database_run=operation.path("database_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import geochemical_zonation

    return geochemical_zonation.source_paths(spec, base)


OPERATION = ScientificOperation(
    id="interpretation.geochemical-zonation",
    phase_id="07",
    run=_run,
    input_keys=("assay_run", "database_run"),
    run_folder_inputs=("assay_run", "database_run"),
    native_spec=True,
    native_keys=frozenset(
        {
            "standard_exceptions",
            "affinity",
            "boundary",
            "calibration",
            "epsg",
            "grid",
            "hole_sources",
            "holes",
            "hypothesis",
            "input_root",
            "limits",
            "log_classes",
            "project",
            "pxrf_spec",
            "quantities",
            "surface",
            "terrain",
            "trenches",
        }
    ),
    native_sources=_sources,
    required_outputs=("*_Geochemical_Zonation_Summary.json", "*_Geochemical_Zonation.gpkg"),
)
