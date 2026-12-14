"""``ip.process``: DC/IP lines from raw readings to 2.5-D sections and the optional volume.

The lines are discovered under ``source_roots`` (the area's ``paths.phase11_ip_source``), or
declared one by one in the native specification (``core/ip/declared_lines.py``) when the
survey's files do not follow the discovered layout.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    clone_input,
    invocation_parameters,
    ip_refinements,
    ip_section_overrides,
    resolve_path,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


def _bind(operation: OperationPhase, config, register) -> None:
    if operation.source_spec is None:
        operation.inputs.setdefault("source_roots", list(config.phase11_ip_roots))


def _native_sources(operation: OperationPhase, spec, base: Path):
    from mining_pipeline.core.ip.declared_lines import source_paths

    return source_paths(spec, base)


def _extra_inputs(operation: OperationPhase):
    from mining_pipeline.core.magnetics import processing

    for path in processing.resolve_registered_support_paths(operation.config, operation.register):
        if path is not None:
            yield "registered_support", path


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.core.ip import campaign, contracts
    from mining_pipeline.core.ip.declared_lines import declared_deliveries, source_paths
    from mining_pipeline.products import ip

    cfg = ctx.config
    params = invocation_parameters(operation)
    previous = operation.path("previous_delivery", optional=True)
    if previous is not None:
        # Only numerical checkpoints cross runs; prior interpreted products retain
        # their original source/parameter identity in the previous sealed delivery.
        clone_input(operation, previous / ".ip_cache", output / ".ip_cache")
    roots = tuple(operation.paths("source_roots"))
    deliveries = None
    if operation.source_spec is not None:
        if roots:
            raise ValueError("ip.process reads declared lines or source_roots, not both")
        spec, base = operation.native_specification(), operation.source_spec.parent
        deliveries = declared_deliveries(spec, base)
        roots = tuple(source_paths(spec, base))
    # An explicit null still disables the sections or the volume. Both start from the
    # declared common controls, the volume from the licence's 3-D standard laid over them, and
    # a run departs from either only with a reason it records.
    own_section = (
        None
        if "section_settings" in params and params["section_settings"] is None
        else ip_section_overrides(params, "settings", "section_settings")
    )
    params.pop("section_settings", None)
    own_volume = params.pop("volume_settings", {})
    section, volume, exceptions = ip_refinements(
        cfg.ip_survey,
        own_section,
        None if own_volume is None else dict(own_volume),
        params.pop("standard_exceptions", None) or {},
    )
    if volume is not None and volume.get("sensitivity_directory") is not None:
        volume["sensitivity_directory"] = resolve_path(
            volume["sensitivity_directory"], operation.spec_path.parent
        )
    result = campaign.process(
        roots,
        output,
        cfg=cfg,
        register=ctx.register,
        section_settings=contracts.section_settings(section) if section is not None else None,
        volume_settings=contracts.Settings3D(**volume) if volume is not None else None,
        deliveries=deliveries,
        **params,
    )
    ip.write_delivery(
        output,
        prefix=cfg.data_prefix,
        project_name=cfg.project.name,
        epsg=cfg.target_epsg,
        support=result.support,
        sections=result.sections,
        volume=result.volume,
    )
    campaign.write_run_inventory(output, cfg.data_prefix, roots=roots, dem_path=result.dem_path)
    return {
        "standard_exceptions": exceptions,
        "fit_status": result.fit_status,
        "terrain_source": str(result.dem_path)
        if result.dem_path
        else "surveyed station elevations, interpolated",
    }


OPERATION = ScientificOperation(
    id="ip.process",
    phase_id="11",
    run=_run,
    input_keys=("source_roots", "previous_delivery"),
    run_folder_inputs=("previous_delivery",),
    # The specification is optional, so its keys are checked by its model
    # (``declared_lines.LineSpec`` forbids any it does not read) when its files are bound.
    native_sources=_native_sources,
    bind=_bind,
    extra_inputs=_extra_inputs,
    # The registered ground terrain is chosen by the products the terrain profiles name.
    methodology=("terrain_profiles.json",),
)
