"""``drilling.core-photos``: a core photo review page."""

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
    from mining_pipeline.engine.workflows import core_logging

    return core_logging.execute(
        operation.path("photo_root"),
        output,
        annotations=operation.path("annotations", optional=True),
        source_manifest=operation.path("source_manifest", optional=True),
        **invocation_parameters(operation),
    )


OPERATION = ScientificOperation(
    id="drilling.core-photos",
    phase_id="11",
    run=_run,
    input_keys=("photo_root", "annotations", "source_manifest"),
)
