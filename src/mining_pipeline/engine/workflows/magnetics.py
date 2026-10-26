"""End-to-end magnetic campaign workflow and Phase 11 adapter."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from mining_pipeline.core import survey_lines
from mining_pipeline.core.drilling import hole_support
from mining_pipeline.core.geology import geological_model
from mining_pipeline.core.interpretation import delivered_vectors
from mining_pipeline.core.ip import survey as ip_survey
from mining_pipeline.core.ip import workflow as ip_workflow
from mining_pipeline.core.ip.contracts import InversionSettings, section_settings
from mining_pipeline.core.magnetics import (
    acquisition,
    anomalies,
    bodies,
    corrections,
    ground,
    interpretation,
    qaqc,
)
from mining_pipeline.core.magnetics import constraints as constraint_models
from mining_pipeline.core.magnetics import euler as euler_depths
from mining_pipeline.core.magnetics import sections as model_sections
from mining_pipeline.core.magnetics.contracts import (
    CampaignResult,
    CampaignSettings,
    CampaignStage,
    CampaignStatus,
    MagneticCampaignError,
    ProcessingState,
)
from mining_pipeline.products import magnetic_grids, magnetic_maps, magnetic_scene
from mining_pipeline.products import magnetics as products


def process_campaign(
    *,
    source_root,
    output_dir: Path,
    cache_root: Path,
    project_name: str,
    data_prefix: str,
    target_epsg: int,
    boundary,
    dem_path: Path | None,
    run_id: str,
    targets=None,
    converter_path: Path | None = None,
    refresh_exports: bool = False,
    settings: CampaignSettings | None = None,
    induced_magnetization_supported: bool = False,
    atlas_context=None,
    link_external_context: bool = True,
    ip_station_options: dict | None = None,
    ip_delivery: Path | None = None,
    ip_section_settings: InversionSettings | None = None,
    drill_spec: Path | None = None,
) -> CampaignResult:
    """Process a magnetic campaign into ``output_dir``.

    ``ip_delivery`` is a finished IP run whose 2.5-D sections the campaign reuses; without it the
    delivered lines are inverted here on the campaign's terrain with ``ip_section_settings``, the
    project's declared section settings that ``ip.process`` uses too.

    ``drill_spec`` is a ``drilling.calculate`` specification. Its holes inside the campaign
    extent are written to ``<data_prefix>_Drill_Holes.gpkg`` and drawn in the scene, on the map
    and section sheets and in the QGIS project; their logs check the geological model. The files
    it reads are never collected as delivered interpretation. Nothing is scored from them.

    ``link_external_context`` adds the registered imagery and geology to the QGIS project as
    layers pointing at the raw archive. That is right for a working project on this machine and
    wrong for a phase deliverable: publication flattens every datasource beside the project and
    copies only the phase's own files, so an external reference would publish as a broken layer,
    and licensed raw imagery does not belong inside a deliverable package either. The atlas draws
    the same context as pictures, which travel fine, so the deliverable loses nothing.
    """
    settings = settings or CampaignSettings(target_epsg=target_epsg)
    if settings.target_epsg != target_epsg:
        raise MagneticCampaignError("campaign settings and project CRS do not match")
    if settings.dem_vertical_offset_m is not None and (
        not settings.dem_vertical_offset_basis.strip()
        or settings.dem_vertical_offset_basis.strip() == "unresolved"
    ):
        # The offset shifts every terrain clearance, inversion surface and depth below ground,
        # so an operator-supplied value must say where it came from before it is applied.
        raise MagneticCampaignError(
            "an explicit dem_vertical_offset_m needs a stated dem_vertical_offset_basis"
        )
    if boundary is None or boundary.empty or boundary.crs is None:
        raise MagneticCampaignError("magnetic processing requires the authoritative boundary")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    boundary = boundary.to_crs(epsg=target_epsg)
    drill_sources = _drill_spec_sources(drill_spec, target_epsg)
    roots = acquisition.as_roots(source_root)
    inputs = acquisition.discover_campaign(roots)
    vertical_alignment_metrics: dict[str, float | int | str | bool] = {}
    if settings.dem_vertical_offset_m is None:
        vertical_offset, vertical_alignment_metrics = ground.estimate_dem_vertical_alignment(
            inputs.ground_survey,
            dem_path=dem_path,
            boundary=boundary,
            settings=settings,
        )
        settings = replace(
            settings,
            dem_vertical_offset_m=vertical_offset,
            dem_vertical_offset_basis=str(
                vertical_alignment_metrics.get(
                    "dem_vertical_offset_basis", "no empirical alignment available"
                )
            ),
        )
    else:
        vertical_alignment_metrics = {
            "dem_vertical_offset_applied": bool(settings.dem_vertical_offset_m),
            "dem_vertical_offset_m": float(settings.dem_vertical_offset_m),
            "dem_vertical_offset_basis": settings.dem_vertical_offset_basis,
        }
    if not inputs.survey and not inputs.point_survey:
        return _process_ground_only_campaign(
            inputs,
            ip_station_options=ip_station_options,
            output_dir=output_dir,
            project_name=project_name,
            data_prefix=data_prefix,
            target_epsg=target_epsg,
            boundary=boundary,
            run_id=run_id,
            targets=targets,
            settings=settings,
            vertical_alignment_metrics=vertical_alignment_metrics,
            atlas_context=atlas_context,
            dem_path=dem_path,
            link_external_context=link_external_context,
            ip_delivery=ip_delivery,
            ip_section_settings=ip_section_settings,
            drill_spec=drill_spec,
            drill_sources=drill_sources,
        )
    exports, normalized, normalization_manifest = _normalize_campaign(
        inputs, output_dir, cache_root, data_prefix, converter_path, refresh_exports
    )
    state = ProcessingState()
    delivered = _delivered_support(
        roots,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        state=state,
        exclude=drill_sources,
    )
    state.metrics.update(vertical_alignment_metrics)
    if inputs.duplicates:
        state.metrics["source_files_duplicated"] = len(inputs.duplicates)
        state.metrics["source_folders"] = len(roots)
    observations, lines, coverage, gaps, ties, crossovers, geometry_metrics = qaqc.prepare_survey(
        inputs,
        exports,
        boundary=boundary,
        dem_path=dem_path,
        settings=settings,
        normalized=normalized,
    )
    state.metrics.update(geometry_metrics)
    observations, dem_path = _drape_terrain_fallback(
        observations,
        dem_path,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
        state=state,
    )
    airborne_sources = set(qaqc.source_labels((*inputs.survey, *inputs.point_survey)).values())
    retained_sources = set(lines["source_stem"].astype(str).str.split("#").str[0])
    normalization_records = json.loads(geometry_metrics.get("normalized_sources", "[]"))
    re_exports = _re_exports(inputs, normalization_records)
    missing_production_sources = sorted(airborne_sources - retained_sources - set(re_exports))
    state.metrics.update(
        {
            "point_survey_duplicate_sources": len(re_exports),
            "resolved_input_files": len(inputs.consumed),
            "ignored_input_files": len(inputs.ignored),
            "airborne_source_files": len(inputs.survey) + len(inputs.point_survey),
            "airborne_sources_with_production_lines": len(airborne_sources & retained_sources),
            "airborne_sources_without_production_lines": len(missing_production_sources),
            "configured_geometry_lines": int(
                lines.get("line_acceptance", "").eq("CONFIGURED").sum()
                if "line_acceptance" in lines
                else len(lines)
            ),
            "strict_heading_segmentation_lines": int(
                lines.get("line_acceptance", "").eq("STRICT_HEADING_SEGMENTATION").sum()
                if "line_acceptance" in lines
                else 0
            ),
            "provisional_short_lines": int(
                lines.get("line_acceptance", "").eq("PROVISIONAL_SHORT_LINE").sum()
                if "line_acceptance" in lines
                else 0
            ),
        }
    )
    if missing_production_sources:
        state.gaps.append(
            (
                "Acquisitions with no usable georeferenced measurements within the licence: "
                if settings.survey_selection == "all_valid"
                else "Airborne acquisitions retained for provenance/QA but carrying no flight segment "
                "that satisfies the speed, heading, duration, length and licence filters: "
            )
            + ", ".join(missing_production_sources)
            + "."
        )
    if re_exports:
        state.gaps.append(
            "Survey files consumed for provenance only because every row repeats an earlier "
            "input (native flights or a point file read before them): "
            + ", ".join(re_exports)
            + ". They add no observations."
        )
    production_geometry_valid = settings.survey_selection == "production_lines" and not bool(
        state.metrics["provisional_short_lines"]
    )
    state.checks["geometry_valid"] = production_geometry_valid
    if settings.survey_selection == "all_valid":
        grounded = state.metrics.get("below_minimum_terrain_clearance_removed")
        if settings.minimum_terrain_clearance_m == 0:
            clearance_note = " No terrain-clearance cutoff was requested."
        elif dem_path is None or not Path(dem_path).is_file():
            clearance_note = (
                " On-ground, take-off and landing readings were not separated from the survey "
                "because no terrain model was supplied."
            )
        elif grounded is not None:
            clearance_note = (
                f" {grounded:,} readings below {settings.minimum_terrain_clearance_m:g} m "
                "terrain clearance were excluded by the configured quality threshold. "
                "Clearance alone does not identify ground activity. "
                + (settings.terrain_clearance_basis or "The vertical reference is validated.")
            )
        else:
            clearance_note = ""
        state.gaps.append(
            "Full measurement mapping includes short, slow and curved acquisition paths; "
            "production flight-geometry filters are not applied." + clearance_note
        )
    elif not production_geometry_valid:
        state.gaps.append(
            "One or more retained traverses use provisional short-line geometry and are barred "
            "from production acceptance."
        )
    state.advance(CampaignStage.GEOMETRY_VALID)
    noise_basis = "noise_100hz_nt"
    line_noise = lines[noise_basis].to_numpy(float)
    if not np.isfinite(line_noise).all():
        noise_basis = "noise_10hz_nt"
        line_noise = lines[noise_basis].to_numpy(float)
    finite_line_noise = line_noise[np.isfinite(line_noise)]
    sensor_noise_valid = bool(
        finite_line_noise.size == len(lines)
        and np.percentile(finite_line_noise, 95) <= settings.sensor_noise_max_nt
    )
    state.metrics["sensor_noise_basis"] = noise_basis
    state.metrics["sensor_noise_p95_nt"] = (
        float(np.percentile(finite_line_noise, 95)) if finite_line_noise.size else float("nan")
    )
    state.metrics["sensor_noise_limit_nt"] = settings.sensor_noise_max_nt
    state.checks["sensor_noise_within_limit"] = sensor_noise_valid
    state.checks["sensor_qaqc_valid"] = bool(sensor_noise_valid and settings.sensor_qaqc_validated)
    if not settings.sensor_qaqc_validated:
        state.gaps.append(
            "Campaign-wide sensor QA/QC has not been explicitly validated; available line-noise "
            "metrics remain diagnostic."
        )
    state.advance(CampaignStage.QA_VALID)
    if inputs.navigation:
        navigation_applied = bool(state.metrics["navigation_sensor_position_applied"])
        state.checks["precision_sensor_navigation_applied"] = navigation_applied
        if not navigation_applied:
            state.gaps.append(
                "Precision navigation was compared for QA but was not substituted because it "
                "does not explicitly provide a fully matched, sensor-offset-corrected trajectory."
            )

    observations, compensated, compensation_metrics = corrections.apply_vendor_compensation(
        observations, inputs.vendor_compensation
    )
    state.metrics.update(compensation_metrics)
    state.checks["vendor_platform_compensation"] = compensated
    if compensated:
        state.advance(CampaignStage.COMPENSATED)
    else:
        state.gaps.append(
            "No vendor-validated heading/platform compensation was supplied; the internal "
            "harmonic fit is diagnostic and was not applied."
        )

    igrf = corrections.igrf14(observations)
    for column in igrf:
        observations[column] = igrf[column]
    state.checks["igrf14_removed_at_observation_coordinates"] = True
    state.metrics["igrf_height_basis"] = json.dumps(
        observations["igrf_height_basis"].value_counts().to_dict()
    )
    base_complete = False
    base = None
    if inputs.base:
        base = corrections.parse_base_files(inputs.base)
        state.gaps.extend(_set_aside_base_gaps(base))
    observations, base_metrics = corrections.apply_optional_base_correction(
        observations, base, settings
    )
    state.metrics.update(base_metrics)
    base_complete = bool(base_metrics["base_coverage_fraction"] == 1.0)
    state.checks["base_diurnal_coverage_complete"] = base_complete
    observations["tmi_anomaly_nt"] = (
        observations["interpretation_field_nt"] - observations["igrf_total_nt"]
    )
    if base is not None:
        if base_complete and compensated:
            state.advance(CampaignStage.BASE_CORRECTED)
        elif not base_complete:
            state.gaps.append(
                "Base readings do not cover every retained airborne observation within the "
                "allowed interpolation gap."
            )
    else:
        state.gaps.append(
            "No same-time base magnetometer record was supplied; diurnal correction is unavailable."
        )

    if base is not None and not crossovers.empty:
        crossovers = corrections.correct_crossover_residuals(
            crossovers, base, inputs.vendor_compensation, settings
        )
    observations, level_offsets, level_metrics, level_reason = _level_survey(
        observations, _levelling_evidence(crossovers)
    )
    state.metrics.update(level_metrics)
    observations, level_offsets, overlap = _join_network_parts(
        observations, crossovers, level_offsets, lines, settings
    )
    observations["uncertainty_nt"] = corrections.observation_uncertainty(
        observations,
        base_nt=_finite_or(state.metrics.get("base_noise_nt"), 1.0),
        level_nt=_finite_or(state.metrics.get("crossover_rmse_after_nt"), 1.0),
    )
    state.metrics["measurement_uncertainty_recorded_observations"] = int(
        np.isfinite(corrections.recorded_measurement_uncertainty(observations)).sum()
    )
    terrain_samples_complete = (
        dem_path is not None and Path(dem_path).is_file() and observations["agl_m"].notna().all()
    )
    vertical_reference_valid = bool(settings.vertical_reference_validated)
    terrain_complete = bool(terrain_samples_complete and vertical_reference_valid)
    state.checks["terrain_samples_complete"] = bool(terrain_samples_complete)
    state.checks["vertical_reference_validated"] = vertical_reference_valid
    state.checks["terrain_clearance_resolved"] = bool(terrain_complete)
    if not terrain_samples_complete:
        state.gaps.append(
            "Terrain clearance is incomplete; quantitative continuation is not enabled."
        )
    elif not vertical_reference_valid:
        state.gaps.append(
            "Terrain elevations are complete and an empirical DEM offset was applied where "
            "available, but the observation/DEM vertical datum and sensor height remain "
            "unvalidated."
        )

    grid_terrain = _grid_terrain(dem_path, target_epsg, settings)

    def grid(readings):
        return interpretation.build_interpretation_grids(
            readings,
            lines,
            coverage,
            settings,
            induced_magnetization_supported=induced_magnetization_supported,
            terrain_of=grid_terrain,
        )

    observations, level_offsets, overlap, gridded, microlevelled, regrid_metrics = (
        _refine_levelling(
            observations,
            crossovers,
            level_offsets,
            overlap,
            lines,
            coverage,
            gridded=grid(observations),
            settings=settings,
            regrid=grid,
        )
    )
    grids, transform, cv_rows, grid_metrics, grid_surface = gridded
    state.metrics.update(regrid_metrics)
    state.metrics.update(grid_metrics)
    state.checks["rtp_assumption_supported"] = induced_magnetization_supported
    crossovers, lines, coverage, level_notes = _accept_levelling(
        state,
        crossovers,
        level_offsets,
        lines,
        coverage,
        vertical_gradient=grids["first_vertical_derivative"],
        transform=transform,
        settings=settings,
        reason=level_reason,
        overlap=overlap,
        microlevelled=microlevelled,
    )
    production = (
        production_geometry_valid
        and bool(state.checks["sensor_qaqc_valid"])
        and compensated
        and base_complete
        and bool(state.checks["tie_line_leveling_passed"])
        and terrain_complete
    )
    if production:
        state.status = CampaignStatus.PRODUCTION
    state.advance(CampaignStage.INTERPRETATION_READY)
    terrain_of = bodies.terrain_sampler(
        dem_path,
        epsg=target_epsg,
        fallback_elevation=float(observations["terrain_m"].median()),
        vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
    )
    drill_holes = _drill_hole_support(
        drill_spec,
        drill_sources,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        extent_xy=magnetic_maps.grid_extent(grids["residual_tmi"].shape, transform),
        terrain_of=terrain_of,
        state=state,
    )
    euler_solutions, euler_path = _euler_support(
        grids,
        transform,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        plane_elevation_m=grid_surface,
        terrain_of=terrain_of,
        settings=settings,
        state=state,
    )
    ip_support = _ip_line_support(
        roots,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        boundary=boundary,
        state=state,
        station_options=ip_station_options,
    )
    ip_model = _ip_inversion_support(
        ip_support,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        state=state,
        dem_path=dem_path,
        vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
        vertical_offset_basis=settings.dem_vertical_offset_basis,
        existing=ip_delivery,
        settings=ip_section_settings,
    )
    geomodel = _geological_model_support(
        atlas_context,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        extent_xy=magnetic_maps.grid_extent(grids["residual_tmi"].shape, transform),
        terrain_of=terrain_of,
        dem_path=dem_path,
        state=state,
        settings=settings,
        drill_holes=drill_holes,
    )

    ground_campaign = None
    if inputs.ground_survey:
        ground_campaign = ground.process_ground_campaign(
            inputs.ground_survey,
            base=base,
            boundary=boundary,
            settings=settings,
            cache_root=output_dir / ".normalized",
            terrain_of=grid_terrain,
        )
        state.checks["ground_campaign_processed"] = True
        state.metrics["ground_lines"] = len(ground_campaign.lines)
        state.metrics["ground_observations"] = len(ground_campaign.observations)

    # Picked after the walking survey is processed: it covers ground no flight reached, and
    # the strongest anomaly on a block can be one only it recorded.
    picks = anomalies.pick_with_ground_survey(
        grids,
        transform,
        boundary,
        epsg=target_epsg,
        coverage=coverage,
        ground_grids=None if ground_campaign is None else ground_campaign.grids,
        ground_transform=None if ground_campaign is None else ground_campaign.transform,
        ground_coverage=None if ground_campaign is None else ground_campaign.coverage,
    )
    state.metrics.update(anomalies.pick_summary(picks, grids))

    inversion_outputs: tuple[Path, ...] = ()
    run_provisional_inversion = not production and _inversion_execution_allowed(
        terrain_complete=terrain_samples_complete,
        mode=settings.inversion_mode,
    )
    # One continuous field over everything both systems recorded, gaps between flight blocks
    # included. It is an extra reading of data already accepted, so it must not sink the run.
    merged: dict | None = None
    merged_grids: dict[str, np.ndarray] = {}
    merged_outline = None
    merged_rasters: tuple[Path, ...] = ()
    merged_support: tuple[Path, ...] = ()
    ground_observations = None if ground_campaign is None else ground_campaign.observations
    try:
        merged_outline = interpretation.merged_mask_geometry(
            coverage,
            None if ground_campaign is None else ground_campaign.coverage,
            gaps,
        )
        merged = interpretation.build_merged_field(
            observations,
            ground_observations,
            merged_outline,
            settings,
            nominal_spacing_m=_measured_spacing(coverage),
            terrain_of=grid_terrain,
            spacing_lines={
                "airborne": lines,
                "ground": None if ground_campaign is None else ground_campaign.lines,
            },
        )
        merged_grids, merged_grid_metrics = interpretation.merged_derivative_products(
            merged, observations, ground_observations, settings
        )
        merged["metrics"].update(merged_grid_metrics)
        merged["metrics"].update(products.microlevel_tags(state.metrics, prefix="merged_"))
        merged_rasters = magnetic_maps.write_merged_rasters(
            output_dir, data_prefix, target_epsg, merged, merged_grids
        )
        merged_support = magnetic_maps.write_merged_support_rasters(
            output_dir, data_prefix, target_epsg, merged
        )
        state.metrics.update(merged["metrics"])
        if merged["metrics"].get("merged_inferred_area_ha"):
            state.gaps.append("Merged field: " + str(merged["metrics"]["merged_inferred_note"]))
    except (MagneticCampaignError, ValueError, KeyError, OSError) as exc:
        merged, merged_grids = None, {}
        state.gaps.append(f"The merged UAV and ground field was not built: {exc}")
    if _inversion_execution_allowed(
        terrain_complete=terrain_samples_complete,
        mode=settings.inversion_mode,
    ):
        state.checks["inversion_inputs_production_ready"] = production
        if run_provisional_inversion:
            if settings.inversion_noise_floor_nt is not None:
                # An explicit floor lets a provisional inversion fit the data to its measured
                # noise instead of the gridding cross-validation RMSE, which is far larger.
                uncertainty_floor = float(settings.inversion_noise_floor_nt)
                uncertainty_basis = "explicit inversion noise floor"
            else:
                uncertainty_floor, uncertainty_basis = _provisional_inversion_uncertainty(
                    observations, state.metrics
                )
            observations["uncertainty_nt"] = np.maximum(
                observations["uncertainty_nt"].to_numpy(float), uncertainty_floor
            )
            state.metrics["provisional_inversion_uncertainty_floor_nt"] = uncertainty_floor
            state.metrics["provisional_inversion_uncertainty_basis"] = uncertainty_basis
        inversion_outputs, inversion_metrics = run_inversions(
            observations,
            targets,
            output_dir / "inversion",
            settings,
            mode=settings.inversion_mode,
            coverage=coverage,
            dem_path=dem_path,
            constraint_paths=constraint_models.discover_constraints(roots),
            # The walked blocks are inverted beside the flown ones, each as its own scope; the
            # ground sensor is placed at its carried height over the DEM, not at the GPS altitude.
            ground_observations=None if ground_campaign is None else ground_campaign.observations,
            ground_coverage=None if ground_campaign is None else ground_campaign.coverage,
            context={
                "campaign_status": state.status.value,
                "production_correction_checks": {
                    "vendor_platform_compensation": state.checks.get(
                        "vendor_platform_compensation", False
                    ),
                    "base_diurnal_coverage_complete": state.checks.get(
                        "base_diurnal_coverage_complete", False
                    ),
                    "tie_line_leveling_passed": state.checks.get("tie_line_leveling_passed", False),
                    "terrain_clearance_resolved": state.checks.get(
                        "terrain_clearance_resolved", False
                    ),
                    "vertical_reference_validated": state.checks.get(
                        "vertical_reference_validated", False
                    ),
                },
                "inversion_uncertainty_basis": state.metrics.get(
                    "provisional_inversion_uncertainty_basis",
                    "propagated sensor, base, leveling and position uncertainty",
                ),
                "data_gaps": list(state.gaps),
            },
        )
        state.metrics.update(inversion_metrics)
        fit_statuses = {
            key: value for key, value in inversion_metrics.items() if key.endswith("_fit_status")
        }
        state.checks["inversion_completed"] = bool(fit_statuses)
        state.checks["inversion_fit_targets_reached"] = bool(fit_statuses) and all(
            value == "FIT_TARGET_REACHED" for value in fit_statuses.values()
        )
        for key, value in fit_statuses.items():
            if value != "FIT_TARGET_REACHED":
                state.gaps.append(f"Inversion {key.removesuffix('_fit_status')}: {value}.")
        state.advance(CampaignStage.INVERSION_READY)
        if settings.inversion_models_only:
            state.gaps.append(MODELS_ONLY_NOTE)
        body_records = bodies.load_bodies(output_dir / "inversion")
        if body_records:
            airborne_extent = magnetic_maps.grid_extent(grids["residual_tmi"].shape, transform)
            airborne_rgba = magnetic_maps.residual_rgba(grids["residual_tmi"])
            if merged is not None:
                # The merged field leads the scene: no holes, both systems. UAV-only stays as a
                # second drape for comparison.
                scene_extent = magnetic_maps.grid_extent(merged["field"].shape, merged["transform"])
                surface_rgba = magnetic_maps.residual_rgba(merged["field"])
                surface_name = "Merged residual field"
                field_drapes = [("Residual field, UAV survey only", airborne_rgba, airborne_extent)]
                # The walking survey reads at the surface and covers ground no flight reached, so
                # it earns a drape of its own: inside the merged model its own contrast is set by
                # the far larger airborne area, and the reader cannot see it by itself.
                if ground_campaign is not None and "residual_tmi" in ground_campaign.grids:
                    walked_grid = ground_campaign.grids["residual_tmi"]
                    field_drapes.append(
                        (
                            "Residual field, ground walking survey only",
                            magnetic_maps.residual_rgba(walked_grid),
                            magnetic_maps.grid_extent(walked_grid.shape, ground_campaign.transform),
                        )
                    )
            else:
                scene_extent, surface_rgba = airborne_extent, airborne_rgba
                surface_name = "Residual field, UAV survey only"
                field_drapes = []
            scene = magnetic_scene.write_scene_html(
                output_dir,
                data_prefix,
                project_name=project_name,
                run_id=run_id,
                epsg=target_epsg,
                bodies=body_records,
                surface_rgb=surface_rgba,
                surface_extent=scene_extent,
                surface_elevation_m=bodies.surface_elevation_for(
                    body_records, float(observations["terrain_m"].median())
                ),
                boundary=boundary,
                status=state.status.value,
                context_drapes=(
                    *field_drapes,
                    *(
                        magnetic_maps.context_drapes(atlas_context, scene_extent, epsg=target_epsg)
                        if atlas_context is not None and not atlas_context.is_empty
                        else ()
                    ),
                ),
                surface_name=surface_name,
                overlays=[
                    *ip_survey.scene_overlays(
                        ip_support,
                        *ip_survey.inversion_coverage(output_dir, data_prefix),
                        bounds=scene_extent,
                    ),
                    *(
                        ground.scene_overlays(
                            ground_campaign.coverage,
                            ground_campaign.lines,
                            scene_extent,
                        )
                        if ground_campaign is not None
                        else ()
                    ),
                    *delivered_vectors.scene_overlays(delivered, bounds=scene_extent),
                    *hole_support.scene_overlays(drill_holes),
                ],
                drillholes=hole_support.scene_drillholes(drill_holes),
                geology=geological_model.scene_meshes(geomodel),
                terrain_of=terrain_of,
                blocks=[
                    *bodies.block_summaries(lines, state.metrics),
                    *(
                        bodies.block_summaries(
                            ground_campaign.lines,
                            # The inversion's fit and DOI for a walked block live in the run
                            # metrics; the ground metrics say how it was walked and gridded.
                            {**ground_campaign.metrics, **state.metrics},
                            label="Walking block",
                            note=bodies.WALKING_NOTE,
                        )
                        if ground_campaign is not None
                        else ()
                    ),
                ],
            )
            inversion_outputs = (*inversion_outputs, scene)
            state.metrics["inversion_bodies"] = len(body_records)
    elif settings.inversion_mode != "off":
        state.checks["inversion_completed"] = False
        state.gaps.append(
            "The requested inversion was not run because observation elevations cannot be "
            "referenced to a complete terrain surface."
        )

    target_coverage_evidence = _target_coverage_evidence(targets, coverage, production)
    target_coverage = _covered(target_coverage_evidence)
    provenance = _provenance(
        inputs,
        exports,
        lines,
        observations,
        ground_campaign,
        point_records=json.loads(
            str(
                state.metrics.get(
                    "normalized_sources", state.metrics.get("point_survey_sources", "[]")
                )
            )
        ),
    )
    rasters = products.write_rasters(
        output_dir, data_prefix, target_epsg, grids, transform, state, settings
    )
    ground_rasters = (
        products.write_ground_rasters(
            output_dir, data_prefix, target_epsg, ground_campaign, settings
        )
        if ground_campaign is not None
        else ()
    )
    gpkg = products.write_geopackage(
        output_dir,
        data_prefix,
        observations,
        lines,
        coverage,
        gaps,
        ties,
        crossovers,
        state,
        provenance,
        target_coverage,
        ground_campaign,
        anomalies=picks,
        target_coverage_evidence=target_coverage_evidence,
    )
    compact = (
        products.write_compact_100hz(output_dir, data_prefix, exports, lines, boundary, target_epsg)
        if exports
        else None
    )
    workbook = products.write_workbook(
        output_dir,
        data_prefix,
        state,
        lines,
        crossovers,
        cv_rows,
        provenance,
        ground_campaign,
    )
    qgis = products.write_qgis(
        output_dir,
        project_name,
        data_prefix,
        target_epsg,
        gpkg,
        products.campaign_rasters((*rasters, *ground_rasters, *merged_rasters)),
        inversion_outputs,
        state.status,
        settings,
        # The DEM lives in the raw archive like the rest of the context, so it is linked on the
        # same terms; without it the project simply carries no 3D terrain view.
        dem_path=dem_path if link_external_context else None,
        dem_vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
        context=atlas_context if link_external_context else None,
    )
    section_lines = _write_model_sections(
        output_dir, data_prefix, target_epsg, ip_support, settings.section_count
    )
    from mining_pipeline.products.inversion_figures import write_campaign_figures

    figures = write_campaign_figures(
        output_dir,
        data_prefix,
        epsg=target_epsg,
        grids=grids,
        transform=transform,
        section_lines=section_lines,
        terrain_of=terrain_of,
        boundary=boundary,
        lines=lines,
        anomalies=picks,
        context=atlas_context,
        ip_support=ip_support,
        ip_model=ip_model,
        geomodel=geomodel,
        euler_solutions=euler_solutions,
        cutoff_percentile=settings.voxel_min_sensitivity_percentile,
        qualifications=state.gaps,
        drill_holes=drill_holes,
        body_pages=not settings.inversion_models_only,
    )
    picks_csv = magnetic_maps.write_anomaly_csv(output_dir, data_prefix, picks)
    sheets = _write_map_sheets(
        output_dir,
        data_prefix,
        project_name=project_name,
        run_id=run_id,
        epsg=target_epsg,
        boundary=boundary,
        state=state,
        scopes=[
            *_merged_sheet_scopes(
                merged, merged_grids, merged_outline, level_note=level_notes.get("")
            ),
            *magnetic_grids.block_scopes(
                grids,
                transform,
                coverage,
                label="Airborne block",
                notes=(_prediction_note(grid_metrics),),
                block_notes=level_notes,
            ),
            *_ground_sheet_scopes(ground_campaign),
        ],
    )
    deliverables = (
        normalization_manifest,
        gpkg,
        *rasters,
        *ground_rasters,
        *products.magnetic_maps.output_files(output_dir, data_prefix),
        *sheets,
        *(geomodel.outputs if geomodel is not None else ()),
        *((euler_path,) if euler_path is not None else ()),
        *(ip_model.outputs if ip_model is not None else ()),
        *_section_outputs(output_dir, data_prefix),
        *figures,
        *merged_rasters,
        *merged_support,
        *(
            (Path(dem_path), Path(dem_path).with_suffix(".json"))
            if state.metrics.get("terrain_source") == "dem+drape-derived" and dem_path is not None
            else ()
        ),
        *((compact,) if compact is not None else ()),
        workbook,
        picks_csv,
        qgis,
        *inversion_outputs,
        *(ip_support.outputs if ip_support is not None else ()),
        *(delivered.outputs if delivered is not None else ()),
        *(drill_holes.outputs if drill_holes is not None else ()),
    )
    return _finish_campaign(
        inputs,
        output_dir,
        project_name=project_name,
        data_prefix=data_prefix,
        run_id=run_id,
        settings=settings,
        state=state,
        provenance=provenance,
        target_coverage_evidence=target_coverage_evidence,
        ground_campaign=ground_campaign,
        ground_stage=None if ground_campaign is None else ground_campaign.metrics["stage"],
        exports=exports,
        deliverables=deliverables,
        gpkg=gpkg,
        rasters=rasters,
        qgis=qgis,
        inversion_outputs=inversion_outputs,
        observation_count=len(observations),
        production_line_count=(
            len(lines) if settings.survey_selection == "production_lines" else 0
        ),
    )


def _finish_campaign(
    inputs,
    output_dir: Path,
    *,
    project_name: str,
    data_prefix: str,
    run_id: str,
    settings: CampaignSettings,
    state: ProcessingState,
    provenance,
    target_coverage_evidence,
    ground_campaign,
    ground_stage,
    exports,
    deliverables: tuple[Path, ...],
    gpkg: Path,
    rasters,
    qgis: Path,
    inversion_outputs,
    observation_count: int,
    production_line_count: int,
) -> CampaignResult:
    """Write the campaign manifest over ``deliverables`` and return the campaign's result."""

    target_coverage = _covered(target_coverage_evidence)
    manifest = output_dir / f"{data_prefix}_Phase11_Magnetic_Campaign_Manifest_v01.json"
    products.write_manifest(
        manifest,
        {
            "format_version": "1.0.0",
            "generated_at": datetime.now(UTC).isoformat(),
            "project": project_name,
            "run_id": run_id,
            "status": state.status.value,
            "stage": state.stage.value,
            "settings": settings.to_dict(),
            "checks": state.checks,
            "metrics": state.metrics,
            "data_gaps": state.gaps,
            "sources": provenance,
            "source_roots": [str(r) for r in (inputs.roots or (inputs.root,))],
            "target_coverage": target_coverage,
            "target_coverage_evidence": target_coverage_evidence,
            "ground_campaign": (
                {
                    "status": "PROVISIONAL_NON_SCORING",
                    "stage": ground_stage,
                    "metrics": ground_campaign.metrics,
                    "data_gaps": ground_campaign.gaps,
                    "sources": [str(path.resolve()) for path in ground_campaign.source_files],
                }
                if ground_campaign is not None
                else None
            ),
            "cache": [
                {
                    "source_sha256": item.source_sha256,
                    "converter_sha256": item.converter_sha256,
                    "metadata": str(item.metadata),
                }
                for item in exports
            ],
            "outputs": [
                path.resolve().relative_to(output_dir.resolve()).as_posix() for path in deliverables
            ],
        },
    )
    return CampaignResult(
        output_dir=output_dir,
        status=state.status,
        stage=state.stage,
        source_files=inputs.consumed,
        outputs=(*deliverables, manifest),
        geopackage=gpkg,
        rasters=rasters,
        qgis_project=qgis,
        manifest=manifest,
        cache_artifacts=tuple(exports),
        production_line_count=production_line_count,
        observation_count_10hz=observation_count,
        target_coverage=target_coverage,
        target_coverage_evidence=target_coverage_evidence,
        inversion_outputs=inversion_outputs,
        metrics=dict(state.metrics),
        gaps=tuple(state.gaps),
        ground_line_count=(len(ground_campaign.lines) if ground_campaign is not None else 0),
        ground_observation_count=(
            len(ground_campaign.observations) if ground_campaign is not None else 0
        ),
    )


