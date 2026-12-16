"""Fixed-length composites of downhole intervals, and the core that point readings stand for.

An interval table is a set of lengths down a hole, not points, and its samples rarely share one
length. Composites put every hole on the same support - fixed lengths from the collar down -
with a length-weighted value and the share of each composite that was actually analysed, so an
unanalysed stretch is never averaged in as zero. Intervals with invalid depths, no hole identity
or an overlap with another interval of the same hole are withheld rather than guessed at.

Readings taken at points down the core (field pXRF) have no interval of their own; each is given
the stretch of core it stands for by :func:`point_supports` before it is composited. An interval
or reading recorded below the bottom of its hole is named by :func:`beyond_recorded_depth` so
that it can be set aside rather than composited. The stretches that reach a level make a hole's
intersections (:func:`intersections`), which the back-test and the deposit maps' drilled test
both count.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np

__all__ = [
    "INVALID",
    "OVERLAPPING",
    "OVERLAP_TOLERANCE_M",
    "UNIDENTIFIED",
    "beyond_recorded_depth",
    "composites",
    "hole_bins",
    "intersections",
    "merged_spans",
    "point_supports",
    "whole_share",
    "withheld_intervals",
]

#: What each reason of :func:`withheld_intervals` begins with, by which the reasons are counted.
UNIDENTIFIED = "missing hole identity"
INVALID = "invalid depth interval"
OVERLAPPING = "overlapping interval"

#: Judgement: how far one interval may start above the end of the one before it, in metres,
#: and still only touch it. The core a point reading stands for is computed
#: (:func:`point_supports`), and where readings share a depth the end of one stretch and the
#: start of the next are two sums that can differ in their last place, about 1e-13 m at a depth
#: of hundreds of metres. Compared exactly, that read as an overlap and withheld both readings.
#: A thousandth of a millimetre is far above that rounding and far below any difference a
#: recorded depth can express, so a real overlap in a register is still found.
OVERLAP_TOLERANCE_M = 1e-6


def whole_share(share: float) -> float:
    """A share of a composite's length, at most the whole of it.

    Overlapping intervals are withheld (:func:`withheld_intervals`), so the stretches a composite
    adds up cannot cover more than its length; their sum can still exceed it in the last places
    (Nergui Undur's 2026 core pXRF gave 1.000000000000007), and only that rounding is removed.
    """

    return min(float(share), 1.0)


def beyond_recorded_depth(
    intervals,
    depths,
    *,
    hole_column: str = "hole_id",
    from_column: str = "from_m",
    to_column: str = "to_m",
    point_column: str | None = None,
):
    """Why each row lies below the bottom of its hole, or an empty string where it does not.

    ``depths`` maps a hole to its recorded depth. An interval that starts or ends below it
    cannot be where its record says (a transcription error in either), so it must not be
    composited. A row with a value in ``point_column`` is a point reading and is judged by that
    depth alone: the stretch of core it is later given reaches halfway to its neighbours and is
    not part of the record. Holes without a recorded depth, and depths that are not numbers,
    are not judged here.
    """

    import pandas as pd

    frame = pd.DataFrame(intervals)
    if frame.empty:
        return pd.Series("", index=frame.index, dtype=object)

    def numbers(column):
        if column is None or column not in frame:
            return pd.Series(np.nan, index=frame.index)
        return pd.to_numeric(frame[column], errors="coerce")

    bottom = frame[hole_column].map(lambda hole: depths.get(hole, np.nan)).astype(float)
    start, end, point = numbers(from_column), numbers(to_column), numbers(point_column)
    reasons = pd.Series("", index=frame.index, dtype=object)
    for index in frame.index:
        limit = bottom[index]
        if not math.isfinite(limit):
            continue
        if math.isfinite(point[index]):
            if point[index] > limit:
                reasons[index] = (
                    f"read at {point[index]:g} m, below the hole's recorded depth of {limit:g} m"
                )
            continue
        where = "starts" if start[index] > limit else "ends" if end[index] > limit else ""
        if where:
            reasons[index] = (
                f"{start[index]:g}-{end[index]:g} m {where} below the hole's recorded depth "
                f"of {limit:g} m"
            )
    return reasons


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


def merged_spans(spans) -> list[tuple[float, float]]:
    """``spans`` ``(from_m, to_m)`` joined where they overlap or touch, deepest last: a stretch
    two analysis sources share counts once, and touching stretches make one run. Two stretches
    touch where one starts within :data:`OVERLAP_TOLERANCE_M` of the other's end, since the core
    point readings stand for (:func:`point_supports`) meets its neighbour's only to rounding."""

    runs: list[list[float]] = []
    for start, stop in sorted((float(a), float(b)) for a, b in spans if b > a):
        if runs and start <= runs[-1][1] + OVERLAP_TOLERANCE_M:
            runs[-1][1] = max(runs[-1][1], stop)
        else:
            runs.append([start, stop])
    return [(start, stop) for start, stop in runs]


#: The code :func:`coded_spans` gives a stretch logged with more than one code.
CONFLICT = "\x00conflict"


def coded_spans(intervals) -> list[tuple[float, float, str]]:
    """``intervals`` ``(from_m, to_m, code)`` as disjoint stretches, each with its one code:
    a stretch two intervals of one code cover counts once (their union, never their sum), and
    a stretch intervals of different codes cover is :data:`CONFLICT`, given to neither, since
    which code holds there is not known. Stretches no interval covers are left out. The result
    is the same whatever the order of ``intervals``."""

    rows = [(float(a), float(b), str(code)) for a, b, code in intervals if b > a]
    edges = sorted({edge for start, stop, _ in rows for edge in (start, stop)})
    found: list[tuple[float, float, str]] = []
    for start, stop in zip(edges, edges[1:], strict=False):
        codes = {code for a, b, code in rows if a <= start and stop <= b}
        if not codes:
            continue
        code = codes.pop() if len(codes) == 1 else CONFLICT
        if found and found[-1][2] == code and abs(found[-1][1] - start) <= OVERLAP_TOLERANCE_M:
            found[-1] = (found[-1][0], stop, code)
        else:
            found.append((start, stop, code))
    return found


def hole_bins(length_m: float, step_m: float):
    """The edges of ``step_m`` bins from the collar down a hole drilled ``length_m``: every bin
    starts a whole number of steps down and the last ends where the hole does.

    A bin's nominal span is ``step_m`` from its start; its measured span stops at the end of the
    hole, so the last bin's centre, where a forecast is read, lies within the drilled length.
    A last bin shorter than :data:`OVERLAP_TOLERANCE_M` is the rounding of a length that is a
    whole number of steps, not ground, and is not kept."""

    import numpy as np

    if not (np.isfinite(length_m) and length_m > 0 and np.isfinite(step_m) and step_m > 0):
        raise ValueError("a hole's bins need a positive drilled length and bin length")
    starts = np.arange(0.0, float(length_m), float(step_m))
    if len(starts) > 1 and float(length_m) - starts[-1] <= OVERLAP_TOLERANCE_M:
        starts = starts[:-1]
    return np.append(starts, float(length_m))


def intersections(spans, minimum_m: float = 0.0) -> list[tuple[float, float]]:
    """The runs of ``spans`` (:func:`merged_spans`) at least ``minimum_m`` long: a hole's
    intersections where ``spans`` are the stretches that reach a level.

    Rounding of the depths must not drop a run at exactly the minimum, so a run counts where it
    falls short of it by no more than :data:`OVERLAP_TOLERANCE_M`."""

    return [
        (start, stop)
        for start, stop in merged_spans(spans)
        if stop - start >= minimum_m - OVERLAP_TOLERANCE_M
    ]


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
    are withheld (:func:`withheld_intervals` says which, and why).
    """

    import pandas as pd

    if not length_m > 0 or not 0 < minimum_coverage <= 1:
        raise ValueError("composite length must be positive and coverage in (0, 1]")
    frame = pd.DataFrame(intervals).reset_index(drop=True)
    start, end, reasons = _checked_intervals(frame, hole_column, from_column, to_column)
    frame = frame.assign(_from_depth=start, _to_depth=end)[reasons == ""]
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
                coverage = whole_share(covered / length_m)
                row[column] = (
                    float((v[ok] * overlap[ok]).sum() / covered)
                    if coverage >= minimum_coverage
                    else float("nan")
                )
                row[f"{column}_coverage"] = coverage
            rows.append(row)
    return pd.DataFrame(rows)


def withheld_intervals(
    intervals,
    *,
    hole_column: str = "hole_id",
    from_column: str = "from_m",
    to_column: str = "to_m",
):
    """Why each interval is withheld from the composites, or an empty string where it enters.

    The reasons, on the index of ``intervals``, are those :func:`composites` withholds by: no
    hole identity (:data:`UNIDENTIFIED`), depths that are not an interval down the hole
    (:data:`INVALID`, with the depths) and an overlap with another interval of the same hole
    (:data:`OVERLAPPING`, with the interval overlapped). Two intervals overlap where one starts
    more than :data:`OVERLAP_TOLERANCE_M` above the end of an earlier one; both are withheld,
    since neither can be said to be the right one.
    """

    import pandas as pd

    frame = pd.DataFrame(intervals)
    _, _, reasons = _checked_intervals(frame, hole_column, from_column, to_column)
    return pd.Series(reasons, index=frame.index, dtype=object)


def _checked_intervals(frame, hole_column, from_column, to_column):
    """Each row's numeric start and end depth and why it is withheld ("" where it is not), by
    position."""

    import pandas as pd

    reasons = np.full(len(frame), "", dtype=object)
    if frame.empty:
        return np.zeros(0), np.zeros(0), reasons
    start = pd.to_numeric(frame[from_column], errors="coerce").to_numpy(float)
    end = pd.to_numeric(frame[to_column], errors="coerce").to_numpy(float)
    valid = np.isfinite(start) & np.isfinite(end) & (start >= 0) & (end > start)
    for row in np.flatnonzero(~valid):
        reasons[row] = f"{INVALID}: {start[row]:g} to {end[row]:g} m"
    holes = frame[hole_column]
    identified = (holes.notna() & holes.astype(str).str.strip().ne("")).to_numpy()
    reasons[~identified] = UNIDENTIFIED
    usable = np.flatnonzero(valid & identified)
    for _, of_hole in pd.Series(usable).groupby(holes.to_numpy()[usable], sort=False):
        furthest, previous = -math.inf, -1
        members = of_hole.to_numpy()
        for row in members[np.argsort(start[members], kind="stable")]:
            if start[row] < furthest - OVERLAP_TOLERANCE_M:
                for one, other in ((row, previous), (previous, row)):
                    if not reasons[one]:
                        reasons[one] = f"{OVERLAPPING}: overlaps {start[other]:g}-{end[other]:g} m"
            if end[row] > furthest:
                furthest, previous = end[row], row
    return start, end, reasons
