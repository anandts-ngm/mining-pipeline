"""The inversion stage of a magnetic campaign: which inversions the settings ask for, the
uncertainty a provisional flown survey is fitted to, and the run's record of them."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.values import finite_float
from mining_pipeline.core.magnetics import bodies
from mining_pipeline.core.magnetics import constraints as constraint_models
from mining_pipeline.core.magnetics.contracts import (
    CampaignSettings,
    CampaignStage,
    MagneticCampaignError,
)
from mining_pipeline.core.magnetics.decision_acceptance import TIE_LINE_NETWORK_CHECK

#: The data gap a run with ``inversion_models_only`` records once its inversions are written.
MODELS_ONLY_NOTE = (
    "3-D models only (inversion_models_only): the inversion models are written with their depth "
    "of investigation, and no bodies, body meshes, voxels, depth slices, 3-D scene or body "
    "figures were drawn from them."
)

#: What a walked or flown reading's uncertainty is made of (``corrections.observation_uncertainty``
#: and ``numerical_inversion._prepare_block_averaged``), as each inversion record states it.
ERROR_MODEL = (
    "per reading: sensor, base and levelling noise, 1 nT for the main-field model and, where a "
    "reading lies outside every base record, the diurnal variation it keeps; per bin: that, at "
    "least the noise floor, with the bin's horizontal gradient times the position error and the "
    "scatter of its readings about a plane, added in quadrature"
)


def invert_campaign(
    survey,
    roots,
    *,
    targets,
    output_dir: Path,
    settings: CampaignSettings,
    areas: tuple[tuple[str, Any], ...] = (),
) -> tuple[Path, ...]:
    """The inversions the settings ask for; the bodies they draw are written beside each
    model and drawn in 3-D by ``interpretation.scene``.

    ``areas`` are the declared inversion areas (name and polygon): each is inverted with the
    readings around it and its products drawn inside it, in place of one scope per block.
    """

    state = survey.state
    walked = survey.ground_campaign
    if not inversion_execution_allowed(
        terrain_complete=survey.terrain_samples_complete, mode=settings.inversion_mode
    ) or not (survey.airborne or settings.invert_ground_survey):
        if settings.inversion_mode == "off":
            return ()
        if survey.airborne:
            state.checks["inversion_completed"] = False
            state.gaps.append(
                "The requested inversion was not run because observation elevations cannot be "
                "referenced to a complete terrain surface."
            )
        else:
            state.gaps.append(
                "No inversion was run: ground-survey inversion is explicitly disabled "
                "by invert_ground_survey=False."
            )
        return ()
    constraint_paths = constraint_models.discover_constraints(roots)
    common = {
        "mode": settings.inversion_mode,
        "dem_path": survey.dem_path,
        "constraint_paths": constraint_paths,
        "areas": areas,
    }
    if survey.airborne:
        observations = survey.observations
        state.checks["inversion_inputs_production_ready"] = survey.production
        flown = settings.for_kind("airborne")
        if not survey.production:
            if flown.inversion_noise_floor_nt is not None:
                # An explicit floor lets a provisional inversion fit the data to its measured
                # noise instead of the gridding cross-validation RMSE, which is far larger.
                uncertainty_floor = float(flown.inversion_noise_floor_nt)
                uncertainty_basis = "explicit inversion noise floor"
            else:
                uncertainty_floor, uncertainty_basis = provisional_inversion_uncertainty(
                    observations, state.metrics
                )
            observations["uncertainty_nt"] = np.maximum(
                observations["uncertainty_nt"].to_numpy(float), uncertainty_floor
            )
            state.metrics["provisional_inversion_uncertainty_floor_nt"] = uncertainty_floor
            state.metrics["provisional_inversion_uncertainty_basis"] = uncertainty_basis
        outputs, metrics = run_inversions(
            observations,
            targets,
            output_dir / "inversion",
            settings,
            coverage=survey.coverage,
            # The walked blocks are inverted beside the flown ones, each as its own scope; the
            # ground sensor is placed at its carried height over the DEM, not at the GPS altitude.
            ground_observations=None if walked is None else walked.observations,
            ground_coverage=None if walked is None else walked.coverage,
            ground_context=None if walked is None else walking_context(walked),
            context={
                "campaign_status": state.status.value,
                # Every production check (``decision_acceptance.PRODUCTION_CHECKS``) and the tie
                # network's completeness, so the record says which failed and an acceptance of
                # the flown survey can be read against them.
                "production_correction_checks": {
                    key: state.checks.get(key, False)
                    for key in (
                        "geometry_valid",
                        "sensor_qaqc_valid",
                        "vendor_platform_compensation",
                        # A measured correction is recorded beside the vendor's, never as it.
                        *(
                            ("measured_heading_compensation",)
                            if "measured_heading_compensation" in state.checks
                            else ()
                        ),
                        "base_diurnal_coverage_complete",
                        "tie_line_leveling_passed",
                        TIE_LINE_NETWORK_CHECK,
                        "terrain_clearance_resolved",
                        "vertical_reference_validated",
                    )
                },
                # The checks are the campaign's, so the days are those of all its flights,
                # not only of the readings a scope inverts.
                "campaign_flight_dates": campaign_flight_dates(observations, survey.ties),
                "inversion_uncertainty_basis": state.metrics.get(
                    "provisional_inversion_uncertainty_basis", ERROR_MODEL
                ),
                "data_gaps": list(state.gaps),
            },
            **common,
        )
        state.metrics.update(metrics)
        fit_statuses = {key: value for key, value in metrics.items() if key.endswith("_fit_status")}
        state.checks["inversion_completed"] = bool(fit_statuses)
        state.checks["inversion_fit_targets_reached"] = bool(fit_statuses) and all(
            value == "FIT_TARGET_REACHED" for value in fit_statuses.values()
        )
        for key, value in fit_statuses.items():
            if value != "FIT_TARGET_REACHED":
                state.gaps.append(f"Inversion {key.removesuffix('_fit_status')}: {value}.")
    else:
        try:
            outputs, metrics = run_inversions(
                None,
                targets,
                output_dir / "inversion",
                settings,
                ground_observations=survey.observations,
                ground_coverage=survey.coverage,
                ground_context={
                    "campaign_status": state.status.value,
                    "inversion_uncertainty_basis": ERROR_MODEL,
                    "data_gaps": list(state.gaps),
                },
                **common,
            )
        except MagneticCampaignError as exc:
            state.gaps.append(f"No inversion was run: {exc}.")
            return ()
        state.metrics.update(metrics)
        state.checks["inversion_completed"] = True
    state.advance(CampaignStage.INVERSION_READY)
    if settings.inversion_models_only:
        state.gaps.append(MODELS_ONLY_NOTE)
    body_records = bodies.load_bodies(output_dir / "inversion")
    if body_records:
        state.metrics["inversion_bodies"] = len(body_records)
    return outputs


def walking_context(walked) -> dict:
    """What the record of each walked block inverted beside a flown survey says of its campaign:
    the walking campaign's own status and data gaps, as the campaign manifest's
    ``ground_campaign`` gives them, and its readings' error model. The flown survey's status,
    production checks, flight days and provisional uncertainty floor are not the walking
    campaign's, so none of them is recorded with it."""

    return {
        "campaign_status": str(walked.metrics["status"]),
        "inversion_uncertainty_basis": ERROR_MODEL,
        "data_gaps": list(walked.gaps),
    }


