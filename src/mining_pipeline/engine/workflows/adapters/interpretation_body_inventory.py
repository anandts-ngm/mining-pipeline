"""``interpretation.body-inventory``: the standard inventory of the inverted bodies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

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
    from mining_pipeline.engine.workflows import body_inventory

    return body_inventory.execute(
        native_path(operation), output, **invocation_parameters(operation)
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import body_inventory

    return body_inventory.source_paths(spec, base)


OPERATION = ScientificOperation(
    id="interpretation.body-inventory",
    phase_id="11",
    run=_run,
    native_spec=True,
    native_keys=frozenset(
        {
            "epsg",
            "geochemistry",
            "hypotheses",
            "ip",
            "magnetics",
            "project",
            "relation",
            "rock_classes",
            "sheets",
        }
    ),
    native_sources=_sources,
    required_outputs=("Body_Inventory.json", "Body_Inventory.csv", "Body_Inventory.gpkg"),
)
