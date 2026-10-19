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
- **One trade-off.** Cooled separately, the two fits stop at trade-offs up to a cooling step
  apart, and their difference then mixes a change of smoothness into what the index attributes
  to the data. The zero- or low-reference fit is cooled to the target misfit, and both fits
  then converge from its model at the trade-off it reached
  (``regularization.ObjectiveSettled``). They may stop at their iteration budget while the
  objective still creeps; the scaling below absorbs a reference not yet fully reached at depth.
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
    "depth_envelope",
    "reference_pair_index",
]

#: Oldenburg & Li's test that the reference model still governs the bottom of the mesh.
BOTTOM_RATIO_MINIMUM = 0.2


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
    capped = frame["value"].where(started, -np.inf).groupby(frame["column"]).cummax()
    frame["enveloped"] = np.where(started, capped, frame["value"])
    out = index.copy()
    per_cell = frame.groupby("cell")["enveloped"].max()
    out[per_cell.index.to_numpy()] = per_cell.to_numpy()
    return out
