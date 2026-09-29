"""Deliver a drill programme as portable QGIS, WebGL and a readable collar report."""

from __future__ import annotations

import html
from pathlib import Path

import numpy as np
import pandas as pd

from mining_pipeline.core.magnetics import bodies
from mining_pipeline.products import qgis_project


def _sections(output, holes, profiles, volumes):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    images = []
    for row in holes.to_dict("records"):
        profile = profiles[row["candidate_id"]]
        fig, axes = plt.subplots(2, 1, figsize=(11, 6), layout="constrained", sharex=True)
        for volume in volumes:
            ax = axes[0 if volume.family == "ip" else 1]
            value = profile[volume.name + "_value"].to_numpy(float) / volume.threshold
            support = profile[volume.name + "_supported"].to_numpy(bool)
            (faint,) = ax.plot(profile.downhole_m, value, alpha=0.22, linewidth=1)
            ax.plot(
                profile.downhole_m,
                np.where(support, value, np.nan),
                label=volume.name,
                linewidth=1.5,
                color=faint.get_color(),
            )
            ax.set_ylabel("Model / target threshold")
        for ax in axes:
            ax.axhline(1, color="black", linewidth=0.8, linestyle="--")
            ax.axvspan(
                row["target_intercept_from_m"],
                row["target_intercept_to_m"],
                color="#ffd166",
                alpha=0.3,
            )
            ax.grid(alpha=0.2)
            handles, _ = ax.get_legend_handles_labels()
            if handles:
                ax.legend(fontsize=7, ncols=2, loc="upper right")
            ax.set_ylim(bottom=0)
        axes[-1].set_xlabel(
            "Downhole distance (m); model intervals, not ore intersections or true widths"
        )
        fig.suptitle(
            f"{row['drill_hole_id']} | {row['stage']} | azimuth {row['azimuth_deg']:.0f} grid / dip {row['dip_deg']:.0f} / {row['planned_depth_m']:.0f} m\nSolid: supported model samples. Faint: unsupported model. Gold: primary aim interval.",
            fontsize=11,
        )
        path = output / f"{row['drill_hole_id']}_Profile.png"
        fig.savefig(path, dpi=150)
        plt.close(fig)
        images.append(path.name)
    return images


