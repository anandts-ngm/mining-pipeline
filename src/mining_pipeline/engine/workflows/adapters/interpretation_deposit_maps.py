"""``interpretation.deposit-maps``: licence-wide maps of a licence's deposit models, cell by
cell, from all its evidence, tested on its drilled holes."""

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
    from mining_pipeline.engine.workflows import deposit_maps

    refuse_parameters(operation, "deposit-map settings belong in the native source_spec")
    return deposit_maps.execute(
        native_path(operation),
        output,
        assay_runs=operation.paths("assay_runs"),
        pxrf_runs=operation.paths("pxrf_runs"),
        mineral_systems_run=operation.path("mineral_systems_run", optional=True),
        magnetic_runs=operation.paths("magnetic_runs"),
        ip_volume_runs=operation.paths("ip_volume_runs"),
        ip_runs=operation.paths("ip_runs"),
        database_run=operation.path("database_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import deposit_maps

    return deposit_maps.source_paths(spec, base)


INPUTS = (
    "assay_runs",
    "pxrf_runs",
    "mineral_systems_run",
    "magnetic_runs",
    "ip_volume_runs",
    "ip_runs",
    "database_run",
)

OPERATION = ScientificOperation(
    id="interpretation.deposit-maps",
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
            "grid",
            "validation",
            "terrain",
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
    methodology=PAGE_METHODOLOGY,
    required_outputs=(
        "Deposit_Maps.json",
        "Deposit_Maps_Cells.parquet",
        "package/*_Deposit_Maps.pdf",
        "package/*_Deposit_Maps.qgz",
        "package/*_Deposit_Maps_Facts.json",
        "package/*_Deposit_Maps_Index.json",
        "package/rasters/*_against_others.tif",
        "package/rasters/coverage.tif",
    ),
)
