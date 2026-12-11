"""``radiometrics.process``: a drone gamma-ray campaign from recordings to levelled grids."""

from __future__ import annotations

from typing import TYPE_CHECKING

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    invocation_parameters,
    read_boundary,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


def _bind(operation: OperationPhase, config, register) -> None:
    from mining_pipeline.core.datasets import raw_guard

    operation.inputs.setdefault(
        "source_roots", [str(path) for path in config.phase11_radiometric_roots]
    )
    if "boundary" not in operation.inputs:
        boundary, dem = raw_guard.registered_support_paths(config, register)
        operation.inputs["boundary"] = str(boundary)
    elif "dem" not in operation.inputs:
        dem = raw_guard.registered_terrain_path(config, register)
    else:
        dem = None
    if dem is not None:
        operation.inputs.setdefault("dem", str(dem))


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
    from mining_pipeline.engine.workflows import radiometrics

    cfg = ctx.config
    params = invocation_parameters(operation)
    settings = RadiometricSettings(**params.pop("settings", {}))
    if params:
        raise ValueError(f"radiometrics.process takes only settings, not {sorted(params)}")
    return radiometrics.process_campaign(
        tuple(operation.paths("source_roots")),
        output,
        project_name=cfg.project.name,
        data_prefix=cfg.data_prefix,
        target_epsg=cfg.target_epsg,
        boundary=read_boundary(operation),
        dem_path=operation.path("dem", optional=True),
        run_id=ctx.run_id,
        cache_root=cfg.cache_root / "radiometrics",
        settings=settings,
    )


OPERATION = ScientificOperation(
    id="radiometrics.process",
    phase_id="11",
    run=_run,
    input_keys=("source_roots", "boundary", "dem"),
    bind=_bind,
    # The registered ground terrain is chosen by the products the terrain profiles name.
    methodology=("terrain_profiles.json",),
    required_outputs=("*_Phase11_Radiometric_Ingest.json",),
)
