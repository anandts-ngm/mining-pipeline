"""Fixed-length composites of downhole intervals, and the core that point readings stand for.

An interval table is a set of lengths down a hole, not points, and its samples rarely share one
length. Composites put every hole on the same support - fixed lengths from the collar down -
with a length-weighted value and the share of each composite that was actually analysed, so an
unanalysed stretch is never averaged in as zero. Intervals with invalid depths, no hole identity
or an overlap with another interval of the same hole are withheld rather than guessed at.

Readings taken at points down the core (field pXRF) have no interval of their own; each is given
the stretch of core it stands for by :func:`point_supports` before it is composited.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np

__all__ = ["composites", "point_supports"]


def point_supports(depths, *, maximum_spacing_m: float) -> tuple[np.ndarray, np.ndarray]:
    """The stretch of core each point reading stands for: ``(from_m, to_m)`` in input order.

    A reading stands for the core nearer to it than to any other reading, so it reaches halfway
    to each neighbour, and readings taken at different spacings, or a dense re-read over sparse
    readings, tile the core without overlapping. Where readings share a depth they share its
    stretch in equal parts. A gap wider than ``maximum_spacing_m`` is core nobody read: on that
    side a reading reaches only as far as on its other side, and a reading with no neighbour
    within the spacing stands for ``maximum_spacing_m`` of core centred on it.
    """

    if not maximum_spacing_m > 0:
        raise ValueError("the largest reading spacing must be positive")
    depth = np.asarray(depths, dtype=float)
    if depth.ndim != 1 or not np.isfinite(depth).all() or (depth < 0).any():
        raise ValueError("reading depths must be finite and not negative")
    if not len(depth):
        return np.zeros(0), np.zeros(0)
    distinct, slot = np.unique(depth, return_inverse=True)
    gap = np.diff(distinct)
    # A tolerance keeps a spacing written as 1.0 m from reading as a gap after rounding.
    read = gap <= maximum_spacing_m * (1 + 1e-9)
    below = np.full(len(distinct), np.nan)
    above = np.full(len(distinct), np.nan)
    below[1:] = np.where(read, gap / 2, np.nan)
    above[:-1] = np.where(read, gap / 2, np.nan)
    below, above = np.where(np.isnan(below), above, below), np.where(np.isnan(above), below, above)
    below = np.where(np.isnan(below), maximum_spacing_m / 2, below)
    above = np.where(np.isnan(above), maximum_spacing_m / 2, above)
    start = np.maximum(distinct - below, 0.0)
    end = distinct + above
    sharing = np.bincount(slot, minlength=len(distinct))
    order = np.argsort(slot, kind="stable")
    rank = np.empty(len(depth), dtype=int)
    rank[order] = np.arange(len(depth)) - np.repeat(np.cumsum(sharing) - sharing, sharing)
    share = (end - start)[slot] / sharing[slot]
    first = start[slot] + rank * share
    return first, first + share


def _number(value: Any) -> float:
    """A register cell as a float, or NaN. OCR of a 1983 passport does not always give one."""

    try:
        return float(value)
    except TypeError, ValueError:
        return float("nan")


def composites(
    intervals,
    *,
    columns: Sequence[str],
    length_m: float,
    hole_column: str = "hole_id",
    from_column: str = "from_m",
    to_column: str = "to_m",
    minimum_coverage: float = 0.5,
):
    """Fixed-length, length-weighted composites from the collar down, one value per column.

    A composite's value is the length-weighted mean of the analysed material inside it, and its
    ``<column>_coverage`` is the analysed share of its length. Below ``minimum_coverage`` the
    value is left missing: an unanalysed stretch is not averaged in as zero, and a few
    centimetres of sample do not speak for a whole composite. Invalid or overlapping intervals
    are withheld.
    """

    import pandas as pd

    if not length_m > 0 or not 0 < minimum_coverage <= 1:
        raise ValueError("composite length must be positive and coverage in (0, 1]")
    frame = _checked_intervals(intervals, hole_column, from_column, to_column)
    frame = frame[frame.interval_status.eq("valid")]
    rows = []
    for hole, block in frame.groupby(hole_column, sort=True):
        start_depth = block["_from_depth"].to_numpy(float)
        end_depth = block["_to_depth"].to_numpy(float)
        values = {c: pd.to_numeric(block[c], errors="coerce").to_numpy(float) for c in columns}
        for start in np.arange(0.0, float(end_depth.max()), length_m):
            end = start + length_m
            overlap = np.clip(np.minimum(end_depth, end) - np.maximum(start_depth, start), 0, None)
            if not overlap.any():
                continue
            row: dict[str, Any] = {hole_column: hole, "from_m": start, "to_m": end}
            for column, v in values.items():
                ok = np.isfinite(v) & (overlap > 0)
                covered = float(overlap[ok].sum())
                coverage = covered / length_m
                row[column] = (
                    float((v[ok] * overlap[ok]).sum() / covered)
                    if coverage >= minimum_coverage
                    else float("nan")
                )
                row[f"{column}_coverage"] = coverage
            rows.append(row)
    return pd.DataFrame(rows)


def _checked_intervals(intervals, hole_column, from_column, to_column):
    import pandas as pd

    frame = pd.DataFrame(intervals).copy().reset_index(drop=True)
    depths = frame[[from_column, to_column]].apply(pd.to_numeric, errors="coerce")
    valid = (
        np.isfinite(depths).all(axis=1)
        & depths[from_column].ge(0)
        & depths[to_column].gt(depths[from_column])
    )
    frame["interval_status"] = np.where(valid, "valid", "invalid depth interval")
    identified = frame[hole_column].notna() & frame[hole_column].astype(str).str.strip().ne("")
    frame.loc[~identified, "interval_status"] = "missing hole identity"
    frame["_from_depth"] = depths[from_column]
    frame["_to_depth"] = depths[to_column]
    for _, block in frame[valid & identified].groupby(hole_column, sort=False):
        furthest = -math.inf
        previous = None
        for index in block.sort_values("_from_depth", kind="stable").index:
            start = _number(frame.at[index, "_from_depth"])
            end = _number(frame.at[index, "_to_depth"])
            if start < furthest:
                frame.at[index, "interval_status"] = "overlapping interval"
                frame.at[previous, "interval_status"] = "overlapping interval"
            if end > furthest:
                furthest, previous = end, index
    return frame
