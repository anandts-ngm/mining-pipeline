"""The terrain-aware inversion's checks: held-out lines against the Stage 2 kriging, and the
take-off sites against the fitted ground.

Lines are split into folds, each fold left out in turn and its readings predicted from a fit of
the rest at the same trade-off per datum; the Stage 2 kriging is scored on the same folds and
records, its errors carried from the height-normalised scale to the flown values by each
reading's height factor, and the difference bootstrapped over lines. The take-off sites,
measured on the ground at about the calibration height, are compared with a ground surface at the
site, within the spread between a pad and its surroundings that the climbs at the other sites
measure.
"""

from __future__ import annotations

import math
from typing import cast

import numpy as np
import pandas as pd
import shapely

from mining_pipeline.core import geostatistics, survey_lines
from mining_pipeline.core.radiometrics import gridding, terrain_kernel
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from mining_pipeline.core.radiometrics.corrections import UNIT_FACTORS
from mining_pipeline.core.radiometrics.inversion_readings import (
    QUANTITIES,
    Readings,
)

#: Take-off spots measured on more than one day are one site when within this distance.
_SITE_RADIUS_M = 15.0


#: A take-off spot agrees when its log ratio to the fitted ground is within this many of its
#: combined spreads, and the spots pass when this share of them agree.
_SPOT_Z = 2.0


_SPOT_PASS_SHARE = 0.9


def held_out_scores(observed, predicted, sigma, counting) -> dict:
    error = np.asarray(observed) - np.asarray(predicted)
    return {
        "records": int(len(error)),
        "mean_error": float(np.mean(error)),
        "rms_error": survey_lines.rms(error),
        # Relative to the size of the mean: a quantity whose readings average below zero (an
        # onboard eU) would otherwise give a negative RMS.
        "rms_error_relative_to_mean": survey_lines.rms(error) / abs(float(np.mean(observed))),
        "rms_standardised_by_fit_sigma": survey_lines.rms(error / np.asarray(sigma)),
        "rms_standardised_by_counting_sigma": survey_lines.rms(error / np.asarray(counting)),
    }


def paired_bootstrap(
    observed: np.ndarray,
    first: np.ndarray,
    second: np.ndarray,
    lines,
    *,
    samples: int,
    seed: int,
    margin_pct: float | None = None,
) -> dict:
    """``RMS(first) - RMS(second)`` on the same held-out readings, with lines resampled.

    Readings along a line share their errors (the footprint, the flight's level), so whole
    lines are drawn with replacement, both predictions scored on the same draw. The difference
    is in percent of the size of the drawn readings' mean, so its sign is the RMS difference's
    whatever the readings' sign. The first is ``better`` where the 90% interval lies below zero,
    ``worse`` where it lies above, and otherwise ``indistinguishable`` (``verdict``).

    ``outcome`` keeps apart what the interval shows: ``better``, ``worse``, ``within_margin``
    (only with a non-inferiority ``margin_pct``: the upper end lies below it), ``unresolved``
    (the interval spans zero and, with a margin, reaches it: neither better nor shown no worse)
    and ``not_tested`` (no draws).
    """

    observed = np.asarray(observed, dtype=float)
    labels, groups = np.unique(np.asarray(lines).astype(str), return_inverse=True)
    first_squares = np.bincount(groups, weights=(observed - first) ** 2, minlength=len(labels))
    second_squares = np.bincount(groups, weights=(observed - second) ** 2, minlength=len(labels))
    totals = np.bincount(groups, weights=observed, minlength=len(labels))
    counts = np.bincount(groups, minlength=len(labels))

    def difference(picked: np.ndarray) -> float:
        number = counts[picked].sum()
        raw = math.sqrt(first_squares[picked].sum() / number) - math.sqrt(
            second_squares[picked].sum() / number
        )
        scale = abs(totals[picked].sum() / number)
        if scale > 0:
            return float(100 * raw / scale)
        return math.copysign(math.inf, raw) if raw else 0.0

    rng = np.random.default_rng(seed)
    draws = np.array(
        [difference(rng.integers(0, len(labels), len(labels))) for _ in range(samples)]
    )
    low, high = np.percentile(draws, [5, 95]) if len(draws) else (np.nan, np.nan)
    verdict = (
        "better"
        if high < 0
        else "worse"
        if low > 0
        else "indistinguishable"
        if len(draws)
        else None
    )
    shown = None if margin_pct is None or not len(draws) else bool(high < margin_pct)
    outcome = (
        "not_tested"
        if verdict is None
        else verdict
        if verdict in ("better", "worse")
        else "within_margin"
        if shown
        else "unresolved"
    )
    return {
        "difference_pct_of_mean": difference(np.arange(len(labels))),
        "median": float(np.median(draws)) if len(draws) else None,
        "interval_90": [float(low), float(high)] if len(draws) else None,
        "lines": len(labels),
        "samples": int(samples),
        "verdict": verdict,
        "outcome": outcome,
        "non_inferiority_margin_pct": margin_pct,
        "non_inferiority_shown": shown,
    }


