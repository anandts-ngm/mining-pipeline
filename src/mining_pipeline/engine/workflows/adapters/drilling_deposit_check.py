"""``drilling.deposit-check``: the deposit catalogue's drafted likelihoods against the holes of a
``drilling.database`` run, and against a deposit-hypotheses run's predictions where one is given."""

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
    from mining_pipeline.engine.workflows import deposit_check

    refuse_parameters(operation, "deposit-check settings belong in the native source_spec")
    return deposit_check.execute(
        native_path(operation),
        output,
        database_run=operation.path("database_run"),
        hypotheses_run=operation.path("hypotheses_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import deposit_check

    return deposit_check.source_paths(spec, base)


OPERATION = ScientificOperation(
    id="drilling.deposit-check",
    phase_id="11",
    run=_run,
    input_keys=("database_run", "hypotheses_run"),
    run_folder_inputs=("database_run", "hypotheses_run"),
    native_spec=True,
    native_keys=frozenset(
        {
            "project",
            "epsg",
            "hypotheses",
            "rock_units",
            "magnetite",
            "sulphides",
            "alteration",
            "geochemistry",
            "verdicts",
            "logged_rock_only",
            "logged_support",
            "interval_availability",
            "checked_logs_only",
            "body_stretch",
            "body_allowance",
            "historical",
            "archive_root",
            "provenance",
            "standard_exceptions",
        }
    ),
    native_sources=_sources,
    required_outputs=(
        "package/*_Deposit_Check.gpkg",
        "package/*_Deposit_Check.xlsx",
        "package/*_Deposit_Check_Facts.json",
        "package/*_Deposit_Check_Summary.md",
        "package/*_Deposit_Check_Index.json",
        "package/tables/hole_verdicts.csv",
        "package/tables/evidence_verdicts.csv",
        "package/tables/observations.csv",
        "package/tables/models_vs_references.csv",
    ),
)
