"""``interpretation.mineral-systems-package``: a sealed mineral-systems mapping drawn as A4 sheets."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    native_path,
    refuse_parameters,
)
from mining_pipeline.products.model_names import PAGE_METHODOLOGY

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase

#: The operation whose sealed runs the package draws.
MAPPING = "interpretation.mineral-systems"


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.engine.workflows import mineral_systems_package

    refuse_parameters(operation, "mineral-systems package settings belong in the native spec")
    return mineral_systems_package.execute(
        native_path(operation), operation.path("mineral_systems_run"), output
    )


def _bind(operation: OperationPhase, config, register) -> None:
    """Refuse, before anything is read, a ``mineral_systems_run`` that is not a sealed mapping:
    a package drawn from a folder no run sealed could not be traced to the mapping that the
    runs reading it cite."""

    record = operation.sealed_run_inputs.get("mineral_systems_run")
    if not isinstance(record, dict):
        raise ValueError(
            f"mineral_systems_run names {operation.path('mineral_systems_run')}, which is no "
            f"sealed run: the package draws a sealed {MAPPING} run"
        )
    if record.get("workflow") != MAPPING:
        raise ValueError(
            f"mineral_systems_run names run {record.get('run_id')}, a {record.get('workflow')} "
            f"run: the package draws a sealed {MAPPING} run"
        )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import mineral_systems_package

    return mineral_systems_package.source_paths(spec, base)


def _extra_inputs(operation: OperationPhase):
    """The mapped structure files the mapping named, which the package draws."""

    from mining_pipeline.engine.workflows import mineral_systems_package

    for _description, path, _layer in mineral_systems_package.structures(
        operation.path("mineral_systems_run")
    ):
        yield "structures", path


OPERATION = ScientificOperation(
    id="interpretation.mineral-systems-package",
    phase_id="02",
    run=_run,
    input_keys=("mineral_systems_run",),
    run_folder_inputs=("mineral_systems_run",),
    native_spec=True,
    native_keys=frozenset({"terrain", "detail_areas", "archive_root", "provenance"}),
    bind=_bind,
    native_sources=_sources,
    extra_inputs=_extra_inputs,
    methodology=PAGE_METHODOLOGY,
    required_outputs=(
        "package/*_Mineral_Systems.pdf",
        "package/*_Mineral_Systems_Facts.json",
        "package/*_Mineral_Systems.gpkg",
        "package/*_Mineral_Systems.qgz",
        "package/*_Mineral_Systems_Sources.csv",
        "package/*_Mineral_Systems_Index.json",
    ),
)
