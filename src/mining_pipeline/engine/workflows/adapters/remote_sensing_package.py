"""``remote-sensing.package``: a finished satellite run drawn as A4 sheets; with the
mineral-system mapping read from it, where one is named, refused unless the mapping read this
run."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    native_path,
    refuse_parameters,
)
from mining_pipeline.products.model_names import PAGE_METHODOLOGY

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.engine.workflows import satellite_package

    refuse_parameters(operation, "satellite package settings belong in the native source_spec")
    return satellite_package.execute(
        native_path(operation),
        operation.path("satellite_run"),
        output,
        mineral_systems_run=operation.path("mineral_systems_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import satellite_package

    return satellite_package.source_paths(spec, base)


OPERATION = ScientificOperation(
    id="remote-sensing.package",
    phase_id="02",
    run=_run,
    input_keys=("satellite_run", "mineral_systems_run"),
    run_folder_inputs=("satellite_run", "mineral_systems_run"),
    native_spec=True,
    native_keys=frozenset(
        {
            "project",
            "epsg",
            "boundary",
            "library",
            "terrain",
            "areas",
            "archive_root",
            "provenance",
        }
    ),
    native_sources=_sources,
    methodology=PAGE_METHODOLOGY,
    required_outputs=(
        "package/*_Satellite.pdf",
        "package/*_Satellite_Facts.json",
        "package/*_Satellite.gpkg",
        "package/*_Satellite.qgz",
        "package/*_Satellite_Sources.csv",
        "package/*_Satellite_Index.json",
    ),
)
