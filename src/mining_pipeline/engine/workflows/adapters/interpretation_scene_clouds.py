"""``interpretation.scene-clouds``: the drone point clouds a 3-D view draws, thinned for it."""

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
    from mining_pipeline.engine.workflows import scene_clouds

    refuse_parameters(operation, "the clouds' settings belong in the native source_spec")
    return scene_clouds.execute(native_path(operation), output)


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows.scene_clouds import source_paths

    return source_paths(spec, base)


OPERATION = ScientificOperation(
    id="interpretation.scene-clouds",
    phase_id="11",
    run=_run,
    native_spec=True,
    native_keys=frozenset({"standard_exceptions", "manifest", "blocks", "display_spacing_m"}),
    native_sources=_sources,
    required_outputs=("Scene_Clouds.json", "*.positions.npy", "*.colours.npy"),
)
