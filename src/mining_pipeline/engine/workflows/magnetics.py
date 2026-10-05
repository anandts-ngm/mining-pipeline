"""End-to-end magnetic campaign workflow and Phase 11 adapter."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from mining_pipeline.core import ip_inversion, ip_survey
from mining_pipeline.core.drilling import historical_workings
from mining_pipeline.core.geology import geological_model
from mining_pipeline.core.interpretation import delivered_vectors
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
    TARGET_COVERAGE_FIELDS,
    CampaignResult,
    CampaignSettings,
    CampaignStage,
    CampaignStatus,
    MagneticCampaignError,
    ProcessingState,
)
from mining_pipeline.products import magnetic_atlas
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
    previous_exploration_root: Path | None = None,
    historical_source_selection: historical_workings.ConfiguredHistoricalSources | None = None,
    ip_station_options: dict | None = None,
) -> CampaignResult:
    """Process a magnetic campaign into ``output_dir``.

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
    if boundary is None or boundary.empty or boundary.crs is None:
        raise MagneticCampaignError("magnetic processing requires the authoritative boundary")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    boundary = boundary.to_crs(epsg=target_epsg)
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
        )
    exports = acquisition.build_export_cache(
        inputs,
        cache_root,
        converter_path=converter_path,
        refresh=refresh_exports,
    )
    from mining_pipeline.core.magnetics.normalization import normalize_campaign

    normalized = normalize_campaign(inputs, exports, cache_root=Path(cache_root) / "normalized")
    normalization_manifest = normalized.write_manifest(
        output_dir / f"{data_prefix}_Magnetic_Normalization.json"
    )
    state = ProcessingState()
    delivered = _delivered_support(
        roots, output_dir, data_prefix=data_prefix, target_epsg=target_epsg, state=state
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

    if base_complete and compensated and base is not None and not crossovers.empty:
        crossovers = corrections.correct_crossover_residuals(
            crossovers, base, inputs.vendor_compensation, settings
        )
    authoritative_crossovers = (
        crossovers.loc[~crossovers["qa_only"]].copy()
        if not crossovers.empty and "qa_only" in crossovers
        else crossovers.copy()
    )
    level_metrics = {
        "levelled": False,
        "crossover_count": len(authoritative_crossovers),
        "level_network_complete": False,
        "levelled_production_lines": 0,
    }
    if base_complete and compensated:
        observations, level_metrics = corrections.level_lines(
            observations, authoritative_crossovers, settings
        )
    else:
        observations["line_level_offset_nt"] = 0.0
        observations["levelled_nt"] = observations["tmi_anomaly_nt"]
    state.metrics.update(level_metrics)
    state.checks["tie_line_network_complete"] = bool(level_metrics["level_network_complete"])
    state.checks["tie_line_leveling_passed"] = bool(level_metrics["levelled"])
    if level_metrics["levelled"]:
        state.advance(CampaignStage.LEVELLED)
    else:
        state.gaps.append(
            "No accepted tie-line leveling solution is available for the retained production lines."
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

    production = (
        production_geometry_valid
        and bool(state.checks["sensor_qaqc_valid"])
        and compensated
        and base_complete
        and bool(level_metrics["levelled"])
        and terrain_complete
    )
    if production:
        state.status = CampaignStatus.PRODUCTION
    grids, transform, cv_rows, grid_metrics = interpretation.build_interpretation_grids(
        observations,
        lines,
        coverage,
        settings,
        induced_magnetization_supported=induced_magnetization_supported,
    )
    state.metrics.update(grid_metrics)
    state.checks["rtp_assumption_supported"] = induced_magnetization_supported
    state.advance(CampaignStage.INTERPRETATION_READY)
    terrain_of = bodies.terrain_sampler(
        dem_path,
        epsg=target_epsg,
        fallback_elevation=float(observations["terrain_m"].median()),
        vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
    )
    euler_solutions, euler_path = _euler_support(
        grids,
        transform,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        plane_elevation_m=float(grid_metrics["prediction_height_m"]),
        terrain_of=terrain_of,
        settings=settings,
        state=state,
    )
    historical = _historical_support(
        (*roots, previous_exploration_root),
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        terrain_of=terrain_of,
        state=state,
        extent_xy=magnetic_atlas.grid_extent(grids["residual_tmi"].shape, transform),
        historical_source_selection=historical_source_selection,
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
        ip_support, output_dir, data_prefix=data_prefix, target_epsg=target_epsg, state=state
    )
    geomodel = _geological_model_support(
        atlas_context,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        extent_xy=magnetic_atlas.grid_extent(grids["residual_tmi"].shape, transform),
        terrain_of=terrain_of,
        dem_path=dem_path,
        historical=historical,
        state=state,
    )

    ground_campaign = None
    if inputs.ground_survey:
        ground_campaign = ground.process_ground_campaign(
            inputs.ground_survey,
            base=base,
            boundary=boundary,
            settings=settings,
            cache_root=output_dir / ".normalized",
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
    merged_raster: Path | None = None
    try:
        merged = interpretation.build_merged_field(
            observations,
            None if ground_campaign is None else ground_campaign.observations,
            interpretation.merged_mask_geometry(
                coverage,
                None if ground_campaign is None else ground_campaign.coverage,
                gaps,
            ),
            settings,
            nominal_spacing_m=(
                float(lines["spacing_from_previous_m"].dropna().median())
                if "spacing_from_previous_m" in lines
                and lines["spacing_from_previous_m"].notna().any()
                else None
            ),
        )
        merged_raster = magnetic_atlas.write_merged_raster(
            output_dir, data_prefix, target_epsg, merged
        )
        state.metrics.update(merged["metrics"])
    except (MagneticCampaignError, ValueError, KeyError, OSError) as exc:
        merged = None
        state.gaps.append(f"The merged UAV and ground field was not built: {exc}")
    if _inversion_execution_allowed(
        terrain_complete=terrain_samples_complete,
        mode=settings.inversion_mode,
    ):
        from mining_pipeline.engine.workflows.magnetic_inversion import run_inversions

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
        body_records = bodies.load_bodies(output_dir / "inversion")
        if body_records:
            airborne_extent = magnetic_atlas.grid_extent(grids["residual_tmi"].shape, transform)
            airborne_rgba = magnetic_atlas.residual_rgba(grids["residual_tmi"])
            if merged is not None:
                # The merged field leads the scene: no holes, both systems. UAV-only stays as a
                # second drape for comparison.
                scene_extent = magnetic_atlas.grid_extent(
                    merged["field"].shape, merged["transform"]
                )
                surface_rgba = magnetic_atlas.residual_rgba(merged["field"])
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
                            magnetic_atlas.residual_rgba(walked_grid),
                            magnetic_atlas.grid_extent(
                                walked_grid.shape, ground_campaign.transform
                            ),
                        )
                    )
            else:
                scene_extent, surface_rgba = airborne_extent, airborne_rgba
                surface_name = "Residual field, UAV survey only"
                field_drapes = []
            scene = bodies.write_scene_html(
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
                        magnetic_atlas.context_drapes(atlas_context, scene_extent, epsg=target_epsg)
                        if atlas_context is not None and not atlas_context.is_empty
                        else ()
                    ),
                    *magnetic_atlas.historical_map_drapes(
                        historical, scene_extent, epsg=target_epsg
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
                    *historical_workings.scene_overlays(historical, scene_extent),
                ],
                drillholes=historical_workings.scene_drillholes(historical, scene_extent),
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
    target_coverage = {
        target_id: bool(evidence["interpreted_coverage"])
        for target_id, evidence in target_coverage_evidence.items()
    }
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
    report = products.write_report(
        output_dir, project_name, data_prefix, run_id, state, ground_campaign
    )
    map_pdf = products.write_map(
        output_dir,
        project_name,
        data_prefix,
        run_id,
        boundary,
        lines,
        coverage,
        ties,
        target_epsg,
        state.status,
        ground_campaign,
    )
    qgis = products.write_qgis(
        output_dir,
        project_name,
        data_prefix,
        target_epsg,
        gpkg,
        products.campaign_rasters(
            (*rasters, *ground_rasters, *((merged_raster,) if merged_raster is not None else ()))
        ),
        inversion_outputs,
        state.status,
        settings,
        # The DEM lives in the raw archive like the rest of the context, so it is linked on the
        # same terms; without it the project simply carries no 3D terrain view.
        dem_path=dem_path if link_external_context else None,
        dem_vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
        context=atlas_context if link_external_context else None,
    )
    atlas, *side_reports = magnetic_atlas.write_anomaly_atlas(
        output_dir,
        data_prefix,
        project_name=project_name,
        run_id=run_id,
        epsg=target_epsg,
        grids=grids,
        transform=transform,
        boundary=boundary,
        lines=lines,
        anomalies=picks,
        status=state.status.value,
        stage=state.stage.value,
        grid_spacing_m=settings.grid_spacing_m,
        inversion_slices=tuple(path for path in inversion_outputs if path.suffix == ".tif"),
        context=atlas_context,
        bodies=bodies.load_bodies(output_dir / "inversion"),
        surface_elevation_m=float(observations["terrain_m"].median()),
        merged=merged,
        airborne_coverage=coverage,
        ground_coverage=None if ground_campaign is None else ground_campaign.coverage,
        ip_support=ip_support,
        delivered=delivered,
        terrain_of=terrain_of,
        euler=euler_solutions,
        cutoff_percentile=settings.voxel_min_sensitivity_percentile,
        section_count=settings.section_count,
        euler_window_m=settings.euler_window_cells * settings.grid_spacing_m,
        historical=historical,
        ip_inversion=ip_model,
        geomodel=geomodel,
        ground=magnetic_atlas.ground_survey_support(
            None if ground_campaign is None else ground_campaign.grids,
            None if ground_campaign is None else ground_campaign.transform,
            None if ground_campaign is None else ground_campaign.coverage,
            coverage,
            ground_campaign,
            lines=None if ground_campaign is None else ground_campaign.lines,
        ),
        inventory=magnetic_atlas.campaign_inventory(
            provenance,
            ground_campaign,
            roots=inputs.roots or (inputs.root,),
            duplicates=len(inputs.duplicates),
            metrics=state.metrics,
            blocks=bodies.block_summaries(lines, state.metrics),
        ),
    )
    picks_csv = magnetic_atlas.write_anomaly_csv(output_dir, data_prefix, picks)
    deliverables = (
        normalization_manifest,
        gpkg,
        *rasters,
        *ground_rasters,
        *products.magnetic_maps.output_files(output_dir, data_prefix),
        *(geomodel.outputs if geomodel is not None else ()),
        *((euler_path,) if euler_path is not None else ()),
        *(historical.outputs if historical is not None else ()),
        *(ip_model.outputs if ip_model is not None else ()),
        *_section_outputs(output_dir, data_prefix),
        *((merged_raster,) if merged_raster is not None else ()),
        *((compact,) if compact is not None else ()),
        workbook,
        report,
        map_pdf,
        atlas,
        *side_reports,
        picks_csv,
        qgis,
        *inversion_outputs,
        *(ip_support.outputs if ip_support is not None else ()),
        *(delivered.outputs if delivered is not None else ()),
    )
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
            "settings": asdict(settings),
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
                    "stage": ground_campaign.metrics["stage"],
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
        cache_artifacts=exports,
        production_line_count=len(lines) if settings.survey_selection == "production_lines" else 0,
        observation_count_10hz=len(observations),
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
    )
    base = corrections.parse_base_files(inputs.base) if inputs.base else None
    state.gaps.extend(_set_aside_base_gaps(base))
    ground_campaign = ground.process_ground_campaign(
        inputs.ground_survey,
        base=base,
        boundary=boundary,
        settings=settings,
        cache_root=output_dir / ".normalized",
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
        ip_support, output_dir, data_prefix=data_prefix, target_epsg=target_epsg, state=state
    )

    inversion_outputs: tuple[Path, ...] = ()
    if (
        _inversion_execution_allowed(terrain_complete=True, mode=settings.inversion_mode)
        and settings.invert_ground_survey
    ):
        from mining_pipeline.engine.workflows.magnetic_inversion import run_inversions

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
            body_records = bodies.load_bodies(output_dir / "inversion")
            if body_records:
                walked_grid = ground_campaign.grids["residual_tmi"]
                scene_extent = magnetic_atlas.grid_extent(
                    walked_grid.shape, ground_campaign.transform
                )
                scene = bodies.write_scene_html(
                    output_dir,
                    data_prefix,
                    project_name=project_name,
                    run_id=run_id,
                    epsg=target_epsg,
                    bodies=body_records,
                    surface_rgb=magnetic_atlas.residual_rgba(walked_grid),
                    surface_extent=scene_extent,
                    surface_elevation_m=bodies.surface_elevation_for(
                        body_records, float(observations["gps_altitude_m"].median())
                    ),
                    boundary=boundary,
                    status=state.status.value,
                    context_drapes=(
                        magnetic_atlas.context_drapes(atlas_context, scene_extent, epsg=target_epsg)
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
                    ],
                    terrain_of=bodies.terrain_sampler(
                        dem_path,
                        epsg=target_epsg,
                        fallback_elevation=float(observations["gps_altitude_m"].median()),
                        vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
                    ),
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
    target_coverage = {
        target_id: bool(evidence["interpreted_coverage"])
        for target_id, evidence in target_coverage_evidence.items()
    }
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
    report = products.write_report(
        output_dir, project_name, data_prefix, run_id, state, ground_campaign
    )
    map_pdf = products.write_map(
        output_dir,
        project_name,
        data_prefix,
        run_id,
        boundary,
        lines,
        coverage,
        ties,
        target_epsg,
        state.status,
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
    atlas, *side_reports = magnetic_atlas.write_anomaly_atlas(
        output_dir,
        data_prefix,
        project_name=project_name,
        run_id=run_id,
        epsg=target_epsg,
        grids=ground_campaign.grids,
        transform=ground_campaign.transform,
        boundary=boundary,
        lines=lines,
        anomalies=picks,
        status=state.status.value,
        stage=state.stage.value,
        grid_spacing_m=settings.grid_spacing_m,
        context=atlas_context,
        ip_support=ip_support,
        delivered=delivered,
        ip_inversion=ip_model,
    )
    picks_csv = magnetic_atlas.write_anomaly_csv(output_dir, data_prefix, picks)
    deliverables = (
        gpkg,
        *rasters,
        *products.magnetic_maps.output_files(output_dir, data_prefix),
        *inversion_outputs,
        *(ip_model.outputs if ip_model is not None else ()),
        workbook,
        report,
        map_pdf,
        atlas,
        *side_reports,
        picks_csv,
        qgis,
        *(ip_support.outputs if ip_support is not None else ()),
        *(delivered.outputs if delivered is not None else ()),
    )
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
            "settings": asdict(settings),
            "checks": state.checks,
            "metrics": state.metrics,
            "data_gaps": state.gaps,
            "sources": provenance,
            "source_roots": [str(r) for r in (inputs.roots or (inputs.root,))],
            "target_coverage": target_coverage,
            "target_coverage_evidence": target_coverage_evidence,
            "ground_campaign": {
                "status": "PROVISIONAL_NON_SCORING",
                "stage": state.stage.value,
                "metrics": ground_campaign.metrics,
                "data_gaps": ground_campaign.gaps,
                "sources": [str(path.resolve()) for path in ground_campaign.source_files],
            },
            "cache": [],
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
        cache_artifacts=(),
        production_line_count=len(lines),
        observation_count_10hz=len(observations),
        target_coverage=target_coverage,
        target_coverage_evidence=target_coverage_evidence,
        inversion_outputs=inversion_outputs,
        metrics=dict(state.metrics),
        gaps=tuple(state.gaps),
        ground_line_count=len(lines),
        ground_observation_count=len(observations),
    )


def attach_configured_phase11_campaign(
    ctx,
    root: Path,
    boundary,
    targets,
    phase_result,
    sources: list[dict[str, str]],
    notes: list[str],
    gaps: list[str],
) -> CampaignResult | None:
    source_roots = ctx.config.phase11_magnetic_roots
    if not source_roots:
        return None
    for source_root in source_roots:
        if not source_root.is_dir():
            raise MagneticCampaignError(
                f"configured Phase 11 magnetic source is absent: {source_root}"
            )
    from mining_pipeline.core.magnetics.processing import resolve_registered_support

    _registered_boundary, dem_path = resolve_registered_support(ctx.config, ctx.register)
    cache_root = (
        (ctx.config.project_root or ctx.config.runs_root)
        / "cache"
        / "magnetics"
        / ctx.config.project.storage_slug
    )
    campaign = process_campaign(
        source_root=source_roots,
        output_dir=Path(root) / "02_Geophysics" / "01_Magnetic_Campaign",
        cache_root=cache_root,
        project_name=ctx.config.project.name,
        data_prefix=ctx.config.data_prefix,
        target_epsg=ctx.config.target_epsg,
        boundary=boundary,
        dem_path=dem_path,
        run_id=ctx.run_id,
        targets=targets,
        atlas_context=magnetic_atlas.resolve_atlas_context_for_config(ctx.config, ctx.register),
        # This project is a published deliverable; it must reference only files that travel with it.
        link_external_context=False,
        ip_station_options=ctx.config.ip_survey.station_options(),
    )
    phase_result.outputs.extend(campaign.outputs)
    airborne = bool(campaign.metrics.get("airborne_source_files", 0))
    sources.extend(
        {
            "source_phase": "11-external",
            "source_file": path.name,
            "role": (
                "UAV magnetic acquisition and correction input"
                if airborne
                else "ground magnetic acquisition and correction input"
            ),
        }
        for path in campaign.source_files
    )
    notes.append(
        f"magnetic campaign: {campaign.production_line_count} production lines and "
        f"{campaign.observation_count_10hz} retained observations; {campaign.status.value}."
    )
    gaps.extend(campaign.gaps)
    return campaign


def apply_readiness_coverage(readiness, campaign: CampaignResult | None):
    """Attach magnetic footprint evidence without asserting general work completion."""
    if campaign is None or readiness is None or readiness.empty:
        return readiness
    result = readiness.copy()
    for field in TARGET_COVERAGE_FIELDS:
        result[f"magnetic_{field}"] = result["target_id"].map(
            lambda target_id, field=field: campaign.target_coverage_evidence.get(
                str(target_id), {}
            ).get(field)
        )
    result["magnetic_interpreted_coverage"] = result["target_id"].map(
        lambda target_id: campaign.target_coverage.get(str(target_id))
    )
    return result


def _target_coverage(targets, coverage, production: bool) -> dict[str, bool]:
    """Legacy flag: positive-area magnetic footprint overlap with production processing."""
    return {
        target_id: bool(evidence["interpreted_coverage"])
        for target_id, evidence in _target_coverage_evidence(targets, coverage, production).items()
    }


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


def _finite_or(value, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if np.isfinite(number) else default


def _set_aside_base_gaps(base) -> list[str]:
    if base is None:
        return []
    return [
        f"Base file set aside: {Path(item['paths'][0]).name}: {item['reason']}."
        for item in base.attrs.get("base_rejected_sources", ())
    ]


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
    historical,
    state,
):
    """The GemPy geological model of the block from the registered geology, when there is one."""

    geology = magnetic_atlas.geology_frame(atlas_context)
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
            historical=historical,
        )
    except Exception as exc:  # noqa: BLE001 - the model is support; its failure is a recorded gap
        state.gaps.append(f"geological model not built: {exc}")
        return None
    if model is not None:
        state.metrics["geomodel_units"] = len(model.units)
        state.metrics["geomodel_drill_agree"] = model.manifest["drill_check"]["agree"]
        state.metrics["geomodel_drill_disagree"] = model.manifest["drill_check"]["disagree"]
    return model


