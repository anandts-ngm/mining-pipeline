"""``interpretation.geological-mapping``: ASTER geological mapping of declared scenes."""

from __future__ import annotations

from typing import TYPE_CHECKING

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
    from mining_pipeline.engine.workflows import geological_mapping

    return geological_mapping.execute(
        native_path(operation), output, **invocation_parameters(operation)
    )


OPERATION = ScientificOperation(
    id="interpretation.geological-mapping",
    phase_id="02",
    run=_run,
    native_spec=True,
    native_keys=frozenset(
        {
            "analysis_boundary",
            "boundary",
            "epsg",
            "geological_mapping",
            "minimum_polygon_area_m2",
            "output_profile",
            "project",
            "scenes",
            "spectral_percentile",
            "vegetation_ndvi",
        }
    ),
)