def block_passed(comparison: dict) -> bool | None:
    """Whether a block's held-out comparison passes the leave-lines-out rule: True where the
    terrain fit is shown better (or, with a non-inferiority margin, within it), False where it is
    shown worse, and None where the comparison cannot tell (``unresolved``) or was not made
    (``not_tested``).

    An interval across zero does not show the fit no worse, so it is not a pass; nor is it a
    failure, since it does not show the fit worse either. Only a non-inferiority margin with a
    basis can turn such an interval into a pass (``within_margin``); ``paired_bootstrap`` judged
    the outcome against the margin when it made the comparison.
    """

    outcome = comparison["outcome"]
    if outcome in ("better", "within_margin"):
        return True
    if outcome == "worse":
        return False
    return None


def block_overlap(frame: pd.DataFrame, coverage) -> dict:
    """How many readings of each block lie inside another block's reach: there a fold's fit of
    one block also uses the other's readings, which the kriging of its own block does not."""

    x, y = frame.x.to_numpy(dtype=float), frame.y.to_numpy(dtype=float)
    blocks = frame.block_id.astype(str).to_numpy()
    out = {}
    for block in np.unique(blocks):
        mine = blocks == block
        inside = {
            str(row.block_id): int(shapely.contains_xy(row.geometry, x[mine], y[mine]).sum())
            for row in coverage.itertuples()
            if str(row.block_id) != block
        }
        out[str(block)] = {
            "readings": int(mine.sum()),
            "inside_reach_of": {name: count for name, count in inside.items() if count},
        }
    return out


#: What every fold fit shares with the full fit: they come from all lines, as the kriging's
#: variogram does, so neither is scored on a fold it never saw.
SHARED_BY_FOLDS = (
    "beta, the reference model, the consecutive excess and the flight level offsets come from "
    "all lines and are shared by every fold fit, as the Stage 2 variogram is by every kriged fold"
)


def kriging_held_out(
    data: Readings,
    quantity: str,
    folds: np.ndarray,
    grids: gridding.Grids,
) -> np.ndarray:
    """The Stage 2 kriging's prediction of each reading, its fold left out, as flown.

    Each block is kriged from its own records with its fitted model, as the grids were. The
    height-normalised prediction is divided by the reading's height factor and so returned on
    the flown scale of ``data.observed`` (both carry the same level). NaN for readings of blocks
    that were not gridded.
    """

    column = gridding.GRIDDED[quantity][0]
    factor_column = QUANTITIES[quantity][4]
    frame = data.frame
    predicted = np.full(len(frame), np.nan)
    for block_id, record in grids.blocks.items():
        entry = record.get("quantities", {}).get(quantity, {}) if record.get("gridded") else {}
        model = entry.get("model")
        if not model:
            continue
        chosen = (frame.block_id == block_id).to_numpy()
        part = frame[chosen]
        errors = gridding.block_errors(part, column)
        groups = folds[chosen][errors.usable]
        if len(errors.values) < 3 or len(np.unique(groups)) < 2:
            continue
        table = geostatistics.cross_validate(
            errors.records[["x", "y"]].to_numpy(dtype=float),
            errors.values,
            geostatistics.CovarianceModel(
                "spherical", model["sill"], model["range_m"], model["nugget"]
            ),
            groups=groups,
            error_variance=errors.random_variance,
        )
        index = np.flatnonzero(chosen)[errors.usable]
        predicted[index] = table.predicted.to_numpy(dtype=float) / errors.records[
            factor_column
        ].to_numpy(dtype=float)
    return predicted


