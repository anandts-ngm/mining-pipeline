"""``drilling.trench-package``: a finished drill calculation's trenches drawn as a package of
their own."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mining_pipeline.engine.workflows.adapters._drill_specification import NATIVE_KEYS
from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    invocation_parameters,
    native_path,
)
from mining_pipeline.products.model_names import PAGE_METHODOLOGY

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.engine.workflows import trench_package

    return trench_package.execute(
        native_path(operation),
        operation.path("drill_run"),
        output,
        trenches=operation.path("trenches", optional=True),
        trench_tables=operation.paths("trench_tables"),
        magnetics_run=operation.path("magnetics_run", optional=True),
        terrain_run=operation.path("terrain_run", optional=True),
        geology_run=operation.path("geology_run", optional=True),
        satellite_run=operation.path("satellite_run", optional=True),
        value_run=operation.path("value_run", optional=True),
        settings_base=operation.spec_path.parent,
        **invocation_parameters(operation),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import trench_package

    return trench_package.source_paths(spec, base)


def _extra_inputs(operation: OperationPhase):
    """The governance records the package's Sources read to say where on Drive each file came
    from, named by the invocation's ``provenance``."""

    from mining_pipeline.engine.workflows import drill_package

    tables = drill_package.provenance_tables(
        invocation_parameters(operation), operation.spec_path.parent
    )
    for table in tables:
        yield "provenance", table


OPERATION = ScientificOperation(
    id="drilling.trench-package",
    phase_id="11",
    run=_run,
    input_keys=(
        "drill_run",
        "trenches",
        "trench_tables",
        "magnetics_run",
        "terrain_run",
        "geology_run",
        "satellite_run",
        "value_run",
    ),
    run_folder_inputs=(
        "drill_run",
        "magnetics_run",
        "terrain_run",
        "geology_run",
        "satellite_run",
        "value_run",
    ),
    native_spec=True,
    # As the drill package's: drawn from the native specification of the run it draws, which
    # must stay as the run recorded it; the package's own settings are the invocation's
    # parameters, the drill package's, so one invocation serves both.
    native_keys=NATIVE_KEYS,
    native_sources=_sources,
    extra_inputs=_extra_inputs,
    methodology=PAGE_METHODOLOGY,
    required_outputs=(
        "package/*_Trench_Package.pdf",
        "package/*_Trench_Package_Facts.json",
        "package/*_Trench_Package.gpkg",
        "package/*_Trench_Package.qgz",
        "package/*_Trench_Package_Sources.csv",
        "package/*_Trench_Package_Index.json",
    ),
)
