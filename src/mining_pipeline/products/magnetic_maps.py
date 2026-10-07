"""Detailed magnetic map surfaces, coloured traverses and portable QGIS styles."""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics import cartography
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.products import qgis_project


def map_directory(output_dir, prefix):
    return Path(output_dir) / f"{prefix}_Magnetic_Detailed_Maps"


def output_files(output_dir, prefix):
    return tuple(
        sorted(path for path in map_directory(output_dir, prefix).glob("*") if path.is_file())
    )


def _observation_grids(directory, campaign_package, rasters, available):
    import pyogrio
    import rasterio

    outputs = []
    for source in rasters:
        if "residual_tmi" not in source.name:
            continue
        is_ground = "_Ground_" in source.name
        scope = "ground" if is_ground else "airborne"
        table = (
            "ground_magnetic_observations"
            if is_ground and "ground_magnetic_observations" in available
            else "magnetic_observations_10hz"
        )
        if table not in available:
            continue
        fields = pyogrio.read_info(campaign_package, layer=table)["fields"]
        quantity = "levelled_nt" if "levelled_nt" in fields else "tmi_anomaly_nt"
        observations = pyogrio.read_dataframe(campaign_package, layer=table, columns=[quantity])
        with rasterio.open(source) as dataset:
            profile, tags = dataset.profile, dataset.tags()
            values, counts = cartography.bin_observations(
                observations.to_crs(dataset.crs), dataset.shape, dataset.transform
            )
        destination = directory / f"{scope}_observed_residual_tmi_v01.tif"
        profile.update(
            driver="GTiff", dtype="float32", nodata=-9999.0, compress="deflate", predictor=3
        )
        with rasterio.open(destination, "w", **profile) as dataset:
            dataset.write(np.nan_to_num(values, nan=-9999).astype("float32"), 1)
            dataset.update_tags(
                **{
                    **tags,
                    "prediction_surface": "variable acquisition height; no height normalization",
                    "prediction_height_m": "",
                    "grid_method": "median corrected readings per cell; no interpolation",
                    "observation_layer": table,
                    "source_readings_binned": str(int(counts.sum())),
                }
            )
        count_path = directory / f"{scope}_reading_count.tif"
        profile.update(dtype="uint32", nodata=0, predictor=2)
        with rasterio.open(count_path, "w", **profile) as dataset:
            dataset.write(counts, 1)
            dataset.update_tags(
                units="readings", observation_layer=table, zero_meaning="no direct reading in cell"
            )
        outputs.append(destination)
    return outputs


def write_essential_maps(output_dir, prefix, campaign_package, rasters):
    """One measured-cell anomaly per acquisition scope; no additional gap filling or smoothing."""
    import fiona
    import rasterio

    selected = [p for p in rasters if "_Merged_" not in p.name and "residual_tmi" in p.name]
    if not selected:
        return ()
    directory = map_directory(output_dir, prefix)
    directory.mkdir(parents=True, exist_ok=True)
    measured = _observation_grids(
        directory, campaign_package, selected, set(fiona.listlayers(campaign_package))
    )
    layers = []
    for source in measured:
        with rasterio.open(source) as dataset:
            values = dataset.read(1, masked=True).filled(np.nan)
        lo, hi = cartography.colour_limits(values)
        layers.append(
            qgis_project.QgzLayer(
                name=f"{source.name.split('_')[0].title()} observed TMI anomaly - measured cells",
                source=os.path.relpath(source, output_dir).replace("\\", "/"),
                geometry="Raster",
                provider="gdal",
                group="Measured magnetics",
                visible=False,
                read_only=True,
                raster_style=qgis_project.pseudocolor_style(lo, hi, ramp="spectral"),
            )
        )
    (directory / "Map_Methods.json").write_text(
        json.dumps(
            {
                "output_profile": "essentials",
                "interpolation": "none; corrected measured-cell medians",
                "fields": [p.name for p in measured],
                "scientific_grids": "Original common-height grids retained separately",
            },
            indent=2,
        )
        + "\n",
        encoding="utf8",
    )
    return tuple(layers)


