"""What a magnetic campaign draws beside its field: Euler depths, the geological model, the IP
lines and their sections, delivered vectors and drill holes.

Each reader takes the campaign's frame and writes its own layers beside the campaign's; the
campaign (``engine/workflows/magnetics.py``) decides which it needs and passes the results to
its maps, sections and scene. Nothing here is scored.
"""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.core.drilling import hole_support
from mining_pipeline.core.geology import geological_model
from mining_pipeline.core.interpretation import delivered_vectors
from mining_pipeline.core.ip import survey as ip_survey
from mining_pipeline.core.ip import workflow as ip_workflow
from mining_pipeline.core.ip.contracts import InversionSettings, section_settings
from mining_pipeline.core.magnetics import anomalies, bodies
from mining_pipeline.core.magnetics import euler as euler_depths
from mining_pipeline.core.magnetics import sections as model_sections
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.terrain.terrain_sampling import terrain_sampler
from mining_pipeline.products import magnetic_maps


def euler_support(
    grids,
    transform,
    output_dir,
    *,
    data_prefix,
    target_epsg,
    plane_elevation_m,
    terrain_of,
    settings,
    state,
):
    """Euler deconvolution of the residual grid, written beside the campaign.

    Returns the solution cloud and its GeoPackage, or ``(None, None)`` when no window solved.
    """

    if "residual_tmi" not in grids:
        return None, None
    eastings, northings = anomalies.grid_axes(grids["residual_tmi"].shape, transform)
    frame = euler_depths.solutions_for_grids(
        grids,
        eastings,
        northings,
        plane_elevation_m=plane_elevation_m,
        terrain_of=terrain_of,
        structural_indices=settings.euler_structural_indices,
        window_cells=settings.euler_window_cells,
    )
    state.metrics["euler_solutions"] = int(len(frame))
    state.metrics["euler_solutions_without_ground"] = int(
        frame.attrs.get("solutions_without_ground", 0)
    )
    if not len(frame):
        return None, None
    for index, group in frame.groupby("structural_index"):
        state.metrics[f"euler_si{int(index)}_solutions"] = int(len(group))
        state.metrics[f"euler_si{int(index)}_median_depth_m"] = float(
            group["depth_below_ground_m"].median()
        )
    path = euler_depths.write_euler_solutions(output_dir, data_prefix, target_epsg, frame)
    return euler_depths.load_euler_solutions(output_dir, data_prefix), path


def section_outputs(output_dir, data_prefix) -> tuple[Path, ...]:
    """The model-section line files the atlas wrote, when it planned any."""

    return tuple(
        path
        for path in (
            Path(output_dir) / f"{data_prefix}{model_sections.SECTIONS_SUFFIX}.gpkg",
            Path(output_dir) / f"{data_prefix}{model_sections.SECTIONS_SUFFIX}.json",
        )
        if path.is_file()
    )


def geological_model_support(
    atlas_context,
    output_dir,
    *,
    data_prefix,
    target_epsg,
    extent_xy,
    terrain_of,
    dem_path,
    state,
    settings=None,
    drill_holes=None,
):
    """The GemPy geological model of the block for the scene and the geological sections.

    It is built from ``settings.scene_geology_map`` when one is declared, otherwise from the
    largest registered polygon layer with a unit-code column; ``settings.scene_geology``
    turns it off. The logs of ``drill_holes`` pin its cover and check its bedrock, as they do
    in ``drilling.calculate``.
    """

    from mining_pipeline.core.geology import drill_ensemble

    if settings is not None and not settings.scene_geology:
        state.gaps.append("geological model not built: scene_geology is off for this run")
        return None
    declared = getattr(settings, "scene_geology_map", None)
    if declared is not None:
        xmin, ymin, xmax, ymax = (float(v) for v in extent_xy)
        geology = drill_ensemble.map_frame(
            declared,
            (xmin - 2000.0, ymin - 2000.0, xmax + 2000.0, ymax + 2000.0),
            epsg=target_epsg,
            resolve=Path,
            notes=state.gaps,
        )
        if len(geology):
            # Beyond the map's reach the model would only extrapolate its units, so it is
            # built over the mapped ground and drawn there.
            extent_xy = drill_ensemble.supported_extent(geology, (xmin, ymin, xmax, ymax))
    else:
        geology = magnetic_maps.geology_frame(atlas_context)
    if geology is None:
        return None
    try:
        model = geological_model.build_geological_model(
            geology.to_crs(epsg=target_epsg) if geology.crs is not None else geology,
            output_dir,
            data_prefix=data_prefix,
            target_epsg=target_epsg,
            extent_xy=extent_xy,
            terrain_of=terrain_of,
            dem_path=dem_path,
            historical=(
                drill_ensemble.model_drill_logs(
                    drill_holes.evidence, terrain=terrain_of, epsg=target_epsg
                )
                if drill_holes is not None
                else None
            ),
        )
    except ValueError as exc:
        # The model is support for the scene and sections, so a map it cannot be built from is
        # a recorded gap; any other failure is a defect and stops the campaign.
        state.gaps.append(f"geological model not built: {exc}")
        return None
    if model is not None:
        state.metrics["geomodel_units"] = len(model.units)
        state.metrics["geomodel_drill_agree"] = model.manifest["drill_check"]["agree"]
        state.metrics["geomodel_drill_disagree"] = model.manifest["drill_check"]["disagree"]
    return model


