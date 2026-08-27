"""End-to-end magnetic campaign workflow and Phase 11 adapter."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics import acquisition, corrections, interpretation, qaqc
from mining_pipeline.core.magnetics.contracts import (
    CampaignResult,
    CampaignSettings,
    CampaignStage,
    CampaignStatus,
    MagneticCampaignError,
    ProcessingState,
)
from mining_pipeline.products import magnetics as products


def process_campaign(
    *,
    source_root: Path,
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
) -> CampaignResult:
    settings = settings or CampaignSettings(target_epsg=target_epsg)
    if settings.target_epsg != target_epsg:
        raise MagneticCampaignError("campaign settings and project CRS do not match")
    if boundary is None or boundary.empty or boundary.crs is None:
        raise MagneticCampaignError("magnetic processing requires the authoritative boundary")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    boundary = boundary.to_crs(epsg=target_epsg)
    inputs = acquisition.discover_campaign(source_root)
    exports = acquisition.build_export_cache(
        inputs,
        cache_root,
        converter_path=converter_path,
        refresh=refresh_exports,
    )
    state = ProcessingState()
    observations, lines, coverage, gaps, ties, crossovers, geometry_metrics = qaqc.prepare_survey(
        inputs,
        exports,
        boundary=boundary,
        dem_path=dem_path,
        settings=settings,
    )
    state.metrics.update(geometry_metrics)
    state.advance(CampaignStage.GEOMETRY_VALID, check="geometry_valid")
    state.advance(CampaignStage.QA_VALID, check="sensor_qaqc_valid")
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
    base_complete = False
    base = None
    if inputs.base:
        base = corrections.parse_base_files(inputs.base)
        observations, base_metrics = corrections.apply_base_correction(observations, base, settings)
        state.metrics.update(base_metrics)
        base_complete = bool(base_metrics["base_coverage_fraction"] == 1.0)
        state.checks["base_diurnal_coverage_complete"] = base_complete
        observations["tmi_anomaly_nt"] = (
            observations["diurnal_corrected_nt"] - observations["igrf_total_nt"]
        )
        if base_complete and compensated:
            state.advance(CampaignStage.BASE_CORRECTED)
        elif not base_complete:
            state.gaps.append(
                "Base readings do not cover every retained airborne observation within the "
                "allowed interpolation gap."
            )
    else:
        observations["base_mag_nt"] = np.nan
        observations["diurnal_variation_nt"] = np.nan
        observations["diurnal_corrected_nt"] = np.nan
        observations["tmi_anomaly_nt"] = (
            observations["platform_corrected_nt"] - observations["igrf_total_nt"]
        )
        state.checks["base_diurnal_coverage_complete"] = False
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
    level_metrics = {"levelled": False, "crossover_count": len(authoritative_crossovers)}
    if base_complete and compensated:
        observations, level_metrics = corrections.level_lines(
            observations, authoritative_crossovers, settings
        )
    else:
        observations["line_level_offset_nt"] = 0.0
        observations["levelled_nt"] = observations["tmi_anomaly_nt"]
    state.metrics.update(level_metrics)
    state.checks["tie_line_leveling_passed"] = bool(level_metrics["levelled"])
    if level_metrics["levelled"]:
        state.advance(CampaignStage.LEVELLED)
    else:
        state.gaps.append(
            "No accepted tie-line leveling solution is available for the retained production lines."
        )
    sensor_uncertainty = np.nan_to_num(observations["sensor_noise_nt"].to_numpy(float), nan=1.0)
    base_uncertainty = _finite_or(state.metrics.get("base_noise_nt"), 1.0)
    level_uncertainty = _finite_or(state.metrics.get("crossover_rmse_after_nt"), 1.0)
    observations["uncertainty_nt"] = np.sqrt(
        sensor_uncertainty**2 + base_uncertainty**2 + level_uncertainty**2 + 1.0**2
    )
    terrain_complete = (
        dem_path is not None and Path(dem_path).is_file() and observations["agl_m"].notna().all()
    )
    state.checks["terrain_clearance_resolved"] = bool(terrain_complete)
    if not terrain_complete:
        state.gaps.append(
            "Terrain clearance is incomplete; quantitative continuation is not enabled."
        )

    production = (
        compensated and base_complete and bool(level_metrics["levelled"]) and terrain_complete
    )
    if production:
        state.status = CampaignStatus.PRODUCTION
        state.advance(CampaignStage.INTERPRETATION_READY)
    grids, transform, cv_rows, grid_metrics = interpretation.build_interpretation_grids(
        observations,
        lines,
        coverage,
        settings,
        induced_magnetization_supported=induced_magnetization_supported,
    )
    state.metrics.update(grid_metrics)
    state.checks["rtp_assumption_supported"] = induced_magnetization_supported

    inversion_outputs: tuple[Path, ...] = ()
    run_provisional_inversion = not production and _inversion_execution_allowed(
        production=production,
        terrain_complete=terrain_complete,
        mode=settings.inversion_mode,
    )
    if _inversion_execution_allowed(
        production=production,
        terrain_complete=terrain_complete,
        mode=settings.inversion_mode,
    ):
        from mining_pipeline.core.magnetics.inversion import run_inversions

        state.checks["inversion_inputs_production_ready"] = production
        if run_provisional_inversion:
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
                },
                "inversion_uncertainty_basis": state.metrics.get(
                    "provisional_inversion_uncertainty_basis",
                    "propagated sensor, base, leveling and position uncertainty",
                ),
                "data_gaps": list(state.gaps),
            },
        )
        state.metrics.update(inversion_metrics)
        state.checks["inversion_completed"] = True
        if production:
            state.advance(CampaignStage.INVERSION_READY)
    elif settings.inversion_mode in {"scalar", "both"} and not terrain_complete:
        state.checks["inversion_completed"] = False
        state.gaps.append(
            "The explicitly requested inversion was not run because observation elevations "
            "cannot be referenced to a complete terrain surface."
        )

    target_coverage = _target_coverage(targets, coverage, production)
    provenance = _provenance(inputs, exports)
    rasters = products.write_rasters(
        output_dir, data_prefix, target_epsg, grids, transform, state, settings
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
    )
    compact = (
        products.write_compact_100hz(output_dir, data_prefix, exports, lines, boundary, target_epsg)
        if exports
        else None
    )
    workbook = products.write_workbook(
        output_dir, data_prefix, state, lines, crossovers, cv_rows, provenance
    )
    report = products.write_report(output_dir, project_name, data_prefix, run_id, state)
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
        rasters,
        inversion_outputs,
        state.status,
    )
    deliverables = (
        gpkg,
        *rasters,
        *((compact,) if compact is not None else ()),
        workbook,
        report,
        map_pdf,
        qgis,
        *inversion_outputs,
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
            "target_coverage": target_coverage,
            "cache": [
                {
                    "source_sha256": item.source_sha256,
                    "converter_sha256": item.converter_sha256,
                    "metadata": str(item.metadata),
                }
                for item in exports
            ],
            "outputs": [path.name for path in deliverables],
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
        production_line_count=len(lines),
        observation_count_10hz=len(observations),
        target_coverage=target_coverage,
        inversion_outputs=inversion_outputs,
        metrics=dict(state.metrics),
        gaps=tuple(state.gaps),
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
    source_root = ctx.config.phase11_magnetic_root
    if source_root is None:
        return None
    if not source_root.is_dir():
        raise MagneticCampaignError(f"configured Phase 11 magnetic source is absent: {source_root}")
    from mining_pipeline.core.magnetic_processing import resolve_registered_support

    _registered_boundary, dem_path = resolve_registered_support(ctx.config, ctx.register)
    cache_root = (
        (ctx.config.project_root or ctx.config.runs_root)
        / "cache"
        / "magnetics"
        / ctx.config.project.storage_slug
    )
    campaign = process_campaign(
        source_root=source_root,
        output_dir=Path(root) / "02_Geophysics" / "01_Magnetic_Campaign",
        cache_root=cache_root,
        project_name=ctx.config.project.name,
        data_prefix=ctx.config.data_prefix,
        target_epsg=ctx.config.target_epsg,
        boundary=boundary,
        dem_path=dem_path,
        run_id=ctx.run_id,
        targets=targets,
    )
    phase_result.outputs.extend(campaign.outputs)
    sources.extend(
        {
            "source_phase": "11-external",
            "source_file": path.name,
            "role": "UAV magnetic acquisition and correction input",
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
    if campaign is None or readiness is None or readiness.empty:
        return readiness
    result = readiness.copy()
    acquired = result["target_id"].map(
        lambda target_id: campaign.target_coverage.get(str(target_id), False)
    )
    result.loc[acquired, "geophysics_complete"] = "PASS"
    return result


def _target_coverage(targets, coverage, production: bool) -> dict[str, bool]:
    if targets is None or targets.empty:
        return {}
    if targets.crs != coverage.crs:
        targets = targets.to_crs(coverage.crs)
    observed = coverage.geometry.union_all()
    return {
        str(row.target_id): bool(production and row.geometry.intersects(observed))
        for row in targets.itertuples()
    }


def _provenance(inputs, exports):
    export_by_source = {item.source.resolve(): item for item in exports}
    rows = []
    roles = (
        (inputs.survey, "airborne survey"),
        (inputs.base, "base magnetometer"),
        (inputs.vendor_compensation, "vendor platform compensation"),
        (inputs.navigation, "precision navigation"),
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
    return rows


def _finite_or(value, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if np.isfinite(number) else default


def _inversion_execution_allowed(*, production: bool, terrain_complete: bool, mode: str) -> bool:
    if mode == "off":
        return False
    if production:
        return True
    return terrain_complete and mode in {"scalar", "both"}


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
