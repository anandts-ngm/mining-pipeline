"""``pxrf.process``: a surface pXRF campaign into its field screening register."""

from __future__ import annotations

from pathlib import Path as PathType
from typing import TYPE_CHECKING, Any

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    declared_paths,
    native_path,
    refuse_parameters,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


def _campaign(operation: OperationPhase):
    from mining_pipeline.core.geochemistry import pxrf_campaign

    return pxrf_campaign.load_spec(
        native_path(operation), input_root=operation.path("input_root", optional=True)
    )


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.core.geochemistry import pxrf_campaign
    from mining_pipeline.engine.workflows.assay_process import laboratory_results
    from mining_pipeline.products import pxrf

    spec = _campaign(operation)
    refuse_parameters(operation, "pXRF scientific options belong in its typed native source_spec")
    assay_run = operation.path("assay_run", optional=True)
    laboratory = laboratory_results(assay_run) if assay_run is not None else None
    return pxrf.write_delivery(pxrf_campaign.process_campaign(spec, laboratory), output)


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    campaign = _campaign(operation)
    return declared_paths(spec, lambda value: campaign.resolve(PathType(value)))


OPERATION = ScientificOperation(
    id="pxrf.process",
    phase_id="06",
    run=_run,
    input_keys=("input_root", "assay_run"),
    run_folder_inputs=("assay_run",),
    native_spec=True,
    native_sources=_sources,
    required_outputs=("pXRF_Field_Screening_Register.xlsx",),
)