def _ip_inversion_support(ip_support, output_dir, *, data_prefix, target_epsg, state):
    """The pipeline's own DC/IP inversion of every delivered line with a readable raw file."""

    if ip_support is None:
        return None
    support = ip_inversion.invert_delivered_lines(
        ip_support, output_dir, data_prefix=data_prefix, target_epsg=target_epsg
    )
    if support is None:
        return None
    state.metrics["ip_inverted_lines"] = len(support.lines)
    for line in support.lines:
        line_key = line.line_id.replace("-", "_")
        state.metrics[f"ip_{line_key}_dc_normalised_rms"] = line.metadata["dc"]["normalised_rms"]
        state.metrics[f"ip_{line_key}_ip_normalised_rms"] = line.metadata["ip"]["normalised_rms"]
        state.metrics[f"ip_{line_key}_chargeable_zones"] = int(len(line.zones))
    return support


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


def _historical_support(
    roots,
    output_dir,
    *,
    data_prefix,
    target_epsg,
    terrain_of,
    state,
    extent_xy=None,
    historical_source_selection: historical_workings.ConfiguredHistoricalSources | None = None,
):
    """Previous exploration (collars, trenches, pits, report maps) joined into the folder.

    Read from the geophysics source and the licence's previous-exploration folder; counted
    in the metrics, drawn in the scene, the sheets and the project, scored nowhere.
    """

    selection = historical_source_selection or historical_workings.ConfiguredHistoricalSources(
        (), (), ()
    )
    state.gaps.extend(item for item in selection.diagnostics if item not in state.gaps)
    support = historical_workings.build_historical_workings(
        sorted({Path(root) for root in (*roots, *selection.roots) if root is not None}),
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        terrain_of=terrain_of,
        extent_xy=extent_xy,
        registered_sources=selection.records,
        source_diagnostics=selection.diagnostics,
    )
    if support is not None:
        summary = support.summary()
        state.metrics["historical_collars"] = summary["collars"]
        state.metrics["historical_collars_in_register"] = summary["collars_in_register"]
        state.metrics["historical_trenches"] = summary["trenches"]
        state.metrics["historical_pits"] = summary["pits"]
    return support


def _delivered_support(source_root, output_dir, *, data_prefix, target_epsg, state):
    """Interpretation GeoPackages delivered beside the survey become a portable copy in the folder.

    The scene draws their outlines and the project lists their layers; the campaign counts them
    but scores nothing from them.
    """

    support = delivered_vectors.build_delivered_vector_support(
        source_root, output_dir, data_prefix=data_prefix, target_epsg=target_epsg
    )
    if support is not None:
        state.metrics["delivered_vector_layers"] = len(support.layers)
        state.metrics["delivered_vector_features"] = support.feature_count
    return support