def _covered(target_coverage_evidence) -> dict[str, bool]:
    return {
        target_id: bool(evidence["interpreted_coverage"])
        for target_id, evidence in target_coverage_evidence.items()
    }


def _normalize_campaign(inputs, output_dir, cache_root, data_prefix, converter_path, refresh):
    from mining_pipeline.core.magnetics.normalization import normalize_campaign

    exports = acquisition.build_export_cache(
        inputs, cache_root, converter_path=converter_path, refresh=refresh
    )
    normalized = normalize_campaign(inputs, exports, cache_root=Path(cache_root) / "normalized")
    manifest = normalized.write_manifest(output_dir / f"{data_prefix}_Magnetic_Normalization.json")
    return exports, normalized, manifest


def _process_ground_only_campaign(
    inputs,
    *,
    output_dir: Path,
    project_name: str,
    data_prefix: str,
    target_epsg: int,
    boundary,
    run_id: str,
    targets,
    settings: CampaignSettings,
    vertical_alignment_metrics: dict[str, float | int | str | bool],
    ip_station_options: dict | None = None,
    atlas_context=None,
    dem_path: Path | None = None,
    link_external_context: bool = True,
    ip_delivery: Path | None = None,
    ip_section_settings: InversionSettings | None = None,
    drill_spec: Path | None = None,
    drill_sources: tuple[Path, ...] = (),
) -> CampaignResult:
    """Process a campaign that delivers only GSM-19W walking-magnetometer files.

    The ground processor already reconstructs lines, applies the base and IGRF corrections and grids
    the anomaly, so the airborne QA, platform compensation, tie-line levelling and inversion stages
    are skipped rather than imitated. Products keep the shared layer and file names so downstream
    readers need no special case, and the result stays provisional and non-scoring.
    """

    import geopandas as gpd

    state = ProcessingState()
    state.metrics.update(vertical_alignment_metrics)
    delivered = _delivered_support(
        inputs.roots or (inputs.root,),
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        state=state,
        exclude=drill_sources,
    )
    base = corrections.parse_base_files(inputs.base) if inputs.base else None
    state.gaps.extend(_set_aside_base_gaps(base))
    ground_campaign = ground.process_ground_campaign(
        inputs.ground_survey,
        base=base,
        boundary=boundary,
        settings=settings,
        cache_root=output_dir / ".normalized",
        terrain_of=_grid_terrain(dem_path, target_epsg, settings),
    )
    observations = ground_campaign.observations
    lines = ground_campaign.lines
    coverage = ground_campaign.coverage
    empty = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"geometry": []}, geometry="geometry", crs=coverage.crs
    )
    gaps = ground_campaign.coverage_gaps if ground_campaign.coverage_gaps is not None else empty
    ties, crossovers = empty.copy(), empty.copy()
    base_coverage = ground_campaign.metrics.get("base_coverage_fraction")
    base_complete = base is not None and base_coverage is not None and float(base_coverage) == 1.0
    state.metrics.update(
        {
            "campaign_kind": "ground_gsm19w_only",
            "resolved_input_files": len(inputs.consumed),
            "ignored_input_files": len(inputs.ignored),
            "airborne_source_files": 0,
            "airborne_sources_with_production_lines": 0,
            "airborne_sources_without_production_lines": 0,
            "ground_source_files": len(inputs.ground_survey),
            "ground_lines": len(lines),
            "ground_observations": len(observations),
            "survey_axes_deg": ground_campaign.metrics.get("survey_axis_deg"),
            "outside_licence_removed": ground_campaign.metrics.get("outside_licence_removed"),
            "base_coverage_fraction": base_coverage,
            "grid_spacing_m": settings.grid_spacing_m,
            "inversion_mode": settings.inversion_mode,
        }
    )
    state.checks.update(
        {
            "ground_campaign_processed": True,
            "geometry_valid": True,
            "sensor_qaqc_valid": False,
            "vendor_platform_compensation": False,
            "igrf14_removed_at_observation_coordinates": True,
            "base_diurnal_coverage_complete": base_complete,
            "tie_line_network_complete": False,
            "tie_line_leveling_passed": False,
            "terrain_samples_complete": False,
            "vertical_reference_validated": bool(settings.vertical_reference_validated),
            "terrain_clearance_resolved": False,
            "rtp_assumption_supported": False,
            "inversion_completed": False,
        }
    )
    state.gaps.extend(ground_campaign.gaps)
    state.gaps.append(
        "Ground-only campaign: no airborne acquisition was supplied, so platform compensation, "
        "tie-line levelling, terrain clearance and production acceptance were not evaluated; "
        "every product is provisional and non-scoring."
    )
    state.advance(CampaignStage.GEOMETRY_VALID)
    state.advance(CampaignStage.QA_VALID)
    if base_complete:
        state.advance(CampaignStage.BASE_CORRECTED)
    terrain_of = bodies.terrain_sampler(
        dem_path,
        epsg=target_epsg,
        fallback_elevation=float(observations["gps_altitude_m"].median()),
        vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
    )
    drill_holes = (
        _drill_hole_support(
            drill_spec,
            drill_sources,
            output_dir,
            data_prefix=data_prefix,
            target_epsg=target_epsg,
            extent_xy=magnetic_maps.grid_extent(
                ground_campaign.grids["residual_tmi"].shape, ground_campaign.transform
            ),
            terrain_of=terrain_of,
            state=state,
        )
        if drill_spec is not None
        else None
    )

    # The IP lines are read first so the scene can name them beside the walked blocks.
    ip_support = _ip_line_support(
        inputs.roots or (inputs.root,),
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        boundary=boundary,
        state=state,
        station_options=ip_station_options,
    )
    ip_model = _ip_inversion_support(
        ip_support,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        state=state,
        dem_path=dem_path,
        vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
        vertical_offset_basis=settings.dem_vertical_offset_basis,
        existing=ip_delivery,
        settings=ip_section_settings,
    )

    inversion_outputs: tuple[Path, ...] = ()
    if (
        _inversion_execution_allowed(terrain_complete=True, mode=settings.inversion_mode)
        and settings.invert_ground_survey
    ):
        try:
            inversion_outputs, inversion_metrics = run_inversions(
                None,
                targets,
                output_dir / "inversion",
                settings,
                mode=settings.inversion_mode,
                dem_path=dem_path,
                constraint_paths=constraint_models.discover_constraints(
                    inputs.roots or (inputs.root,)
                ),
                ground_observations=observations,
                ground_coverage=coverage,
                context={
                    "campaign_status": state.status.value,
                    "inversion_uncertainty_basis": (
                        "explicit inversion noise floor"
                        if settings.inversion_noise_floor_nt is not None
                        else "propagated sensor and base uncertainty"
                    ),
                    "data_gaps": list(state.gaps),
                },
            )
        except MagneticCampaignError as exc:
            state.gaps.append(f"No inversion was run: {exc}.")
        else:
            state.metrics.update(inversion_metrics)
            state.checks["inversion_completed"] = True
            state.advance(CampaignStage.INVERSION_READY)
            if settings.inversion_models_only:
                state.gaps.append(MODELS_ONLY_NOTE)
            body_records = bodies.load_bodies(output_dir / "inversion")
            if body_records:
                walked_grid = ground_campaign.grids["residual_tmi"]
                scene_extent = magnetic_maps.grid_extent(
                    walked_grid.shape, ground_campaign.transform
                )
                scene = magnetic_scene.write_scene_html(
                    output_dir,
                    data_prefix,
                    project_name=project_name,
                    run_id=run_id,
                    epsg=target_epsg,
                    bodies=body_records,
                    surface_rgb=magnetic_maps.residual_rgba(walked_grid),
                    surface_extent=scene_extent,
                    surface_elevation_m=bodies.surface_elevation_for(
                        body_records, float(observations["gps_altitude_m"].median())
                    ),
                    boundary=boundary,
                    status=state.status.value,
                    context_drapes=(
                        magnetic_maps.context_drapes(atlas_context, scene_extent, epsg=target_epsg)
                        if atlas_context is not None and not atlas_context.is_empty
                        else ()
                    ),
                    surface_name="Residual field, ground walking survey",
                    overlays=[
                        *ip_survey.scene_overlays(
                            ip_support,
                            *ip_survey.inversion_coverage(output_dir, data_prefix),
                            bounds=scene_extent,
                        ),
                        *ground.scene_overlays(coverage, lines, scene_extent),
                        *delivered_vectors.scene_overlays(delivered, bounds=scene_extent),
                        *hole_support.scene_overlays(drill_holes),
                    ],
                    drillholes=hole_support.scene_drillholes(drill_holes),
                    terrain_of=terrain_of,
                    blocks=list(
                        bodies.block_summaries(
                            lines,
                            {**ground_campaign.metrics, **state.metrics},
                            label="Walking block",
                            note=bodies.WALKING_NOTE,
                        )
                    ),
                )
                inversion_outputs = (*inversion_outputs, scene)
                state.metrics["inversion_bodies"] = len(body_records)
    elif settings.inversion_mode != "off":
        state.gaps.append(
            "No inversion was run: ground-survey inversion is explicitly disabled "
            "by invert_ground_survey=False."
        )

    target_coverage_evidence = _target_coverage_evidence(targets, coverage, False)
    target_coverage = _covered(target_coverage_evidence)
    provenance = _provenance(
        inputs,
        (),
        lines,
        observations,
        ground_campaign,
        point_records=json.loads(str(state.metrics.get("point_survey_sources", "[]"))),
    )
    picks = anomalies.pick_anomalies(
        ground_campaign.grids,
        ground_campaign.transform,
        boundary,
        epsg=target_epsg,
        coverage=coverage,
    )
    state.metrics.update(anomalies.pick_summary(picks, ground_campaign.grids))
    rasters = products.write_ground_rasters(
        output_dir, data_prefix, target_epsg, ground_campaign, settings
    )
    # The ground observations are the campaign here, so they fill the shared layers; the
    # ground-specific duplicate layers are not written a second time.
    gpkg = products.write_geopackage(
        output_dir,
        data_prefix,
        observations,
        lines,
        coverage,
        gaps,
        ties,
        crossovers,
        state,
        provenance,
        target_coverage,
        anomalies=picks,
        target_coverage_evidence=target_coverage_evidence,
    )
    workbook = products.write_workbook(
        output_dir, data_prefix, state, lines, crossovers, [], provenance, ground_campaign
    )
    qgis = products.write_qgis(
        output_dir,
        project_name,
        data_prefix,
        target_epsg,
        gpkg,
        products.campaign_rasters(rasters),
        inversion_outputs,
        state.status,
        settings,
        # The DEM lives in the raw archive like the rest of the context, so it is linked on the
        # same terms; without it the project simply carries no 3D terrain view.
        dem_path=dem_path if link_external_context else None,
        dem_vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
        context=atlas_context if link_external_context else None,
    )
    section_lines = _write_model_sections(
        output_dir, data_prefix, target_epsg, ip_support, settings.section_count
    )
    from mining_pipeline.products.inversion_figures import write_campaign_figures

    figures = write_campaign_figures(
        output_dir,
        data_prefix,
        epsg=target_epsg,
        grids=ground_campaign.grids,
        transform=ground_campaign.transform,
        section_lines=section_lines,
        terrain_of=terrain_of,
        boundary=boundary,
        lines=lines,
        anomalies=picks,
        context=atlas_context,
        ip_support=ip_support,
        ip_model=ip_model,
        cutoff_percentile=settings.voxel_min_sensitivity_percentile,
        qualifications=state.gaps,
        drill_holes=drill_holes,
        body_pages=not settings.inversion_models_only,
    )
    picks_csv = magnetic_maps.write_anomaly_csv(output_dir, data_prefix, picks)
    sheets = _write_map_sheets(
        output_dir,
        data_prefix,
        project_name=project_name,
        run_id=run_id,
        epsg=target_epsg,
        boundary=boundary,
        state=state,
        scopes=_ground_sheet_scopes(ground_campaign),
    )
    deliverables = (
        gpkg,
        *rasters,
        *products.magnetic_maps.output_files(output_dir, data_prefix),
        *sheets,
        *inversion_outputs,
        *_section_outputs(output_dir, data_prefix),
        *figures,
        *(ip_model.outputs if ip_model is not None else ()),
        workbook,
        picks_csv,
        qgis,
        *(ip_support.outputs if ip_support is not None else ()),
        *(delivered.outputs if delivered is not None else ()),
        *(drill_holes.outputs if drill_holes is not None else ()),
    )
    return _finish_campaign(
        inputs,
        output_dir,
        project_name=project_name,
        data_prefix=data_prefix,
        run_id=run_id,
        settings=settings,
        state=state,
        provenance=provenance,
        target_coverage_evidence=target_coverage_evidence,
        ground_campaign=ground_campaign,
        ground_stage=state.stage.value,
        exports=(),
        deliverables=deliverables,
        gpkg=gpkg,
        rasters=rasters,
        qgis=qgis,
        inversion_outputs=inversion_outputs,
        observation_count=len(observations),
        production_line_count=len(lines),
    )


