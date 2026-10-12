"""Deliver a drill programme as portable QGIS, WebGL and a readable collar report."""

from __future__ import annotations

import html
import json
from pathlib import Path

import numpy as np
import pandas as pd

from mining_pipeline.core.magnetics import bodies
from mining_pipeline.products import color_ramps, magnetic_scene, qgis_project
from mining_pipeline.products.scientific_report import (
    pxrf_scoring_description,
    surface_chemistry_description,
)


def _model_asset_stem(index, volume):
    stem = bodies._safe_token(volume.name)[:64] or "Model"
    return f"{index:02d}_{stem}"


def _qualified_model_name(index, volume):
    return f"{_model_asset_stem(index, volume)}_Qualified_Model.vtu"


def _supported_surface_name(index, volume):
    return f"{_model_asset_stem(index, volume)}_Supported_Target.ply"


def _write_qualified_model(path, volume):
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    qualified = volume.mesh.copy(deep=True)
    qualified.cell_data["planning_supported"] = np.asarray(volume.valid, dtype=np.uint8)
    qualified.cell_data["source_cell_ordinal"] = np.arange(qualified.n_cells, dtype=np.int64)
    for name, mask in (volume.support_masks or {}).items():
        qualified.cell_data["support_" + name] = np.asarray(mask, dtype=np.uint8)
    qualified.field_data["scientific_metadata_json"] = [
        json.dumps(volume.scientific_metadata or {}, sort_keys=True, allow_nan=False)
    ]
    qualified.field_data["model_qualification_json"] = [
        json.dumps(volume.qualification or {}, sort_keys=True, allow_nan=False)
    ]
    qualified.field_data["coordinate_state"] = ["processed"]
    qualified.save(path)
    return {"path": path.name, "sha256": sha256_file(path), "coordinate_state": "processed"}


