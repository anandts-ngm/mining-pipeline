"""Regional and target-scale SimPEG magnetic inversions."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.magnetics import base_fits, cache, units
from mining_pipeline.core.magnetics import constraints as constraint_models
from mining_pipeline.core.magnetics.contracts import (
    CampaignSettings,
    CampaignStatus,
    MagneticCampaignError,
)
from mining_pipeline.core.magnetics.depth_of_investigation import (
    assessment_region,
    judged_doi,
    sensitivity_doi,
)
from mining_pipeline.core.magnetics.field_basis import uniform_grid_field
from mining_pipeline.core.magnetics.inversion_mesh import (
    refine_ground,
    surface_levels,
    surface_record,
)
from mining_pipeline.core.magnetics.inversion_scopes import (
    GROUND_ELEVATION_NOTE,
    Scope,
    _terrain_values,
    footprint_basis,
    inversion_scopes,
    posterior_withheld,
)
from mining_pipeline.core.magnetics.model_quality import (
    AMPLITUDE_AT_BOUND,
    IN_CORE,
    MVI_STAGES,
    SUSCEPTIBILITY_AT_BOUND,
    ZERO_BOUND_TOLERANCE_SI,
    held_at_bounds,
    mvi_model_stage,
    mvi_stage,
    settings_fit_quality,
)
from mining_pipeline.core.magnetics.receiver_heights import original_readings, stand_above_ground
from mining_pipeline.core.magnetics.repeat_pairs import bin_planes
from mining_pipeline.core.magnetics.response_validation import (
    off_node_planes,
    original_observation_identity,
    validate_original_response,
    write_response_validation,
)
from mining_pipeline.core.magnetics.smoothing import smoothing_record
from mining_pipeline.core.magnetics.solvers import _irls_iterations, _iterations
from mining_pipeline.core.model_support import BOUND_RELATIVE_TOLERANCE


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
    geometry: Any = None
    depth: float = 0.0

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


NO_MVI_DOI = {"status": "NOT_ESTIMATED", "reason": "No MVI model was run."}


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
    ground_context: dict | None = None,
    areas: Sequence[tuple[str, Any]] = (),
):
    """Invert every survey block: the flown ones from ``observations``, the walked ones from
    ``ground_observations``. Either may be absent; at least one block has to qualify.

    ``context`` is what each flown scope's record and products say of its campaign (its status,
    production checks, flight days, uncertainty basis and data gaps), ``ground_context`` the
    same of the walking campaign for each walked scope. A walked scope takes ``context`` where
    no ``ground_context`` is given, which only a walking survey on its own may do: there the
    campaign is the walking one.

    ``areas`` (name and polygon) take the blocks' place: each area is inverted with every
    reading of each kind within ``inversion_area_margin_m`` of it, and drawn inside it alone.
    """

    if mode not in {"auto", "scalar", "both"}:
        raise MagneticCampaignError(f"unsupported inversion mode: {mode}")
    if observations is not None and ground_observations is not None and ground_context is None:
        # A flown campaign's status and checks are not the walking campaign's: without its own
        # context a walked block would be recorded as production-corrected once the flown
        # survey is.
        raise ValueError("a flown campaign's walked blocks need the walking campaign's context")
    output_dir.mkdir(parents=True, exist_ok=True)
    scopes, skipped_blocks = inversion_scopes(
        observations,
        targets,
        settings,
        coverage=coverage,
        ground_observations=ground_observations,
        ground_coverage=ground_coverage,
        dem_path=dem_path,
        areas=areas,
    )
    if not scopes:
        raise MagneticCampaignError(
            "no survey block has enough production lines for 3D inversion "
            f"(minimum {settings.inversion_min_lines_per_scope})"
        )
    outputs: list[Path] = []
    metrics: dict[str, float | int | str] = {
        "inversion_mode": mode,
        "inversion_scopes": len(scopes),
        "inversion_skipped_blocks": ",".join(skipped_blocks),
    }
    for scope in scopes:
        identity = (
            cache.solver_identity(
                dem_path, constraint_paths=constraint_paths, settings=scope.settings
            )
            if mode in {"auto", "both"}
            else None
        )
        _invert_scope(
            scope,
            output_dir / scope.name,
            mode=mode,
            render_products=render_products,
            dem_path=dem_path,
            context=dict(
                (context if not scope.walked or ground_context is None else ground_context) or {}
            ),
            constraint_paths=constraint_paths,
            identity=identity,
            outputs=outputs,
            metrics=metrics,
        )
    return tuple(outputs), metrics


def _invert_scope(
    scope: Scope,
    scope_dir: Path,
    *,
    mode,
    render_products,
    dem_path,
    context,
    constraint_paths,
    identity,
    outputs,
    metrics,
) -> None:
    """One scope's scalar and MVI models, their DOI and ensemble, products and record."""

    name, frame, depth, settings = scope.name, scope.frame, scope.depth, scope.settings
    scope_dir.mkdir(parents=True, exist_ok=True)
    # Each acceptance covers one kind of survey, so only that kind's records carry it beside its
    # campaign's status: the walking surveys' a walked block's, the flown survey's a flown
    # block's. A block of the other kind inverted in the same run is judged without it.
    if scope.walked and settings.provisional_decision_use is not None:
        context = {**context, "provisional_decision_use": dict(settings.provisional_decision_use)}
    elif not scope.walked and settings.flown_decision_use is not None:
        context = {**context, "flown_decision_use": dict(settings.flown_decision_use)}
    prepared = _prepare(
        frame, settings, level=scope.level, position=_position_error(frame, settings)
    )
    metrics[f"{name}_observations"] = len(prepared["observed"])
    metrics[f"{name}_production_lines"] = int(frame["line_id"].nunique())
    cell, spacing, agl = _mesh_resolution(frame, regional=scope.regional)
    # The smoothing lengths are declared in model cells or line spacings (``smoothing.py``).
    prepared["model_cell_m"], prepared["line_spacing_m"] = cell, spacing
    if settings.continues_readings:
        from mining_pipeline.core.magnetics.continuation import continue_readings

        prepared = continue_readings(
            frame,
            prepared,
            settings,
            line_spacing_m=spacing,
            reference=lambda field: _data_reference(field, scope.level),
        )
    prepared_hash = cache.prepared_digest(prepared, (cell, spacing, agl), depth, scope.geometry)
    padding = _padding(settings, depth, cell)
    mesh, active = _mesh(
        prepared["locations"],
        prepared["topography"],
        cell,
        depth,
        padding,
        settings.inversion_surface_cell_m,
    )
    # Off the node planes first, since that settles which column each receiver stands in, and
    # again after, since a raised receiver can land on a node plane of the cells above the ground.
    placed, prepared["receiver_heights"] = stand_above_ground(
        off_node_planes(prepared["locations"], mesh, cell),
        prepared["topography"][:, 2],
        mesh,
        active,
    )
    prepared["locations"] = off_node_planes(placed, mesh, cell)
    outputs.append(_original_support(frame, prepared, mesh, active, cell, scope_dir, name))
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
    floor, ceiling = settings.inversion_susceptibility_bounds_si
    scalar_options = {
        "reference_model": constraint_model.reference if constrained else None,
        "initial_model": np.maximum(constraint_model.reference, 1e-4) if constrained else None,
        "lower": constraint_model.lower if constrained else floor,
        "upper": constraint_model.upper if constrained else ceiling,
    }
    depths, core = assessment_region(
        mesh, active, prepared, footprint=scope.geometry, core_depth_m=depth
    )
    volumes = np.prod(mesh.h_gridded[active], axis=1)
    fit = _FitDelivery(
        mesh,
        active,
        frame,
        prepared,
        cell,
        prepared_hash,
        replace(settings, inversion_posterior_sd="off") if posterior_withheld(scope) else settings,
        scope_dir,
        name,
        scope.geometry,
        depth,
    )
    response_validation: dict[str, object] = {}
    region = (depths, core, volumes)
    fitted, schedule, fit_memory = base_fits.fit(
        mesh,
        active,
        prepared,
        fit.settings,
        options=scalar_options,
        core=core,
        footprint=scope.geometry,
        depth=depth,
        vector=mode in {"auto", "both"},
    )
    scalar = _scalar_models(
        fit, fitted, scalar_options, region, outputs, response_validation, metrics
    )
    metrics[f"{name}_active_cells"] = int(active.sum())
    metrics[f"{name}_base_cell_m"] = cell
    metrics[f"{name}_representative_line_spacing_m"] = spacing
    metrics[f"{name}_representative_agl_m"] = agl
    vector = (
        _vector_models(fit, fitted["mvi"], region, outputs, response_validation, metrics)
        if "mvi" in fitted
        else None
    )
    quality = {"scalar": scalar["quality"]}
    if vector is not None:
        quality["mvi"] = vector["quality"]
    for kind, assessment in quality.items():
        metrics[f"{name}_{kind}_fit_status"] = assessment["status"]
    ensemble = (
        _ensemble(fit, scalar, vector, quality, scalar_options, fit_memory)
        if settings.inversion_sensitivity_ensemble
        else None
    )
    held = {"susceptibility": (SUSCEPTIBILITY_AT_BOUND, scalar["held"])}
    if vector is not None:
        held["mvi_amplitude"] = (AMPLITUDE_AT_BOUND, vector["held"])
    outputs.extend(
        render_products(
            mesh,
            active,
            scalar["model"],
            scalar["sensitivity"],
            None if vector is None else vector["model"],
            None if vector is None else vector["sensitivity"],
            frame,
            scope.geometry,
            scope_dir,
            name,
            depth,
            settings,
            dem_path,
            context,
            mvi_products=None if vector is None else vector["products"],
            inducing_field=(
                float(prepared["amplitude"]),
                float(prepared["inclination"]),
                float(prepared["declination"]),
            ),
            doi_index={
                quantity: fields["doi_index"]
                for quantity, fields in (
                    ("susceptibility", scalar["doi_fields"]),
                    ("mvi_amplitude", {} if vector is None else vector["doi_fields"]),
                )
                if "doi_index" in fields
            },
            model_metadata={
                "model_quality": quality,
                "depth_of_investigation": scalar["doi"],
                "mvi_depth_of_investigation": NO_MVI_DOI if vector is None else vector["doi"],
            },
            held_at_bound=held,
        )
    )
    record = _scope_record(
        scope,
        fit,
        scalar,
        vector,
        quality,
        context,
        padding=padding,
        constraint_model=constraint_model,
        response_validation=response_validation,
        ensemble=ensemble,
        base_schedule=schedule,
        resolution=(spacing, agl),
        perpendicular_fraction=metrics.get(f"{name}_mvi_perpendicular_fraction_p90"),
    )
    metadata = scope_dir / f"{name}_Inversion_Metadata_v01.json"
    metadata.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    outputs.append(metadata)
    if identity is not None:
        outputs.append(
            cache.seal_scope(scope_dir, prepared_sha256=prepared_hash, identity=identity)
        )