#: The data gap a run with ``inversion_models_only`` records once its inversions are written.
MODELS_ONLY_NOTE = (
    "3-D models only (inversion_models_only): the inversion models are written with their depth "
    "of investigation, and no bodies, body meshes, voxels, depth slices, 3-D scene or body "
    "figures were drawn from them."
)

#: What the merged derivative sheets carry beside the field's own caveats.
MERGED_FILL_NOTE = (
    "Merged-field derivatives: cells beyond the outline take the nearest predicted value for "
    "the Fourier operators, which influences values within a few cells of the outline."
)


def _prediction_note(metrics, *, prefix: str = "") -> str:
    """The sheet note saying on what surface a gridded field was predicted.

    ``prefix`` selects the merged (``merged_``) or walked (``grid_``) field's own metrics.
    """

    if metrics.get(f"{prefix}prediction_surface") == "terrain-draped":
        clearance = metrics.get(f"{prefix}prediction_clearance_m")
        if isinstance(clearance, str):
            values = list(json.loads(clearance).values()) if clearance else []
            clearance = float(np.median(values)) if values else float("nan")
        return (
            "Equivalent-source grid predicted on the terrain draped "
            f"{_finite_or(clearance, float('nan')):,.0f} m above the smoothed DEM (the median "
            "clearance); derivatives treat the draped grid as level."
        )
    height = _finite_or(metrics.get(f"{prefix}prediction_height_m"), float("nan"))
    if not np.isfinite(height):
        return interpretation.PREDICTION_SURFACE_CAVEAT
    return (
        f"Equivalent-source grid predicted at a constant {height:,.0f} m elevation, above every "
        "reading, so lower readings are in effect upward-continued."
    )


