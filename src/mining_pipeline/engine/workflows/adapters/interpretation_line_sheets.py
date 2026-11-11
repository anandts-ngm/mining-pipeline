"""``interpretation.line-sheets``: one A4 sheet per DC/IP line stacking, on the line's chainage,
the geology, soils, magnetics, DC/IP sections, drill traces and deposit-hypothesis bodies its
finished runs hold under it."""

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
    from mining_pipeline.engine.workflows import line_sheets

    refuse_parameters(operation, "line-sheet settings belong in the native source_spec")
    return line_sheets.execute(
        native_path(operation),
        output,
        ip_runs=operation.paths("ip_runs"),
        ip_volume_runs=operation.paths("ip_volume_runs"),
        magnetic_runs=operation.paths("magnetic_runs"),
        assay_runs=operation.paths("assay_runs"),
        pxrf_runs=operation.paths("pxrf_runs"),
        geology_run=operation.path("geology_run", optional=True),
        database_run=operation.path("database_run", optional=True),
        hypotheses_run=operation.path("hypotheses_run", optional=True),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import line_sheets

    return line_sheets.source_paths(spec, base)


INPUTS = (
    "ip_runs",
    "ip_volume_runs",
    "magnetic_runs",
    "assay_runs",
    "pxrf_runs",
    "geology_run",
    "database_run",
    "hypotheses_run",
)

OPERATION = ScientificOperation(
    id="interpretation.line-sheets",
    phase_id="11",
    run=_run,
    input_keys=INPUTS,
    run_folder_inputs=INPUTS,
    native_spec=True,
    native_keys=frozenset(
        {
            "project",
            "epsg",
            "boundary",
            "detail_areas",
            "lines",
            "corridor",
            "depth_m",
            "hypotheses",
            "soils",
            "magnetic_model",
            "geology",
            "archive_root",
            "provenance",
        }
    ),
    native_sources=_sources,
    required_outputs=(
        "package/*_Line_Sheets.pdf",
        "package/*_Line_Sheets_Facts.json",
        "package/*_Line_Sheets.gpkg",
        "package/*_Line_Sheets.qgz",
        "package/*_Line_Sheets_Sources.csv",
        "package/*_Line_Sheets_Index.json",
        "package/tables/lines.csv",
    ),
)
