"""How far a survey places its readings from where they were taken, from its own close repeats.

Two readings recorded within a few metres of each other on different passes differ by their
noise, by what is left of their day levels and by the field's change between where each was
really taken. The part of that change the recorded positions explain, the gradient times their
recorded separation, is taken off; what is left over steep ground beyond the quiet ground's
spread is the gradient times the two position errors. Comparing the spread in classes of
gradient with the quiet spread therefore measures the position error, in the units the
inversion's bins see the gradient: the plane fitted to each bin's readings (:func:`bin_planes`).

At Nudengiin Khar (run ``nkh-mag-20261104-r3`` corrected to one base datum, the 25 m bins of
its walked inversions) the 16,035 pairs of walking readings within 3 m taken at least an hour
apart give a per-axis position error of the handheld GPS of about 1.3 m (``ARCHITECTURE``).
"""

from __future__ import annotations

import numpy as np

__all__ = ["bin_planes", "plane_gradients", "position_error"]

#: Readings within this distance of each other count as repeats of one place.
PAIR_RADIUS_M = 3.0
#: Repeats must be this far apart in time, so they come from different passes whose GPS errors
#: are independent; consecutive readings of one pass share theirs.
MIN_SEPARATION_S = 3600.0
#: Pairs over ground this quiet (nT/m) measure the noise left when position does not matter.
QUIET_GRADIENT_NT_M = 0.25
#: Pairs over ground at least this steep (nT/m) measure the position error.
STEEP_GRADIENT_NT_M = 0.5
#: The fewest quiet pairs, and the fewest pairs in each gradient class, an estimate takes.
MIN_QUIET_PAIRS = 50
MIN_CLASS_PAIRS = 50
#: Gradient classes are quantiles of the steep pairs' gradients, at most this many.
GRADIENT_CLASSES = 8
#: The least spread (one standard deviation, metres) a bin's readings need across their main
#: line for a plane to measure the gradient across it. Judgement: the distance within which two
#: readings count as one place (``PAIR_RADIUS_M``), about twice the handheld GPS's error. The
#: readings of one pass spread about 0.8 m across it, less than that error, so a plane fitted
#: to them takes its cross-line slope from the GPS's jitter: at Nudengiin Khar it came out 2.8
#: times the along-line slope in bins of one pass (1.6 times where passes cross) and roughly
#: doubled the position term of the inversion's uncertainty.
MIN_CROSS_SPREAD_M = PAIR_RADIUS_M

_MAD_TO_SD = 1.4826


