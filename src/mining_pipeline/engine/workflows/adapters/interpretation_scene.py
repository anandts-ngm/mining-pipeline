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

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.engine.workflows import interpretation_scene

    refuse_parameters(operation, "3-D view settings belong in the native source_spec")
    return interpretation_scene.execute(
        native_path(operation),
        output,
        database_run=operation.path("database_run", optional=True),
        magnetics_runs=operation.paths("magnetics_runs"),
        ip_runs=operation.paths("ip_runs"),
        ip_volume_runs=operation.paths("ip_volume_runs"),
        assay_run=operation.path("assay_run", optional=True),
        pxrf_run=operation.path("pxrf_run", optional=True),
        model_check_run=operation.path("model_check_run", optional=True),
        drill_specs=operation.paths("drill_specs"),
        historical_spec=operation.path("historical_spec", optional=True),
        trenches=operation.path("trenches", optional=True),
        trench_tables=operation.paths("trench_tables"),
        satellite_run=operation.path("satellite_run", optional=True),
        mineral_systems_run=operation.path("mineral_systems_run", optional=True),
        zonation_run=operation.path("zonation_run", optional=True),
        drill_runs=operation.paths("drill_runs"),
        hole_value_runs=operation.paths("hole_value_runs"),
        deposit_hypotheses_run=operation.path("deposit_hypotheses_run", optional=True),
        deposit_maps_run=operation.path("deposit_maps_run", optional=True),
        run_id=ctx.run_id,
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
    # The register of record and every file its placements' drill specifications place its
    # holes by.
    historical = operation.path("historical_spec", optional=True)
    if historical is not None:
        from mining_pipeline.core.drilling.historical_check import (
            historical_sources,
            register_of_record,
        )

        for source in historical_sources(register_of_record(historical), historical.parent):
            yield "historical_spec source", source
    # Each drill run's collar slope is read from the terrain its collars stand on, and the rigs
    # the hole sketch reads a sketched hole against from the equipment file it read.
    from mining_pipeline.products.scene_sites import rule_paths, surface_paths

    for run in operation.paths("drill_runs"):
        for source in surface_paths(run):
            yield "drill_runs terrain", source
        for source in rule_paths(run):
            yield "drill_runs equipment", source
    # A database's core pXRF is drawn on the methodology's element scales, whose upper anchors
    # are read from the grade-tonnage models.
    if operation.path("database_run", optional=True) is not None:
        from mining_pipeline.core import methodology

        for name in (methodology.ELEMENT_SCALES, methodology.GRADE_TONNAGE_MODELS):
            yield "element scales", methodology.methodology_resource_path(name)


OPERATION = ScientificOperation(
    id="interpretation.scene",
    phase_id="11",
    run=_run,
    input_keys=(
        "database_run",
        "magnetics_runs",
        "ip_runs",
        "ip_volume_runs",
        "assay_run",
        "pxrf_run",
        "model_check_run",
        "drill_specs",
        "historical_spec",
        "trenches",
        "trench_tables",
        "satellite_run",
        "mineral_systems_run",
        "zonation_run",
        "drill_runs",
        "hole_value_runs",
        "deposit_hypotheses_run",
        "deposit_maps_run",
    ),
    run_folder_inputs=(
        "database_run",
        "magnetics_runs",
        "ip_runs",
        "ip_volume_runs",
        "assay_run",
        "pxrf_run",
        "model_check_run",
        "satellite_run",
        "mineral_systems_run",
        "zonation_run",
        "drill_runs",
        "hole_value_runs",
        "deposit_hypotheses_run",
        "deposit_maps_run",
    ),
    native_spec=True,
    native_keys=frozenset(
        {
            "standard_exceptions",
            "project",
            "epsg",
            "terrain",
            "boundary",
            "areas",
            "geology",
            "elements",
            "margin_m",
            "terrain_cells",
            "magnetic_shells",
            "title",
            "focus_area",
            "translations",
            "trench_logs",
            "trench_dimensions",
            "hidden_runs",
            "solid_cut",
        }
    ),  # fmt: skip
    native_sources=_sources,
    required_outputs=("*_3D_View.html", "*.omf", "Scene_Facts.json"),
    extra_inputs=_extra_inputs,
)