def _write_terrain_crop(path, terrain_path, extent, *, epsg):
    from contextlib import ExitStack

    import rasterio
    from rasterio.vrt import WarpedVRT
    from rasterio.windows import Window, from_bounds

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.spatial import raster_writers

    with ExitStack() as stack:
        source = stack.enter_context(rasterio.open(terrain_path))
        if source.crs is None:
            raise ValueError("drill programme terrain requires a declared source CRS")
        view = source
        if source.crs != rasterio.crs.CRS.from_epsg(epsg):
            masked_source = stack.enter_context(raster_writers.warp_source(source))
            view = stack.enter_context(WarpedVRT(masked_source, crs=f"EPSG:{epsg}", add_alpha=True))
        requested = from_bounds(*extent, transform=view.transform)
        left, top = np.floor([requested.col_off, requested.row_off]).astype(int)
        right, bottom = np.ceil(
            [requested.col_off + requested.width, requested.row_off + requested.height]
        ).astype(int)
        window = Window.from_slices((top, bottom), (left, right), boundless=True).intersection(
            Window.from_slices((0, view.height), (0, view.width))
        )
        data = np.ma.masked_invalid(view.read(1, window=window, masked=True))
        if view is not source:
            data = np.ma.array(
                data, mask=np.ma.getmaskarray(data) | (view.read(view.count, window=window) == 0)
            )
        profile = dict(
            view.profile,
            driver="GTiff",
            count=1,
            width=data.shape[1],
            height=data.shape[0],
            transform=view.window_transform(window),
            compress="deflate",
            tiled=True,
            blockxsize=512,
            blockysize=512,
        )
        with rasterio.open(path, "w", **profile) as destination:
            raster_writers.copy_metadata(source, destination, indexes=[1], grid_changed=True)
            raster_writers.write_masked(destination, data)
            destination.update_tags(
                source_component_sha256=json.dumps(
                    {str(component): sha256_file(Path(component)) for component in source.files},
                    sort_keys=True,
                )
            )
        return data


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
    context_vectors=(),
    model_scenes=(),
    context_tables=(),
    native_models=(),
    planning_boundary=None,
    previous_profile_artifacts=(),
):
    import geopandas as gpd
    from shapely.geometry import LineString, Point

    from mining_pipeline.core.drilling.drillholes import downhole_position
    from mining_pipeline.core.drilling.planning import intervals

    epsg = metadata["epsg"]
    crs = f"EPSG:{epsg}"
    conceptual = metadata.get("planning_mode") == "conceptual_surface"
    if conceptual and volumes:
        raise ValueError("conceptual surface proposals cannot contain subsurface model forecasts")
    if conceptual and (
        metadata.get("readiness") != "HOLD"
        or not holes.readiness.eq("HOLD").all()
        or not holes.decision_use.eq("diagnostic_only").all()
        or holes.rl_m.notna().any()
        or holes.end_elevation_m.notna().any()
    ):
        raise ValueError(
            "conceptual surface proposals require HOLD, diagnostic use and unknown actual RL"
        )
    collar_z = "display_rl_m" if conceptual else "rl_m"
    end_z = "display_end_elevation_m" if conceptual else "end_elevation_m"
    expected_surfaces = {_supported_surface_name(index, v) for index, v in enumerate(volumes, 1)}
    for stale in output.glob("*_Supported_Target.ply"):
        if stale.name not in expected_surfaces:
            stale.unlink()
    expected_models = {_qualified_model_name(index, v) for index, v in enumerate(volumes, 1)}
    for stale in output.glob("*_Qualified_Model.vtu"):
        if stale.name not in expected_models:
            stale.unlink()
    profile_suffixes = (
        ("Model_Profile.csv",) if conceptual else ("Model_Profile.csv", "Profile.png")
    )
    expected_profiles = {
        f"{hole}_{suffix}" for hole in holes.drill_hole_id for suffix in profile_suffixes
    }
    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.datasets.run_artifacts import require_regular_file_under

    for artifact in previous_profile_artifacts:
        stale = output / artifact["path"]
        if stale.name not in expected_profiles and stale.is_file():
            stale = require_regular_file_under(output, stale, description="owned drill profile")
            if sha256_file(stale) == artifact["sha256"]:
                stale.unlink()
    package = output / "Drill_Programme.gpkg"
    if package.exists():
        package.unlink()
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        holes,
        geometry=[
            Point(r.easting, r.northing) if conceptual else Point(r.easting, r.northing, r.rl_m)
            for r in holes.itertuples()
        ],
        crs=crs,
    )
    traces = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        holes,
        geometry=[
            LineString(
                [
                    (r.easting, r.northing) if conceptual else (r.easting, r.northing, r.rl_m),
                    (r.end_easting, r.end_northing)
                    if conceptual
                    else (r.end_easting, r.end_northing, r.end_elevation_m),
                ]
            )
            for r in holes.itertuples()
        ],
        crs=crs,
    )
    collars.to_file(package, layer="planned_collar", driver="GPKG")
    traces.to_file(package, layer="planned_trace", driver="GPKG")
    if conceptual:
        # Unknown survey elevations stay absent from authoritative proposal geometry.
        # A separately named layer supplies finite terrain-relative display coordinates.
        for name, geometry in (
            (
                "conceptual_display_collar",
                [Point(r.easting, r.northing, r.display_rl_m) for r in holes.itertuples()],
            ),
            (
                "conceptual_display_trace",
                [
                    LineString(
                        [
                            (r.easting, r.northing, r.display_rl_m),
                            (r.end_easting, r.end_northing, r.display_end_elevation_m),
                        ]
                    )
                    for r in holes.itertuples()
                ],
            ),
        ):
            gpd.GeoDataFrame(holes, geometry=geometry, crs=crs).to_file(  # ty: ignore[no-matching-overload]
                package, layer=name, driver="GPKG"
            )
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
        visible_in_3d=None,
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
                visible_in_3d=visible_in_3d,
                subset_string=subset,
                epsg=epsg,
                point_3d_style=qgis_project.Point3DStyle(
                    shape="sphere",
                    size_x_m=5,
                    size_y_m=5,
                    size_z_m=5,
                    ambient_color=color,
                    diffuse_color=color,
                )
                if three_d
                else None,
                line_3d_style=qgis_project.Line3DStyle(color=color)
                if layer
                in {
                    "conceptual_display_trace",
                    "modelled_intersections",
                    "committed_trace",
                    *([] if conceptual else ["planned_trace"]),
                }
                else None,
                label_field=labels,
            )
        )

    for stage, color in [("INITIAL", "215,35,45,255"), ("RESERVE", "240,145,25,255")]:
        vector(
            f"{stage.title()} conditional scout collars | HOLD; actual RL unknown"
            if conceptual
            else f"{stage.title()} collars (grid azimuth, dip, depth in attributes)",
            "planned_collar",
            "Point",
            color,
            subset=f"\"stage\" = '{stage}'",
            three_d=not conceptual,
            labels="drill_hole_id",
        )
        vector(
            f"{stage.title()} conditional scout paths | design assumption; HOLD"
            if conceptual
            else f"{stage.title()} hole paths",
            "planned_trace",
            "LineString",
            color,
            subset=f"\"stage\" = '{stage}'",
        )
    if conceptual:
        vector(
            "Terrain-relative display collars | scenario only; HOLD; actual RL unknown",
            "conceptual_display_collar",
            "Point",
            "215,35,45,255",
            group="Conditional scout display",
            three_d=True,
            labels="drill_hole_id",
            visible=False,
            visible_in_3d=True,
        )
        vector(
            "Terrain-relative display paths | design assumption; HOLD",
            "conceptual_display_trace",
            "LineString",
            "215,35,45,255",
            group="Conditional scout display",
            visible=False,
            visible_in_3d=True,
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
    interval_frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.DataFrame(
            model_intervals,
            columns=[
                "drill_hole_id",
                "model",
                "family",
                "from_m",
                "to_m",
                "downhole_length_m",
                "quantity",
                "mean_value",
                "threshold",
                "doi_available",
                "geometry",
            ],
        ),
        geometry="geometry",
        crs=crs,
    )
    interval_frame.drop(columns="geometry").to_csv(output / "Model_Intersections.csv", index=False)
    if not conceptual:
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
        "Terrain-relative trajectory stations | design assumption; HOLD"
        if conceptual
        else "Drill trajectories in 3D (5 m stations)",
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
    for volume_index, volume in enumerate(volumes, 1):
        mask = volume.valid & (volume.values >= volume.threshold)
        from mining_pipeline.core.drilling.surfaces import supported_surface

        surface = supported_surface(volume)
        path = output / _supported_surface_name(volume_index, volume)
        surface.save(path)
        authority = _write_qualified_model(
            output / _qualified_model_name(volume_index, volume), volume
        )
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
                "qualification": volume.qualification,
                "scientific_metadata": volume.scientific_metadata,
                "unit": volume.unit,
                "crs_epsg": epsg,
                "authoritative_vtu": authority,
                "quantity_field": volume.quantity,
                "elevation_shift_m": 0,
                "source_elevation_shift_m": (volume.scientific_metadata or {}).get(
                    "elevation_shift_m"
                ),
                "native_support": (volume.scientific_metadata or {}).get("native_support"),
                **(volume.qualification or {}),
            }
        )
    all_bounds = (
        np.vstack([v.centres[v.valid, :2] for v in volumes])
        if volumes
        else np.vstack((holes[["easting", "northing"]], holes[["end_easting", "end_northing"]]))
    )
    lower, upper = all_bounds.min(0) - 150, all_bounds.max(0) + 150
    extent = (*lower, *upper)
    terrain_copy = output / "Terrain.tif"
    arr = _write_terrain_crop(terrain_copy, terrain_path, extent, epsg=epsg)
    from mining_pipeline.products import scene_surfaces

    context_layers, context_surfaces, raster_evidence = scene_surfaces.context_rasters(
        output, context_rasters, epsg=epsg
    )
    vector_package = output / "Context_Vectors.gpkg"
    if vector_package.is_file():
        vector_package.unlink()
    vector_layers, context_overlays, vector_evidence = scene_surfaces.context_vectors(
        output, context_vectors, epsg=epsg
    )
    context_models, model_evidence = scene_surfaces.context_models(output, model_scenes, epsg=epsg)
    from mining_pipeline.products.context_tables import (
        deliver_context_tables,
        deliver_native_models,
        evidence_registry,
    )

    table_layers, table_evidence = deliver_context_tables(output, context_tables)
    native_layers, native_evidence = deliver_native_models(output, native_models)
    layers.extend([*context_layers, *vector_layers, *table_layers, *native_layers])
    from mining_pipeline.core.datasets.atomic import atomic_bytes

    atomic_bytes(
        output / "Context_Evidence.json",
        json.dumps(
            {
                "rasters": raster_evidence,
                "vectors": vector_evidence,
                "model_scenes": model_evidence,
                "context_tables": table_evidence,
                "native_models": native_evidence,
            },
            ensure_ascii=False,
            allow_nan=False,
            indent=2,
        ).encode("utf8"),
    )
    registry = evidence_registry(output)
    if registry is not None:
        layers.append(registry)
    lo, hi = color_ramps.stretch_limits(arr.compressed(), "elevation")
    import rasterio

    with rasterio.open(terrain_copy) as reference:
        display_center_z_m = float((lo + hi) / 2 * reference.scales[0] + reference.offsets[0])
    layers.append(
        qgis_project.QgzLayer(
            name="Terrain",
            source=terrain_copy.name,
            geometry="Raster",
            provider="gdal",
            group="Context",
            visible=False,
            visible_in_3d=True,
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
        terrain_view_center_z_m=display_center_z_m,
        terrain_view_name="Conditional scouts | terrain-relative scenario; HOLD"
        if conceptual
        else "Planned holes and model cells",
    )
    if context_models:
        from mining_pipeline.products.qgis_merge import add_group

        add_group(project, output / "Model_Surfaces.qgz")
    holes_scene = []
    for r in holes.itertuples():
        holes_scene.append(
            {
                "id": r.drill_hole_id,
                "label": f"{r.drill_hole_id} {'HOLD ' if conceptual else ''}{r.stage} {r.planned_depth_m:.0f}m / {r.dip_deg:.0f}deg",
                "title": f"E {r.easting:.0f}, N {r.northing:.0f}; grid az {r.azimuth_deg:.0f}; dip {r.dip_deg:.0f}; {r.rig} {r.core_size}; {r.target_rationale}. {surface_chemistry_description(r)}",
                "e": r.easting,
                "n": r.northing,
                "z": getattr(r, collar_z),
                "e1": r.end_easting,
                "n1": r.end_northing,
                "z1": getattr(r, end_z),
                "depth_m": r.planned_depth_m,
                "kind": "proposed",
                "stage": r.stage,
                "azimuth_deg": r.azimuth_deg,
                "dip_deg": r.dip_deg,
                "rig": r.rig,
                "core_size": r.core_size,
                "source_model": r.source_model,
                "target_intercept_from_m": None if conceptual else r.target_intercept_from_m,
                "target_intercept_to_m": None if conceptual else r.target_intercept_to_m,
                "path_basis": "Straight planned trajectory; downhole deviation not measured",
                "elevation_basis": getattr(r, "terrain_basis", "Terrain-relative display scenario")
                + "; actual collar RL and vertical datum unknown"
                if conceptual
                else "Common input DEM; proposed collar, not surveyed RL",
                "surface_contribution": getattr(r, "surface_contribution", None),
                "local_pxrf_samples": r.local_pxrf_samples,
                "anomalous_pxrf_samples": r.anomalous_pxrf_samples,
                **(
                    {
                        "planning_mode": "conceptual_surface",
                        "readiness": "HOLD",
                        "role": "design_assumption",
                        "decision_use": "diagnostic_only",
                        "evidence_status": "FIELD_SCREENING_ONLY",
                        "actual_rl_m": None,
                        "display_rl_m": r.display_rl_m,
                        "display_end_elevation_m": r.display_end_elevation_m,
                        "qualification": {
                            "readiness": "HOLD",
                            "decision_use": "diagnostic_only",
                            "prerequisites": metadata.get("readiness_gates", []),
                            "design_assumptions": getattr(r, "design_assumptions", None),
                            "subsurface_intercepts": "unavailable; no qualified subsurface model",
                        },
                        "scientific_metadata": {
                            "elevation_role": "design_assumption",
                            "vertical_datum": "unknown",
                            "surveyed_rl_m": None,
                            "terrain_basis": getattr(r, "terrain_basis", "unrecorded"),
                        },
                    }
                    if conceptual
                    else {}
                ),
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
        f"{int(holes.stage.eq('INITIAL').sum())} initial holes: {metadata['initial_metres']:.0f} m; reserves: {metadata['reserve_metres']:.0f} m. Grid bearings; negative dip below horizontal.",
        f"These are selected high model cells after support filters, not ore shells. IP requires both DOI indices <= {metadata['settings']['doi_threshold']:g} and proximity to an acquired line. MVI has no vector DOI.",
        "Elevation convention: "
        + str(
            metadata.get(
                "elevation_convention", "Source transforms retained; vertical datum unverified"
            )
        )
        + ". Proposed trajectories are straight; downhole deviation and field collar elevations remain unmeasured.",
    ]
    if conceptual:
        notes = [
            f"HOLD: {len(holes)} conditional surface scout concepts; {metadata['initial_metres']:.0f} m initial scenario and {metadata['reserve_metres']:.0f} m reserve scenario. No drill execution is authorized by this calculation.",
            "Surface field screening supports diagnostic site selection. No qualified subsurface model, predicted mineralized interval, target interception or assay grade is available.",
            "Actual collar RL, vertical datum and measured downhole path are unknown. The displayed finite elevations, bearings, dips and lengths are design assumptions; terrain-relative geometry is a display scenario.",
            *metadata.get("readiness_gates", []),
        ]
    no_lab = int((holes.local_lab_samples == 0).sum())
    notes.append(
        f"{no_lab} of {len(holes)} proposed holes have no local laboratory sample within the configured radius. "
        + ("Readiness remains HOLD." if conceptual else "These are geophysical exploration tests.")
    )
    with_pxrf = int((holes.local_pxrf_samples > 0).sum())
    pxrf_policy = pxrf_scoring_description(metadata)
    notes.append(pxrf_policy)
    if with_pxrf:
        notes.append(
            f"{with_pxrf} of {len(holes)} proposed holes have pXRF field-screening samples within that radius. Counts and pXRF field-fence anomalies are reported separately from the recorded utility contribution."
        )
    from mining_pipeline.products.target_scene import _marker_rings

    drapes = []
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
    scene_path = magnetic_scene.write_scene_html(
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
        status="HOLD | CONDITIONAL SURFACE SCOUT CONCEPTS"
        if conceptual
        else "EXPLORATION PROPOSAL",
        overlays=[overlay, chemistry_overlay, *context_overlays],
        drillholes=holes_scene,
        terrain_of=terrain,
        terrain_name="Terrain-relative display scenario | sensor and vertical datum unknown"
        if conceptual
        else "registered terrain reference | datum as declared",
        filename="Drill_Programme_3D.html",
        method="integrated",
        scene_notes=notes,
        context_drapes=drapes,
        surface_name="Terrain (neutral)",
        terrain_cells=384,
        initial_focus=np.vstack(
            (
                holes[["easting", "northing", collar_z]].to_numpy(float),
                holes[["end_easting", "end_northing", end_z]].to_numpy(float),
            )
        ),
    )
    if context_surfaces or context_models:
        from mining_pipeline.core.datasets.scientific_scene import ScientificScene

        scene = ScientificScene.read(scene_path).payload
        scene["surfaces"].extend(context_surfaces)
        scene["bodies"].extend(context_models)
        local_terrain = scene.get("terrain")
        if local_terrain is not None:
            xmin, ymin, xmax, ymax = local_terrain["extent"]
            # Remote image footprints add context, never terrain observations.
            # Resampling their union would coarsen the local planning-area grid.
            local_terrain.setdefault("scientific_metadata", {})["display_support"] = {
                "extent": local_terrain["extent"],
                "grid_spacing_m": [
                    (xmax - xmin) / (local_terrain["nx"] - 1),
                    (ymax - ymin) / (local_terrain["ny"] - 1),
                ],
                "grid_spacing_role": "Display sampling interval; original terrain source resolution and valid-cell support remain authoritative",
                "regional_ground_support": "unavailable outside the retained local terrain grid",
                "basis": "Original local terrain grid retained unchanged when adding diagnostic raster or model context",
            }
        if context_surfaces:
            scene["scene_notes"].append(
                "Remote imagery retains its full native footprint and bands in QGIS. The 3D drape is restricted to the original local terrain support; regional ground elevation is unavailable."
            )
        if context_models:
            from mining_pipeline.core.datasets.scientific_scene import decode_display_surface

            coordinates = np.vstack([decode_display_surface(item)[0] for item in context_models])
            for axis, low, high in (
                (0, "emin", "emax"),
                (1, "nmin", "nmax"),
                (2, "zmin", "zmax"),
            ):
                scene["bounds"][low] = min(scene["bounds"][low], float(coordinates[:, axis].min()))
                scene["bounds"][high] = max(
                    scene["bounds"][high], float(coordinates[:, axis].max())
                )
        scene["scene_notes"].extend(
            "Diagnostic 3D context: " + item["name"] + "; excluded from local scout calculations."
            for item in model_evidence
        )
        scene = ScientificScene.from_portable(scene).payload
        from mining_pipeline.products.scene_assets import write_scene_document

        write_scene_document(scene_path, scene)
    images = [None] * len(holes) if conceptual else _sections(output, holes, profiles, volumes)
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
    if conceptual:
        columns += ["readiness", "decision_use"]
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
        f'<section><h2>{html.escape(row.drill_hole_id)} - {row.stage}</h2><p>{html.escape(row.target_rationale)}</p><p>Nearest located analytical sample: {html.escape(row.nearest_sample_id)}, {row.nearest_sample_distance_m:,.0f} m from the aim point. Local laboratory samples: {row.local_lab_samples}. Local pXRF screening samples: {row.local_pxrf_samples} ({row.anomalous_pxrf_samples} above the pXRF field fence). {html.escape(surface_chemistry_description(row))} Modelled primary interval: {row.target_intercept_from_m:.0f}-{row.target_intercept_to_m:.0f} m downhole.</p><p>Inclination basis: {html.escape(row.inclination_basis)}. Sensitivity check: {row.perturbation_hits}/{row.perturbation_cases} tested trajectories still intersect the supported target; shortest tested intersection {row.perturbation_min_intersection_m:.0f} m. Tests vary one factor at a time: collar +/-25 m, bearing +/-10 degrees, inclination +/-5 degrees. This fraction is not a probability.</p><img src="{image}" alt="Model profile along proposed hole"></section>'
        for row, image in zip(holes.itertuples(), images, strict=True)
    )
    if conceptual:
        sections = "".join(
            f"<section><h2>{html.escape(row.drill_hole_id)} - HOLD | {row.stage}</h2>"
            f"<p>{html.escape(row.target_rationale)}</p>"
            f"<p>Actual collar RL: unavailable; vertical datum unknown. Terrain-relative display collar: {row.display_rl_m:.1f} m, a design scenario only. "
            f"Inclination basis: {html.escape(row.inclination_basis)}. No subsurface interception, mineralized interval or model prognosis is available.</p>"
            f"<p>Local laboratory samples: {row.local_lab_samples}. Local pXRF screening samples: {row.local_pxrf_samples}. "
            f"{html.escape(surface_chemistry_description(row))}</p></section>"
            for row in holes.itertuples()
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
<h1>{html.escape(metadata["project"])}: proposed drill programme</h1><p>{int((holes.stage == "INITIAL").sum())} initial holes ranked after evaluating located geochemistry and supported magnetic / IP models. {metadata["initial_metres"]:.0f} m initial drilling; {metadata["reserve_metres"]:.0f} m in reserves.</p><p><b>{no_lab} of {len(holes)} proposed holes have no local laboratory sample within {metadata["settings"]["geochemistry_radius_m"]:g} m.</b> The supplied geochemistry was ingested; distant samples do not establish local metal content. {with_pxrf} of {len(holes)} have pXRF field-screening samples within that radius.</p><p>{html.escape(pxrf_policy)}</p>
<p><a href="Drill_Programme_3D.html">Open interactive 3D view</a> · <a href="Drill_Programme.qgz">QGIS project</a> · <a href="Drill_Collars.csv">Collar table</a> · <a href="Drill_Programme.json">Inputs and search settings</a></p>
<div class="note">EPSG:{epsg}. Azimuth is clockwise from grid north; a separate true-bearing column includes meridian convergence. Dip is negative below horizontal. Planned depth is downhole length; vertical drop is shown separately. Collars are proposed metre-rounded locations on the DEM, not surveyed pegs. Modelled intersections are geophysical contrasts, not confirmed mineralisation or true widths.</div>{table}
<p>The score orders this exploration search only. Magnetic scalar and vector models count as one evidence family; laboratory and pXRF results at the same sample are not independent confirmations. A missing local sample is a data gap, not negative geochemistry. Reserves are alternatives after reviewing initial drilling, not an automatic extra commitment.</p>
<h2>Evidence used</h2><p>{chemistry.sample_id.nunique()} located analytical samples, including {chemistry.loc[chemistry.method == "laboratory", "sample_id"].nunique()} with laboratory results and {chemistry.loc[chemistry.method == "pxrf", "sample_id"].nunique()} with pXRF field-screening results. {metadata.get("verified_magnetic_sources", 0)} magnetic campaign source files and {metadata.get("verified_ip_sources", 0)} IP campaign source files verified against their processing records. Target thresholds are the configured {metadata["settings"]["target_percentile"]:g}th physical-volume-weighted percentile of supported model cells; they are geophysical thresholds, not assay cutoffs.</p>{model_table}
{sections}{context_table}<h2>Model and operational limits</h2><ul>{"".join("<li>" + html.escape(t) + "</li>" for t in limits)}</ul>
<p>Planning reference: <a href="https://www.seequent.com/drillhole-planning-tips-for-determining-collar-elevation-and-target-depth-of-large-scale-drilling-campaigns/">Seequent collar elevation and target-depth workflow</a>. Reporting conventions: <a href="https://www.jorc.org/docs/JORC_code_2012.pdf">JORC 2012 Table 1</a>; this programme is not a Mineral Resource statement.</p></html>"""
    if conceptual:
        readiness = "".join(
            "<li>" + html.escape(str(gate)) + "</li>"
            for gate in metadata.get("readiness_gates", [])
        )
        document = f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>{html.escape(metadata["project"])} conditional scout concepts</title>
<style>body{{font:16px/1.5 system-ui;margin:40px auto;max-width:1250px;color:#213142;padding:0 25px}}table{{border-collapse:collapse;width:100%;font-size:13px}}th,td{{padding:9px;border-bottom:1px solid #ccd7df;text-align:left}}th{{background:#eaf1f6}}section{{margin:38px 0}}.note{{padding:18px;background:#fff2cf}}</style>
<h1>{html.escape(metadata["project"])}: conditional surface scout concepts</h1><div class="note"><b>HOLD - diagnostic design assumptions.</b> No qualified subsurface model or predicted target interception supports these concepts. Actual collar RL and vertical datum are unavailable. Finite 3D elevations are a separate terrain-relative display scenario. Bearings, dips and planned lengths require field design review.</div>
<p>{metadata["initial_metres"]:.0f} m initial scenario; {metadata["reserve_metres"]:.0f} m reserve scenario. Coordinates EPSG:{epsg}; azimuth clockwise from grid north, dip negative below horizontal, depth measured downhole.</p>
<p><a href="Drill_Programme_3D.html">Interactive WebGL view</a> · <a href="Drill_Programme.qgz">QGIS project</a> · <a href="Drill_Collars.csv">Conditional collar table</a> · <a href="Context_Evidence.json">Source, band and qualification inventory</a></p>{table}
<h2>Readiness prerequisites</h2><ul>{readiness}</ul><h2>Available surface evidence</h2><p>{chemistry.sample_id.nunique()} located analytical stations; {with_pxrf} concepts have nearby pXRF field-screening samples. {no_lab} concepts have no local laboratory sample within the configured radius. Screening concentrations and relative utility are not interval grades or discovery probabilities. Remote sensing, geological maps and field observations are surface context.</p><p>{html.escape(pxrf_policy)}</p>
{sections}{context_table}<h2>Scientific and operational limits</h2><ul>{"".join("<li>" + html.escape(t) + "</li>" for t in limits)}</ul></html>"""
    (output / "Drill_Programme.html").write_text(document, encoding="utf-8")
    return scene_path
