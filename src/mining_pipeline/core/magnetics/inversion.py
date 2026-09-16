"""Regional and target-scale SimPEG magnetic inversions."""

from __future__ import annotations

import functools
import json
import tempfile
from collections.abc import Sequence
from importlib.metadata import version as package_version
from pathlib import Path
from typing import TypedDict

import numpy as np

from mining_pipeline.core.magnetics import constraints as constraint_models
from mining_pipeline.core.magnetics import units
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
    constraint_paths: Sequence[Path] = (),
    ground_observations=None,
    ground_coverage=None,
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
        count = int(active.sum())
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
        doi_metadata: dict[str, object] = {
            "status": "NOT_ESTIMATED",
            "available_proxy": "Jacobian sensitivity",
            "display_min_sensitivity_percentile": settings.voxel_min_sensitivity_percentile,
        }
        if settings.depth_of_investigation:
            from scipy.interpolate import NearestNDInterpolator

            # The index needs two models that differ only in their reference. Sparse
            # (focused) models differ everywhere by construction, so the pair is smooth (L2)
            # and short: the production model is not used for the index, and neither is its
            # scale - the reference comes from the zero-reference run below.
            smooth_iterations = max(6, _iterations(settings, 8) // 2)
            doi_diagnostics: dict[str, object] = {}
            smooth = functools.partial(
                _doi_smooth_run,
                mesh,
                active,
                prepared,
                settings=settings,
                count=count,
                iterations=smooth_iterations,
                lower=bound_lower,
                upper=bound_upper,
                diagnostics=doi_diagnostics,
            )
            smooth_zero = smooth(0.0)
            reference = _doi_reference(smooth_zero, settings)
            centres = mesh.cell_centers[active]
            topography = np.asarray(prepared["topography"], float)
            surface = NearestNDInterpolator(topography[:, :2], topography[:, 2])(centres[:, :2])
            depth_below_surface = surface - centres[:, 2]
            scalar_fields["depth_below_surface_m"] = depth_below_surface
            if reference is None:
                # Saying nothing is the honest answer. An index formed against a reference at
                # the solver's own noise level reports every cell unconstrained whatever the
                # data say, and that reading is indistinguishable from a real one.
                doi_metadata = {
                    "status": "NOT_ESTIMATED",
                    "reason": (
                        "the smooth zero-reference inversion recovered no susceptibility scale "
                        "to set a second reference from, so any index would divide the "
                        "difference between two near-identical models by a near-zero number"
                    ),
                    "smooth_pair_convergence": doi_diagnostics,
                    "available_proxy": "Jacobian sensitivity",
                    "display_min_sensitivity_percentile": (
                        settings.voxel_min_sensitivity_percentile
                    ),
                }
            else:
                doi = depth_of_investigation_index(smooth_zero, smooth(reference), 0.0, reference)
                summary = doi_depth_summary(
                    doi,
                    depth_below_surface,
                    threshold=float(settings.doi_threshold),
                    bin_m=float(cell),
                )
                scalar_fields["doi_index"] = doi
                metrics[f"{scope}_doi_constrained_fraction"] = summary["constrained_fraction"]
                metrics[f"{scope}_doi_depth_m"] = (
                    summary["doi_depth_m"] if summary["doi_depth_m"] is not None else "not reached"
                )
                doi_metadata = {
                    "status": "ESTIMATED",
                    "method": (
                        "Oldenburg & Li (1999): two smooth (L2) scalar inversions of the same "
                        "data differing only in reference model; index = |m1 - m2| / "
                        "|ref1 - ref2|, clipped to [0, 1]. The sparse production model is used "
                        "for neither the pair nor its scale: focusing makes cell values "
                        "reference-dependent by construction and overstates the smooth scale."
                    ),
                    "reference_models_si": [0.0, reference],
                    "reference_basis": (
                        "p90 of the smooth zero-reference run"
                        if settings.doi_reference_susceptibility_si is None
                        else "configured"
                    ),
                    "threshold": float(settings.doi_threshold),
                    "constrained_fraction": summary["constrained_fraction"],
                    "doi_depth_m": summary["doi_depth_m"],
                    "depth_bin_m": float(cell),
                    "reading": (
                        "cells with doi_index below the threshold are constrained by the data; "
                        "doi_depth_m is the depth below surface where fewer than half the cells "
                        "remain constrained, or null if the whole core depth is constrained"
                    ),
                    "smooth_pair_convergence": doi_diagnostics,
                    "available_proxy": "Jacobian sensitivity",
                    "display_min_sensitivity_percentile": (
                        settings.voxel_min_sensitivity_percentile
                    ),
                }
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
                amplitude_upper=bound_upper if constrained else None,
            )
            amplitude = np.linalg.norm(vector, axis=1)
            mvi_products = units.vector_products(
                vector, prepared["amplitude"], prepared["inclination"], prepared["declination"]
            )
            strong = amplitude >= np.nanpercentile(amplitude, 90.0)
            remanent_fraction = (
                float(
                    mvi_products["remanent_si"][strong].sum() / max(amplitude[strong].sum(), 1e-12)
                )
                if strong.any()
                else float("nan")
            )
            metrics[f"{scope}_mvi_remanent_fraction_p90"] = remanent_fraction
            vector_path = _write_model(
                mesh,
                active,
                {
                    "magnetization_x_si": vector[:, 0],
                    "magnetization_y_si": vector[:, 1],
                    "magnetization_z_si": vector[:, 2],
                    "magnetization_amplitude_si": amplitude,
                    "magnetization_amplitude_a_per_m": mvi_products["amplitude_a_per_m"],
                    "magnetization_induced_si": mvi_products["induced_si"],
                    "magnetization_remanent_si": mvi_products["remanent_si"],
                    "magnetization_angle_to_field_deg": mvi_products["angle_to_field_deg"],
                    "magnetization_inclination_deg": mvi_products["inclination_deg"],
                    "magnetization_declination_deg": mvi_products["declination_deg"],
                    "apparent_koenigsberger": mvi_products["apparent_koenigsberger"],
                    "sensitivity": vector_sensitivity,
                    **(
                        {"doi_index": scalar_fields["doi_index"]}
                        if "doi_index" in scalar_fields
                        else {}
                    ),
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
                            "induced_si": "signed projection of the magnetisation on the inducing field",
                            "remanent_si": "magnitude perpendicular to the inducing field",
                            "apparent_koenigsberger": "remanent / |induced| per cell, capped at 99",
                            "remanent_fraction_p90": metrics.get(
                                f"{scope}_mvi_remanent_fraction_p90"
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
                    "regularization": {
                        "scalar": {
                            "model_bounds_si": [0.0, 1.0],
                            "sparse_norms": [1.0, 1.0, 1.0, 1.0],
                            "maximum_iterations": _iterations(settings, 8),
                            "maximum_irls_iterations": _irls_iterations(settings, 2),
                            "beta0_ratio": 2.0,
                        },
                        "mvi_cartesian": {
                            "component_bounds_si": [-10.0, 10.0],
                            "maximum_iterations": max(1, _iterations(settings, 7) - 1),
                            "maximum_irls_iterations": max(1, _irls_iterations(settings, 1) // 2),
                            "beta0_ratio": 10.0,
                        },
                        "mvi_spherical": {
                            "amplitude_sparse_norms": [0.0, 1.0, 1.0, 1.0],
                            "amplitude_lower_bound_si": 0.0,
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
        "selection": "evenly indexed across the ordered survey records",
    }


def _prepare_block_averaged(frame, settings: CampaignSettings):
    """Average readings into square bins sized to the inversion mesh core cell.

    Every production line contributes to every bin it crosses, the bin mean suppresses
    high-frequency sensor noise by roughly the square root of the reading count, and the bin
    count is grown until it fits ``max_inversion_observations`` so the budget is spent on spatial
    coverage instead of time order.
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
    observed = observed - np.median(observed)
    altitude = bin_means("gps_altitude_m")
    terrain = bin_means("terrain_m")
    if "uncertainty_nt" not in frame:
        uncertainty = np.full(len(observed), max(float(np.std(observed)) * 0.05, 1.0))
    else:
        # The bin mean is less noisy than a single reading, but never claim better than the floor.
        uncertainty = np.maximum(bin_means("uncertainty_nt") / np.sqrt(counts), 0.25)
        if settings.inversion_noise_floor_nt is not None:
            uncertainty = np.maximum(uncertainty, float(settings.inversion_noise_floor_nt))
    bin_x = np.array([float(np.mean(x[members])) for members in groups.values()])
    bin_y = np.array([float(np.mean(y[members])) for members in groups.values()])
    return {
        "indices": representative,
        "locations": np.column_stack((bin_x, bin_y, altitude)),
        "topography": np.column_stack((bin_x, bin_y, terrain)),
        "observed": observed,
        "uncertainty": uncertainty,
        "amplitude": float(frame["igrf_total_nt"].median()),
        "inclination": float(frame["igrf_inclination_deg"].median()),
        "declination": float(frame["igrf_declination_deg"].median()),
        "selection": f"block averages on {bin_size:.1f} m bins ({int(counts.sum())} readings)",
        "bin_size_m": float(bin_size),
        "readings_per_bin_median": float(np.median(counts)),
    }


def _iterations(settings: CampaignSettings | None, default: int) -> int:
    return int(getattr(settings, "inversion_max_iterations", default) or default)


def _irls_iterations(settings: CampaignSettings | None, default: int) -> int:
    value = getattr(settings, "inversion_irls_iterations", None)
    return default if value is None else int(value)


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


def _doi_smooth_run(
    mesh,
    active,
    prepared,
    doi_reference: float,
    *,
    settings,
    count: int,
    iterations: int,
    lower: np.ndarray | float,
    upper: np.ndarray | float,
    diagnostics: dict,
) -> np.ndarray:
    """One smooth (L2) scalar inversion at a fixed reference, for the DOI pair.

    Short, unfocused and identical between the two runs apart from the reference, which is the
    only difference the index is entitled to attribute to the data.
    """

    run_diagnostics: dict[str, object] = {}
    model, _predicted, _sensitivity = _scalar_inversion(
        mesh,
        active,
        prepared,
        diagnostics=run_diagnostics,
        settings=settings,
        reference_model=np.full(count, doi_reference),
        initial_model=np.full(count, max(doi_reference, 1e-4)),
        norms=(2.0, 2.0, 2.0, 2.0),
        irls_iterations=0,
        max_iterations=iterations,
        lower=lower,
        upper=upper,
    )
    diagnostics[f"reference_{doi_reference:g}"] = run_diagnostics
    return model


def _doi_reference(smooth_zero_model: np.ndarray, settings) -> float | None:
    """The second DOI reference, on the scale of the smooth run it will be compared against.

    Oldenburg & Li ask for two references that are plausible alternatives for the model under
    test. Two ways to get that wrong, and this survey found both. A constant chosen without
    looking at the data sits above everything the model recovered - 0.02 SI against a median of
    0.00075 - so both runs are dragged further than the model ever goes and the index saturates
    at 1 whatever the data say. Taking it from the *sparse* production model is subtler but also
    wrong: focusing concentrates susceptibility, so its p90 overstates the scale of the smooth
    pair that actually parameterises the index.

    So the reference comes from the first smooth run, at zero reference, which is the same
    solver on the same data with the same regularisation as the run it will be differenced
    against. ``None`` means the smooth model recovered nothing to set a scale from, and a DOI
    computed against a reference near zero would divide solver noise by solver noise and report
    the whole block unconstrained - the very artefact this is here to avoid.
    """

    configured = settings.doi_reference_susceptibility_si
    if configured is not None:
        return float(configured)
    finite = np.asarray(smooth_zero_model, float)
    finite = finite[np.isfinite(finite)]
    if not finite.size:
        return None
    reference = float(np.percentile(finite, 90.0))
    # Below this the separation is not meaningfully above what the two runs differ by from
    # convergence alone, and the index would be noise normalised by noise.
    scale = float(np.max(np.abs(finite))) if finite.size else 0.0
    if reference <= 0.0 or reference < 0.01 * scale:
        return None
    return reference


def depth_of_investigation_index(
    model_a: np.ndarray,
    model_b: np.ndarray,
    reference_a: float,
    reference_b: float,
) -> np.ndarray:
    """Oldenburg & Li (1999) DOI index, clipped to [0, 1].

    Two inversions of the same data that differ only in their reference model agree where the
    data constrain the model and drift toward their references where they do not. The index is
    the recovered difference normalised by the reference difference: ~0 constrained, ~1 not.
    """

    denominator = abs(float(reference_a) - float(reference_b))
    if denominator <= 0.0:
        raise MagneticCampaignError("DOI needs two distinct reference models")
    index = np.abs(np.asarray(model_a, float) - np.asarray(model_b, float)) / denominator
    return np.clip(index, 0.0, 1.0)


class DoiSummary(TypedDict):
    constrained_fraction: float
    doi_depth_m: float | None
    bins: int


def doi_depth_summary(
    doi: np.ndarray,
    depth_below_surface_m: np.ndarray,
    *,
    threshold: float,
    bin_m: float,
) -> DoiSummary:
    """Summarise a DOI field: constrained fraction and the depth at which constraint is lost.

    Cells are binned by depth below the local surface; the DOI depth is the top of the first bin
    in which fewer than half the cells are constrained (index < ``threshold``). ``None`` when every
    bin stays constrained, meaning the data constrain the whole core depth.
    """

    doi = np.asarray(doi, float)
    depth = np.asarray(depth_below_surface_m, float)
    valid = np.isfinite(doi) & np.isfinite(depth)
    if not valid.any():
        return {"constrained_fraction": 0.0, "doi_depth_m": None, "bins": 0}
    doi, depth = doi[valid], depth[valid]
    constrained = doi < threshold
    edges = np.arange(0.0, float(depth.max()) + bin_m, bin_m)
    doi_depth: float | None = None
    for lower, upper in zip(edges[:-1], edges[1:], strict=False):
        in_bin = (depth >= lower) & (depth < upper)
        if in_bin.sum() == 0:
            continue
        if constrained[in_bin].mean() < 0.5:
            doi_depth = float(lower)
            break
    return {
        "constrained_fraction": float(constrained.mean()),
        "doi_depth_m": doi_depth,
        "bins": int(len(edges) - 1),
    }


def _scalar_inversion(
    mesh,
    active,
    prepared,
    *,
    diagnostics: dict | None = None,
    settings=None,
    reference_model: np.ndarray | None = None,
    initial_model: np.ndarray | None = None,
    norms: Sequence[float] = (1.0, 1.0, 1.0, 1.0),
    irls_iterations: int | None = None,
    max_iterations: int | None = None,
    lower=0.0,
    upper=1.0,
):
    """Scalar susceptibility inversion.

    ``norms`` of 1 (default) give the focused production model; ``norms`` of 2 with
    ``irls_iterations=0`` give a smooth model cooled to the target misfit, which is what the
    depth-of-investigation pair needs. ``lower`` and ``upper`` may be per-cell arrays from
    petrophysical constraints.
    """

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
        reference_model=np.zeros(count) if reference_model is None else np.asarray(reference_model),
        norms=list(norms),
    )
    optimizer = optimization.ProjectedGNCG(
        maxIter=max_iterations or _iterations(settings, 8),
        lower=lower,
        upper=upper,
        maxIterLS=12,
        cg_maxiter=12,
        cg_rtol=1e-3,
    )
    problem = inverse_problem.BaseInvProblem(misfit, regularizer, optimizer)
    irls = _irls_iterations(settings, 2) if irls_iterations is None else int(irls_iterations)
    history = directives.SaveOutputEveryIteration(on_disk=False)
    if irls > 0:
        schedule = [directives.UpdateIRLS(max_irls_iterations=irls, f_min_change=1e-3)]
    else:
        # Smooth: cool beta until the target misfit is met, then stop.
        schedule = [
            directives.BetaSchedule(coolingFactor=2.0, coolingRate=1),
            directives.TargetMisfit(chifact=1.0),
        ]
    runner = inversion.BaseInversion(
        problem,
        directiveList=[
            directives.UpdateSensitivityWeights(),
            directives.BetaEstimate_ByEig(beta0_ratio=2.0, random_seed=0),
            *schedule,
            directives.UpdatePreconditioner(),
            history,
        ],
    )
    start = np.full(count, 1e-4) if initial_model is None else np.asarray(initial_model, float)
    model = runner.run(start)
    predicted = simulation.dpred(model)
    sensitivity = np.sqrt(np.maximum(simulation.getJtJdiag(model), 0.0))
    if diagnostics is not None:
        diagnostics.update(_optimizer_diagnostics(optimizer, problem))
        diagnostics["norms"] = [float(value) for value in norms]
        diagnostics["history"] = _history(history)
    return model, predicted, sensitivity


def _history(directive) -> dict[str, list[float]]:
    """Per-iteration beta, data misfit and model norm, for the convergence sheet."""

    result: dict[str, list[float]] = {}
    for name in ("beta", "phi_d", "phi_m"):
        values = getattr(directive, name, None)
        try:
            result[name] = [float(v) for v in (values or [])]
        except (TypeError, ValueError):
            result[name] = []
    return result


def _vector_inversion(
    mesh, active, prepared, *, diagnostics: dict | None = None, settings=None, amplitude_upper=None
):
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
        maxIter=max(1, _iterations(settings, 7) - 1),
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
            directives.UpdateIRLS(
                max_irls_iterations=max(1, _irls_iterations(settings, 1) // 2), f_min_change=1e-3
            ),
            directives.UpdatePreconditioner(),
            directives.BetaEstimate_ByEig(beta0_ratio=10.0, random_seed=0),
        ],
    )
    cartesian = runner.run(np.full(3 * count, 1e-4))
    cartesian_diagnostics = _optimizer_diagnostics(optimizer, problem)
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
    if amplitude_upper is not None:
        # A measured susceptibility caps the magnetisation amplitude of the cells it binds;
        # the direction stays free, which is the whole point of the vector model.
        upper[:count] = np.minimum(upper[:count], np.asarray(amplitude_upper, dtype=float))
    optimizer = optimization.ProjectedGNCG(
        maxIter=_iterations(settings, 8),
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
    history = directives.SaveOutputEveryIteration(on_disk=False)
    runner = inversion.BaseInversion(
        spherical_problem,
        directiveList=[
            directives.SphericalUnitsWeights(
                amplitude=wires.amp,  # ty: ignore[unresolved-attribute]
                angles=[theta, phi],
            ),
            directives.ProjectSphericalBounds(),
            directives.UpdateIRLS(
                max_irls_iterations=_irls_iterations(settings, 2), f_min_change=1e-4
            ),
            directives.UpdateSensitivityWeights(),
            directives.UpdatePreconditioner(),
            history,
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
    if diagnostics is not None:
        diagnostics.update(
            {
                "cartesian": cartesian_diagnostics,
                "spherical": {
                    **_optimizer_diagnostics(optimizer, spherical_problem),
                    "history": _history(history),
                },
            }
        )
    return vector, predicted, sensitivity


def _optimizer_diagnostics(optimizer, problem) -> dict[str, float | int | bool | None]:
    iterations = int(getattr(optimizer, "iter", 0))
    maximum = int(getattr(optimizer, "maxIter", 0))

    def finite_value(value):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if np.isfinite(number) else None

    function_change = None
    function_tolerance = None
    step_norm = None
    step_tolerance = None
    projected_gradient_norm = None
    try:
        if iterations:
            function_change = finite_value(abs(optimizer.f - optimizer.f_last))
            function_tolerance = finite_value(optimizer.tolF * (1.0 + abs(optimizer.f0)))
            step_norm = finite_value(np.linalg.norm(optimizer.xc - optimizer.x_last))
            step_tolerance = finite_value(optimizer.tolX * (1.0 + np.linalg.norm(optimizer.x0)))
        projected_gradient_norm = finite_value(
            np.linalg.norm(optimizer.projection(optimizer.xc - optimizer.g) - optimizer.xc)
        )
    except (AttributeError, TypeError, ValueError):
        pass
    function_tolerance_reached = bool(
        function_change is not None
        and function_tolerance is not None
        and function_change <= function_tolerance
    )
    step_tolerance_reached = bool(
        step_norm is not None and step_tolerance is not None and step_norm <= step_tolerance
    )
    gradient_tolerance = finite_value(getattr(optimizer, "tolG", None))
    gradient_tolerance_reached = bool(
        projected_gradient_norm is not None
        and gradient_tolerance is not None
        and projected_gradient_norm <= gradient_tolerance
    )
    return {
        "iterations": iterations,
        "maximum_iterations": maximum,
        "iteration_limit_reached": bool(maximum and iterations >= maximum),
        "function_change": function_change,
        "function_tolerance": function_tolerance,
        "function_tolerance_reached": function_tolerance_reached,
        "step_norm": step_norm,
        "step_tolerance": step_tolerance,
        "step_tolerance_reached": step_tolerance_reached,
        "projected_gradient_norm": projected_gradient_norm,
        "gradient_tolerance": gradient_tolerance,
        "gradient_tolerance_reached": gradient_tolerance_reached,
        "optimizer_tolerance_reached": bool(
            function_tolerance_reached or step_tolerance_reached or gradient_tolerance_reached
        ),
        "phi_d": finite_value(getattr(problem, "phi_d", None)),
        "phi_m": finite_value(getattr(problem, "phi_m", None)),
        "beta": finite_value(getattr(problem, "beta", None)),
    }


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
            ("MVI_Induced", _full_model(mesh, active, mvi_products["induced_si"]), "SI along field")
        )
        model_sets.append(
            (
                "MVI_Remanent",
                _full_model(mesh, active, mvi_products["remanent_si"]),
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
                doi_index=doi_index,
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
        values["doi_index"] = np.asarray(doi_index, dtype=float)[selected]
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
                "induced_si",
                "remanent_si",
                "angle_to_field_deg",
                "inclination_deg",
                "declination_deg",
                "amplitude_a_per_m",
                "apparent_koenigsberger",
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