def run_inversions(*args, **kwargs):
    """The numerical magnetic inversions with the shared model products rendered beside them."""

    from mining_pipeline.core.magnetics.numerical_inversion import run_inversions as solve
    from mining_pipeline.products.magnetic_inversion import _write_qgis_products

    return solve(*args, render_products=_write_qgis_products, **kwargs)


def campaign_flight_dates(observations, ties) -> dict[str, str] | None:
    """The first and last UTC day on which a flown campaign's readings were taken, its
    production lines' (``timestamp_utc``) and its tie lines' (``start_utc`` to ``end_utc``)
    alike, as ``{"first": YYYY-MM-DD, "last": YYYY-MM-DD}``; ``None`` where a reading or a tie
    has no time, so no acceptance of the flown survey can cover it."""

    import pandas as pd

    times = [pd.to_datetime(observations["timestamp_utc"], utc=True, format="mixed")]
    times.extend(
        pd.to_datetime(ties[column], utc=True, format="mixed")
        for column in ("start_utc", "end_utc")
        if column in ties
    )
    stamps = pd.concat(times, ignore_index=True)
    if stamps.empty or bool(stamps.isna().any()):
        return None
    return {
        "first": stamps.min().strftime("%Y-%m-%d"),
        "last": stamps.max().strftime("%Y-%m-%d"),
    }


def inversion_execution_allowed(*, terrain_complete: bool, mode: str) -> bool:
    if mode == "off":
        return False
    if mode not in {"auto", "scalar", "both"}:
        raise MagneticCampaignError(f"Unsupported inversion mode: {mode!r}")
    return terrain_complete


def provisional_inversion_uncertainty(observations, metrics) -> tuple[float, str]:
    lolo_rmse = finite_float(metrics.get("lolo_rmse_nt"), float("nan"))
    if np.isfinite(lolo_rmse) and lolo_rmse > 0:
        return lolo_rmse, "leave-one-production-line-out RMSE"
    line_medians = observations.groupby("line_id")["levelled_nt"].median().to_numpy(float)
    if line_medians.size > 1:
        median = float(np.median(line_medians))
        robust_sigma = 1.4826 * float(np.median(np.abs(line_medians - median)))
        if np.isfinite(robust_sigma) and robust_sigma > 0:
            return robust_sigma, "robust dispersion of production-line medians"
    existing = observations["uncertainty_nt"].to_numpy(float)
    finite = existing[np.isfinite(existing) & (existing > 0)]
    if finite.size:
        return float(np.max(finite)), "existing propagated measurement uncertainty"
    return 1.0, "fallback measurement uncertainty"
