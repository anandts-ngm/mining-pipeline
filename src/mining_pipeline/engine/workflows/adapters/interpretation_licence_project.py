"""``interpretation.licence-project``: a licence's finished packages in one QGIS project."""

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
    from mining_pipeline.engine.workflows import licence_project

    refuse_parameters(operation, "licence project settings belong in the native source_spec")
    return licence_project.execute(
        native_path(operation),
        output,
        package_runs=operation.paths("package_runs"),
        satellite_run=operation.path("satellite_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows.package_layers import source_paths

    return source_paths(spec, base)


OPERATION = ScientificOperation(
    id="interpretation.licence-project",
    phase_id="11",
    run=_run,
    input_keys=("package_runs", "satellite_run"),
    run_folder_inputs=("package_runs", "satellite_run"),
    native_spec=True,
    native_keys=frozenset(
        {
            "project",
            "epsg",
            "title",
            "terrain",
            "boundary",
            "areas",
            "geology",
            "archive_root",
            "provenance",
        }
    ),
    native_sources=_sources,
    required_outputs=(
        "project/*_Licence.qgz",
        "project/*_Licence_Facts.json",
        "project/*_Licence_Sources.csv",
        "project/*_Licence_Index.json",
    ),
)
