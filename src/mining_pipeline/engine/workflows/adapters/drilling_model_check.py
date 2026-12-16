"""``drilling.model-check``: finished magnetic and IP models sampled along the drilled holes of a
``drilling.database`` run and set against their logs and core pXRF."""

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
    from mining_pipeline.engine.workflows import model_check

    refuse_parameters(operation, "model check settings belong in the native source_spec")
    return model_check.execute(
        native_path(operation),
        output,
        database_run=operation.path("database_run"),
        magnetics_runs=operation.paths("magnetics_runs"),
        ip_runs=operation.paths("ip_runs"),
        ip_volume_run=operation.path("ip_volume_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows.package_layers import source_paths

    return source_paths(spec, base)


OPERATION = ScientificOperation(
    id="drilling.model-check",
    phase_id="11",
    run=_run,
    input_keys=("database_run", "magnetics_runs", "ip_runs", "ip_volume_run"),
    run_folder_inputs=("database_run", "magnetics_runs", "ip_runs", "ip_volume_run"),
    native_spec=True,
    native_keys=frozenset(
        {
            "project",
            "epsg",
            "terrain",
            "step_m",
            "ip_lateral_support_m",
            "ip_doi_threshold",
            "ip_admit_diagnostic",
            "magnetic_doi_threshold",
            "minimum_pairs",
            "comparisons",
            "basis",
            "archive_root",
            "provenance",
        }
    ),
    native_sources=_sources,
    methodology=PAGE_METHODOLOGY,
    required_outputs=(
        "Model_Check_Summary.json",
        "Model_Check_Intersections.csv",
        "package/*_Model_Check.pdf",
        "package/*_Model_Check_Facts.json",
        "package/*_Model_Check.gpkg",
        "package/*_Model_Check.qgz",
        "package/*_Model_Check_Sources.csv",
        "package/*_Model_Check_Index.json",
    ),
)