def _grid_terrain(dem_path, epsg: int, settings: CampaignSettings):
    """The terrain the grids are draped on, in the readings' vertical frame; None without a DEM.

    Off the DEM it returns no value rather than a stand-in elevation, so a draped surface there
    follows the readings instead of a flat plane.
    """

    if dem_path is None or not Path(dem_path).is_file():
        return None
    return bodies.terrain_sampler(
        Path(dem_path),
        epsg=epsg,
        fallback_elevation=float("nan"),
        vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
    )


def _measured_spacing(coverage) -> float | None:
    """The campaign's production-line spacing: the median of its blocks' measured spacings."""

    if coverage is None or "line_spacing_m" not in coverage:
        return None
    values = coverage["line_spacing_m"].to_numpy(float)
    values = values[np.isfinite(values)]
    return float(np.median(values)) if values.size else None


def _merged_sheet_scopes(
    merged, merged_grids, outline, *, level_note: str | None = None
) -> list[magnetic_grids.SheetScope]:
    """The merged field's sheets, drawn only where readings support it.

    The marked interpolated patches are left blank on the sheets, so the stretch comes from
    measured ground alone; the merged rasters keep their values beside the inferred-cell mask.
    """

    if merged is None or not merged_grids or outline is None:
        return []
    metrics = merged["metrics"]
    marked = merged.get("inferred")
    if marked is not None:
        marked = np.asarray(marked, dtype=bool)
        merged_grids = {
            name: np.where(marked, np.nan, np.asarray(grid, dtype=float))
            for name, grid in merged_grids.items()
        }
    inferred = (
        f"{metrics['merged_inferred_marked_area_ha']:,.1f} ha "
        f"({metrics['merged_inferred_marked_fraction']:.0%}) lies more than "
        f"{metrics['merged_inferred_beyond_m']:,.0f} m from any reading and is left blank: "
        "interpolated, not measured."
        if marked is not None
        and {
            "merged_inferred_marked_area_ha",
            "merged_inferred_marked_fraction",
            "merged_inferred_beyond_m",
        }
        <= set(metrics)
        else ""
    )
    return [
        magnetic_grids.SheetScope(
            key=magnetic_maps.MERGED_TAG,
            label=(
                "Merged UAV and ground field"
                if metrics.get("merged_bins_ground")
                else "Merged field of all flown blocks"
            ),
            grids=merged_grids,
            transform=merged["transform"],
            outline=outline,
            outline_label="Merged field outline",
            notes=tuple(
                note
                for note in (
                    _prediction_note(metrics, prefix="merged_"),
                    MERGED_FILL_NOTE,
                    inferred,
                    level_note,
                )
                if note
            ),
            mask_to_outline=False,
        )
    ]


