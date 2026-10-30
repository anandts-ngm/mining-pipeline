"""``interpretation.sample-elements``: laboratory element values placed at their samples."""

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
    from mining_pipeline.core.interpretation import sample_elements

    return sample_elements.write_element_points(
        operation.path("lab_root"),
        output,
        data_prefix=ctx.config.data_prefix,
        target_epsg=ctx.config.target_epsg,
        location_sources=operation.paths("location_sources"),
        **invocation_parameters(operation),
    )


OPERATION = ScientificOperation(
    id="interpretation.sample-elements",
    phase_id="07",
    run=_run,
    input_keys=("lab_root", "location_sources"),
)
