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

from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    pass

__all__ = [
    "PHYSICAL_CEILING_PPM",
    "CensorConvention",
    "background_fence",
    "deposit_index",
    "element_thresholds",
    "flag_anomalies",
    "log_spearman_matrix",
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


def background_fence(
    values, *, ceiling_ppm: float = PHYSICAL_CEILING_PPM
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
    logged = np.log10(finite)
    q1, q3 = np.percentile(logged, [25, 75])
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
        if subset.empty:
            fence, reason = None, "element not measured"
        else:
            fence, reason = background_fence(detected)
        rows.append(
            {
                "element": element,
                "readings": int(len(subset)),
                "detections": int(len(detected)),
                "usable": fence is not None,
                "fence_ppm": fence,
                "reason": reason,
                "p90_ppm": float(np.percentile(detected, 90)) if len(detected) else None,
                "p95_ppm": float(np.percentile(detected, 95)) if len(detected) else None,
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


def log_spearman_matrix(wide, *, suffix: str = "_ppm"):
    """Rank correlation between element columns, on detected values only.

    Spearman because it is invariant to the log transform and robust to the odd over-limit
    value; detected-only because censored readings substituted at any convention manufacture
    correlation between elements that merely share a detection limit.
    """

    import pandas as pd

    columns = [c for c in wide.columns if str(c).endswith(suffix)]
    values = wide[columns].apply(pd.to_numeric, errors="coerce")
    values = values.where(values > 0)
    matrix = values.corr(method="spearman")
    matrix.index = [str(c).removesuffix(suffix) for c in matrix.index]
    matrix.columns = [str(c).removesuffix(suffix) for c in matrix.columns]
    return matrix