def take_off_spots(
    records: pd.DataFrame,
    quantity: str,
    settings: RadiometricSettings,
    variance_floors: dict[str, dict[str, float]] | None,
    *,
    on_ground_m: float = 0.8,
) -> pd.DataFrame:
    """On-ground readings at take-off and landing spots, merged into sites.

    A spot is a run of at least three positioned on-ground records of one recording, as the
    climbs are found (``height.climbs``). Its value is their mean in concentration units, with
    its flight's level factor where the levelling applied one, as the airborne readings take
    it (``readings``), and its sigma their random counting error (the floor is shared with the
    airborne readings and cancels against the fitted ground). Spots are joined into sites by
    complete linkage, so no two spots of a site lie more than ``_SITE_RADIUS_M`` apart; a site
    is the inverse-variance mean of its visits, which it lists with their positions.
    """

    column, sigma_column, nuclide, level, _factor, _unit = QUANTITIES[quantity]
    scale = UNIT_FACTORS[settings.unit_factors][nuclide] if nuclide else 1.0
    floors = {
        segment: float(entry.get(column, 0.0)) for segment, entry in (variance_floors or {}).items()
    }
    offset_column = f"level_offset_{level}"
    spots = []
    for recording, group in records.groupby("recording", sort=False):
        group = group.sort_values("centre_time_ms")
        on_ground = (
            (group.clearance_m.to_numpy(dtype=float) < on_ground_m)
            & np.isfinite(group.x.to_numpy(dtype=float))
            & np.isfinite(group[column].to_numpy(dtype=float))
        )
        index = np.flatnonzero(on_ground)
        for run in np.split(index, np.flatnonzero(np.diff(index) > 1) + 1):
            if len(run) < 3:
                continue
            part = group.iloc[run]
            floor = floors.get(str(part.segment.iloc[0]), 0.0) if nuclide else 0.0
            random_variance = np.maximum(part[sigma_column].to_numpy(dtype=float) ** 2 - floor, 0)
            offset = (
                float(np.nan_to_num(np.nanmedian(part[offset_column].to_numpy(dtype=float))))
                if offset_column in part and np.isfinite(part[offset_column]).any()
                else 0.0
            )
            # eU's level offsets are additive and never applied, as for the airborne readings.
            gain = 1.0 if level == "eu" else math.exp(offset)
            spots.append(
                {
                    "recording": str(recording),
                    "x": float(np.median(part.x)),
                    "y": float(np.median(part.y)),
                    "records": len(run),
                    "value": float(part[column].mean()) / scale * gain,
                    "sigma": float(np.sqrt(random_variance.sum()) / len(run)) / scale * gain,
                }
            )
    table = pd.DataFrame(spots)
    if table.empty:
        return table
    from scipy.cluster.hierarchy import fcluster, linkage

    table["site"] = (
        fcluster(linkage(table[["x", "y"]].to_numpy(), "complete"), _SITE_RADIUS_M, "distance")
        if len(table) > 1
        else 1
    )
    rows = []
    for site, part in table.groupby("site"):
        weights = 1.0 / np.maximum(part.sigma.to_numpy(), 1e-12) ** 2
        rows.append(
            {
                "site": int(cast(int, site)),
                "x": float(np.average(part.x, weights=weights)),
                "y": float(np.average(part.y, weights=weights)),
                "visits": len(part),
                "records": int(part.records.sum()),
                "value": float(np.average(part.value, weights=weights)),
                "sigma": float(1.0 / np.sqrt(weights.sum())),
                "visit_values": [float(value) for value in part.value],
                "visit_positions": [
                    [float(x), float(y)] for x, y in zip(part.x, part.y, strict=True)
                ],
            }
        )
    return pd.DataFrame(rows)


def _grid_sample(ground: terrain_kernel.Surface, grid: np.ndarray, x, y) -> np.ndarray:
    """A north-up grid at points, bilinear, NaN where any neighbour is missing."""

    from scipy import ndimage

    frame = ground.frame
    column = (np.asarray(x, dtype=float) - frame.west) / frame.cell_m - 0.5
    row = (frame.north - np.asarray(y, dtype=float)) / frame.cell_m - 0.5
    return ndimage.map_coordinates(grid, [row, column], order=1, mode="constant", cval=np.nan)


