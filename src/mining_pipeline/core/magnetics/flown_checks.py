"""A flown campaign's production checks of its lines, sensor, heading and vertical reference.

A flown campaign reaches production only when its line geometry, its sensor QA/QC, its heading
compensation, its base coverage, its tie-line levelling and its vertical reference all pass
(``decision_acceptance.PRODUCTION_CHECKS``). The base and the levelling are checked where they
are applied (``corrections``, ``levelling``); the other four are checked here, on the run's own
lines and readings and with what the licence declares (``decision_acceptance``): that lines
shorter than the production rule are accepted, that the sensor QA/QC and the vertical reference
were validated, and a heading correction measured from the survey's own readings
(``heading_compensation``). Each check records its result, its metrics and any qualification on
the campaign's ``ProcessingState``. A declaration stands behind a check only for the flights it
covers (``decision_acceptance.declaration_coverage``), recorded as ``<declaration>_coverage``.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics import corrections, heading_compensation
from mining_pipeline.core.magnetics.contracts import (
    CampaignSettings,
    CampaignStage,
    MagneticCampaignError,
    ProcessingState,
)
from mining_pipeline.core.magnetics.decision_acceptance import declaration_coverage


def line_geometry(
    state: ProcessingState, lines, settings: CampaignSettings, dem_path: Path | None
) -> bool:
    """Whether the retained lines meet the production geometry: production lines were selected
    and none is shorter than the production rule, or the licence accepted the shorter ones."""

    short_lines = (
        lines.loc[lines["line_acceptance"].eq("PROVISIONAL_SHORT_LINE")]
        if "line_acceptance" in lines
        else lines.iloc[:0]
    )
    short_lines_accepted = (
        bool(len(short_lines))
        and settings.short_line_acceptance is not None
        and _covered(
            state, "short_line_acceptance", settings.short_line_acceptance, short_lines["start_utc"]
        )
    )
    if len(short_lines):
        state.metrics["provisional_short_line_km"] = float(short_lines["length_m"].sum()) / 1000.0
    if short_lines_accepted:
        state.metrics["provisional_short_lines_accepted"] = True
    production_geometry_valid = settings.survey_selection == "production_lines" and (
        not len(short_lines) or short_lines_accepted
    )
    state.checks["geometry_valid"] = production_geometry_valid
    if settings.survey_selection == "all_valid":
        grounded = state.metrics.get("below_minimum_terrain_clearance_removed")
        if settings.minimum_terrain_clearance_m == 0:
            clearance_note = " No terrain-clearance cutoff was requested."
        elif dem_path is None or not Path(dem_path).is_file():
            clearance_note = (
                " On-ground, take-off and landing readings were not separated from the survey "
                "because no terrain model was supplied."
            )
        elif grounded is not None:
            clearance_note = (
                f" {grounded:,} readings below {settings.minimum_terrain_clearance_m:g} m "
                "terrain clearance were excluded by the configured quality threshold. "
                "Clearance alone does not identify ground activity. "
                + (settings.terrain_clearance_basis or "The vertical reference is validated.")
            )
        else:
            clearance_note = ""
        state.gaps.append(
            "Full measurement mapping includes short, slow and curved acquisition paths; "
            "production flight-geometry filters are not applied." + clearance_note
        )
    elif short_lines_accepted:
        acceptance = settings.short_line_acceptance or {}
        state.gaps.append(
            f"{len(short_lines):,} retained traverses "
            f"({state.metrics['provisional_short_line_km']:,.1f} line-km) are shorter than the "
            f"production rule ({settings.line_min_duration_s:g} s and "
            f"{settings.line_min_length_m:g} m), kept under the relaxed rule of 120 s and 500 m; "
            f"the owner accepted them for production on {acceptance['accepted_on']}: "
            f"{acceptance['basis']}"
        )
    elif not production_geometry_valid:
        state.gaps.append(
            "One or more retained traverses use provisional short-line geometry and are barred "
            "from production acceptance."
        )
    return production_geometry_valid


def sensor_noise(state: ProcessingState, lines, settings: CampaignSettings) -> None:
    """The lines' sensor noise against the limit, and whether the sensor QA/QC passes: the noise
    within the limit and the QA/QC validated."""

    noise_basis = "noise_100hz_nt"
    line_noise = lines[noise_basis].to_numpy(float)
    if not np.isfinite(line_noise).all():
        noise_basis = "noise_10hz_nt"
        line_noise = lines[noise_basis].to_numpy(float)
    finite_line_noise = line_noise[np.isfinite(line_noise)]
    sensor_noise_valid = bool(
        finite_line_noise.size == len(lines)
        and np.percentile(finite_line_noise, 95) <= settings.sensor_noise_max_nt
    )
    state.metrics["sensor_noise_basis"] = noise_basis
    state.metrics["sensor_noise_p95_nt"] = (
        float(np.percentile(finite_line_noise, 95)) if finite_line_noise.size else float("nan")
    )
    state.metrics["sensor_noise_limit_nt"] = settings.sensor_noise_max_nt
    state.checks["sensor_noise_within_limit"] = sensor_noise_valid
    validated = bool(settings.sensor_qaqc_validated) and _covered(
        state, "sensor_qaqc_acceptance", settings.sensor_qaqc_acceptance, lines["start_utc"]
    )
    state.checks["sensor_qaqc_valid"] = bool(sensor_noise_valid and validated)
    if settings.sensor_qaqc_acceptance is not None:
        state.metrics["sensor_qaqc_basis"] = _declared(settings.sensor_qaqc_acceptance)
    if not settings.sensor_qaqc_validated:
        state.gaps.append(
            "Campaign-wide sensor QA/QC has not been explicitly validated; available line-noise "
            "metrics remain diagnostic."
        )


def compensate(
    observations, vendor_compensation, settings: CampaignSettings, state: ProcessingState
):
    """The readings with the vendor's platform compensation and the licence's measured heading
    correction applied, whichever was given.

    Returns the readings, whether the vendor's compensation was applied, and what the measured
    correction reached, which :func:`measured_heading` checks once the field is corrected.
    """

    measured = settings.measured_heading_compensation
    if measured is not None and vendor_compensation:
        # The measured correction was taken from readings the vendor's compensation had not
        # touched, so applied after it, it would correct the same heading error twice.
        raise MagneticCampaignError(
            "measured_heading_compensation is declared for a campaign that delivers vendor "
            "compensation; a correction measured on uncompensated readings cannot be applied "
            "after the vendor's"
        )
    observations, compensated, compensation_metrics = corrections.apply_vendor_compensation(
        observations, vendor_compensation
    )
    state.metrics.update(compensation_metrics)
    state.checks["vendor_platform_compensation"] = compensated
    observations, heading_applied = heading_compensation.apply(observations, measured)
    if compensated:
        state.advance(CampaignStage.COMPENSATED)
    elif measured is None:
        state.gaps.append(
            "No vendor-validated heading/platform compensation was supplied; the internal "
            "harmonic fit was not applied and is no evidence either way, because it cannot see "
            "a heading error that is constant along a line."
        )
    return observations, compensated, heading_applied


def measured_heading(
    state: ProcessingState, observations, lines, crossovers, settings: CampaignSettings, applied
):
    """The run's check of the licence's measured heading correction on the corrected field before
    levelling (``heading_compensation.check``), recorded on ``state``; ``None`` where none is
    declared. A check that passes advances the campaign to compensated."""

    measured = settings.measured_heading_compensation
    if measured is None:
        return None
    heading_check = heading_compensation.check(observations, lines, crossovers, measured, applied)
    state.comparisons[heading_compensation.NAME] = heading_check
    state.checks.update(heading_check.checks)
    state.metrics.update(heading_check.metrics)
    state.gaps.append(heading_check.note())
    if heading_check.passed:
        state.advance(CampaignStage.COMPENSATED)
    return heading_check


def vertical_reference(
    state: ProcessingState, observations, dem_path: Path | None, settings: CampaignSettings
) -> tuple[bool, bool]:
    """Whether every reading has a terrain elevation, and whether its terrain clearance is
    resolved: the elevations complete and the vertical reference validated."""

    terrain_samples_complete = bool(
        dem_path is not None and Path(dem_path).is_file() and observations["agl_m"].notna().all()
    )
    vertical_reference_valid = bool(settings.vertical_reference_validated) and _covered(
        state,
        "vertical_reference_acceptance",
        settings.vertical_reference_acceptance,
        observations["timestamp_utc"],
    )
    terrain_complete = bool(terrain_samples_complete and vertical_reference_valid)
    state.checks["terrain_samples_complete"] = terrain_samples_complete
    state.checks["vertical_reference_validated"] = vertical_reference_valid
    state.checks["terrain_clearance_resolved"] = terrain_complete
    if settings.vertical_reference_acceptance is not None:
        state.metrics["vertical_reference_basis"] = _declared(
            settings.vertical_reference_acceptance
        )
    if not terrain_samples_complete:
        state.gaps.append(
            "Terrain clearance is incomplete; quantitative continuation is not enabled."
        )
    elif not vertical_reference_valid:
        state.gaps.append(
            "Terrain elevations are complete and an empirical DEM offset was applied where "
            "available, but the observation/DEM vertical datum and sensor height remain "
            "unvalidated."
        )
    return terrain_samples_complete, terrain_complete


def _covered(state: ProcessingState, name: str, acceptance, times) -> bool:
    """Whether the declaration ``name`` covers every UTC day of ``times``, the acquisitions its
    check judges; without a declaration, True, the check then resting on its own flag. Records
    the coverage on ``state`` and names a day it leaves out, or, for a declaration that names no
    flights, the days flown after it was made."""

    import pandas as pd

    if acceptance is None:
        return True
    stamps = pd.to_datetime(pd.Series(times), utc=True, format="mixed")
    days = stamps.dt.strftime("%Y-%m-%d").fillna("no recorded time").tolist()
    coverage = declaration_coverage(acceptance, days)
    state.metrics[f"{name}_coverage"] = json.dumps(coverage)
    if coverage["uncovered_days"]:
        state.gaps.append(
            f"The {name} of {acceptance['accepted_on']} covers the flights of "
            f"{acceptance['flights_from']} to {acceptance['flights_until']}; those of "
            f"{', '.join(coverage['uncovered_days'])} are not covered, so its check fails "
            "until a declaration covers them."
        )
    elif coverage["days_after_declaration"]:
        state.gaps.append(
            f"The {name} of {acceptance['accepted_on']} names no flights, so it is applied to "
            f"the flights of {', '.join(coverage['days_after_declaration'])}, flown after it was "
            "made, which it cannot have reviewed."
        )
    return bool(coverage["covers"])


def _declared(acceptance: dict[str, str]) -> str:
    """An owner's dated declaration as the run records it."""

    return f"declared by the owner on {acceptance['accepted_on']}: {acceptance['basis']}"
