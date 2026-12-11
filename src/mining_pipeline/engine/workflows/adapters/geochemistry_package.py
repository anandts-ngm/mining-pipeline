"""``geochemistry.package``: finished pXRF, laboratory and zonation runs drawn as A4 sheets."""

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
    from mining_pipeline.engine.workflows import geochemistry_package

    refuse_parameters(operation, "geochemistry package settings belong in the native source_spec")
    return geochemistry_package.execute(
        native_path(operation),
        output,
        pxrf_run=operation.path("pxrf_run", optional=True),
        assay_run=operation.path("assay_run", optional=True),
        zonation_run=operation.path("zonation_run", optional=True),
        satellite_run=operation.path("satellite_run", optional=True),
        levels_run=operation.path("levels_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows.package_layers import source_paths

    return source_paths(spec, base)


OPERATION = ScientificOperation(
    id="geochemistry.package",
    phase_id="09",
    run=_run,
    input_keys=("pxrf_run", "assay_run", "zonation_run", "satellite_run", "levels_run"),
    run_folder_inputs=("pxrf_run", "assay_run", "zonation_run", "satellite_run", "levels_run"),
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
            "plan_margin_m",
            "archive_root",
            "provenance",
        }
    ),
    native_sources=_sources,
    # The deposit catalogue, with the mineral-systems library it names, gives the element suites the Suites sheet looks for.
    methodology=("deposit_models.json", "mineral_systems.json"),
    required_outputs=(
        "package/*_Geochemistry_Package.pdf",
        "package/*_Geochemistry_Package_Facts.json",
        "package/*_Geochemistry_Package.gpkg",
        "package/*_Geochemistry_Package.qgz",
        "package/*_Geochemistry_Package_Sources.csv",
        "package/*_Geochemistry_Package_Index.json",
    ),
)
