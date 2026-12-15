"""``interpretation.mineral-systems``: where declared mineral systems' assemblages show."""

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
    from mining_pipeline.engine.workflows import mineral_systems

    refuse_parameters(operation, "mineral-system settings belong in the native source_spec")
    return mineral_systems.execute(
        native_path(operation),
        output,
        satellite_run=operation.path("satellite_run", optional=True),
        geology_run=operation.path("geology_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import mineral_systems

    return mineral_systems.source_paths(spec, base)


OPERATION = ScientificOperation(
    id="interpretation.mineral-systems",
    phase_id="02",
    run=_run,
    input_keys=("satellite_run", "geology_run"),
    run_folder_inputs=("satellite_run", "geology_run"),
    native_spec=True,
    native_keys=frozenset(
        {
            "standard_exceptions",
            "project",
            "epsg",
            "boundary",
            "library",
            "systems",
            "resolution_m",
            "percentile",
            "minimum_polygon_area_m2",
            "minimum_native_pixels",
            "vegetation_ndvi",
            "minimum_valid_pixels",
            "structures",
            "silica_trend",
            # The alternatives of audit SAT-02, SAT-03, SAT-05 and SAT-06, off by default.
            "pixel_support",
            "indicator_priority",
            "site_radius_m",
            "acquisition_lineage",
            "system_coverage",
            # The package's settings, which a specification written before the package became
            # an operation of its own still holds; the mapping leaves them aside
            # (``mineral_systems.PACKAGE_SETTINGS``).
            "terrain",
            "detail_areas",
            "archive_root",
            "provenance",
        }
    ),
    native_sources=_sources,
    required_outputs=(
        "Mineral_Systems.json",
        "Mineral_Systems.gpkg",
        "systems/*.tif",
        "groups/*.tif",
    ),
)