def _ground_sheet_scopes(ground_campaign) -> list[magnetic_grids.SheetScope]:
    if ground_campaign is None:
        return []
    return magnetic_grids.block_scopes(
        ground_campaign.grids,
        ground_campaign.transform,
        ground_campaign.coverage,
        label="Ground walking block",
        notes=(_prediction_note(ground_campaign.metrics, prefix="grid_"),),
    )


def _write_map_sheets(output_dir, data_prefix, *, state: ProcessingState, **kwargs):
    """The PNG map sheets of every 2-D grid, counted in the campaign metrics."""

    sheets = magnetic_grids.write_map_sheets(
        output_dir, data_prefix, status=state.status.value, **kwargs
    )
    state.metrics["map_sheets"] = sum(1 for path in sheets if path.suffix == ".png")
    return sheets


def _target_coverage_evidence(
    targets, coverage, production: bool
) -> dict[str, dict[str, float | str | bool]]:
    if targets is None or targets.empty:
        return {}
    crs = coverage.crs
    if (
        crs is None
        or not crs.is_projected
        or len(crs.axis_info) < 2
        or any(axis.unit_conversion_factor != 1 for axis in crs.axis_info[:2])
    ):
        raise MagneticCampaignError("Magnetic coverage requires a declared projected CRS in metres")
    if targets.crs is None:
        raise MagneticCampaignError("Magnetic coverage targets require a declared CRS")
    if (
        "target_id" not in targets
        or targets["target_id"].isna().any()
        or targets["target_id"].astype(str).str.strip().eq("").any()
        or targets["target_id"].astype(str).duplicated().any()
    ):
        raise MagneticCampaignError(
            "Magnetic coverage targets require unique nonempty target_id values"
        )
    if targets.crs != coverage.crs:
        targets = targets.to_crs(coverage.crs)
    for label, geometries in (("targets", targets.geometry), ("coverage", coverage.geometry)):
        if any(
            geometry is None
            or geometry.geom_type not in {"Polygon", "MultiPolygon"}
            or geometry.is_empty
            or not geometry.is_valid
            or not np.isfinite(geometry.area)
            or geometry.area <= 0
            for geometry in geometries
        ):
            raise MagneticCampaignError(
                f"Magnetic {label} must contain valid nonempty polygons with finite positive area"
            )
    observed = coverage.geometry.union_all()
    evidence = {}
    for row in targets.itertuples():
        target_area = float(row.geometry.area)
        overlap_area = min(target_area, float(row.geometry.intersection(observed).area))
        evidence[str(row.target_id)] = {
            "target_area_m2": target_area,
            "overlap_area_m2": overlap_area,
            "coverage_fraction": overlap_area / target_area,
            "processing_production": bool(production),
            "interpreted_coverage": bool(production and overlap_area > 0),
            "area_crs": crs.to_string(),
            "support_basis": "geometric overlap with the union of survey_coverage magnetic "
            "acquisition footprints; not survey resolution, model support or general geophysics completion",
        }
    return evidence


def _re_exports(inputs, point_records) -> list[str]:
    """Labels of survey files that were read but contributed no row of their own.

    Such a file is a re-export of readings the campaign already holds - the same survey saved
    again as a GeoPackage beside its shapefile, say. It was consumed and it is cited, but it is
    not an acquisition that failed the flight filters, and listing it as one misstates the gap.
    """

    labels = qaqc.source_labels((*inputs.survey, *inputs.point_survey))
    return sorted(
        labels[Path(record["source"])]
        for record in point_records
        if record["rows"] and not record["new_rows"] and Path(record["source"]) in labels
    )


def _provenance(inputs, exports, lines, observations, ground_campaign, *, point_records=()):
    export_by_source = {item.source.resolve(): item for item in exports}
    point_record_by_source = {Path(record["source"]): record for record in point_records}
    labels = qaqc.source_labels((*inputs.survey, *inputs.point_survey))
    rows = []
    roles = (
        (inputs.survey, "airborne survey"),
        (inputs.point_survey, "airborne point survey"),
        (inputs.base, "base magnetometer"),
        (inputs.vendor_compensation, "vendor platform compensation"),
        (inputs.navigation, "precision navigation"),
        (inputs.ground_survey, "ground walking magnetic survey"),
        (inputs.reports, "campaign QA/QC report"),
    )
    for paths, role in roles:
        for path in paths:
            export = export_by_source.get(path.resolve())
            rows.append(
                {
                    "source_file": path.name,
                    "source_path": str(path.resolve()),
                    "role": role,
                    "sha256": acquisition.sha256(path),
                    "bytes": path.stat().st_size,
                    "cache_metadata": str(export.metadata) if export else "",
                }
            )
            row = rows[-1]
            if role in {"airborne survey", "airborne point survey"}:
                label = labels[path]
                owned_lines = lines["source_stem"].astype(str).str.split("#").str[0].eq(label)
                owned_observations = (
                    observations["source_file"]
                    .astype(str)
                    .str.split("#")
                    .str[0]
                    .isin((label, label + path.suffix))
                )
                line_count = int(owned_lines.sum())
                full_measurement_paths = (
                    int((owned_lines & lines["line_acceptance"].eq("ALL_VALID_MEASUREMENTS")).sum())
                    if "line_acceptance" in lines
                    else 0
                )
                row.update(
                    {
                        "processing_disposition": (
                            "RETAINED_FOR_INTERPRETATION"
                            if line_count
                            else "QA_ONLY_NO_PRODUCTION_LINE"
                        ),
                        "production_lines": line_count - full_measurement_paths,
                        "acquisition_paths": full_measurement_paths,
                        "retained_observations": int(owned_observations.sum()),
                        "sampling_rate_hz": float(
                            lines.loc[owned_lines, "sampling_rate_hz"].median()
                        )
                        if line_count and "sampling_rate_hz" in lines
                        else 10
                        if role == "airborne survey"
                        else None,
                        "line_acceptance": ";".join(
                            sorted(set(lines.loc[owned_lines, "line_acceptance"].astype(str)))
                        )
                        if line_count and "line_acceptance" in lines
                        else "",
                    }
                )
                if role == "airborne point survey":
                    from mining_pipeline.core.magnetics.points import fingerprint

                    digest, components = fingerprint(path)
                    row.update(
                        sha256=digest,
                        bytes=sum(c["bytes"] for c in components),
                        source_components=json.dumps(components),
                    )
                record = point_record_by_source.get(path)
                if record is not None:
                    row.update(
                        input_rows=int(record["rows"]),
                        rows_repeating_earlier_inputs=int(record["native_duplicates"]),
                        within_file_duplicate_rows=int(record["point_duplicates"]),
                        new_rows=int(record["new_rows"]),
                    )
                    if role == "airborne point survey":
                        row["point_rows"] = int(record["rows"])
                    if "source_id" in record:
                        row["normalized_source_id"] = record["source_id"]
                    if record["rows"] and not record["new_rows"]:
                        row["processing_disposition"] = "DUPLICATE_RE_EXPORT_NO_NEW_ROWS"
            elif role == "ground walking magnetic survey" and ground_campaign is not None:
                owned = ground_campaign.observations["source_file"].astype(str).eq(path.name)
                row.update(
                    {
                        "processing_disposition": "RETAINED_FOR_GROUND_INTERPRETATION",
                        "production_lines": int(
                            ground_campaign.lines["source_stem"]
                            .astype(str)
                            .str.contains(path.name, regex=False)
                            .sum()
                        ),
                        "retained_observations": int(owned.sum()),
                        "sampling_rate_hz": 1,
                        "line_acceptance": "RECONSTRUCTED_GROUND_LINE",
                    }
                )
            elif role == "campaign QA/QC report":
                row["processing_disposition"] = "CONSUMED_AS_QA_CONTEXT"
            else:
                row["processing_disposition"] = "CONSUMED_AS_CORRECTION_OR_QA_INPUT"
    return rows


