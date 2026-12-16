"""``remote-sensing.process``: satellite scenes into surface evidence and its QGIS view."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    native_object,
    native_path,
    refuse_parameters,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.core.remote_sensing import processing
    from mining_pipeline.products import satellite
    from mining_pipeline.strict_json import load_json

    refuse_parameters(operation, "satellite/terrain processing parameters belong in source_spec")
    cfg = ctx.config
    spec = dict(native_object(operation), run_id=ctx.run_id)
    result = processing.process(spec, output, base=native_path(operation).parent)
    view = spec.get("view", {})
    if not isinstance(view, dict) or set(view) - {"profile", "selection"}:
        raise ValueError("satellite view accepts profile and selection only")
    inventory = cast(dict[str, Any], load_json(output / processing.MANIFEST))
    products = list(processing.load_evidence(output / processing.MANIFEST))
    for product in products:
        matches = [
            row
            for row in inventory.get("area_coverage", [])
            if row["scene_id"] == product["scene_id"] and row["product"] == product["name"]
        ]
        if len(matches) == 1:
            product["area_coverage"] = matches[0]
    result["view"] = satellite.write_project(
        products,
        output,
        target_epsg=int(spec.get("epsg", cfg.target_epsg)),
        base=output,
        title=f"{cfg.project.name} satellite surface evidence",
        profile=view.get("profile", "essentials"),
        selection=view.get("selection"),
    )
    return result


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.core.remote_sensing import processing

    return list(processing.source_paths(spec, base=base))


OPERATION = ScientificOperation(
    id="remote-sensing.process",
    phase_id="02",
    run=_run,
    native_spec=True,
    native_keys=frozenset(
        {
            "project",
            "epsg",
            "boundary",
            "scenes",
            "screening",
            "mosaics",
            "run_id",
            "profile",
            "view",
            "area_id_column",
            "vegetation_ndvi",
            "index_support",
        }
    ),
    native_sources=_sources,
    required_outputs=("Satellite_Evidence.json",),
)
