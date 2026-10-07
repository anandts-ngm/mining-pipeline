"""Render saved magnetic numerical models as GIS and body products."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from mining_pipeline.core.body_model_support import body_model_support
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.numerical_inversion import _full_model, _terrain_values
from mining_pipeline.core.output_profile import OutputProfile


def rebuild_scope(directory, frame, geometry, settings, dem):
    """Rebuild presentation products from immutable saved numerical cell models."""
    import pyvista as pv

    from mining_pipeline.core.magnetics.units import vector_products

    metadata = json.loads(
        next(directory.glob("*Inversion_Metadata*.json")).read_text(encoding="utf8")
    )
    scalar = pv.read(next(directory.glob("*Scalar*Model*.vtu")))
    vector = pv.read(next(directory.glob("*MVI*Model*.vtu")))
    if not isinstance(scalar, pv.UnstructuredGrid) or not isinstance(vector, pv.UnstructuredGrid):
        raise ValueError("magnetic models must be unstructured volume meshes")
    if not np.array_equal(scalar.points, vector.points) or not np.array_equal(
        scalar.cells, vector.cells
    ):
        raise ValueError("scalar and vector model meshes differ")
    cell = np.cbrt(np.asarray(scalar.compute_cell_sizes(length=False, area=False)["Volume"]))
    mesh = SimpleNamespace(
        nC=scalar.n_cells,
        cell_centers=scalar.cell_centers().points,
        h_gridded=np.repeat(cell[:, None], 3, axis=1),
        nodes=scalar.points,
        get_containing_cells=scalar.find_containing_cell,
    )
    active = np.isfinite(scalar["susceptibility_si"])
    vectors = np.column_stack([vector[f"magnetization_{axis}_si"][active] for axis in "xyz"])
    inducing = tuple(
        metadata["inducing_field"][key]
        for key in ("amplitude_nt", "inclination_deg", "declination_deg")
    )
    return _write_qgis_products(
        mesh,
        active,
        scalar["susceptibility_si"][active],
        scalar["sensitivity"][active],
        vectors,
        vector["sensitivity"][active],
        frame,
        geometry,
        directory,
        metadata["scope"],
        metadata["depth_core_m"],
        settings,
        dem,
        metadata,
        mvi_products=vector_products(vectors, *inducing),
        inducing_field=inducing,
        doi_index=scalar["doi_index"][active] if "doi_index" in scalar.cell_data else None,
    )


def _write_qgis_products(
    mesh,
    active,
    scalar_model,
    scalar_sensitivity,
    vector,
    vector_sensitivity,
    frame,
    scope_geometry,
    output_dir: Path,
    scope: str,
    depth_core_m: float,
    settings: CampaignSettings,
    dem_path: Path | None,
    context: dict,
    mvi_products: dict | None = None,
    inducing_field: tuple[float, float, float] | None = None,
    doi_index=None,
    model_metadata: dict | None = None,
) -> tuple[Path, ...]:
    if scope_geometry is None or scope_geometry.is_empty:
        scope_geometry = frame.geometry.union_all().convex_hull
    mvi_amplitude = None if vector is None else np.linalg.norm(vector, axis=1)
    outputs = []
    if OutputProfile(settings.output_profile) == OutputProfile.TECHNICAL:
        scalar_full = _full_model(mesh, active, scalar_model)
        mvi_full = None if mvi_amplitude is None else _full_model(mesh, active, mvi_amplitude)
        model_sets = [("Scalar_Susceptibility", scalar_full, "SI")]
        if mvi_full is not None:
            model_sets.append(("MVI_Amplitude", mvi_full, "SI"))
        if mvi_products is not None:
            model_sets.append(
                (
                    "MVI_Parallel",
                    _full_model(mesh, active, mvi_products["parallel_si"]),
                    "SI along field",
                )
            )
            model_sets.append(
                (
                    "MVI_Perpendicular",
                    _full_model(mesh, active, mvi_products["perpendicular_si"]),
                    "SI across field",
                )
            )
        outputs.extend(
            _write_depth_slices(
                mesh,
                model_sets,
                frame,
                scope_geometry,
                output_dir,
                scope,
                settings,
                dem_path,
                context,
            )
        )
        outputs.append(
            _write_voxel_geopackage(
                mesh,
                active,
                scalar_model,
                scalar_sensitivity,
                vector,
                vector_sensitivity,
                frame,
                scope_geometry,
                output_dir / f"{scope}_Inversion_Voxels_v01.gpkg",
                depth_core_m,
                settings,
                dem_path,
                context,
                mvi_products=mvi_products,
                doi_index=doi_index,
            )
        )
    try:
        from mining_pipeline.core.magnetics import bodies

        qualification_metadata = {**context, **(model_metadata or {})}
        if "campaign_status" in context:
            # Current acquisition acceptance survives an independent numerical refresh.
            qualification_metadata["campaign_status"] = context["campaign_status"]
        widths = mesh.h_gridded[active]
        quantities = {"susceptibility": scalar_model}
        if mvi_amplitude is not None:
            quantities = {"mvi_amplitude": mvi_amplitude, **quantities}
        outputs.extend(
            bodies.write_scope_bodies(
                centres=mesh.cell_centers[active],
                widths=widths,
                quantities=quantities,
                output_dir=output_dir,
                scope=scope,
                cell=float(np.median(widths.min(axis=1))),
                epsg=settings.target_epsg,
                max_depth_m=depth_core_m,
                footprint_geometry=scope_geometry,
                footprint_basis="survey coverage of the inversion scope",
                terrain_of=lambda eastings, northings: _terrain_values(
                    np.asarray(eastings, dtype=float),
                    np.asarray(northings, dtype=float),
                    frame,
                    dem_path,
                    settings,
                ),
                sensitivity={
                    **(
                        {"mvi_amplitude": vector_sensitivity}
                        if vector_sensitivity is not None
                        else {}
                    ),
                    "susceptibility": scalar_sensitivity,
                },
                min_sensitivity_percentile=settings.voxel_min_sensitivity_percentile,
                absolute_levels_si=settings.body_absolute_levels_si,
                vector_components=vector,
                inducing_field=inducing_field,
                doi_index={"susceptibility": doi_index} if doi_index is not None else None,
                doi_threshold=float(settings.doi_threshold),
                model_support={
                    quantity: body_model_support(qualification_metadata, quantity)
                    for quantity in quantities
                },
            )
        )
    except (MagneticCampaignError, ValueError, RuntimeError, OSError) as exc:
        # Bodies are a visualisation of the voxel model; their absence must not void the model,
        # and pyvista/VTK report their refusals as ValueError or RuntimeError.
        (output_dir / f"{scope}_Inversion_Bodies_SKIPPED.txt").write_text(
            f"isosurface extraction skipped: {exc}\n", encoding="utf-8"
        )
    return tuple(outputs)


def _write_depth_slices(
    mesh,
    model_sets,
    frame,
    scope_geometry,
    output_dir: Path,
    scope: str,
    settings: CampaignSettings,
    dem_path: Path | None,
    context: dict,
) -> tuple[Path, ...]:
    import rasterio
    import rasterio.features
    from affine import Affine
    from shapely.geometry import mapping

    from mining_pipeline.core.spatial import raster_writers

    cell = max(float(np.min(mesh.h_gridded)), settings.grid_spacing_m)
    xmin, ymin, xmax, ymax = scope_geometry.bounds
    xmin = np.floor(xmin / cell) * cell
    ymin = np.floor(ymin / cell) * cell
    xmax = np.ceil(xmax / cell) * cell
    ymax = np.ceil(ymax / cell) * cell
    width = max(1, int(round((xmax - xmin) / cell)))
    height = max(1, int(round((ymax - ymin) / cell)))
    transform = Affine(cell, 0.0, xmin, 0.0, -cell, ymax)
    eastings = xmin + (np.arange(width) + 0.5) * cell
    northings = ymax - (np.arange(height) + 0.5) * cell
    xx, yy = np.meshgrid(eastings, northings)
    flat_x, flat_y = xx.ravel(), yy.ravel()
    terrain = _terrain_values(flat_x, flat_y, frame, dem_path, settings)
    coverage_mask = rasterio.features.rasterize(
        [(mapping(scope_geometry), 1)],
        out_shape=(height, width),
        transform=transform,
        fill=0,
        dtype="uint8",
    ).astype(bool)
    node_min = mesh.nodes.min(axis=0)
    node_max = mesh.nodes.max(axis=0)
    outputs: list[Path] = []
    for depth in settings.inversion_slice_depths_m:
        points = np.column_stack((flat_x, flat_y, terrain - depth))
        inside = np.isfinite(points).all(axis=1) & np.logical_and(
            points >= node_min, points <= node_max
        ).all(axis=1)
        cell_indices = np.zeros(len(points), dtype=int)
        if inside.any():
            cell_indices[inside] = np.asarray(mesh.get_containing_cells(points[inside])).reshape(-1)
        inside &= (cell_indices >= 0) & (cell_indices < mesh.nC)
        for label, model, unit_label in model_sets:
            values = np.full(len(points), np.nan)
            values[inside] = model[cell_indices[inside]]
            array = values.reshape((height, width)).astype("float32")
            array[~coverage_mask | ~np.isfinite(array)] = -9999.0
            if not np.any(array != -9999.0):
                continue
            destination = output_dir / f"{scope}_{label}_Depth_{int(depth):03d}m_v01.tif"
            destination.unlink(missing_ok=True)
            with tempfile.TemporaryDirectory(dir=output_dir) as temporary:
                plain = Path(temporary) / "slice.tif"
                with rasterio.open(
                    plain,
                    "w",
                    driver="GTiff",
                    width=width,
                    height=height,
                    count=1,
                    dtype="float32",
                    crs=f"EPSG:{settings.target_epsg}",
                    transform=transform,
                    nodata=-9999.0,
                ) as dataset:
                    dataset.write(array, 1)
                    dataset.update_tags(
                        model=label,
                        units=unit_label,
                        depth_below_terrain_m=str(depth),
                        source_model="SimPEG octree inversion",
                        campaign_status=str(context.get("campaign_status", "")),
                    )
                raster_writers.write_cog(
                    plain,
                    destination,
                    compress="DEFLATE",
                    predictor="3",
                    overview_resampling="AVERAGE",
                )
            outputs.append(destination)
    return tuple(outputs)


def _write_voxel_geopackage(
    mesh,
    active,
    scalar_model,
    scalar_sensitivity,
    vector,
    vector_sensitivity,
    frame,
    scope_geometry,
    path: Path,
    depth_core_m: float,
    settings: CampaignSettings,
    dem_path: Path | None,
    context: dict,
    mvi_products: dict | None = None,
    doi_index=None,
) -> Path:
    import geopandas as gpd
    import pandas as pd
    from shapely import contains_xy

    from mining_pipeline.core.spatial import vector_io

    active_indices = np.flatnonzero(active)
    centres = mesh.cell_centers[active]
    widths = mesh.h_gridded[active]
    terrain = _terrain_values(centres[:, 0], centres[:, 1], frame, dem_path, settings)
    depth = terrain - centres[:, 2]
    selected = (
        contains_xy(scope_geometry, centres[:, 0], centres[:, 1])
        & np.isfinite(depth)
        & (depth >= 0.0)
        & (depth <= depth_core_m)
        & np.isfinite(scalar_model)
    )
    values: dict[str, object] = {
        "cell_index": active_indices[selected],
        "easting_m": centres[selected, 0],
        "northing_m": centres[selected, 1],
        "elevation_m": centres[selected, 2],
        "depth_below_terrain_m": depth[selected],
        "cell_dx_m": widths[selected, 0],
        "cell_dy_m": widths[selected, 1],
        "cell_dz_m": widths[selected, 2],
        "susceptibility_si": scalar_model[selected],
        "scalar_sensitivity": scalar_sensitivity[selected],
        "campaign_status": str(context.get("campaign_status", "")),
    }
    values["susceptibility_percentile"] = (
        pd.Series(scalar_model[selected]).rank(method="average", pct=True).to_numpy() * 100.0
    )
    values["scalar_sensitivity_percentile"] = (
        pd.Series(scalar_sensitivity[selected]).rank(method="average", pct=True).to_numpy() * 100.0
    )
    if doi_index is not None:
        values["scalar_doi_index"] = np.asarray(doi_index, dtype=float)[selected]
    if vector is not None and vector_sensitivity is not None:
        amplitude = np.linalg.norm(vector, axis=1)
        values.update(
            {
                "magnetization_x_si": vector[selected, 0],
                "magnetization_y_si": vector[selected, 1],
                "magnetization_z_si": vector[selected, 2],
                "magnetization_amplitude_si": amplitude[selected],
                "mvi_sensitivity": vector_sensitivity[selected],
                "mvi_sensitivity_percentile": (
                    pd.Series(vector_sensitivity[selected])
                    .rank(method="average", pct=True)
                    .to_numpy()
                    * 100.0
                ),
                "mvi_amplitude_percentile": (
                    pd.Series(amplitude[selected]).rank(method="average", pct=True).to_numpy()
                    * 100.0
                ),
            }
        )
        if mvi_products is not None:
            for name in (
                "parallel_si",
                "perpendicular_si",
                "angle_to_field_deg",
                "inclination_deg",
                "declination_deg",
                "amplitude_a_per_m",
                "transverse_ratio",
            ):
                values[f"magnetization_{name}"] = np.asarray(mvi_products[name], dtype=float)[
                    selected
                ]
    voxels = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        values,
        geometry=gpd.points_from_xy(
            centres[selected, 0], centres[selected, 1], z=centres[selected, 2]
        ),
        crs=f"EPSG:{settings.target_epsg}",
    )
    path.unlink(missing_ok=True)
    vector_io.write_layer(voxels, path, "inversion_voxels")
    return path