def _drape_terrain_fallback(
    observations,
    dem_path: Path | None,
    output_dir: Path,
    *,
    data_prefix: str,
    target_epsg: int,
    vertical_offset_m: float,
    state: ProcessingState,
):
    """Terrain beyond the DEM from a draped flight, used only where the flight proves the drape.

    The clearance is measured against the DEM where both exist and the drape is accepted only
    inside :mod:`core.magnetics.drape_terrain`'s spread and correlation limits. The recovered
    surface is written beside the campaign and returned as the terrain for everything downstream;
    inside the DEM it carries the DEM resampled to the recovery grid, so readings the DEM already
    reached keep their own sample. Returns ``(observations, terrain_path)``.
    """

    from mining_pipeline.core.magnetics import drape_terrain
    from mining_pipeline.core.magnetics.processing import _sample_raster

    if dem_path is None or not Path(dem_path).is_file():
        state.metrics["terrain_source"] = "none"
        return observations, dem_path
    missing = observations["terrain_raw_m"].isna().to_numpy()
    observations["terrain_source"] = np.where(missing, "none", "dem")
    if not missing.any():
        state.metrics["terrain_source"] = "dem"
        return observations, dem_path
    try:
        recovered = drape_terrain.write_drape_terrain(
            observations.geometry.x.to_numpy(float),
            observations.geometry.y.to_numpy(float),
            observations["gps_altitude_m"].to_numpy(float),
            Path(output_dir) / "terrain" / f"{data_prefix}_Phase11_Drape_Derived_Terrain_v01.tif",
            reference_dem_paths=(Path(dem_path),),
            target_epsg=target_epsg,
        )
    except ValueError as exc:
        state.metrics["terrain_source"] = "dem (partial)"
        state.gaps.append(
            f"Terrain under {int(missing.sum())} of {len(observations)} readings lies beyond the "
            f"DEM and was not recovered from the flight: {exc}."
        )
        return observations, dem_path
    sampled = np.asarray(_sample_raster(recovered.path, observations.loc[missing]), dtype=float)
    filled = np.flatnonzero(missing)[np.isfinite(sampled)]
    raw = observations["terrain_raw_m"].to_numpy(float).copy()
    raw[filled] = sampled[np.isfinite(sampled)]
    observations["terrain_raw_m"] = raw
    observations["terrain_m"] = raw + float(vertical_offset_m)
    observations["agl_m"] = observations["gps_altitude_m"] - observations["terrain_m"]
    source = observations["terrain_source"].to_numpy(object)
    source[filled] = "drape-derived"
    observations["terrain_source"] = source
    measurement = recovered.measurement
    state.metrics.update(
        {
            "terrain_source": "dem+drape-derived",
            "drape_terrain_readings": int(len(filled)),
            "drape_terrain_clearance_m": float(recovered.metadata["clearance_m"]),
            "drape_terrain_vertical_uncertainty_m": float(measurement.spread_m),
            "drape_terrain_relief_m": float(measurement.relief_m),
            "drape_terrain_clearance_correlation": float(measurement.correlation),
            "drape_terrain_readings_compared": int(measurement.readings),
            "drape_terrain_cell_m": float(recovered.cell_m),
        }
    )
    state.gaps.append(
        f"Terrain under {len(filled)} of {len(observations)} readings is drape-derived: flight "
        f"altitude less the {recovered.metadata['clearance_m']:.1f} m clearance measured against "
        f"{Path(dem_path).name} over {measurement.readings} readings ({measurement.reason}). Its "
        f"vertical uncertainty is about {measurement.spread_m:.1f} m on a {recovered.cell_m:g} m "
        "grid, interpolated between flight lines; terrain clearance, inversion surface and depths "
        "there carry that uncertainty."
    )
    return observations, recovered.path


def _levelling_evidence(crossovers):
    """The crossovers that count as levelling evidence; QA-only ones stay in the record only."""

    if crossovers.empty or "qa_only" not in crossovers:
        return crossovers.copy()
    return crossovers.loc[~crossovers["qa_only"].astype(bool)].copy()


def _level_survey(observations, crossovers):
    """Tie-line levelling of the survey, applied wherever its crossover network reaches.

    Vendor heading compensation is not a prerequisite: the crossovers are compared with the same
    corrections as the readings (:func:`corrections.correct_crossover_residuals`), so the line
    offsets they give are the readings' own. That holds where the base record covers only part
    of the survey too, because each side of a crossover is base-corrected exactly when a reading
    taken at its time is; a line flown outside the base record keeps its diurnal variation, and
    its offset absorbs the level part of it. The offsets are applied when they reduce the
    crossover misfit. A line no tie crosses has no offset to solve and keeps its own level; each
    part of the network is levelled about its own mean, so it stays at the level the survey
    recorded.

    The offsets are solved before the grids exist, so each crossover is weighted by its sensor
    noise alone. Whether the result is accepted is decided once the levelled field's vertical
    gradient is known (:func:`_accept_levelling`).

    Returns ``(observations, offsets, metrics, reason)``. ``offsets`` is empty when nothing was
    applied, and ``reason`` then says why.
    """

    unlevelled = observations.copy()
    unlevelled["line_level_offset_nt"] = 0.0
    unlevelled["levelled_nt"] = unlevelled["tmi_anomaly_nt"]
    metrics: dict[str, object] = {"level_applied": False, "crossover_count": len(crossovers)}
    if crossovers.empty:
        return (
            unlevelled,
            {},
            metrics,
            "no crossover between a tie and a production line holds readings at a common "
            "position within the height tolerance",
        )
    solved, offsets = corrections.level_lines(observations, crossovers)
    before = survey_lines.rms(crossovers["residual_nt"])
    after = survey_lines.rms(
        survey_lines.crossover_residuals_after(crossovers, offsets, residual_column="residual_nt")
    )
    metrics["crossover_rmse_before_nt"] = before
    metrics["crossover_rmse_after_nt"] = after
    if not after < before:
        return unlevelled, {}, metrics, "the solved offsets do not reduce the crossover misfit"
    metrics["level_applied"] = True
    return solved, offsets, metrics, ""


def _join_network_parts(observations, crossovers, offsets, lines, settings):
    """Tie the parts of each block's crossover network through their overlap, before gridding.

    Only a network the crossover levelling was applied to has parts to join. Every join with
    enough line and reading pairs is applied here, its parts shifted by the median of its
    ties (:func:`corrections.join_parts`); whether it is accepted is decided once the grid
    exists (:func:`_refine_levelling`), as for the crossovers. Returns ``(observations,
    offsets, overlap)``, ``overlap`` being ``None`` when nothing was levelled.
    """

    if not offsets:
        return observations, offsets, None
    overlap = corrections.overlap_ties(
        observations,
        _levelling_evidence(crossovers),
        lines,
        radius_m=settings.overlap_tie_radius_m,
        height_tolerance_m=settings.crossover_height_tolerance_m,
        min_line_pairs=settings.overlap_tie_min_line_pairs,
        min_reading_pairs=settings.overlap_tie_min_reading_pairs,
    )
    return corrections.join_parts(observations, offsets, overlap, accepted_only=False)


def _refine_levelling(
    observations, crossovers, offsets, overlap, lines, coverage, *, gridded, settings, regrid
):
    """Accept or undo the overlap joins and microlevel lines, once the field is gridded.

    ``gridded`` is :func:`interpretation.build_interpretation_grids`'s result for
    ``observations``, and ``regrid`` grids changed readings again. A join's ties are judged
    with the gradients of the grid it was applied to (:func:`corrections.accept_overlap_ties`),
    against the tolerance the block's crossover misfit is held to on the same grid; a join not
    accepted is undone, each of its parts keeping its own level, and the field is regridded.
    Lines are then microlevelled (:func:`_microlevel`).

    Returns ``(observations, offsets, overlap, gridded, microlevelled, metrics)``:
    ``microlevelled`` holds one record per microlevelled line, and ``metrics`` how far the
    final grid moved from the first under the readings microlevelling left alone.
    """

    observations = observations.copy()
    observations["microlevel_nt"] = 0.0
    first_field = gridded[0]["residual_tmi"]
    factor = float(settings.crossover_uncertainty_factor)
    evidence = _levelling_evidence(crossovers) if offsets else crossovers.iloc[:0]
    if not evidence.empty:
        evidence = corrections.add_height_uncertainty(
            evidence,
            anomalies.grid_values_at(
                gridded[0]["first_vertical_derivative"],
                gridded[1],
                evidence.geometry.x,
                evidence.geometry.y,
            ),
        )
        evidence["residual_after_nt"] = survey_lines.crossover_residuals_after(
            evidence, offsets, residual_column="residual_nt"
        )
    _status, blocks = survey_lines.levelling_verdicts(
        evidence,
        lines,
        unit="nt",
        uncertainty_factor=factor,
        uncertainty_terms=corrections.CROSSOVER_UNCERTAINTY_TERMS,
    )
    if overlap is not None and overlap.joins:
        grids, transform = gridded[0], gridded[1]

        def gradient(name):
            return anomalies.grid_values_at(
                grids[name], transform, overlap.ties["easting_m"], overlap.ties["northing_m"]
            )

        overlap = corrections.accept_overlap_ties(
            overlap,
            vertical_gradient_nt_per_m=gradient("first_vertical_derivative"),
            horizontal_gradient_nt_per_m=gradient("horizontal_gradient"),
            uncertainty_factor=factor,
            block_tolerance_nt={block["block_id"]: block["tolerance_nt"] for block in blocks},
        )
        if any(join["applied"] and not join["accepted"] for join in overlap.joins):
            observations, offsets, overlap = corrections.join_parts(
                observations, offsets, overlap, accepted_only=True
            )
            gridded = regrid(observations)
    observations, gridded, microlevelled = _microlevel(
        observations, lines, coverage, blocks, gridded, settings=settings, regrid=regrid
    )
    final_field = gridded[0]["residual_tmi"]
    metrics = (
        {}
        if final_field is first_field
        else _regrid_change(first_field, final_field, gridded[1], observations)
    )
    return observations, offsets, overlap, gridded, microlevelled, metrics


def _microlevel_targets(lines, coverage, blocks, settings) -> list[dict]:
    """The lines of each block to microlevel, with the block's line direction and spacing.

    Untied production lines are chosen in a block whose levelling passed: a block whose
    levelling failed, or that no tie crosses, has no tied neighbour to bring a line to. With
    ``microlevel_all_lines`` every production line of every block is chosen. The filter needs
    parallel flight lines a measured spacing apart, so all-valid surveys are not microlevelled.
    """

    if settings.survey_selection != "production_lines" or "line_spacing_m" not in coverage:
        return []
    spacing = {
        str(block_id): float(value)
        for block_id, value in zip(coverage["block_id"], coverage["line_spacing_m"], strict=True)
    }
    passed = {survey_lines.LEVEL_ACCEPTED, survey_lines.LEVEL_PARTLY_ACCEPTED}
    targets = []
    for block in blocks:
        own = lines.loc[lines["block_id"].astype(str).eq(block["block_id"])]
        production = own.loc[own["line_role"].eq("production")] if "line_role" in own else own
        line_spacing = spacing.get(block["block_id"], float("nan"))
        if production.empty or not np.isfinite(line_spacing):
            continue
        identifiers = set(production["line_id"].astype(str))
        untied = set(block["untied_lines"]) & identifiers
        if settings.microlevel_all_lines:
            chosen = identifiers
        elif settings.microlevel_untied_lines and block["verdict"] in passed:
            chosen = untied
        else:
            continue
        if chosen:
            targets.append(
                {
                    "block_id": block["block_id"],
                    "lines": sorted(chosen),
                    "untied": untied,
                    "azimuth_deg": survey_lines.dominant_axis(production),
                    "line_spacing_m": line_spacing,
                }
            )
    return targets


