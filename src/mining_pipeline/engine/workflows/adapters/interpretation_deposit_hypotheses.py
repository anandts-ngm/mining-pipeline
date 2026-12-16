"""``interpretation.deposit-hypotheses``: a licence's deposit models weighed against all its
evidence, per detail area and per 3-D body."""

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
    from mining_pipeline.engine.workflows import deposit_hypotheses

    refuse_parameters(operation, "deposit-hypothesis settings belong in the native source_spec")
    return deposit_hypotheses.execute(
        native_path(operation),
        output,
        assay_runs=operation.paths("assay_runs"),
        pxrf_runs=operation.paths("pxrf_runs"),
        mineral_systems_run=operation.path("mineral_systems_run", optional=True),
        magnetic_runs=operation.paths("magnetic_runs"),
        ip_volume_runs=operation.paths("ip_volume_runs"),
        ip_runs=operation.paths("ip_runs"),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import deposit_hypotheses

    return deposit_hypotheses.source_paths(spec, base)


INPUTS = (
    "assay_runs",
    "pxrf_runs",
    "mineral_systems_run",
    "magnetic_runs",
    "ip_volume_runs",
    "ip_runs",
)

OPERATION = ScientificOperation(
    id="interpretation.deposit-hypotheses",
    phase_id="11",
    run=_run,
    input_keys=INPUTS,
    run_folder_inputs=INPUTS,
    native_spec=True,
    native_keys=frozenset(
        {
            "standard_exceptions",
            "project",
            "epsg",
            "hypotheses",
            "boundary",
            "boundary_layer",
            "detail_areas",
            "geology",
            "rock_units",
            "magnetics",
            "geochemistry",
            "archive_root",
            "provenance",
            "ownership",
            "ground_weighting",
            "ip_partial_coverage",
            "resistivity_without_chargeability",
            "resistivity_sensitivity_floor",
            "acquisition_group",
            "morphology_group",
            "rock_identified_tails",
            "pxrf_explained_weight",
            "accepted_failures_set_aside",
            "suite_group",
            "geology_support_weight",
            "exact_coverage",
            "body_support",
            "negative_support",
        }
    ),
    native_sources=_sources,
    required_outputs=(
        "package/*_Deposit_Hypotheses.gpkg",
        "package/*_Deposit_Hypotheses.xlsx",
        "package/*_Deposit_Hypotheses_Facts.json",
        "package/*_Deposit_Hypotheses_Summary.md",
        "package/*_Deposit_Hypotheses_Index.json",
        "package/tables/area_rankings.csv",
        "package/tables/body_rankings.csv",
        "package/tables/evidence_observed.csv",
        "package/tables/contributions.csv",
    ),
)
