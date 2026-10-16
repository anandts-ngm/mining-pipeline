"""Fixed-length composites of downhole intervals.

An interval table is a set of lengths down a hole, not points, and its samples rarely share one
length. Composites put every hole on the same support - fixed lengths from the collar down -
with a length-weighted value and the share of each composite that was actually analysed, so an
unanalysed stretch is never averaged in as zero. Intervals with invalid depths, no hole identity
or an overlap with another interval of the same hole are withheld rather than guessed at.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np

__all__ = ["composites"]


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
