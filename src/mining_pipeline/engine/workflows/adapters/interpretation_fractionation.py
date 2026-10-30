"""``interpretation.fractionation``: intrusion fractionation screened from laboratory data."""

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
    from mining_pipeline.core.interpretation import fractionation

    return fractionation.write_fractionation_screen(
        operation.path("lab_root"),
        output,
        data_prefix=ctx.config.data_prefix,
        samples=operation.path("samples", optional=True),
        **invocation_parameters(operation),
    )


OPERATION = ScientificOperation(
    id="interpretation.fractionation",
    phase_id="07",
    run=_run,
    input_keys=("lab_root", "samples"),
)
