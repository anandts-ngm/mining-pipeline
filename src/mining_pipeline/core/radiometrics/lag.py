"""The lag between gamma-ray records and their positions, measured on lines flown in opposite directions.

A record sits at the middle of the spectra its analysis summed. Whether a spectrum's stamp
marks the start or the end of its second is undocumented, and the GNSS may lag the instrument
clock, so the true position can be up to a second or so along the track either way. A lag
shifts two neighbouring lines flown in opposite directions apart by twice the distance flown
in it, so the lag that best brings their profiles together is the measured one, as is standard
in airborne surveys.

For each trial lag every record moves along its heading by its speed times the lag. Each pair
of neighbouring production lines flown in opposite directions is compared along its block's
axis: the second line's log total count is interpolated at the first line's records, the
pair's mean difference is removed and the squared misfit summed. The same records are compared
at every lag. Each pair has its own noise (counting, and the ground between the lines), so
pairs are combined by their profile likelihood with a variance of their own: the estimate
minimises the sum over pairs of n ln(misfit), n being the records compared. A flat, noisy pair
then adds little and a sharp one decides. A bootstrap over pairs gives the interval, because
records along a line are not independent (the footprint smooths them) and a likelihood interval
would be too narrow. The total count is used because its counting error is the
smallest. Neighbouring lines see the same ground only where the line spacing is well inside the
detector's footprint, so wide-spaced blocks carry little information and show it in their
intervals.

The result is reported, not applied: declaring ``lag_ms`` places every record again, which
changes the footprint clearance, the lines and the crossovers, so it is done by a run.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from mining_pipeline.core import survey_lines
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings

VALUE = "tc_cps_at_reference"
#: Neighbouring lines lie this many of their block's line spacings apart across its axis.
NEIGHBOUR_SPACINGS = (0.5, 1.6)


def _along(x: np.ndarray, y: np.ndarray, axis_deg: float) -> np.ndarray:
    angle = math.radians(axis_deg)
    return x * math.sin(angle) + y * math.cos(angle)


def _extent(geometry, axis_deg: float) -> tuple[float, float]:
    x, y = np.asarray(geometry.xy[0], dtype=float), np.asarray(geometry.xy[1], dtype=float)
    ends = _along(x, y, axis_deg)
    return float(ends.min()), float(ends.max())


def _pairs(block_lines, axis_deg: float, spacing_m: float, min_overlap_m: float):
    rows = list(block_lines.itertuples())
    pairs = []
    for index, first in enumerate(rows):
        for second in rows[index + 1 :]:
            gap = abs(second.cross_coordinate_m - first.cross_coordinate_m)
            turn = abs((first.azimuth_deg - second.azimuth_deg + 180.0) % 360.0 - 180.0)
            low, high = (factor * spacing_m for factor in NEIGHBOUR_SPACINGS)
            if turn < 150.0 or not low <= gap <= high:
                continue
            a, b = _extent(first.geometry, axis_deg), _extent(second.geometry, axis_deg)
            if min(a[1], b[1]) - max(a[0], b[0]) >= min_overlap_m:
                pairs.append((first.line_id, second.line_id))
    return pairs


def _shifted(part: pd.DataFrame, lag_s: float, axis_deg: float) -> np.ndarray:
    heading = np.radians(part.heading_deg.to_numpy(dtype=float))
    distance = part.horizontal_speed_m_s.to_numpy(dtype=float) * lag_s
    x = part.x.to_numpy(dtype=float) + np.sin(heading) * distance
    y = part.y.to_numpy(dtype=float) + np.cos(heading) * distance
    return _along(x, y, axis_deg)


def _curve(first, second, lags, axis_deg: float, margin_m: float) -> np.ndarray | None:
    """n ln(misfit) of the pair at each lag, n being the records compared."""

    along_first = _shifted(first, 0.0, axis_deg)
    along_second = _shifted(second, 0.0, axis_deg)
    compared = (along_first > along_second.min() + margin_m) & (
        along_first < along_second.max() - margin_m
    )
    if compared.sum() < 10:
        return None
    log_first = np.log(first[VALUE].to_numpy(dtype=float))[compared]
    log_second = np.log(second[VALUE].to_numpy(dtype=float))
    misfit = []
    for lag in lags:
        at_first = _shifted(first, lag, axis_deg)[compared]
        at_second = _shifted(second, lag, axis_deg)
        order = np.argsort(at_second)
        difference = log_first - np.interp(at_first, at_second[order], log_second[order])
        misfit.append(float(np.sum((difference - difference.mean()) ** 2)))
    # An exact fit, possible only without noise, still has a logarithm.
    return int(compared.sum()) * np.log(np.maximum(np.asarray(misfit), np.finfo(float).tiny))


def _estimate(curves: np.ndarray, lags: np.ndarray, samples: int, seed: int) -> dict:
    total = curves.sum(axis=0)
    rng = np.random.default_rng(seed)
    draws = [
        float(lags[np.argmin(curves[rng.integers(0, len(curves), len(curves))].sum(axis=0))])
        for _ in range(samples)
    ]
    return {
        "pairs": len(curves),
        "lag_s": float(lags[np.argmin(total)]),
        "interval_90_s": (float(np.percentile(draws, 5)), float(np.percentile(draws, 95))),
        # Half the drop in the summed n ln(misfit) from no lag: the gain in log-likelihood.
        "log_likelihood_gain_over_no_lag": {
            f"{lag:+.1f}": float((total[np.argmin(np.abs(lags))] - total[index]) / 2)
            for index, lag in enumerate(lags)
            if abs(round(lag * 2) - lag * 2) < 1e-9
        },
    }


def lag_test(records: pd.DataFrame, lines, settings: RadiometricSettings) -> dict:
    """The measured lag per block and over all blocks, with bootstrap intervals."""

    lags = np.round(
        np.arange(
            -settings.lag_test_range_s,
            settings.lag_test_range_s + settings.lag_test_step_s / 2,
            settings.lag_test_step_s,
        ),
        6,
    )
    production = lines[lines.line_role == "production"]
    spacing = survey_lines.measured_line_spacing(lines) if len(lines) else {}
    on_lines = records[
        records.line_id.isin(production.line_id) & records.accepted.astype(bool)
    ].sort_values("centre_time_ms", kind="stable")
    by_line = dict(list(on_lines.groupby("line_id", sort=False)))
    # Every compared record stays inside the other line's extent at the largest trial shift;
    # line records fly no faster than the speed window allows.
    margin = settings.lag_test_range_s * settings.speed_window_m_s[1]
    blocks: dict[str, dict] = {}
    every = []
    for block_id, part in production.groupby("block_id", sort=True):
        if block_id not in spacing or not np.isfinite(spacing[block_id]):
            continue
        axis = survey_lines.dominant_axis(part)
        curves = [
            curve
            for first, second in _pairs(
                part, axis, spacing[block_id], settings.lag_test_min_overlap_m
            )
            if first in by_line
            and second in by_line
            and (curve := _curve(by_line[first], by_line[second], lags, axis, margin)) is not None
        ]
        if not curves:
            continue
        blocks[str(block_id)] = {
            "line_spacing_m": float(spacing[block_id]),
            **_estimate(np.vstack(curves), lags, settings.bootstrap_samples, settings.seed),
        }
        every.extend(curves)
    result: dict = {"quantity": VALUE, "blocks": blocks}
    if every:
        result["all_blocks"] = _estimate(
            np.vstack(every), lags, settings.bootstrap_samples, settings.seed
        )
    return result


def ledger_entry(result: dict, settings: RadiometricSettings) -> dict:
    """The corrections ledger's timing step, with the lag test's result."""

    declared = settings.lag_ms
    overall = result.get("all_blocks")
    measured = (
        f" The lag test on neighbouring lines flown in opposite directions gives "
        f"{overall['lag_s']:+.1f} s (bootstrap 90% {overall['interval_90_s'][0]:+.1f} to "
        f"{overall['interval_90_s'][1]:+.1f} s) over {overall['pairs']} pairs; per block in the "
        "parameters."
        if overall
        else " No neighbouring lines flown in opposite directions were found for a lag test."
    )
    if declared is None:
        state = "not yet determined (+-0.5 s)" if not overall else "measured, not applied"
        basis = (
            "Records sit at the middle of the spectra each analysis summed, on the instrument "
            "clock, with no lag. Whether a spectrum's stamp marks the start or the end of its "
            "second is undocumented, so positions carry up to half a second (about 2 m at survey "
            "speed) besides any GNSS latency." + measured + " Declaring lag_ms places the "
            "records again in a new run."
        )
    else:
        state = "applied as declared"
        basis = (
            f"Records sit at the middle of the spectra each analysis summed, plus the declared "
            f"lag of {declared:g} ms." + measured
        )
    return {
        "step": "timing and lag",
        "state": state,
        "basis": basis,
        "parameters": {"lag_ms": declared, "lag_test": result},
    }
