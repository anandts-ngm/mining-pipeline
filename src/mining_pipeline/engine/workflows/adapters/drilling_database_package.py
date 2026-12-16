"""``drilling.database-package``: a drillhole database run drawn as A4 sheets."""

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
    from mining_pipeline.engine.workflows import drill_database_package

    refuse_parameters(operation, "drillhole package settings belong in the native source_spec")
    return drill_database_package.execute(
        native_path(operation),
        operation.path("database_run"),
        output,
        satellite_run=operation.path("satellite_run", optional=True),
        deposit_check_run=operation.path("deposit_check_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows.package_layers import source_paths

    return source_paths(spec, base)


OPERATION = ScientificOperation(
    id="drilling.database-package",
    phase_id="11",
    run=_run,
    input_keys=("database_run", "satellite_run", "deposit_check_run"),
    run_folder_inputs=("database_run", "satellite_run", "deposit_check_run"),
    native_spec=True,
    native_keys=frozenset(
        {
            "project",
            "epsg",
            "terrain",
            "boundary",
            "areas",
            "geology",
            "elements",
            "plan_margin_m",
            "archive_root",
            "provenance",
        }
    ),
    native_sources=_sources,
    methodology=PAGE_METHODOLOGY,
    required_outputs=(
        "package/*_Drillhole_Package.pdf",
        "package/*_Drillhole_Package_Facts.json",
        "package/*_Drillhole_Package.gpkg",
        "package/*_Drillhole_Package.qgz",
        "package/*_Drillhole_Package_Sources.csv",
        "package/*_Drillhole_Package_Index.json",
        "package/*_Drillhole_Package.xlsx",
    ),
)
