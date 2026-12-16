"""``geology.package``: a licence's structural measurements, mapped structures and lineaments,
analysed and drawn as its geology package."""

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
    from mining_pipeline.engine.workflows import geology_package

    refuse_parameters(operation, "geology package settings belong in the native source_spec")
    return geology_package.execute(
        native_path(operation),
        output,
        terrain_run=operation.path("terrain_run", optional=True),
        magnetics_run=operation.path("magnetics_run", optional=True),
        satellite_run=operation.path("satellite_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows.geology_package import source_paths

    return source_paths(spec, base)


OPERATION = ScientificOperation(
    id="geology.package",
    phase_id="06",
    run=_run,
    input_keys=("terrain_run", "magnetics_run", "satellite_run"),
    run_folder_inputs=("terrain_run", "magnetics_run", "satellite_run"),
    native_spec=True,
    native_keys=frozenset(
        {
            "standard_exceptions",
            "project",
            "epsg",
            "structures",
            "analysis",
            "terrain",
            "boundary",
            "areas",
            "geology",
            "archive_root",
            "provenance",
        }
    ),
    native_sources=_sources,
    methodology=PAGE_METHODOLOGY,
    required_outputs=(
        "package/*_Geology.pdf",
        "package/*_Geology_Facts.json",
        "package/*_Geology.gpkg",
        "package/*_Geology.qgz",
        "package/*_Geology_Sources.csv",
        "package/*_Geology_Index.json",
    ),
)