def bin_planes(x, y, values, groups) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Each bin's readings' scatter about the trend fitted to them (nT), that trend's
    horizontal gradient vector (nT/m, east and north, shape (bins, 2)) and the size of the
    bin's horizontal gradient (nT/m). ``groups`` maps each bin to the indices of its readings.

    Readings that spread across their main line by ``MIN_CROSS_SPREAD_M`` or more are fitted a
    plane, whose gradient is the vector and its length the size. Readings along one pass
    resolve only the slope along it: the vector is that slope along the pass, and the size is
    the slope times the square root of two, what a gradient of no preferred direction is
    expected to be given one of its components. A bin with fewer than four finite readings
    shows no scatter (0) and no gradient (NaN).
    """

    spread = np.zeros(len(groups))
    gradient = np.full((len(groups), 2), np.nan)
    size = np.full(len(groups), np.nan)
    for ordinal, members in enumerate(groups.values()):
        members = np.asarray(members)
        kept = members[np.isfinite(values[members])]
        if len(kept) < 4:
            continue
        offsets = np.column_stack((x[kept] - x[kept].mean(), y[kept] - y[kept].mean()))
        variances, axes = np.linalg.eigh(offsets.T @ offsets / len(kept))
        along = axes[:, 1]
        if np.sqrt(max(float(variances[0]), 0.0)) >= MIN_CROSS_SPREAD_M:
            design = np.column_stack((np.ones(len(kept)), offsets))
        else:
            design = np.column_stack((np.ones(len(kept)), offsets @ along))
        coefficients, _residuals, rank, _singular = np.linalg.lstsq(
            design, values[kept], rcond=None
        )
        residual = values[kept] - design @ coefficients
        spread[ordinal] = float(np.sqrt(np.sum(residual**2) / (len(kept) - design.shape[1])))
        if rank < design.shape[1]:
            continue
        if design.shape[1] == 3:
            gradient[ordinal] = coefficients[1:3]
            size[ordinal] = float(np.hypot(*coefficients[1:3]))
        else:
            gradient[ordinal] = coefficients[1] * along
            size[ordinal] = float(abs(coefficients[1]) * np.sqrt(2.0))
    return spread, gradient, size


def plane_gradients(x, y, values, bin_m: float) -> np.ndarray:
    """Each reading's horizontal gradient, shape (readings, 3): the vector (east, north) and the
    size of the gradient of its ``bin_m`` square bin (:func:`bin_planes`), NaN where its bin has
    none."""

    import pandas as pd

    keys = pd.DataFrame(
        {"bx": np.floor(x / bin_m).astype(np.int64), "by": np.floor(y / bin_m).astype(np.int64)}
    )
    groups = keys.groupby(["bx", "by"], sort=False).indices
    _spread, gradient, size = bin_planes(x, y, values, groups)
    out = np.full((len(x), 3), np.nan)
    for ordinal, members in enumerate(groups.values()):
        out[members, :2] = gradient[ordinal]
        out[members, 2] = size[ordinal]
    return out


def _robust_sd(values: np.ndarray) -> float:
    return float(_MAD_TO_SD * np.median(np.abs(values - np.median(values))))


def _pairs(x, y, values, times_s):
    """The readings' close repeats: index pairs within ``PAIR_RADIUS_M`` taken at least
    ``MIN_SEPARATION_S`` apart."""

    from scipy.spatial import cKDTree  # ty: ignore[unresolved-import]

    usable = np.flatnonzero(
        np.isfinite(x) & np.isfinite(y) & np.isfinite(values) & np.isfinite(times_s)
    )
    if len(usable) < 2:
        return np.empty(0, dtype=int), np.empty(0, dtype=int)
    pairs = cKDTree(np.column_stack((x[usable], y[usable]))).query_pairs(
        PAIR_RADIUS_M, output_type="ndarray"
    )
    first, second = usable[pairs[:, 0]], usable[pairs[:, 1]]
    apart = np.abs(times_s[first] - times_s[second]) >= MIN_SEPARATION_S
    return first[apart], second[apart]


def position_error(x, y, values, times_s, gradient, *, basis_scale: str = "") -> dict:
    """The horizontal position error of a survey's readings (one standard deviation per axis,
    metres) from its close repeats, with the evidence.

    ``values`` are the corrected readings on one datum, ``times_s`` their times in seconds and
    ``gradient`` each reading's horizontal gradient vector and size (:func:`plane_gradients`).
    Each pair's difference less the pair's mean gradient vector times its recorded separation
    leaves its noise and its position errors, ``var = 2 s0^2 + 2 g^2 p^2``, where ``g`` is the
    pair's mean gradient size and ``s0`` is the per-reading
    noise the quiet pairs show. Each class of steep pairs gives ``p`` from its robust spread and
    median gradient, and the estimate is the pair-weighted median of the classes. The record's
    ``status`` is ``ESTIMATED``, or ``INSUFFICIENT`` with the reason where too few quiet or
    steep pairs exist.
    """

    x, y, values, times_s = (np.asarray(item, dtype=float) for item in (x, y, values, times_s))
    gradient = np.asarray(gradient, dtype=float).reshape(-1, 3)
    record: dict = {
        "method": "close repeats of different passes, less the gradient times their recorded "
        "separation, against the bin-plane gradient",
        "pair_radius_m": PAIR_RADIUS_M,
        "minimum_separation_s": MIN_SEPARATION_S,
        "gradient_basis": basis_scale or "plane fitted to each bin's readings",
    }
    first, second = _pairs(x, y, values, times_s)
    one, other = gradient[first], gradient[second]
    both = np.isfinite(one).all(axis=1) & np.isfinite(other).all(axis=1)
    mean = np.where(both[:, None], 0.5 * (one + other), np.where(np.isfinite(one), one, other))
    known = np.isfinite(mean).all(axis=1)
    separation = np.column_stack((x[first] - x[second], y[first] - y[second]))
    explained = np.sum(mean[:, :2] * separation, axis=1)
    difference = (values[first] - values[second] - explained)[known]
    pair_gradient = mean[known, 2]
    record["pairs"] = int(len(difference))
    quiet = pair_gradient < QUIET_GRADIENT_NT_M
    steep = pair_gradient >= STEEP_GRADIENT_NT_M
    record["quiet_pairs"] = int(quiet.sum())
    record["steep_pairs"] = int(steep.sum())
    if quiet.sum() < MIN_QUIET_PAIRS or steep.sum() < MIN_CLASS_PAIRS:
        return {
            **record,
            "status": "INSUFFICIENT",
            "reason": f"needs {MIN_QUIET_PAIRS} pairs under {QUIET_GRADIENT_NT_M} nT/m and "
            f"{MIN_CLASS_PAIRS} at or above {STEEP_GRADIENT_NT_M} nT/m",
        }
    quiet_sd = _robust_sd(difference[quiet])
    count = max(1, min(GRADIENT_CLASSES, int(steep.sum()) // MIN_CLASS_PAIRS))
    edges = np.unique(np.quantile(pair_gradient[steep], np.linspace(0.0, 1.0, count + 1)))
    classes = []
    for lower, upper in zip(edges[:-1], edges[1:], strict=True):
        chosen = steep & (pair_gradient >= lower) & (pair_gradient <= upper)
        if chosen.sum() < MIN_CLASS_PAIRS:
            continue
        spread = _robust_sd(difference[chosen])
        typical = float(np.median(pair_gradient[chosen]))
        excess = max(spread**2 - quiet_sd**2, 0.0)
        classes.append(
            {
                "gradient_nt_m": [float(lower), float(upper)],
                "pairs": int(chosen.sum()),
                "median_gradient_nt_m": typical,
                "robust_sd_nt": spread,
                "position_error_m": float(np.sqrt(excess / (2.0 * typical**2))),
            }
        )
    estimates = np.array([item["position_error_m"] for item in classes])
    weights = np.array([item["pairs"] for item in classes], dtype=float)
    order = np.argsort(estimates)
    cumulative = np.cumsum(weights[order])
    estimate = float(estimates[order][np.searchsorted(cumulative, 0.5 * cumulative[-1])])
    return {
        **record,
        "status": "ESTIMATED",
        "position_error_m": estimate,
        "quiet_pair_robust_sd_nt": quiet_sd,
        # Each reading of a quiet pair carries half its difference's variance: the noise the
        # error model's sensor, base, level and main-field terms should cover.
        "quiet_reading_noise_nt": float(quiet_sd / np.sqrt(2.0)),
        "classes": classes,
    }
