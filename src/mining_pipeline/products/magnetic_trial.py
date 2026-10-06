"""Render the Phase 10 magnetic trial package from processed survey data."""

from __future__ import annotations

import json
import math
import os
import tempfile
import warnings
from pathlib import Path

import numpy as np

from mining_pipeline.core.spatial import raster_writers, vector_io
from mining_pipeline.core.terrain import drone_survey
from mining_pipeline.products import pdf_map, qgis_project, report_docx


def write_rasters(
    output_dir, data_prefix, target_epsg, grids, transform, settings, wmm, *, rtp_field_basis=()
):
    import rasterio

    names = {
        "tmi_residual": "TMI_Residual_WMM_Removed_10m",
        "reduced_to_pole": "RTP_Induced_Magnetization_Assumption_10m",
        "total_gradient_amplitude": "TMI_Total_Gradient_Amplitude_10m",
        "tilt_angle": "TMI_Tilt_Angle_Degrees_10m",
    }
    outputs: list[Path] = []
    for key, token in names.items():
        destination = output_dir / f"{data_prefix}_Phase10_Magnetic_Trial_{token}_v01.tif"
        array = np.flipud(grids[key]).astype("float32")
        array[~np.isfinite(array)] = -9999.0
        with tempfile.TemporaryDirectory() as temporary:
            plain = Path(temporary) / "plain.tif"
            with rasterio.open(
                plain,
                "w",
                driver="GTiff",
                width=array.shape[1],
                height=array.shape[0],
                count=1,
                dtype="float32",
                crs=f"EPSG:{target_epsg}",
                transform=transform,
                nodata=-9999.0,
            ) as dataset:
                dataset.write(array, 1)
                dataset.update_tags(
                    status="PROVISIONAL_NON_SCORING",
                    target_scoring_allowed="false",
                    diurnal_corrected="false",
                    heading_compensated="false",
                    levelled="false",
                    grid_method="Harmonica EquivalentSources",
                    grid_spacing_m=str(settings.grid_spacing_m),
                    wmm_date=wmm.date,
                    wmm_total_nt=f"{wmm.total_nt:.6f}",
                    wmm_declination_deg=f"{wmm.declination_deg:.8f}",
                    wmm_declination_reference="geographic north",
                    wmm_inclination_deg=f"{wmm.inclination_deg:.8f}",
                )
                if key == "reduced_to_pole" and rtp_field_basis:
                    dataset.update_tags(
                        declination_reference="projected grid north",
                        rtp_field_basis=json.dumps(rtp_field_basis, sort_keys=True),
                    )
            if destination.exists():
                destination.unlink()
            raster_writers.write_cog(
                plain,
                destination,
                compress="DEFLATE",
                predictor="3",
                overview_resampling="AVERAGE",
            )
        outputs.append(destination)
    return tuple(outputs)


def write_geopackage(
    output_dir,
    data_prefix,
    observations,
    lines,
    coverage,
    gaps,
    tie_line,
    crossovers,
    sources,
    readiness,
):
    import pandas as pd

    path = output_dir / f"{data_prefix}_Phase10_Magnetic_Trial_Data_v01.gpkg"
    if path.exists():
        path.unlink()
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="You will likely lose important projection information.*",
            category=UserWarning,
        )
        vector_io.write_layer(observations, path, "production_observations")
        vector_io.write_layer(lines, path, "production_lines")
        vector_io.write_layer(coverage, path, "qualitative_coverage")
        if not gaps.empty:
            vector_io.write_layer(gaps, path, "coverage_gaps")
        if not tie_line.empty:
            vector_io.write_layer(tie_line, path, "qa_tie_flight")
        if not crossovers.empty:
            vector_io.write_layer(crossovers, path, "crossover_qa")
        vector_io.write_attribute_table(pd.DataFrame(sources), path, "source_provenance")
        vector_io.write_attribute_table(readiness, path, "inversion_readiness")
    return path