def write_delivery(
    output: Path,
    *,
    holes,
    chemistry,
    volumes,
    profiles,
    metadata,
    terrain,
    terrain_path,
    boundary,
    ip_lines,
    magnetic_lines,
    context_rasters=(),
    planning_boundary=None,
):
    import geopandas as gpd
    import rasterio
    from rasterio.windows import from_bounds
    from rasterio.windows import transform as window_transform
    from shapely.geometry import LineString, Point

    from mining_pipeline.core.drilling.drillholes import downhole_position
    from mining_pipeline.core.drilling.planning import intervals

    epsg = metadata["epsg"]
    crs = f"EPSG:{epsg}"
    expected_surfaces = {f"{v.name}_Supported_Target.ply" for v in volumes}
    for stale in output.glob("*_Supported_Target.ply"):
        if stale.name not in expected_surfaces:
            stale.unlink()
    expected_profiles = {
        f"{hole}_{suffix}"
        for hole in holes.drill_hole_id
        for suffix in ("Model_Profile.csv", "Profile.png")
    }
    for pattern in ("DDH-*_Model_Profile.csv", "DDH-*_Profile.png"):
        for stale in output.glob(pattern):
            if stale.name not in expected_profiles:
                stale.unlink()
    package = output / "Drill_Programme.gpkg"
    if package.exists():
        package.unlink()
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        holes, geometry=[Point(r.easting, r.northing, r.rl_m) for r in holes.itertuples()], crs=crs
    )
    traces = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        holes,
        geometry=[
            LineString(
                [
                    (r.easting, r.northing, r.rl_m),
                    (r.end_easting, r.end_northing, r.end_elevation_m),
                ]
            )
            for r in holes.itertuples()
        ],
        crs=crs,
    )
    collars.to_file(package, layer="planned_collar", driver="GPKG")
    traces.to_file(package, layer="planned_trace", driver="GPKG")
    boundary.to_file(package, layer="licence_boundary", driver="GPKG")
    if planning_boundary is not None:
        planning_boundary.to_file(package, layer="drill_search_boundary", driver="GPKG")
    ip_lines.to_file(package, layer="ip_lines", driver="GPKG")
    magnetic_lines.to_file(package, layer="magnetic_lines", driver="GPKG")
    committed_path = output / "Committed_Drill_Collars.csv"
    if metadata.get("committed_hole_ids"):
        committed = pd.read_csv(committed_path)
        for table, geometries in (
            (
                "committed_collar",
                [Point(r.easting, r.northing, r.rl_m) for r in committed.itertuples()],
            ),
            (
                "committed_trace",
                [
                    LineString(
                        [
                            (r.easting, r.northing, r.rl_m),
                            (r.end_easting, r.end_northing, r.end_elevation_m),
                        ]
                    )
                    for r in committed.itertuples()
                ],
            ),
        ):
            gpd.GeoDataFrame(committed, geometry=geometries, crs=crs).to_file(  # ty: ignore[no-matching-overload]
                package, layer=table, driver="GPKG"
            )
    sample_rows = []
    for sample_id, frame in chemistry.groupby("sample_id"):
        first = frame.iloc[0]
        lab = frame[frame.method == "laboratory"]
        field = frame[frame.method == "pxrf"]
        sample_rows.append(
            {
                "sample_id": sample_id,
                "population": first.population,
                "laboratory_elements": ", ".join(lab.element),
                "anomalous_elements": ", ".join(lab.loc[lab.anomalous, "element"]),
                "laboratory_results": "; ".join(
                    f"{r.element}: {r.raw_value} {r.unit}" for r in lab.itertuples()
                ),
                "pxrf_elements": ", ".join(field.element),
                "pxrf_anomalous_elements": ", ".join(field.loc[field.anomalous, "element"]),
                "pxrf_results": "; ".join(
                    f"{r.element}: {r.raw_value} {r.unit}" for r in field.itertuples()
                ),
                "geometry": Point(first.easting, first.northing),
            }
        )
    samples = gpd.GeoDataFrame(pd.DataFrame(sample_rows), geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]
    samples.to_file(package, layer="geochemistry_sample", driver="GPKG")
    layers = []

    def vector(
        name,
        layer,
        geometry,
        color,
        *,
        visible=True,
        group="Drill programme",
        subset=None,
        three_d=False,
        labels=None,
    ):
        kind = {"Point": "marker", "LineString": "line", "Polygon": "fill"}[geometry]
        props = (
            {"color": color, "size": "3.5"}
            if kind == "marker"
            else (
                {"line_color": color, "line_width": "0.65"}
                if kind == "line"
                else {"color": "0,0,0,0", "outline_color": color, "outline_width": "0.4"}
            )
        )
        if layer == "trajectory_samples_3d":
            props["size"] = "0.5"
        layers.append(
            qgis_project.QgzLayer(
                name=name,
                source=f"{package.name}|layername={layer}",
                geometry=geometry,
                symbol=(kind, props),
                group=group,
                visible=visible,
                subset_string=subset,
                epsg=epsg,
                point_3d_style=qgis_project.Point3DStyle(
                    shape="sphere", size_x_m=5, size_y_m=5, size_z_m=5, diffuse_color=color
                )
                if three_d
                else None,
                line_3d_style=qgis_project.Line3DStyle(color=color)
                if layer in {"planned_trace", "modelled_intersections", "committed_trace"}
                else None,
                label_field=labels,
            )
        )

    for stage, color in [("INITIAL", "215,35,45,255"), ("RESERVE", "240,145,25,255")]:
        vector(
            f"{stage.title()} collars (grid azimuth, dip, depth in attributes)",
            "planned_collar",
            "Point",
            color,
            subset=f"\"stage\" = '{stage}'",
            three_d=True,
            labels="drill_hole_id",
        )
        vector(
            f"{stage.title()} hole paths",
            "planned_trace",
            "LineString",
            color,
            subset=f"\"stage\" = '{stage}'",
        )
    if metadata.get("committed_hole_ids"):
        vector(
            "Committed drill collars | recorded design",
            "committed_collar",
            "Point",
            "180,45,170,255",
            labels="drill_hole_id",
            group="Committed drilling",
        )
        vector(
            "Committed drill paths | recorded design",
            "committed_trace",
            "LineString",
            "180,45,170,255",
            group="Committed drilling",
        )
    profile_frames = []
    model_intervals = []
    for row in holes.to_dict("records"):
        profile = profiles[row["candidate_id"]].copy()
        profile["drill_hole_id"], profile["stage"] = row["drill_hole_id"], row["stage"]
        profile_frames.append(profile)
        for volume in volumes:
            spans = intervals(
                profile.downhole_m.to_numpy(),
                profile[volume.name + "_high"].to_numpy(bool),
                step=metadata["settings"]["step_m"],
                end=row["planned_depth_m"],
            )
            for start, end in spans:
                inside = profile.downhole_m.between(start, end)
                model_intervals.append(
                    {
                        "drill_hole_id": row["drill_hole_id"],
                        "model": volume.name,
                        "family": volume.family,
                        "from_m": start,
                        "to_m": end,
                        "downhole_length_m": end - start,
                        "quantity": volume.quantity,
                        "mean_value": float(profile.loc[inside, volume.name + "_value"].mean()),
                        "threshold": volume.threshold,
                        "doi_available": volume.doi_available,
                        "geometry": LineString(
                            [
                                downhole_position(
                                    row["easting"],
                                    row["northing"],
                                    row["rl_m"],
                                    d,
                                    dip_deg=row["dip_deg"],
                                    azimuth_deg=row["azimuth_deg"],
                                )
                                for d in (start, end)
                            ]
                        ),
                    }
                )
    interval_frame = gpd.GeoDataFrame(pd.DataFrame(model_intervals), geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]
    interval_frame.drop(columns="geometry").to_csv(output / "Model_Intersections.csv", index=False)
    interval_frame.to_file(package, layer="modelled_intersections", driver="GPKG")
    vector(
        "Modelled high-response intersections (downhole)",
        "modelled_intersections",
        "LineString",
        "20,185,210,255",
        visible=False,
    )
    profile = pd.concat(profile_frames, ignore_index=True)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        profile,
        geometry=gpd.points_from_xy(profile.easting, profile.northing, profile.elevation_m),
        crs=crs,
    ).to_file(package, layer="trajectory_samples_3d", driver="GPKG")
    vector(
        "Drill trajectories in 3D (5 m stations)",
        "trajectory_samples_3d",
        "Point",
        "230,40,45,255",
        visible=False,
    )
    vector(
        "IP acquired lines", "ip_lines", "LineString", "35,110,200,255", group="Measured coverage"
    )
    vector(
        "Magnetic acquired lines",
        "magnetic_lines",
        "LineString",
        "100,100,100,130",
        group="Measured coverage",
        visible=False,
    )
    vector(
        "Geochemistry - located laboratory / pXRF samples",
        "geochemistry_sample",
        "Point",
        "190,75,210,255",
        group="Geochemistry",
        visible=True,
    )
    vector("Licence boundary", "licence_boundary", "Polygon", "25,25,25,255", group="Context")
    if planning_boundary is not None:
        vector(
            "Drill search area",
            "drill_search_boundary",
            "Polygon",
            "190,70,30,255",
            group="Context",
        )

    records = []
    for volume in volumes:
        mask = volume.valid & (volume.values >= volume.threshold)
        from mining_pipeline.core.drilling.surfaces import supported_surface

        surface = supported_surface(volume)
        path = output / f"{volume.name}_Supported_Target.ply"
        surface.save(path)
        points = volume.centres[mask]
        frame = pd.DataFrame(
            {
                "value": volume.values[mask],
                "threshold": volume.threshold,
                "model": volume.name,
                "doi_available": volume.doi_available,
            }
        )
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            frame, geometry=gpd.points_from_xy(points[:, 0], points[:, 1], points[:, 2]), crs=crs
        ).to_file(package, layer=volume.name + "_target_cells", driver="GPKG")
        vector(
            volume.name + " high supported cells",
            volume.name + "_target_cells",
            "Point",
            "25,130,205,200" if volume.family == "ip" else "155,65,180,180",
            group="3D target cells",
            visible=False,
            three_d=True,
        )
        records.append(
            {
                "path": path,
                "scope": volume.family,
                "label": f"{volume.name}: supported model contour {volume.threshold:.4g}",
                "quantity": "chargeability"
                if volume.family == "ip"
                else "mvi_amplitude"
                if "amplitude" in volume.quantity
                else "susceptibility",
                "percentile": metadata["settings"]["target_percentile"],
                "level": volume.threshold,
                "level_kind": "percentile",
                "parts": [],
                "render_method": str(surface.field_data["render_method"][0]),
                "doi_constrained_fraction": 1.0 if volume.doi_available else None,
            }
        )
    all_bounds = np.vstack([v.centres[v.valid, :2] for v in volumes])
    lower, upper = all_bounds.min(0) - 150, all_bounds.max(0) + 150
    extent = (*lower, *upper)
    terrain_copy = output / "Terrain.tif"
    with rasterio.open(terrain_path) as source:
        if source.crs.to_epsg() != epsg:
            from rasterio.vrt import WarpedVRT

            with WarpedVRT(source, crs=crs) as warped:
                window = (
                    from_bounds(*extent, transform=warped.transform).round_offsets().round_lengths()
                )
                arr = warped.read(1, window=window, masked=True)
                profile_raster = warped.profile.copy()
                affine = window_transform(window, warped.transform)
        else:
            window = (
                from_bounds(*extent, transform=source.transform).round_offsets().round_lengths()
            )
            arr = source.read(1, window=window, masked=True)
            profile_raster = source.profile.copy()
            affine = window_transform(window, source.transform)
        profile_raster.update(
            driver="GTiff",
            height=arr.shape[0],
            width=arr.shape[1],
            count=1,
            transform=affine,
            compress="deflate",
            tiled=True,
        )
        with rasterio.open(terrain_copy, "w", **profile_raster) as dst:
            dst.write(arr.filled(profile_raster.get("nodata") or -9999), 1)
    import shutil

    for index, (name, source_path) in enumerate(context_rasters):
        target = output / source_path.name
        shutil.copy2(source_path, target)
        with rasterio.open(target) as dataset:
            if dataset.crs.to_epsg() != epsg:
                raise ValueError(f"context raster {source_path} has a different CRS")
            values = dataset.read(1, masked=True).compressed()
        lower_value, upper_value = np.percentile(values, [2, 98])
        layers.append(
            qgis_project.QgzLayer(
                name=name,
                source=target.name,
                geometry="Raster",
                provider="gdal",
                group="Geophysical maps",
                visible=index == 0,
                raster_style=qgis_project.pseudocolor_style(
                    float(lower_value), float(upper_value), ramp="spectral"
                ),
            )
        )
    lo, hi = np.percentile(arr.compressed(), [2, 98])
    layers.append(
        qgis_project.QgzLayer(
            name="Terrain",
            source=terrain_copy.name,
            geometry="Raster",
            provider="gdal",
            group="Context",
            visible=False,
            raster_style=qgis_project.gray_style(float(lo), float(hi)),
        )
    )
    focus = np.vstack((holes[["easting", "northing"]], holes[["end_easting", "end_northing"]]))
    low, high = focus.min(0) - 350, focus.max(0) + 350
    project = output / "Drill_Programme.qgz"
    qgis_project.write_layered_qgz(
        project,
        epsg=epsg,
        title=metadata["project"] + " - drill programme",
        layers=layers,
        initial_extent=qgis_project.QgzExtent(*low, *high),
        terrain_layer_name="Terrain",
        terrain_exaggeration=1,
        terrain_view_name="Planned holes and model cells",
    )
    holes_scene = []
    for r in holes.itertuples():
        holes_scene.append(
            {
                "id": r.drill_hole_id,
                "label": f"{r.drill_hole_id} {r.stage} {r.planned_depth_m:.0f}m / {r.dip_deg:.0f}deg",
                "title": f"E {r.easting:.0f}, N {r.northing:.0f}; grid az {r.azimuth_deg:.0f}; dip {r.dip_deg:.0f}; {r.rig} {r.core_size}; {r.target_rationale}",
                "e": r.easting,
                "n": r.northing,
                "z": r.rl_m,
                "e1": r.end_easting,
                "n1": r.end_northing,
                "z1": r.end_elevation_m,
                "depth_m": r.planned_depth_m,
                "kind": "proposed",
                "stage": r.stage,
                "azimuth_deg": r.azimuth_deg,
                "dip_deg": r.dip_deg,
                "rig": r.rig,
                "core_size": r.core_size,
                "source_model": r.source_model,
                "target_intercept_from_m": r.target_intercept_from_m,
                "target_intercept_to_m": r.target_intercept_to_m,
                "path_basis": "Straight planned trajectory; downhole deviation not measured",
                "elevation_basis": "Common input DEM; proposed collar, not surveyed RL",
            }
        )
    overlay = {
        "name": "IP acquired lines",
        "title": "Actual acquired profile geometry",
        "classes": [
            {"key": "ip", "label": "IP profile", "colour": [0.1, 0.4, 0.9], "count": len(ip_lines)}
        ],
        "rings": [],
    }
    for row in ip_lines.itertuples():
        overlay["rings"].append(
            {
                "cls": "ip",
                "pts": [[float(x), float(y)] for x, y, *_ in row.geometry.coords],
                "label": str(row.line_id),
                "title": str(row.line_id),
            }
        )
    # A muted terrain image keeps the drill paths legible above the evidence volumes.
    rgb = np.tile(np.array([210, 221, 207], dtype=np.uint8), (192, 192, 1))
    notes = [
        f"{metadata['settings']['initial_holes']} initial holes: {metadata['initial_metres']:.0f} m; reserves: {metadata['reserve_metres']:.0f} m. Grid bearings; negative dip below horizontal.",
        f"These are selected high model cells after support filters, not ore shells. IP requires both DOI indices <= {metadata['settings']['doi_threshold']:g} and proximity to an acquired line. MVI has no vector DOI.",
        "Magnetic elevations were shifted into the IP/DEM reference. Proposed trajectories are straight; downhole deviation and field collar elevations remain unmeasured.",
    ]
    no_lab = int((holes.local_lab_samples == 0).sum())
    notes.append(
        f"{no_lab} of {len(holes)} proposed holes have no local laboratory sample within the configured radius. These are geophysical exploration tests."
    )
    with_pxrf = int((holes.local_pxrf_samples > 0).sum())
    if with_pxrf:
        notes.append(
            f"{with_pxrf} of {len(holes)} proposed holes have pXRF field-screening samples within that radius. pXRF is support evidence: counted per hole, screened against its own field fence, and kept out of the score."
        )
    from mining_pipeline.products.magnetic_atlas import raster_drape
    from mining_pipeline.products.target_scene import _marker_rings

    drapes = [
        (name, *raster_drape(source_path))
        for name, source_path in context_rasters
        if "magnetic" in name.casefold()
    ]
    analytical_extent = samples.total_bounds
    overview_extent = (
        min(extent[0], analytical_extent[0]) - 100,
        min(extent[1], analytical_extent[1]) - 100,
        max(extent[2], analytical_extent[2]) + 100,
        max(extent[3], analytical_extent[3]) + 100,
    )
    drapes.append(("Regional geochemistry coverage (zoom out / pan)", rgb, overview_extent))
    chemistry_overlay = {
        "name": "Located geochemistry samples",
        "title": "Laboratory and pXRF stations; no extrapolation into the drill area",
        "classes": [
            {
                "key": "geochem",
                "label": "Located analytical sample",
                "colour": [0.8, 0.2, 0.7],
                "count": len(samples),
            }
        ],
        "rings": _marker_rings(samples, key="geochem", label_column=None, title_column=None),
    }
    bodies.write_scene_html(
        output,
        "Drill",
        project_name=metadata["project"],
        run_id="integrated",
        epsg=epsg,
        bodies=records,
        surface_rgb=rgb,
        surface_extent=extent,
        surface_elevation_m=float(np.nanmedian(terrain(focus[:, 0], focus[:, 1]))),
        boundary=boundary,
        status="EXPLORATION PROPOSAL",
        overlays=[overlay, chemistry_overlay],
        drillholes=holes_scene,
        terrain_of=terrain,
        terrain_name="common DEM reference",
        filename="Drill_Programme_3D.html",
        method="integrated",
        scene_notes=notes,
        context_drapes=drapes,
        surface_name="Terrain (neutral)",
        terrain_cells=384,
        initial_focus=np.vstack(
            (
                holes[["easting", "northing", "rl_m"]].to_numpy(float),
                holes[["end_easting", "end_northing", "end_elevation_m"]].to_numpy(float),
            )
        ),
    )
    images = _sections(output, holes, profiles, volumes)
    columns = [
        "drill_hole_id",
        "stage",
        "easting",
        "northing",
        "azimuth_deg",
        "azimuth_true_deg",
        "dip_deg",
        "planned_depth_m",
        "vertical_drop_m",
        "rig",
        "core_size",
    ]
    table = (
        holes[columns]
        .round(1)
        .rename(
            columns={
                "drill_hole_id": "Hole",
                "stage": "Stage",
                "easting": "Easting (m)",
                "northing": "Northing (m)",
                "azimuth_deg": "Grid azimuth (deg)",
                "azimuth_true_deg": "True azimuth (deg)",
                "dip_deg": "Dip (deg)",
                "planned_depth_m": "Downhole length (m)",
                "vertical_drop_m": "Vertical drop (m)",
                "rig": "Rig",
                "core_size": "Core",
            }
        )
        .to_html(index=False, border=0)
    )
    limits = metadata["limits"] + metadata["equipment"]["operational_limits"]
    limits += [
        f"Model excluded from ranking: {item['model']}: {item['reason']}"
        for item in metadata.get("excluded_models", [])
    ]
    context_table = (
        "<h2>Mapped surface context at drill aims</h2><p>These are surface-map annotations, not subsurface observations. "
        "No additional independent score is assigned. Original details are in Drill_Surface_Context.csv.</p>"
        + pd.DataFrame(metadata["surface_context"])[
            [
                "drill_hole_id",
                "source",
                "relation",
                "nearest_distance_m",
                "matched_features",
                "attributes",
            ]
        ]
        .round(1)
        .to_html(index=False, border=0)
        if metadata.get("surface_context")
        else ""
    )
    sections = "".join(
        f'<section><h2>{html.escape(row.drill_hole_id)} - {row.stage}</h2><p>{html.escape(row.target_rationale)}</p><p>Nearest located analytical sample: {html.escape(row.nearest_sample_id)}, {row.nearest_sample_distance_m:,.0f} m from the aim point. Local laboratory samples: {row.local_lab_samples}. Local pXRF screening samples: {row.local_pxrf_samples} ({row.anomalous_pxrf_samples} above the pXRF field fence; support evidence, not scored). Modelled primary interval: {row.target_intercept_from_m:.0f}-{row.target_intercept_to_m:.0f} m downhole.</p><p>Inclination basis: {html.escape(row.inclination_basis)}. Sensitivity check: {row.perturbation_hits}/{row.perturbation_cases} tested trajectories still intersect the supported target; shortest tested intersection {row.perturbation_min_intersection_m:.0f} m. Tests vary one factor at a time: collar +/-25 m, bearing +/-10 degrees, inclination +/-5 degrees. This fraction is not a probability.</p><img src="{image}" alt="Model profile along proposed hole"></section>'
        for row, image in zip(holes.itertuples(), images, strict=True)
    )
    model_table = (
        pd.DataFrame(metadata["model_thresholds"])
        .rename(
            columns={
                "name": "Model",
                "family": "Evidence family",
                "quantity": "Quantity",
                "threshold": "Target threshold",
                "supported_cells": "Supported cells",
                "doi_available": "DOI available",
                "doi_threshold": "DOI cutoff",
                "normalized_rms": "Normalized data misfit",
            }
        )
        .round(4)
        .to_html(index=False, border=0, na_rep="Not estimated")
    )
    document = f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>{html.escape(metadata["project"])} drill programme</title>