#: Fewest climbs at other sites from which a site's pad-to-surroundings centre and spread are
#: taken.
_SPOT_MIN_CLIMBS = 5


def compare_spots(
    spots: pd.DataFrame,
    ground: terrain_kernel.Surface,
    estimate: np.ndarray,
    sigma: np.ndarray | None,
    published: np.ndarray,
    pads: list[dict] | None,
) -> dict:
    """The take-off sites against a ground surface there (acceptance 3).

    The pad reading sees the few metres of pad under the drone; the ground at the site is the
    ground around it, at the surface's resolution. The climbs over the pads measure how the two
    differ, ``ln(surroundings / pad)`` per climb (``pads``, from ``calibrate_attenuation`` at
    the applied attenuation). A site is judged against the climbs at the other sites (those
    whose pads lie more than ``_SITE_RADIUS_M`` from every visit of the site), so its own
    climbs do not set the band it is judged in: it agrees when ``ln(pad / surface)`` lies
    within ``_SPOT_Z`` times the root sum of squares of their spread and the two relative
    sigmas of their median. ``sigma`` is the surface's own uncertainty (none for a surface
    without one). Sites inside the published reach are judged; the others are listed. The
    count of sites within the same band about zero is reported beside it.
    """

    climbs = pd.DataFrame(pads or [])
    if spots.empty or len(climbs) < _SPOT_MIN_CLIMBS + 1:
        return {"judged": 0, "passed": None, "reason": "no take-off spot or too few climbs"}
    model = _grid_sample(ground, estimate, spots.x, spots.y)
    model_sigma = (
        _grid_sample(ground, sigma, spots.x, spots.y) if sigma is not None else np.zeros(len(spots))
    )
    inside = _grid_sample(ground, published.astype(float), spots.x, spots.y) > 0.5
    pad_x, pad_y = climbs.x.to_numpy(dtype=float), climbs.y.to_numpy(dtype=float)
    pad_ln = climbs.ln_surroundings_over_pad.to_numpy(dtype=float)
    values, sigmas = spots.value.to_numpy(dtype=float), spots.sigma.to_numpy(dtype=float)
    x, y = spots.x.to_numpy(dtype=float), spots.y.to_numpy(dtype=float)
    sites, visits_of = spots.site.to_numpy(dtype=int), spots.visits.to_numpy(dtype=int)
    rows, judged = [], []
    for index, positions in enumerate(spots.visit_positions):
        visits = np.asarray(positions, dtype=float).reshape(-1, 2)
        near = np.min(
            np.hypot(pad_x[:, None] - visits[None, :, 0], pad_y[:, None] - visits[None, :, 1]),
            axis=1,
        )
        others = pad_ln[near > _SITE_RADIUS_M]
        value, fitted = float(values[index]), float(model[index])
        own_sigma = float(model_sigma[index]) if np.isfinite(model_sigma[index]) else 0.0
        usable = (
            value > 0 and np.isfinite(fitted) and fitted > 0 and len(others) >= _SPOT_MIN_CLIMBS
        )
        centre = -float(np.median(others)) if usable else None
        spread_ln = float(np.std(others, ddof=1)) if usable else None
        log_ratio = math.log(value / fitted) if usable else None
        spread = (
            math.sqrt(spread_ln**2 + (sigmas[index] / value) ** 2 + (own_sigma / fitted) ** 2)
            if usable and spread_ln is not None
            else None
        )
        agrees = (
            bool(abs(log_ratio - centre) <= _SPOT_Z * spread)
            if log_ratio is not None and centre is not None and spread
            else None
        )
        about_zero = (
            bool(abs(log_ratio) <= _SPOT_Z * spread) if log_ratio is not None and spread else None
        )
        rows.append(
            {
                "site": int(sites[index]),
                "x": float(x[index]),
                "y": float(y[index]),
                "visits": int(visits_of[index]),
                "pad_value": value,
                "pad_sigma": float(sigmas[index]),
                "model_value": fitted if np.isfinite(fitted) else None,
                "model_sigma": own_sigma if np.isfinite(model_sigma[index]) else None,
                "ratio_pad_over_model": value / fitted if usable else None,
                "other_climbs": int(len(others)),
                "expected_ln_pad_over_model": centre,
                "allowed_ln": _SPOT_Z * spread if spread else None,
                "inside_reach": bool(inside[index]),
                "agrees": agrees,
                "agrees_about_one": about_zero,
            }
        )
        if inside[index] and agrees is not None:
            judged.append(rows[-1])
    agreeing = sum(1 for row in judged if row["agrees"])
    ratios = [row["ratio_pad_over_model"] for row in judged]
    return {
        "judged": len(judged),
        "agreeing": agreeing,
        "passed": bool(len(judged) >= 3 and agreeing >= _SPOT_PASS_SHARE * len(judged))
        if judged
        else None,
        "agreeing_about_one": sum(1 for row in judged if row["agrees_about_one"]),
        "rule": f"ln(pad / model) within {_SPOT_Z:g} x sqrt(spread^2 + relative sigmas^2) of the "
        "median ln(pad / surroundings) of the climbs at the other sites (more than "
        f"{_SITE_RADIUS_M:g} m from each of the site's visits, at least {_SPOT_MIN_CLIMBS}), "
        f"at {_SPOT_PASS_SHARE:.0%} of the sites inside the reach (at least three)",
        "climbs": int(len(climbs)),
        "climbs_spread_ln": float(np.std(pad_ln, ddof=1)),
        "climbs_median_ratio_pad_over_surroundings": float(np.exp(-np.median(pad_ln))),
        "median_ratio_pad_over_model": float(np.median(ratios)) if ratios else None,
        "sites": rows,
    }


