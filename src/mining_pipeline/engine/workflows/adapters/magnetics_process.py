"""``magnetics.process``: a magnetic campaign from raw readings to grids, inversions and bodies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from mining_pipeline.engine.workflows.operation_support import (
    IP_SECTION_STANDARD,
    ScientificOperation,
    invocation_parameters,
    ip_refinements,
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


#: Where the standard of a licence's magnetic inversions is declared, as exceptions name it.
STANDARD_PATH = "magnetic_survey.inversion_settings"


def _settings(config, parameters: dict) -> tuple[dict[str, Any], dict[str, str]]:
    """The campaign settings of one invocation, and the reasons for its departures from the
    licence's standard: the invocation's ``settings`` laid over the licence's
    ``magnetic_survey.inversion_settings`` (``config.standard_settings``), then the licence's
    facts and per-kind standard, which an invocation never sets."""

    from mining_pipeline.config import MagneticSurveyConfig, standard_settings
    from mining_pipeline.core.magnetics.contracts import NOT_PER_KIND

    survey = config.magnetic_survey
    own = dict(parameters.get("settings") or {})
    facts = sorted((set(MagneticSurveyConfig.model_fields) | NOT_PER_KIND) & set(own))
    facts = [name for name in facts if name != "target_epsg"]
    if facts:
        raise ValueError(
            f"{', '.join(facts)} belong to the licence and are declared in the "
            "area config's magnetic_survey, not in an invocation"
        )
    per_kind = sorted(set(own) & (set(survey.ground_settings) | set(survey.airborne_settings)))
    if per_kind:
        raise ValueError(
            f"{', '.join(per_kind)} differ by kind of survey and are set in the area config's "
            "magnetic_survey.ground_settings or airborne_settings, with a standard exception"
        )
    exceptions = dict(parameters.get("standard_exceptions") or {})
    # The IP sections a campaign inverts itself depart from the licence's IP standard, whose
    # exceptions their own settings check (``ip_refinements``); any other name is refused.
    elsewhere = sorted(
        name
        for name in exceptions
        if not str(name).startswith((f"{STANDARD_PATH}.", f"{IP_SECTION_STANDARD}."))
    )
    if elsewhere:
        raise ValueError(f"standard_exceptions name values no magnetic run sets: {elsewhere}")
    settings, used = standard_settings(
        survey.inversion_settings,
        own,
        {k: v for k, v in exceptions.items() if str(k).startswith(f"{STANDARD_PATH}.")},
        path=STANDARD_PATH,
    )
    licence = {
        path: reason
        for path, reason in config.standard_exceptions.items()
        if path.startswith("magnetic_survey.")
    }
    settings.update(survey.campaign_settings())
    settings["standard_exceptions"] = {**licence, **used}
    return settings, used


def inversion_areas(operation: OperationPhase, parameters: dict, epsg: int):
    """The declared inversion areas (``products.sheet_package.AreaOutline``: name, path, layer,
    feature), each as its name and polygon in the project CRS."""

    from mining_pipeline.core.spatial.vector_io import read_layer_in
    from mining_pipeline.products.sheet_package import AreaOutline

    areas = [AreaOutline.model_validate(item) for item in parameters.get("inversion_areas") or ()]
    names = [area.name for area in areas]
    if len(set(names)) != len(names):
        raise ValueError(f"inversion areas need distinct names: {names}")
    return tuple(
        (
            area.name,
            read_layer_in(
                resolve_path(area.path, operation.spec_path.parent),
                area.layer,
                epsg,
                feature=area.feature,
            ).geometry.union_all(),
        )
        for area in areas
    )


def _bind(operation: OperationPhase, config, register) -> None:
    from mining_pipeline.core.magnetics import acquisition, processing

    # Checked here, while the operation is bound, so a misplaced declaration or an unexplained
    # departure from the licence's standard starts no run.
    parameters = invocation_parameters(operation)
    settings, _used = _settings(config, parameters)
    inversion_areas(operation, parameters, config.target_epsg)
    operation.inputs.setdefault("source_roots", list(config.phase11_magnetic_roots))
    if any(key not in operation.inputs for key in ("boundary", "dem")):
        boundary, dem = processing.resolve_registered_support_paths(config, register)
        operation.inputs.setdefault("boundary", boundary)
        operation.inputs.setdefault("dem", dem)
    roots = tuple(operation.paths("source_roots"))
    if roots and all(path.is_dir() for path in roots):
        inputs = acquisition.discover_campaign(
            roots, not_acquisition=settings.get("not_acquisition", ())
        )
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
    # The areas decide which readings each model is fitted to, so the run binds their files.
    for item in invocation_parameters(operation).get("inversion_areas") or ():
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            yield "inversion_area", resolve_path(item["path"], operation.spec_path.parent)


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    import geopandas

    from mining_pipeline.core.ip.contracts import section_settings
    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.engine.workflows import magnetics

    cfg = ctx.config
    params = invocation_parameters(operation)
    settings, _used = _settings(cfg, params)
    section, _volume, ip_used = ip_refinements(
        cfg.ip_survey,
        ip_section_overrides(params, "ip_section_settings"),
        None,
        {
            name: reason
            for name, reason in (params.get("standard_exceptions") or {}).items()
            if str(name).startswith(f"{IP_SECTION_STANDARD}.")
        },
    )
    settings["standard_exceptions"] = {**settings["standard_exceptions"], **ip_used}
    areas = inversion_areas(operation, params, cfg.target_epsg)
    for key in ("settings", "standard_exceptions", "inversion_areas"):
        params.pop(key, None)
    if settings.get("inversion_sensitivity_directory") is not None:
        settings["inversion_sensitivity_directory"] = resolve_path(
            settings["inversion_sensitivity_directory"], operation.spec_path.parent
        )
    settings.setdefault("target_epsg", cfg.target_epsg)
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
    return magnetics.process_campaign(
        **common,
        atlas_context=atlas_context(operation),
        cache_root=cfg.cache_root / "magnetics",
        settings=CampaignSettings(**settings),
        ip_station_options=params.pop("ip_station_options", cfg.ip_survey.station_options()),
        ip_section_settings=section_settings(section or {}),
        ip_delivery=operation.path("ip_delivery", optional=True),
        drill_spec=operation.path("drill_spec", optional=True),
        inversion_areas=areas,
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
    # The registered ground terrain is chosen by the products the terrain profiles name.
    methodology=("terrain_profiles.json",),
)