<style>body{{font:16px/1.5 system-ui;margin:40px auto;max-width:1250px;color:#213142;padding:0 25px}}h1,h2{{color:#123b57}}table{{border-collapse:collapse;width:100%;font-size:13px}}th,td{{padding:9px;border-bottom:1px solid #ccd7df;text-align:left}}th{{background:#eaf1f6}}img{{max-width:100%}}section{{margin:38px 0}}a{{color:#0064aa}}.note{{padding:18px;background:#f1f5f8}}</style>
<h1>{html.escape(metadata["project"])}: proposed drill programme</h1><p>{int((holes.stage == "INITIAL").sum())} initial holes ranked after evaluating located geochemistry and supported magnetic / IP models. {metadata["initial_metres"]:.0f} m initial drilling; {metadata["reserve_metres"]:.0f} m in reserves.</p><p><b>{no_lab} of {len(holes)} proposed holes have no local laboratory sample within {metadata["settings"]["geochemistry_radius_m"]:g} m.</b> The supplied geochemistry was ingested; distant samples do not establish local metal content. {with_pxrf} of {len(holes)} have pXRF field-screening samples within that radius; pXRF is reported per hole and does not enter the score.</p>
<p><a href="Drill_Programme_3D.html">Open interactive 3D view</a> · <a href="Drill_Programme.qgz">QGIS project</a> · <a href="Drill_Collars.csv">Collar table</a> · <a href="Drill_Programme.json">Inputs and search settings</a></p>
<div class="note">EPSG:{epsg}. Azimuth is clockwise from grid north; a separate true-bearing column includes meridian convergence. Dip is negative below horizontal. Planned depth is downhole length; vertical drop is shown separately. Collars are proposed metre-rounded locations on the DEM, not surveyed pegs. Modelled intersections are geophysical contrasts, not confirmed mineralisation or true widths.</div>{table}
<p>The score orders this exploration search only. Magnetic scalar and vector models count as one evidence family; laboratory and pXRF results at the same sample are not independent confirmations. A missing local sample is a data gap, not negative geochemistry. Reserves are alternatives after reviewing initial drilling, not an automatic extra commitment.</p>
<h2>Evidence used</h2><p>{chemistry.sample_id.nunique()} located analytical samples, including {chemistry.loc[chemistry.method == "laboratory", "sample_id"].nunique()} with laboratory results and {chemistry.loc[chemistry.method == "pxrf", "sample_id"].nunique()} with pXRF field-screening results. {metadata.get("verified_magnetic_sources", 0)} magnetic campaign source files and {metadata.get("verified_ip_sources", 0)} IP campaign source files verified against their processing records. Target thresholds are the configured {metadata["settings"]["target_percentile"]:g}th percentile of supported model cells; they are geophysical thresholds, not assay cutoffs.</p>{model_table}
{sections}{context_table}<h2>Model and operational limits</h2><ul>{"".join("<li>" + html.escape(t) + "</li>" for t in limits)}</ul>
<p>Planning reference: <a href="https://www.seequent.com/drillhole-planning-tips-for-determining-collar-elevation-and-target-depth-of-large-scale-drilling-campaigns/">Seequent collar elevation and target-depth workflow</a>. Reporting conventions: <a href="https://www.jorc.org/docs/JORC_code_2012.pdf">JORC 2012 Table 1</a>; this programme is not a Mineral Resource statement.</p></html>"""
    (output / "Drill_Programme.html").write_text(document, encoding="utf-8")
    from mining_pipeline.products.drill_report import write_report

    write_report(output, holes=holes, metadata=metadata, images=images)
