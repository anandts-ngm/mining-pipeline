"""Geochemical population statistics, shared by every phase that thresholds an element.

Field pXRF screening, rock-chip assays and soil grids all end at the same two questions - what
is background here, and which readings sit above it - and each brings the same hazards: censored
non-detects that must not be averaged as zeros, lognormal populations that make raw-ppm fences
meaningless, and thresholds that quietly become unreachable. The answers were first worked out
for the pXRF campaign; this module is their home so the lab-assay phases inherit them instead of
re-deriving them.

Nothing here knows about instruments, files or runs. Inputs are values, detection limits and
tidy frames; judgements about what a value *is* belong to the reader that produced it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "PHYSICAL_CEILING_PPM",
    "CensorConvention",
    "RatioConversion",
    "background_fence",
    "deposit_index",
    "element_thresholds",
    "flag_anomalies",
    "median_ratio_conversion",
    "substitute_censored",
]

#: One million ppm is 100 wt%. A threshold above it is an artefact of extrapolating a fence, not
#: a concentration anything can have.
PHYSICAL_CEILING_PPM: float = 1_000_000.0

#: Below this many detections a population cannot describe its own background.
MIN_DETECTIONS_FOR_FENCE: int = 8


class CensorConvention(StrEnum):
    """What to write in place of a censored value when a computation cannot carry a gap.

    Substitution is a last resort - statistics here exclude censored readings rather than invent
    values for them - but some downstream consumers (a grid interpolation, an export to software
    that has no notion of censoring) need a number. The convention is then recorded next to the
    numbers, because half-DL and full-DL populations are not comparable.
    """

    HALF_DETECTION_LIMIT = "half-detection-limit"
    DETECTION_LIMIT = "detection-limit"
    ZERO = "zero"


def substitute_censored(values, detection_limits, *, convention: CensorConvention):
    """Fill censored (NaN) values from their own detection limits under one stated convention."""

    import pandas as pd

    values = pd.Series(values, dtype="float64")
    limits = pd.Series(detection_limits, dtype="float64")
    if len(values) != len(limits):
        raise ValueError("values and detection limits must be the same length")
    match convention:
        case CensorConvention.ZERO:
            return values.fillna(0.0)
        case CensorConvention.HALF_DETECTION_LIMIT:
            return values.fillna(limits.div(2.0))  # ty: ignore[no-matching-overload]
        case CensorConvention.DETECTION_LIMIT:
            return values.fillna(limits)


@dataclass(frozen=True)
class RatioConversion:
    """One method's readings put on another's scale by the samples both measured.

    ``log10_factor`` is the median of log10(reference / reading) over the ``pairs``, so a
    reading times :attr:`factor` is on the reference's scale. ``log_sd`` is that log ratio's
    median absolute deviation scaled to a standard deviation (1.4826 MAD), the scatter a single
    converted reading keeps.
    """

    pairs: int
    log10_factor: float
    log_sd: float

    @property
    def factor(self) -> float:
        return float(10**self.log10_factor)

    @property
    def scatter_factor(self) -> float:
        return float(10**self.log_sd)


def median_ratio_conversion(reference, reading) -> RatioConversion:
    """The median-ratio conversion of ``reading`` to the scale of ``reference``, pair by pair.

    Both are positive detected values of the same samples, in the same order. The median and
    the median absolute deviation are used rather than a mean and a standard deviation because
    a few readings of a different spot of the sample, or of a grain, are far off the rest.
    """

    import numpy as np

    reference = np.asarray(reference, dtype=float)
    reading = np.asarray(reading, dtype=float)
    if reference.shape != reading.shape or reference.ndim != 1:
        raise ValueError("a conversion pairs one reference value with each reading")
    if not len(reference):
        raise ValueError("a conversion needs at least one pair")
    if not (np.isfinite(reference).all() and np.isfinite(reading).all()):
        raise ValueError("paired values must be finite")
    if (reference <= 0).any() or (reading <= 0).any():
        raise ValueError("paired values must be detected, positive concentrations")
    ratio = np.log10(reference / reading)
    centre = float(np.median(ratio))
    return RatioConversion(
        pairs=len(ratio),
        log10_factor=centre,
        log_sd=float(1.4826 * np.median(np.abs(ratio - centre))),
    )


def background_fence(
    values, *, ceiling_ppm: float = PHYSICAL_CEILING_PPM, detection_limits=()
) -> tuple[float | None, str]:
    """``(fence, reason)`` - the Tukey upper fence on log values, or ``None`` with why not.

    A percentile threshold promotes a fixed share of any population to "anomalous" - the 95th
    always finds 5%, whether or not the ground carries anything. Tukey's fence is a property of
    the spread instead. It is not a zero-false-positive rule: on a clean lognormal background it
    still keeps a few tenths of a percent. What it buys is proportionality - that fraction stays
    put as the background tightens, and rises to meet a genuine outlier population.

    Logs because geochemical populations are lognormal. The two rejections matter as much as the
    fence: one above a physical ceiling, and one above everything the population contains, are
    both thresholds nothing can cross, and publishing either as a background level invites the
    reader to conclude the ground is quiet when the test simply could not fire.
    """

    import numpy as np

    array = np.asarray(values, dtype="float64")
    finite = array[np.isfinite(array) & (array > 0)]
    if finite.size < MIN_DETECTIONS_FOR_FENCE:
        return None, f"only {finite.size} detection(s); too few to describe a background"
    if len(detection_limits):
        quartiles = reverse_km_quantiles(finite, detection_limits, [0.25, 0.75])
        if not np.isfinite(quartiles).all():
            return None, "background quartiles are below detection limits and cannot be estimated"
        q1, q3 = np.log10(quartiles)
    else:
        q1, q3 = np.percentile(np.log10(finite), [25, 75])
    spread = float(q3 - q1)
    if spread <= 0:
        return None, "every detection has the same value; no spread to fence"
    fence = float(10 ** (q3 + 1.5 * spread))
    observed_max = float(finite.max())
    if fence > ceiling_ppm:
        return None, f"fence {fence:,.0f} ppm exceeds {ceiling_ppm:,.0f} ppm (100 wt%)"
    if fence >= observed_max:
        return None, (
            f"fence {fence:,.0f} ppm is at or above the observed maximum {observed_max:,.0f} ppm; "
            "no reading could exceed it"
        )
    return fence, ""


def reverse_km_quantiles(detected, detection_limits, probabilities):
    """Estimate left-censored quantiles; unidentified lower-tail quantiles remain NaN.

    Negating concentrations turns upper limits into right censoring. Reflecting the
    Kaplan–Meier event masses back preserves ties without assigning values to nondetects.
    """
    import numpy as np
    from scipy.stats import CensoredData, ecdf

    detected, limits, probabilities = (
        np.asarray(v, dtype=float) for v in (detected, detection_limits, probabilities)
    )
    if any(v.ndim != 1 for v in (detected, limits, probabilities)):
        raise ValueError("concentrations, limits and probabilities must be vectors")
    if not all(np.isfinite(v).all() and (v > 0).all() for v in (detected, limits)):
        raise ValueError("concentrations and detection limits must be positive and finite")
    if not np.isfinite(probabilities).all() or ((probabilities <= 0) | (probabilities > 1)).any():
        raise ValueError("quantile probabilities must be in (0, 1]")
    result = np.full(probabilities.shape, np.nan)
    if not len(detected):
        return result
    survival = ecdf(CensoredData(uncensored=-detected, right=-limits)).sf
    masses = np.r_[1.0, survival.probabilities[:-1]] - survival.probabilities
    events = masses > 0
    values = -survival.quantiles[events][::-1]
    unresolved = float(survival.probabilities[-1])
    cumulative = unresolved + np.cumsum(masses[events][::-1])
    for i, probability in enumerate(probabilities):
        if probability > unresolved + 1e-12:
            result[i] = values[
                min(np.searchsorted(cumulative + 1e-12, probability), len(values) - 1)
            ]
    return result


def element_thresholds(tidy, *, elements: tuple[str, ...] | None = None):
    """Per element: background fence, screening verdict and the population that produced it.

    ``tidy`` is the shape every reader in this project emits - one row per reading per element,
    with ``element``, ``value_ppm`` and a boolean ``censored``. Elements that cannot support a
    threshold are reported with ``usable=False`` and the reason, never dropped: "we could not
    screen W" and "W is at background everywhere" are different findings and must not look the
    same.
    """

    import numpy as np
    import pandas as pd

    wanted = elements or tuple(sorted(tidy["element"].unique()))
    rows = []
    for element in wanted:
        subset = tidy[tidy["element"] == element]
        detected = subset[~subset["censored"]]["value_ppm"].dropna()
        censored = subset[subset["censored"]]
        limits = censored.get("detection_limit_ppm", pd.Series(index=censored.index, dtype=float))
        known_limits = len(censored) > 0 and np.isfinite(limits).all() and (limits > 0).all()
        method = (
            "REVERSE_KAPLAN_MEIER"
            if known_limits
            else "DETECTED_ONLY_UNKNOWN_LIMITS"
            if len(censored)
            else "UNCENSORED"
        )
        if subset.empty:
            fence, reason = None, "element not measured"
        else:
            fence, reason = background_fence(
                detected, detection_limits=limits if known_limits else ()
            )
        upper_quantiles = (
            reverse_km_quantiles(detected[detected > 0], limits, [0.9, 0.95])
            if known_limits
            else np.percentile(detected, [90, 95])
            if len(detected)
            else [np.nan, np.nan]
        )
        rows.append(
            {
                "element": element,
                "readings": int(len(subset)),
                "detections": int(len(detected)),
                "usable": fence is not None,
                "fence_ppm": fence,
                "reason": reason,
                "population_method": method,
                "censored_readings": len(censored),
                "unknown_detection_limits": int((~np.isfinite(limits) | (limits <= 0)).sum()),
                "p90_ppm": float(upper_quantiles[0]) if np.isfinite(upper_quantiles[0]) else None,
                "p95_ppm": float(upper_quantiles[1]) if np.isfinite(upper_quantiles[1]) else None,
                "max_ppm": float(detected.max()) if len(detected) else None,
            }
        )
    return pd.DataFrame(rows)


def flag_anomalies(wide, thresholds, *, suffix: str = "_ppm"):
    """Add ``<element>_anomalous`` flags to a wide frame from an ``element_thresholds`` table.

    Elements without a usable threshold get a null flag, not ``False`` - "not screened" is not
    "not anomalous", and a boolean column cannot say which it means.
    """

    import pandas as pd

    frame = wide.copy()
    for row in thresholds.itertuples():
        column = f"{row.element}{suffix}"
        if column not in frame.columns:
            continue
        if not row.usable:
            frame[f"{row.element}_anomalous"] = pd.NA
            continue
        frame[f"{row.element}_anomalous"] = frame[column] > row.fence_ppm
    return frame


def deposit_index(wide, suite: tuple[str, ...], *, suffix: str = "_ppm"):
    """A multi-element pathfinder index: the mean z-score of log values across ``suite``.

    Returns ``None`` when any suite element has no column or no spread - a "porphyry index"
    computed without S, or against a constant column, is a different quantity wearing the same
    name. Rows missing any suite value carry NaN rather than a mean of what happened to be
    present, for the same reason.
    """

    import numpy as np
    import pandas as pd

    scores = []
    for element in suite:
        column = f"{element}{suffix}"
        if column not in wide.columns:
            return None
        values = pd.to_numeric(wide[column], errors="coerce")
        logged = np.log10(values.where(values > 0))
        spread = logged.std()
        if not np.isfinite(spread) or spread == 0:
            return None
        scores.append((logged - logged.mean()) / spread)
    stacked = pd.concat(scores, axis=1)
    # any() rather than mean-of-available: a row missing one pathfinder is not comparable to a
    # row carrying all of them.
    index = stacked.mean(axis=1)
    index[stacked.isna().any(axis=1)] = np.nan
    return index
