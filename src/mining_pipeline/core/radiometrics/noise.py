"""Scatter between consecutive line readings beyond counting statistics, and the shared floor left.

The onboard analysis reports a counting sigma whose square is fitted as ``a`` times the Poisson
variance carried through the operator plus a constant ``b`` (``OperatorFit.variance_floor``).
Whether ``b`` is one error every reading shares or noise that changes from reading to reading
the fit cannot say. Consecutive readings of a line can: their centres are one analysis apart
(3 s, about 12 m at survey speed) and they see nearly the same ground through a footprint tens
of metres across. An error every reading shares cancels in their difference; noise that changes
from reading to reading does not. Half the mean squared difference of consecutive readings,
less their mean random counting variance (``a`` times Poisson), is therefore the variance that
changes from reading to reading beyond counting: the excess. It also holds any real change of
the ground over 12 m, so it is an upper bound, and it is never taken below zero.

What of ``b`` the excess does not explain, ``max(b - excess, 0)``, is the floor the data still
allow to be shared. Each reading's random error is its random counting variance plus the
excess; the shared floor is carried apart, as one error common to every reading.

On the 2026 Artsat survey the excess was 1,292-1,371 (Bq/kg)² for K-40 against b = 684, 44-47
for U-238 against 53, 20-23 for Th-232 against 33, and 9-25 cps² for the total count, which has
no b (RAD-B02 and RAD-B03), so most of ``b`` changes from reading to reading.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

#: Consecutive readings of a line are a pair when their centres are at most this far apart in
#: time (the analyses are 3 s apart), and a block's own excess needs this many pairs; a block
#: with fewer takes the survey's.
PAIR_GAP_MS = 4500.0
PAIR_MIN = 100


@dataclass(frozen=True)
class Excess:
    """Each reading's excess variance, and how it was measured."""

    variance: np.ndarray
    report: dict


def consecutive_excess(
    line_ids,
    times_ms,
    values,
    counting_sigma,
    *,
    blocks=None,
    x=None,
    y=None,
) -> Excess:
    """The variance between consecutive line readings beyond their random counting variance.

    Readings are paired with the next reading of the same line no more than ``PAIR_GAP_MS``
    later. Measured per block (all readings one block when ``blocks`` is None); a block with
    fewer than ``PAIR_MIN`` pairs takes the survey's. With positions the report gives the pairs'
    median distance apart.
    """

    lines = np.asarray(line_ids).astype(str)
    times = np.asarray(times_ms, dtype=float)
    values = np.asarray(values, dtype=float)
    counting = np.asarray(counting_sigma, dtype=float)
    groups = np.full(len(lines), "all") if blocks is None else np.asarray(blocks).astype(str)
    order = np.lexsort((times, lines))
    paired = (lines[order][1:] == lines[order][:-1]) & (np.diff(times[order]) <= PAIR_GAP_MS)
    paired &= np.isfinite(np.diff(values[order]))
    difference = np.diff(values[order])[paired]
    expected = (counting[order][1:] ** 2 + counting[order][:-1] ** 2)[paired]
    pair_group = groups[order][1:][paired]
    spacing = None
    if x is not None and y is not None:
        px, py = np.asarray(x, dtype=float)[order], np.asarray(y, dtype=float)[order]
        spacing = np.hypot(np.diff(px), np.diff(py))[paired]

    def measure(chosen: np.ndarray) -> dict:
        count = int(chosen.sum())
        if not count:
            return {"pairs": 0, "excess_variance": 0.0}
        excess = max(float(np.mean(difference[chosen] ** 2) - np.mean(expected[chosen])) / 2, 0.0)
        counting_variance = float(np.mean(expected[chosen])) / 2
        return {
            "pairs": count,
            "excess_variance": excess,
            "mean_random_counting_variance": counting_variance,
            "excess_over_counting": excess / counting_variance if counting_variance > 0 else None,
            "median_pair_distance_m": float(np.median(spacing[chosen]))
            if spacing is not None and np.isfinite(spacing[chosen]).any()
            else None,
        }

    survey = measure(np.ones(len(difference), dtype=bool))
    report: dict = {
        "pair_gap_ms": PAIR_GAP_MS,
        "survey": survey,
        "blocks": {},
    }
    per_group = {}
    for group in np.unique(groups):
        own = measure(pair_group == group)
        if own["pairs"] >= PAIR_MIN:
            per_group[group] = own["excess_variance"]
            report["blocks"][str(group)] = {**own, "basis": "own pairs"}
        else:
            per_group[group] = survey["excess_variance"]
            report["blocks"][str(group)] = {
                "pairs": own["pairs"],
                "excess_variance": survey["excess_variance"],
                "basis": "the survey's",
            }
    return Excess(np.array([per_group[group] for group in groups], dtype=float), report)


def shared_floor(floor_sigma, excess_variance) -> np.ndarray:
    """The part of the reported floor the excess does not explain: ``sqrt(max(b - excess, 0))``."""

    return np.sqrt(
        np.maximum(
            np.asarray(floor_sigma, dtype=float) ** 2 - np.asarray(excess_variance, dtype=float),
            0.0,
        )
    )
