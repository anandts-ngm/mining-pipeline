"""``magnetics.process``: a magnetic campaign from raw readings to grids, inversions and bodies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    invocation_parameters,
    ip_section_overrides,
    read_boundary,
    resolve_path,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


def atlas_context(operation: OperationPhase):
    """The registered exploration context the campaign's maps and scene draw."""

    from mining_pipeline.products import magnetic_maps

    return magnetic_maps.resolve_atlas_context_for_config(operation.config, operation.register)


def _bind(operation: OperationPhase, config, register) -> None:
    from mining_pipeline.core.magnetics import acquisition, processing

    # Refused here, while the operation is bound, so a misplaced declaration starts no run.
    settings = invocation_parameters(operation).get("settings") or {}
    restated = sorted(
        {"base_record_dates", "base_record_dates_basis", "delivered_table_columns"} & set(settings)
    )
    if restated:
        raise ValueError(
            f"{', '.join(restated)} describe the licence's delivered files and are declared in the "
            "area config's magnetic_survey, not in an invocation"
        )
    operation.inputs.setdefault("source_roots", list(config.phase11_magnetic_roots))
    if any(key not in operation.inputs for key in ("boundary", "dem")):
        boundary, dem = processing.resolve_registered_support_paths(config, register)
        operation.inputs.setdefault("boundary", boundary)
        operation.inputs.setdefault("dem", dem)
    roots = tuple(operation.paths("source_roots"))
    if roots and all(path.is_dir() for path in roots):
        inputs = acquisition.discover_campaign(roots)
        if any(path.suffix.casefold() == ".magdata" for path in inputs.survey):
            operation.inputs["converter"] = processing.discover_magarrow_converter(
                operation.path("converter", optional=True)
            )


def _extra_inputs(operation: OperationPhase):
    from mining_pipeline.engine.workflows import drill_targeting
    from mining_pipeline.products import magnetic_maps
    from mining_pipeline.strict_json import load_json

    for path in magnetic_maps.context_dependencies(atlas_context(operation)):
        yield "magnetic_context", path
    drill_spec = operation.path("drill_spec", optional=True)
    if drill_spec is not None and drill_spec.is_file():
        # The run draws these holes, so it binds the collar, log and trench files the
        # specification names as well as the specification itself.
        for path in drill_targeting.hole_source_paths(
            cast(dict[str, Any], load_json(drill_spec)), drill_spec.parent
        ):
            yield "drill_spec source", path


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    import geopandas

    from mining_pipeline.core.ip.contracts import section_settings
    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.engine.workflows import magnetics

    cfg = ctx.config
    params = invocation_parameters(operation)
    settings = dict(params.pop("settings", {}))
    if settings.get("inversion_sensitivity_directory") is not None:
        settings["inversion_sensitivity_directory"] = resolve_path(
            settings["inversion_sensitivity_directory"], operation.spec_path.parent
        )
    settings.setdefault("target_epsg", cfg.target_epsg)
    settings.update(cfg.magnetic_survey.campaign_settings())
    common: dict[str, Any] = {
        "source_root": tuple(operation.paths("source_roots")),
        "output_dir": output,
        "project_name": cfg.project.name,
        "data_prefix": cfg.data_prefix,
        "target_epsg": cfg.target_epsg,
        "boundary": read_boundary(operation),
        "dem_path": operation.path("dem", optional=True),
        "run_id": ctx.run_id,
        "converter_path": operation.path("converter", optional=True),
    }
    targets = operation.path("targets", optional=True)
    if targets:
        common["targets"] = geopandas.read_file(targets)
    overrides = ip_section_overrides(params, "ip_section_settings")
    return magnetics.process_campaign(
        **common,
        atlas_context=atlas_context(operation),
        cache_root=cfg.cache_root / "magnetics",
        settings=CampaignSettings(**settings),
        ip_station_options=params.pop("ip_station_options", cfg.ip_survey.station_options()),
        ip_section_settings=section_settings({**cfg.ip_survey.inversion_settings, **overrides}),
        ip_delivery=operation.path("ip_delivery", optional=True),
        drill_spec=operation.path("drill_spec", optional=True),
        **params,
    )


OPERATION = ScientificOperation(
    id="magnetics.process",
    phase_id="11",
    run=_run,
    input_keys=(
        "source_roots",
        "boundary",
        "dem",
        "converter",
        "targets",
        "ip_delivery",
        "drill_spec",
    ),
    run_folder_inputs=("ip_delivery",),
    bind=_bind,
    extra_inputs=_extra_inputs,
)
