"""``interpretation.hypothesis-evidence``: the evidence package of every anomaly body a sealed
deposit-hypotheses run scored."""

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
    from mining_pipeline.engine.workflows import hypothesis_evidence

    refuse_parameters(operation, "evidence package settings belong in the native source_spec")
    return hypothesis_evidence.execute(
        native_path(operation), operation.path("hypotheses_run"), output
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import hypothesis_evidence

    return hypothesis_evidence.source_paths(spec, base)


OPERATION = ScientificOperation(
    id="interpretation.hypothesis-evidence",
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
            "boundary",
            "boundary_layer",
            "terrain",
            "packaged_areas",
            "packaged_bodies",
            "variants",
            "notes",
            "archive_root",
            "provenance",
        }
    ),
    native_sources=_sources,
    methodology=PAGE_METHODOLOGY,
    required_outputs=(
        "package/*_Hypothesis_Evidence.xlsx",
        "package/*_Hypothesis_Evidence_Facts.json",
        "package/*_Hypothesis_Evidence.gpkg",
        "package/*_Hypothesis_Evidence.qgz",
        "package/*_Hypothesis_Evidence_Sources.csv",
        "package/*_Hypothesis_Evidence_Index.json",
    ),
)