def ip_section_terrain(
    dem_path: Path | None,
    *,
    epsg: int,
    vertical_offset_m: float = 0.0,
    vertical_offset_basis: str = "",
):
    """The terrain a 2.5-D IP section is meshed on inside a magnetic campaign, and its record.

    The sections share the campaign's DEM and its vertical offset, so the electrical and magnetic
    models stand on one surface. Off the DEM the sampler returns no value and the inversion keeps
    each line's surveyed station heights, never a stand-in elevation.
    """

    if dem_path is None or not Path(dem_path).is_file():
        return None, "surveyed station elevations along each line; no DEM was supplied"
    offset = float(vertical_offset_m or 0.0)
    terrain = terrain_sampler(
        Path(dem_path), epsg=epsg, fallback_elevation=float("nan"), vertical_offset_m=offset
    )
    return terrain, (
        f"{Path(dem_path).name} {offset:+g} m campaign vertical offset"
        + (f" ({vertical_offset_basis})" if vertical_offset_basis else "")
        + "; surveyed station elevations where the DEM has no value"
    )


def ip_inversion_support(
    ip_support,
    output_dir,
    *,
    data_prefix,
    target_epsg,
    state,
    dem_path: Path | None = None,
    vertical_offset_m: float = 0.0,
    vertical_offset_basis: str = "",
    existing: Path | None = None,
    settings: InversionSettings | None = None,
):
    """The DC/IP sections for the campaign: an existing inversion reused, or the lines inverted.

    ``existing`` is a finished IP delivery (an ``ip.process`` run) whose section collection is
    copied in unchanged, so the campaign reports the model that was actually accepted rather
    than a second inversion of the same readings with other settings. Without it the lines are
    inverted with ``settings``, which the caller resolves from the same project declaration
    ``ip.process`` uses.
    """

    if existing is not None:
        support = _reuse_ip_inversion(Path(existing), Path(output_dir), data_prefix)
        state.metrics["ip_inversion_source"] = f"existing IP delivery {Path(existing)}"
    else:
        if ip_support is None:
            return None
        terrain, terrain_source = ip_section_terrain(
            dem_path,
            epsg=target_epsg,
            vertical_offset_m=vertical_offset_m,
            vertical_offset_basis=vertical_offset_basis,
        )
        state.metrics["ip_terrain_source"] = terrain_source
        support = ip_workflow.invert_delivered_lines(
            ip_support,
            output_dir,
            data_prefix=data_prefix,
            target_epsg=target_epsg,
            settings=settings if settings is not None else section_settings({}),
            terrain_of=terrain,
            terrain_source=terrain_source,
        )
        if support is not None:
            state.metrics["ip_inversion_source"] = "inverted in this campaign"
    if support is None:
        return None
    state.metrics["ip_inverted_lines"] = len(support.lines)
    for line in support.lines:
        line_key = line.line_id.replace("-", "_")
        state.metrics[f"ip_{line_key}_dc_normalised_rms"] = line.metadata["dc"]["normalised_rms"]
        state.metrics[f"ip_{line_key}_ip_normalised_rms"] = line.metadata["ip"]["normalised_rms"]
        state.metrics[f"ip_{line_key}_chargeable_zones"] = int(len(line.zones))
        state.metrics[f"ip_{line_key}_terrain_source"] = str(
            line.metadata.get("terrain_source", "unrecorded")
        )
    return support