def _original_support(frame, prepared, mesh, active, cell, scope_dir: Path, name: str) -> Path:
    """What the fitted observations hide of the readings behind them: the placement rule applied
    to every reading (``receiver_heights.original_readings``, recorded in the scope's
    ``receiver_heights``) and the list of each observation's readings (:func:`_write_members`),
    whose path is returned."""

    prepared["receiver_heights"]["original_readings"] = original_readings(
        off_node_planes(
            np.column_stack(
                (frame.geometry.x, frame.geometry.y, frame["gps_altitude_m"].to_numpy(float))
            ),
            mesh,
            cell,
        ),
        frame["terrain_m"].to_numpy(float),
        prepared["source_row_to_observation"],
        mesh,
        active,
        lines=frame["line_id"].to_numpy(),
    )
    return _write_members(frame, prepared, scope_dir / f"{name}_Observation_Members_v01.parquet")


def _scalar_models(fit, fitted, options, region, outputs, response_validation, metrics) -> dict:
    """The scalar susceptibility model of ``fitted`` (``base_fits.fit``), its DOI from the pair
    beside it, held cells and residuals, written to its model."""

    depths, core, volumes = region
    mesh, active, prepared, settings = fit.mesh, fit.active, fit.prepared, fit.settings
    scalar = fitted["scalar"]
    model, predicted, sensitivity = scalar["model"], scalar["predicted"], scalar["sensitivity"]
    diagnostics, posterior_fields = scalar["diagnostics"], scalar["posterior_fields"]
    doi_fields, doi = judged_doi(
        fitted["pair"],
        sensitivity_doi(
            mesh,
            active,
            sensitivity,
            settings=settings,
            depths=depths,
            core=core,
            applies_to="scalar susceptibility",
        ),
        settings=settings,
        volumes=volumes,
        core=core,
    )
    _doi_metrics(metrics, f"{fit.scope}_doi", doi)
    outside = _outside_core(model, volumes, depths, core, fit.depth)
    metrics[f"{fit.scope}_susceptibility_outside_core_share"] = outside["share"]
    held = held_at_bounds(model, options["lower"], options["upper"])
    path = _write_model(
        mesh,
        active,
        {
            "susceptibility_si": model,
            "sensitivity": sensitivity,
            **doi_fields,
            "depth_below_surface_m": depths,
            IN_CORE: np.asarray(core, dtype=float),
            SUSCEPTIBILITY_AT_BOUND: held.astype(float),
            **posterior_fields,
        },
        fit.scope_dir / f"{fit.scope}_Scalar_Susceptibility_Model_v01.vtu",
        settings.target_epsg,
    )
    rmse, nrms = fit.deliver("scalar", model, predicted, path, outputs, response_validation)
    metrics[f"{fit.scope}_scalar_rmse_nt"] = rmse
    metrics[f"{fit.scope}_scalar_normalized_rmse"] = nrms
    return {
        "model": model,
        "predicted": predicted,
        "sensitivity": sensitivity,
        "posterior": scalar["posterior"],
        "diagnostics": diagnostics,
        "quality": settings_fit_quality(
            settings, prepared["observed"], predicted, prepared["uncertainty"], diagnostics
        ),
        "doi": doi,
        "doi_fields": doi_fields,
        "held": held,
        "held_record": _held_record(held, core, options["lower"], options["upper"]),
        "outside_core": outside,
        "path": path,
        "rmse": rmse,
        "nrms": nrms,
    }


