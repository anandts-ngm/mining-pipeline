"""Render production and provisional magnetic campaign deliverables."""

from __future__ import annotations

import json
import math
import os
import tempfile
import warnings
from dataclasses import replace
from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics.contracts import TARGET_COVERAGE_FIELDS
from mining_pipeline.core.spatial import raster_writers, vector_io
from mining_pipeline.products import magnetic_maps, pdf_map, qgis_project, report_docx


def write_rasters(output_dir, prefix, epsg, grids, transform, state, settings):
    import rasterio

    outputs = []
    for name, values in grids.items():
        destination = output_dir / f"{prefix}_Phase11_Magnetic_{name}_v01.tif"
        array = np.flipud(np.asarray(values)).astype("float32")
        array[~np.isfinite(array)] = -9999.0
        with tempfile.TemporaryDirectory(dir=output_dir) as temporary:
            plain = Path(temporary) / "plain.tif"
            with rasterio.open(
                plain,
                "w",
                driver="GTiff",
                width=array.shape[1],
                height=array.shape[0],
                count=1,
                dtype="float32",
                crs=f"EPSG:{epsg}",
                transform=transform,
                nodata=-9999.0,
            ) as dataset:
                dataset.write(array, 1)
                units = _magnetic_grid_units(name)
                dataset.update_tags(
                    campaign_status=state.status.value,
                    processing_stage=state.stage.value,
                    target_scoring_allowed=str(state.status.value == "PRODUCTION").lower(),
                    grid_method="Harmonica EquivalentSources",
                    grid_spacing_m=str(settings.grid_spacing_m),
                    igrf_model="IGRF-14",
                    units=units,
                    prediction_surface="constant elevation",
                    prediction_height_m=str(state.metrics.get("prediction_height_m", "")),
                    vertical_derivative_direction=(
                        "upward-positive" if name == "first_vertical_derivative" else ""
                    ),
                    dem_vertical_offset_m=str(state.metrics.get("dem_vertical_offset_m", 0.0)),
                )
                if name == "reduced_to_pole" and state.metrics.get("rtp_field_basis"):
                    dataset.update_tags(
                        declination_reference="projected grid north",
                        rtp_field_basis=state.metrics["rtp_field_basis"],
                        induced_magnetization_supported=str(
                            state.metrics.get("rtp_assumption_supported", False)
                        ).lower(),
                    )
            destination.unlink(missing_ok=True)
            raster_writers.write_cog(
                plain,
                destination,
                compress="DEFLATE",
                predictor="3",
                overview_resampling="AVERAGE",
            )
        outputs.append(destination)
    return tuple(outputs)


def write_ground_rasters(output_dir, prefix, epsg, ground, settings):
    import rasterio

    outputs = []
    for name, values in ground.grids.items():
        destination = output_dir / f"{prefix}_Phase11_Ground_Magnetic_{name}_v01.tif"
        array = np.flipud(np.asarray(values)).astype("float32")
        array[~np.isfinite(array)] = -9999.0
        with tempfile.TemporaryDirectory(dir=output_dir) as temporary:
            plain = Path(temporary) / "plain.tif"
            with rasterio.open(
                plain,
                "w",
                driver="GTiff",
                width=array.shape[1],
                height=array.shape[0],
                count=1,
                dtype="float32",
                crs=f"EPSG:{epsg}",
                transform=ground.transform,
                nodata=-9999.0,
            ) as dataset:
                dataset.write(array, 1)
                units = _magnetic_grid_units(name)
                dataset.update_tags(
                    campaign_status="PROVISIONAL_NON_SCORING",
                    processing_stage=str(ground.metrics["stage"]),
                    base_coverage_fraction=str(ground.metrics["base_coverage_fraction"]),
                    target_scoring_allowed="false",
                    evidence_family="ground_gsm19w_campaign",
                    grid_method="Harmonica EquivalentSources",
                    grid_spacing_m=str(settings.grid_spacing_m),
                    igrf_model="IGRF-14",
                    units=units,
                    prediction_surface="constant elevation",
                    prediction_height_m=str(ground.metrics.get("grid_prediction_height_m", "")),
                    vertical_derivative_direction=(
                        "upward-positive" if name == "first_vertical_derivative" else ""
                    ),
                )
                if name == "reduced_to_pole" and ground.metrics.get("grid_rtp_field_basis"):
                    dataset.update_tags(
                        declination_reference="projected grid north",
                        rtp_field_basis=ground.metrics["grid_rtp_field_basis"],
                        induced_magnetization_supported=str(
                            ground.metrics.get("grid_rtp_assumption_supported", False)
                        ).lower(),
                    )
            destination.unlink(missing_ok=True)
            raster_writers.write_cog(
                plain,
                destination,
                compress="DEFLATE",
                predictor="3",
                overview_resampling="AVERAGE",
            )
        outputs.append(destination)
    return tuple(outputs)


def _magnetic_grid_units(name: str) -> str:
    if name in {"first_vertical_derivative", "horizontal_gradient", "analytic_signal"}:
        return "nT/m"
    if name == "tilt_derivative":
        return "degrees"
    return "nT"


def write_geopackage(
    output_dir,
    prefix,
    observations,
    lines,
    coverage,
    gaps,
    ties,
    crossovers,
    state,
    provenance,
    target_coverage,
    ground=None,
    anomalies=None,
    target_coverage_evidence=None,
):
    import pandas as pd

    path = output_dir / f"{prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    path.unlink(missing_ok=True)
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="You will likely lose important projection information.*",
            category=UserWarning,
        )
        vector_io.write_layer(
            _case_insensitive_unique(observations),
            path,
            "magnetic_observations_10hz",
        )
        vector_io.write_layer(lines, path, "flight_lines")
        vector_io.write_layer(coverage, path, "survey_coverage")
        if not gaps.empty:
            vector_io.write_layer(gaps, path, "coverage_gaps")
        if not ties.empty:
            vector_io.write_layer(ties, path, "tie_lines")
        if not crossovers.empty:
            vector_io.write_layer(crossovers, path, "crossovers")
        vector_io.write_attribute_table(pd.DataFrame(provenance), path, "source_provenance")
        vector_io.write_attribute_table(
            pd.DataFrame([{"check": key, "passed": value} for key, value in state.checks.items()]),
            path,
            "processing_checks",
        )
        vector_io.write_attribute_table(
            pd.DataFrame(
                [
                    {
                        "target_id": target_id,
                        **(target_coverage_evidence or {}).get(target_id, {}),
                        "interpreted_coverage": covered,
                    }
                    for target_id, covered in target_coverage.items()
                ],
                columns=["target_id", *TARGET_COVERAGE_FIELDS],
            ),
            path,
            "target_coverage",
        )
        if ground is not None:
            vector_io.write_layer(
                _case_insensitive_unique(ground.observations),
                path,
                "ground_magnetic_observations",
            )
            vector_io.write_layer(ground.lines, path, "ground_magnetic_lines")
            vector_io.write_layer(ground.coverage, path, "ground_magnetic_coverage")
            vector_io.write_attribute_table(
                pd.DataFrame(
                    [{"metric": key, "value": value} for key, value in ground.metrics.items()]
                ),
                path,
                "ground_processing_metrics",
            )
        if anomalies is not None and len(anomalies):
            vector_io.write_layer(anomalies, path, "magnetic_anomaly_picks")
    return path


