"""``drilling.database``: the record of recent holes as drilled, logged, sampled and read."""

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
    from mining_pipeline.engine.workflows import drill_database

    refuse_parameters(operation, "drillhole database settings belong in the native source_spec")
    return drill_database.execute(native_path(operation), output, prefix=ctx.config.data_prefix)


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import drill_database

    return drill_database.source_paths(spec, base)


OPERATION = ScientificOperation(
    id="drilling.database",
    phase_id="11",
    run=_run,
    input_keys=(),
    native_spec=True,
    native_keys=frozenset(
        {
            "project",
            "rock_classes",
            "log_features",
            "epsg",
            "geographic_epsg",
            "terrain",
            "terrain_basis",
            "collar_basis",
            "composite_length_m",
            "minimum_coverage",
            "core_pxrf_scale",
            "scene_elements",
            "holes",
            "unlocated_holes",
        }
    ),
    native_sources=_sources,
    required_outputs=(
        "*_Drillhole_Database.gpkg",
        "Drillhole_Database.json",
        "Drill_Log_Specification.json",
        "csv/Collars.csv",
    ),
)