def _vector_models(fit, fitted, region, outputs, response_validation, metrics) -> dict:
    """The MVI model ``fitted`` (``base_fits.fit``), its sensitivity DOI, held cells and
    residuals, written to its model."""

    depths, core, volumes = region
    mesh, active, prepared, settings = fit.mesh, fit.active, fit.prepared, fit.settings
    vector, predicted, sensitivity = fitted["model"], fitted["predicted"], fitted["sensitivity"]
    diagnostics, posterior_fields = fitted["diagnostics"], fitted["posterior_fields"]
    ceiling = float(settings.inversion_mvi_amplitude_upper_si)
    amplitude = np.linalg.norm(vector, axis=1)
    products = units.vector_products(
        vector, prepared["amplitude"], prepared["inclination"], prepared["declination"]
    )
    strong = amplitude >= np.nanpercentile(amplitude, 90.0)
    metrics[f"{fit.scope}_mvi_perpendicular_fraction_p90"] = (
        float(products["perpendicular_si"][strong].sum() / max(amplitude[strong].sum(), 1e-12))
        if strong.any()
        else float("nan")
    )
    # The pair is run for the scalar model only, so every MVI model is judged on its own
    # sensitivity DOI whatever basis the scalar models take.
    doi_fields, doi = judged_doi(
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
            sensitivity,
            settings=settings,
            depths=depths,
            core=core,
            applies_to="MVI magnetisation, three Cartesian components combined",
        ),
        settings=settings,
        volumes=volumes,
        core=core,
        basis="sensitivity",
    )
    _doi_metrics(metrics, f"{fit.scope}_mvi_doi", doi)
    spherical = bool((diagnostics.get("spherical") or {}).get("ran", True))
    # The spherical stage bounds the amplitude; without it the smooth Cartesian fit is the
    # model, bounded in each component, so a cell is held where its largest component is.
    limited = amplitude if spherical else np.abs(vector).max(axis=1)
    held = held_at_bounds(limited, 0.0, ceiling)
    path = _write_model(
        mesh,
        active,
        {
            "magnetization_x_si": vector[:, 0],
            "magnetization_y_si": vector[:, 1],
            "magnetization_z_si": vector[:, 2],
            "magnetization_amplitude_si": amplitude,
            "magnetization_amplitude_a_per_m": products["amplitude_a_per_m"],
            "magnetization_parallel_si": products["parallel_si"],
            "magnetization_perpendicular_si": products["perpendicular_si"],
            "magnetization_angle_to_field_deg": products["angle_to_field_deg"],
            "magnetization_inclination_deg": products["inclination_deg"],
            "magnetization_declination_deg": products["declination_deg"],
            "transverse_ratio": products["transverse_ratio"],
            "sensitivity": sensitivity,
            **doi_fields,
            "depth_below_surface_m": depths,
            IN_CORE: np.asarray(core, dtype=float),
            AMPLITUDE_AT_BOUND: held.astype(float),
            **posterior_fields,
        },
        fit.scope_dir / f"{fit.scope}_MVI_Sparse_Spherical_Model_v01.vtu",
        settings.target_epsg,
        mvi_stage=mvi_stage(diagnostics),
    )
    rmse, nrms = fit.deliver("mvi", vector, predicted, path, outputs, response_validation)
    metrics[f"{fit.scope}_mvi_rmse_nt"] = rmse
    metrics[f"{fit.scope}_mvi_normalized_rmse"] = nrms
    return {
        "model": vector,
        "predicted": predicted,
        "sensitivity": sensitivity,
        "posterior": fitted["posterior"],
        "products": products,
        "diagnostics": diagnostics,
        "quality": settings_fit_quality(
            settings,
            prepared["observed"],
            predicted,
            prepared["uncertainty"],
            mvi_model_stage(diagnostics),
        ),
        "doi": doi,
        "doi_fields": doi_fields,
        "held": held,
        "held_record": {
            **_held_record(held, core, 0.0 if spherical else -ceiling, ceiling),
            "bounded": "amplitude" if spherical else "each Cartesian component",
        },
        "path": path,
        "rmse": rmse,
        "nrms": nrms,
    }


