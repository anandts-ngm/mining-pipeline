"""Oldenburg & Li (1999) reference-model depth of investigation, for magnetic and DC/IP models.

Two inversions of the same data that differ only in a constant reference model agree where the
data decide the model and fall back to their references where they do not. The index is their
difference over the reference difference, ``|m_a - m_b| / |r_a - r_b|``: 0 constrained, 1 not.

The index means that only if the pair is built as Oldenburg & Li build it, and the pipeline's
production fits are not built that way:

- **No sensitivity weighting.** The production fits weight each cell's regularisation by its
  sensitivity so that sources can sit at depth. That scales the reference model's pull by the
  data's own, so where the data are blind the reference is as weak as the data and the pair
  never falls back to it. On a synthetic drone survey the weighted pair called 9 % of the top
  50 m constrained and 55 % at 200-250 m.
- **Both fits converged at the target misfit.** Oldenburg & Li compare two fits that each
  reproduce the data to the target misfit. A fit cooled to the target stops as soon as its
  misfit first drops below it, before its model has settled, and the trade-off it stops at is
  too small: converged there, a fit overfits (the ZN-L5 DC pair ended at normalised misfits
  0.42 and 0.33), and the two fits of a pair overfit by different amounts, so their difference
  is largest where the data are most sensitive and the shallow ground reads as unconstrained.
  Each fit therefore converges at a fixed trade-off (``inversion_directives.ObjectiveSettled``, which
  waits for the data misfit as well as the objective to settle) that is moved until the
  converged fit sits at the target misfit (:func:`trade_off_at_target`), separately for each
  fit, since the reference changes the misfit a trade-off converges to. A fit stopped by its
  iteration budget has not settled and cannot end that search. A fit that never reaches the
  target, or a pair whose two fits end more than ``PAIR_NRMS_TOLERANCE`` apart in normalised
  misfit (:func:`pair_misfit`), makes no index.
- **Scaled to the bottom of the mesh** (Oldenburg & Li's equations 6 and 7). The ratio at the
  bottom of the mesh under the survey, ``R_b``, is where the reference must have taken over.
  Below 0.2 the reference did not hold there and the pair says nothing; otherwise the index is
  divided by it so that it reaches 1 at depth.
- **A depth, not a cell property.** With a smooth regulariser the pair's difference oscillates
  with depth (it is one minus the resolution of a uniform shift, which has side lobes), so the
  two fits cross again below the ground they disagree about and leave thin bands that look
  constrained. Below the shallowest constrained cell of each column no cell is taken to be
  better constrained than the ground above it (:func:`depth_envelope`).
"""

from __future__ import annotations

import math

import numpy as np

__all__ = [
    "BOTTOM_RATIO_MINIMUM",
    "PAIR_NRMS_TOLERANCE",
    "TARGET_NRMS_TOLERANCE",
    "TRADE_OFF_FITS",
    "depth_envelope",
    "pair_misfit",
    "reference_pair_index",
    "trade_off_at_target",
]

#: Oldenburg & Li's test that the reference model still governs the bottom of the mesh.
BOTTOM_RATIO_MINIMUM = 0.2
#: How close to 1 the converged smooth fit's normalised misfit must come for its trade-off to
#: be the pair's.
TARGET_NRMS_TOLERANCE = 0.05
#: Largest difference in normalised misfit between the two fits of a usable pair.
PAIR_NRMS_TOLERANCE = 0.1
#: Converged fits the trade-off search may spend before it gives up.
TRADE_OFF_FITS = 8