def write_maps(output_dir, prefix, campaign_package, rasters, *, max_gap_m=120.0, smoothing_m=25.0):
    """Render existing corrected fields; no refitting or modification of inversion inputs."""
    import fiona
    import geopandas as gpd
    import rasterio

    selected = [
        path
        for path in rasters
        if "_Merged_" not in path.name
        and any(
            path.name.endswith(f"_{name}_v01.tif") for name in ("residual_tmi", "reduced_to_pole")
        )
    ]
    if not selected:
        return ()
    directory = map_directory(output_dir, prefix)
    directory.mkdir(exist_ok=True, parents=True)
    package = directory / "Detailed_Magnetic_Maps.gpkg"
    package.unlink(missing_ok=True)
    available = set(fiona.listlayers(campaign_package))
    primary_scope = "ground" if all("_Ground_" in p.name for p in selected) else "airborne"
    selected = [*_observation_grids(directory, campaign_package, selected, available), *selected]
    layers, styles, inventory = [], {}, []
    default_surface = next((p for p in selected if "residual_tmi" in p.name), None)

    def relative(path):
        return os.path.relpath(path, output_dir).replace("\\", "/")

    for source in selected:
        is_ground = "_Ground_" in source.name or source.name.startswith("ground_")
        scope = "ground" if is_ground else "airborne"
        coverage_name = (
            "ground_magnetic_coverage"
            if is_ground and "ground_magnetic_coverage" in available
            else "survey_coverage"
        )
        coverage = gpd.read_file(campaign_package, layer=coverage_name)
        is_rtp = "reduced_to_pole" in source.name
        is_observed = "_observed_" in source.name
        kind = "observed_tmi" if is_observed else "rtp" if is_rtp else "tmi"
        label = (
            "Observed TMI anomaly (acquisition height)"
            if is_observed
            else "Reduced to pole"
            if is_rtp
            else "TMI anomaly"
        )
        group = f"{scope.title()} {label} - detailed maps"
        ramp = "diverging" if is_rtp else "spectral"
        key = f"{scope}_{kind}"
        source_kind = "measured cell medians" if is_observed else "original model cells"
        with rasterio.open(source) as dataset:
            values = dataset.read(1, masked=True).filled(np.nan).astype(float)
            profile, tags, transform = dataset.profile, dataset.tags(), dataset.transform
            coverage = coverage.to_crs(dataset.crs)
        surface = cartography.fill_between_lines(
            values, transform, coverage, max_gap_m=max_gap_m, smoothing_m=smoothing_m
        )
        lower, upper = cartography.colour_limits(values, signed=is_rtp)
        shader = qgis_project.pseudocolor_style(lower, upper, ramp=ramp)
        polygons, contours, edges, interval = cartography.contour_layers(
            surface.smoothed, transform, coverage.crs, lower, upper
        )
        # Equal-value bands and contours share the raster's scale, including both extreme tails.
        for suffix, frame, geometry, title in (
            ("contours", contours, "line", f"{label} - contour lines ({interval:g} nT; smoothed)"),
            (
                "filled",
                polygons,
                "fill",
                f"{label} - filled colour bands (interpolated; {smoothing_m:g} m smoothing)",
            ),
        ):
            if frame.empty:
                continue  # A constant field has no contour crossings.
            name = f"{key}_{suffix}"
            vector_io.write_layer(frame, package, name)
            bins, symbols = qgis_project.graduated_symbols(
                ramp,
                lower,
                upper,
                geometry=geometry,
                edges=edges.tolist(),
                outline=False,
                width_mm=0.23,
            )
            qml = qgis_project.graduated_qml(
                "anomaly_nt", bins, symbols, geometry_type=2 if geometry == "fill" else 1
            )
            styles[name] = qml
            layers.append(
                qgis_project.QgzLayer(
                    f"{scope.title()} {title}",
                    f"{relative(package)}|layername={name}",
                    "Polygon" if geometry == "fill" else "LineString",
                    group=group,
                    visible=False,
                    renderer_qml=qml,
                    read_only=True,
                    map_tip='[% round("anomaly_nt", 1) %] nT (presentation surface)',
                )
            )
        for suffix, array, title in (
            ("interpolated", surface.interpolated, f"{label} - interpolated grid (unsmoothed)"),
            ("smooth", surface.smoothed, f"{label} - smooth raster ({smoothing_m:g} m)"),
            (
                "support",
                surface.support,
                f"{label} grid support: 1 {source_kind}; 2 added interpolation",
            ),
        ):
            destination = directory / f"{key}_{suffix}.tif"
            raster_style = (
                shader
                if suffix != "support"
                else qgis_project.RasterStyle(
                    kind="pseudocolor",
                    minimum=1,
                    maximum=2,
                    ramp=((0.0, "#147d55"), (1.0, "#df931c")),
                )
            )
            profile.update(
                driver="GTiff",
                dtype="float32",
                count=1,
                nodata=-9999.0,
                compress="deflate",
                predictor=3,
            )
            written = np.where(array > 0, array, np.nan) if suffix == "support" else array
            with rasterio.open(destination, "w", **profile) as dataset:
                dataset.write(np.where(np.isfinite(written), written, -9999.0).astype("float32"), 1)
                dataset.update_tags(
                    **{
                        **tags,
                        "source_grid": source.name,
                        "grid_method": "linear gap filling within individual block hulls; presentation only",
                        "max_distance_from_source_grid_m": str(max_gap_m),
                        "smoothing_sigma_m": str(smoothing_m if suffix == "smooth" else 0),
                        "units": "support_class" if suffix == "support" else "nT",
                        "rtp_assumption": "induced magnetization parallel to IGRF"
                        if is_rtp
                        else "not applicable",
                    }
                )
            destination.with_suffix(".qml").write_text(
                qgis_project.raster_qml(raster_style), encoding="utf-8"
            )
            layers.append(
                qgis_project.QgzLayer(
                    f"{scope.title()} {title}",
                    relative(destination),
                    "Raster",
                    provider="gdal",
                    raster_style=raster_style,
                    group=group,
                    visible=source == default_surface and suffix == "smooth",
                    read_only=True,
                )
            )
        layers.append(
            qgis_project.QgzLayer(
                f"{scope.title()} {label} - line coverage ({source_kind})",
                relative(source),
                "Raster",
                provider="gdal",
                raster_style=shader,
                group=group,
                visible=False,
                read_only=True,
            )
        )
        inventory.append(
            {
                "field": key,
                "source": relative(source),
                "source_prediction_height_m": tags.get("prediction_height_m"),
                "grid_spacing_m": transform.a,
                "colour_limits_nt": [lower, upper],
                "source_cells": int((surface.support == 1).sum()),
                "source_cell_meaning": source_kind,
                "added_interpolation_cells": int((surface.support == 2).sum()),
                "filled_polygons": len(polygons),
                "contour_lines": len(contours),
                "contour_interval_nt": interval,
            }
        )

        if is_observed:
            source.with_suffix(".qml").write_text(qgis_project.raster_qml(shader), encoding="utf-8")
            count_path = directory / f"{scope}_reading_count.tif"
            with rasterio.open(count_path) as dataset:
                counts = dataset.read(1)
            inventory[-1]["readings_binned"] = int(counts.sum())
            count_style = qgis_project.pseudocolor_style(
                0, max(1, float(counts.max())), ramp="spectral"
            )
            count_path.with_suffix(".qml").write_text(
                qgis_project.raster_qml(count_style), encoding="utf-8"
            )
            layers.append(
                qgis_project.QgzLayer(
                    f"{scope.title()} readings per cell (0 = interpolated or outside)",
                    relative(count_path),
                    "Raster",
                    provider="gdal",
                    raster_style=count_style,
                    visible=False,
                    group=group,
                    read_only=True,
                )
            )
    for scope, table in (
        (primary_scope, "magnetic_observations_10hz"),
        ("ground", "ground_magnetic_observations"),
    ):
        if table not in available:
            continue
        observations = gpd.read_file(campaign_package, layer=table)
        segments = cartography.measured_line_segments(observations)
        if segments.empty:
            continue
        name = f"{scope}_measured_lines"
        vector_io.write_layer(segments, package, name)
        lower, upper = cartography.colour_limits(segments["anomaly_nt"].to_numpy())
        observed_limits = next(
            (
                item["colour_limits_nt"]
                for item in inventory
                if item["field"] == f"{scope}_observed_tmi"
            ),
            None,
        )
        if observed_limits is not None:
            lower, upper = observed_limits
        edges = np.unique(
            np.r_[
                segments.anomaly_nt.min() - 1,
                np.linspace(lower, upper, 29),
                segments.anomaly_nt.max() + 1,
            ]
        )
        edges, symbols = qgis_project.graduated_symbols(
            "spectral", lower, upper, geometry="line", edges=edges.tolist(), width_mm=0.6
        )
        styles[name] = qgis_project.graduated_qml("anomaly_nt", edges, symbols, geometry_type=1)
        layers.append(
            qgis_project.QgzLayer(
                f"{scope.title()} measured TMI anomaly along flight/survey lines (acquisition height)",
                f"{relative(package)}|layername={name}",
                "LineString",
                group="Measured magnetic traverses",
                renderer_qml=styles[name],
                visible=False,
                read_only=True,
                map_tip='[% "line_id" %]: [% round("anomaly_nt", 1) %] nT at acquisition height',
            )
        )
        inventory.append(
            {
                "field": name,
                "observation_layer": table,
                "segments": len(segments),
                "readings": len(observations),
                "colour_limits_nt": [lower, upper],
            }
        )
    if styles:
        qgis_project.write_geopackage_styles(package, styles)
    (directory / "Map_Methods.json").write_text(
        json.dumps(
            {
                "max_distance_from_source_grid_m": max_gap_m,
                "gaussian_sigma_m": smoothing_m,
                "interpolation": "linear within each block hull; no inter-block filling or extrapolation",
                "purpose": "presentation; original observations and inversion inputs unchanged",
                "rtp_assumption": "induced magnetization parallel to IGRF; remanence may displace anomalies",
                "fields": inventory,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return tuple(layers)