def _ensemble(fit, scalar, vector, quality, scalar_options, fit_memory):
    """The sensitivity ensemble's members, written into the scope's models beside the base."""

    import pyvista as pv

    from mining_pipeline.core.magnetics.ensemble import run as run_ensemble

    fields, metadata = run_ensemble(
        fit.mesh,
        fit.active,
        fit.prepared,
        fit.settings,
        scalar=scalar["model"],
        vector=None if vector is None else vector["model"],
        baseline_quality=quality,
        scalar_options=scalar_options,
        worker_bytes=fit_memory,
    )
    for kind, values in fields.items():
        path = scalar["path"] if kind == "scalar" else vector["path"]
        saved = pv.read(path)
        for quantity, member in values.items():
            saved.cell_data[quantity] = _full_model(fit.mesh, fit.active, member)
        saved.save(path)
    return metadata


def _outside_core(model, volumes, depths, core, core_depth_m: float) -> dict:
    """How much of a scalar model's susceptibility, by volume, lies in the padding beside its
    core, within the core's depth.

    A susceptibility that may not be negative can only lower the field over the survey by
    magnetising the ground beside it. Readings that sit below the level removed from them are
    therefore fitted by filling the padding: with one level for the whole licence, the areas
    below it held up to three quarters of their susceptibility there (Nudengiin Khar, 12
    November 2026), and what they showed inside was measured against that invented surround.
    A large share says the level removed does not suit the scope.
    """

    shallow = np.isfinite(depths) & (depths >= 0) & (depths <= core_depth_m)
    weight = np.where(shallow, np.maximum(np.asarray(model, float), 0.0) * volumes, 0.0)
    total = float(weight.sum())
    return {
        "share": float(weight[~np.asarray(core, bool)].sum() / total) if total > 0 else 0.0,
        "basis": "susceptibility times cell volume beside the core, of all within the core's depth",
    }


def _held_record(held, core, lower, upper) -> dict:
    """What a model's record says of its held cells: the field, the bounds, how many cells."""

    return {
        "bounds_si": [float(np.min(lower)), float(np.max(upper))],
        "rule": "within the tolerance of a ceiling, or of a floor above zero; a cell at a floor "
        "of zero or pinned by a measurement is not held",
        "relative_tolerance": BOUND_RELATIVE_TOLERANCE,
        "zero_bound_tolerance_si": ZERO_BOUND_TOLERANCE_SI,
        "cells": int(held.sum()),
        "core_cells": int((held & np.asarray(core, bool)).sum()),
        "core_fraction": float((held & core).sum() / max(int(np.sum(core)), 1)),
    }


def _posterior_entry(scope: Scope, scalar, vector) -> dict:
    """The scope record's ``linearised_posterior``: each model's estimate, or why a posterior
    the settings ask for was not estimated for this scope; nothing where none was asked for."""

    if scalar["posterior"] is not None:
        return {
            "linearised_posterior": {
                "scalar": scalar["posterior"],
                **({"mvi": vector["posterior"]} if vector and vector["posterior"] else {}),
            }
        }
    withheld = posterior_withheld(scope)
    if withheld is not None:
        return {"linearised_posterior": {"status": "NOT_ESTIMATED", "reason": withheld}}
    return {}


