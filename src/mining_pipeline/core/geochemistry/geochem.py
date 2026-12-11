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
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

    from mining_pipeline.core.geostatistics import NormalScore

__all__ = [
    "PHYSICAL_CEILING_PPM",
    "CensoredDistribution",
    "RatioConversion",
    "background_fence",
    "censored_normal_score",
    "element_thresholds",
    "median_ratio_conversion",
    "screen",
    "written_verdicts",
    "reverse_km_distribution",
    "reverse_km_quantiles",
]

#: One million ppm is 100 wt%. A threshold above it is an artefact of extrapolating a fence, not
#: a concentration anything can have.
PHYSICAL_CEILING_PPM: float = 1_000_000.0

#: Below this many detections a population cannot describe its own background.
MIN_DETECTIONS_FOR_FENCE: int = 8
#: How many interquartile ranges of the log values above the upper quartile the fence lies.
FENCE_IQR_MULTIPLE: float = 1.5


@dataclass(frozen=True)
class FenceRule:
    """The background fence's settings, which the processing standard sets for the pXRF and
    laboratory populations (``fence_minimum_detections``, ``fence_iqr_multiple``)."""

    minimum_detections: int = MIN_DETECTIONS_FOR_FENCE
    iqr_multiple: float = FENCE_IQR_MULTIPLE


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
    values,
    *,
    ceiling_ppm: float = PHYSICAL_CEILING_PPM,
    detection_limits=(),
    rule: FenceRule = FenceRule(),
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
    if finite.size < rule.minimum_detections:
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
    fence = float(10 ** (q3 + rule.iqr_multiple * spread))
    observed_max = float(finite.max())
    if fence > ceiling_ppm:
        return None, f"fence {fence:,.0f} ppm exceeds {ceiling_ppm:,.0f} ppm (100 wt%)"
    if fence >= observed_max:
        return None, (
            f"fence {fence:,.0f} ppm is at or above the observed maximum {observed_max:,.0f} ppm; "
            "no reading could exceed it"
        )
    return fence, ""


@dataclass(frozen=True)
class CensoredDistribution:
    """The distribution of a population some of whose results lie below a detection limit.

    ``values`` are the distinct detected values in increasing order; ``below`` and
    ``at_or_below`` are the shares of the whole population below each and at or below each.
    The share below the smallest detected value (``below[0]``) belongs to results below limits
    no higher than it, and no detection says where under those limits it lies.
    """

    values: np.ndarray
    below: np.ndarray
    at_or_below: np.ndarray


def reverse_km_distribution(
    detected, detection_limits, *, detected_weights=None, limit_weights=None
) -> CensoredDistribution:
    """The reverse Kaplan-Meier estimate of a left-censored population's distribution.

    Negating concentrations turns upper limits into right censoring, which the Kaplan-Meier
    product-limit estimate handles: going down from the largest detected value, the share
    below each is the share at or below it times one minus its own count over the count at
    risk there, the detections at or below it with the results whose limit is at or below it.
    A result below a limit is so counted among the values under its limit without being given
    one, and tied values keep their joint share. A weight counts its result as that many equal
    ones (a declustering weight, say); without weights every result counts once.
    """

    import numpy as np

    detected, limits = (np.asarray(v, dtype=float) for v in (detected, detection_limits))
    if detected.ndim != 1 or limits.ndim != 1:
        raise ValueError("concentrations and limits must be vectors")
    if not (np.isfinite(detected).all() and np.isfinite(limits).all()):
        raise ValueError("concentrations and detection limits must be finite")
    weights = []
    for given, values in ((detected_weights, detected), (limit_weights, limits)):
        weight = np.ones(len(values)) if given is None else np.asarray(given, dtype=float)
        if weight.shape != values.shape or not (np.isfinite(weight).all() and (weight > 0).all()):
            raise ValueError("each concentration and each limit takes one positive weight")
        weights.append(weight)
    values, index = np.unique(detected, return_inverse=True)
    if not len(values):
        return CensoredDistribution(values, np.empty(0), np.empty(0))
    own = np.bincount(index, weights=weights[0], minlength=len(values))
    order = np.argsort(limits, kind="stable")
    limits_at_or_below = np.r_[0.0, np.cumsum(weights[1][order])][
        np.searchsorted(limits[order], values, side="right")
    ]
    at_risk = np.cumsum(own) + limits_at_or_below
    below = np.cumprod((1.0 - own / at_risk)[::-1])[::-1]
    return CensoredDistribution(values, below, np.r_[below[1:], 1.0])


