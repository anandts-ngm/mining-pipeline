"""``interpretation.deposit-value``: each area and body of a deposit-hypotheses run valued, before
drilling, by the published grade-tonnage models of its ranked types and a simple mine model, with
the chance that it holds a deposit at all from published deposit densities."""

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
    from mining_pipeline.engine.workflows import deposit_value

    refuse_parameters(operation, "valuation settings belong in the native source_spec")
    return deposit_value.execute(
        native_path(operation), output, hypotheses_run=operation.path("hypotheses_run")
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import deposit_value

    return deposit_value.source_paths(spec, base)


OPERATION = ScientificOperation(
    id="interpretation.deposit-value",
    phase_id="11",
    run=_run,
    input_keys=("hypotheses_run",),
    run_folder_inputs=("hypotheses_run",),
    native_spec=True,
    native_keys=frozenset(
        {
            "project",
            "epsg",
            "hypotheses",
            "economics",
            "draws",
            "seed",
            "draw_streams",
            "grade_dependence",
            "archive_root",
            "provenance",
        }
    ),
    native_sources=_sources,
    required_outputs=(
        "package/*_Deposit_Value.gpkg",
        "package/*_Deposit_Value.xlsx",
        "package/*_Deposit_Value_Facts.json",
        "package/*_Deposit_Value_Summary.md",
        "package/*_Deposit_Value_Index.json",
        "package/tables/area_values.csv",
        "package/tables/body_values.csv",
        "package/tables/type_values.csv",
        "package/tables/economic_inputs.csv",
    ),
)
