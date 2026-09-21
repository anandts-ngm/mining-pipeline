"""Regional and target-scale SimPEG magnetic inversions."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Sequence
from importlib.metadata import version as package_version
from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics import constraints as constraint_models
from mining_pipeline.core.magnetics import units
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.depth_of_investigation import (
    _doi_reference as _doi_reference,
)
from mining_pipeline.core.magnetics.depth_of_investigation import (
    _doi_smooth_run as _doi_smooth_run,
)
from mining_pipeline.core.magnetics.depth_of_investigation import (
    depth_of_investigation_index as depth_of_investigation_index,
)
from mining_pipeline.core.magnetics.depth_of_investigation import (
    doi_depth_summary as doi_depth_summary,
)
from mining_pipeline.core.magnetics.depth_of_investigation import (
    estimate_scalar_doi,
)
from mining_pipeline.core.magnetics.model_quality import fit_quality
from mining_pipeline.core.magnetics.solvers import (
    _history as _history,
)
from mining_pipeline.core.magnetics.solvers import (
    _irls_iterations as _irls_iterations,
)
from mining_pipeline.core.magnetics.solvers import (
    _iterations as _iterations,
)
from mining_pipeline.core.magnetics.solvers import (
    _optimizer_diagnostics as _optimizer_diagnostics,
)
from mining_pipeline.core.magnetics.solvers import (
    _scalar_inversion as _scalar_inversion,
)
from mining_pipeline.core.magnetics.solvers import (
    _survey as _survey,
)
from mining_pipeline.core.magnetics.solvers import (
    _vector_inversion as _vector_inversion,
)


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
    constraint_paths: Sequence[Path] = (),
    ground_observations=None,
    ground_coverage=None,
    scope_names: Sequence[str] | None = None,
):
    """Invert every survey block: the flown ones from ``observations``, the walked ones from
    ``ground_observations``. Either may be absent; at least one block has to qualify."""

    if mode not in {"auto", "scalar", "both"}:
        raise MagneticCampaignError(f"unsupported inversion mode: {mode}")
    output_dir.mkdir(parents=True, exist_ok=True)
    airborne = observations is not None and len(observations) > 0
    scopes: list = []
    skipped_blocks: tuple[str, ...] = ()
    if airborne:
        scopes, skipped_blocks = _regional_inversion_scopes(observations, coverage, settings)
    regional_geometry = None
    if airborne and coverage is not None and not coverage.empty:
        if coverage.crs != observations.crs:
            coverage = coverage.to_crs(observations.crs)
        regional_geometry = coverage.geometry.union_all()
    if airborne and targets is not None and not targets.empty:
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
    if (
        settings.invert_ground_survey
        and ground_observations is not None
        and len(ground_observations) > 0
    ):
        walked = ground_inversion_frame(ground_observations, dem_path=dem_path, settings=settings)
        ground_scopes, ground_skipped = _ground_inversion_scopes(walked, ground_coverage, settings)
        scopes.extend(ground_scopes)
        skipped_blocks = (*skipped_blocks, *ground_skipped)
    if not scopes:
        raise MagneticCampaignError(
            "no survey block has enough production lines for 3D inversion "
            f"(minimum {settings.inversion_min_lines_per_scope})"
        )
    outputs: list[Path] = []
    context = dict(context or {})
    metrics: dict[str, float | int | str] = {
        "inversion_mode": mode,
        "inversion_scopes": len(scopes),
        "inversion_skipped_blocks": ",".join(skipped_blocks),
    }
    for scope, frame, depth, regional, scope_geometry in scopes:
        if scope_names is not None and scope not in scope_names:
            continue
        scope_dir = output_dir / scope
        scope_dir.mkdir(parents=True, exist_ok=True)
        prepared = _prepare(frame, settings)
        metrics[f"{scope}_observations"] = len(prepared["observed"])
        metrics[f"{scope}_production_lines"] = int(frame["line_id"].nunique())
        cell, representative_spacing, representative_agl = _mesh_resolution(
            frame, regional=regional
        )
        mesh, active = _mesh(prepared["locations"], prepared["topography"], cell, depth)
        prepared["locations"] = _off_node_planes(prepared["locations"], mesh, cell)
        constraint_model = constraint_models.build_for_scope(
            mesh,
            active,
            constraint_paths,
            epsg=settings.target_epsg,
            terrain_of=lambda e, n, frame=frame: _terrain_values(
                np.asarray(e, dtype=float), np.asarray(n, dtype=float), frame, dem_path, settings
            ),
            cell=cell,
            core_depth_m=depth,
        )
        constrained = constraint_model is not None and constraint_model.applied
        bound_lower = constraint_model.lower if constrained else 0.0
        bound_upper = constraint_model.upper if constrained else 1.0
        scalar_diagnostics: dict[str, object] = {}
        scalar_model, scalar_predicted, scalar_sensitivity = _scalar_inversion(
            mesh,
            active,
            prepared,
            diagnostics=scalar_diagnostics,
            settings=settings,
            reference_model=constraint_model.reference if constrained else None,
            initial_model=(np.maximum(constraint_model.reference, 1e-4) if constrained else None),
            lower=bound_lower,
            upper=bound_upper,
        )
        scalar_fields = {"susceptibility_si": scalar_model, "sensitivity": scalar_sensitivity}
        doi_fields, doi_metadata = estimate_scalar_doi(
            mesh,
            active,
            prepared,
            settings=settings,
            lower=bound_lower,
            upper=bound_upper,
            footprint=scope_geometry,
            core_depth_m=depth,
        )
        scalar_fields.update(doi_fields)
        if doi_metadata["status"] == "ESTIMATED":
            metrics[f"{scope}_doi_constrained_fraction"] = doi_metadata["constrained_fraction"]
            metrics[f"{scope}_doi_depth_m"] = doi_metadata["doi_depth_m"]
        scalar_path = _write_model(
            mesh,
            active,
            scalar_fields,
            scope_dir / f"{scope}_Scalar_Susceptibility_Model_v01.vtu",
            settings.target_epsg,
        )
        residual_path = _write_residuals(
            frame,
            prepared["indices"],
            prepared["observed"],
            scalar_predicted,
            scope_dir / f"{scope}_Scalar_Data_Residuals_v01.parquet",
            prepared=prepared,
        )
        outputs.extend((scalar_path, residual_path))
        scalar_rmse = float(np.sqrt(np.mean(np.square(prepared["observed"] - scalar_predicted))))
        scalar_nrms = float(
            np.sqrt(
                np.mean(
                    np.square((prepared["observed"] - scalar_predicted) / prepared["uncertainty"])
                )
            )
        )
        metrics[f"{scope}_scalar_rmse_nt"] = scalar_rmse
        metrics[f"{scope}_scalar_normalized_rmse"] = scalar_nrms
        metrics[f"{scope}_active_cells"] = int(active.sum())
        metrics[f"{scope}_base_cell_m"] = cell
        metrics[f"{scope}_representative_line_spacing_m"] = representative_spacing
        metrics[f"{scope}_representative_agl_m"] = representative_agl
        vector = None
        vector_sensitivity = None
        vector_rmse = None
        vector_nrms = None
        mvi_products = None
        vector_diagnostics: dict[str, object] = {}
        if mode in {"auto", "both"}:
            vector, vector_predicted, vector_sensitivity = _vector_inversion(
                mesh,
                active,
                prepared,
                diagnostics=vector_diagnostics,
                settings=settings,
            )
            amplitude = np.linalg.norm(vector, axis=1)
            mvi_products = units.vector_products(
                vector, prepared["amplitude"], prepared["inclination"], prepared["declination"]
            )
            strong = amplitude >= np.nanpercentile(amplitude, 90.0)
            perpendicular_fraction = (
                float(
                    mvi_products["perpendicular_si"][strong].sum()
                    / max(amplitude[strong].sum(), 1e-12)
                )
                if strong.any()
                else float("nan")
            )
            metrics[f"{scope}_mvi_perpendicular_fraction_p90"] = perpendicular_fraction
            vector_path = _write_model(
                mesh,
                active,
                {
                    "magnetization_x_si": vector[:, 0],
                    "magnetization_y_si": vector[:, 1],
                    "magnetization_z_si": vector[:, 2],
                    "magnetization_amplitude_si": amplitude,
                    "magnetization_amplitude_a_per_m": mvi_products["amplitude_a_per_m"],
                    "magnetization_parallel_si": mvi_products["parallel_si"],
                    "magnetization_perpendicular_si": mvi_products["perpendicular_si"],
                    "magnetization_angle_to_field_deg": mvi_products["angle_to_field_deg"],
                    "magnetization_inclination_deg": mvi_products["inclination_deg"],
                    "magnetization_declination_deg": mvi_products["declination_deg"],
                    "transverse_ratio": mvi_products["transverse_ratio"],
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
                prepared=prepared,
            )
            outputs.extend((vector_path, vector_residual))
            vector_rmse = float(
                np.sqrt(np.mean(np.square(prepared["observed"] - vector_predicted)))
            )
            metrics[f"{scope}_mvi_rmse_nt"] = vector_rmse
            vector_nrms = float(
                np.sqrt(
                    np.mean(
                        np.square(
                            (prepared["observed"] - vector_predicted) / prepared["uncertainty"]
                        )
                    )
                )
            )
            metrics[f"{scope}_mvi_normalized_rmse"] = vector_nrms
        inducing_field = (
            float(prepared["amplitude"]),
            float(prepared["inclination"]),
            float(prepared["declination"]),
        )
        quality = {
            "scalar": fit_quality(
                prepared["observed"], scalar_predicted, prepared["uncertainty"], scalar_diagnostics
            ),
        }
        if vector is not None:
            quality["mvi"] = fit_quality(
                prepared["observed"],
                vector_predicted,
                prepared["uncertainty"],
                vector_diagnostics["spherical"],
            )
        for kind, assessment in quality.items():
            metrics[f"{scope}_{kind}_fit_status"] = assessment["status"]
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
            mvi_products=mvi_products,
            inducing_field=inducing_field,
            doi_index=scalar_fields.get("doi_index"),
        )
        outputs.extend(qgis_outputs)
        walked_scope = scope.startswith(GROUND_SCOPE_PREFIX)
        metadata = scope_dir / f"{scope}_Inversion_Metadata_v01.json"
        metadata.write_text(
            json.dumps(
                {
                    "scope": scope,
                    "platform": (
                        "ground walking magnetometer (GEM GSM-19W)"
                        if walked_scope
                        else "UAV (MagArrow)"
                    ),
                    "observation_elevation_basis": (
                        str(frame.attrs.get("observation_elevation_basis", GROUND_ELEVATION_NOTE))
                        if walked_scope
                        else "GPS altitude of each reading; terrain from the DEM beneath it"
                    ),
                    "source_observations": len(frame),
                    "source_production_lines": int(frame["line_id"].nunique()),
                    "observations": len(prepared["observed"]),
                    "observation_selection": prepared["selection"],
                    "observed_field": "levelled_nt with the selected median removed",
                    "inducing_field": {
                        "amplitude_nt": float(prepared["amplitude"]),
                        "inclination_deg": float(prepared["inclination"]),
                        "declination_deg": float(prepared["declination"]),
                        "h_a_per_m": units.field_h_a_per_m(float(prepared["amplitude"])),
                        "reading": "magnetisation in A/m = effective susceptibility (SI) x h_a_per_m",
                    },
                    "constraints": (
                        constraint_model.metadata()
                        if constraint_model is not None
                        else {"status": "NONE", "constrained_cells": 0, "sources": [], "notes": []}
                    ),
                    "display_cutoff": {
                        "min_sensitivity_percentile": settings.voxel_min_sensitivity_percentile,
                        "applies_to": ["voxel view", "body shells", "model sections"],
                    },
                    "body_absolute_levels_si": list(settings.body_absolute_levels_si),
                    "mvi_products": (
                        {
                            "parallel_si": "signed projection of the magnetisation on the inducing field",
                            "perpendicular_si": "magnitude perpendicular to the inducing field",
                            "transverse_ratio": "perpendicular / |parallel| per cell, capped at 99; not a Koenigsberger ratio",
                            "perpendicular_fraction_p90": metrics.get(
                                f"{scope}_mvi_perpendicular_fraction_p90"
                            ),
                        }
                        if mvi_products is not None
                        else None
                    ),
                    "active_cells": int(active.sum()),
                    "base_cell_m": cell,
                    "depth_core_m": depth,
                    "mesh": {
                        "type": "TreeMesh",
                        "cells": int(mesh.n_cells),
                        "active_cells_below_topography": int(active.sum()),
                        "base_cell_m": cell,
                        "representative_parallel_line_spacing_m": representative_spacing,
                        "representative_agl_m": representative_agl,
                        "cell_size_basis": (
                            "half the parallel-line spacing (the sensor height never governs "
                            "a walked block), bounded to 5-25 m"
                            if walked_scope
                            else "half the coarser of representative parallel-line spacing and "
                            "AGL for the regional scope; quarter for target scopes, bounded to "
                            "5-25 m"
                        ),
                        "depth_core_m": depth,
                        "padding_m": max(depth + cell * 4.0, 200.0),
                    },
                    "fit": {
                        "scalar_rmse_nt": scalar_rmse,
                        "scalar_normalized_rmse": scalar_nrms,
                        "mvi_rmse_nt": vector_rmse,
                        "mvi_normalized_rmse": vector_nrms,
                    },
                    "convergence": {
                        "scalar": scalar_diagnostics,
                        "mvi": vector_diagnostics or None,
                    },
                    "model_quality": quality,
                    "data_reference": {
                        "method": "Median removed from the selected corrected TMI anomaly",
                        "removed_median_nt": prepared["removed_median_nt"],
                    },
                    "forward_physics": {
                        "method": "Linear prism TMI projection in the inducing field direction",
                        "self_demagnetization": "not modelled",
                        "vector_sensitivity": "Cartesian Jacobian column norm combined over three components; not a resolution estimate",
                    },
                    "uncertainty": context.get(
                        "inversion_uncertainty_basis",
                        "propagated sensor, base, leveling and position uncertainty",
                    ),
                    "uncertainty_min_nt": float(np.min(prepared["uncertainty"])),
                    "uncertainty_median_nt": float(np.median(prepared["uncertainty"])),
                    "uncertainty_max_nt": float(np.max(prepared["uncertainty"])),
                    "scalar_assumption": "induced magnetization parallel to IGRF-14",
                    "mvi": "Cartesian smooth start followed by sparse spherical inversion",
                    "depth_of_investigation": doi_metadata,
                    "mvi_depth_of_investigation": {
                        "status": "NOT_ESTIMATED",
                        "reason": "Scalar reference-model DOI does not establish vector-model resolution.",
                    },
                    "regularization": {
                        "scalar": {
                            "model_bounds_si": [
                                float(np.min(bound_lower)),
                                float(np.max(bound_upper)),
                            ],
                            "bounds_basis": "measured scalar susceptibility where constrained; defaults elsewhere",
                            "sparse_norms": [1.0, 1.0, 1.0, 1.0],
                            "maximum_iterations": _iterations(settings, 8),
                            "maximum_irls_iterations": _irls_iterations(settings, 2),
                            "beta0_ratio": 2.0,
                        },
                        "mvi_cartesian": {
                            "component_bounds_si": [-10.0, 10.0],
                            "norms": [2.0, 2.0, 2.0, 2.0],
                            "maximum_iterations": _iterations(settings, 8),
                            "maximum_irls_iterations": 0,
                            "beta0_ratio": 10.0,
                        },
                        "mvi_spherical": {
                            "amplitude_sparse_norms": [0.0, 1.0, 1.0, 1.0],
                            "amplitude_lower_bound_si": 0.0,
                            "amplitude_upper_bound_si": 10.0,
                            "sensitivity_weights": "updated each nonlinear iteration",
                            "maximum_iterations": _iterations(settings, 8),
                            "maximum_irls_iterations": _irls_iterations(settings, 2),
                        },
                    },
                    "software": {
                        "simpeg": package_version("simpeg"),
                        "discretize": package_version("discretize"),
                        "choclo": package_version("choclo"),
                    },
                    "interpretation_status": (
                        (
                            "PROVISIONAL"
                            if context.get("campaign_status") != "PRODUCTION"
                            else "PRODUCTION_CORRECTED"
                        )
                        + (
                            "_WITH_PETROPHYSICAL_CONSTRAINTS"
                            if constrained
                            else "_WITHOUT_PETROPHYSICAL_CONSTRAINTS"
                        )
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


#: Scope names of the walked blocks: ``ground.py`` names them ``GROUND-B<n>``.
GROUND_SCOPE_PREFIX = "block_GROUND_"
GROUND_ELEVATION_NOTE = "terrain plus the carried sensor height"


def ground_inversion_frame(observations, *, dem_path: Path | None, settings: CampaignSettings):
    """The walking survey as the inverter expects it: terrain under every reading, the sensor a
    fixed height above it.

    The GSM-19W reads at about 2 m on a staff. Its handheld GPS altitude is noisy by metres and
    would put the sensor inside the ground on one reading and 5 m up on the next, so the DEM
    (shifted by the campaign's datum offset, the same as the flown blocks use) is the terrain and
    the sensor sits ``ground_sensor_height_m`` over it. Without a DEM the GPS altitude less the
    sensor height stands in for the terrain, and the metadata says which was used.
    """

    frame = observations.copy()
    height = float(settings.ground_sensor_height_m)
    # The recorded altitude stays in the frame under its own name, so the residual file the
    # inverter writes keeps the measurement beside the elevation the model was actually given.
    frame["gps_altitude_recorded_m"] = frame["gps_altitude_m"].to_numpy(float)
    frame = frame.loc[np.isfinite(frame["gps_altitude_recorded_m"].to_numpy(float))].copy()
    frame["terrain_m"] = frame["gps_altitude_m"].to_numpy(float) - height
    basis = f"handheld GPS altitude less the {height:g} m sensor height (no DEM)"
    if dem_path is not None and Path(dem_path).is_file():
        frame["terrain_m"] = _terrain_values(
            frame.geometry.x.to_numpy(float),
            frame.geometry.y.to_numpy(float),
            frame,
            dem_path,
            settings,
        )
        offset = float(settings.dem_vertical_offset_m or 0.0)
        basis = f"DEM terrain (datum offset {offset:+.1f} m) plus the {height:g} m sensor height"
    frame = frame.loc[np.isfinite(frame["terrain_m"].to_numpy(float))].copy()
    frame["gps_altitude_m"] = frame["terrain_m"].to_numpy(float) + height
    frame["agl_m"] = height
    if settings.inversion_noise_floor_nt is not None and "uncertainty_nt" in frame:
        frame["uncertainty_nt"] = np.maximum(
            frame["uncertainty_nt"].to_numpy(float), float(settings.inversion_noise_floor_nt)
        )
    frame.attrs["observation_elevation_basis"] = basis
    return frame


def _ground_inversion_scopes(observations, coverage, settings: CampaignSettings):
    """One scope per walked block with enough lines.

    A walk is never folded into one regional scope the way a single flown block is: its blocks
    are separate days on separate ground, and the field between them was never measured.
    """

    if observations is None or not len(observations) or "block_id" not in observations:
        return [], ()
    coverage_frame = coverage
    if (
        coverage_frame is not None
        and not coverage_frame.empty
        and coverage_frame.crs != observations.crs
    ):
        coverage_frame = coverage_frame.to_crs(observations.crs)
    scopes = []
    skipped = []
    for block_id in sorted(observations["block_id"].dropna().astype(str).unique()):
        part = observations.loc[observations["block_id"].astype(str).eq(block_id)].copy()
        part.attrs = dict(observations.attrs)
        if int(part["line_id"].nunique()) < settings.inversion_min_lines_per_scope:
            skipped.append(block_id)
            continue
        geometry = None
        if coverage_frame is not None and not coverage_frame.empty and "block_id" in coverage_frame:
            selected = coverage_frame.loc[coverage_frame["block_id"].astype(str).eq(block_id)]
            if not selected.empty:
                geometry = selected.geometry.union_all()
        scopes.append(
            (f"block_{_safe_token(block_id)}", part, settings.target_depth_m, True, geometry)
        )
    return scopes, tuple(skipped)


def _regional_inversion_scopes(observations, coverage, settings: CampaignSettings):
    block_ids = (
        sorted(observations["block_id"].dropna().astype(str).unique())
        if "block_id" in observations
        else []
    )
    if len(block_ids) <= 1:
        geometry = None
        if coverage is not None and not coverage.empty:
            frame = (
                coverage.to_crs(observations.crs) if coverage.crs != observations.crs else coverage
            )
            geometry = frame.geometry.union_all()
        return [("regional", observations, settings.target_depth_m, True, geometry)], ()

    coverage_frame = coverage
    if (
        coverage_frame is not None
        and not coverage_frame.empty
        and coverage_frame.crs != observations.crs
    ):
        coverage_frame = coverage_frame.to_crs(observations.crs)
    scopes = []
    skipped = []
    for block_id in block_ids:
        part = observations.loc[observations["block_id"].astype(str).eq(block_id)].copy()
        line_count = int(part["line_id"].nunique())
        if line_count < settings.inversion_min_lines_per_scope:
            skipped.append(block_id)
            continue
        geometry = None
        if coverage_frame is not None and not coverage_frame.empty and "block_id" in coverage_frame:
            selected = coverage_frame.loc[coverage_frame["block_id"].astype(str).eq(block_id)]
            if not selected.empty:
                geometry = selected.geometry.union_all()
        scopes.append(
            (
                f"block_{_safe_token(block_id)}",
                part,
                settings.target_depth_m,
                True,
                geometry,
            )
        )
    if not scopes:
        raise MagneticCampaignError(
            "no contiguous survey block has enough production lines for 3D inversion "
            f"(minimum {settings.inversion_min_lines_per_scope})"
        )
    return scopes, tuple(skipped)


def _prepare(frame, settings: CampaignSettings):
    if settings.inversion_observation_selection == "block":
        return _prepare_block_averaged(frame, settings)
    count = min(len(frame), settings.max_inversion_observations)
    indices = np.unique(np.linspace(0, len(frame) - 1, count, dtype=int))
    selected = frame.iloc[indices]
    observed = selected["levelled_nt"].to_numpy(float).copy()
    removed_median = float(np.median(observed))
    observed -= removed_median
    uncertainty = selected.get("uncertainty_nt")
    if uncertainty is None:
        uncertainty = np.full(len(selected), max(float(np.std(observed)) * 0.05, 1.0))
    else:
        uncertainty = np.maximum(np.asarray(uncertainty, dtype=float), 0.25)
    if settings.inversion_noise_floor_nt is not None:
        uncertainty = np.maximum(uncertainty, float(settings.inversion_noise_floor_nt))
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
        "removed_median_nt": removed_median,
        "uncertainty": uncertainty,
        "amplitude": float(selected["igrf_total_nt"].median()),
        "inclination": float(selected["igrf_inclination_deg"].median()),
        "declination": float(selected["igrf_declination_deg"].median()),
        "selection": "evenly indexed across the ordered survey records",
    }


def _prepare_block_averaged(frame, settings: CampaignSettings):
    """Average readings into square bins sized to the inversion mesh core cell.

    All contributing readings are retained through their means. Aggregate uncertainties include
    correlated base, line and position errors, so averaging cannot divide them by sqrt(n).
    """

    import pandas as pd

    cell = _base_cell(frame, regional=True)
    x = frame.geometry.x.to_numpy(float)
    y = frame.geometry.y.to_numpy(float)
    bin_size = cell
    for _attempt in range(12):
        keys = pd.DataFrame(
            {
                "bx": np.floor(x / bin_size).astype(np.int64),
                "by": np.floor(y / bin_size).astype(np.int64),
            }
        )
        groups = keys.groupby(["bx", "by"], sort=False).indices
        if len(groups) <= settings.max_inversion_observations:
            break
        bin_size *= 1.25
    representative = np.array([int(members[len(members) // 2]) for members in groups.values()])

    def bin_means(column: str) -> np.ndarray:
        values = frame[column].to_numpy(float)
        return np.array([float(np.nanmean(values[members])) for members in groups.values()])

    counts = np.array([len(members) for members in groups.values()], dtype=float)
    observed = bin_means("levelled_nt")
    removed_median = float(np.median(observed))
    observed = observed - removed_median
    altitude = bin_means("gps_altitude_m")
    terrain = bin_means("terrain_m")
    if "uncertainty_nt" not in frame:
        uncertainty = np.full(len(observed), max(float(np.std(observed)) * 0.05, 1.0))
    else:
        uncertainty = np.maximum(bin_means("uncertainty_nt"), 0.25)
    if settings.inversion_noise_floor_nt is not None:
        uncertainty = np.maximum(uncertainty, float(settings.inversion_noise_floor_nt))
    bin_x = np.array([float(np.mean(x[members])) for members in groups.values()])
    bin_y = np.array([float(np.mean(y[members])) for members in groups.values()])
    return {
        "indices": representative,
        "locations": np.column_stack((bin_x, bin_y, altitude)),
        "topography": np.column_stack((bin_x, bin_y, terrain)),
        "observed": observed,
        "removed_median_nt": removed_median,
        "uncertainty": uncertainty,
        "amplitude": float(frame["igrf_total_nt"].median()),
        "inclination": float(frame["igrf_inclination_deg"].median()),
        "declination": float(frame["igrf_declination_deg"].median()),
        "selection": f"block averages on {bin_size:.1f} m bins ({int(counts.sum())} readings)",
        "bin_size_m": float(bin_size),
        "readings_per_bin_median": float(np.median(counts)),
    }


def _base_cell(frame, *, regional: bool) -> float:
    return _mesh_resolution(frame, regional=regional)[0]


def _mesh_resolution(frame, *, regional: bool) -> tuple[float, float, float]:
    spacing = _representative_parallel_line_spacing(frame)
    agl = frame["agl_m"].to_numpy(float)
    agl = float(np.nanmedian(agl)) if np.isfinite(agl).any() else spacing
    divisor = 2.0 if regional else 4.0
    cell = float(np.clip(max(spacing, agl) / divisor, 5.0, 25.0))
    return cell, spacing, agl


def _representative_parallel_line_spacing(frame) -> float:
    """Estimate sampling spacing from overlapping, parallel production traverses."""
    lines: list[dict[str, np.ndarray | float]] = []
    for _line_id, group in frame.groupby("line_id", sort=False):
        coordinates = np.column_stack((group.geometry.x, group.geometry.y)).astype(float)
        coordinates = coordinates[np.isfinite(coordinates).all(axis=1)]
        if len(coordinates) < 2:
            continue
        centred = coordinates - np.mean(coordinates, axis=0)
        covariance = centred.T @ centred
        eigenvalues, eigenvectors = np.linalg.eigh(covariance)
        direction = eigenvectors[:, int(np.argmax(eigenvalues))]
        if float(np.max(eigenvalues)) <= 0.0:
            continue
        angle = float(np.degrees(np.arctan2(direction[1], direction[0])) % 180.0)
        lines.append(
            {
                "coordinates": coordinates,
                "centre": np.mean(coordinates, axis=0),
                "direction": direction,
                "angle": angle,
            }
        )

    nearest: list[float] = []
    for index, line in enumerate(lines):
        direction = np.asarray(line["direction"], dtype=float)
        normal = np.array((-direction[1], direction[0]))
        coordinates = np.asarray(line["coordinates"], dtype=float)
        along = coordinates @ direction
        span = float(np.ptp(along))
        candidates: list[float] = []
        for other_index, other in enumerate(lines):
            if index == other_index:
                continue
            delta = abs(float(line["angle"]) - float(other["angle"])) % 180.0
            delta = min(delta, 180.0 - delta)
            if delta > 20.0:
                continue
            other_coordinates = np.asarray(other["coordinates"], dtype=float)
            other_along = other_coordinates @ direction
            other_span = float(np.ptp(other_along))
            overlap = min(float(np.max(along)), float(np.max(other_along))) - max(
                float(np.min(along)), float(np.min(other_along))
            )
            if overlap < 0.25 * min(span, other_span):
                continue
            separation = abs(
                float(
                    (
                        np.asarray(other["centre"], dtype=float)
                        - np.asarray(line["centre"], dtype=float)
                    )
                    @ normal
                )
            )
            if separation >= 1.0:
                candidates.append(separation)
        if candidates:
            nearest.append(min(candidates))
    return float(np.median(nearest)) if nearest else 50.0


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


def _off_node_planes(locations, mesh, cell: float):
    """Receivers nudged off the mesh's node planes, where the prism kernel is undefined.

    The analytic response of a prism has a logarithm of the distance to each corner, and a
    receiver that sits exactly on a corner makes it log(0): the forward response is NaN and the
    inversion cannot start. Flown readings never land there, but a walked block on flat ground
    has every sensor at the same height and the bin centres on a 25 m lattice, so its receivers
    sit on the mesh nodes by construction. Each coordinate on a node plane moves by a
    thousandth of a cell (2.5 cm at 25 m), far below any positioning accuracy.
    """

    nudged = np.array(locations, dtype=float, copy=True)
    step = max(cell * 1e-3, 1e-3)
    for axis in range(3):
        planes = np.unique(np.round(mesh.nodes[:, axis], 6))
        on_plane = np.isin(np.round(nudged[:, axis], 6), planes)
        nudged[on_plane, axis] += step
    return nudged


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


def _write_residuals(frame, indices, observed, predicted, path: Path, *, prepared=None):
    selected = frame.iloc[indices].copy()
    if prepared is not None:
        import geopandas as gpd

        locations = prepared["locations"]
        selected["source_easting_m"] = selected.geometry.x
        selected["source_northing_m"] = selected.geometry.y
        selected["source_gps_altitude_m"] = selected["gps_altitude_m"]
        selected.geometry = gpd.points_from_xy(locations[:, 0], locations[:, 1], crs=frame.crs)
        selected["easting_m"] = locations[:, 0]
        selected["northing_m"] = locations[:, 1]
        selected["gps_altitude_m"] = locations[:, 2]
        selected["terrain_m"] = prepared["topography"][:, 2]
        selected["agl_m"] = locations[:, 2] - prepared["topography"][:, 2]
        selected["uncertainty_nt"] = prepared["uncertainty"]
        selected["observation_selection"] = prepared["selection"]
        selected["removed_median_nt"] = prepared["removed_median_nt"]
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
    mvi_products: dict | None = None,
    inducing_field: tuple[float, float, float] | None = None,
    doi_index=None,
) -> tuple[Path, ...]:
    if scope_geometry is None or scope_geometry.is_empty:
        scope_geometry = frame.geometry.union_all().convex_hull
    scalar_full = _full_model(mesh, active, scalar_model)
    mvi_amplitude = None if vector is None else np.linalg.norm(vector, axis=1)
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
    outputs = list(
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

    from mining_pipeline.core import vector_io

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


def _terrain_values(eastings, northings, frame, dem_path: Path | None, settings):
    values = np.full(len(eastings), np.nan, dtype=float)
    epsg = settings.target_epsg
    vertical_offset = float(settings.dem_vertical_offset_m or 0.0)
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
            sampled[~invalid] += vertical_offset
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
