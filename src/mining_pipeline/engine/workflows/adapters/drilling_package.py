"""``drilling.package``: a finished drill calculation drawn as a design package."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mining_pipeline.engine.workflows.adapters._drill_specification import NATIVE_KEYS
from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    invocation_parameters,
    native_path,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.workflows.operations import OperationPhase
    from mining_pipeline.phases.base import RunContext


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.engine.workflows import drill_package

    return drill_package.execute(
        native_path(operation),
        operation.path("drill_run"),
        output,
        trenches=operation.path("trenches", optional=True),
        trench_tables=operation.paths("trench_tables"),
        compare_run=operation.path("compare_run", optional=True),
        magnetics_run=operation.path("magnetics_run", optional=True),
        terrain_run=operation.path("terrain_run", optional=True),
        geology_run=operation.path("geology_run", optional=True),
        **invocation_parameters(operation),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import drill_package

    return drill_package.source_paths(spec, base)


OPERATION = ScientificOperation(
    id="drilling.package",
    phase_id="11",
    run=_run,
    input_keys=(
        "drill_run",
        "compare_run",
        "trenches",
        "trench_tables",
        "magnetics_run",
        "terrain_run",
        "geology_run",
    ),
    run_folder_inputs=("drill_run", "compare_run", "magnetics_run", "terrain_run", "geology_run"),
    native_spec=True,
    # A package is drawn from the native specification of the run it draws.
    native_keys=NATIVE_KEYS,
    native_sources=_sources,
    required_outputs=("*_Drill_Design_Package.pdf", "*_Package_Facts.json"),
)