def _microlevel(observations, lines, coverage, blocks, gridded, *, settings, regrid):
    """Microlevel lines in passes until each has converged or the pass limit is reached.

    A production line no tie crosses keeps the level it was flown at, and shows as a stripe
    when that level differs from its tied neighbours'. Each pass removes the grid's
    line-parallel corrugation (:func:`corrections.decorrugation_noise`) from the chosen lines
    (:func:`_microlevel_targets`) and from no others (:func:`corrections.microlevel_pass`), and
    the field is regridded. One pass removes only part of a line's level error, because the
    equivalent-source grid spreads a single line's offset over about two line spacings and the
    across-line high-pass keeps only its narrow part; the next pass finds part of the rest. A
    line stops once its median change falls below ``microlevel_convergence_nt``, and no line
    takes more than ``microlevel_max_passes`` passes or more than ``microlevel_limit_nt`` in all.

    Returns ``(observations, gridded, records)``, one record per line corrected: its block and
    scope (``untied``, or ``all`` for a tied line under ``microlevel_all_lines``), the summary
    of :func:`corrections.microlevel_summary`, the passes it took with each pass's median
    change, and the median corrugation left on it in the final grid.
    """

    targets = _microlevel_targets(lines, coverage, blocks, settings)
    history: dict[str, list[float]] = {line: [] for target in targets for line in target["lines"]}
    active = set(history)
    for _pass in range(settings.microlevel_max_passes if targets else 0):
        grids, transform = gridded[0], gridded[1]
        corrected = False
        for target in targets:
            chosen = [line for line in target["lines"] if line in active]
            if not chosen:
                continue
            noise = corrections.decorrugation_noise(
                grids["residual_tmi"],
                settings.grid_spacing_m,
                azimuth_deg=target["azimuth_deg"],
                line_spacing_m=target["line_spacing_m"],
            )
            observations, changes = corrections.microlevel_pass(
                observations,
                noise,
                transform,
                line_ids=chosen,
                limit_nt=settings.microlevel_limit_nt,
                min_change_nt=settings.microlevel_convergence_nt,
            )
            for line in chosen:
                if line in changes:
                    history[line].append(changes[line])
                else:
                    active.discard(line)
            corrected = corrected or bool(changes)
        if not corrected:
            break
        gridded = regrid(observations)
    records = []
    for target in targets:
        done = [line for line in target["lines"] if history[line]]
        if not done:
            continue
        noise = corrections.decorrugation_noise(
            gridded[0]["residual_tmi"],
            settings.grid_spacing_m,
            azimuth_deg=target["azimuth_deg"],
            line_spacing_m=target["line_spacing_m"],
        )
        for record in corrections.microlevel_summary(
            observations, done, limit_nt=settings.microlevel_limit_nt
        ):
            line = record["line_id"]
            own = observations.loc[observations["line_id"].astype(str).eq(line)]
            left = anomalies.grid_values_at(noise, gridded[1], own["easting_m"], own["northing_m"])
            records.append(
                {
                    "block_id": target["block_id"],
                    "scope": "untied" if line in target["untied"] else "all",
                    **record,
                    "microlevel_passes": len(history[line]),
                    "microlevel_pass_nt": history[line],
                    "microlevel_remaining_nt": float(np.nanmedian(left))
                    if np.isfinite(left).any()
                    else float("nan"),
                }
            )
    return observations, gridded, records


def _regrid_change(before, after, transform, observations) -> dict[str, float]:
    """How far regridding moved the field under the readings microlevelling left alone.

    Those readings are unchanged, so the grid under them moves only where a microlevelled
    line's stripe had spread into its neighbours, or where an overlap join was undone.
    """

    untouched = observations.loc[observations["microlevel_nt"].eq(0.0)]
    change = np.abs(
        anomalies.grid_values_at(after, transform, untouched["easting_m"], untouched["northing_m"])
        - anomalies.grid_values_at(
            before, transform, untouched["easting_m"], untouched["northing_m"]
        )
    )
    change = change[np.isfinite(change)]
    if not change.size:
        return {}
    return {
        "regrid_change_untouched_median_nt": float(np.median(change)),
        "regrid_change_untouched_p95_nt": float(np.percentile(change, 95)),
        "regrid_change_untouched_max_nt": float(np.max(change)),
    }


_LEVEL_WORDS = {
    survey_lines.LEVEL_ACCEPTED: "accepted",
    survey_lines.LEVEL_PARTLY_ACCEPTED: "partly accepted",
    survey_lines.LEVEL_REJECTED: "rejected",
    survey_lines.LEVEL_NOT_LEVELLED: "not levelled",
}


def _accept_levelling(
    state,
    crossovers,
    offsets,
    lines,
    coverage,
    *,
    vertical_gradient,
    transform,
    settings,
    reason: str,
    overlap=None,
    microlevelled=(),
):
    """Whether the levelled field is accepted, line by line and block by block.

    A crossover compares two readings up to ``crossover_height_tolerance_m`` apart in height, so
    its uncertainty adds the field's change over that separation to the sensor noise: the
    absolute first vertical derivative of the gridded field in the crossover's cell times the
    height separation (:func:`corrections.add_height_uncertainty`). The derivative is the
    levelled field's, because the stripes of an unlevelled field would raise it by themselves.
    It is the gradient on the grid's prediction surface, at the block's median clearance rather
    than at each reading's own height, and the Fourier derivative treats the draped grid as
    level.

    Network parts joined by an accepted overlap tie (``overlap``, from
    :func:`_refine_levelling`) count as one network. The verdicts of
    :func:`survey_lines.levelling_verdicts`, the overlap joins and the ``microlevelled`` lines go
    to the flight lines, the survey coverage, the metrics and the checks. A survey not wholly
    accepted gets a data-gap sentence, and each block a map-sheet note.

    Returns ``(crossovers, lines, coverage, notes)``: ``notes`` maps each block to its sheet
    note, and ``""`` to the merged field's note when the survey is not wholly accepted.
    """

    if not crossovers.empty:
        crossovers = corrections.add_height_uncertainty(
            crossovers,
            anomalies.grid_values_at(
                vertical_gradient, transform, crossovers.geometry.x, crossovers.geometry.y
            ),
        )
        crossovers["residual_after_nt"] = survey_lines.crossover_residuals_after(
            crossovers, offsets, residual_column="residual_nt"
        )
    evidence = _levelling_evidence(crossovers)
    factor = float(settings.crossover_uncertainty_factor)
    status, blocks = survey_lines.levelling_verdicts(
        evidence,
        lines,
        unit="nt",
        uncertainty_factor=factor,
        joins=None if overlap is None else overlap.accepted_ties(),
        uncertainty_terms=corrections.CROSSOVER_UNCERTAINTY_TERMS,
    )
    beyond = _beyond_height_tolerance(crossovers, lines)
    joins = [] if overlap is None else overlap.joins
    for block in blocks:
        block["beyond_height_tolerance"] = beyond.get(block["block_id"], 0)
        block["overlap_joins"] = [
            _overlap_record(join, overlap, lines)
            for join in joins
            if join["block_id"] == block["block_id"]
        ]
        block["microlevelled_lines"] = [
            {key: value for key, value in record.items() if key != "block_id"}
            for record in microlevelled
            if record["block_id"] == block["block_id"]
        ]
    verdict = survey_lines.campaign_level_verdict(blocks)
    levelled = verdict in {survey_lines.LEVEL_ACCEPTED, survey_lines.LEVEL_PARTLY_ACCEPTED}
    complete = bool(blocks) and all(
        not block["untied_lines"] and block["network_parts"] == 1 for block in blocks
    )

    lines = lines.copy()
    identifiers = lines["line_id"].astype(str)
    for column in status.columns:
        lines[column] = identifiers.map(status[column]).to_numpy()
    lines["line_level_offset_nt"] = [float(offsets.get(line, 0.0)) for line in lines["line_id"]]
    part_of = {} if overlap is None else overlap.part_of()
    shifts = {} if overlap is None else overlap.shifts
    lines["level_part_offset_nt"] = [
        float(shifts.get(part_of.get(line, 0), 0.0)) for line in identifiers
    ]
    micro = {record["line_id"]: record for record in microlevelled}
    lines["microlevelled"] = identifiers.isin(micro).to_numpy()
    lines["microlevel_scope"] = [
        micro[line]["scope"] if line in micro else "" for line in identifiers
    ]
    for column in (
        "microlevel_nt",
        "microlevel_max_abs_nt",
        "microlevel_limited_fraction",
        "microlevel_remaining_nt",
    ):
        lines[column] = [
            float(micro[line][column]) if line in micro else float("nan") for line in identifiers
        ]
    lines["microlevel_passes"] = [
        int(micro[line]["microlevel_passes"]) if line in micro else 0 for line in identifiers
    ]
    lines["microlevel_pass_nt"] = [
        ", ".join(f"{value:+.2f}" for value in micro[line]["microlevel_pass_nt"])
        if line in micro
        else ""
        for line in identifiers
    ]
    by_block = {block["block_id"]: block for block in blocks}
    coverage = coverage.copy()
    records = [by_block.get(str(block_id), {}) for block_id in coverage["block_id"]]
    coverage["level_verdict"] = [
        record.get("verdict", survey_lines.LEVEL_NOT_LEVELLED) for record in records
    ]
    coverage["level_untied_lines"] = [
        ",".join(record.get("untied_lines", ())) for record in records
    ]
    coverage["level_network_parts"] = [record.get("network_parts", 0) for record in records]
    coverage["level_overlap_joins"] = [
        "; ".join(_overlap_clause(join) for join in record.get("overlap_joins", ()))
        for record in records
    ]
    coverage["level_microlevelled_lines"] = [
        ", ".join(
            f"{line['line_id']} {line['microlevel_nt']:+.2f} nT"
            for line in record.get("microlevelled_lines", ())
            if line["scope"] == "untied"
        )
        for record in records
    ]
    coverage["level_microlevelled_all_lines"] = [
        any(line["scope"] == "all" for line in record.get("microlevelled_lines", ()))
        for record in records
    ]
    coverage["level_crossovers"] = [record.get("crossovers", 0) for record in records]
    for column, key in (
        ("level_rms_before_nt", "rms_before_nt"),
        ("level_rms_after_nt", "rms_after_nt"),
        ("level_tolerance_nt", "tolerance_nt"),
    ):
        coverage[column] = [float(record.get(key, float("nan"))) for record in records]

    def column_rms(name):
        return survey_lines.rms(survey_lines.finite_column(evidence, name))

    gradient = survey_lines.finite_column(evidence, "vertical_gradient_nt_per_m")
    untied = [line for block in blocks for line in block["untied_lines"]]
    everything = any(record["scope"] == "all" for record in microlevelled)
    scope = "all lines (opt-in)" if everything else "untied lines" if microlevelled else "none"
    state.metrics.update(
        {
            "level_verdict": verdict,
            "levelled": levelled,
            "level_network_complete": complete,
            "level_tied_lines": int(sum(block["tied_lines"] for block in blocks)),
            "level_untied_lines": ",".join(untied),
            "level_blocks": json.dumps([_finite_json(block) for block in blocks], sort_keys=True),
            "crossover_uncertainty_rms_nt": column_rms("uncertainty_nt"),
            "crossover_noise_uncertainty_rms_nt": column_rms("noise_uncertainty_nt"),
            "crossover_height_uncertainty_rms_nt": column_rms("height_uncertainty_nt"),
            "crossover_vertical_gradient_median_nt_per_m": (
                float(np.median(gradient)) if gradient.size else float("nan")
            ),
            "crossover_uncertainty_basis": (
                "sensor noise interpolated to each crossover, and the absolute first vertical "
                "derivative of the levelled field's grid at the crossover times the two "
                "readings' height separation, added in quadrature"
            ),
            "level_tolerance_nt": factor * column_rms("uncertainty_nt"),
            "crossovers_beyond_height_tolerance": int(sum(beyond.values())),
            "level_overlap_joined": int(sum(join.get("accepted", False) for join in joins)),
            "level_microlevelled_lines": ",".join(record["line_id"] for record in microlevelled),
            "microlevel_scope": scope,
            "microlevel_passes": max(
                (record["microlevel_passes"] for record in microlevelled), default=0
            ),
            "microlevel_max_passes": int(settings.microlevel_max_passes),
            "microlevel_convergence_nt": float(settings.microlevel_convergence_nt),
            "microlevel_limit_nt": float(settings.microlevel_limit_nt),
            "microlevel_method": corrections.MICROLEVEL_METHOD,
        }
    )
    if everything:
        state.metrics["microlevel_warning"] = corrections.MICROLEVEL_ALL_LINES_WARNING
        state.gaps.append(f"Microlevelling: {corrections.MICROLEVEL_ALL_LINES_WARNING}.")
    state.checks["tie_line_network_complete"] = complete
    state.checks["tie_line_leveling_passed"] = levelled
    if levelled:
        state.advance(CampaignStage.LEVELLED)
    sentences = []
    if reason:
        sentences.append(f"No tie-line levelling offsets applied: {reason}.")
    if verdict != survey_lines.LEVEL_ACCEPTED and not evidence.empty:
        sentences.append(
            f"Tie-line levelling {_LEVEL_WORDS[verdict]}: "
            + "; ".join(
                f"{block['block_id']}: {_level_account(block, settings)}"
                for block in blocks
                if block["verdict"] != survey_lines.LEVEL_ACCEPTED
            )
            + "."
        )
    if sentences:
        state.gaps.append(" ".join(sentences))
    warning = f" Note: {corrections.MICROLEVEL_ALL_LINES_WARNING}."
    notes = {
        block["block_id"]: (
            f"Tie-line levelling {_LEVEL_WORDS[block['verdict']]}: "
            f"{_level_account(block, settings)}."
            + (
                warning
                if any(line["scope"] == "all" for line in block["microlevelled_lines"])
                else ""
            )
        )
        for block in blocks
    }
    if verdict != survey_lines.LEVEL_ACCEPTED or everything:
        micro = [record["line_id"] for record in microlevelled if record["line_id"] in untied]
        own_level = [line for line in untied if line not in micro]
        notes[""] = (
            f"Tie-line levelling {_LEVEL_WORDS[verdict]}"
            + (f"; lines without a tie microlevelled: {', '.join(micro)}" if micro else "")
            + (
                f"; lines without a tie keep their own level: {', '.join(own_level)}"
                if own_level
                else ""
            )
            + "."
            + (warning if everything else "")
        )
    return crossovers, lines, coverage, notes