def write_compact_100hz(output_dir, prefix, exports, lines, boundary, epsg):
    import io

    import geopandas as gpd
    import pandas as pd
    import pyarrow as pa
    import pyarrow.parquet as parquet

    from mining_pipeline.core.magnetics.qaqc import source_labels

    labels = source_labels([export.source for export in exports])
    sources = [
        (export, lines.loc[lines.source_stem.eq(labels[Path(export.source)])]) for export in exports
    ]
    sources = [(export, owned) for export, owned in sources if not owned.empty]
    if not sources:
        return None
    schemas = [parquet.read_schema(export.parquet_100hz) for export, _ in sources]
    raw_schema = pa.unify_schemas(schemas, promote_options="permissive")
    fields = [
        pa.field(
            field.name.strip(),
            pa.float64() if field.name.strip() in {"Latitude", "Longitude"} else field.type,
        )
        for field in raw_schema
        if field.name.strip() not in {"timestamp_utc", "source_file", "geometry"}
    ]
    schema = pa.schema(
        [
            *fields,
            pa.field("timestamp_utc", pa.timestamp("ns", tz="UTC")),
            pa.field("source_file", pa.string()),
            pa.field("geometry", pa.binary()),
        ]
    )
    boundary_union = boundary.to_crs(epsg=epsg).geometry.union_all()
    path = Path(output_dir) / f"{prefix}_Phase11_Magnetic_Observations_100Hz_v01.parquet"
    with tempfile.TemporaryDirectory(dir=output_dir) as temporary:
        staged = Path(temporary) / path.name
        writer = None
        try:
            for export, owned in sources:
                for batch in parquet.ParquetFile(export.parquet_100hz).iter_batches(
                    batch_size=20_000
                ):
                    frame = batch.to_pandas()
                    frame.columns = frame.columns.str.strip()
                    frame["timestamp_utc"] = pd.to_datetime(
                        frame["Date"].astype(str).str.strip()
                        + " "
                        + frame["Time"].astype(str).str.strip(),
                        format="%Y/%m/%d %H:%M:%S.%f",
                        utc=True,
                        errors="coerce",
                    )
                    mask = np.zeros(len(frame), dtype=bool)
                    for line in owned.itertuples():
                        mask |= frame.timestamp_utc.between(
                            pd.Timestamp(line.start_utc), pd.Timestamp(line.end_utc)
                        ).to_numpy()
                    if "MagValid" in frame:
                        mask &= pd.to_numeric(frame.MagValid, errors="coerce").eq(1).to_numpy()
                    part = frame.loc[mask].copy()
                    part["source_file"] = labels[Path(export.source)] + export.source.suffix
                    for column in ("Latitude", "Longitude"):
                        part[column] = pd.to_numeric(part[column], errors="coerce")
                    part = part.dropna(subset=["Latitude", "Longitude"])
                    if part.empty:
                        continue
                    result = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                        part, geometry=gpd.points_from_xy(part.Longitude, part.Latitude), crs=4326
                    ).to_crs(epsg=epsg)
                    result = result.loc[result.geometry.covered_by(boundary_union)]
                    if result.empty:
                        continue
                    buffer = io.BytesIO()
                    result.to_parquet(buffer, index=False, compression=None)
                    table = parquet.read_table(buffer)
                    if writer is None:
                        metadata = table.schema.metadata or {}
                        geo = json.loads(metadata[b"geo"])
                        # A batch extent must not be published as the extent of the entire file.
                        geo["columns"]["geometry"].pop("bbox", None)
                        schema = schema.with_metadata(
                            {**metadata, b"geo": json.dumps(geo).encode()}
                        )
                        writer = parquet.ParquetWriter(staged, schema, compression="zstd")
                    for field in schema:
                        if field.name not in table.column_names:
                            table = table.append_column(
                                field.name, pa.nulls(len(table), type=field.type)
                            )
                    writer.write_table(table.select(schema.names).cast(schema))
        finally:
            if writer is not None:
                writer.close()
        if writer is None:
            return None
        os.replace(staged, path)
    return path


def _case_insensitive_unique(frame):
    """Prefer normalized lower-case fields when OGR names collide."""

    selected: dict[str, object] = {}
    for column in frame.columns:
        key = str(column).casefold()
        current = selected.get(key)
        if current is None or (str(column) == key and str(current) != key):
            selected[key] = column
    dropped = [column for column in frame.columns if selected[str(column).casefold()] != column]
    return frame.drop(columns=dropped)


def write_workbook(output_dir, prefix, state, lines, crossovers, cv_rows, provenance, ground=None):
    import pandas as pd

    path = output_dir / f"{prefix}_Phase11_Magnetic_QAQC_v01.xlsx"
    summary = [
        {"metric": "campaign_status", "value": state.status.value},
        {"metric": "processing_stage", "value": state.stage.value},
        *({"metric": key, "value": value} for key, value in state.metrics.items()),
    ]
    tables = {
        "summary": pd.DataFrame(summary),
        "processing_checks": pd.DataFrame(
            [{"check": key, "passed": value} for key, value in state.checks.items()]
        ),
        "flight_lines": lines.drop(columns="geometry"),
        "crossovers": crossovers.drop(columns="geometry", errors="ignore").copy(),
        "line_out_validation": pd.DataFrame(cv_rows),
        "source_provenance": pd.DataFrame(provenance),
        "data_gaps": pd.DataFrame({"data_gap": state.gaps}),
    }
    for column in (name for name in tables["crossovers"] if name.endswith("_utc")):
        tables["crossovers"][column] = tables["crossovers"][column].astype(str)
    if ground is not None:
        tables.update(
            {
                "ground_summary": pd.DataFrame(
                    [{"metric": key, "value": value} for key, value in ground.metrics.items()]
                ),
                "ground_lines": ground.lines.drop(columns="geometry"),
                "ground_data_gaps": pd.DataFrame({"data_gap": ground.gaps}),
            }
        )
    with pd.ExcelWriter(path, engine="openpyxl") as workbook:
        for sheet_name, frame in tables.items():
            frame.to_excel(workbook, sheet_name=sheet_name, index=False)
        _style_qaqc_workbook(workbook, tables)
    return path


