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

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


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
        value_run=operation.path("value_run", optional=True),
        satellite_run=operation.path("satellite_run", optional=True),
        settings_base=operation.spec_path.parent,
        **invocation_parameters(operation),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import drill_package

    return drill_package.source_paths(spec, base)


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
        "value_run",
        "satellite_run",
    ),
    run_folder_inputs=(
        "drill_run",
        "compare_run",
        "magnetics_run",
        "terrain_run",
        "geology_run",
        "value_run",
        "satellite_run",
    ),
    native_spec=True,
    # A package is drawn from the native specification of the run it draws, which must stay as
    # the run recorded it; the package's own settings, its archive_root and provenance among
    # them, are the invocation's parameters.
    native_keys=NATIVE_KEYS,
    native_sources=_sources,
    extra_inputs=_extra_inputs,
    # The deposit catalogue, with the mineral-systems library it names, gives what a deposit-body hole's logging should look for.
    methodology=("deposit_models.json", "mineral_systems.json"),
    required_outputs=(
        "package/*_Drill_Design_Package.pdf",
        "package/*_Drill_Design_Package_Facts.json",
        "package/*_Drill_Design_Package.gpkg",
        "package/*_Drill_Design_Package.qgz",
        "package/*_Drill_Design_Package_Sources.csv",
        "package/*_Drill_Design_Package_Index.json",
    ),
)
