"""``assays.process``: the laboratory populations of an assay specification, judged and fenced."""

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
    from mining_pipeline.engine.workflows import assay_process

    refuse_parameters(operation, "assay settings belong in the typed native source_spec")
    return assay_process.execute(
        native_path(operation),
        output,
        input_root=operation.path("input_root", optional=True),
        pxrf_run=operation.path("pxrf_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.core.geochemistry.assay_populations import (
        assay_source_paths,
        load_assay_spec,
    )

    loaded = load_assay_spec(
        native_path(operation), input_root=operation.path("input_root", optional=True)
    )
    return assay_source_paths(loaded, [population.id for population in loaded.populations])


OPERATION = ScientificOperation(
    id="assays.process",
    phase_id="09",
    run=_run,
    input_keys=("input_root", "pxrf_run"),
    run_folder_inputs=("pxrf_run",),
    native_spec=True,
    native_sources=_sources,
    required_outputs=("Assay_Observations.csv", "Assay_Fences.csv", "Assay_Summary.json"),
)
