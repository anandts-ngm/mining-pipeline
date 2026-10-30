"""``drilling.log-scene``: drill logs drawn into a 3-D scene."""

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
    from mining_pipeline.engine.workflows import drill_logs

    return drill_logs.execute(
        operation.path("scene_path"),
        output / "Drill_Logs.html",
        specification=operation.source_spec,
        core_photos=operation.paths("core_photos") or None,
        **invocation_parameters(operation),
    )


OPERATION = ScientificOperation(
    id="drilling.log-scene",
    phase_id="11",
    run=_run,
    input_keys=("scene_path", "core_photos"),
)
