"""Assemble trial magnetic deliverables from domain processing results."""

from __future__ import annotations

import json
import warnings
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.core.interpretation import processed_geophysics
from mining_pipeline.products import magnetic_trial

if TYPE_CHECKING:
    from mining_pipeline.core.magnetics.support import CampaignSupport


from mining_pipeline.core.magnetics import processing, qaqc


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
    """Process every native file in one acquisition into a non-scoring Phase 10 trial."""

    source_root = Path(source_root)
    native_files = tuple(sorted(source_root.rglob("*.magdata")))
    if not native_files:
        raise processing.MagneticProcessingError(f"no .magdata files found under {source_root}")
    if boundary is None or boundary.empty or boundary.crs is None:
        raise processing.MagneticProcessingError(
            "magnetic processing requires the authoritative boundary"
        )

    settings = settings or processing.MagneticTrialSettings(target_epsg=target_epsg)
    if settings.target_epsg != target_epsg:
        raise processing.MagneticProcessingError(
            "settings CRS does not match the requested target CRS"
        )
    boundary = boundary.to_crs(epsg=target_epsg)
    boundary_union = processing._union_all(boundary.geometry)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    export_cache = Path(export_cache or output_dir.parent / "exports")
    export_cache.mkdir(parents=True, exist_ok=True)

    converter = processing.discover_magarrow_converter(converter_path)
    exports_10hz, exports_100hz = processing.export_magarrow_files(
        native_files,
        export_cache,
        converter,
        reuse=reuse_exports,
    )

    labels = qaqc.source_labels(native_files)
    frames_10hz = {
        labels[source]: processing._read_converter_csv(path).assign(source_stem=labels[source])
        for source, path in zip(native_files, exports_10hz, strict=True)
    }
    gps_frames = {
        name: frame[frame["LocationSource"].eq("G")].copy() for name, frame in frames_10hz.items()
    }
    axis = processing._survey_axis(gps_frames, target_epsg, settings)
    lines = processing._detect_production_lines(gps_frames, axis, target_epsg, settings)
    if lines.empty:
        raise processing.MagneticProcessingError(
            "no production flight lines passed geometry and speed QA"
        )
    observations = processing._production_observations(
        frames_10hz,
        gps_frames,
        lines,
        target_epsg,
        settings=settings,
    )
    if observations.empty:
        raise processing.MagneticProcessingError(
            "production lines were found but carried no valid readings"
        )

    dem_note = "No elevation raster resolved; AGL was not calculated."
    if dem_path is not None and Path(dem_path).is_file():
        observations["terrain_m"] = processing._sample_raster(Path(dem_path), observations)
        observations["agl_m"] = observations["gps_altitude_m"] - observations["terrain_m"]
        dem_note = f"AGL sampled against {Path(dem_path).name}."
    else:
        observations["terrain_m"] = np.nan
        observations["agl_m"] = np.nan

    wmm = processing._wmm_field(observations)
    observations["wmm_total_nt"] = wmm.total_nt
    observations["tmi_residual_nt"] = observations["mag_nt"] - wmm.total_nt
    observations["diurnal_corrected"] = False
    observations["heading_compensated"] = False
    observations["levelled"] = False
    observations["processing_status"] = "PROVISIONAL_NON_SCORING"

    lines = processing._line_noise_metrics(
        lines,
        observations,
        {labels[source]: path for source, path in zip(native_files, exports_100hz, strict=True)},
    )
    tie_line, crossovers = processing._crossover_qa(
        frames_10hz, gps_frames, lines, observations, target_epsg, settings
    )
    coverage, gaps = processing._coverage_layers(lines, boundary_union, settings)
    field_basis = []
    grids, transform = processing._grid_products(
        observations, lines, coverage, wmm, settings, field_basis=field_basis
    )
    rasters = magnetic_trial.write_rasters(
        output_dir,
        data_prefix,
        target_epsg,
        grids,
        transform,
        settings,
        wmm,
        rtp_field_basis=field_basis,
    )

    source_rows = processing._source_rows(native_files, exports_10hz, exports_100hz, converter)
    readiness = processing._inversion_readiness(dem_path, crossovers)
    gpkg = magnetic_trial.write_geopackage(
        output_dir,
        data_prefix,
        observations,
        lines,
        coverage,
        gaps,
        tie_line,
        crossovers,
        source_rows,
        readiness,
    )
    workbook = magnetic_trial.write_qaqc_workbook(
        output_dir,
        data_prefix,
        observations,
        lines,
        crossovers,
        source_rows,
        readiness,
        grids,
        wmm,
        settings,
    )
    report = magnetic_trial.write_report(
        output_dir,
        project_name,
        data_prefix,
        run_id,
        observations,
        lines,
        crossovers,
        readiness,
        wmm,
        dem_note,
        settings,
    )
    map_pdf = magnetic_trial.write_map(
        output_dir,
        project_name,
        data_prefix,
        run_id,
        boundary,
        lines,
        coverage,
        gaps,
        tie_line,
        crossovers,
        target_epsg,
    )
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="You will likely lose important projection information.*",
            category=UserWarning,
        )
        project = magnetic_trial.write_qgis_project(
            output_dir, project_name, data_prefix, target_epsg, gpkg, rasters
        )

    invalid_count = sum(int((frame["MagValid"] != 1).sum()) for frame in frames_10hz.values())
    result_values: dict[str, Any] = {
        "format_version": "1.0.0",
        "generated_at": datetime.now(UTC).isoformat(),
        "run_id": run_id,
        "project": project_name,
        "status": "PROVISIONAL_NON_SCORING",
        "inversion_ready": False,
        "source_files": source_rows,
        "parameters": asdict(settings),
        "wmm": asdict(wmm),
        "rtp_field_basis": field_basis,
        "counts": {
            "native_files": len(native_files),
            "production_lines": len(lines),
            "production_observations_10hz": len(observations),
            "crossovers": len(crossovers),
            "invalid_10hz_records": invalid_count,
        },
        "outputs": [path.name for path in (*rasters, gpkg, workbook, report, map_pdf, project)],
        "readiness": readiness.to_dict(orient="records"),
    }
    manifest = output_dir / f"{data_prefix}_Phase10_Magnetic_Trial_Manifest_v01.json"
    manifest.write_text(json.dumps(result_values, indent=2, default=str) + "\n", encoding="utf-8")

    return processing.MagneticTrialResult(
        output_dir=output_dir,
        source_files=native_files,
        exports_10hz=exports_10hz,
        exports_100hz=exports_100hz,
        geopackage=gpkg,
        rasters=rasters,
        qaqc_workbook=workbook,
        report=report,
        map_pdf=map_pdf,
        qgis_project=project,
        manifest=manifest,
        production_line_count=len(lines),
        production_observation_count=len(observations),
        crossover_count=len(crossovers),
        invalid_record_count=invalid_count,
        wmm_total_nt=wmm.total_nt,
        wmm_declination_deg=wmm.declination_deg,
        wmm_inclination_deg=wmm.inclination_deg,
        inversion_ready=False,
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
    cache_root = (
        (ctx.config.project_root or ctx.config.runs_root)
        / "cache"
        / "magarrow_exports"
        / source_root.name
    )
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


def qgis_raster_layers(project_path: Path, directory: Path) -> list[Any]:
    return magnetic_trial.qgis_raster_layers(project_path, directory)
