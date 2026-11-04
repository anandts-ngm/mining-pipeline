"""``remote-sensing.review``: one QGIS project over sealed terrain, satellite and geology runs."""

from __future__ import annotations

from typing import TYPE_CHECKING

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    read_boundary,
    refuse_parameters,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


#: Run-folder input, section heading, and the QGIS project each run contributes.
REVIEW_SECTIONS = (
    ("terrain_run", "Terrain", "Terrain_Processing.qgz"),
    ("satellite_run", "Satellite evidence", "Satellite_Evidence.qgz"),
    ("geology_run", "ASTER geological mapping", "Geological_Mapping.qgz"),
)


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.products import qgis_profile, qgis_project

    refuse_parameters(operation, "remote-sensing.review takes its runs as inputs and no parameters")
    cfg = ctx.config
    sections = []
    for key, heading, name in REVIEW_SECTIONS:
        run = operation.path(key, optional=True)
        if run is None:
            continue
        # A sealed run keeps its files under phases/; staging copies are not deliverables.
        folder = run / "phases" if (run / "phases").is_dir() else run
        projects = sorted(folder.rglob(name))
        if not projects:
            raise ValueError(f"{key} {run.name} holds no {name}")
        for project in projects:
            label = heading if len(projects) == 1 else f"{heading} - {project.parent.name}"
            sections.append((label, project))
    if not sections:
        raise ValueError(
            "remote-sensing.review needs at least one of terrain_run, satellite_run, geology_run"
        )
    extent = None
    if operation.path("boundary", optional=True) is not None:
        extent = qgis_project.QgzExtent(
            *(float(value) for value in read_boundary(operation).total_bounds)
        )
    review = qgis_profile.merge_projects(
        sections,
        output / f"{cfg.data_prefix}_Satellite_Review.qgz",
        title=f"{cfg.project.name} - terrain and satellite review",
        epsg=cfg.target_epsg,
        initial_extent=extent,
    )
    return {
        **review,
        "qualification": "Presentation project: layers reference the sealed terrain, satellite "
        "and geological-mapping runs and keep their own styling and qualifications; nothing "
        "was recomputed. Satellite layers are review context; a mineral-system map enters a "
        "drill calculation only as its tested satellite source.",
        "limitations": [
            f"No {key} was supplied."
            for key, _, _ in REVIEW_SECTIONS
            if key not in operation.inputs
        ],
    }


OPERATION = ScientificOperation(
    id="remote-sensing.review",
    phase_id="02",
    run=_run,
    input_keys=("terrain_run", "satellite_run", "geology_run", "boundary"),
    run_folder_inputs=("terrain_run", "satellite_run", "geology_run"),
    required_outputs=("*_Satellite_Review.qgz",),
)
