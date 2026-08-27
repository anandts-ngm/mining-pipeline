"""Regional and target-scale SimPEG magnetic inversions."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError


def run_inversions(
    observations,
    targets,
    output_dir: Path,
    settings: CampaignSettings,
    *,
    mode: str,
    coverage=None,
    dem_path: Path | None = None,
    context: dict | None = None,
):
    if mode not in {"auto", "scalar", "both"}:
        raise MagneticCampaignError(f"unsupported inversion mode: {mode}")
    output_dir.mkdir(parents=True, exist_ok=True)
    regional_geometry = None
    if coverage is not None and not coverage.empty:
        if coverage.crs != observations.crs:
            coverage = coverage.to_crs(observations.crs)
        regional_geometry = coverage.geometry.union_all()
    scopes = [("regional", observations, settings.target_depth_m, True, regional_geometry)]
    if targets is not None and not targets.empty:
        targets = targets.to_crs(observations.crs)
        for target in targets.itertuples():
            if getattr(target, "decision", "GO") not in {"GO", "CONDITIONAL_GO"}:
                continue
            selection = observations.geometry.within(
                target.geometry.buffer(settings.target_depth_m)
            )
            part = observations.loc[selection].copy()
            if len(part) >= 40:
                target_slug = _safe_token(str(target.target_id))
                target_geometry = target.geometry
                if regional_geometry is not None:
                    target_geometry = target_geometry.intersection(regional_geometry)
                scopes.append(
                    (f"target_{target_slug}", part, settings.target_depth_m, False, target_geometry)
                )
    outputs: list[Path] = []
    context = dict(context or {})
    metrics: dict[str, float | int | str] = {
        "inversion_mode": mode,
        "inversion_scopes": len(scopes),
    }
    for scope, frame, depth, regional, scope_geometry in scopes:
        scope_dir = output_dir / scope
        scope_dir.mkdir(parents=True, exist_ok=True)
        prepared = _prepare(frame, settings)
        metrics[f"{scope}_observations"] = len(prepared["observed"])
        cell = _base_cell(frame, regional=regional)
        mesh, active = _mesh(prepared["locations"], prepared["topography"], cell, depth)
        scalar_model, scalar_predicted, scalar_sensitivity = _scalar_inversion(
            mesh, active, prepared
        )
        scalar_path = _write_model(
            mesh,
            active,
            {"susceptibility_si": scalar_model, "sensitivity": scalar_sensitivity},
            scope_dir / f"{scope}_Scalar_Susceptibility_Model_v01.vtu",
            settings.target_epsg,
        )
        residual_path = _write_residuals(
            frame,
            prepared["indices"],
            prepared["observed"],
            scalar_predicted,
            scope_dir / f"{scope}_Scalar_Data_Residuals_v01.parquet",
        )
        outputs.extend((scalar_path, residual_path))
        scalar_rmse = float(np.sqrt(np.mean(np.square(prepared["observed"] - scalar_predicted))))
        metrics[f"{scope}_scalar_rmse_nt"] = scalar_rmse
        metrics[f"{scope}_active_cells"] = int(active.sum())
        metrics[f"{scope}_base_cell_m"] = cell
        vector = None
        vector_sensitivity = None
        if mode in {"auto", "both"}:
            vector, vector_predicted, vector_sensitivity = _vector_inversion(mesh, active, prepared)
            amplitude = np.linalg.norm(vector, axis=1)
            vector_path = _write_model(
                mesh,
                active,
                {
                    "magnetization_x_si": vector[:, 0],
                    "magnetization_y_si": vector[:, 1],
                    "magnetization_z_si": vector[:, 2],
                    "magnetization_amplitude_si": amplitude,
                    "sensitivity": vector_sensitivity,
                },
                scope_dir / f"{scope}_MVI_Sparse_Spherical_Model_v01.vtu",
                settings.target_epsg,
            )
            vector_residual = _write_residuals(
                frame,
                prepared["indices"],
                prepared["observed"],
                vector_predicted,
                scope_dir / f"{scope}_MVI_Data_Residuals_v01.parquet",
            )
            outputs.extend((vector_path, vector_residual))
            metrics[f"{scope}_mvi_rmse_nt"] = float(
                np.sqrt(np.mean(np.square(prepared["observed"] - vector_predicted)))
            )
        qgis_outputs = _write_qgis_products(
            mesh,
            active,
            scalar_model,
            scalar_sensitivity,
            vector,
            vector_sensitivity,
            frame,
            scope_geometry,
            scope_dir,
            scope,
            depth,
            settings,
            dem_path,
            context,
        )
        outputs.extend(qgis_outputs)
        metadata = scope_dir / f"{scope}_Inversion_Metadata_v01.json"
        metadata.write_text(
            json.dumps(
                {
                    "scope": scope,
                    "source_observations": len(frame),
                    "observations": len(prepared["observed"]),
                    "observation_selection": "evenly indexed across the ordered survey records",
                    "observed_field": "levelled_nt with the selected median removed",
                    "active_cells": int(active.sum()),
                    "base_cell_m": cell,
                    "depth_core_m": depth,
                    "uncertainty": context.get(
                        "inversion_uncertainty_basis",
                        "propagated sensor, base, leveling and position uncertainty",
                    ),
                    "uncertainty_min_nt": float(np.min(prepared["uncertainty"])),
                    "uncertainty_median_nt": float(np.median(prepared["uncertainty"])),
                    "uncertainty_max_nt": float(np.max(prepared["uncertainty"])),
                    "scalar_assumption": "induced magnetization parallel to IGRF-14",
                    "mvi": "Cartesian smooth start followed by sparse spherical inversion",
                    "interpretation_status": (
                        "PROVISIONAL_WITHOUT_PETROPHYSICAL_CONSTRAINTS"
                        if context.get("campaign_status") != "PRODUCTION"
                        else "PRODUCTION_CORRECTED_WITHOUT_PETROPHYSICAL_CONSTRAINTS"
                    ),
                    **context,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        outputs.append(metadata)
    return tuple(outputs), metrics


def _prepare(frame, settings: CampaignSettings):
    count = min(len(frame), settings.max_inversion_observations)
    indices = np.unique(np.linspace(0, len(frame) - 1, count, dtype=int))
    selected = frame.iloc[indices]
    observed = selected["levelled_nt"].to_numpy(float)
    observed -= np.median(observed)
    uncertainty = selected.get("uncertainty_nt")
    if uncertainty is None:
        uncertainty = np.full(len(selected), max(float(np.std(observed)) * 0.05, 1.0))
    else:
        uncertainty = np.maximum(np.asarray(uncertainty, dtype=float), 0.25)
    locations = np.column_stack(
        (
            selected.geometry.x,
            selected.geometry.y,
            selected["gps_altitude_m"].to_numpy(float),
        )
    )
    topography = np.column_stack(
        (
            selected.geometry.x,
            selected.geometry.y,
            selected["terrain_m"].to_numpy(float),
        )
    )
    return {
        "indices": indices,
        "locations": locations,
        "topography": topography,
        "observed": observed,
        "uncertainty": uncertainty,
        "amplitude": float(selected["igrf_total_nt"].median()),
        "inclination": float(selected["igrf_inclination_deg"].median()),
        "declination": float(selected["igrf_declination_deg"].median()),
    }


def _base_cell(frame, *, regional: bool) -> float:
    line_centres = frame.groupby("line_id").geometry.apply(
        lambda values: values.union_all().centroid
    )
    coordinates = np.array([(point.x, point.y) for point in line_centres])
    if len(coordinates) > 1:
        from scipy.spatial.distance import pdist

        spacing = float(np.median(pdist(coordinates)))
    else:
        spacing = 50.0
    agl = frame["agl_m"].to_numpy(float)
    agl = float(np.nanmedian(agl)) if np.isfinite(agl).any() else spacing
    cell = float(np.clip(min(spacing, agl) / 4.0, 5.0, 25.0))
    return cell * 2.0 if regional else cell


def _mesh(locations, topography, cell: float, depth: float):
    from discretize.utils import active_from_xyz, mesh_builder_xyz

    padding = max(depth + cell * 4.0, 200.0)
    mesh = mesh_builder_xyz(
        locations,
        [cell, cell, cell],
        padding_distance=np.ones((3, 2)) * padding,
        depth_core=depth,
        mesh_type="tree",
        tree_diagonal_balance=True,
    )
    mesh.refine_surface(topography, padding_cells_by_level=[2, 2], finalize=True)
    active = active_from_xyz(mesh, topography)
    if int(active.sum()) < 8:
        raise MagneticCampaignError("inversion mesh has too few active cells")
    return mesh, active


def _survey(prepared):
    from simpeg import data
    from simpeg.potential_fields import magnetics

    receiver = magnetics.receivers.Point(prepared["locations"], components=["tmi"])
    source = magnetics.sources.UniformBackgroundField(
        receiver_list=[receiver],
        amplitude=prepared["amplitude"],
        inclination=prepared["inclination"],
        declination=prepared["declination"],
    )
    survey = magnetics.survey.Survey(source)
    observed = data.Data(
        survey,
        dobs=prepared["observed"],
        standard_deviation=prepared["uncertainty"],
    )
    return survey, observed


def _scalar_inversion(mesh, active, prepared):
    from simpeg import (
        data_misfit,
        directives,
        inverse_problem,
        inversion,
        maps,
        optimization,
        regularization,
    )
    from simpeg.potential_fields import magnetics

    survey, observed = _survey(prepared)
    count = int(active.sum())
    mapping = maps.IdentityMap(nP=count)
    simulation = magnetics.simulation.Simulation3DIntegral(
        survey=survey,
        mesh=mesh,
        chiMap=mapping,
        active_cells=active,
        engine="choclo",
    )
    misfit = data_misfit.L2DataMisfit(simulation=simulation, data=observed)
    regularizer = regularization.Sparse(
        mesh,
        active_cells=active,
        mapping=mapping,
        reference_model=np.zeros(count),
        norms=[1.0, 1.0, 1.0, 1.0],
    )
    optimizer = optimization.ProjectedGNCG(
        maxIter=8,
        lower=0.0,
        upper=1.0,
        maxIterLS=12,
        cg_maxiter=12,
        cg_rtol=1e-3,
    )
    problem = inverse_problem.BaseInvProblem(misfit, regularizer, optimizer)
    runner = inversion.BaseInversion(
        problem,
        directiveList=[
            directives.UpdateSensitivityWeights(),
            directives.BetaEstimate_ByEig(beta0_ratio=2.0, random_seed=0),
            directives.UpdateIRLS(max_irls_iterations=2, f_min_change=1e-3),
            directives.UpdatePreconditioner(),
        ],
    )
    model = runner.run(np.full(count, 1e-4))
    predicted = simulation.dpred(model)
    sensitivity = np.sqrt(np.maximum(simulation.getJtJdiag(model), 0.0))
    return model, predicted, sensitivity


def _vector_inversion(mesh, active, prepared):
    from simpeg import (
        data_misfit,
        directives,
        inverse_problem,
        inversion,
        maps,
        optimization,
        regularization,
        utils,
    )
    from simpeg.potential_fields import magnetics

    survey, observed = _survey(prepared)
    count = int(active.sum())
    identity = maps.IdentityMap(nP=3 * count)
    simulation = magnetics.simulation.Simulation3DIntegral(
        survey=survey,
        mesh=mesh,
        chiMap=identity,
        active_cells=active,
        model_type="vector",
        engine="choclo",
    )
    misfit = data_misfit.L2DataMisfit(simulation=simulation, data=observed)
    wires = maps.Wires(("x", count), ("y", count), ("z", count))
    reg_x = regularization.Sparse(
        mesh,
        active_cells=active,
        mapping=wires.x,  # ty: ignore[unresolved-attribute]
    )
    reg_y = regularization.Sparse(
        mesh,
        active_cells=active,
        mapping=wires.y,  # ty: ignore[unresolved-attribute]
    )
    reg_z = regularization.Sparse(
        mesh,
        active_cells=active,
        mapping=wires.z,  # ty: ignore[unresolved-attribute]
    )
    regularizer = reg_x + reg_y + reg_z
    regularizer.reference_model = np.zeros(3 * count)
    optimizer = optimization.ProjectedGNCG(
        maxIter=7,
        lower=-10.0,
        upper=10.0,
        maxIterLS=12,
        cg_maxiter=15,
        cg_rtol=1e-3,
    )
    problem = inverse_problem.BaseInvProblem(misfit, regularizer, optimizer)
    runner = inversion.BaseInversion(
        problem,
        directiveList=[
            directives.UpdateSensitivityWeights(),
            directives.UpdateIRLS(max_irls_iterations=1, f_min_change=1e-3),
            directives.UpdatePreconditioner(),
            directives.BetaEstimate_ByEig(beta0_ratio=10.0, random_seed=0),
        ],
    )
    cartesian = runner.run(np.full(3 * count, 1e-4))
    beta = problem.beta
    spherical_map = maps.SphericalSystem()
    start = utils.mat_utils.cartesian2spherical(cartesian.reshape((count, 3), order="F")).reshape(
        -1, order="F"
    )
    simulation.chiMap = spherical_map
    simulation.model = start
    wires = maps.Wires(("amp", count), ("theta", count), ("phi", count))
    amplitude = regularization.Sparse(
        mesh,
        gradient_type="total",
        active_cells=active,
        mapping=wires.amp,  # ty: ignore[unresolved-attribute]
        norms=[0.0, 1.0, 1.0, 1.0],
        reference_model=np.zeros(3 * count),
    )
    theta = regularization.Sparse(
        mesh,
        gradient_type="total",
        active_cells=active,
        mapping=wires.theta,  # ty: ignore[unresolved-attribute]
        alpha_s=0.0,
        norms=[0.0, 1.0, 1.0, 1.0],
    )
    phi = regularization.Sparse(
        mesh,
        gradient_type="total",
        active_cells=active,
        mapping=wires.phi,  # ty: ignore[unresolved-attribute]
        alpha_s=0.0,
        norms=[0.0, 1.0, 1.0, 1.0],
    )
    theta.units = "radian"
    phi.units = "radian"
    spherical_regularizer = amplitude + theta + phi
    spherical_regularizer.reference_model = np.zeros(3 * count)
    lower = np.kron(
        np.asarray([0.0, -np.inf, -np.inf], dtype=np.float64),
        np.ones(count, dtype=np.float64),
    ).astype(np.float64)
    upper = np.kron(
        np.asarray([10.0, np.inf, np.inf], dtype=np.float64),
        np.ones(count, dtype=np.float64),
    ).astype(np.float64)
    optimizer = optimization.ProjectedGNCG(
        maxIter=8,
        lower=lower,
        upper=upper,
        maxIterLS=12,
        cg_maxiter=15,
        cg_rtol=1e-3,
        active_set_grad_scale=1e-3,
    )
    optimizer.approxHinv = None
    spherical_problem = inverse_problem.BaseInvProblem(
        misfit, spherical_regularizer, optimizer, beta=beta
    )
    runner = inversion.BaseInversion(
        spherical_problem,
        directiveList=[
            directives.SphericalUnitsWeights(
                amplitude=wires.amp,  # ty: ignore[unresolved-attribute]
                angles=[theta, phi],
            ),
            directives.ProjectSphericalBounds(),
            directives.UpdateIRLS(max_irls_iterations=2, f_min_change=1e-4),
            directives.UpdateSensitivityWeights(),
            directives.UpdatePreconditioner(),
        ],
    )
    spherical = runner.run(start)
    predicted = simulation.dpred(spherical)
    vector = utils.mat_utils.spherical2cartesian(spherical.reshape((count, 3), order="F")).reshape(
        (count, 3), order="F"
    )
    sensitivity = np.sqrt(
        np.maximum(simulation.getJtJdiag(spherical).reshape((count, 3), order="F"), 0.0)
    ).mean(axis=1)
    return vector, predicted, sensitivity


def _write_model(mesh, active, models, path: Path, epsg: int):
    full = {}
    for name, values in models.items():
        array = np.full(mesh.nC, np.nan)
        array[active] = values
        full[name] = array
    vtk = mesh.to_vtk(models=full).cast_to_unstructured_grid()
    vtk.field_data["crs_epsg"] = np.array([epsg], dtype=np.int32)
    vtk.save(path)
    return path


def _write_residuals(frame, indices, observed, predicted, path: Path):
    selected = frame.iloc[indices].copy()
    selected["observed_nt"] = observed
    selected["predicted_nt"] = predicted
    selected["residual_nt"] = observed - predicted
    selected.to_parquet(path, index=False, compression="zstd")
    return path


def _safe_token(value: str) -> str:
    return "".join(character if character.isalnum() else "_" for character in value).strip("_")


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
) -> tuple[Path, ...]:
    if scope_geometry is None or scope_geometry.is_empty:
        scope_geometry = frame.geometry.union_all().convex_hull
    scalar_full = _full_model(mesh, active, scalar_model)
    mvi_amplitude = None if vector is None else np.linalg.norm(vector, axis=1)
    mvi_full = None if mvi_amplitude is None else _full_model(mesh, active, mvi_amplitude)
    outputs = list(
        _write_depth_slices(
            mesh,
            scalar_full,
            mvi_full,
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
        )
    )
    return tuple(outputs)


def _write_depth_slices(
    mesh,
    scalar_full,
    mvi_full,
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

    from mining_pipeline.core import raster_writers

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
    terrain = _terrain_values(flat_x, flat_y, frame, dem_path, settings.target_epsg)
    coverage_mask = rasterio.features.rasterize(
        [(mapping(scope_geometry), 1)],
        out_shape=(height, width),
        transform=transform,
        fill=0,
        dtype="uint8",
    ).astype(bool)
    node_min = mesh.nodes.min(axis=0)
    node_max = mesh.nodes.max(axis=0)
    model_sets = [("Scalar_Susceptibility", scalar_full, "SI")]
    if mvi_full is not None:
        model_sets.append(("MVI_Amplitude", mvi_full, "SI"))
    outputs: list[Path] = []
    for depth in settings.inversion_slice_depths_m:
        points = np.column_stack((flat_x, flat_y, terrain - depth))
        inside = np.isfinite(points).all(axis=1) & np.logical_and(
            points >= node_min, points <= node_max
        ).all(axis=1)
        cell_indices = np.zeros(len(points), dtype=int)
        if inside.any():
            cell_indices[inside] = np.asarray(mesh.get_containing_cells(points[inside])).reshape(-1)
        for label, model, units in model_sets:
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
                        units=units,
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
) -> Path:
    import geopandas as gpd
    import pandas as pd
    from shapely import contains_xy

    from mining_pipeline.core import vector_io

    active_indices = np.flatnonzero(active)
    centres = mesh.cell_centers[active]
    widths = mesh.h_gridded[active]
    terrain = _terrain_values(centres[:, 0], centres[:, 1], frame, dem_path, settings.target_epsg)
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
    if vector is not None and vector_sensitivity is not None:
        amplitude = np.linalg.norm(vector, axis=1)
        values.update(
            {
                "magnetization_x_si": vector[selected, 0],
                "magnetization_y_si": vector[selected, 1],
                "magnetization_z_si": vector[selected, 2],
                "magnetization_amplitude_si": amplitude[selected],
                "mvi_sensitivity": vector_sensitivity[selected],
                "mvi_amplitude_percentile": (
                    pd.Series(amplitude[selected]).rank(method="average", pct=True).to_numpy()
                    * 100.0
                ),
            }
        )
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


def _terrain_values(eastings, northings, frame, dem_path: Path | None, epsg: int):
    values = np.full(len(eastings), np.nan, dtype=float)
    if dem_path is not None and Path(dem_path).is_file():
        import rasterio
        from pyproj import Transformer

        with rasterio.open(dem_path) as dataset:
            x, y = eastings, northings
            if dataset.crs is not None and dataset.crs.to_epsg() != epsg:
                transform = Transformer.from_crs(f"EPSG:{epsg}", dataset.crs, always_xy=True)
                x, y = transform.transform(eastings, northings)
            sampled = np.asarray(
                [item[0] for item in dataset.sample(zip(x, y, strict=True))], dtype=float
            )
            invalid = ~np.isfinite(sampled)
            if dataset.nodata is not None:
                invalid |= np.isclose(sampled, dataset.nodata)
            sampled[invalid] = np.nan
            values[:] = sampled
    missing = ~np.isfinite(values)
    if missing.any():
        from scipy.spatial import cKDTree  # ty: ignore[unresolved-import]

        valid = frame["terrain_m"].notna()
        coordinates = np.column_stack((frame.geometry.x[valid], frame.geometry.y[valid]))
        if len(coordinates):
            tree = cKDTree(coordinates)
            _, indices = tree.query(np.column_stack((eastings[missing], northings[missing])))
            values[missing] = frame.loc[valid, "terrain_m"].to_numpy(float)[indices]
    return values


def _full_model(mesh, active, values):
    result = np.full(mesh.nC, np.nan)
    result[active] = values
    return result
