"""``drilling.hole-value``: every candidate hole of a drill calculation classed as a resource,
exploration or not-worth-drilling hole by the value of what it would learn less its cost, and,
given a drillhole database run, timed on each of the company's rigs from its shift reports."""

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
    from mining_pipeline.engine.workflows import hole_value

    refuse_parameters(operation, "hole-value settings belong in the native source_spec")
    return hole_value.execute(
        native_path(operation),
        output,
        drill_run=operation.path("drill_run"),
        value_run=operation.path("value_run"),
        hypotheses_run=operation.path("hypotheses_run"),
        database_run=operation.path("database_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import hole_value

    return hole_value.source_paths(spec, base)


OPERATION = ScientificOperation(
    id="drilling.hole-value",
    phase_id="11",
    run=_run,
    input_keys=("drill_run", "value_run", "hypotheses_run", "database_run"),
    run_folder_inputs=("drill_run", "value_run", "hypotheses_run", "database_run"),
    native_spec=True,
    native_keys=frozenset(
        {
            "standard_exceptions",
            "project",
            "epsg",
            "hypotheses",
            "economics",
            "draws",
            "seed",
            "mineralised_log",
            "rig_time",
        }
    ),
    native_sources=_sources,
    required_outputs=(
        "Hole_Values.csv",
        "Target_Information.csv",
        "Hole_Value_Facts.json",
        "Hole_Value_Summary.md",
    ),
)