def _scope_record(
    scope: Scope,
    fit,
    scalar,
    vector,
    quality,
    context,
    *,
    padding,
    constraint_model,
    response_validation,
    ensemble,
    base_schedule,
    resolution,
    perpendicular_fraction,
) -> dict:
    """The inversion record of one scope, ``{scope}_Inversion_Metadata_v01.json``."""

    prepared, settings, frame, cell, depth = (
        fit.prepared,
        scope.settings,
        scope.frame,
        fit.cell,
        scope.depth,
    )
    active = fit.active
    spacing, agl = resolution
    iterations = _iterations(settings, 8)
    irls = _irls_iterations(settings, 2)
    return {
        "scope": scope.name,
        "platform": (
            "ground walking magnetometer (GEM GSM-19W)" if scope.walked else "UAV (MagArrow)"
        ),
        "observation_elevation_basis": (
            str(frame.attrs.get("observation_elevation_basis", GROUND_ELEVATION_NOTE))
            if scope.walked
            else "GPS altitude of each reading; terrain from the DEM beneath it"
        ),
        "receiver_heights": prepared["receiver_heights"],
        "source_observations": len(frame),
        "source_production_lines": int(frame["line_id"].nunique()),
        "observations": len(prepared["observed"]),
        "observation_selection": prepared["selection"],
        "observation_uncertainty_nt": _uncertainty_summary(prepared),
        "error_model": prepared.get("error_model"),
        "original_observation_sha256": prepared["original_observation_sha256"],
        "original_response_validation": response_validation
        or {
            "status": "NOT_EXECUTED",
            "reason": "Original-receiver validation is not enabled; compressed fits do not "
            "establish original-data agreement.",
        },
        "observed_field": "levelled_nt with the level of data_reference removed",
        "inversion_area": scope.area,
        # The ground the scope's core, DOI, sensitivity floor and products are drawn within, so
        # a view that contours its models again keeps to the same ground.
        "footprint_wkt": (
            None if scope.geometry is None or scope.geometry.is_empty else scope.geometry.wkt
        ),
        "footprint_basis": footprint_basis(scope),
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
        "held_at_bound": {
            "scalar": {"field": SUSCEPTIBILITY_AT_BOUND, **scalar["held_record"]},
            **(
                {"mvi": {"field": AMPLITUDE_AT_BOUND, **vector["held_record"]}}
                if vector is not None
                else {}
            ),
        },
        "mvi_products": (
            {
                "coordinate_axes": "x grid easting; y grid northing; z up",
                "declination_reference": "projected grid north",
                "parallel_si": "signed projection of the magnetisation on the inducing field",
                "perpendicular_si": "magnitude perpendicular to the inducing field",
                "transverse_ratio": "perpendicular / |parallel| per cell, capped at 99; not a "
                "Koenigsberger ratio",
                "perpendicular_fraction_p90": perpendicular_fraction,
            }
            if vector is not None
            else None
        ),
        "active_cells": int(active.sum()),
        "base_cell_m": cell,
        "depth_core_m": depth,
        "mesh": {
            "type": "TreeMesh",
            "cells": int(fit.mesh.n_cells),
            "active_cells_below_topography": int(active.sum()),
            "base_cell_m": cell,
            "representative_parallel_line_spacing_m": spacing,
            "representative_agl_m": agl,
            "cell_size_basis": (
                "half the parallel-line spacing (the sensor height never governs a walked "
                "block), bounded to 5-25 m"
                if scope.walked
                else "half the coarser of representative parallel-line spacing and AGL for the "
                "regional scope; quarter for target scopes, bounded to 5-25 m"
            ),
            "depth_core_m": depth,
            "padding_m": padding,
            "padding_basis": "declared inversion_padding_m"
            if settings.inversion_padding_m is not None
            else "core depth plus four core cells, at least 200 m",
            "ground_cells": surface_record(
                cell, settings.inversion_surface_cell_m, fit.mesh, active
            ),
        },
        "fit": {
            "scalar_rmse_nt": scalar["rmse"],
            "scalar_normalized_rmse": scalar["nrms"],
            "mvi_rmse_nt": None if vector is None else vector["rmse"],
            "mvi_normalized_rmse": None if vector is None else vector["nrms"],
            "data_loss": settings.inversion_data_loss,
            "huber_threshold": settings.inversion_huber_threshold
            if settings.inversion_data_loss == "huber"
            else None,
            "normalized_rmse_band": [
                settings.inversion_minimum_nrms,
                settings.inversion_maximum_nrms,
            ],
        },
        "convergence": {
            "scalar": scalar["diagnostics"],
            "mvi": None if vector is None else vector["diagnostics"] or None,
        },
        "model_quality": quality,
        "sensitivity_ensemble": ensemble,
        # How the base fits and the reference pair were scheduled; like the ensemble's own
        # schedule it changes no fit.
        "base_fit_schedule": base_schedule,
        "regularization_length_scale": settings.inversion_regularization_scale,
        "smoothing_lengths": smoothing_record(settings, fit.mesh, prepared),
        "observation_continuation": prepared.get("continuation")
        or {"status": "NOT_APPLIED", "reason": "each bin is fitted where its readings were taken"},
        "data_reference": prepared.get("data_reference")
        or {"method": "scope_median", "level_nt": prepared.get("removed_median_nt")},
        "forward_physics": {
            "method": "Linear prism TMI projection in the inducing field direction",
            "self_demagnetization": "not modelled",
            "sensitivity": "Jacobian column norm with each reading divided by its uncertainty; "
            "not a resolution estimate",
            "vector_sensitivity": "the same, combined over the three Cartesian components",
        },
        "uncertainty": context.get(
            "inversion_uncertainty_basis",
            "propagated sensor, base, leveling and position uncertainty",
        ),
        "uncertainty_min_nt": float(np.min(prepared["uncertainty"])),
        "uncertainty_median_nt": float(np.median(prepared["uncertainty"])),
        "uncertainty_max_nt": float(np.max(prepared["uncertainty"])),
        "scalar_assumption": "induced magnetization parallel to IGRF-14",
        "mvi": "Cartesian smooth start followed by sparse spherical inversion"
        if irls
        else "Smooth Cartesian inversion cooled to the target misfit; no sparse spherical stage",
        # The stage that made the MVI model, which its file's name does not tell.
        "mvi_model_stage": None if vector is None else mvi_stage(vector["diagnostics"]),
        "depth_of_investigation": scalar["doi"],
        "mvi_depth_of_investigation": NO_MVI_DOI if vector is None else vector["doi"],
        **_posterior_entry(scope, scalar, vector),
        "susceptibility_outside_core": scalar["outside_core"],
        "regularization": {
            "scalar": {
                "model_bounds_si": scalar["held_record"]["bounds_si"],
                "bounds_basis": "measured scalar susceptibility where constrained; "
                "inversion_susceptibility_bounds_si elsewhere",
                # Sparse norms act only through IRLS cycles: with none, the fit is least
                # squares whatever norms the regularisation was built with.
                "norms": [1.0, 1.0, 1.0, 1.0] if irls else [2.0, 2.0, 2.0, 2.0],
                "norms_basis": "sparse norms applied through IRLS cycles"
                if irls
                else "least squares: no IRLS cycle ran, so no sparse norm was applied",
                "maximum_iterations": iterations,
                "maximum_irls_iterations": irls,
                "cg_max_iterations": settings.inversion_scalar_cg_max_iterations,
                "beta0_ratio": 2.0,
            },
            "mvi_cartesian": {
                "component_bounds_si": [
                    -settings.inversion_mvi_amplitude_upper_si,
                    settings.inversion_mvi_amplitude_upper_si,
                ],
                "norms": [2.0, 2.0, 2.0, 2.0],
                "maximum_iterations": iterations,
                "maximum_irls_iterations": 0,
                "beta0_ratio": 10.0,
            },
            "mvi_spherical": {
                "ran": bool(irls),
                "amplitude_sparse_norms": [0.0, 1.0, 1.0, 1.0],
                "amplitude_lower_bound_si": 0.0,
                "amplitude_upper_bound_si": settings.inversion_mvi_amplitude_upper_si,
                "sensitivity_weights": "updated each nonlinear iteration",
                "maximum_iterations": iterations,
                "maximum_irls_iterations": irls,
                "cg_max_iterations": settings.inversion_vector_cg_max_iterations,
            },
        },
        # The settings this scope was inverted under, for its kind of survey, and the reasons a
        # licence or run gave for each value that departs from the processing standard.
        "settings": {
            "survey_kind": settings.survey_kind,
            **cache.solver_settings(settings),
            "standard_exceptions": dict(settings.standard_exceptions or {}),
        },
        "software": {
            "simpeg": package_version("simpeg"),
            "discretize": package_version("discretize"),
            "choclo": package_version("choclo"),
        },
        "interpretation_status": (
            (
                "PROVISIONAL"
                if context.get("campaign_status") != CampaignStatus.PRODUCTION
                else "PRODUCTION_CORRECTED"
            )
            + (
                "_WITH_PETROPHYSICAL_CONSTRAINTS"
                if constraint_model is not None and constraint_model.applied
                else "_WITHOUT_PETROPHYSICAL_CONSTRAINTS"
            )
        ),
        **context,
    }