def trade_off_at_target(
    converge,
    beta: float,
    initial,
    *,
    target_phi: float,
    tolerance: float = TARGET_NRMS_TOLERANCE,
    max_fits: int = TRADE_OFF_FITS,
):
    """The trade-off at which the converged smooth fit sits at the target misfit.

    ``beta`` and ``initial`` come from a fit cooled to the target misfit. That fit stops as
    soon as its misfit first drops below the target, before its model has converged, so the
    same trade-off converged gives a misfit well under the target: on ZN-L5 the cooled DC fit
    stopped at NRMS 0.87 and converged at its trade-off at 0.42. ``converge(beta, initial)``
    converges one fit at a fixed trade-off from the model ``initial`` and returns
    ``(fit, phi_d, model, settled)``; a fit that stopped at its iteration budget is not
    settled, and its misfit guides the search but cannot end it.

    The search moves the trade-off in log space along the slope of log misfit against log
    trade-off between its last two fits until it has fits on both sides of the target, then
    interpolates between the closest of them, and stops when the normalised misfit is within
    ``tolerance`` of 1. Returns ``(beta, fit, record)``; the record says whether the target was
    reached and lists every fit, and without the target it names the closest fit.
    """

    history: list[dict] = []
    below = above = None  # (log beta, log nrms) of the closest fits each side of the target
    previous = None
    log_beta = math.log(beta)
    best = None
    for _ in range(max_fits):
        fit, phi, model, settled = converge(math.exp(log_beta), initial)
        nrms = math.sqrt(max(float(phi), 0.0) / float(target_phi))
        history.append(
            {"beta": math.exp(log_beta), "normalised_rms": nrms, "settled": bool(settled)}
        )
        if not math.isfinite(nrms) or nrms <= 0.0:
            break
        if best is None or abs(math.log(nrms)) < abs(math.log(best[2])):
            best = (math.exp(log_beta), fit, nrms)
        if settled and abs(nrms - 1.0) <= tolerance:
            return math.exp(log_beta), fit, {"reached": True, "fits": history}
        initial = model
        point = (log_beta, math.log(nrms))
        if point[1] < 0 and (below is None or point[0] > below[0]):
            below = point
        if point[1] > 0 and (above is None or point[0] < above[0]):
            above = point
        if below is not None and above is not None:
            # Interpolation on a curved misfit can creep along one end of the bracket, so the
            # next fit stays at least a tenth of the bracket away from either end.
            fraction = min(max(-below[1] / (above[1] - below[1]), 0.1), 0.9)
            log_beta = below[0] + fraction * (above[0] - below[0])
        else:
            slope = 0.5
            if previous is not None and previous[0] != point[0]:
                slope = (point[1] - previous[1]) / (point[0] - previous[0])
            # Overfitting fits sit on a nearly flat stretch of the misfit (on the Zuun DC lines
            # it rose by under 0.15 in log misfit per unit of log trade-off), so a shallow
            # slope is followed with a long step, and a slope that two noisy fits make
            # implausible is clipped. No step leaves the last trade-off by more than a factor
            # of 100.
            slope = min(max(slope, 0.05), 2.0)
            log_beta = point[0] + min(max(-point[1] / slope, -math.log(100.0)), math.log(100.0))
        previous = point
    if best is None:
        return beta, None, {"reached": False, "fits": history}
    return best[0], best[1], {"reached": False, "fits": history}


def pair_misfit(first_nrms: float, second_nrms: float) -> dict:
    """Both fits' final normalised misfits and whether they are close enough to compare.

    Oldenburg & Li compare two fits that sit at the same misfit. Where the two differ by more
    than ``PAIR_NRMS_TOLERANCE``, part of their model difference is fit, not reference, and
    lands where the data are most sensitive.
    """

    difference = abs(float(first_nrms) - float(second_nrms))
    return {
        "first_normalised_rms": float(first_nrms),
        "second_normalised_rms": float(second_nrms),
        "difference": difference,
        "tolerance": PAIR_NRMS_TOLERANCE,
        "comparable": bool(math.isfinite(difference) and difference <= PAIR_NRMS_TOLERANCE),
    }


