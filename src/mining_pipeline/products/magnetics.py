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

from mining_pipeline.core import pdf_map, qgis_project, raster_writers, vector_io
from mining_pipeline.products import report_docx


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
                dataset.update_tags(
                    campaign_status=state.status.value,
                    processing_stage=state.stage.value,
                    target_scoring_allowed=str(state.status.value == "PRODUCTION").lower(),
                    grid_method="Harmonica EquivalentSources",
                    grid_spacing_m=str(settings.grid_spacing_m),
                    igrf_model="IGRF-14",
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
                    {"target_id": target_id, "interpreted_coverage": covered}
                    for target_id, covered in target_coverage.items()
                ],
                columns=["target_id", "interpreted_coverage"],
            ),
            path,
            "target_coverage",
        )
    return path


def write_compact_100hz(output_dir, prefix, exports, lines, boundary, epsg):
    import geopandas as gpd
    import pandas as pd

    selected = []
    for export in exports:
        frame = pd.read_parquet(export.parquet_100hz)
        frame.columns = frame.columns.str.strip()
        frame["timestamp_utc"] = pd.to_datetime(
            frame["Date"].astype(str).str.strip() + " " + frame["Time"].astype(str).str.strip(),
            format="%Y/%m/%d %H:%M:%S.%f",
            utc=True,
            errors="coerce",
        )
        owned = lines[lines["source_stem"].eq(export.source.stem)]
        mask = np.zeros(len(frame), dtype=bool)
        for line in owned.itertuples():
            mask |= (
                frame["timestamp_utc"]
                .between(pd.Timestamp(line.start_utc), pd.Timestamp(line.end_utc))
                .to_numpy()
            )
        valid_column = next((name for name in frame if str(name).strip() == "MagValid"), None)
        if valid_column is not None:
            mask &= pd.to_numeric(frame[valid_column], errors="coerce").eq(1).to_numpy()
        if mask.any():
            part = frame.loc[mask].copy()
            part["source_file"] = export.source.name
            selected.append(part)
    if not selected:
        return None
    combined = pd.concat(selected, ignore_index=True)
    latitude = next(name for name in combined if str(name).strip() == "Latitude")
    longitude = next(name for name in combined if str(name).strip() == "Longitude")
    combined[latitude] = pd.to_numeric(combined[latitude], errors="coerce")
    combined[longitude] = pd.to_numeric(combined[longitude], errors="coerce")
    combined = combined.dropna(subset=[latitude, longitude])
    result = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        combined,
        geometry=gpd.points_from_xy(combined[longitude], combined[latitude]),
        crs="EPSG:4326",
    ).to_crs(epsg=epsg)
    boundary_union = boundary.to_crs(epsg=epsg).geometry.union_all()
    result = result.loc[result.geometry.covered_by(boundary_union)].copy()
    if result.empty:
        return None
    path = output_dir / f"{prefix}_Phase11_Magnetic_Observations_100Hz_v01.parquet"
    path.unlink(missing_ok=True)
    result.to_parquet(path, index=False, compression="zstd")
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


def write_workbook(output_dir, prefix, state, lines, crossovers, cv_rows, provenance):
    import pandas as pd

    path = output_dir / f"{prefix}_Phase11_Magnetic_QAQC_v01.xlsx"
    summary = [
        {"metric": "campaign_status", "value": state.status.value},
        {"metric": "processing_stage", "value": state.stage.value},
        *({"metric": key, "value": value} for key, value in state.metrics.items()),
    ]
    with pd.ExcelWriter(path) as workbook:
        pd.DataFrame(summary).to_excel(workbook, sheet_name="summary", index=False)
        pd.DataFrame(
            [{"check": key, "passed": value} for key, value in state.checks.items()]
        ).to_excel(workbook, sheet_name="processing_checks", index=False)
        lines.drop(columns="geometry").to_excel(workbook, sheet_name="flight_lines", index=False)
        crossover_table = crossovers.drop(columns="geometry", errors="ignore").copy()
        for column in (name for name in crossover_table if name.endswith("_utc")):
            crossover_table[column] = crossover_table[column].astype(str)
        crossover_table.to_excel(workbook, sheet_name="crossovers", index=False)
        pd.DataFrame(cv_rows).to_excel(workbook, sheet_name="line_out_validation", index=False)
        pd.DataFrame(provenance).to_excel(workbook, sheet_name="source_provenance", index=False)
        pd.DataFrame({"data_gap": state.gaps}).to_excel(
            workbook, sheet_name="data_gaps", index=False
        )
    return path