def _padding(settings: CampaignSettings, depth: float, cell: float) -> float:
    """The mesh padding beyond the readings: the declared one, else the core depth plus four
    core cells and at least 200 m."""

    if settings.inversion_padding_m is not None:
        return float(settings.inversion_padding_m)
    return max(depth + cell * 4.0, 200.0)


def _position_error(frame, settings: CampaignSettings) -> dict:
    """The position error a scope's bins take: the survey's own estimate where its walking
    readings measured one (``repeat_pairs.position_error``, carried on the frame), else the
    declared ``inversion_position_error_m``, else none."""

    estimate = frame.attrs.get("position_error") or {}
    if settings.inversion_position_error_estimate and estimate.get("status") == "ESTIMATED":
        return {
            "position_error_m": float(estimate["position_error_m"]),
            "basis": "estimated from the survey's close repeats",
            "estimate": estimate,
        }
    declared = settings.inversion_position_error_m
    reason = (
        "not requested"
        if not settings.inversion_position_error_estimate
        else str(estimate.get("reason") or "no estimate was made for these readings")
    )
    return {
        "position_error_m": None if declared is None else float(declared),
        "basis": ("declared inversion_position_error_m" if declared is not None else "none")
        + f" (estimate: {reason})",
        "estimate": estimate or None,
    }


def _doi_metrics(metrics: dict, prefix: str, record: dict) -> None:
    if record.get("status") == "ESTIMATED":
        metrics[f"{prefix}_constrained_fraction"] = record["constrained_fraction"]
        metrics[f"{prefix}_depth_m"] = record["doi_depth_m"]
        metrics[f"{prefix}_basis"] = str(record["basis"])


def _prepare(frame, settings: CampaignSettings, *, level=None, position=None):
    """The readings an inversion fits. ``level`` is the one level removed from them
    (``inversion_scopes.campaign_level``), else their own median; ``position`` the position
    error their bins take (``_position_error``), which needs the bins' gradients."""

    if settings.inversion_observation_selection == "block":
        return _prepare_block_averaged(frame, settings, level=level, position=position)
    count = min(len(frame), settings.max_inversion_observations)
    indices = np.unique(np.linspace(0, len(frame) - 1, count, dtype=int))
    selected = frame.iloc[indices]
    observed = selected["levelled_nt"].to_numpy(float).copy()
    reference = _data_reference(observed, level)
    observed -= reference["level_nt"]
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
        "removed_median_nt": reference["level_nt"],
        "data_reference": reference,
        "uncertainty": uncertainty,
        **uniform_grid_field(selected, settings.target_epsg),
        "selection": "evenly indexed across the ordered survey records",
        "error_model": {
            "terms": "each reading's propagated uncertainty, at least the noise floor; no "
            "position term, which needs the bins' gradients",
            "noise_floor_nt": settings.inversion_noise_floor_nt,
        },
        "source_row_to_observation": membership,
        "source_weights": weights,
        "source_observation_count": len(frame),
        "original_observation_sha256": original_observation_identity(frame),
        "noise_floor_nt": settings.inversion_noise_floor_nt,
    }


def _data_reference(observed: np.ndarray, level) -> dict:
    """The level removed from the readings: the declared campaign level, else their median."""

    if level is not None:
        return dict(level)
    return {
        "method": "scope_median",
        "level_nt": float(np.median(observed)),
        "basis": "median of the readings this scope fits",
    }


def _bin_gradients(gradient: np.ndarray, keys) -> np.ndarray:
    """Each bin's horizontal gradient: its own plane's, else the median of its neighbours' (a
    bin of fewer than four readings has no plane), else zero."""

    filled = np.array(gradient, dtype=float)
    known = {key: value for key, value in zip(keys, gradient, strict=True) if np.isfinite(value)}
    for ordinal, (bx, by) in enumerate(keys):
        if np.isfinite(filled[ordinal]):
            continue
        around = [
            known[(bx + dx, by + dy)]
            for dx in (-1, 0, 1)
            for dy in (-1, 0, 1)
            if (bx + dx, by + dy) in known
        ]
        filled[ordinal] = float(np.median(around)) if around else 0.0
    return filled