def write_qaqc_workbook(
    output_dir,
    data_prefix,
    observations,
    lines,
    crossovers,
    sources,
    readiness,
    grids,
    wmm,
    settings,
):
    import pandas as pd

    path = output_dir / f"{data_prefix}_Phase10_Magnetic_Trial_QAQC_v01.xlsx"
    residuals = crossovers["residual_nt"] if not crossovers.empty else pd.Series(dtype=float)
    summary = pd.DataFrame(
        [
            ("status", "PROVISIONAL_NON_SCORING"),
            ("target_scoring_allowed", False),
            ("inversion_ready", False),
            ("production_lines", len(lines)),
            ("production_observations_10hz", len(observations)),
            ("invalid_production_observations", 0),
            ("crossover_count", len(crossovers)),
            (
                "crossover_rmse_nt",
                float(np.sqrt(np.mean(np.square(residuals)))) if len(residuals) else np.nan,
            ),
            ("crossover_max_abs_nt", float(residuals.abs().max()) if len(residuals) else np.nan),
            ("median_agl_m", float(observations["agl_m"].median())),
            ("wmm_total_nt", wmm.total_nt),
            ("wmm_declination_deg", wmm.declination_deg),
            ("wmm_inclination_deg", wmm.inclination_deg),
            ("grid_spacing_m", settings.grid_spacing_m),
        ],
        columns=["metric", "value"],
    )
    raster_rows = []
    for name, array in grids.items():
        finite = array[np.isfinite(array)]
        raster_rows.append(
            {
                "product": name,
                "valid_cells": finite.size,
                "minimum": float(finite.min()),
                "median": float(np.median(finite)),
                "maximum": float(finite.max()),
            }
        )
    with pd.ExcelWriter(path) as workbook:
        summary.to_excel(workbook, sheet_name="summary", index=False)
        lines.drop(columns="geometry").to_excel(
            workbook, sheet_name="production_lines", index=False
        )
        crossovers.drop(columns="geometry").to_excel(workbook, sheet_name="crossovers", index=False)
        pd.DataFrame(sources).to_excel(workbook, sheet_name="source_provenance", index=False)
        readiness.to_excel(workbook, sheet_name="inversion_readiness", index=False)
        pd.DataFrame(raster_rows).to_excel(workbook, sheet_name="raster_statistics", index=False)
    return path


def write_report(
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
):
    crossover_rmse = (
        float(np.sqrt(np.mean(np.square(crossovers["residual_nt"]))))
        if not crossovers.empty
        else float("nan")
    )
    crossover_max = (
        float(crossovers["residual_nt"].abs().max()) if not crossovers.empty else float("nan")
    )
    line_rows = tuple(
        (
            str(item.line_id),
            str(item.block_id),
            str(item.direction),
            f"{item.length_m:.1f}",
            f"{item.spacing_from_previous_m:.1f}"
            if math.isfinite(item.spacing_from_previous_m)
            else "-",
            f"{item.noise_100hz_nt:.3f}",
        )
        for item in lines.itertuples()
    )
    blockers = tuple(
        f"{row.requirement}: {row.required_action}"
        for row in readiness.itertuples()
        if row.status not in {"AVAILABLE"}
    )
    report = report_docx.Report(
        title="Phase 10 UAV Magnetic Trial",
        subtitle=(
            f"Project: {project_name}",
            f"Run: {run_id}",
            "Status: PROVISIONAL / NON-SCORING / NOT READY FOR 3D SUSCEPTIBILITY INVERSION",
        ),
        sections=(
            report_docx.Section(
                "Acquisition used",
                (
                    report_docx.Paragraph(
                        f"The official Geometrics converter produced valid 10 Hz and 100 Hz exports. "
                        f"{len(lines)} production lines and {len(observations)} valid 10 Hz production "
                        "observations were retained. The high-speed diagonal flight is QA-only."
                    ),
                    report_docx.Table(
                        header=(
                            "Line",
                            "Block",
                            "Direction",
                            "Length m",
                            "Previous spacing m",
                            "100 Hz noise nT",
                        ),
                        rows=line_rows,
                    ),
                ),
            ),
            report_docx.Section(
                "Deterministic processing",
                (
                    report_docx.Paragraph(
                        f"WMM2025 at {wmm.date}, {wmm.latitude:.6f} N, {wmm.longitude:.6f} E: "
                        f"F={wmm.total_nt:.3f} nT, D={wmm.declination_deg:.6f} degrees, "
                        f"I={wmm.inclination_deg:.6f} degrees. {dem_note}"
                    ),
                    report_docx.Paragraph(
                        f"Harmonica EquivalentSources gridded each three-line block separately "
                        f"at {settings.grid_spacing_m:g} m. RTP assumes induced magnetization aligned "
                        "with WMM; total-gradient amplitude and tilt are derivative interpretation aids."
                    ),
                ),
            ),
            report_docx.Section(
                "QA/QC result",
                (
                    report_docx.Paragraph(
                        f"The fast diagonal produced {len(crossovers)} crossovers: "
                        f"RMSE {crossover_rmse:.2f} nT and maximum absolute residual "
                        f"{crossover_max:.2f} nT. It was not used to level the survey."
                    ),
                    report_docx.Paragraph(
                        "No same-day base record or heading-compensation calibration was found. "
                        "The rasters therefore preserve diurnal and aircraft-heading uncertainty and "
                        "must not contribute magnetic points to the final target matrix."
                    ),
                ),
            ),
            report_docx.Section(
                "3D susceptibility inversion blockers", (report_docx.Bullets(blockers),)
            ),
            report_docx.Section(
                "Permitted use",
                (
                    report_docx.Paragraph(
                        "Use the COGs and QGIS project for local qualitative anomaly review and to "
                        "design infill/base/tie acquisition. Do not use them for resource modelling, "
                        "quantitative depth claims, target scoring, or 3D susceptibility inversion."
                    ),
                ),
            ),
        ),
    )
    return report_docx.write_report(
        report, output_dir / f"{data_prefix}_Phase10_Magnetic_Trial_Report_v01.docx"
    )


