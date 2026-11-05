"""Regional and target-scale SimPEG magnetic inversions."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.metadata import version as package_version
from pathlib import Path
from time import perf_counter
from typing import Any

import numpy as np

from mining_pipeline.core.magnetics import cache, units
from mining_pipeline.core.magnetics import constraints as constraint_models
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.depth_of_investigation import (
    assessment_region,
    estimate_scalar_doi,
    judged_doi,
    sensitivity_doi,
)
from mining_pipeline.core.magnetics.field_basis import uniform_grid_field
from mining_pipeline.core.magnetics.model_quality import fit_quality
from mining_pipeline.core.magnetics.response_validation import (
    off_node_planes,
    original_observation_identity,
    validate_original_response,
    write_response_validation,
)
from mining_pipeline.core.magnetics.solvers import (
    _irls_iterations,
    _iterations,
    _scalar_inversion,
    _vector_inversion,
)


@dataclass(frozen=True)
class _FitDelivery:
    """What every model of one scope shares when its fit is written out and checked."""

    mesh: Any
    active: Any
    frame: Any
    prepared: dict
    cell: float
    prepared_hash: str
    settings: CampaignSettings
    scope_dir: Path
    scope: str

    def deliver(self, kind, model, predicted, model_path, outputs, response_validation):
        """Write the residuals, check the original response when enabled, return RMSE and nRMS.

        ``kind`` is ``scalar`` or ``mvi``; ``outputs`` and ``response_validation`` collect the
        written files and the validation record in the order the scope reports them.
        """

        label = "Scalar" if kind == "scalar" else "MVI"
        prepared = self.prepared
        residual_path = _write_residuals(
            self.frame,
            prepared["indices"],
            prepared["observed"],
            predicted,
            self.scope_dir / f"{self.scope}_{label}_Data_Residuals_v01.parquet",
            prepared=prepared,
        )
        outputs.extend((model_path, residual_path))
        if self.settings.inversion_validate_original_response:
            checked = validate_original_response(
                self.mesh,
                self.active,
                model,
                self.frame,
                prepared,
                model_type="scalar" if kind == "scalar" else "vector",
                batch_size=self.settings.inversion_validation_batch_size,
                centroid_predicted=predicted,
                cell_size_m=self.cell,
                numba_threads=self.settings.inversion_numba_threads,
            )
            checked_paths, response_validation[kind] = write_response_validation(
                checked,
                self.scope_dir / f"{self.scope}_{label}",
                model_path=model_path,
                prepared_sha256=self.prepared_hash,
            )
            outputs.extend(checked_paths)
        misfit = prepared["observed"] - predicted
        rmse = float(np.sqrt(np.mean(np.square(misfit))))
        nrms = float(np.sqrt(np.mean(np.square(misfit / prepared["uncertainty"]))))
        return rmse, nrms


def run_inversions(
    observations,
    targets,
    output_dir: Path,
    settings: CampaignSettings,
    *,
    mode: str,
    render_products,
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
    campaign_context = dict(context or {})
    metrics: dict[str, float | int | str] = {
        "inversion_mode": mode,
        "inversion_scopes": len(scopes),
        "inversion_skipped_blocks": ",".join(skipped_blocks),
    }
    identity = (
        cache.solver_identity(dem_path, constraint_paths=constraint_paths, settings=settings)
        if mode in {"auto", "both"}
        else None
    )
    for scope, frame, depth, regional, scope_geometry in scopes:
        scope_dir = output_dir / scope
        scope_dir.mkdir(parents=True, exist_ok=True)
        walked_scope = scope.startswith(GROUND_SCOPE_PREFIX)
        scope_context = campaign_context
        if walked_scope and settings.provisional_decision_use is not None:
            # The licence accepts its walking surveys, so only a walked block's record carries
            # the acceptance beside the campaign's status; a flown block of the same campaign is
            # judged on the campaign's status alone.
            scope_context = {
                **campaign_context,
                "provisional_decision_use": dict(settings.provisional_decision_use),
            }
        prepared = _prepare(frame, settings)
        metrics[f"{scope}_observations"] = len(prepared["observed"])
        metrics[f"{scope}_production_lines"] = int(frame["line_id"].nunique())
        cell, representative_spacing, representative_agl = _mesh_resolution(
            frame, regional=regional
        )
        prepared_hash = cache.prepared_digest(
            prepared, (cell, representative_spacing, representative_agl), depth, scope_geometry
        )
        mesh, active = _mesh(prepared["locations"], prepared["topography"], cell, depth)
        prepared["locations"] = off_node_planes(prepared["locations"], mesh, cell)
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
        depths, core = assessment_region(
            mesh, active, prepared, footprint=scope_geometry, core_depth_m=depth
        )
        volumes = np.prod(mesh.h_gridded[active], axis=1)
        started = perf_counter()
        pair_fields, pair_metadata = estimate_scalar_doi(
            mesh,
            active,
            prepared,
            settings=settings,
            lower=bound_lower,
            upper=bound_upper,
            footprint=scope_geometry,
            core_depth_m=depth,
        )
        if settings.reference_pair_requested:
            pair_metadata["elapsed_seconds"] = perf_counter() - started
        doi_fields, doi_metadata = judged_doi(
            (pair_fields, pair_metadata),
            sensitivity_doi(
                mesh,
                active,
                scalar_sensitivity,
                settings=settings,
                depths=depths,
                core=core,
                applies_to="scalar susceptibility",
            ),
            settings=settings,
            volumes=volumes,
            core=core,
        )
        scalar_fields = {
            "susceptibility_si": scalar_model,
            "sensitivity": scalar_sensitivity,
            **doi_fields,
            "depth_below_surface_m": depths,
        }
        _doi_metrics(metrics, f"{scope}_doi", doi_metadata)
        scalar_path = _write_model(
            mesh,
            active,
            scalar_fields,
            scope_dir / f"{scope}_Scalar_Susceptibility_Model_v01.vtu",
            settings.target_epsg,
        )
        response_validation: dict[str, object] = {}
        fit = _FitDelivery(
            mesh, active, frame, prepared, cell, prepared_hash, settings, scope_dir, scope
        )
        scalar_rmse, scalar_nrms = fit.deliver(
            "scalar", scalar_model, scalar_predicted, scalar_path, outputs, response_validation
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
        mvi_doi_fields: dict[str, np.ndarray] = {}
        mvi_doi_metadata: dict[str, object] = {
            "status": "NOT_ESTIMATED",
            "reason": "No MVI model was run.",
        }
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
            mvi_doi_fields, mvi_doi_metadata = judged_doi(
                (
                    {},
                    {
                        "status": "NOT_ESTIMATED",
                        "reason": "The reference-model pair is run for the scalar model; it "
                        "does not establish the vector model's resolution.",
                    },
                ),
                sensitivity_doi(
                    mesh,
                    active,
                    vector_sensitivity,
                    settings=settings,
                    depths=depths,
                    core=core,
                    applies_to="MVI magnetisation, three Cartesian components combined",
                ),
                settings=settings,
                volumes=volumes,
                core=core,
            )
            _doi_metrics(metrics, f"{scope}_mvi_doi", mvi_doi_metadata)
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
                    **mvi_doi_fields,
                    "depth_below_surface_m": depths,
                },
                scope_dir / f"{scope}_MVI_Sparse_Spherical_Model_v01.vtu",
                settings.target_epsg,
            )
            vector_rmse, vector_nrms = fit.deliver(
                "mvi", vector, vector_predicted, vector_path, outputs, response_validation
            )
            metrics[f"{scope}_mvi_rmse_nt"] = vector_rmse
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
        ensemble_metadata = None
        if settings.inversion_sensitivity_ensemble:
            import pyvista as pv

            from mining_pipeline.core.magnetics.ensemble import run as run_ensemble

            ensemble_fields, ensemble_metadata = run_ensemble(
                mesh,
                active,
                prepared,
                settings,
                scalar=scalar_model,
                vector=vector,
                baseline_quality=quality,
                scalar_options={
                    "reference_model": constraint_model.reference if constrained else None,
                    "initial_model": np.maximum(constraint_model.reference, 1e-4)
                    if constrained
                    else None,
                    "lower": bound_lower,
                    "upper": bound_upper,
                },
            )
            for kind, fields in ensemble_fields.items():
                saved_path = scalar_path if kind == "scalar" else vector_path
                saved = pv.read(saved_path)
                for quantity, values in fields.items():
                    saved.cell_data[quantity] = _full_model(mesh, active, values)
                saved.save(saved_path)
        qgis_outputs = render_products(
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
            scope_context,
            mvi_products=mvi_products,
            inducing_field=inducing_field,
            doi_index={
                quantity: fields["doi_index"]
                for quantity, fields in (
                    ("susceptibility", scalar_fields),
                    ("mvi_amplitude", mvi_doi_fields),
                )
                if "doi_index" in fields
            },
            model_metadata={
                "model_quality": quality,
                "depth_of_investigation": doi_metadata,
                "mvi_depth_of_investigation": mvi_doi_metadata,
            },
        )
        outputs.extend(qgis_outputs)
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
                    "observation_uncertainty_nt": _uncertainty_summary(prepared),
                    "original_observation_sha256": prepared["original_observation_sha256"],
                    "original_response_validation": response_validation
                    or {
                        "status": "NOT_EXECUTED",
                        "reason": "Original-receiver validation is not enabled; compressed fits do not establish original-data agreement.",
                    },
                    "observed_field": "levelled_nt with the selected median removed",
                    "inducing_field": {
                        **prepared.get("field_metadata", {}),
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
                            "coordinate_axes": "x grid easting; y grid northing; z up",
                            "declination_reference": "projected grid north",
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
                    "sensitivity_ensemble": ensemble_metadata,
                    "regularization_length_scale": settings.inversion_regularization_scale,
                    "data_reference": {
                        "method": "Median removed from the selected corrected TMI anomaly",
                        "removed_median_nt": prepared["removed_median_nt"],
                    },
                    "forward_physics": {
                        "method": "Linear prism TMI projection in the inducing field direction",
                        "self_demagnetization": "not modelled",
                        "sensitivity": "Jacobian column norm with each reading divided by its uncertainty; not a resolution estimate",
                        "vector_sensitivity": "the same, combined over the three Cartesian components",
                    },
                    "uncertainty": scope_context.get(
                        "inversion_uncertainty_basis",
                        "propagated sensor, base, leveling and position uncertainty",
                    ),
                    "uncertainty_min_nt": float(np.min(prepared["uncertainty"])),
                    "uncertainty_median_nt": float(np.median(prepared["uncertainty"])),
                    "uncertainty_max_nt": float(np.max(prepared["uncertainty"])),
                    "scalar_assumption": "induced magnetization parallel to IGRF-14",
                    "mvi": "Cartesian smooth start followed by sparse spherical inversion",
                    "depth_of_investigation": doi_metadata,
                    "mvi_depth_of_investigation": mvi_doi_metadata,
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
                            if scope_context.get("campaign_status") != "PRODUCTION"
                            else "PRODUCTION_CORRECTED"
                        )
                        + (
                            "_WITH_PETROPHYSICAL_CONSTRAINTS"
                            if constrained
                            else "_WITHOUT_PETROPHYSICAL_CONSTRAINTS"
                        )
                    ),
                    **scope_context,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        outputs.append(metadata)
        if identity is not None:
            outputs.append(
                cache.seal_scope(scope_dir, prepared_sha256=prepared_hash, identity=identity)
            )
    return tuple(outputs), metrics


def _doi_metrics(metrics: dict, prefix: str, record: dict) -> None:
    if record.get("status") == "ESTIMATED":
        metrics[f"{prefix}_constrained_fraction"] = record["constrained_fraction"]
        metrics[f"{prefix}_depth_m"] = record["doi_depth_m"]
        metrics[f"{prefix}_basis"] = str(record["basis"])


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
        if int(observations["line_id"].nunique()) < settings.inversion_min_lines_per_scope:
            return [], tuple(block_ids) or ("regional",)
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
    membership = np.full(len(frame), -1, dtype=np.int64)
    membership[indices] = np.arange(len(indices))
    weights = np.zeros(len(frame), dtype=float)
    weights[indices] = 1.0
    return {
        "indices": indices,
        "locations": locations,
        "topography": topography,
        "observed": observed,
        "removed_median_nt": removed_median,
        "uncertainty": uncertainty,
        **uniform_grid_field(selected, settings.target_epsg),
        "selection": "evenly indexed across the ordered survey records",
        "source_row_to_observation": membership,
        "source_weights": weights,
        "source_observation_count": len(frame),
        "original_observation_sha256": original_observation_identity(frame),
        "noise_floor_nt": settings.inversion_noise_floor_nt,
    }


def _bin_spread(x: np.ndarray, y: np.ndarray, values: np.ndarray, groups) -> np.ndarray:
    """Each bin's readings' scatter about a plane fitted to them, in nT; 0 where a bin has too
    few readings to show any.

    The model is evaluated at the bin's mean position. A field that changes linearly across the
    bin averages exactly to its value there, but its curvature does not, and over a steep
    near-surface source the curvature is far larger than the sensor noise. The scatter about the
    plane is of the order of that difference, so it is the bin's representation error.
    """

    out = np.zeros(len(groups))
    for ordinal, members in enumerate(groups.values()):
        if len(members) < 4:
            continue
        design = np.column_stack(
            (np.ones(len(members)), x[members] - x[members].mean(), y[members] - y[members].mean())
        )
        own = values[members]
        kept = np.isfinite(own)
        if kept.sum() < 4:
            continue
        coefficients, *_ = np.linalg.lstsq(design[kept], own[kept], rcond=None)
        residual = own[kept] - design[kept] @ coefficients
        out[ordinal] = float(np.sqrt(np.sum(residual**2) / (kept.sum() - 3)))
    return out


def _prepare_block_averaged(frame, settings: CampaignSettings):
    """Average readings into square bins sized to the inversion mesh core cell.

    All contributing readings are retained through their means. Aggregate uncertainties include
    correlated base, line and position errors, so averaging cannot divide them by sqrt(n). Each
    bin's uncertainty also carries its representation error (:func:`_bin_spread`): the model is
    evaluated at the bin's mean position, which a bin mean over a steep source does not equal.
    """

    import pandas as pd

    cell = _base_cell(frame, regional=True)
    x = frame.geometry.x.to_numpy(float)
    y = frame.geometry.y.to_numpy(float)
    if not (np.isfinite(x).all() and np.isfinite(y).all()):
        raise MagneticCampaignError("every reading given to an inversion needs a finite position")
    cap = settings.max_inversion_observations
    bin_size = cell
    while True:
        keys = pd.DataFrame(
            {
                "bx": np.floor(x / bin_size).astype(np.int64),
                "by": np.floor(y / bin_size).astype(np.int64),
            }
        )
        groups = keys.groupby(["bx", "by"], sort=False).indices
        if len(groups) <= cap:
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
        reading = np.full(len(observed), max(float(np.std(observed)) * 0.05, 1.0))
    else:
        reading = np.maximum(bin_means("uncertainty_nt"), 0.25)
    if settings.inversion_noise_floor_nt is not None:
        reading = np.maximum(reading, float(settings.inversion_noise_floor_nt))
    spread = _bin_spread(x, y, frame["levelled_nt"].to_numpy(float), groups)
    uncertainty = np.hypot(reading, spread)
    bin_x = np.array([float(np.mean(x[members])) for members in groups.values()])
    bin_y = np.array([float(np.mean(y[members])) for members in groups.values()])
    membership = np.empty(len(frame), dtype=np.int64)
    weights = np.empty(len(frame), dtype=float)
    for ordinal, members in enumerate(groups.values()):
        membership[members] = ordinal
        weights[members] = 1.0 / len(members)
    return {
        "indices": representative,
        "locations": np.column_stack((bin_x, bin_y, altitude)),
        "topography": np.column_stack((bin_x, bin_y, terrain)),
        "observed": observed,
        "removed_median_nt": removed_median,
        "uncertainty": uncertainty,
        "reading_uncertainty": reading,
        "representation_uncertainty": spread,
        **uniform_grid_field(frame, settings.target_epsg),
        "selection": f"block averages on {bin_size:.1f} m bins ({int(counts.sum())} readings)"
        + (
            f"; widened from the {cell:.1f} m mesh cell to stay within {cap} observations"
            if bin_size > cell
            else ""
        ),
        "bin_size_m": float(bin_size),
        "mesh_cell_m": float(cell),
        "readings_per_bin_median": float(np.median(counts)),
        "source_row_to_observation": membership,
        "source_weights": weights,
        "source_observation_count": len(frame),
        "original_observation_sha256": original_observation_identity(frame),
        "noise_floor_nt": settings.inversion_noise_floor_nt,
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


def _write_model(mesh, active, models, path: Path, epsg: int):
    full = {}
    for name, values in models.items():
        array = np.full(mesh.nC, np.nan)
        array[active] = values
        full[name] = array
    vtk = mesh.to_vtk(models=full).cast_to_unstructured_grid()
    vtk.field_data["crs_epsg"] = np.array([epsg], dtype=np.int32)
    if "magnetization_declination_deg" in models:
        vtk.field_data["magnetization_coordinate_axes"] = ["x grid easting; y grid northing; z up"]
        vtk.field_data["magnetization_declination_reference"] = ["projected grid north"]
    vtk.save(path)
    return path


def _uncertainty_summary(prepared) -> dict[str, float]:
    """The median and 95th percentile of the uncertainty the fit used and, for block-averaged
    bins, of its two parts: the readings' own and the representation error."""

    out = {}
    for key, label in (
        ("uncertainty", "fit"),
        ("reading_uncertainty", "reading"),
        ("representation_uncertainty", "representation"),
    ):
        if key in prepared:
            values = np.asarray(prepared[key], float)
            out[f"{label}_median"] = float(np.median(values))
            out[f"{label}_p95"] = float(np.percentile(values, 95))
    return out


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
        # A block-averaged bin's uncertainty is its readings' and its representation error
        # together; both parts are kept so a reader can tell sensor noise from binning.
        for key in ("reading_uncertainty", "representation_uncertainty"):
            if key in prepared:
                selected[f"{key}_nt"] = prepared[key]
        selected["observation_selection"] = prepared["selection"]
        selected["removed_median_nt"] = prepared["removed_median_nt"]
    selected["observed_nt"] = observed
    selected["predicted_nt"] = predicted
    selected["residual_nt"] = observed - predicted
    selected.to_parquet(path, index=False, compression="zstd")
    return path


def _safe_token(value: str) -> str:
    return "".join(character if character.isalnum() else "_" for character in value).strip("_")


def _terrain_values(eastings, northings, frame, dem_path: Path | None, settings):
    values = np.full(len(eastings), np.nan, dtype=float)
    if dem_path is not None and Path(dem_path).is_file():
        from mining_pipeline.core.terrain.terrain_sampling import RasterTerrain

        values[:] = RasterTerrain(
            dem_path,
            epsg=settings.target_epsg,
            fallback=np.nan,
            offset=float(settings.dem_vertical_offset_m or 0.0),
        )(eastings, northings)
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