def _bin_spreads(spread: np.ndarray, values: np.ndarray, groups) -> tuple[np.ndarray, np.ndarray]:
    """Each bin's representation error, and whether the bin borrowed it.

    A bin of fewer than four readings fits no plane (``repeat_pairs.bin_planes``) and so shows no
    scatter about one; fitted with no representation error it is weighted as if its mean were
    exact. At Nogoon Tolgoi on 13 November 2026 one such bin of three readings held 89 % of the
    scalar fit's misfit, and in each of the six Nudengiin Khar areas such bins, 6-13 % of all,
    were three to eight of the ten worst fitted. Such a bin takes the larger of two errors: its
    own readings' standard deviation about their mean, where it has two or three (it includes
    their trend, so it overstates their scatter about a plane), and the median representation
    error of the bins of four or more readings among the eight around it, as a missing gradient
    is filled (:func:`_bin_gradients`), else of every such bin. Judgement: where a bin's error
    cannot be measured it is taken to be like its neighbours'.
    """

    keys = list(groups)
    finite = [np.asarray(members)[np.isfinite(values[members])] for members in groups.values()]
    measured = np.array([len(members) >= 4 for members in finite])
    known = {key: value for key, value, ok in zip(keys, spread, measured, strict=True) if ok}
    overall = float(np.median(spread[measured])) if measured.any() else 0.0
    filled = np.array(spread, dtype=float)
    for ordinal, (bx, by) in enumerate(keys):
        if measured[ordinal]:
            continue
        around = [
            known[(bx + dx, by + dy)]
            for dx in (-1, 0, 1)
            for dy in (-1, 0, 1)
            if (bx + dx, by + dy) in known
        ]
        own = values[finite[ordinal]]
        filled[ordinal] = max(
            float(np.median(around)) if around else overall,
            float(np.std(own, ddof=1)) if len(own) >= 2 else 0.0,
        )
    return filled, ~measured


def _prepare_block_averaged(frame, settings: CampaignSettings, *, level=None, position=None):
    """Average readings into square bins sized to the inversion mesh core cell.

    All contributing readings are retained through their means. Aggregate uncertainties include
    correlated base, line and position errors, so averaging cannot divide them by sqrt(n). Each
    bin's uncertainty is its readings' (at least the noise floor), the bin's horizontal gradient
    times the position error of a reading, and its representation error (its readings' scatter about a plane fitted to them,
    ``repeat_pairs.bin_planes``,
    borrowed by a bin of under four readings, :func:`_bin_spreads`),
    added in quadrature: the model is evaluated at the bin's mean position, which a bin mean over
    a steep source does not equal, and a reading recorded a few metres from where it was taken
    reads the field there. The gradient is the size ``repeat_pairs.bin_planes`` gives the bin,
    the same the position error was measured against: a plane's where the bin's readings spread
    across their line, else the along-line slope scaled to a gradient of no preferred direction.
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
    reference = _data_reference(observed, level)
    observed = observed - reference["level_nt"]
    altitude = bin_means("gps_altitude_m")
    terrain = bin_means("terrain_m")
    if "uncertainty_nt" not in frame:
        reading = np.full(len(observed), max(float(np.std(observed)) * 0.05, 1.0))
    else:
        reading = np.maximum(bin_means("uncertainty_nt"), 0.25)
    if settings.inversion_noise_floor_nt is not None:
        reading = np.maximum(reading, float(settings.inversion_noise_floor_nt))
    values = frame["levelled_nt"].to_numpy(float)
    spread, _vectors, gradient = bin_planes(x, y, values, groups)
    spread, borrowed = _bin_spreads(spread, values, groups)
    gradient = _bin_gradients(gradient, list(groups))
    position = position or {"position_error_m": None, "basis": "none"}
    error_m = position.get("position_error_m")
    placed = gradient * float(error_m) if error_m else np.zeros(len(observed))
    uncertainty = np.sqrt(reading**2 + placed**2 + spread**2)
    uncorrected = (
        np.array(
            [
                float(np.mean(~frame["diurnal_correction_applied"].to_numpy(bool)[members]))
                for members in groups.values()
            ]
        )
        if "diurnal_correction_applied" in frame
        else np.zeros(len(observed))
    )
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
        "removed_median_nt": reference["level_nt"],
        "data_reference": reference,
        "uncertainty": uncertainty,
        "reading_uncertainty": reading,
        "position_uncertainty": placed,
        "representation_uncertainty": spread,
        "bin_gradient_nt_m": gradient,
        "diurnal_uncorrected_fraction": uncorrected,
        "error_model": {
            "terms": "sqrt(reading^2 + (gradient x position error)^2 + representation^2), the "
            "reading term at least the noise floor",
            "noise_floor_nt": settings.inversion_noise_floor_nt,
            "position_error_m": error_m,
            "position_error_basis": position.get("basis"),
            "position_error_estimate": position.get("estimate"),
            "gradient_basis": "plane fitted to each bin's readings where they spread across "
            "their line, else their along-line slope times the square root of two; the median "
            "of its neighbours' where a bin has under four readings",
            "representation_basis": "scatter of each bin's readings about the plane or slope "
            "fitted to them; a bin of under four readings takes the larger of its readings' "
            "standard deviation and the median of its neighbours' representation errors",
            "bins_with_borrowed_representation": int(borrowed.sum()),
            "bins_with_uncorrected_readings": int((uncorrected > 0).sum()),
            "readings_without_diurnal_correction": int(round(float(np.sum(uncorrected * counts)))),
        },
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


def _mesh(
    locations,
    topography,
    cell: float,
    depth: float,
    padding: float | None = None,
    surface_cell: float | None = None,
):
    """The scope's octree on model cells of ``cell``, its ground cells split to
    ``surface_cell`` where one is given (``inversion_mesh.refine_ground``)."""

    from discretize.utils import active_from_xyz, mesh_builder_xyz

    levels = surface_levels(cell, surface_cell)
    finest = cell / 2.0**levels
    padding = max(depth + cell * 4.0, 200.0) if padding is None else float(padding)
    mesh = mesh_builder_xyz(
        locations,
        [finest, finest, finest],
        padding_distance=np.ones((3, 2)) * padding,
        depth_core=depth,
        mesh_type="tree",
        tree_diagonal_balance=True,
    )
    refine_ground(mesh, topography, levels=levels)
    active = active_from_xyz(mesh, topography)
    if int(active.sum()) < 8:
        raise MagneticCampaignError("inversion mesh has too few active cells")
    return mesh, active


def _write_model(mesh, active, models, path: Path, epsg: int, *, mvi_stage: str | None = None):
    """The model's cell arrays on the whole mesh as VTU; an MVI model also names the stage of
    the vector fit that made it (``model_quality.MVI_STAGES``)."""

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
    if mvi_stage is not None:
        vtk.field_data["mvi_stage"] = [mvi_stage]
        vtk.field_data["mvi_stage_description"] = [MVI_STAGES[mvi_stage]]
    vtk.save(path)
    return path


def _uncertainty_summary(prepared) -> dict[str, float]:
    """The median and 95th percentile of the uncertainty the fit used and, for block-averaged
    bins, of its two parts: the readings' own and the representation error."""

    out = {}
    for key, label in (
        ("uncertainty", "fit"),
        ("reading_uncertainty", "reading"),
        ("position_uncertainty", "position"),
        ("representation_uncertainty", "representation"),
        ("continuation_misfit_uncertainty", "continuation_misfit"),
        ("continuation_lolo_uncertainty", "continuation_leave_one_line_out"),
    ):
        if key in prepared:
            values = np.asarray(prepared[key], float)
            out[f"{label}_median"] = float(np.median(values))
            out[f"{label}_p95"] = float(np.percentile(values, 95))
    return out


