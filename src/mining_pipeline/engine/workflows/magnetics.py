"""End-to-end magnetic campaign workflow and Phase 11 adapter."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.drilling import hole_support
from mining_pipeline.core.geology import geological_model
from mining_pipeline.core.interpretation import delivered_vectors
from mining_pipeline.core.ip import survey as ip_survey
from mining_pipeline.core.ip.contracts import InversionSettings
from mining_pipeline.core.magnetics import (
    acquisition,
    anomalies,
    bodies,
    corrections,
    ground,
    interpretation,
    levelling,
    qaqc,
)
from mining_pipeline.core.magnetics import constraints as constraint_models
from mining_pipeline.core.magnetics.contracts import (
    CampaignResult,
    CampaignSettings,
    CampaignStage,
    CampaignStatus,
    MagneticCampaignError,
    ProcessingState,
)
from mining_pipeline.engine.workflows import magnetic_context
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

    A campaign with flights is prepared, corrected, levelled and gridded from them, its walked
    blocks beside it (:func:`_airborne_survey`); one that delivers only walking-magnetometer
    files is the walked blocks alone (:func:`_ground_only_survey`). Every later stage reads the
    survey either way: the context the maps and sections draw, the anomaly picks, the merged
    field, the inversions and their scene, and the products.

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
    drill_sources = magnetic_context.drill_spec_sources(drill_spec, target_epsg)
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
    if inputs.survey or inputs.point_survey:
        survey = _airborne_survey(
            inputs,
            roots,
            output_dir=output_dir,
            cache_root=cache_root,
            data_prefix=data_prefix,
            target_epsg=target_epsg,
            boundary=boundary,
            dem_path=dem_path,
            settings=settings,
            converter_path=converter_path,
            refresh_exports=refresh_exports,
            induced_magnetization_supported=induced_magnetization_supported,
            vertical_alignment_metrics=vertical_alignment_metrics,
            drill_sources=drill_sources,
        )
    else:
        survey = _ground_only_survey(
            inputs,
            roots,
            output_dir=output_dir,
            data_prefix=data_prefix,
            target_epsg=target_epsg,
            boundary=boundary,
            dem_path=dem_path,
            settings=settings,
            vertical_alignment_metrics=vertical_alignment_metrics,
            drill_sources=drill_sources,
        )
    support = _campaign_support(
        survey,
        roots,
        output_dir=output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        boundary=boundary,
        settings=settings,
        atlas_context=atlas_context,
        ip_station_options=ip_station_options,
        ip_delivery=ip_delivery,
        ip_section_settings=ip_section_settings,
        drill_spec=drill_spec,
        drill_sources=drill_sources,
    )
    picks = _pick_anomalies(survey, boundary, target_epsg)
    merged = (
        _merged_field(survey, settings, output_dir, data_prefix, target_epsg)
        if survey.airborne
        else _Merged()
    )
    inversion_outputs = _invert_campaign(
        survey,
        support,
        merged,
        roots,
        targets=targets,
        output_dir=output_dir,
        project_name=project_name,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        boundary=boundary,
        run_id=run_id,
        settings=settings,
        atlas_context=atlas_context,
    )
    return _write_campaign(
        inputs,
        survey,
        support,
        merged,
        picks,
        inversion_outputs,
        targets=targets,
        output_dir=output_dir,
        project_name=project_name,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        boundary=boundary,
        run_id=run_id,
        settings=settings,
        atlas_context=atlas_context,
        link_external_context=link_external_context,
    )


@dataclass
class _Survey:
    """The survey every later stage of a campaign reads, whether it was flown or walked.

    A flown survey carries its own lines, crossovers and grids and, when blocks were walked
    beside it, their campaign in ``ground_campaign``. A ground-only survey is its walked blocks:
    their readings, lines and grids fill the shared fields and ``ground_campaign`` is the same
    campaign.
    """

    airborne: bool
    state: ProcessingState
    delivered: Any
    observations: Any
    lines: Any
    coverage: Any
    gaps: Any
    ties: Any
    crossovers: Any
    grids: dict[str, np.ndarray]
    transform: Any
    ground_campaign: Any
    dem_path: Path | None
    #: Elevation under a body where the terrain model gives none: the readings' median ground.
    fallback_elevation: float
    #: Whether every reading has a terrain elevation, which the inversions need.
    terrain_samples_complete: bool
    exports: tuple = ()
    normalization_manifest: Path | None = None
    base: Any = None
    cv_rows: list = field(default_factory=list)
    grid_metrics: dict = field(default_factory=dict)
    grid_surface: Any = None
    grid_terrain: Any = None
    level_notes: dict = field(default_factory=dict)
    production: bool = False


@dataclass
class _Support:
    """What the maps, sections and scene draw beside the field."""

    terrain_of: Any
    drill_holes: Any
    ip_support: Any
    ip_model: Any
    euler_solutions: Any = None
    euler_path: Path | None = None
    geomodel: Any = None


@dataclass
class _Merged:
    """The one continuous field over everything the flights and the walks recorded."""

    model: dict | None = None
    grids: dict[str, np.ndarray] = field(default_factory=dict)
    outline: Any = None
    rasters: tuple[Path, ...] = ()
    support: tuple[Path, ...] = ()


class _Flights(NamedTuple):
    """The flights normalised, placed and checked, before any correction."""

    exports: Any
    normalization_manifest: Any
    state: Any
    delivered: Any
    observations: Any
    lines: Any
    coverage: Any
    gaps: Any
    ties: Any
    crossovers: Any
    dem_path: Any
    production_geometry_valid: Any


def _qualified_flights(
    inputs,
    roots,
    *,
    output_dir: Path,
    cache_root: Path,
    data_prefix: str,
    target_epsg: int,
    boundary,
    dem_path: Path | None,
    settings: CampaignSettings,
    converter_path: Path | None,
    refresh_exports: bool,
    vertical_alignment_metrics: dict,
    drill_sources: tuple[Path, ...],
) -> _Flights:
    """The flight readings normalised and placed on the terrain, their lines and crossovers
    found, and the geometry and sensor noise checked against the settings."""

    exports, normalized, normalization_manifest = _normalize_campaign(
        inputs, output_dir, cache_root, data_prefix, converter_path, refresh_exports
    )
    state = ProcessingState()
    delivered = magnetic_context.delivered_support(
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
    return _Flights(
        exports=exports,
        normalization_manifest=normalization_manifest,
        state=state,
        delivered=delivered,
        observations=observations,
        lines=lines,
        coverage=coverage,
        gaps=gaps,
        ties=ties,
        crossovers=crossovers,
        dem_path=dem_path,
        production_geometry_valid=production_geometry_valid,
    )


def _airborne_survey(
    inputs,
    roots,
    *,
    output_dir: Path,
    cache_root: Path,
    data_prefix: str,
    target_epsg: int,
    boundary,
    dem_path: Path | None,
    settings: CampaignSettings,
    converter_path: Path | None,
    refresh_exports: bool,
    induced_magnetization_supported: bool,
    vertical_alignment_metrics: dict,
    drill_sources: tuple[Path, ...],
) -> _Survey:
    """The flights prepared, corrected, levelled and gridded, and the walked blocks beside
    them."""

    flights = _qualified_flights(
        inputs,
        roots,
        output_dir=output_dir,
        cache_root=cache_root,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        boundary=boundary,
        dem_path=dem_path,
        settings=settings,
        converter_path=converter_path,
        refresh_exports=refresh_exports,
        vertical_alignment_metrics=vertical_alignment_metrics,
        drill_sources=drill_sources,
    )
    (
        exports,
        normalization_manifest,
        state,
        delivered,
        observations,
        lines,
        coverage,
        gaps,
        ties,
        crossovers,
        dem_path,
        production_geometry_valid,
    ) = flights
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
    observations, level_offsets, level_metrics, level_reason = levelling.level_survey(
        observations, levelling.levelling_evidence(crossovers)
    )
    state.metrics.update(level_metrics)
    observations, level_offsets, overlap = levelling.join_network_parts(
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
        levelling.refine_levelling(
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
    crossovers, lines, coverage, level_notes = levelling.accept_levelling(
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
    return _Survey(
        airborne=True,
        state=state,
        delivered=delivered,
        observations=observations,
        lines=lines,
        coverage=coverage,
        gaps=gaps,
        ties=ties,
        crossovers=crossovers,
        grids=grids,
        transform=transform,
        ground_campaign=ground_campaign,
        dem_path=dem_path,
        fallback_elevation=float(observations["terrain_m"].median()),
        terrain_samples_complete=bool(terrain_samples_complete),
        exports=tuple(exports),
        normalization_manifest=normalization_manifest,
        base=base,
        cv_rows=cv_rows,
        grid_metrics=grid_metrics,
        grid_surface=grid_surface,
        grid_terrain=grid_terrain,
        level_notes=level_notes,
        production=production,
    )


def _ground_only_survey(
    inputs,
    roots,
    *,
    output_dir: Path,
    data_prefix: str,
    target_epsg: int,
    boundary,
    dem_path: Path | None,
    settings: CampaignSettings,
    vertical_alignment_metrics: dict,
    drill_sources: tuple[Path, ...],
) -> _Survey:
    """A campaign that delivers only GSM-19W walking-magnetometer files.

    The ground processor already reconstructs lines, applies the base and IGRF corrections and
    grids the anomaly, so the airborne QA, platform compensation and tie-line levelling stages
    are skipped rather than imitated. Products keep the shared layer and file names so
    downstream readers need no special case, and the result stays provisional and non-scoring.
    """

    import geopandas as gpd

    state = ProcessingState()
    state.metrics.update(vertical_alignment_metrics)
    delivered = magnetic_context.delivered_support(
        roots,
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
    return _Survey(
        airborne=False,
        state=state,
        delivered=delivered,
        observations=observations,
        lines=lines,
        coverage=coverage,
        gaps=(
            ground_campaign.coverage_gaps if ground_campaign.coverage_gaps is not None else empty
        ),
        ties=empty.copy(),
        crossovers=empty.copy(),
        grids=ground_campaign.grids,
        transform=ground_campaign.transform,
        ground_campaign=ground_campaign,
        dem_path=dem_path,
        fallback_elevation=float(observations["gps_altitude_m"].median()),
        # The walked readings stand on the ground, so the inversion needs no flight clearance.
        terrain_samples_complete=True,
        base=base,
    )


def _campaign_support(
    survey: _Survey,
    roots,
    *,
    output_dir: Path,
    data_prefix: str,
    target_epsg: int,
    boundary,
    settings: CampaignSettings,
    atlas_context,
    ip_station_options: dict | None,
    ip_delivery: Path | None,
    ip_section_settings: InversionSettings | None,
    drill_spec: Path | None,
    drill_sources: tuple[Path, ...],
) -> _Support:
    """The terrain, drill holes, IP lines and models the products draw beside the field, and for
    a flown survey its Euler depths and the geological model."""

    state, dem_path = survey.state, survey.dem_path
    terrain_of = bodies.terrain_sampler(
        dem_path,
        epsg=target_epsg,
        fallback_elevation=survey.fallback_elevation,
        vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
    )
    extent_xy = magnetic_maps.grid_extent(survey.grids["residual_tmi"].shape, survey.transform)
    drill_holes = magnetic_context.drill_hole_support(
        drill_spec,
        drill_sources,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        extent_xy=extent_xy,
        terrain_of=terrain_of,
        state=state,
    )
    euler_solutions, euler_path = (
        magnetic_context.euler_support(
            survey.grids,
            survey.transform,
            output_dir,
            data_prefix=data_prefix,
            target_epsg=target_epsg,
            plane_elevation_m=survey.grid_surface,
            terrain_of=terrain_of,
            settings=settings,
            state=state,
        )
        if survey.airborne
        else (None, None)
    )
    # The IP lines are read before the scene so it can name them beside the blocks.
    ip_support = magnetic_context.ip_line_support(
        roots,
        output_dir,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        boundary=boundary,
        state=state,
        station_options=ip_station_options,
    )
    ip_model = magnetic_context.ip_inversion_support(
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
    geomodel = (
        magnetic_context.geological_model_support(
            atlas_context,
            output_dir,
            data_prefix=data_prefix,
            target_epsg=target_epsg,
            extent_xy=extent_xy,
            terrain_of=terrain_of,
            dem_path=dem_path,
            state=state,
            settings=settings,
            drill_holes=drill_holes,
        )
        if survey.airborne
        else None
    )
    return _Support(
        terrain_of=terrain_of,
        drill_holes=drill_holes,
        ip_support=ip_support,
        ip_model=ip_model,
        euler_solutions=euler_solutions,
        euler_path=euler_path,
        geomodel=geomodel,
    )


def _pick_anomalies(survey: _Survey, boundary, target_epsg: int):
    walked = survey.ground_campaign
    if survey.airborne:
        # Picked with the walked blocks: they cover ground no flight reached, and the strongest
        # anomaly on a block can be one only they recorded.
        picks = anomalies.pick_with_ground_survey(
            survey.grids,
            survey.transform,
            boundary,
            epsg=target_epsg,
            coverage=survey.coverage,
            ground_grids=None if walked is None else walked.grids,
            ground_transform=None if walked is None else walked.transform,
            ground_coverage=None if walked is None else walked.coverage,
        )
    else:
        picks = anomalies.pick_anomalies(
            survey.grids, survey.transform, boundary, epsg=target_epsg, coverage=survey.coverage
        )
    survey.state.metrics.update(anomalies.pick_summary(picks, survey.grids))
    return picks


def _merged_field(
    survey: _Survey, settings: CampaignSettings, output_dir: Path, data_prefix: str, epsg: int
) -> _Merged:
    """One continuous field over everything both systems recorded, gaps between flight blocks
    included. It is an extra reading of data already accepted, so it must not sink the run."""

    state, walked = survey.state, survey.ground_campaign
    walked_observations = None if walked is None else walked.observations
    # A failure part-way keeps what was already drawn: its outline and any raster written.
    outline, rasters, support = None, (), ()
    try:
        outline = interpretation.merged_mask_geometry(
            survey.coverage, None if walked is None else walked.coverage, survey.gaps
        )
        merged = interpretation.build_merged_field(
            survey.observations,
            walked_observations,
            outline,
            settings,
            nominal_spacing_m=_measured_spacing(survey.coverage),
            terrain_of=survey.grid_terrain,
            spacing_lines={
                "airborne": survey.lines,
                "ground": None if walked is None else walked.lines,
            },
        )
        grids, grid_metrics = interpretation.merged_derivative_products(
            merged, survey.observations, walked_observations, settings
        )
        merged["metrics"].update(grid_metrics)
        merged["metrics"].update(products.microlevel_tags(state.metrics, prefix="merged_"))
        rasters = magnetic_maps.write_merged_rasters(output_dir, data_prefix, epsg, merged, grids)
        support = magnetic_maps.write_merged_support_rasters(output_dir, data_prefix, epsg, merged)
        state.metrics.update(merged["metrics"])
        if merged["metrics"].get("merged_inferred_area_ha"):
            state.gaps.append("Merged field: " + str(merged["metrics"]["merged_inferred_note"]))
    except (MagneticCampaignError, ValueError, KeyError, OSError) as exc:
        state.gaps.append(f"The merged UAV and ground field was not built: {exc}")
        return _Merged(outline=outline, rasters=rasters, support=support)
    return _Merged(model=merged, grids=grids, outline=outline, rasters=rasters, support=support)


def _invert_campaign(
    survey: _Survey,
    support: _Support,
    merged: _Merged,
    roots,
    *,
    targets,
    output_dir: Path,
    project_name: str,
    data_prefix: str,
    target_epsg: int,
    boundary,
    run_id: str,
    settings: CampaignSettings,
    atlas_context,
) -> tuple[Path, ...]:
    """The inversions the settings ask for and the scene of the bodies they draw."""

    state = survey.state
    walked = survey.ground_campaign
    if not _inversion_execution_allowed(
        terrain_complete=survey.terrain_samples_complete, mode=settings.inversion_mode
    ) or not (survey.airborne or settings.invert_ground_survey):
        if settings.inversion_mode == "off":
            return ()
        if survey.airborne:
            state.checks["inversion_completed"] = False
            state.gaps.append(
                "The requested inversion was not run because observation elevations cannot be "
                "referenced to a complete terrain surface."
            )
        else:
            state.gaps.append(
                "No inversion was run: ground-survey inversion is explicitly disabled "
                "by invert_ground_survey=False."
            )
        return ()
    constraint_paths = constraint_models.discover_constraints(roots)
    if survey.airborne:
        observations = survey.observations
        state.checks["inversion_inputs_production_ready"] = survey.production
        if not survey.production:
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
        outputs, metrics = run_inversions(
            observations,
            targets,
            output_dir / "inversion",
            settings,
            mode=settings.inversion_mode,
            coverage=survey.coverage,
            dem_path=survey.dem_path,
            constraint_paths=constraint_paths,
            # The walked blocks are inverted beside the flown ones, each as its own scope; the
            # ground sensor is placed at its carried height over the DEM, not at the GPS altitude.
            ground_observations=None if walked is None else walked.observations,
            ground_coverage=None if walked is None else walked.coverage,
            context={
                "campaign_status": state.status.value,
                "production_correction_checks": {
                    key: state.checks.get(key, False)
                    for key in (
                        "vendor_platform_compensation",
                        "base_diurnal_coverage_complete",
                        "tie_line_leveling_passed",
                        "terrain_clearance_resolved",
                        "vertical_reference_validated",
                    )
                },
                "inversion_uncertainty_basis": state.metrics.get(
                    "provisional_inversion_uncertainty_basis",
                    "propagated sensor, base, leveling and position uncertainty",
                ),
                "data_gaps": list(state.gaps),
            },
        )
        state.metrics.update(metrics)
        fit_statuses = {key: value for key, value in metrics.items() if key.endswith("_fit_status")}
        state.checks["inversion_completed"] = bool(fit_statuses)
        state.checks["inversion_fit_targets_reached"] = bool(fit_statuses) and all(
            value == "FIT_TARGET_REACHED" for value in fit_statuses.values()
        )
        for key, value in fit_statuses.items():
            if value != "FIT_TARGET_REACHED":
                state.gaps.append(f"Inversion {key.removesuffix('_fit_status')}: {value}.")
    else:
        try:
            outputs, metrics = run_inversions(
                None,
                targets,
                output_dir / "inversion",
                settings,
                mode=settings.inversion_mode,
                dem_path=survey.dem_path,
                constraint_paths=constraint_paths,
                ground_observations=survey.observations,
                ground_coverage=survey.coverage,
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
            return ()
        state.metrics.update(metrics)
        state.checks["inversion_completed"] = True
    state.advance(CampaignStage.INVERSION_READY)
    if settings.inversion_models_only:
        state.gaps.append(MODELS_ONLY_NOTE)
    body_records = bodies.load_bodies(output_dir / "inversion")
    if not body_records:
        return outputs
    scene = _write_body_scene(
        survey,
        support,
        merged,
        body_records,
        output_dir=output_dir,
        project_name=project_name,
        data_prefix=data_prefix,
        target_epsg=target_epsg,
        boundary=boundary,
        run_id=run_id,
        atlas_context=atlas_context,
    )
    state.metrics["inversion_bodies"] = len(body_records)
    return (*outputs, scene)


def _write_body_scene(
    survey: _Survey,
    support: _Support,
    merged: _Merged,
    body_records,
    *,
    output_dir: Path,
    project_name: str,
    data_prefix: str,
    target_epsg: int,
    boundary,
    run_id: str,
    atlas_context,
) -> Path:
    """The inverted bodies in 3-D over the field they were inverted from."""

    state, walked = survey.state, survey.ground_campaign
    field_drapes = []
    if not survey.airborne:
        extent = magnetic_maps.grid_extent(survey.grids["residual_tmi"].shape, survey.transform)
        surface_rgba = magnetic_maps.residual_rgba(survey.grids["residual_tmi"])
        surface_name = "Residual field, ground walking survey"
    else:
        airborne_extent = magnetic_maps.grid_extent(
            survey.grids["residual_tmi"].shape, survey.transform
        )
        airborne_rgba = magnetic_maps.residual_rgba(survey.grids["residual_tmi"])
        if merged.model is not None:
            # The merged field leads the scene: no holes, both systems. UAV-only stays as a
            # second drape for comparison.
            extent = magnetic_maps.grid_extent(
                merged.model["field"].shape, merged.model["transform"]
            )
            surface_rgba = magnetic_maps.residual_rgba(merged.model["field"])
            surface_name = "Merged residual field"
            field_drapes = [("Residual field, UAV survey only", airborne_rgba, airborne_extent)]
            # The walking survey reads at the surface and covers ground no flight reached, so
            # it earns a drape of its own: inside the merged model its own contrast is set by
            # the far larger airborne area, and the reader cannot see it by itself.
            if walked is not None and "residual_tmi" in walked.grids:
                walked_grid = walked.grids["residual_tmi"]
                field_drapes.append(
                    (
                        "Residual field, ground walking survey only",
                        magnetic_maps.residual_rgba(walked_grid),
                        magnetic_maps.grid_extent(walked_grid.shape, walked.transform),
                    )
                )
        else:
            extent, surface_rgba = airborne_extent, airborne_rgba
            surface_name = "Residual field, UAV survey only"
    walked_blocks = (
        bodies.block_summaries(
            walked.lines,
            # The inversion's fit and DOI for a walked block live in the run metrics; the
            # ground metrics say how it was walked and gridded.
            {**walked.metrics, **state.metrics},
            label="Walking block",
            note=bodies.WALKING_NOTE,
        )
        if walked is not None
        else ()
    )
    return magnetic_scene.write_scene_html(
        output_dir,
        data_prefix,
        project_name=project_name,
        run_id=run_id,
        epsg=target_epsg,
        bodies=body_records,
        surface_rgb=surface_rgba,
        surface_extent=extent,
        surface_elevation_m=bodies.surface_elevation_for(body_records, survey.fallback_elevation),
        boundary=boundary,
        status=state.status.value,
        context_drapes=(
            *field_drapes,
            *(
                magnetic_maps.context_drapes(atlas_context, extent, epsg=target_epsg)
                if atlas_context is not None and not atlas_context.is_empty
                else ()
            ),
        ),
        surface_name=surface_name,
        overlays=[
            *ip_survey.scene_overlays(
                support.ip_support,
                *ip_survey.inversion_coverage(output_dir, data_prefix),
                bounds=extent,
            ),
            *(
                ground.scene_overlays(walked.coverage, walked.lines, extent)
                if walked is not None
                else ()
            ),
            *delivered_vectors.scene_overlays(survey.delivered, bounds=extent),
            *hole_support.scene_overlays(support.drill_holes),
        ],
        drillholes=hole_support.scene_drillholes(support.drill_holes),
        geology=geological_model.scene_meshes(support.geomodel),
        terrain_of=support.terrain_of,
        blocks=[
            *(bodies.block_summaries(survey.lines, state.metrics) if survey.airborne else ()),
            *walked_blocks,
        ],
    )


def _write_campaign(
    inputs,
    survey: _Survey,
    support: _Support,
    merged: _Merged,
    picks,
    inversion_outputs: tuple[Path, ...],
    *,
    targets,
    output_dir: Path,
    project_name: str,
    data_prefix: str,
    target_epsg: int,
    boundary,
    run_id: str,
    settings: CampaignSettings,
    atlas_context,
    link_external_context: bool,
) -> CampaignResult:
    """The campaign's rasters, layers, workbook, QGIS project, figures and sheets, and its
    manifest over them."""

    state, walked = survey.state, survey.ground_campaign
    dem_path = survey.dem_path
    target_coverage_evidence = _target_coverage_evidence(
        targets, survey.coverage, survey.production
    )
    target_coverage = _covered(target_coverage_evidence)
    provenance = _provenance(
        inputs,
        survey.exports,
        survey.lines,
        survey.observations,
        walked,
        point_records=json.loads(
            str(
                state.metrics.get(
                    "normalized_sources", state.metrics.get("point_survey_sources", "[]")
                )
            )
        ),
    )
    rasters = (
        products.write_rasters(
            output_dir, data_prefix, target_epsg, survey.grids, survey.transform, state, settings
        )
        if survey.airborne
        else ()
    )
    ground_rasters = (
        products.write_ground_rasters(output_dir, data_prefix, target_epsg, walked, settings)
        if walked is not None
        else ()
    )
    gpkg = products.write_geopackage(
        output_dir,
        data_prefix,
        survey.observations,
        survey.lines,
        survey.coverage,
        survey.gaps,
        survey.ties,
        survey.crossovers,
        state,
        provenance,
        target_coverage,
        # A ground-only survey's walked readings already fill the shared layers; its walked
        # layers are not written a second time.
        walked if survey.airborne else None,
        anomalies=picks,
        target_coverage_evidence=target_coverage_evidence,
    )
    compact = (
        products.write_compact_100hz(
            output_dir, data_prefix, survey.exports, survey.lines, boundary, target_epsg
        )
        if survey.exports
        else None
    )
    workbook = products.write_workbook(
        output_dir,
        data_prefix,
        state,
        survey.lines,
        survey.crossovers,
        survey.cv_rows,
        provenance,
        walked,
    )
    qgis = products.write_qgis(
        output_dir,
        project_name,
        data_prefix,
        target_epsg,
        gpkg,
        products.campaign_rasters((*rasters, *ground_rasters, *merged.rasters)),
        inversion_outputs,
        state.status,
        settings,
        # The DEM lives in the raw archive like the rest of the context, so it is linked on the
        # same terms; without it the project simply carries no 3D terrain view.
        dem_path=dem_path if link_external_context else None,
        dem_vertical_offset_m=float(settings.dem_vertical_offset_m or 0.0),
        context=atlas_context if link_external_context else None,
    )
    section_lines = magnetic_context.write_model_sections(
        output_dir, data_prefix, target_epsg, support.ip_support, settings.section_count
    )
    from mining_pipeline.products.inversion_figures import write_campaign_figures

    figures = write_campaign_figures(
        output_dir,
        data_prefix,
        epsg=target_epsg,
        grids=survey.grids,
        transform=survey.transform,
        section_lines=section_lines,
        terrain_of=support.terrain_of,
        boundary=boundary,
        lines=survey.lines,
        anomalies=picks,
        context=atlas_context,
        ip_support=support.ip_support,
        ip_model=support.ip_model,
        geomodel=support.geomodel,
        euler_solutions=support.euler_solutions,
        cutoff_percentile=settings.voxel_min_sensitivity_percentile,
        qualifications=state.gaps,
        drill_holes=support.drill_holes,
        body_pages=not settings.inversion_models_only,
    )
    picks_csv = magnetic_maps.write_anomaly_csv(output_dir, data_prefix, picks)
    flown_scopes = (
        [
            *_merged_sheet_scopes(
                merged.model, merged.grids, merged.outline, level_note=survey.level_notes.get("")
            ),
            *magnetic_grids.block_scopes(
                survey.grids,
                survey.transform,
                survey.coverage,
                label="Airborne block",
                notes=(_prediction_note(survey.grid_metrics),),
                block_notes=survey.level_notes,
            ),
        ]
        if survey.airborne
        else []
    )
    sheets = _write_map_sheets(
        output_dir,
        data_prefix,
        project_name=project_name,
        run_id=run_id,
        epsg=target_epsg,
        boundary=boundary,
        state=state,
        scopes=[*flown_scopes, *_ground_sheet_scopes(walked)],
    )
    deliverables = (
        *((survey.normalization_manifest,) if survey.normalization_manifest is not None else ()),
        gpkg,
        *rasters,
        *ground_rasters,
        *products.magnetic_maps.output_files(output_dir, data_prefix),
        *sheets,
        *(support.geomodel.outputs if support.geomodel is not None else ()),
        *((support.euler_path,) if support.euler_path is not None else ()),
        *(support.ip_model.outputs if support.ip_model is not None else ()),
        *magnetic_context.section_outputs(output_dir, data_prefix),
        *figures,
        *merged.rasters,
        *merged.support,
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
        *(support.ip_support.outputs if support.ip_support is not None else ()),
        *(survey.delivered.outputs if survey.delivered is not None else ()),
        *(support.drill_holes.outputs if support.drill_holes is not None else ()),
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
        ground_campaign=walked,
        # A ground-only campaign's walked blocks are the campaign, at its own stage.
        ground_stage=(
            state.stage.value
            if not survey.airborne
            else (None if walked is None else walked.metrics["stage"])
        ),
        exports=survey.exports,
        deliverables=deliverables,
        gpkg=gpkg,
        rasters=rasters if survey.airborne else ground_rasters,
        qgis=qgis,
        inversion_outputs=inversion_outputs,
        observation_count=len(survey.observations),
        production_line_count=(
            len(survey.lines)
            if not survey.airborne or settings.survey_selection == "production_lines"
            else 0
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
                    "sha256": sha256_file(path),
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
    from mining_pipeline.core.magnetics.measurements import sample_raster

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
    sampled = np.asarray(sample_raster(recovered.path, observations.loc[missing]), dtype=float)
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