def write_report(output_dir, project_name, prefix, run_id, state):
    metrics = tuple((str(key), str(value)) for key, value in state.metrics.items())
    checks = tuple((key, "PASS" if value else "OPEN") for key, value in state.checks.items())
    report = report_docx.Report(
        title="Phase 11 UAV Magnetic Campaign",
        subtitle=(
            f"Project: {project_name}",
            f"Run: {run_id}",
            f"Status: {state.status.value} / stage {state.stage.value}",
        ),
        sections=(
            report_docx.Section(
                "Processing result",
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
            report_docx.Section(
                "Interpretation boundary",
                (
                    report_docx.Paragraph(
                        "Magnetic products map magnetization contrasts, not grade or commodity. "
                        "Depth and susceptibility models are non-unique and require geological, "
                        "geochemical and petrophysical constraints."
                    ),
                ),
            ),
        ),
    )
    return report_docx.write_report(
        report,
        output_dir / f"{prefix}_Phase11_Magnetic_Processing_Report_v01.docx",
    )


def write_map(
    output_dir, project_name, prefix, run_id, boundary, lines, coverage, ties, epsg, status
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
            stroke=(0.1, 0.4, 0.75),
            fill=(0.75, 0.87, 0.95),
        ),
        pdf_map.MapLayer("Production lines", tuple(lines.geometry), stroke=(0.05, 0.15, 0.45)),
    ]
    if not ties.empty:
        layers.append(
            pdf_map.MapLayer(
                "Tie lines", tuple(ties.geometry), stroke=(0.55, 0.15, 0.65), dashed=True
            )
        )
    return pdf_map.write_map_pdf(
        output_dir / f"{prefix}_Phase11_Magnetic_Coverage_v01.pdf",
        title="Phase 11 UAV Magnetic Campaign",
        subtitle=project_name,
        crs_label=f"EPSG:{epsg}",
        run_id=run_id,
        layers=tuple(layers),
        notes=(f"Campaign status: {status.value}.",),
        footer="Interpret with geology, geochemistry and follow-up electrical methods.",
    )


def write_qgis(output_dir, project_name, prefix, epsg, gpkg, rasters, inversion_outputs, status):
    import rasterio

    path = output_dir / f"{prefix}_Phase11_Magnetic_Interpretation.qgz"
    inversion_packages = tuple(
        (item, "3D inversion voxels") for item in inversion_outputs if item.suffix == ".gpkg"
    )
    voxel_subset, voxel_style = _voxel_qgis_display(inversion_packages)
    layers, extent = qgis_project.layers_from_geopackages(
        path, ((gpkg, "Magnetic campaign"), *inversion_packages)
    )
    layers = [
        replace(
            layer,
            name=f"{layer.name}{' P95' if voxel_subset else ''} (3D)",
            visible=True,
            subset_string=voxel_subset,
            point_3d_style=voxel_style,
            read_only=True,
        )
        if layer.group == "3D inversion voxels" and layer.geometry == "Point"
        else layer
        for layer in layers
    ]
    inversion_rasters = tuple(item for item in inversion_outputs if item.suffix == ".tif")
    for raster in reversed((*rasters, *inversion_rasters)):
        with rasterio.open(raster) as dataset:
            values = dataset.read(1, masked=True).compressed()
        lower, upper = np.percentile(values, (2, 98)) if values.size else (0.0, 1.0)
        if upper <= lower:
            upper = lower + 1.0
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
                        "intensity"
                        if raster in inversion_rasters or "gradient" in raster.name.casefold()
                        else "diverging"
                    ),
                ),
                group=(
                    "3D inversion depth slices"
                    if raster in inversion_rasters
                    else f"{status.value.replace('_', ' ').title()} magnetic products"
                ),
                visible="residual_tmi" in raster.name.casefold(),
                read_only=True,
            ),
        )
    return qgis_project.write_layered_qgz(
        path,
        epsg=epsg,
        title=f"{project_name} Phase 11 Magnetic Interpretation",
        layers=layers,
        initial_extent=extent,
    )


def _voxel_qgis_display(inversion_packages):
    """Build a legible 3D display from the fields present in inversion voxel packages."""

    import fiona

    percentile_fields: set[str] = set()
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
                percentile_fields.update(
                    fields & {"susceptibility_percentile", "mvi_amplitude_percentile"}
                )
                available_dimensions = dimensions.keys() & fields
                for feature in source:
                    properties = feature["properties"]
                    for field in available_dimensions:
                        value = properties.get(field)
                        if value is not None and math.isfinite(float(value)) and float(value) > 0:
                            dimensions[field].append(float(value))

    subset = " OR ".join(f'"{field}" >= 95' for field in sorted(percentile_fields)) or None
    size_x = min(dimensions["cell_dx_m"], default=20.0)
    size_y = min(dimensions["cell_dy_m"], default=20.0)
    size_z = min(dimensions["cell_dz_m"], default=20.0)
    return subset, qgis_project.Point3DStyle(
        size_x_m=size_x,
        size_y_m=size_y,
        size_z_m=size_z,
    )


def write_manifest(path: Path, payload: dict[str, object]) -> Path:
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    return path