def _reuse_ip_inversion(existing: Path, output_dir: Path, data_prefix: str):
    """Copy a finished section collection into the campaign folder and read it back from there."""

    import shutil

    found = ip_workflow.load_ip_inversion(existing, data_prefix)
    if found is None:
        raise MagneticCampaignError(f"no IP inversion for {data_prefix} under {existing}")
    for path in found.outputs:
        destination = output_dir / Path(path).resolve().relative_to(existing.resolve())
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
    reused = ip_workflow.load_ip_inversion(output_dir, data_prefix)
    if reused is None:
        raise MagneticCampaignError(f"the IP inversion copied from {existing} does not verify")
    return reused


def ip_line_support(
    source_root, output_dir, *, data_prefix, target_epsg, boundary, state, station_options=None
):
    """Delivered IP lines found beside the magnetics become portable support in the same folder.

    The atlas and the QGIS project read them back from there, and the manifest counts them; the
    inversion arrives as pictures, which is a gap the campaign records rather than a product.
    """

    support = ip_survey.build_ip_line_support(
        source_root,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        boundary=boundary,
        **(station_options or {}),
    )
    if support is not None:
        state.metrics["ip_lines"] = support.line_count
        state.metrics["ip_delivered_model_blocks"] = support.block_count
        state.gaps.append(
            "Contractor IP inversion delivered as images and a block table only; the pipeline "
            "inverts the raw readings itself (provisional), no accepted model export"
        )
    return support


def delivered_support(source_root, output_dir, *, data_prefix, target_epsg, state, exclude=()):
    """Interpretation GeoPackages delivered beside the survey become a portable copy in the folder.

    The scene draws their outlines and the project lists their layers; the campaign counts them
    but scores nothing from them. ``exclude`` are files read as something else, the drilling
    specification's hole and trench inputs.
    """

    support = delivered_vectors.build_delivered_vector_support(
        source_root, output_dir, data_prefix=data_prefix, target_epsg=target_epsg, exclude=exclude
    )
    if support is not None:
        state.metrics["delivered_vector_layers"] = len(support.layers)
        state.metrics["delivered_vector_features"] = support.feature_count
    return support


def drill_spec_sources(drill_spec: Path | None, target_epsg: int) -> tuple[Path, ...]:
    """The hole and trench files a drilling specification reads, checked before any processing."""

    if drill_spec is None:
        return ()
    from mining_pipeline.engine.workflows.drill_targeting import hole_source_paths

    try:
        spec = hole_support.load_specification(Path(drill_spec), epsg=target_epsg)
    except ValueError as exc:
        raise MagneticCampaignError(str(exc)) from exc
    sources = hole_source_paths(spec, Path(drill_spec).resolve().parent)
    missing = [str(path) for path in sources if not path.is_file()]
    if missing:
        raise MagneticCampaignError(f"drill_spec inputs are missing: {missing}")
    return tuple(sources)


def drill_hole_support(
    drill_spec, sources, output_dir, *, data_prefix, target_epsg, extent_xy, terrain_of, state
):
    """The drilling specification's holes inside the campaign extent, written beside it.

    Counted in the metrics and drawn in the scene, the sheets and the project; scored nowhere.
    """

    if drill_spec is None:
        return None
    notes: list[str] = []
    support = hole_support.read_drill_holes(
        Path(drill_spec), epsg=target_epsg, bounds=extent_xy, terrain=terrain_of, notes=notes
    )
    support = hole_support.write_drill_hole_package(
        support, Path(output_dir), data_prefix, sources=sources
    )
    summary = support.summary()
    state.metrics["drill_holes_historical"] = summary["historical"]
    state.metrics["drill_holes_recent"] = summary["recent"]
    state.metrics["drill_trenches"] = summary["trenches"]
    state.gaps.extend(f"Drill holes: {note}" for note in notes)
    return support


def write_model_sections(output_dir, prefix, epsg, ip_support, count):
    parts = bodies.load_parts(output_dir)
    section_lines = model_sections.plan_sections(
        parts, ip_support.lines if ip_support is not None else None, count=count
    )
    if section_lines:
        model_sections.write_sections(output_dir, prefix, epsg, section_lines)
    return section_lines
