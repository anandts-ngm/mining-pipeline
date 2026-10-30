"""``drilling.depth``: model intervals drawn along a hole's trajectory."""

from __future__ import annotations

from typing import TYPE_CHECKING

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    invocation_parameters,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.workflows.operations import OperationPhase
    from mining_pipeline.phases.base import RunContext


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.engine.workflows import drill_depth

    return drill_depth.execute(
        operation.path("scene_path"),
        operation.path("dem"),
        output,
        **{key: operation.path(key, optional=True) for key in ("model_profile", "intersections")},
        **invocation_parameters(operation),
    )


OPERATION = ScientificOperation(
    id="drilling.depth",
    phase_id="11",
    run=_run,
    input_keys=("scene_path", "dem", "model_profile", "intersections"),
)
