"""End-to-end magnetic campaign workflow and Phase 11 adapter."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.core.drilling import historical_workings
from mining_pipeline.core.geology import geological_model
from mining_pipeline.core.interpretation import delivered_vectors, processed_geophysics
from mining_pipeline.core.ip import survey as ip_survey
from mining_pipeline.core.ip import workflow as ip_workflow
from mining_pipeline.core.magnetics import (
    acquisition,
    anomalies,
    bodies,
    corrections,
    ground,
    interpretation,
    processing,
    qaqc,
)
from mining_pipeline.core.magnetics import constraints as constraint_models
from mining_pipeline.core.magnetics import euler as euler_depths
from mining_pipeline.core.magnetics import sections as model_sections
from mining_pipeline.core.magnetics.contracts import (
    TARGET_COVERAGE_FIELDS,
    CampaignInputs,
    CampaignResult,
    CampaignSettings,
    CampaignStage,
    CampaignStatus,
    MagneticCampaignError,
    ProcessingState,
)
from mining_pipeline.products import magnetic_maps, magnetic_scene
from mining_pipeline.products import magnetics as products

if TYPE_CHECKING:
    from mining_pipeline.core.magnetics.support import CampaignSupport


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
    diagnostic_settings: processing.MagneticTrialSettings | None = None,
    ip_delivery: Path | None = None,
) -> CampaignResult:
    """Process a magnetic campaign into ``output_dir``.

    ``ip_delivery`` is a finished IP run whose 2.5-D sections the campaign reuses; without it the
    delivered lines are inverted here on the campaign's terrain.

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
    roots = acquisition.as_roots(source_root)
    if diagnostic_settings is not None:
        if diagnostic_settings.target_epsg != target_epsg:
            raise processing.MagneticProcessingError(
                "settings CRS does not match the requested target CRS"
            )
        native = tuple(sorted(path for root in roots for path in root.rglob("*.magdata")))
        if not native:
            raise processing.MagneticProcessingError(
                "no .magdata files found under " + ", ".join(map(str, roots))
            )
        inputs = CampaignInputs(root=roots[0], roots=roots, survey=native)
        exports, normalized, normalization_manifest = _normalize_campaign(
            inputs, output_dir, cache_root, data_prefix, converter_path, refresh_exports
        )
        return _process_diagnostic_campaign(
            inputs,
            exports,
            normalized,
            normalization_manifest,
            output_dir=output_dir,
            project_name=project_name,
            data_prefix=data_prefix,
            target_epsg=target_epsg,
            boundary=boundary,
            dem_path=dem_path,
            run_id=run_id,
            settings=settings,
            diagnostic_settings=diagnostic_settings,
            converter_path=converter_path,
        )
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
        )
    exports, normalized, normalization_manifest = _normalize_campaign(
        inputs, output_dir, cache_root, data_prefix, converter_path, refresh_exports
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
        extent_xy=magnetic_maps.grid_extent(grids["residual_tmi"].shape, transform),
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
        ip_support,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        state=state,
        dem_path=dem_path,
        vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
        vertical_offset_basis=settings.dem_vertical_offset_basis,
        existing=ip_delivery,
    )
    geomodel = _geological_model_support(
        atlas_context,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        extent_xy=magnetic_maps.grid_extent(grids["residual_tmi"].shape, transform),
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
    merged_support: tuple[Path, ...] = ()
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
        merged_raster = magnetic_maps.write_merged_raster(
            output_dir, data_prefix, target_epsg, merged
        )
        merged_support = magnetic_maps.write_merged_support_rasters(
            output_dir, data_prefix, target_epsg, merged
        )
        state.metrics.update(merged["metrics"])
        if merged["metrics"].get("merged_inferred_area_ha"):
            state.gaps.append("Merged field: " + str(merged["metrics"]["merged_inferred_note"]))
    except (MagneticCampaignError, ValueError, KeyError, OSError) as exc:
        merged = None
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
                    *magnetic_maps.historical_map_drapes(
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
        historical=historical,
        euler_solutions=euler_solutions,
        cutoff_percentile=settings.voxel_min_sensitivity_percentile,
        qualifications=state.gaps,
    )
    picks_csv = magnetic_maps.write_anomaly_csv(output_dir, data_prefix, picks)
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
        *figures,
        *((merged_raster,) if merged_raster is not None else ()),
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


def _process_diagnostic_campaign(
    inputs,
    exports,
    normalized,
    normalization_manifest,
    *,
    output_dir,
    project_name,
    data_prefix,
    target_epsg,
    boundary,
    dem_path,
    run_id,
    settings,
    diagnostic_settings,
    converter_path,
):
    from importlib.metadata import version

    from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
    from mining_pipeline.core.magnetics.normalization import reader_identity

    observations, lines, coverage, gaps, ties, crossovers, metrics = qaqc.prepare_survey(
        inputs,
        exports,
        boundary=boundary,
        dem_path=dem_path,
        settings=settings,
        normalized=normalized,
        diagnostic_settings=diagnostic_settings,
    )
    wmm = processing._wmm_field(observations)
    observations["wmm_total_nt"] = wmm.total_nt
    observations["tmi_residual_nt"] = observations.mag_nt - wmm.total_nt
    for column in ("diurnal_corrected", "heading_compensated", "levelled"):
        observations[column] = False
    observations["processing_status"] = CampaignStatus.PROVISIONAL_NON_SCORING.value
    grids, transform, cv_rows, grid_metrics = interpretation.build_interpretation_grids(
        observations,
        lines,
        coverage,
        settings,
        induced_magnetization_supported=False,
        diagnostic_settings=diagnostic_settings,
        wmm=wmm,
    )
    field_basis = json.loads(grid_metrics["rtp_field_basis"])
    try:
        # Only to report which correction records exist beside the survey; the diagnostic mode
        # processes the native acquisitions alone and applies none of them.
        available = acquisition.discover_campaign(inputs.roots or (inputs.root,))
    except MagneticCampaignError:
        available = None
    readiness = processing._inversion_readiness(
        dem_path,
        crossovers,
        available=available,
        observations=observations,
        lines=lines,
        ties=ties,
        gaps=gaps,
    )
    converter = processing.discover_magarrow_converter(converter_path)
    provenance = processing._source_rows(
        inputs.survey,
        tuple(item.csv_10hz for item in exports),
        tuple(item.parquet_100hz for item in exports),
        converter,
    )
    state = ProcessingState(
        stage=CampaignStage.QA_VALID,
        metrics={**metrics, **grid_metrics},
        checks={"inversion_ready": False},
    )
    trial = products.TrialProducts(
        observations=observations,
        lines=lines,
        readiness=readiness,
        grids=grids,
        wmm=wmm,
        settings=diagnostic_settings,
        gaps=gaps,
        crossovers=crossovers,
        dem_note=(
            f"AGL sampled against {Path(dem_path).name}."
            if dem_path is not None and Path(dem_path).is_file()
            else "No elevation raster resolved; AGL was not calculated."
        ),
        rtp_field_basis=field_basis,
    )
    rasters = products.write_rasters(
        output_dir, data_prefix, target_epsg, grids, transform, state, settings, trial=trial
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
        {},
        trial=trial,
    )
    workbook = products.write_workbook(
        output_dir, data_prefix, state, lines, crossovers, cv_rows, provenance, trial=trial
    )
    qgis = products.write_qgis(
        output_dir,
        project_name,
        data_prefix,
        target_epsg,
        gpkg,
        rasters,
        (),
        state.status,
        trial=trial,
    )
    deliverables = (*rasters, gpkg, workbook, qgis, normalization_manifest)
    manifest = output_dir / f"{data_prefix}_Phase10_Magnetic_Trial_Manifest_v01.json"
    counts = {
        "native_files": len(inputs.survey),
        "production_lines": len(lines),
        "production_observations_10hz": len(observations),
        "crossovers": len(crossovers),
        "invalid_10hz_records": metrics["invalid_10hz_records"],
    }
    products.write_manifest(
        manifest,
        {
            "format_version": "1.0.0",
            "generated_at": datetime.now(UTC).isoformat(),
            "run_id": run_id,
            "project": project_name,
            "status": state.status.value,
            "inversion_ready": False,
            "source_files": provenance,
            "parameters": asdict(diagnostic_settings),
            "wmm": asdict(wmm),
            "rtp_field_basis": field_basis,
            "counts": counts,
            "spatial_support": {
                "observations": "Outside-licence acquisition remains in model support.",
                "gridded_coverage": "Gridded coverage is clipped to the licence.",
            },
            "outputs": [path.name for path in deliverables],
            "readiness": readiness.to_dict(orient="records"),
            "normalization_manifest": normalization_manifest.name,
            "normalization_sha256": sha256_file(normalization_manifest),
            "producer_identity": {
                "reader": reader_identity(),
                "code": {
                    Path(module.__file__).name: sha256_file(Path(module.__file__))
                    for module in (qaqc, interpretation)
                },
                "workflow": sha256_file(Path(__file__)),
                "boundary": sha256_value(
                    {
                        "crs": boundary.crs.to_wkt(),
                        "geometry": [geometry.wkb_hex for geometry in boundary.geometry],
                    }
                ),
                "terrain": (
                    {"path": str(Path(dem_path).resolve()), "sha256": sha256_file(Path(dem_path))}
                    if dem_path is not None and Path(dem_path).is_file()
                    else None
                ),
                "software": {
                    name: version(name)
                    for name in ("harmonica", "xrft", "xarray", "wmm-calculator")
                },
            },
            "delivery_identity": {"code": sha256_file(Path(products.__file__))},
        },
    )
    return CampaignResult(
        output_dir=output_dir,
        status=state.status,
        stage=state.stage,
        source_files=inputs.survey,
        outputs=(*deliverables, manifest),
        geopackage=gpkg,
        rasters=rasters,
        qgis_project=qgis,
        manifest=manifest,
        cache_artifacts=exports,
        production_line_count=len(lines),
        observation_count_10hz=len(observations),
        target_coverage={},
        metrics={**counts, **asdict(wmm), "normalization_manifest": normalization_manifest},
    )


def run_magnetic_trial(
    *,
    source_root: Path,
    output_dir: Path,
    project_name: str,
    data_prefix: str,
    target_epsg: int,
    boundary,
    dem_path: Path | None,
    run_id: str,
    converter_path: Path | None = None,
    export_cache: Path | None = None,
    reuse_exports: bool = True,
    settings: processing.MagneticTrialSettings | None = None,
) -> processing.MagneticTrialResult:
    """Run the campaign's non-scoring diagnostic mode with the recorded trial methods."""
    try:
        campaign = process_campaign(
            source_root=source_root,
            output_dir=output_dir,
            cache_root=Path(export_cache or Path(output_dir).parent / "exports"),
            project_name=project_name,
            data_prefix=data_prefix,
            target_epsg=target_epsg,
            boundary=boundary,
            dem_path=dem_path,
            run_id=run_id,
            converter_path=converter_path,
            refresh_exports=not reuse_exports,
            diagnostic_settings=settings
            or processing.MagneticTrialSettings(target_epsg=target_epsg),
        )
    except MagneticCampaignError as exc:
        raise processing.MagneticProcessingError(str(exc)) from exc
    output = Path(output_dir)
    return processing.MagneticTrialResult(
        output_dir=output,
        source_files=campaign.source_files,
        exports_10hz=tuple(item.csv_10hz for item in campaign.cache_artifacts),
        exports_100hz=tuple(item.parquet_100hz for item in campaign.cache_artifacts),
        geopackage=campaign.geopackage,
        rasters=campaign.rasters,
        qaqc_workbook=output / f"{data_prefix}_Phase10_Magnetic_Trial_QAQC_v01.xlsx",
        qgis_project=campaign.qgis_project,
        manifest=campaign.manifest,
        production_line_count=campaign.production_line_count,
        production_observation_count=campaign.observation_count_10hz,
        crossover_count=campaign.metrics["crossovers"],
        invalid_record_count=campaign.metrics["invalid_10hz_records"],
        wmm_total_nt=campaign.metrics["total_nt"],
        wmm_declination_deg=campaign.metrics["declination_deg"],
        wmm_inclination_deg=campaign.metrics["inclination_deg"],
        inversion_ready=False,
        normalization_manifest=campaign.metrics["normalization_manifest"],
    )


def _configured_export_cache(config, source_root: Path) -> Path:
    # Both phases use the same exports; source and converter hashes identify their contents.
    source_root = config.phase10_magnetic_root or source_root
    return (
        (config.project_root or config.runs_root) / "cache" / "magarrow_exports" / source_root.name
    )


def run_configured_phase10_trial(
    ctx, root: Path, boundary
) -> (
    processing.MagneticTrialResult | processed_geophysics.TmiSupportResult | CampaignSupport | None
):
    from mining_pipeline.core.magnetics.support import load_campaign_support

    campaign = ctx.config.phase11_magnetic_deliverables_root
    if campaign is not None:
        return load_campaign_support(
            campaign,
            Path(root) / "09_Magnetics_Trial",
            target_epsg=ctx.config.target_epsg,
            boundary=boundary,
        )
    source_root = ctx.config.phase10_magnetic_root
    if source_root is None or not source_root.is_dir():
        return None
    if boundary is None or boundary.empty:
        raise processing.MagneticProcessingError("magnetic trial requires the licence boundary")
    if not any(source_root.rglob("*.magdata")):
        return processed_geophysics.build_tmi_support(
            source_root,
            Path(root) / "09_Magnetics_Trial",
            data_prefix=ctx.config.data_prefix,
            register_prefix=ctx.config.register_prefix,
            target_epsg=ctx.config.target_epsg,
            boundary=boundary,
        )
    _registered_boundary, dem_path = processing.resolve_registered_support(ctx.config, ctx.register)
    cache_root = _configured_export_cache(ctx.config, source_root)
    return run_magnetic_trial(
        source_root=source_root,
        output_dir=Path(root) / "09_Magnetics_Trial",
        project_name=ctx.config.project.name,
        data_prefix=ctx.config.data_prefix,
        target_epsg=ctx.config.target_epsg,
        boundary=boundary,
        dem_path=dem_path,
        run_id=ctx.run_id,
        export_cache=cache_root,
    )


def attach_configured_phase10_trial(
    ctx,
    root: Path,
    boundary,
    phase_result,
    sources: list[dict[str, str]],
    notes: list[str],
    gaps: list[str],
) -> (
    processing.MagneticTrialResult | processed_geophysics.TmiSupportResult | CampaignSupport | None
):
    from mining_pipeline.core.magnetics.support import CampaignSupport

    campaign = ctx.config.phase11_magnetic_deliverables_root
    source_root = ctx.config.phase10_magnetic_root
    if campaign is None and source_root is None:
        return None
    if campaign is None and source_root is not None and not source_root.is_dir():
        gaps.append(f"configured Phase 10 magnetic source is absent: {source_root}")
        return None
    trial = run_configured_phase10_trial(ctx, root, boundary)
    if trial is None:
        return None
    phase_result.outputs.extend(trial.outputs)
    if isinstance(trial, CampaignSupport):
        sources.extend(
            {
                "source_phase": "10-external",
                "source_file": source.name,
                "role": "completed magnetic campaign with correction and inversion lineage",
                "support_kind": "geophysics_non_scoring",
            }
            for source in trial.source_files
        )
        notes.append(
            f"Completed magnetic campaign reused: {trial.production_line_count} production "
            f"lines, {trial.observation_count} observations; {trial.stage}, {trial.status}. "
            "Magnetic support does not add independent geological or assay score points."
        )
        gaps.extend(trial.data_gaps)
        return trial
    processed_only = isinstance(trial, processed_geophysics.TmiSupportResult)
    sources.extend(
        {
            "source_phase": "10-external",
            "source_file": source.name,
            "role": (
                "delivered processed TMI; provisional qualitative support only"
                if processed_only
                else "provisional UAV magnetic trial; qualitative support only"
            ),
            "support_kind": "geophysics_non_scoring",
        }
        for source in trial.source_files
    )
    if processed_only:
        notes.append(
            f"delivered TMI support: {trial.observation_count} accepted unique observation(s), "
            f"{trial.rejected_count} rejected row(s) "
            f"({trial.numeric_rejected_count} non-numeric, "
            f"{trial.physical_rejected_count} physically invalid), and "
            f"{trial.exact_duplicate_count} exact duplicate row(s) excluded; scoring remains "
            "disabled because native acquisition and correction lineage are absent."
        )
        gaps.append(
            "delivered TMI is processed support only: native magnetic acquisition, timestamps, "
            "base-station record, platform compensation and correction lineage are absent"
        )
    else:
        notes.append(
            f"magnetic trial: {trial.production_line_count} production lines and "
            f"{trial.production_observation_count} valid 10 Hz observations; target scoring "
            "remains disabled pending base, compensation, infill and tie acquisition."
        )
    return trial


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
        ip_support,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        state=state,
        dem_path=dem_path,
        vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
        vertical_offset_basis=settings.dem_vertical_offset_basis,
        existing=ip_delivery,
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
        terrain_of=bodies.terrain_sampler(
            dem_path,
            epsg=target_epsg,
            fallback_elevation=float(observations["gps_altitude_m"].median()),
            vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
        ),
        boundary=boundary,
        lines=lines,
        anomalies=picks,
        context=atlas_context,
        ip_support=ip_support,
        ip_model=ip_model,
        cutoff_percentile=settings.voxel_min_sensitivity_percentile,
        qualifications=state.gaps,
    )
    picks_csv = magnetic_maps.write_anomaly_csv(output_dir, data_prefix, picks)
    deliverables = (
        gpkg,
        *rasters,
        *products.magnetic_maps.output_files(output_dir, data_prefix),
        *inversion_outputs,
        *_section_outputs(output_dir, data_prefix),
        *figures,
        *(ip_model.outputs if ip_model is not None else ()),
        workbook,
        picks_csv,
        qgis,
        *(ip_support.outputs if ip_support is not None else ()),
        *(delivered.outputs if delivered is not None else ()),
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
    cache_root = _configured_export_cache(ctx.config, source_roots[0])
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
        atlas_context=magnetic_maps.resolve_atlas_context_for_config(ctx.config, ctx.register),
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
    historical,
    state,
):
    """The GemPy geological model of the block from the registered geology, when there is one."""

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
):
    """The DC/IP sections for the campaign: an existing inversion reused, or the lines inverted.

    ``existing`` is a finished IP delivery (an ``ip.process`` run) whose section collection is
    copied in unchanged, so the campaign reports the model that was actually accepted rather
    than a second inversion of the same readings with other settings.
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


def _write_model_sections(output_dir, prefix, epsg, ip_support, count):
    from mining_pipeline.core.interpretation.magnetic_followup import load_parts

    parts = load_parts(output_dir)
    section_lines = model_sections.plan_sections(
        parts, ip_support.lines if ip_support is not None else None, count=count
    )
    if section_lines:
        model_sections.write_sections(output_dir, prefix, epsg, section_lines)
    return section_lines


def _merged_from_geopackage(gpkg: Path, *, epsg: int, spacing: float):
    """Rebuild the merged field for a finished folder straight from its campaign GeoPackage.

    The package already holds every retained reading of both systems and both coverages, so a
    completed run gains the merged sheet without reprocessing the raw survey.
    """

    import fiona
    import geopandas as gpd

    from mining_pipeline.core.magnetics import interpretation
    from mining_pipeline.core.magnetics.contracts import CampaignSettings

    try:
        layers = set(fiona.listlayers(gpkg))
    except (OSError, ValueError):
        return None, None
    if "magnetic_observations_10hz" not in layers:
        return None, None

    def read(name):
        return gpd.read_file(gpkg, layer=name) if name in layers else None

    airborne = read("magnetic_observations_10hz")
    ground = read("ground_magnetic_observations")
    coverage = read("survey_coverage")
    ground_coverage = read("ground_magnetic_coverage")
    gaps = read("coverage_gaps")
    lines = read("flight_lines")
    nominal = None
    if lines is not None and "spacing_from_previous_m" in lines:
        spacings = lines["spacing_from_previous_m"].dropna()
        nominal = float(spacings.median()) if len(spacings) else None
    try:
        mask_geometry = interpretation.merged_mask_geometry(coverage, ground_coverage, gaps)
        merged = interpretation.build_merged_field(
            airborne,
            ground,
            mask_geometry,
            CampaignSettings(target_epsg=epsg, grid_spacing_m=spacing),
            nominal_spacing_m=nominal,
        )
    except (MagneticCampaignError, ValueError, KeyError):
        # The merged sheet is an extra reading of the same data; it must not sink the atlas.
        return None, ground_coverage
    return merged, ground_coverage


def _rebuild_terrain(directory, manifest, context, dem_path, *, epsg, fallback):
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    offset = bodies.campaign_dem_vertical_offset(directory)
    offset_basis = "unrecorded_zero_assumption"
    for name in ("settings", "metrics"):
        value = (manifest.get(name) or {}).get("dem_vertical_offset_m")
        if isinstance(value, int | float) and math.isfinite(value):
            offset_basis = f"recorded_{name}"
            break
    path = dem_path if dem_path is not None else getattr(context, "dem", None)
    reference = {"vertical_offset_m": offset, "vertical_offset_basis": offset_basis}
    if path is None:
        reference.update(
            basis="assumed_flat",
            elevation_m=fallback,
            historical_identity="unrecorded",
            ground_depth_support="unknown",
        )
        display = bodies.terrain_sampler(None, epsg=epsg, fallback_elevation=fallback)
        observed = bodies.terrain_sampler(None, epsg=epsg, fallback_elevation=float("nan"))
        note = (
            f"Terrain reference: assumed flat elevation {fallback:g} m for section display; "
            "no DEM is available. Euler depth below ground is unknown."
        )
    else:
        path = Path(path).resolve()
        observed = bodies.terrain_sampler(
            path,
            epsg=epsg,
            fallback_elevation=float("nan"),
            vertical_offset_m=offset,
        )
        display = observed
        digest = sha256_file(path)
        expected = set()
        for seal in sorted((Path(directory) / "inversion").glob("*/Numerical_Reuse.json")):
            document = json.loads(seal.read_text(encoding="utf8"))
            value = (document.get("identity") or {}).get("terrain_sha256")
            if value:
                expected.add(value)
        identity = (
            "unrecorded"
            if not expected
            else "matches_recorded_inversion_terrain"
            if expected == {digest}
            else "differs_from_recorded_inversion_terrain"
        )
        reference.update(
            basis="dem",
            path=str(path),
            sha256=digest,
            source_contract=json.loads(observed.source_contract),
            historical_identity=identity,
            recorded_inversion_terrain_sha256=sorted(expected),
            ground_depth_support="finite_dem_samples_only",
        )
        note = (
            f"Terrain reference: {path.name} plus vertical offset {offset:+g} m "
            f"({offset_basis}); missing DEM cells remain unknown. "
            f"Historical terrain identity: {identity.replace('_', ' ')}. "
            "The offset does not establish an absolute vertical datum."
        )
    return display, observed, reference, note


def derive_campaign_results(
    directory: Path,
    *,
    boundary,
    epsg: int,
    project_name: str,
    context: magnetic_maps.AtlasContext | None = None,
    dem_path: Path | None = None,
) -> tuple[Path, ...]:
    """Derive saved-campaign anomalies, Euler depths, merged field and section geometry.

    Reads the interpretation rasters, the campaign GeoPackage and the manifest that the campaign
    workflow wrote, so a run completed before the atlas existed gains it without reprocessing.
    Appends the ``magnetic_anomaly_picks`` layer to the GeoPackage and writes a sidecar manifest.
    """

    import fiona
    import geopandas as gpd
    import rasterio

    from mining_pipeline.core.spatial import vector_io

    directory = Path(directory)
    manifests = sorted(directory.glob("*_Phase11_Magnetic_Campaign_Manifest_v01.json"))
    if not manifests:
        raise MagneticCampaignError(f"no Phase 11 campaign manifest under {directory}")
    manifest_path = manifests[0]
    prefix = manifest_path.name.removesuffix("_Phase11_Magnetic_Campaign_Manifest_v01.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    gpkg = directory / f"{prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    if not gpkg.is_file():
        raise MagneticCampaignError(f"campaign GeoPackage is missing: {gpkg}")
    coverage = gpd.read_file(gpkg, layer="survey_coverage")

    grids: dict[str, np.ndarray] = {}
    transform = None
    grid_family = ""
    for family in ("Magnetic", "Ground_Magnetic"):
        for raster in sorted(directory.glob(f"{prefix}_Phase11_{family}_*_v01.tif")):
            name = raster.name.removeprefix(f"{prefix}_Phase11_{family}_").removesuffix("_v01.tif")
            if name.startswith(f"{magnetic_maps.MERGED_TAG}_"):
                # The merged UAV-and-ground field is a product of these grids, on its own extent.
                # It is rebuilt below, never read back as an interpretation grid: on a
                # case-sensitive filesystem it sorts first and would otherwise set the transform
                # every real grid is then rejected against.
                continue
            with rasterio.open(raster) as dataset:
                array = dataset.read(1).astype(float)
                if dataset.nodata is not None:
                    array[array == dataset.nodata] = np.nan
                if transform is None:
                    transform = dataset.transform
                elif not _same_transform(transform, dataset.transform, array.shape, grids):
                    continue
            grids[name] = np.flipud(array)
        if grids:
            grid_family = family
            break
    ground_grids: dict[str, np.ndarray] = {}
    ground_transform = None
    # A ground-only campaign has no airborne family, so the loop above already loaded these
    # very rasters as the interpretation grids; loading them again would pick every anomaly
    # twice and draw one field as two sheets.
    for raster in (
        sorted(directory.glob(f"{prefix}_Phase11_Ground_Magnetic_*_v01.tif"))
        if grid_family == "Magnetic"
        else ()
    ):
        name = raster.name.removeprefix(f"{prefix}_Phase11_Ground_Magnetic_").removesuffix(
            "_v01.tif"
        )
        with rasterio.open(raster) as dataset:
            array = dataset.read(1).astype(float)
            if dataset.nodata is not None:
                array[array == dataset.nodata] = np.nan
            if ground_transform is None:
                ground_transform = dataset.transform
            elif not _same_transform(
                ground_transform, dataset.transform, array.shape, ground_grids
            ):
                continue
        ground_grids[name] = np.flipud(array)
    if not grids or transform is None:
        raise MagneticCampaignError(f"no interpretation rasters under {directory}")

    boundary = boundary.to_crs(epsg=epsg)
    ground_coverage = None
    if "ground_magnetic_coverage" in fiona.listlayers(gpkg):
        ground_coverage = gpd.read_file(gpkg, layer="ground_magnetic_coverage")
    picks = anomalies.pick_with_ground_survey(
        grids,
        transform,
        boundary,
        epsg=epsg,
        coverage=coverage,
        ground_grids=ground_grids,
        ground_transform=ground_transform,
        ground_coverage=ground_coverage,
    )
    slices = tuple(sorted(directory.glob("inversion/**/*_Depth_*m_v01.tif")))
    body_records = bodies.load_bodies(directory / "inversion")
    from mining_pipeline.products import magnetic_followup

    followup = magnetic_followup.load_proposal(directory, prefix)
    ip_support = ip_survey.load_ip_support(directory, prefix)
    delivered = delivered_vectors.load_delivered_vectors(directory, prefix)
    historical = historical_workings.load_historical_workings(directory, prefix)
    ip_model = ip_workflow.load_ip_inversion(directory, prefix)
    geomodel = geological_model.load_geological_model(directory, prefix)
    settings = manifest.get("settings", {}) or {}
    metrics = manifest.get("metrics", {}) or {}
    from mining_pipeline.core.magnetics import euler as euler_module

    terrain_elevation = bodies.surface_elevation_for(body_records, metrics.get("terrain_median_m"))
    terrain, observed_terrain, terrain_reference, terrain_note = _rebuild_terrain(
        directory,
        manifest,
        context,
        dem_path,
        epsg=epsg,
        fallback=terrain_elevation,
    )
    euler_window_cells = int(settings.get("euler_window_cells") or 11)
    euler_frame = euler_module.load_euler_solutions(directory, prefix)
    euler_reference = {"status": "unavailable", "selection": "not_computed"}
    if euler_frame is None:
        plane = metrics.get("prediction_height_m")
        if isinstance(plane, int | float) and math.isfinite(plane):
            eastings, northings = anomalies.grid_axes(next(iter(grids.values())).shape, transform)
            computed = euler_module.solutions_for_grids(
                grids,
                eastings,
                northings,
                plane_elevation_m=float(plane),
                terrain_of=observed_terrain,
                structural_indices=tuple(
                    float(v) for v in (settings.get("euler_structural_indices") or (1.0, 2.0, 3.0))
                ),
                window_cells=euler_window_cells,
            )
            euler_reference = {
                "status": "computed",
                "selection": (
                    "current_terrain_screening_where_supported"
                    if terrain_reference["basis"] == "dem"
                    else "ground_screening_unavailable"
                ),
            }
            if len(computed):
                euler_module.write_euler_solutions(directory, prefix, epsg, computed)
                euler_frame = euler_module.load_euler_solutions(directory, prefix)
        else:
            euler_reference["status"] = "missing_prediction_elevation"
            terrain_note += " Euler was not regenerated: the prediction elevation is unrecorded."
    else:
        euler_frame = euler_module.reference_ground(euler_frame, observed_terrain)
        euler_module.write_euler_solutions(directory, prefix, epsg, euler_frame)
        euler_reference = {
            "status": "ground_reference_updated",
            "selection": "retained_previous_screening",
        }
        terrain_note += (
            " Euler source positions are retained; ground-dependent depths use this terrain. "
            "Historical solution screening has not been revalidated."
        )
    context = context or magnetic_maps.AtlasContext()
    if geomodel is not None:
        terrain_note += " Geological sections retain their saved model terrain where available."
    context = replace(context, sources=(*context.sources, terrain_note))
    merged, merged_ground_coverage = _merged_from_geopackage(
        gpkg, epsg=epsg, spacing=float(settings.get("grid_spacing_m", transform.a))
    )
    if merged is not None:
        magnetic_maps.write_merged_raster(directory, prefix, epsg, merged)
        magnetic_maps.write_merged_support_rasters(directory, prefix, epsg, merged)
    _write_model_sections(
        directory, prefix, epsg, ip_support, int(settings.get("section_count") or 4)
    )
    csv_path = magnetic_maps.write_anomaly_csv(directory, prefix, picks)
    from mining_pipeline.core.magnetics import sections as model_sections

    sections_json = directory / f"{prefix}{model_sections.SECTIONS_SUFFIX}.json"
    section_count = (
        len(json.loads(sections_json.read_text(encoding="utf-8"))) if sections_json.is_file() else 0
    )
    if len(picks):
        vector_io.write_layer(picks, gpkg, "magnetic_anomaly_picks")
    sidecar = directory / f"{prefix}_Phase11_Magnetic_Derived_Results_Manifest_v01.json"
    sidecar.write_text(
        json.dumps(
            {
                "format_version": "1.1.0",
                "source_manifest": manifest_path.name,
                "grids": sorted(grids),
                "inversion_slices": [path.name for path in slices],
                "inversion_bodies": len(body_records),
                "followup_trenches": int(len(followup.trenches)) if followup is not None else 0,
                "followup_scout_holes": int(len(followup.collars)) if followup is not None else 0,
                "ip_lines": ip_support.line_count if ip_support is not None else 0,
                "delivered_vector_layers": len(delivered.layers) if delivered is not None else 0,
                "euler_solutions": int(len(euler_frame)) if euler_frame is not None else 0,
                "model_sections": section_count,
                "historical_collars": (
                    int(len(historical.collars)) if historical is not None else 0
                ),
                "ip_inverted_lines": len(ip_model.lines) if ip_model is not None else 0,
                "geological_model_units": len(geomodel.units) if geomodel is not None else 0,
                "context_sources": list((context or magnetic_maps.AtlasContext()).sources),
                "terrain_reference": terrain_reference,
                "euler_reference": euler_reference,
                **(merged or {}).get("metrics", {}),
                **anomalies.pick_summary(picks, grids),
                "outputs": [gpkg.name, csv_path.name],
                "caveat": anomalies.INTERPRETATION_CAVEAT,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return (gpkg, csv_path, sidecar)


def rebuild_campaign_bodies(
    campaign_dir: Path,
    *,
    epsg: int,
    project_name: str,
    run_id: str,
    boundary,
    dem_path: Path | None = None,
    context: magnetic_maps.AtlasContext | None = None,
    source_roots=None,
    historical_source_selection: historical_workings.ConfiguredHistoricalSources | None = None,
    ip_station_options: dict | None = None,
    followup_settings=None,
    link_external_context: bool = True,
) -> dict[str, Any]:
    """Rebuild the smooth 3-D bodies of a complete campaign folder and everything that shows them.

    ``campaign_dir`` must already be the folder to write: a whole campaign (manifest, campaign
    GeoPackage and ``inversion/`` tree), so the result stays a campaign that
    ``magnetics.followup`` can consume. The bodies come from the saved voxel models within each
    scope's survey footprint; then the delivered vectors, previous workings and context drapes
    are refreshed, an existing follow-up proposal is re-derived on the new bodies, the QGIS
    project is rebuilt and the 3-D scene is redrawn with the proposed holes.
    """

    import geopandas as gpd

    from mining_pipeline.core.ip.survey import load_ip_support
    from mining_pipeline.core.model_support import ModelSupport
    from mining_pipeline.engine.workflows.magnetic_followup import _campaign_package, run_followup
    from mining_pipeline.products import magnetic_followup as followup_products

    campaign_dir = Path(campaign_dir)
    prefix, gpkg = _campaign_package(campaign_dir)
    inversion_dir = campaign_dir / "inversion"
    if not inversion_dir.is_dir():
        raise MagneticCampaignError(f"no inversion folder under {campaign_dir}")
    manifest = json.loads(
        (campaign_dir / f"{prefix}_Phase11_Magnetic_Campaign_Manifest_v01.json").read_text(
            encoding="utf-8"
        )
    )
    boundary = boundary.to_crs(epsg=epsg)
    context = context or magnetic_maps.AtlasContext()
    terrain = bodies.terrain_sampler(
        dem_path,
        epsg=epsg,
        fallback_elevation=float("nan"),
        vertical_offset_m=bodies.campaign_dem_vertical_offset(campaign_dir),
    )
    outputs: list[Path] = list(
        bodies.bodies_from_models(
            inversion_dir,
            epsg=epsg,
            terrain_of=terrain,
            footprints=bodies.scope_footprints(campaign_dir),
        )
    )
    records = bodies.load_bodies(inversion_dir)
    gaps: list[str] = []
    if not records:
        gaps.append("No body surface met the levels inside any scope's footprint.")
        return {
            "body_surfaces": 0,
            "outputs": [_relative(path, campaign_dir) for path in outputs],
            "bodies": [],
            "limitations": gaps,
        }
    roots = acquisition.as_roots(source_roots)
    residual = magnetic_maps.residual_raster(campaign_dir, prefix)
    surface_rgb = surface_extent = None
    surface_name = "Residual magnetic field"
    field_drapes: list = []
    if residual is not None:
        surface_rgb, surface_extent = magnetic_maps.raster_drape(residual)
        surface_name = magnetic_maps.field_drape_name(residual)
        # Beside the merged field the scene keeps each survey's own field: inside the merged
        # model the walked contrast is set by the far larger flown area and cannot be read alone.
        for name in ("Magnetic", "Ground_Magnetic"):
            field = campaign_dir / f"{prefix}_Phase11_{name}_residual_tmi_v01.tif"
            if field.is_file() and field != residual:
                rgba, extent = magnetic_maps.raster_drape(field)
                field_drapes.append((magnetic_maps.field_drape_name(field), rgba, extent))
    delivered = (
        delivered_vectors.build_delivered_vector_support(
            roots, campaign_dir, data_prefix=prefix, target_epsg=epsg
        )
        if roots
        else delivered_vectors.load_delivered_vectors(campaign_dir, prefix)
    )
    if delivered is not None:
        outputs.extend(delivered.outputs)
    selection = historical_source_selection or historical_workings.ConfiguredHistoricalSources(
        (), (), ()
    )
    historical_roots = sorted({*roots, *selection.roots})
    historical = (
        historical_workings.build_historical_workings(
            historical_roots,
            campaign_dir,
            data_prefix=prefix,
            target_epsg=epsg,
            extent_xy=surface_extent,
            terrain_of=bodies.terrain_sampler(
                dem_path,
                epsg=epsg,
                fallback_elevation=bodies.surface_elevation_for(records),
                vertical_offset_m=bodies.campaign_dem_vertical_offset(campaign_dir),
            ),
            registered_sources=selection.records,
            source_diagnostics=selection.diagnostics,
        )
        if historical_roots or selection.records or selection.diagnostics
        else historical_workings.load_historical_workings(campaign_dir, prefix)
    )
    if historical is not None:
        outputs.extend(historical.outputs)
    drapes = (
        *field_drapes,
        *(
            magnetic_maps.context_drapes(context, surface_extent, epsg=epsg)
            if surface_extent is not None and not context.is_empty
            else ()
        ),
        *magnetic_maps.historical_map_drapes(historical, surface_extent, epsg=epsg),
    )
    # The proposal rests on the bodies, so it is re-derived before the scene that draws its holes;
    # the follow-up rebuilds the QGIS project itself.
    # The summary JSON is written even when the proposal found nothing to draw, so it, not the
    # GeoPackage, says whether a proposal already rests on these bodies.
    package = followup_products.proposal_path(campaign_dir, prefix)
    proposal_refreshed = package.is_file() or package.with_suffix(".json").is_file()
    if proposal_refreshed:
        _proposal, refreshed = run_followup(
            campaign_dir,
            boundary=boundary,
            epsg=epsg,
            project_name=project_name,
            dem_path=dem_path,
            context=context,
            settings=followup_settings,
            link_external_context=link_external_context,
            source_root=roots or None,
            historical_source_selection=selection,
            ip_station_options=ip_station_options,
        )
        outputs.extend(refreshed)
    else:
        outputs.append(
            products.rebuild_qgis_from_deliverables(
                campaign_dir,
                project_name=project_name,
                epsg=epsg,
                dem_path=dem_path if link_external_context else None,
                context=context if link_external_context else None,
            )
        )
    proposal = followup_products.load_proposal(campaign_dir, prefix)
    walked = {}
    for layer in ("ground_magnetic_coverage", "ground_magnetic_lines"):
        try:
            walked[layer] = gpd.read_file(gpkg, layer=layer)
        except Exception:  # noqa: BLE001 - an airborne-only campaign has neither layer
            walked[layer] = None
    outputs.append(
        magnetic_scene.write_scene_html(
            campaign_dir,
            prefix,
            project_name=project_name,
            run_id=run_id,
            epsg=epsg,
            bodies=records,
            surface_rgb=surface_rgb,
            surface_extent=surface_extent,
            surface_elevation_m=bodies.surface_elevation_for(records),
            boundary=boundary,
            status=str(manifest.get("status") or CampaignStatus.PROVISIONAL_NON_SCORING.value),
            context_drapes=drapes,
            surface_name=surface_name,
            overlays=[
                *ip_survey.scene_overlays(
                    load_ip_support(campaign_dir, prefix),
                    *ip_survey.inversion_coverage(campaign_dir, prefix),
                    bounds=surface_extent,
                ),
                *ground.scene_overlays(
                    walked["ground_magnetic_coverage"],
                    walked["ground_magnetic_lines"],
                    surface_extent,
                ),
                *delivered_vectors.scene_overlays(delivered, bounds=surface_extent),
                *historical_workings.scene_overlays(historical, surface_extent),
            ],
            drillholes=[
                *historical_workings.scene_drillholes(historical, surface_extent),
                *bodies.scene_proposed_holes(proposal.collars if proposal is not None else None),
            ],
            geology=geological_model.scene_meshes(
                geological_model.load_geological_model(campaign_dir, prefix)
            ),
            terrain_of=terrain,
            blocks=bodies.campaign_block_summaries(campaign_dir, prefix),
        )
    )
    rows = []
    for record in records:
        support = ModelSupport.from_fields(record.get("qualification") or record).fields()
        qualification = [str(record["caveat"])] if record.get("caveat") else []
        if record.get("quantity") == "susceptibility":
            assumption = bodies.scope_metadata(inversion_dir / str(record["scope"])).get(
                "scalar_assumption", "induced magnetisation along the inducing field"
            )
            qualification.append(
                f"The scalar model assumes {assumption}: induced magnetisation only; where "
                "remanence matters trust the MVI body."
            )
        rows.append(
            {
                "body": Path(str(record.get("ply", ""))).stem,
                "scope": record.get("scope"),
                "quantity": record.get("quantity"),
                "level": record.get("level"),
                "unit": record.get("unit"),
                "percentile": record.get("percentile"),
                "level_kind": record.get("level_kind"),
                "volume_m3": record.get("volume_m3"),
                "volume_basis": record.get("volume_basis"),
                "depth_to_top_m": record.get("depth_to_top_m"),
                "doi_constrained_fraction": record.get("doi_constrained_fraction"),
                **support,
                "qualification": qualification,
            }
        )
    return {
        "body_surfaces": len(records),
        "proposal_refreshed": proposal_refreshed,
        "outputs": sorted({_relative(path, campaign_dir) for path in outputs}),
        "bodies": rows,
        "qualifications": [
            "Body surfaces are smoothed isosurfaces of non-unique inversion models at stated "
            "levels; they are not geological contacts, grades or resources.",
            *(
                [
                    "The follow-up proposal was re-derived on these bodies; its holes are "
                    "magnetics-only planning, not approved drilling."
                ]
                if proposal_refreshed
                else []
            ),
        ],
        "limitations": gaps,
    }


def _relative(path: Path, root: Path) -> str:
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return str(path)


def _same_transform(reference, candidate, shape, grids) -> bool:
    if not grids:
        return True
    sample = next(iter(grids.values()))
    return sample.shape == shape and all(
        math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-6)
        for a, b in zip(reference[:6], candidate[:6], strict=True)
    )