def _beyond_height_tolerance(crossovers, lines) -> dict[str, int]:
    """Per block, the crossovers the height tolerance keeps out of the levelling evidence."""

    if crossovers.empty or "support_status" not in crossovers:
        return {}
    block_of = dict(zip(lines["line_id"].astype(str), lines["block_id"].astype(str), strict=True))
    beyond = crossovers.loc[crossovers["support_status"].eq("different_height_comparison")]
    return beyond["line_a"].astype(str).map(block_of).value_counts().to_dict()


def _level_account(block, settings) -> str:
    """A block's levelling in clauses: its misfit against the tolerance, then what it lacks."""

    if not block["crossovers"]:
        return "no tie crosses it, so every line keeps its own level"
    within = "within" if block["rms_after_nt"] <= block["tolerance_nt"] else "beyond"
    findings = [
        f"{block['crossovers']} crossovers, misfit RMS {block['rms_before_nt']:.2f} nT before and "
        f"{block['rms_after_nt']:.2f} nT after levelling, {within} "
        f"{settings.crossover_uncertainty_factor:g} times the {block['uncertainty_rms_nt']:.2f} nT "
        "crossover uncertainty of sensor noise and height separation"
    ]
    microlevelled = {
        line["line_id"]: line
        for line in block.get("microlevelled_lines", ())
        if line["line_id"] in block["untied_lines"]
    }
    untied = [line for line in block["untied_lines"] if line not in microlevelled]
    if microlevelled:
        passes = max(record["microlevel_passes"] for record in microlevelled.values())
        findings.append(
            f"{len(microlevelled)} line(s) no tie crosses are microlevelled in up to {passes} "
            "pass(es), removing a median "
            + ", ".join(
                f"{record['microlevel_nt']:+.2f} nT from {line}"
                for line, record in microlevelled.items()
            )
            + f" (at most {settings.microlevel_limit_nt:g} nT a reading)"
        )
    if untied:
        findings.append(
            f"{len(untied)} line(s) no tie crosses keep their own level ({', '.join(untied)})"
        )
    findings.extend(_overlap_clause(join) for join in block.get("overlap_joins", ()))
    if block["network_parts"] > 1:
        findings.append(
            f"the network falls into {block['network_parts']} parts that nothing joins, "
            "each levelled about its own mean as a separate sub-block (ties "
            + " | ".join(", ".join(ties) for ties in block["part_ties"])
            + ")"
        )
    if block["beyond_height_tolerance"]:
        findings.append(
            f"{block['beyond_height_tolerance']} crossover(s) beyond the "
            f"{settings.crossover_height_tolerance_m:g} m height tolerance are QA only"
        )
    return "; ".join(findings)


def _overlap_record(join, overlap, lines) -> dict:
    """An overlap join with the tie lines of its two parts and its line-pair ties."""

    roles = (
        dict(zip(lines["line_id"].astype(str), lines["line_role"].astype(str), strict=True))
        if "line_role" in lines
        else {}
    )

    def ties_of(number):
        part = overlap.parts[number - 1]
        return [line for line in part if roles.get(line) == "tie"] or part

    own = overlap.ties.loc[
        overlap.ties["part_a"].eq(join["part_a"]) & overlap.ties["part_b"].eq(join["part_b"])
    ]
    columns = [
        column
        for column in (
            "line_a",
            "line_b",
            "pairs",
            "residual_nt",
            "residual_after_nt",
            "uncertainty_nt",
            "distance_m",
            "height_separation_m",
        )
        if column in own
    ]
    return {
        **join,
        "ties_a": ties_of(join["part_a"]),
        "ties_b": ties_of(join["part_b"]),
        "shift_a_nt": float(overlap.shifts.get(join["part_a"], 0.0)),
        "shift_b_nt": float(overlap.shifts.get(join["part_b"], 0.0)),
        "line_pair_ties": own[columns].to_dict("records"),
    }


def _overlap_clause(join) -> str:
    """One overlap join in words: the parts, the offset found, and whether it joined them."""

    offset = join["offset_nt"]
    measured = (
        f"the first reads {abs(offset):.2f} ± {join['standard_error_nt']:.2f} nT "
        f"{'lower' if offset < 0 else 'higher'} on {join['line_pairs']} line pairs "
        f"({join['pairs']} reading pairs"
    )
    parts = f"the parts tied by {', '.join(join['ties_a'])} and by {', '.join(join['ties_b'])}"
    if join.get("accepted"):
        return (
            f"{parts} are joined through their overlap: {measured}; misfit RMS "
            f"{join['rms_after_nt']:.2f} nT, tolerance {join['tolerance_nt']:.2f} nT)"
        )
    if not join["sufficient"]:
        reason = "too few line or reading pairs"
    elif not join.get("rms_after_nt", float("nan")) <= join.get("tolerance_nt", float("nan")):
        reason = (
            f"misfit RMS {join.get('rms_after_nt', float('nan')):.2f} nT beyond "
            f"{join.get('tolerance_nt', float('nan')):.2f} nT"
        )
    else:
        reason = (
            "standard error beyond the "
            f"{join.get('block_tolerance_nt', float('nan')):.2f} nT levelling tolerance"
        )
    return f"{parts} overlap but are not joined ({reason}): {measured})"


def _finite_json(value):
    """``value`` with non-finite floats as ``None`` and NumPy scalars as Python ones, for JSON."""

    if isinstance(value, dict):
        return {str(key): _finite_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite_json(item) for item in value]
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def _finite_or(value, default: float) -> float:
    try:
        number = float(value)
    except TypeError, ValueError:
        return default
    return number if np.isfinite(number) else default


def _set_aside_base_gaps(base) -> list[str]:
    if base is None:
        return []
    return [
        f"Base file set aside: {Path(item['paths'][0]).name}: {item['reason']}."
        for item in base.attrs.get("base_rejected_sources", ())
    ]


def run_inversions(*args, **kwargs):
    """The numerical magnetic inversions with the shared model products rendered beside them."""

    from mining_pipeline.core.magnetics.numerical_inversion import run_inversions as solve
    from mining_pipeline.products.magnetic_inversion import _write_qgis_products

    return solve(*args, render_products=_write_qgis_products, **kwargs)


def _inversion_execution_allowed(*, terrain_complete: bool, mode: str) -> bool:
    if mode == "off":
        return False
    if mode not in {"auto", "scalar", "both"}:
        raise MagneticCampaignError(f"Unsupported inversion mode: {mode!r}")
    return terrain_complete


def _provisional_inversion_uncertainty(observations, metrics) -> tuple[float, str]:
    lolo_rmse = _finite_or(metrics.get("lolo_rmse_nt"), float("nan"))
    if np.isfinite(lolo_rmse) and lolo_rmse > 0:
        return lolo_rmse, "leave-one-production-line-out RMSE"
    line_medians = observations.groupby("line_id")["levelled_nt"].median().to_numpy(float)
    if line_medians.size > 1:
        median = float(np.median(line_medians))
        robust_sigma = 1.4826 * float(np.median(np.abs(line_medians - median)))
        if np.isfinite(robust_sigma) and robust_sigma > 0:
            return robust_sigma, "robust dispersion of production-line medians"
    existing = observations["uncertainty_nt"].to_numpy(float)
    finite = existing[np.isfinite(existing) & (existing > 0)]
    if finite.size:
        return float(np.max(finite)), "existing propagated measurement uncertainty"
    return 1.0, "fallback measurement uncertainty"


def _euler_support(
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
    if not len(frame):
        return None, None
    for index, group in frame.groupby("structural_index"):
        state.metrics[f"euler_si{int(index)}_solutions"] = int(len(group))
        state.metrics[f"euler_si{int(index)}_median_depth_m"] = float(
            group["depth_below_ground_m"].median()
        )
    path = euler_depths.write_euler_solutions(output_dir, data_prefix, target_epsg, frame)
    return euler_depths.load_euler_solutions(output_dir, data_prefix), path


def _section_outputs(output_dir, data_prefix) -> tuple[Path, ...]:
    """The model-section line files the atlas wrote, when it planned any."""

    return tuple(
        path
        for path in (
            Path(output_dir) / f"{data_prefix}{model_sections.SECTIONS_SUFFIX}.gpkg",
            Path(output_dir) / f"{data_prefix}{model_sections.SECTIONS_SUFFIX}.json",
        )
        if path.is_file()
    )


def _geological_model_support(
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
    except Exception as exc:  # noqa: BLE001 - the model is support; its failure is a recorded gap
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
    terrain = bodies.terrain_sampler(
        Path(dem_path), epsg=epsg, fallback_elevation=float("nan"), vertical_offset_m=offset
    )
    return terrain, (
        f"{Path(dem_path).name} {offset:+g} m campaign vertical offset"
        + (f" ({vertical_offset_basis})" if vertical_offset_basis else "")
        + "; surveyed station elevations where the DEM has no value"
    )


def _ip_inversion_support(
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


def _ip_line_support(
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


def _delivered_support(source_root, output_dir, *, data_prefix, target_epsg, state, exclude=()):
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


def _drill_spec_sources(drill_spec: Path | None, target_epsg: int) -> tuple[Path, ...]:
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


def _drill_hole_support(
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


def _write_model_sections(output_dir, prefix, epsg, ip_support, count):
    parts = bodies.load_parts(output_dir)
    section_lines = model_sections.plan_sections(
        parts, ip_support.lines if ip_support is not None else None, count=count
    )
    if section_lines:
        model_sections.write_sections(output_dir, prefix, epsg, section_lines)
    return section_lines
