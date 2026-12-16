"""``magnetics.package``: a finished magnetic campaign drawn as A4 sheets."""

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
    from mining_pipeline.engine.workflows import magnetics_package

    refuse_parameters(operation, "magnetics package settings belong in the native source_spec")
    return magnetics_package.execute(
        native_path(operation),
        operation.path("magnetics_run"),
        output,
        satellite_run=operation.path("satellite_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import magnetics_package

    return magnetics_package.source_paths(spec, base)


OPERATION = ScientificOperation(
    id="magnetics.package",
    phase_id="11",
    run=_run,
    input_keys=("magnetics_run", "satellite_run"),
    run_folder_inputs=("magnetics_run", "satellite_run"),
    native_spec=True,
    native_keys=frozenset(
        {
            "project",
            "epsg",
            "boundary",
            "terrain",
            "detail_areas",
            "geology",
            "quantities",
            "detail_quantities",
            "detail_margin_m",
            "archive_root",
            "provenance",
        }
    ),
    native_sources=_sources,
    methodology=PAGE_METHODOLOGY,
    required_outputs=(
        "package/*_Magnetics_Package.pdf",
        "package/*_Magnetics_Package_Facts.json",
        "package/*_Magnetics_Package.gpkg",
        "package/*_Magnetics_Package.qgz",
        "package/*_Magnetics_Package_Sources.csv",
        "package/*_Magnetics_Package_Index.json",
    ),
)
