"""``ip.package``: the 2.5-D sections and joint 3-D models of finished IP runs drawn as A4 sheets."""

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
    from mining_pipeline.engine.workflows import ip_package

    refuse_parameters(operation, "IP package settings belong in the native source_spec")
    return ip_package.execute(
        native_path(operation),
        output,
        ip_runs=operation.paths("ip_runs"),
        ip_volume_runs=operation.paths("ip_volume_runs"),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import ip_package

    return ip_package.source_paths(spec, base)


OPERATION = ScientificOperation(
    id="ip.package",
    phase_id="11",
    run=_run,
    input_keys=("ip_runs", "ip_volume_runs"),
    run_folder_inputs=("ip_runs", "ip_volume_runs"),
    native_spec=True,
    native_keys=frozenset(
        {
            "project",
            "epsg",
            "boundary",
            "terrain",
            "detail_areas",
            "geology",
            "archive_root",
            "provenance",
        }
    ),
    native_sources=_sources,
    required_outputs=(
        "package/*_IP_Package.pdf",
        "package/*_IP_Package_Facts.json",
        "package/*_IP_Package.gpkg",
        "package/*_IP_Package.qgz",
        "package/*_IP_Package_Sources.csv",
        "package/*_IP_Package_Index.json",
    ),
)
