"""``terrain.process``: terrain derivatives, comparisons and lineaments, and their QGIS view."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    native_object,
    native_path,
    refuse_parameters,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.core.terrain import processing
    from mining_pipeline.products import terrain

    refuse_parameters(operation, "satellite/terrain processing parameters belong in source_spec")
    cfg = ctx.config
    result = processing.process(
        native_object(operation), output, base=native_path(operation).parent
    )
    result["view"] = terrain.write_project(
        result["products"],
        output,
        target_epsg=cfg.target_epsg,
        title=f"{cfg.project.name} terrain",
        default_source=result.get("default_derivative_source"),
    )
    return result


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.core.terrain import processing

    return list(processing.source_paths(spec, base=base))


OPERATION = ScientificOperation(
    id="terrain.process",
    phase_id="02",
    run=_run,
    native_spec=True,
    native_keys=frozenset(
        {
            "standard_exceptions",
            "tpi_radius_cells",
            "boundary_buffer_m",
            "target_crs",
            "resolution_m",
            "bounds",
            "sources",
            "comparisons",
            "workers",
            "boundary",
            "lineaments",
            "profile",
            "derivatives",
        }
    ),
    native_sources=_sources,
    # The terrain profiles name each global elevation product's surface, datum and clip buffer.
    methodology=("terrain_profiles.json",),
    required_outputs=("Terrain_Processing.json",),
)
