"""``interpretation.scene``: the sealed runs of a licence in one offline 3-D view."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    native_path,
    refuse_parameters,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.workflows.operations import OperationPhase
    from mining_pipeline.phases.base import RunContext


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.engine.workflows import interpretation_scene

    refuse_parameters(operation, "3-D view settings belong in the native source_spec")
    return interpretation_scene.execute(
        native_path(operation),
        output,
        database_run=operation.path("database_run", optional=True),
        magnetics_runs=operation.paths("magnetics_runs"),
        ip_runs=operation.paths("ip_runs"),
        ip_volume_run=operation.path("ip_volume_run", optional=True),
        assay_run=operation.path("assay_run", optional=True),
        pxrf_run=operation.path("pxrf_run", optional=True),
        model_check_run=operation.path("model_check_run", optional=True),
        core_photos=operation.paths("core_photos"),
        drill_specs=operation.paths("drill_specs"),
        trenches=operation.path("trenches", optional=True),
        trench_tables=operation.paths("trench_tables"),
        satellite_run=operation.path("satellite_run", optional=True),
        mineral_systems_run=operation.path("mineral_systems_run", optional=True),
        zonation_run=operation.path("zonation_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows.interpretation_scene import source_paths

    return source_paths(spec, base)


def _extra_inputs(operation: OperationPhase):
    """The files each drilling specification reads to place and log its holes, draw its trenches
    and bound its analysis extent: the view draws them, so the run binds them."""

    from typing import cast

    from mining_pipeline.engine.workflows import drill_targeting
    from mining_pipeline.strict_json import load_json

    for path in operation.paths("drill_specs"):
        spec = cast(dict[str, Any], load_json(path))
        for source in drill_targeting.extent_source_paths(spec, path.parent):
            yield "drill_specs extent", source
        for source in drill_targeting.hole_source_paths(spec, path.parent):
            yield "drill_specs source", source


OPERATION = ScientificOperation(
    id="interpretation.scene",
    phase_id="11",
    run=_run,
    input_keys=(
        "database_run",
        "magnetics_runs",
        "ip_runs",
        "ip_volume_run",
        "assay_run",
        "pxrf_run",
        "model_check_run",
        "core_photos",
        "drill_specs",
        "trenches",
        "trench_tables",
        "satellite_run",
        "mineral_systems_run",
        "zonation_run",
    ),
    run_folder_inputs=(
        "database_run",
        "magnetics_runs",
        "ip_runs",
        "ip_volume_run",
        "assay_run",
        "pxrf_run",
        "model_check_run",
        "satellite_run",
        "mineral_systems_run",
        "zonation_run",
    ),
    native_spec=True,
    native_keys=frozenset(
        {
            "project",
            "epsg",
            "terrain",
            "boundary",
            "areas",
            "elements",
            "margin_m",
            "terrain_cells",
            "title",
            "focus_area",
            "magnetic_doi_threshold",
            "ip_doi_threshold",
            "translations",
        }
    ),  # fmt: skip
    native_sources=_sources,
    required_outputs=("*_3D_View.html", "Scene_Facts.json"),
    extra_inputs=_extra_inputs,
)