def leave_lines_out_rule(margin_pct: float | None) -> str:
    """The leave-lines-out rule in words, for the margin the run applied."""

    compared = (
        "per block, the terrain inversion's RMS error on the held-out flown readings against the "
        "Stage 2 kriging's on the same folds and readings, both carried to the flown scale, as "
        "the 90% interval of their difference in percent of the readings' mean, lines resampled"
    )
    undecided = (
        "; a block whose interval spans zero is unresolved and one with no comparison is not "
        "tested, and either neither passes nor fails (passed is null)"
    )
    if margin_pct is None:
        return (
            f"{compared}: a block passes where the interval lies wholly below zero (better) and "
            f"fails where it lies wholly above (worse){undecided}. No non-inferiority margin is "
            "set, so no block is shown to be no worse than the kriging"
        )
    return (
        f"{compared}: a block passes where the interval lies wholly below zero (better) or its "
        f"upper end lies below the non-inferiority margin of {margin_pct:g}% (within margin), "
        f"and fails where it lies wholly above zero (worse){undecided}"
    )


def acceptance(quantities: dict[str, dict], margin_pct: float | None = None) -> dict:
    """The acceptance results the inversion itself measures, per quantity."""

    inverted = {name: entry for name, entry in quantities.items() if entry.get("inverted")}
    return {
        "synthetic_tests": "tests/test_radiometrics_inversion.py, run with the repository's "
        "tests rather than by the operation",
        "leave_lines_out_rule": leave_lines_out_rule(margin_pct),
        "leave_lines_out": {
            name: {
                block: record["passed"]
                for block, record in entry.get("leave_lines_out", {}).get("blocks", {}).items()
            }
            for name, entry in inverted.items()
        },
        "leave_lines_out_outcomes": {
            name: {
                block: record.get("terrain_minus_kriging", {}).get("outcome", "not_tested")
                for block, record in entry.get("leave_lines_out", {}).get("blocks", {}).items()
            }
            for name, entry in inverted.items()
        },
        "take_off_spots_rule": _spot_rule(inverted),
        "take_off_spots": {
            name: {
                surface: record.get("passed")
                for surface, record in entry.get("take_off_spots", {}).items()
            }
            for name, entry in inverted.items()
        },
    }


def _spot_rule(inverted: dict[str, dict]) -> str | None:
    for entry in inverted.values():
        rule = entry.get("take_off_spots", {}).get("terrain", {}).get("rule")
        if rule:
            return rule
    return None
