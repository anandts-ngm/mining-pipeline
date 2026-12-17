"""``interpretation.scene-reissue``: a sealed 3-D view drawn again by today's viewer."""

from __future__ import annotations

from typing import TYPE_CHECKING

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    refuse_parameters,
)
from mining_pipeline.products.model_names import PAGE_METHODOLOGY

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase

#: The operation whose sealed views are drawn again.
SCENE = "interpretation.scene"


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.engine.workflows import scene_reissue

    refuse_parameters(
        operation, "a reissue takes no settings: it draws the sealed view's scene as it is"
    )
    return scene_reissue.execute(operation.path("scene_run"), output)


def _bind(operation: OperationPhase, config, register) -> None:
    """Refuse, before anything is read, a ``scene_run`` that is not a sealed view: a page drawn
    from a folder no run sealed could not be traced to the run that built its scene, and a
    reissue is drawn from the view whose scene it holds, never from another reissue."""

    record = operation.sealed_run_inputs.get("scene_run")
    if not isinstance(record, dict):
        raise ValueError(
            f"scene_run names {operation.path('scene_run')}, which is no sealed run: a view is "
            f"drawn again from a sealed {SCENE} run"
        )
    if record.get("workflow") != SCENE:
        raise ValueError(
            f"scene_run names run {record.get('run_id')}, a {record.get('workflow')} run: a "
            f"view is drawn again from the sealed {SCENE} run that built its scene"
        )


OPERATION = ScientificOperation(
    id="interpretation.scene-reissue",
    phase_id="11",
    run=_run,
    input_keys=("scene_run",),
    run_folder_inputs=("scene_run",),
    bind=_bind,
    methodology=PAGE_METHODOLOGY,
    required_outputs=("*_3D_View.html", "Scene_Reissue.json"),
)