def _style_qaqc_workbook(workbook, tables):
    import pandas as pd
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo
    from pandas.api.types import is_float_dtype, is_integer_dtype

    header_fill = PatternFill("solid", fgColor="FF1F4E78")
    header_font = Font(bold=True, color="FFFFFFFF")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    header_border = Border(bottom=Side(style="thin", color="FF17365D"))
    passed_fill = PatternFill("solid", fgColor="FFC6EFCE")
    passed_font = Font(color="FF006100")
    open_fill = PatternFill("solid", fgColor="FFFFC7CE")
    open_font = Font(color="FF9C0006")
    preferred_widths = {
        "metric": 46,
        "value": 70,
        "check": 46,
        "passed": 12,
        "data_gap": 110,
        "source_file": 30,
        "source_path": 58,
        "source_stem": 24,
        "role": 32,
        "sha256": 66,
        "cache_metadata": 58,
        "processing_disposition": 38,
        "line_acceptance": 30,
        "start_utc": 24,
        "end_utc": 24,
        "line_id": 14,
        "block_id": 14,
    }
    for sheet_name, frame in tables.items():
        sheet = workbook.sheets[sheet_name]
        sheet.sheet_view.showGridLines = False
        sheet.freeze_panes = "A2"
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.orientation = "landscape"
        sheet.page_setup.fitToWidth = 1 if len(frame.columns) <= 8 else 2
        sheet.page_setup.fitToHeight = 0
        sheet.print_title_rows = "1:1"
        sheet.page_margins.left = 0.3
        sheet.page_margins.right = 0.3
        sheet.page_margins.top = 0.5
        sheet.page_margins.bottom = 0.5
        sheet.row_dimensions[1].height = 30
        for cell in sheet[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = header_alignment
            cell.border = header_border
        for column_index, column in enumerate(frame.columns):
            name = str(column)
            if name in preferred_widths:
                width = preferred_widths[name]
            else:
                values = (
                    frame[column].head(250).map(lambda value: "" if pd.isna(value) else str(value))
                )
                observed = max((len(value) for value in values.head(250)), default=0)
                width = min(max(len(name) + 2, observed + 2, 12), 24)
            excel_column = get_column_letter(column_index + 1)
            sheet.column_dimensions[excel_column].width = width
            wrap_text = name in {
                "data_gap",
                "value",
                "source_file",
                "source_path",
                "cache_metadata",
                "processing_disposition",
                "line_acceptance",
            }
            for cell in sheet[excel_column][1:]:
                cell.alignment = Alignment(vertical="top", wrap_text=wrap_text)
                if is_integer_dtype(frame[column].dtype):
                    cell.number_format = "#,##0"
                elif is_float_dtype(frame[column].dtype):
                    cell.number_format = "#,##0.000"
        if len(frame) and len(frame.columns):
            table_name = "".join(part.title() for part in sheet_name.split("_")) + "Table"
            table = Table(
                displayName=table_name,
                ref=f"A1:{get_column_letter(len(frame.columns))}{len(frame) + 1}",
            )
            table.tableStyleInfo = TableStyleInfo(
                name="TableStyleMedium2",
                showFirstColumn=False,
                showLastColumn=False,
                showRowStripes=True,
                showColumnStripes=False,
            )
            sheet.add_table(table)
        if sheet_name in {"data_gaps", "ground_data_gaps"}:
            for row_index in range(1, len(frame) + 1):
                sheet.row_dimensions[row_index + 1].height = 32
        if sheet_name == "source_provenance":
            for row_index in range(1, len(frame) + 1):
                sheet.row_dimensions[row_index + 1].height = 45
        if sheet_name == "processing_checks" and len(frame):
            sheet.conditional_formatting.add(
                f"B2:B{len(frame) + 1}",
                CellIsRule(operator="equal", formula=["TRUE"], fill=passed_fill, font=passed_font),
            )
            sheet.conditional_formatting.add(
                f"B2:B{len(frame) + 1}",
                CellIsRule(operator="equal", formula=["FALSE"], fill=open_fill, font=open_font),
            )


def write_report(output_dir, project_name, prefix, run_id, state, ground=None):
    metrics = _report_metrics(
        state.metrics,
        (
            "resolved_input_files",
            "airborne_source_files",
            "airborne_sources_with_production_lines",
            "airborne_sources_without_production_lines",
            "production_lines",
            "acquisition_paths",
            "survey_selection",
            "observations_total",
            "point_survey_retained_observations",
            "survey_axes_deg",
            "outside_licence_removed",
            "below_minimum_terrain_clearance_removed",
            "terrain_clearance_basis",
            "merged_inferred_beyond_m",
            "merged_support_distance_basis",
            "median_agl_m",
            "base_coverage_fraction",
            "base_corrected_observations",
            "base_uncorrected_observations",
            "levelled",
            "lolo_rmse_nt",
            "prediction_height_m",
            "grid_spacing_m",
            "inversion_mode",
            "regional_observations",
            "regional_active_cells",
            "regional_base_cell_m",
            "regional_scalar_rmse_nt",
            "regional_mvi_rmse_nt",
            "provisional_inversion_uncertainty_floor_nt",
        ),
    )
    checks = tuple((key, "PASS" if value else "OPEN") for key, value in state.checks.items())
    sections = [
        report_docx.Section(
            "Airborne processing result",
            (report_docx.Table(header=("Metric", "Value"), rows=metrics),),
        ),
        report_docx.Section(
            "Gates",
            (report_docx.Table(header=("Check", "Result"), rows=checks),),
        ),
        report_docx.Section(
            "Open data gaps",
            (
                report_docx.Bullets(tuple(state.gaps))
                if state.gaps
                else report_docx.Paragraph("No processing data gaps remain."),
            ),
        ),
    ]
    if ground is not None:
        ground_metrics = _report_metrics(
            ground.metrics,
            (
                "source_records",
                "signal_quality_99_records",
                "satellite_quality_records",
                "spike_free_records",
                "retained_line_observations",
                "reconstructed_lines",
                "outside_licence_removed",
                "coverage_area_ha",
                "instrument_correction_offset_nt",
                "instrument_correction_residual_rmse_nt",
                "base_coverage_fraction",
                "base_noise_nt",
                "grid_lolo_rmse_nt",
                "grid_prediction_height_m",
                "grid_grid_spacing_m",
            ),
        )
        sections.append(
            report_docx.Section(
                "Ground GSM-19W campaign",
                (
                    report_docx.Table(header=("Metric", "Value"), rows=ground_metrics),
                    report_docx.Bullets(tuple(ground.gaps)),
                ),
            )
        )
    sections.append(
        report_docx.Section(
            "Interpretation boundary",
            (
                report_docx.Paragraph(
                    "Magnetic products map magnetization contrasts, not grade or commodity. "
                    "Depth and susceptibility models are non-unique and require geological, "
                    "geochemical and petrophysical constraints."
                ),
            ),
        )
    )
    report = report_docx.Report(
        title="Phase 11 Magnetic Campaign",
        subtitle=(
            f"Project: {project_name}",
            f"Run: {run_id}",
            f"Status: {state.status.value} / stage {state.stage.value}",
        ),
        sections=tuple(sections),
    )
    return report_docx.write_report(
        report,
        output_dir / f"{prefix}_Phase11_Magnetic_Processing_Report_v01.docx",
    )


def _report_metrics(metrics, keys):
    return tuple((str(key), _report_metric_value(metrics[key])) for key in keys if key in metrics)


def _report_metric_value(value):
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        if not np.isfinite(value):
            return "N/A"
        return f"{value:,.3f}".rstrip("0").rstrip(".")
    return str(value)


def write_map(
    output_dir,
    project_name,
    prefix,
    run_id,
    boundary,
    lines,
    coverage,
    ties,
    epsg,
    status,
    ground=None,
):
    layers = [
        pdf_map.MapLayer(
            "Licence boundary",
            tuple(boundary.geometry),
            stroke=(0.75, 0.05, 0.05),
            dashed=True,
        ),
        pdf_map.MapLayer(
            "Magnetic coverage",
            tuple(coverage.geometry),
            stroke=(0.0, 0.25, 0.85),
            line_width=1.4,
        ),
        pdf_map.MapLayer("Production lines", tuple(lines.geometry), stroke=(0.05, 0.15, 0.45)),
    ]
    if not ties.empty:
        layers.append(
            pdf_map.MapLayer(
                "Tie lines", tuple(ties.geometry), stroke=(0.55, 0.15, 0.65), dashed=True
            )
        )
    if ground is not None:
        layers.extend(
            (
                pdf_map.MapLayer(
                    "Ground magnetic coverage",
                    tuple(ground.coverage.geometry),
                    stroke=(0.05, 0.50, 0.20),
                    line_width=1.2,
                ),
                pdf_map.MapLayer(
                    "Ground magnetic lines",
                    tuple(ground.lines.geometry),
                    stroke=(0.05, 0.35, 0.15),
                ),
            )
        )
    return pdf_map.write_map_pdf(
        output_dir / f"{prefix}_Phase11_Magnetic_Coverage_v01.pdf",
        title="Phase 11 Magnetic Campaign",
        subtitle=project_name,
        crs_label=f"EPSG:{epsg}",
        run_id=run_id,
        layers=tuple(layers),
        notes=(f"Campaign status: {status.value}.",),
        footer="Interpret with geology, geochemistry and follow-up electrical methods.",
        clip_boundary=tuple(boundary.geometry),
    )


def write_qgis(
    output_dir,
    project_name,
    prefix,
    epsg,
    gpkg,
    rasters,
    inversion_outputs,
    status,
    settings=None,
    dem_path=None,
    dem_vertical_offset_m: float = 0.0,
    context=None,
):
    """Write the layered QGIS project for a campaign folder.

    With ``dem_path`` the project carries a 3D view whose terrain is that DEM lifted by
    ``dem_vertical_offset_m`` (the campaign's datum alignment), so the draped 2D grids sit on real
    ground and the inversion bodies and voxels appear directly beneath them at true scale.
    ``context`` is the registered imagery and geology the atlas already draws, added as layers
    beneath the magnetics so the anomalies can be read against satellite, alteration and mapping.
    """

    import rasterio

    from mining_pipeline.core.magnetics import bodies as iso_bodies
    from mining_pipeline.core.output_profile import OutputProfile

    profile = OutputProfile(getattr(settings, "output_profile", OutputProfile.ESSENTIALS))
    technical = profile == OutputProfile.TECHNICAL
    path = output_dir / f"{prefix}_Phase11_Magnetic_Interpretation.qgz"
    detailed_layers = (
        magnetic_maps.write_maps(output_dir, prefix, gpkg, rasters)
        if technical
        else magnetic_maps.write_essential_maps(output_dir, prefix, gpkg, rasters)
    )
    if not technical:
        rasters = tuple(
            item
            for item in rasters
            if any(
                item.name.endswith(f"_{kind}_v01.tif")
                for kind in ("residual_tmi", "reduced_to_pole", "tilt_derivative")
            )
        )
        inversion_outputs = tuple(item for item in inversion_outputs if _is_bodies_package(item))
    inversion_packages = tuple(
        (item, _inversion_package_group(item))
        for item in inversion_outputs
        if item.suffix == ".gpkg"
    )
    # Smooth bodies supersede the voxel cubes as the default 3D reading; the voxels stay in the
    # project, unticked, for anyone who wants the raw model.
    has_bodies = any(_is_bodies_package(package) for package, _group in inversion_packages)
    minimum_sensitivity = float(getattr(settings, "voxel_min_sensitivity_percentile", 25.0))
    layers, extent = qgis_project.layers_from_geopackages(
        path, ((gpkg, "Magnetic campaign"), *inversion_packages)
    )
    package_by_stem = {package.stem: package for package, _group in inversion_packages}
    styled_layers = []
    gap_layers = []
    for layer in layers:
        if (
            not technical
            and layer.group == "Magnetic campaign"
            and layer.source.partition("|layername=")[2]
            not in {
                "licence_boundary",
                "flight_lines",
                "ground_magnetic_lines",
                "coverage_gaps",
            }
        ):
            continue
        if layer.source.endswith("|layername=coverage_gaps"):
            gap_layers.extend(_coverage_gap_qgis_layers(layer, gpkg))
            if technical:
                styled_layers.append(replace(layer, visible=False, read_only=True))
            continue
        if layer.name == "Magnetic Observations 10Hz":
            styled_layers.extend(
                _base_correction_qgis_layers(replace(layer, name="Magnetic observations"))
            )
            continue
        package_stem = Path(layer.source.partition("|")[0]).stem
        package = package_by_stem.get(package_stem)
        if layer.group == BODIES_GROUP:
            # Only the surface layer becomes one 3D layer per body; the companion parts table has
            # no geometry and the footprints are an ordinary 2D polygon layer.
            is_surface_layer = layer.source.endswith(f"|layername={iso_bodies.BODIES_LAYER}")
            if package is not None and _is_bodies_package(package) and is_surface_layer:
                styled_layers.extend(_body_qgis_layers(layer, package, output_profile=profile))
            elif technical:
                styled_layers.append(replace(layer, read_only=True))
            continue
        if layer.group != "3D inversion voxels" or layer.geometry != "Point":
            styled_layers.append(layer)
            continue
        package_set = ((package, "3D inversion voxels"),) if package is not None else ()
        displays = []
        for model_kind, label in (
            ("mvi", "MVI amplitude"),
            ("scalar", "Scalar susceptibility"),
        ):
            subset, style = _voxel_qgis_display(
                package_set,
                min_sensitivity_percentile=minimum_sensitivity,
                model_kind=model_kind,
            )
            if subset:
                displays.append((label, subset, style))
        for index, (label, subset, style) in enumerate(displays):
            scope = package_stem.removesuffix("_Inversion_Voxels_v01")
            styled_layers.append(
                replace(
                    layer,
                    name=(
                        f"{scope}: {label} voxels P95 / sensitivity P{minimum_sensitivity:g} (3D)"
                    ),
                    visible=index == 0 and not has_bodies,
                    subset_string=subset,
                    point_3d_style=style,
                    read_only=True,
                )
            )
    layers = styled_layers
    layers.extend(_followup_qgis_layers(path, output_dir, prefix))
    layers.extend(_ip_qgis_layers(path, output_dir, prefix, output_profile=profile))
    layers.extend(_delivered_qgis_layers(path, output_dir, prefix))
    layers.extend(_historical_qgis_layers(path, output_dir, prefix))
    layers.extend(_geomodel_qgis_layers(path, output_dir, prefix))
    if technical:
        layers.extend(_euler_qgis_layers(path, output_dir, prefix))
        layers.extend(_sections_qgis_layers(path, output_dir, prefix))
        layers.extend(_ip_inversion_qgis_layers(path, output_dir, prefix))
        layers.extend(_ip_3d_qgis_layers(path, output_dir, prefix))
    inversion_rasters = tuple(item for item in inversion_outputs if item.suffix == ".tif")
    for raster in reversed((*rasters, *inversion_rasters)):
        with rasterio.open(raster) as dataset:
            values = dataset.read(1, masked=True).compressed()
        lower, upper = np.percentile(values, (2, 98)) if values.size else (0.0, 1.0)
        if upper <= lower:
            upper = lower + 1.0
        if "reduced_to_pole" in raster.name.casefold():
            upper = max(abs(float(lower)), abs(float(upper)))
            lower = -upper
        layers.insert(
            0,
            qgis_project.QgzLayer(
                raster.stem.replace("_", " "),
                os.path.relpath(raster, path.parent).replace("\\", "/"),
                "Raster",
                provider="gdal",
                raster_style=qgis_project.pseudocolor_style(
                    float(lower),
                    float(upper),
                    ramp=(
                        "spectral"
                        if raster in inversion_rasters or "gradient" in raster.name.casefold()
                        else "diverging"
                    ),
                ),
                group=(
                    "3D inversion depth slices"
                    if raster in inversion_rasters
                    else f"{status.value.replace('_', ' ').title()} magnetic products"
                ),
                visible=(not technical or not detailed_layers)
                and _field_layer_visible(raster, rasters),
                read_only=True,
            ),
        )
    if not technical:
        overlays = [layer for layer in layers if layer.provider != "gdal"]
        fields = [layer for layer in layers if layer.provider == "gdal"]
        layers = [*gap_layers, *overlays, *detailed_layers, *fields]
    else:
        layers = [*gap_layers, *detailed_layers, *layers]
    layers.extend(_context_qgis_layers(context, path, output_profile=profile))
    if dem_path is None:
        # Ground-only campaigns resolve no processing DEM, but the register still names an
        # elevation model; it is the same surface the atlas hillshades.
        dem_path = getattr(context, "dem", None)
    terrain_layer_name = None
    if dem_path is not None and Path(dem_path).is_file():
        terrain_layer_name = "Terrain DEM"
        with rasterio.open(dem_path) as dataset:
            preview = dataset.read(
                1,
                masked=True,
                out_shape=(min(dataset.height, 512), min(dataset.width, 512)),
            ).compressed()
        lower, upper = np.percentile(preview, (2, 98)) if preview.size else (0.0, 1.0)
        if upper <= lower:
            upper = lower + 1.0
        try:
            dem_source = os.path.relpath(dem_path, path.parent).replace("\\", "/")
        except ValueError:  # another drive: QGIS needs the absolute path
            dem_source = str(Path(dem_path)).replace("\\", "/")
        layers.append(
            qgis_project.QgzLayer(
                terrain_layer_name,
                dem_source,
                "Raster",
                provider="gdal",
                raster_style=qgis_project.gray_style(float(lower), float(upper)),
                group="Terrain",
                visible=False,
                read_only=True,
            )
        )
    return qgis_project.write_layered_qgz(
        path,
        epsg=epsg,
        title=f"{project_name} Phase 11 Magnetic Interpretation",
        layers=layers,
        initial_extent=extent,
        terrain_layer_name=terrain_layer_name,
        terrain_exaggeration=1.0,
        terrain_view_name="Magnetic bodies 3D" if has_bodies else "Magnetic terrain 3D",
        terrain_offset_m=float(dem_vertical_offset_m or 0.0),
    )


BODIES_GROUP = "3D inversion bodies"

_RASTER_ORDER = (
    "residual_tmi",
    "first_vertical_derivative",
    "horizontal_gradient",
    "analytic_signal",
    "tilt_derivative",
    "upward_25m",
    "upward_50m",
    "upward_100m",
)


def _is_bodies_package(package: Path) -> bool:
    return package.name.endswith("_Inversion_Bodies_v01.gpkg")


def _inversion_package_group(package: Path) -> str:
    if _is_bodies_package(package) or package.name.endswith("_Inversion_Body_Footprints_v01.gpkg"):
        return BODIES_GROUP
    return "3D inversion voxels"


FOLLOWUP_GROUP = "Proposed follow-up (magnetics only)"
IP_GROUP = "Acquired IP"
DELIVERED_GROUP = "Delivered interpretation"
EULER_GROUP = "Euler depth solutions (independent of the inversion)"
SECTIONS_GROUP = "Model sections"
HISTORICAL_COLOUR = "120,10,90,255"
IP_INVERSION_GROUP = "IP inversion (SimPEG 2.5-D, pipeline)"
GEOMODEL_GROUP = "Geological model (GemPy, pipeline)"


def _hex_colour(colour) -> str:
    return "#" + "".join(f"{int(round(float(v) * 255)):02x}" for v in colour)


def _geomodel_qgis_layers(project_path: Path, output_dir, prefix: str):
    """The implicit geological model: bedrock raster, unit surfaces in 3-D, its inputs and the drill check."""

    from mining_pipeline.core.geology import geological_model

    model = geological_model.load_geological_model(Path(output_dir), prefix)
    if model is None or model.geopackage is None:
        return ()
    entries, _extent = qgis_project.layers_from_geopackages(
        project_path, ((model.geopackage, GEOMODEL_GROUP),)
    )
    styled = []
    for entry in entries:
        layer_name = entry.source.rpartition("layername=")[2]
        if layer_name == geological_model.SURFACE_LAYER:
            # The cover is a thickness layer (bedrock raster band 2), not a modelled surface.
            for unit in (u for u in model.units if u.kind != "cover"):
                rgb = ",".join(str(int(round(v * 255))) for v in unit.colour)
                styled.append(
                    replace(
                        entry,
                        name=f"Unit {unit.code} {unit.kind} surface (3D, GemPy)",
                        subset_string=f"\"unit_key\" = '{unit.key}'",
                        symbol=qgis_project.polygon_outline(f"{rgb},255", 0.3),
                        polygon_3d_style=qgis_project.Polygon3DStyle(
                            diffuse_color=f"{rgb},255", ambient_color=f"{rgb},255", opacity=0.55
                        ),
                        visible=unit.kind == "intrusive",
                        read_only=True,
                    )
                )
        elif layer_name == geological_model.CONTACT_LAYER:
            styled.append(
                replace(
                    entry,
                    name="Model contact point (mapped boundary / logged cover base)",
                    symbol=qgis_project.point_symbol("60,60,60,200", 0.9),
                    map_tip='[% "unit" %]: [% "basis" %]',
                    visible=False,
                    read_only=True,
                )
            )
        elif layer_name == geological_model.ORIENTATION_LAYER:
            styled.append(
                replace(
                    entry,
                    name="Model orientation (derived)",
                    symbol=qgis_project.point_symbol("20,20,120,220", 1.4),
                    map_tip='[% "unit" %]: dip [% round("dip_deg") %] toward [% round("dip_azimuth_deg") %]; [% "basis" %]',
                    visible=False,
                    read_only=True,
                )
            )
        elif layer_name == geological_model.UNIT_TABLE:
            styled.append(replace(entry, name="Model units (table)", read_only=True))
        elif layer_name == geological_model.DRILL_CHECK_TABLE:
            styled.append(
                replace(
                    entry,
                    name="Model vs historical log (agreement)",
                    symbol=qgis_project.point_symbol("200,120,20,255", 2.4),
                    map_tip=(
                        '[% "label" %]: logged [% "logged_bedrock" %] under [% round("logged_cover_m") %] m cover; '
                        'model [% "modelled_unit" %] ([% "modelled_kind" %]) under [% round("modelled_cover_m") %] m: [% "agreement" %]'
                    ),
                    read_only=True,
                )
            )
        else:
            styled.append(replace(entry, read_only=True))
    if model.bedrock is not None and model.bedrock.is_file():
        styled.append(
            qgis_project.QgzLayer(
                "Modelled bedrock unit under cover (band 1 = unit index, band 2 = cover m)",
                os.path.relpath(model.bedrock, project_path.parent).replace("\\", "/"),
                "Raster",
                provider="gdal",
                # One stop per unit at its index, in the unit's own (ICS chart) colour; the
                # raster holds integers, so the interpolated shader never blends two units.
                raster_style=qgis_project.RasterStyle(
                    kind="pseudocolor",
                    minimum=0.0,
                    maximum=float(max(len(model.units) - 1, 1)),
                    ramp=tuple(
                        (index / max(len(model.units) - 1, 1), _hex_colour(unit.colour))
                        for index, unit in enumerate(model.units)
                    ),
                    opacity=0.6,
                ),
                group=GEOMODEL_GROUP,
                visible=False,
                read_only=True,
            )
        )
    return tuple(styled)


def _line_ids(package: Path, layer_name: str) -> tuple[str, ...]:
    """The distinct ``line_id`` values of a GeoPackage layer, or none when it has no such field."""

    import fiona

    with fiona.open(package, layer=layer_name) as source:
        if "line_id" not in (source.schema.get("properties") or {}):
            return ()
        return tuple(sorted({str(feature["properties"]["line_id"]) for feature in source}))


def _per_line(layer, line_ids: tuple[str, ...], name: str, **overrides):
    """One copy of ``layer`` per IP line, named and filtered by it.

    A single layer for three lines says which is which only in a map tip; the layer panel is
    where a reader looks, so each line gets its own entry (``ZN-L5 - ...``) with a subset
    filter, and the lines sort together.
    """

    if not line_ids:
        return [replace(layer, name=name, **overrides)]
    return [
        replace(
            layer,
            name=f"{line_id} - {name}",
            subset_string=f"\"line_id\" = '{line_id}'",
            **overrides,
        )
        for line_id in line_ids
    ]


def _line_major(per_kind: list[list]) -> list:
    """Interleave per-kind lists so one line's layers sit together: L1 line, zones, cells; L5 ..."""

    ordered: list = []
    for index in range(max((len(kind) for kind in per_kind), default=0)):
        for kind in per_kind:
            if index < len(kind):
                ordered.append(kind[index])
    return ordered


def _ip_inversion_qgis_layers(project_path: Path, output_dir, prefix: str):
    """The pipeline's own IP inversion: line with its fit, chargeable zones, model cells."""

    from mining_pipeline.core.ip.storage import read_collection

    with read_collection(Path(output_dir), prefix, "2D") as scope:
        return _ip_inversion_qgis_layers_in_collection(project_path, scope, prefix)


def _ip_inversion_qgis_layers_in_collection(project_path, scope, prefix):
    from mining_pipeline.core import ip_inversion

    package = scope / f"{prefix}{ip_inversion.IP_INVERSION_SUFFIX}_v01.gpkg"
    if not package.is_file():
        return ()
    layers, _extent = qgis_project.layers_from_geopackages(
        project_path, ((package, IP_INVERSION_GROUP),)
    )
    lines: list = []
    zones: list = []
    cells: list = []
    others: list = []
    for layer in layers:
        layer_name = layer.source.rpartition("layername=")[2]
        if layer_name == ip_inversion.LINE_LAYER:
            lines = _per_line(
                layer,
                _line_ids(package, layer_name),
                "inverted IP line (fit)",
                symbol=qgis_project.line_symbol("60,20,140,255", 1.0),
                map_tip=(
                    '[% "line_id" %] ([% "array" %], [% "readings" %] readings): resistivity nRMS '
                    '[% round("dc_normalised_rms", 2) %], chargeability nRMS [% round("ip_normalised_rms", 2) %]; '
                    '[% "chargeable_zones" %] chargeable zone(s) above [% round("chargeable_threshold_mv_v", 1) %] mV/V'
                ),
                read_only=True,
            )
        elif layer_name == ip_inversion.ZONE_LAYER:
            zones = _per_line(
                layer,
                _line_ids(package, layer_name),
                "chargeable zone (inverted; inspect DOI support)",
                symbol=qgis_project.polygon_fill("250,200,40,110", "200,140,0,255", 0.5),
                map_tip=(
                    '[% "zone_id" %]: [% round("depth_from_m") %]-[% round("depth_to_m") %] m below ground, '
                    'up to [% round("chargeability_max_mv_v", 1) %] mV/V, resistivity ~[% round("resistivity_median_ohm_m") %] ohm-m; DOI support [% "doi_support" %]'
                ),
                read_only=True,
            )
        elif layer_name == ip_inversion.CELL_LAYER:
            cells = _per_line(
                layer,
                _line_ids(package, layer_name),
                "IP model cell (resistivity, chargeability, DOI)",
                symbol=qgis_project.point_symbol("60,20,140,160", 1.0),
                map_tip=(
                    '[% "line_id" %] chainage [% round("along_m") %] m, depth [% round("depth_m") %] m: '
                    '[% round("resistivity_ohm_m") %] ohm-m, [% round("chargeability_mv_v", 1) %] mV/V, DOI [% round("doi_index", 2) %]'
                ),
                visible=False,
                read_only=True,
            )
        else:
            others.append(replace(layer, read_only=True))
    return (*_line_major([lines, zones, cells]), *others)


IP_3D_GROUP = "IP inversion 3-D (SimPEG joint octree, pipeline)"


def _ip_3d_qgis_layers(project_path: Path, output_dir, prefix: str):
    """The joint 3-D DC/IP inversion: the lines it used with their fit, and the core model cells.

    Its body surfaces and depth slices arrive through the inversion tree like the magnetic
    ones; this adds only what lives in the campaign folder itself.
    """

    from mining_pipeline.core.ip.storage import MANIFEST, read_collection

    with read_collection(Path(output_dir), prefix, "3D") as scope:
        base = scope if (scope / MANIFEST).is_file() else Path(output_dir)
        return _ip_3d_qgis_layers_in_collection(project_path, base, prefix)


def _ip_3d_qgis_layers_in_collection(project_path, base, prefix):
    from mining_pipeline.core import ip_inversion_3d

    package = base / f"{prefix}{ip_inversion_3d.IP3D_SUFFIX}_v01.gpkg"
    if not package.is_file():
        return ()
    layers, _extent = qgis_project.layers_from_geopackages(project_path, ((package, IP_3D_GROUP),))
    styled = []
    for layer in layers:
        layer_name = layer.source.rpartition("layername=")[2]
        if layer_name == ip_inversion_3d.LINE_LAYER:
            styled.extend(
                _per_line(
                    layer,
                    _line_ids(package, layer_name),
                    "IP line in the 3-D inversion (fit)",
                    symbol=qgis_project.line_symbol("100,40,170,255", 1.4),
                    map_tip=(
                        '[% "line_id" %] ([% "readings" %] readings): resistivity nRMS '
                        '[% round("dc_normalised_rms", 2) %], chargeability nRMS '
                        '[% round("ip_normalised_rms", 2) %]; stations sit '
                        '[% round("station_vs_dem_elevation_median_m", 1) %] m from the DEM'
                    ),
                    read_only=True,
                )
            )
        elif layer_name == ip_inversion_3d.CELL_LAYER:
            styled.append(
                replace(
                    layer,
                    name="3-D IP model cell (resistivity, chargeability, DOI)",
                    symbol=qgis_project.point_symbol("100,40,170,140", 1.0),
                    map_tip=(
                        'depth [% round("depth_m") %] m: [% round("resistivity_ohm_m") %] ohm-m, '
                        '[% round("chargeability_mv_v", 1) %] mV/V, DOI [% round("doi_index", 2) %]'
                    ),
                    visible=False,
                    read_only=True,
                )
            )
        else:
            styled.append(replace(layer, read_only=True))
    return tuple(styled)


def _historical_qgis_layers(project_path: Path, output_dir, prefix: str):
    """Historical collars, traces, trenches, pits, the drill profile and the report maps.

    One group named after the report, so a reader toggles the whole of the previous
    exploration at once; the maps open unticked because they cover the field images.
    """

    from mining_pipeline.core.drilling import historical_workings

    support = historical_workings.load_historical_workings(Path(output_dir), prefix)
    if support is None or support.geopackage is None:
        return ()
    group = support.title
    entries, _extent = qgis_project.layers_from_geopackages(
        project_path, ((support.geopackage, group),)
    )
    styled = []
    for entry in entries:
        layer_name = entry.source.rpartition("layername=")[2]
        if layer_name == historical_workings.COLLAR_LAYER:
            styled.append(
                replace(
                    entry,
                    name="Historical drill hole (collar)",
                    symbol=qgis_project.point_symbol(HISTORICAL_COLOUR, 2.6),
                    map_tip=(
                        '[% "label" %] ([% "hole_id" %]): [% "depth_m" %] m, '
                        '[% "year" %]; [% "profile" %] [% "picket" %]; '
                        '[% "lithology_intervals" %] intervals, [% "samples" %] samples; '
                        'peak [% "grade_summary" %]; position: [% "position_basis" %]'
                    ),
                    read_only=True,
                )
            )
        elif layer_name == historical_workings.TRACE_LAYER:
            styled.append(
                replace(
                    entry,
                    name="Historical drill hole (trace, vertical)",
                    symbol=qgis_project.line_symbol(HISTORICAL_COLOUR, 0.9),
                    map_tip='[% "label" %]: [% "depth_m" %] m',
                    read_only=True,
                )
            )
        elif layer_name == historical_workings.TRENCH_LAYER:
            styled.append(
                replace(
                    entry,
                    name="Historical trench",
                    symbol=qgis_project.polygon_outline("190,115,25,255", 0.7),
                    map_tip='trench [% "trench_id" %], [% "length_m" %] m',
                    read_only=True,
                )
            )
        elif layer_name == historical_workings.PIT_LAYER:
            styled.append(
                replace(
                    entry,
                    name="Historical pit",
                    symbol=qgis_project.point_symbol("230,190,50,255", 1.6),
                    map_tip='pit [% "pit_id" %]',
                    read_only=True,
                )
            )
        elif layer_name == historical_workings.SECTION_LAYER:
            styled.append(
                replace(
                    entry,
                    name="Historical drill profile",
                    symbol=qgis_project.line_symbol("90,90,90,255", 0.5, dash=True),
                    read_only=True,
                )
            )
        else:
            styled.append(replace(entry, read_only=True))
    for title, raster in support.maps:
        styled.append(
            qgis_project.QgzLayer(
                title,
                os.path.relpath(raster, project_path.parent).replace("\\", "/"),
                "Raster",
                provider="gdal",
                raster_style=qgis_project.rgb_style(),
                group=group,
                visible=False,
                read_only=True,
            )
        )
    return tuple(styled)


EULER_COLOURS = {1: "30,90,200,230", 2: "30,150,60,230", 3: "200,40,40,230"}


def _euler_qgis_layers(project_path: Path, output_dir, prefix: str):
    """The Euler solution cloud, one layer per structural index, coloured by index.

    Only the sphere/dipole solutions open ticked: they answer the question a reader asks of a
    compact body; the dyke and pipe clouds are there to switch on when the geology says so.
    """

    from mining_pipeline.core.magnetics import euler

    package = Path(output_dir) / f"{prefix}{euler.EULER_SUFFIX}.gpkg"
    if not package.is_file():
        return ()
    layers, _extent = qgis_project.layers_from_geopackages(project_path, ((package, EULER_GROUP),))
    styled = []
    for layer in layers:
        if not layer.source.endswith(f"|layername={euler.SOLUTIONS_LAYER}"):
            styled.append(replace(layer, read_only=True))
            continue
        for index in (3, 2, 1):
            meaning = euler.STRUCTURAL_INDEX_MEANING.get(float(index), "")
            styled.append(
                replace(
                    layer,
                    name=f"Euler N={index} ({meaning})",
                    symbol=qgis_project.point_symbol(EULER_COLOURS[index], 1.3),
                    subset_string=f'"structural_index" = {index}',
                    map_tip=(
                        'N=[% "structural_index" %]: [% round("depth_below_ground_m") %] m below '
                        'ground (+/- [% round("depth_error_m") %] m), window [% "window_m" %] m'
                    ),
                    visible=index == 3,
                    read_only=True,
                )
            )
    return tuple(styled)


def _sections_qgis_layers(project_path: Path, output_dir, prefix: str):
    """The section lines the atlas cut through the models, so a reader can place each sheet."""

    from mining_pipeline.core.magnetics import sections

    package = Path(output_dir) / f"{prefix}{sections.SECTIONS_SUFFIX}.gpkg"
    if not package.is_file():
        return ()
    layers, _extent = qgis_project.layers_from_geopackages(
        project_path, ((package, SECTIONS_GROUP),)
    )
    return tuple(
        replace(
            layer,
            name="Model section line",
            symbol=qgis_project.line_symbol("20,20,20,255", 0.7),
            map_tip='[% "section_id" %]: [% "basis" %] ([% round("length_m") %] m, azimuth [% round("azimuth_deg") %])',
            read_only=True,
        )
        for layer in layers
    )


def _delivered_qgis_layers(project_path: Path, output_dir, prefix: str):
    """Delivered interpretation outlines, one project layer per class so each can be toggled.

    Colours follow the scene: the contour convention (solid positive, dashed negative, dash-dot
    zero) where the layer carries line-style codes, a palette otherwise.
    """

    from mining_pipeline.core.interpretation import delivered_vectors

    support = delivered_vectors.load_delivered_vectors(Path(output_dir), prefix)
    if support is None or support.geopackage is None:
        return ()
    entries, _extent = qgis_project.layers_from_geopackages(
        project_path, ((support.geopackage, DELIVERED_GROUP),)
    )
    by_name = {layer.name: layer for layer in support.layers}
    styled = []
    for entry in entries:
        layer_name = entry.source.rpartition("layername=")[2]
        layer = by_name.get(layer_name)
        if layer is None:
            styled.append(replace(entry, read_only=True))
            continue
        colours = delivered_vectors.class_colours(layer, len(styled))
        columns = [c for c in layer.frame.columns if c != "geometry"][:3]
        tip = " | ".join(f'[% "{column}" %]' for column in columns)
        for key, colour in colours.items():
            rgba = ",".join(str(int(round(v * 255))) for v in colour) + ",255"
            dashed = key.casefold() == "dashed"
            if entry.geometry == "Point":
                symbol = qgis_project.point_symbol(rgba, 1.8)
            elif entry.geometry == "LineString":
                symbol = qgis_project.line_symbol(rgba, 0.6, dash=dashed)
            else:
                symbol = qgis_project.polygon_outline(rgba, 0.6, dash=dashed)
            label = delivered_vectors.class_label(key, layer.class_column)
            styled.append(
                replace(
                    entry,
                    name=(
                        f"{layer.source_layer}: {label}"
                        if layer.class_column
                        else layer.source_layer
                    ),
                    symbol=symbol,
                    subset_string=(
                        f"\"{layer.class_column}\" = '{key}'"
                        if layer.class_column and key != "all"
                        else None
                    ),
                    map_tip=tip or None,
                    read_only=True,
                )
            )
    return tuple(styled)


def _ip_qgis_layers(project_path: Path, output_dir, prefix: str, *, output_profile="technical"):
    """Acquired IP lines, stations and the delivered model blocks, when the folder holds them."""

    from mining_pipeline.core import ip_survey

    package = Path(output_dir) / f"{prefix}{ip_survey.IP_SUPPORT_SUFFIX}.gpkg"
    if not package.is_file():
        return ()
    layers, _extent = qgis_project.layers_from_geopackages(project_path, ((package, IP_GROUP),))
    from mining_pipeline.core.output_profile import OutputProfile

    if OutputProfile(output_profile) == OutputProfile.ESSENTIALS:
        return tuple(
            replace(
                layer,
                name="Acquired IP lines",
                read_only=True,
                symbol=qgis_project.line_symbol("115,25,140,255", 0.5, dash=True),
            )
            for layer in layers
            if layer.source.rpartition("layername=")[2] == ip_survey.LINE_LAYER
        )
    lines: list = []
    stations: list = []
    blocks: list = []
    others: list = []
    for layer in layers:
        layer_name = layer.source.rpartition("layername=")[2]
        if layer_name == ip_survey.LINE_LAYER:
            lines = _per_line(
                layer,
                _line_ids(package, layer_name),
                "acquired IP line",
                symbol=qgis_project.line_symbol("115,25,140,255", 0.8, dash=True),
                map_tip=(
                    '[% "line_id" %]: [% "raw_readings" %] readings ([% "array" %]), '
                    '[% "model_block_count" %] delivered model blocks, [% "instrument" %]'
                ),
                read_only=True,
            )
        elif layer_name == ip_survey.STATION_LAYER:
            stations = _per_line(
                layer,
                _line_ids(package, layer_name),
                "IP station",
                symbol=qgis_project.point_symbol("115,25,140,255", 1.6),
                map_tip='[% "line_id" %] station [% "station_m" %] m',
                read_only=True,
            )
        elif layer_name == ip_survey.READING_LAYER:
            blocks = _per_line(
                layer,
                _line_ids(package, layer_name),
                "IP delivered model block (contractor inversion)",
                symbol=qgis_project.point_symbol("170,120,190,200", 1.0),
                map_tip=(
                    '[% "line_id" %] x [% "x_m" %] m, block depth [% "block_depth_m" %] m: '
                    '[% "resistivity_ohm_m" %] ohm-m, [% "chargeability_mv_v" %] mV/V'
                ),
                visible=False,
                read_only=True,
            )
        else:
            others.append(replace(layer, read_only=True))
    return (*_line_major([lines, stations, blocks]), *others)


def _followup_qgis_layers(project_path: Path, output_dir, prefix: str):
    """The trench and scout-hole proposal layers, when ``magnetics followup`` has written one.

    Styled to match the atlas sheet: trenches in the atlas's trench orange, holes in its drill
    green, with the reasoning as the map tip so a reviewer reads why a line was drawn without
    opening the attribute table.
    """

    from mining_pipeline.products import magnetic_followup

    package = magnetic_followup.proposal_path(Path(output_dir), prefix)
    if not package.is_file():
        return ()
    layers, _extent = qgis_project.layers_from_geopackages(
        project_path, ((package, FOLLOWUP_GROUP),)
    )
    styled = []
    for layer in layers:
        layer_name = layer.source.rpartition("layername=")[2]
        if layer_name == magnetic_followup.TRENCH_LAYER:
            styled.append(
                replace(
                    layer,
                    name="Proposed trench (MT-nn)",
                    symbol=qgis_project.line_symbol("217,115,13,255", 0.9),
                    map_tip='[% "trench_id" %]: [% "reason_for_trench" %]',
                    read_only=True,
                )
            )
        elif layer_name == magnetic_followup.TRACE_LAYER:
            styled.append(
                replace(
                    layer,
                    name="Proposed scout hole trace",
                    symbol=qgis_project.line_symbol("0,115,31,255", 0.6),
                    map_tip='[% "drill_hole_id" %]: [% "planned_depth_m" %] m at [% "dip_deg" %] deg',
                    read_only=True,
                )
            )
        elif layer_name == magnetic_followup.COLLAR_LAYER:
            styled.append(
                replace(
                    layer,
                    name="Proposed scout collar (MSC-nn)",
                    symbol=qgis_project.point_symbol("0,115,31,255", 3.0),
                    map_tip='[% "drill_hole_id" %]: [% "target_rationale" %]',
                    read_only=True,
                )
            )
        else:
            styled.append(replace(layer, read_only=True))
    return tuple(styled)


def _body_qgis_layers(layer, package: Path, *, output_profile="technical"):
    """One QGIS layer per smooth body, drawn as a solid surface in the 3D map.

    Colours follow the scene and the atlas (body order within the scope). The tightest level of
    each quantity is opaque and the wider shells are translucent so the core stays visible inside.
    """

    import fiona

    from mining_pipeline.core.magnetics import bodies as iso_bodies

    with fiona.open(package, layer=iso_bodies.BODIES_LAYER) as source:
        rows = [dict(feature["properties"]) for feature in source]
    from mining_pipeline.core.output_profile import OutputProfile

    if OutputProfile(output_profile) == OutputProfile.ESSENTIALS:
        quantities = {str(row.get("quantity")) for row in rows}
        preferred = (
            "mvi_amplitude"
            if "mvi_amplitude" in quantities
            else "chargeability"
            if "chargeability" in quantities
            else "susceptibility"
        )
        rows = [
            row
            for row in rows
            if row.get("quantity") == preferred
            and str(row.get("level_kind") or "percentile") == "percentile"
            and float(row.get("percentile") or 0) == 90
        ]
    tightest: dict[str, float] = {}
    for row in rows:
        if str(row.get("level_kind") or "percentile") != "percentile":
            continue
        quantity = str(row.get("quantity"))
        percentile = float(row.get("percentile") or 0.0)
        tightest[quantity] = max(tightest.get(quantity, percentile), percentile)
    result = []
    absolute_rank: dict[str, int] = {}
    for index, row in enumerate(rows):
        quantity = str(row.get("quantity"))
        level_kind = str(row.get("level_kind") or "percentile")
        percentile = row.get("percentile")
        rank = 0
        if level_kind == "absolute":
            rank = absolute_rank.get(quantity, 0)
            absolute_rank[quantity] = rank + 1
        colour = iso_bodies.body_colour(
            quantity, percentile, index, level_kind=level_kind, rank=rank
        )
        rgb = ",".join(str(round(channel * 255)) for channel in colour)
        dark = ",".join(str(round(channel * 128)) for channel in colour)
        core = level_kind == "percentile" and float(percentile or 0.0) >= tightest.get(
            quantity, 0.0
        )
        tag = iso_bodies.level_tag(
            {
                "percentile": percentile,
                "level": row.get("level"),
                "level_kind": level_kind,
                "quantity": quantity,
                "unit": row.get("unit"),
            }
        )
        result.append(
            replace(
                layer,
                name=f"{row.get('scope') or package.stem}: {quantity} {tag} body (3D)",
                subset_string=f"\"body\" = '{row['body']}'",
                symbol=qgis_project.polygon_fill(f"{rgb},{110 if core else 60}", f"{rgb},255", 0.4),
                polygon_3d_style=qgis_project.Polygon3DStyle(
                    diffuse_color=f"{rgb},255",
                    ambient_color=f"{dark},255",
                    opacity=1.0 if core else 0.45,
                ),
                # Absolute-cutoff shells are there for comparison between surveys; they start
                # unticked so the percentile bodies read cleanly.
                visible=level_kind != "absolute",
                read_only=True,
            )
        )
    return result


IMAGERY_GROUP = "Context imagery"
GEOLOGY_GROUP = "Context geology"


def _percentile_limits(dataset, band: int, *, lower: float = 2.0, upper: float = 98.0):
    """The 2-98 percentile stretch of one band, from a decimated masked read."""

    values = dataset.read(
        band, masked=True, out_shape=(min(dataset.height, 512), min(dataset.width, 512))
    ).compressed()
    # A float composite with no declared nodata still carries NaN outside its footprint; the mask
    # does not catch that, and one NaN turns both percentiles into NaN.
    values = values[np.isfinite(values)]
    if not values.size:
        return (0.0, 1.0)
    low, high = (float(value) for value in np.percentile(values, (lower, upper)))
    return (low, high) if high > low else (low, low + 1.0)


def _relative_source(target, project_path: Path) -> str:
    """Datasource for a file outside the deliverables folder, relative where that is possible."""

    try:
        return os.path.relpath(target, project_path.parent).replace("\\", "/")
    except ValueError:  # a different drive has no relative path
        return str(Path(target)).replace("\\", "/")


def _context_qgis_layers(context, project_path: Path, *, output_profile="technical") -> list:
    """Registered satellite, alteration and geology layers, bottom of the tree and mostly unticked.

    The satellite composite is ticked so the project opens over imagery; the eight ASTER ratios and
    the geology layers stay available but off, because ticking them all would just stack colour.
    """

    if context is None or getattr(context, "is_empty", True):
        return []
    import rasterio

    from mining_pipeline.core.output_profile import OutputProfile

    technical = OutputProfile(output_profile) == OutputProfile.TECHNICAL
    layers = []
    basemap = getattr(context, "basemap", None)
    composites = [
        (str(getattr(context, "basemap_title", "Satellite composite")), basemap, True),
        *((str(title), path, False) for title, path in getattr(context, "composites", ())),
    ]
    for title, source, primary in composites if technical else composites[:1]:
        if source is None or not Path(source).is_file():
            continue
        try:
            with rasterio.open(source) as dataset:
                bands = dataset.count
                # A stretch from the data, band by band: these composites are float reflectance
                # or ratios, and a shared 0-255 stretch renders them black in QGIS.
                limits = tuple(
                    _percentile_limits(dataset, band) for band in range(1, min(bands, 3) + 1)
                )
        except (OSError, ValueError):
            continue
        if not bands:
            continue
        layers.append(
            qgis_project.QgzLayer(
                title,
                _relative_source(source, project_path),
                "Raster",
                provider="gdal",
                raster_style=(
                    qgis_project.rgb_style(band_limits=limits)
                    if bands >= 3
                    else qgis_project.gray_style(*limits[0])
                ),
                group=IMAGERY_GROUP,
                visible=primary,
                read_only=True,
            )
        )
    for title, raster in getattr(context, "rasters", ()) if technical else ():
        if not Path(raster).is_file():
            continue
        try:
            with rasterio.open(raster) as dataset:
                values = dataset.read(
                    1,
                    masked=True,
                    out_shape=(min(dataset.height, 512), min(dataset.width, 512)),
                ).compressed()
        except (OSError, ValueError):
            continue
        lower, upper = np.percentile(values, (2, 98)) if values.size else (0.0, 1.0)
        if upper <= lower:
            upper = lower + 1.0
        layers.append(
            qgis_project.QgzLayer(
                str(title),
                _relative_source(raster, project_path),
                "Raster",
                provider="gdal",
                raster_style=qgis_project.pseudocolor_style(
                    float(lower), float(upper), ramp="spectral"
                ),
                group=IMAGERY_GROUP,
                visible=False,
                read_only=True,
            )
        )
    for overlay in getattr(context, "vectors", ()):
        source = getattr(overlay, "path", None)
        if source is None or not Path(source).is_file():
            continue
        datasource = _relative_source(source, project_path)
        if getattr(overlay, "layer", ""):
            datasource = f"{datasource}|layername={overlay.layer}"
        is_line = set(overlay.frame.geom_type.dropna()) <= {"LineString", "MultiLineString"}
        colour = ",".join(str(round(channel * 255)) for channel in overlay.stroke) + ",255"
        layers.append(
            qgis_project.QgzLayer(
                str(overlay.name),
                datasource,
                "MultiLineString" if is_line else "MultiPolygon",
                symbol=(
                    qgis_project.line_symbol(colour, float(overlay.line_width))
                    if is_line
                    else qgis_project.polygon_outline(colour, float(overlay.line_width))
                ),
                group=GEOLOGY_GROUP,
                visible=False,
                read_only=True,
            )
        )
    return layers


def _field_layer_visible(raster: Path, rasters) -> bool:
    """Which residual-field grid opens ticked.

    The merged UAV-and-ground field, when the folder has one, is the single sheet a reader wants
    first and it covers everything the others do, so it alone is ticked. Without it the separate
    airborne and ground residual grids open ticked as before. Every other product stays off.
    """

    from mining_pipeline.products.magnetic_atlas import MERGED_TAG

    name = raster.name.casefold()
    if "residual_tmi" not in name:
        return False
    merged_tag = f"_{MERGED_TAG.casefold()}_residual_tmi"
    if merged_tag in name:
        return True
    return not any(merged_tag in Path(other).name.casefold() for other in rasters)


def campaign_rasters(paths) -> tuple[Path, ...]:
    """A campaign folder's interpretation rasters in project order.

    The project written at the end of a run and one rebuilt later from the folder must list the
    same grids in the same order, including the merged UAV-and-ground field that decides which
    grid opens ticked, so both take their raster list from here.
    """

    return tuple(sorted((Path(path) for path in paths), key=_raster_order_key))


def _raster_order_key(path: Path) -> tuple[int, int, str]:
    """Airborne before ground products, each in the order the workflow writes them."""

    name = path.name.casefold()
    rank = next(
        (index for index, key in enumerate(_RASTER_ORDER) if key in name), len(_RASTER_ORDER)
    )
    return (1 if "_ground_" in name else 0, rank, name)


def rebuild_qgis_from_deliverables(
    directory, *, project_name: str, epsg: int, dem_path=None, context=None, output_profile=None
) -> Path:
    """Regenerate a finished campaign folder's QGIS project from the files it holds.

    ``magnetics bodies`` and ``magnetics atlas`` add products after the campaign ran; the project
    has to list them without repeating the processing run that produced the folder. ``dem_path``
    gives the 3D view its terrain, lifted by the datum offset recorded in the campaign manifest.
    """

    from types import SimpleNamespace

    from mining_pipeline.core.magnetics import bodies as iso_bodies
    from mining_pipeline.core.magnetics.contracts import CampaignStatus, MagneticCampaignError

    directory = Path(directory)
    manifests = sorted(directory.glob("*_Phase11_Magnetic_Campaign_Manifest_v01.json"))
    if not manifests:
        raise MagneticCampaignError(f"no campaign manifest under {directory}")
    prefix = manifests[0].name.removesuffix("_Phase11_Magnetic_Campaign_Manifest_v01.json")
    manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
    gpkg = directory / f"{prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    if not gpkg.is_file():
        raise MagneticCampaignError(f"campaign GeoPackage missing: {gpkg.name}")
    rasters = campaign_rasters(directory.glob("*.tif"))
    inversion_dir = directory / "inversion"
    inversion_outputs: tuple[Path, ...] = ()
    if inversion_dir.is_dir():
        inversion_outputs = tuple(
            sorted(path for path in inversion_dir.rglob("*") if path.suffix in {".tif", ".gpkg"})
        )
    try:
        status = CampaignStatus(str(manifest.get("status")))
    except ValueError:
        status = CampaignStatus.PROVISIONAL_NON_SCORING
    settings = manifest.get("settings") or {}
    profile = output_profile or settings.get("output_profile", "essentials")
    percentile = 25.0
    if isinstance(settings, dict):
        percentile = float(settings.get("voxel_min_sensitivity_percentile") or 25.0)
    project = write_qgis(
        directory,
        str(manifest.get("project") or project_name),
        prefix,
        epsg,
        gpkg,
        rasters,
        inversion_outputs,
        status,
        SimpleNamespace(
            voxel_min_sensitivity_percentile=percentile,
            output_profile=profile,
        ),
        dem_path=dem_path,
        dem_vertical_offset_m=iso_bodies.campaign_dem_vertical_offset(directory),
        context=context,
    )
    manifest["outputs"] = sorted(
        set(manifest.get("outputs", ()))
        | {
            path.relative_to(directory).as_posix()
            for path in (project, *magnetic_maps.output_files(directory, prefix))
        }
    )
    manifest["presentation_profile"] = profile
    write_manifest(manifests[0], manifest)
    return project


def _coverage_gap_qgis_layers(layer, package):
    """Show genuine gaps above interpolated maps; out-of-licence acquisitions are not gaps."""
    import fiona

    gap_type = "unsurveyed_between_flight_blocks"
    with fiona.open(package, layer="coverage_gaps") as features:
        has_gap = any(feature["properties"].get("gap_type") == gap_type for feature in features)
    if not has_gap:
        return ()
    return (
        replace(
            layer,
            name="No measured survey coverage - gaps (red)",
            group="Magnetic survey gaps",
            symbol=qgis_project.polygon_fill("255,0,0,90", "255,0,0,255", 0.25),
            subset_string=f"\"gap_type\" = '{gap_type}'",
            visible=True,
            read_only=True,
            map_tip=(
                "No measured coverage inside the survey envelope, outside the campaign's "
                'buffered survey lines.<br>Area: [% round("area_m2" / 10000, 2) %] ha. '
                "Interpolated magnetic colours do not constitute measurements."
            ),
        ),
    )


def _base_correction_qgis_layers(layer):
    """Expose where contemporaneous base correction was and was not available."""

    if layer.geometry != "Point":
        raise ValueError("base-correction coverage requires a point observation layer")
    return (
        replace(layer, visible=False, read_only=True),
        replace(
            layer,
            name="Base correction applied",
            group="Base correction coverage",
            symbol=qgis_project.point_symbol("0,150,70,230", 1.4),
            subset_string='"diurnal_correction_applied" = 1',
            visible=True,
            read_only=True,
        ),
        replace(
            layer,
            name="Base correction unavailable",
            group="Base correction coverage",
            symbol=qgis_project.point_symbol("220,40,40,240", 1.4),
            subset_string='"diurnal_correction_applied" = 0',
            visible=True,
            read_only=True,
        ),
    )


def _voxel_qgis_display(
    inversion_packages,
    *,
    min_sensitivity_percentile: float = 25.0,
    model_kind: str = "combined",
):
    """Build a legible 3D display from the fields present in inversion voxel packages."""

    import fiona

    available_fields: set[str] = set()
    dimensions: dict[str, list[float]] = {
        "cell_dx_m": [],
        "cell_dy_m": [],
        "cell_dz_m": [],
    }
    for package, _ in inversion_packages:
        for layer_name in fiona.listlayers(package):
            if "voxel" not in layer_name.casefold():
                continue
            with fiona.open(package, layer=layer_name) as source:
                fields = set(source.schema.get("properties", {}))
                available_fields.update(fields)
                available_dimensions = dimensions.keys() & fields
                for feature in source:
                    properties = feature["properties"]
                    for field in available_dimensions:
                        value = properties.get(field)
                        if value is not None and math.isfinite(float(value)) and float(value) > 0:
                            dimensions[field].append(float(value))

    if model_kind not in {"combined", "scalar", "mvi"}:
        raise ValueError(f"unsupported voxel display model: {model_kind}")
    model_fields = {
        "scalar": ("susceptibility_percentile", "scalar_sensitivity_percentile"),
        "mvi": ("mvi_amplitude_percentile", "mvi_sensitivity_percentile"),
    }
    selected_kinds = ("scalar", "mvi") if model_kind == "combined" else (model_kind,)
    pairs = tuple(
        model_fields[kind]
        for kind in selected_kinds
        if set(model_fields[kind]).issubset(available_fields)
    )

    def at_least(threshold):
        return (
            "("
            + " OR ".join(
                f'("{model}" >= {threshold:g} AND "{sensitivity}" >= '
                f"{min_sensitivity_percentile:g})"
                for model, sensitivity in pairs
            )
            + ")"
        )

    subset = at_least(95.0) if pairs else None
    color_rules = ()
    if pairs:
        classes = (
            (95.0, 97.5, "P95-97.5", "68,1,84,255"),
            (97.5, 99.0, "P97.5-99", "59,82,139,255"),
            (99.0, 99.5, "P99-99.5", "33,145,140,255"),
            (99.5, 99.9, "P99.5-99.9", "94,201,98,255"),
            (99.9, None, "P99.9-100", "253,231,37,255"),
        )
        color_rules = tuple(
            qgis_project.Point3DColorRule(
                description=description,
                filter_expression=(
                    f"{at_least(lower)} AND NOT {at_least(upper)}"
                    if upper is not None
                    else at_least(lower)
                ),
                color=color,
            )
            for lower, upper, description, color in classes
        )
    size_x = min(dimensions["cell_dx_m"], default=20.0)
    size_y = min(dimensions["cell_dy_m"], default=20.0)
    size_z = min(dimensions["cell_dz_m"], default=20.0)
    return subset, qgis_project.Point3DStyle(
        size_x_m=size_x,
        size_y_m=size_y,
        size_z_m=size_z,
        color_rules=color_rules,
    )


def write_manifest(path: Path, payload: dict[str, object]) -> Path:
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    return path