def write_map(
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
):
    layers = [
        pdf_map.MapLayer(
            "Qualitative magnetic coverage",
            tuple(coverage.geometry),
            stroke=(0.0, 0.25, 0.85),
            line_width=1.4,
        ),
        pdf_map.MapLayer(
            "Production lines", tuple(lines.geometry), stroke=(0.05, 0.15, 0.45), line_width=1.2
        ),
    ]
    if not gaps.empty:
        layers.append(
            pdf_map.MapLayer(
                "Unsurveyed gap",
                tuple(gaps.geometry),
                stroke=(0.65, 0.15, 0.0),
                fill=(1.0, 0.4, 0.0),
                line_width=1.2,
            )
        )
    if not tie_line.empty:
        layers.append(
            pdf_map.MapLayer(
                "Fast QA flight", tuple(tie_line.geometry), stroke=(0.55, 0.25, 0.65), dashed=True
            )
        )
    if not crossovers.empty:
        layers.append(
            pdf_map.MapLayer(
                "Crossovers",
                tuple(crossovers.geometry.buffer(8)),
                stroke=(0.55, 0.0, 0.08),
                fill=(0.9, 0.0, 0.15),
            )
        )
    local_context = _union_all(lines.geometry).envelope.buffer(500)
    local_boundary = _union_all(boundary.geometry).intersection(local_context)
    boundary_edge = local_boundary.boundary
    if not boundary_edge.is_empty:
        layers.append(
            pdf_map.MapLayer(
                "Licence boundary", (boundary_edge,), stroke=(0.75, 0.05, 0.05), dashed=True
            )
        )
    return pdf_map.write_map_pdf(
        output_dir / f"{data_prefix}_Phase10_Magnetic_Trial_Coverage_Map_v01.pdf",
        title="Phase 10 UAV Magnetic Trial Coverage",
        subtitle=project_name,
        crs_label=f"EPSG:{target_epsg}",
        run_id=run_id,
        layers=tuple(layers),
        notes=(
            "All production lines are inside the licence.",
            "Provisional non-scoring trial; fast diagonal retained as QA only.",
        ),
        footer="Not ready for 3D susceptibility inversion.",
        clip_boundary=local_boundary,
    )


def write_qgis_project(output_dir, project_name, data_prefix, target_epsg, gpkg, rasters):
    path = output_dir / f"{data_prefix}_Phase10_Magnetic_Trial.qgz"
    layers, extent = qgis_project.layers_from_geopackages(path, ((gpkg, "Magnetic QA"),))
    for raster in reversed(rasters):
        import rasterio

        with rasterio.open(raster) as dataset:
            values = dataset.read(1, masked=True).compressed()
        lower, upper = np.percentile(values, (2, 98))
        if upper <= lower:
            upper = lower + 1.0
        source = os.path.relpath(raster, path.parent).replace("\\", "/")
        ramp = "spectral" if "Gradient" in raster.name else "diverging"
        layers.insert(
            0,
            qgis_project.QgzLayer(
                raster.stem.replace("_", " "),
                source,
                "Raster",
                provider="gdal",
                raster_style=qgis_project.pseudocolor_style(float(lower), float(upper), ramp=ramp),
                group="Provisional magnetic rasters",
                visible="TMI_Residual" in raster.name,
                read_only=True,
            ),
        )
    return qgis_project.write_layered_qgz(
        path,
        epsg=target_epsg,
        title=f"{project_name} Phase 10 Magnetic Trial",
        layers=layers,
        initial_extent=extent,
    )


def qgis_raster_layers(project_path: Path, directory: Path) -> list[qgis_project.QgzLayer]:
    layers: list[qgis_project.QgzLayer] = []
    for raster in sorted(Path(directory).glob("*.tif"), reverse=True):
        minimum, maximum = drone_survey.display_range(raster)
        source = os.path.relpath(raster, Path(project_path).parent).replace("\\", "/")
        layers.append(
            qgis_project.QgzLayer(
                raster.stem.replace("_", " "),
                source,
                "Raster",
                provider="gdal",
                raster_style=qgis_project.pseudocolor_style(
                    minimum,
                    maximum,
                    ramp="spectral" if "Gradient" in raster.name else "diverging",
                ),
                visible="TMI_Residual" in raster.name,
                group="Provisional magnetic trial",
                read_only=True,
            )
        )
    return layers


def _union_all(series):
    return series.union_all() if hasattr(series, "union_all") else series.unary_union