def censored_normal_score(
    measured, limits, *, measured_weights=None, limit_weights=None
) -> NormalScore:
    """Normal scores of a whole population: its measured values and its results below a limit.

    The shares are the reverse Kaplan-Meier estimate's (:func:`reverse_km_distribution`), so
    the results below detection hold their part of the distribution, and a limit scores as the
    normal quantile of the share of the population below it. A transform of the measured values
    alone would give the smallest of them the lowest scores of all and send every result below
    detection far beneath them. A weight counts its result as that many equal ones.
    """

    import numpy as np

    from mining_pipeline.core.geostatistics import NormalScore

    limits = np.asarray(limits, dtype=float).reshape(-1)
    if not len(limits):
        # With nothing below a limit the estimate is the weighted sample's own distribution.
        # The sample's transform gives it exactly, where the estimate's running product would
        # round it, so a population without a limit scores exactly as its sample does.
        return NormalScore.fit(measured, measured_weights)
    distribution = reverse_km_distribution(
        measured, limits, detected_weights=measured_weights, limit_weights=limit_weights
    )
    values, below, at_or_below = distribution.values, distribution.below, distribution.at_or_below
    # The share below the smallest measured value belongs to results below limits no higher
    # than it, so all of it lies under the highest of those limits and no value was measured
    # between that limit and the smallest one: the limit has exactly that share below it.
    if len(values) and below[0] > 0:
        limit = float(np.max(limits[limits <= values[0]]))
        if limit < values[0]:
            values = np.r_[limit, values]
            at_or_below = np.r_[below[0], at_or_below]
            below = np.r_[below[0], below]
    return NormalScore.from_distribution(values, below, at_or_below)


def reverse_km_quantiles(detected, detection_limits, probabilities):
    """Estimate left-censored quantiles; unidentified lower-tail quantiles remain NaN.

    The quantiles of :func:`reverse_km_distribution`: the smallest detected value with at least
    the asked share at or below it. A share that lies wholly below the smallest detected value
    has no value, because only limits say anything of it.
    """
    import numpy as np

    detected, limits, probabilities = (
        np.asarray(v, dtype=float) for v in (detected, detection_limits, probabilities)
    )
    if any(v.ndim != 1 for v in (detected, limits, probabilities)):
        raise ValueError("concentrations, limits and probabilities must be vectors")
    if not all(np.isfinite(v).all() and (v > 0).all() for v in (detected, limits)):
        raise ValueError("concentrations and detection limits must be positive and finite")
    if not np.isfinite(probabilities).all() or ((probabilities <= 0) | (probabilities > 1)).any():
        raise ValueError("quantile probabilities must be in (0, 1]")
    distribution = reverse_km_distribution(detected, limits)
    result = np.full(probabilities.shape, np.nan)
    values = distribution.values
    if not len(values):
        return result
    for i, probability in enumerate(probabilities):
        if probability > distribution.below[0] + 1e-12:
            result[i] = values[
                min(
                    np.searchsorted(distribution.at_or_below + 1e-12, probability),
                    len(values) - 1,
                )
            ]
    return result


def element_thresholds(
    tidy, *, elements: tuple[str, ...] | None = None, rule: FenceRule = FenceRule()
):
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
                detected, detection_limits=limits if known_limits else (), rule=rule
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


def screen(
    values,
    fence,
    *,
    censored=None,
    limits=None,
    over_range=None,
    below_limit_judged: bool = True,
):
    """Each result against ``fence`` (one level, or one per result) as a nullable boolean: true
    above it, false not above it, and missing where the result cannot settle which side of the
    fence it lies on. Every verdict against a fence is given here.

    A measured result is above the fence or not. An over-range result (``over_range``) is known
    only to exceed its ceiling, its value: it is above where its ceiling is, and unknown
    otherwise, since its true value may lie on either side. A result below detection
    (``censored``) is known not to be above where its detection limit (``limits``) is at or
    below the fence, and unknown where the limit lies above the fence or was not recorded;
    ``below_limit_judged=False`` leaves every result below detection unknown. A result without
    a value, or without a fence, is unknown.
    """

    import numpy as np
    import pandas as pd

    index = values.index if isinstance(values, pd.Series) else None
    value = np.asarray(values, dtype=float)
    shape = value.shape
    level = np.broadcast_to(np.asarray(np.nan if fence is None else fence, dtype=float), shape)
    below = np.zeros(shape, bool) if censored is None else np.asarray(censored, dtype=bool)
    over = np.zeros(shape, bool) if over_range is None else np.asarray(over_range, dtype=bool)
    limit = np.full(shape, np.nan) if limits is None else np.asarray(limits, dtype=float)
    fenced = ~np.isnan(level)
    with np.errstate(invalid="ignore"):
        above = value > level
        cleared = limit <= level
    verdict = pd.array(np.full(shape, None), dtype="boolean")
    measured = fenced & ~below & ~over & ~np.isnan(value)
    verdict[measured] = above[measured]
    verdict[fenced & over & above] = True
    if below_limit_judged:
        verdict[fenced & below & cleared] = False
    return pd.Series(verdict, index=index)


def written_verdicts(series):
    """Verdicts against a fence as a run wrote them (``True``, ``False`` or empty, in any case)
    read back as true, false and missing, a nullable boolean. A missing verdict is a result its
    fence could not judge, which is not a result at or below its fence, so it stays missing."""

    import pandas as pd

    text = pd.Series(series).astype("string").str.strip().str.casefold()
    out = pd.Series(pd.NA, index=text.index, dtype="boolean")
    out[text.eq("true").fillna(False).to_numpy(bool)] = True
    out[text.eq("false").fillna(False).to_numpy(bool)] = False
    return out