#: The members of a fitted observation that each scope lists (``_write_members``), where the
#: readings carry them.
MEMBER_COLUMNS = (
    "source_id",
    "source_record",
    "source_file",
    "source_line",
    "line_id",
    "block_id",
    "timestamp",
    "gps_altitude_m",
    "terrain_m",
    "levelled_nt",
)


def _write_residuals(frame, indices, observed, predicted, path: Path, *, prepared=None):
    """One row per fitted observation: its position, observed and predicted field, residual and
    uncertainty.

    A block-averaged bin is many readings, perhaps of several lines, so its row states the bin's
    own facts (its readings and lines, ``readings_in_observation`` and
    ``lines_in_observation``), and the fields of the one reading the row was drawn from (its
    line, time, levelled field, source and position) are named ``representative_*``: they
    describe that reading, not the bin. The bin's members and their weights are listed by
    :func:`_write_members`.
    """

    import pandas as pd

    selected = frame.iloc[indices].copy()
    if prepared is not None:
        import geopandas as gpd

        locations = prepared["locations"]
        if "bin_size_m" in prepared:
            membership = np.asarray(prepared["source_row_to_observation"])
            mapped = membership >= 0
            selected = selected.rename(
                columns={
                    column: f"representative_{column}"
                    for column in selected.columns
                    if column != selected.geometry.name
                }
            )
            selected["observation"] = np.arange(len(selected))
            selected["readings_in_observation"] = np.bincount(
                membership[mapped], minlength=len(selected)
            )
            lines = (
                pd.DataFrame(
                    {
                        "observation": membership[mapped],
                        "line": frame["line_id"].to_numpy()[mapped],
                    }
                )
                .groupby("observation")["line"]
                .nunique()
                if "line_id" in frame
                else None
            )
            if lines is not None:
                selected["lines_in_observation"] = lines.reindex(
                    range(len(selected)), fill_value=0
                ).to_numpy()
            selected["representative_easting_m"] = selected.geometry.x
            selected["representative_northing_m"] = selected.geometry.y
        else:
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
        for key in (
            "reading_uncertainty",
            "position_uncertainty",
            "representation_uncertainty",
            "continuation_misfit_uncertainty",
            "continuation_lolo_uncertainty",
        ):
            if key in prepared:
                selected[f"{key}_nt"] = prepared[key]
        for key in ("bin_gradient_nt_m", "diurnal_uncorrected_fraction"):
            if key in prepared:
                selected[key] = prepared[key]
        selected["observation_selection"] = prepared["selection"]
        selected["removed_median_nt"] = prepared["removed_median_nt"]
    selected["observed_nt"] = observed
    selected["predicted_nt"] = predicted
    selected["residual_nt"] = observed - predicted
    selected.to_parquet(path, index=False, compression="zstd")
    return path


def _write_members(frame, prepared, path: Path) -> Path:
    """The readings behind each fitted observation: one row per reading, its observation, its
    weight in the observation's mean and the reading's own provenance, position and levelled
    field. An observation's observed field is the weighted mean of its members' ``levelled_nt``
    less ``removed_median_nt`` of the residual table, unless the observations were continued
    upward (the record's ``observation_continuation``)."""

    import pandas as pd

    membership = np.asarray(prepared["source_row_to_observation"])
    rows = np.flatnonzero(membership >= 0)
    members = pd.DataFrame(
        {
            "observation": membership[rows],
            "weight": np.asarray(prepared["source_weights"], dtype=float)[rows],
            **{
                column: frame[column].to_numpy()[rows]
                for column in MEMBER_COLUMNS
                if column in frame
            },
            "easting_m": frame.geometry.x.to_numpy(float)[rows],
            "northing_m": frame.geometry.y.to_numpy(float)[rows],
        }
    )
    members.sort_values(["observation"], kind="stable").to_parquet(
        path, index=False, compression="zstd"
    )
    return path


def _full_model(mesh, active, values):
    result = np.full(mesh.nC, np.nan)
    result[active] = values
    return result