def reference_pair_index(
    model_a,
    model_b,
    reference_a: float,
    reference_b: float,
    *,
    centres,
    widths,
    depths,
    survey_columns,
    threshold: float,
) -> tuple[np.ndarray, dict]:
    """The scaled, depth-enveloped reference-pair index and the record of how it was formed.

    ``centres`` and ``widths`` are the active cells' centres and sizes, the last axis vertical;
    ``depths`` their depth below the surface; ``survey_columns`` the cells beneath the survey,
    which locate the bottom of the mesh the scale is read at. NaN when the reference did not
    hold at the bottom of the mesh.
    """

    difference = abs(float(reference_b) - float(reference_a))
    if not math.isfinite(difference) or difference <= 0.0:
        raise ValueError("the reference-model DOI needs two distinct reference models")
    raw = np.abs(np.asarray(model_b, float) - np.asarray(model_a, float)) / difference
    centres, widths = np.asarray(centres, float), np.asarray(widths, float)
    survey_columns = np.asarray(survey_columns, bool)
    lower = centres[:, -1] - widths[:, -1] / 2.0
    record: dict = {"bottom_cells": 0, "bottom_ratio": None}
    if not survey_columns.any():
        return np.full_like(raw, np.nan), {
            **record,
            "usable": False,
            "reason": "no cell lies under the survey",
        }
    # The lowest face under the survey, to within a sliver of the smallest cell there.
    floor = float(lower[survey_columns].min())
    bottom = survey_columns & (lower <= floor + 1e-6 * float(widths[survey_columns, -1].min()))
    ratio = float(np.median(raw[bottom & np.isfinite(raw)])) if bottom.any() else float("nan")
    record.update(bottom_cells=int(bottom.sum()), bottom_ratio=ratio)
    if not math.isfinite(ratio) or ratio <= BOTTOM_RATIO_MINIMUM:
        return np.full_like(raw, np.nan), {
            **record,
            "usable": False,
            "reason": (
                f"the two reference models differ by only {ratio:.2f} of their reference "
                f"difference at the bottom of the mesh (at most {BOTTOM_RATIO_MINIMUM} means "
                "the reference no longer governs the deep model)"
            ),
        }
    scaled = np.clip(raw / ratio, 0.0, 1.0)
    index = depth_envelope(scaled, centres, widths, depths, threshold)
    finite = np.isfinite(scaled)
    return index, {
        **record,
        "usable": True,
        "scaling": "divided by the median ratio at the bottom of the mesh (Oldenburg & Li 1999, eq. 7)",
        "envelope_raised_fraction": float(
            np.mean((index[finite] > threshold) & (scaled[finite] <= threshold))
        )
        if finite.any()
        else 0.0,
    }


def depth_envelope(index, centres, widths, depths, threshold: float) -> np.ndarray:
    """``index`` with no cell more constrained than the ground above it, from the first
    constrained cell of each column down.

    Columns are the finest horizontal cell size; a coarse cell takes the largest value of the
    columns it spans. Cells above a column's first constrained cell keep their own value, so an
    unresolved layer at the surface does not condemn the column beneath it.

    A coarse cell raised by one of its columns sits above the fine cells of all of them, so on
    an adaptive mesh the envelope is passed down again until no cell changes: one pass would
    leave a fine cell beneath a wide one more constrained than the wide cell above it. Each
    column starts where its own index first reaches the cut, whatever later passes raise.
    """

    import pandas as pd

    index = np.asarray(index, float)
    centres, widths = np.asarray(centres, float), np.asarray(widths, float)
    depths = np.asarray(depths, float)
    valid = np.flatnonzero(np.isfinite(index) & np.isfinite(depths))
    if not valid.size:
        return index.copy()
    horizontal = centres.shape[1] - 1
    lower = centres[valid, :horizontal] - widths[valid, :horizontal] / 2.0
    step = widths[valid, :horizontal].min(axis=0)
    first = np.floor((lower - lower.min(axis=0)) / step + 1e-6).astype(np.int64)
    span = np.maximum(np.rint(widths[valid, :horizontal] / step).astype(np.int64), 1)
    extent = (first + span).max(axis=0)
    # One row per (cell, finest column it covers); the last horizontal axis varies fastest.
    counts = np.prod(span, axis=1)
    cell = np.repeat(valid, counts)
    remainder = np.arange(int(counts.sum())) - np.repeat(np.cumsum(counts) - counts, counts)
    first, span = np.repeat(first, counts, axis=0), np.repeat(span, counts, axis=0)
    columns = np.zeros(cell.size, dtype=np.int64)
    place = np.ones(cell.size, dtype=np.int64)
    for axis in reversed(range(horizontal)):
        position = first[:, axis] + remainder % span[:, axis]
        remainder = remainder // span[:, axis]
        columns += position * place
        place = place * int(extent[axis])
    frame = pd.DataFrame(
        {"column": columns, "depth": depths[cell], "value": index[cell], "cell": cell}
    )
    frame = frame.sort_values(["column", "depth"], kind="stable")
    started = (frame["value"] <= threshold).groupby(frame["column"]).cummax()
    out = index.copy()
    while True:
        capped = frame["value"].where(started, -np.inf).groupby(frame["column"]).cummax()
        frame["enveloped"] = np.where(started, capped, frame["value"])
        per_cell = frame.groupby("cell")["enveloped"].max()
        cells, values = per_cell.index.to_numpy(), per_cell.to_numpy()
        # Values only rise, each to a value already present, so the passes end.
        if np.array_equal(values, out[cells]) or not (counts > 1).any():
            out[cells] = values
            return out
        out[cells] = values
        frame["value"] = out[frame["cell"].to_numpy()]
