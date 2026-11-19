"""How many holes a drill calculation's own plan would have needed to find what the drilling
found, against the holes drilled.

The back-test's orders (``backtest``) rank the holes that were drilled. This asks the other
question: hidden from the drilled holes, the calculation designs its own plan, and its holes, in
the order the plan would drill them, are set against the mineralised intersections the drilling
found. A plan hole finds an intersection where, in one draw of where both lie, its path passes
through a grid cell the intersection passes through or one within ``reach`` cells of it. The
plan's holes deviate and are set out as the designs forecast them (``planning.
deviation_intervals``'s draws), and the drilled intersections lie where their holes' position
draws put them (``positions.position_draws``); each draw pairs one of each, so the holes the plan
needs carry the spread of where its holes would run and where the drilling found what it found.

An intersection is a run of a drilled hole's intervals at the outcome level, at least the
back-test's minimum intersection long (``backtest.mineralised_intersections``), the declared cut
the back-test's own orders count. Found metres are each intersection's length once it is found.
The marks are the first intersection and half, four fifths and all of the mineralised metres; the
holes drilled reach each where its own intersections bring the running sum there, in the order
drilled. A plan that does not reach a mark within its holes needs more than it has: such a draw
counts as needing more holes than any finite count, so a percentile it reaches is reported as
beyond the plan.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

__all__ = [
    "MARKS",
    "PlanResult",
    "drilled_needs",
    "found_by_plan",
    "plan_measures",
    "within_reach",
]

#: The marks the plan is measured to: the first intersection, then shares of the mineralised
#: metres; the back-test's own marks (``backtest.MARKS``) with all of them added, since the plan
#: is asked whether it finds what the drilling found.
MARKS = (("first", 0.0), ("50pct", 0.5), ("80pct", 0.8), ("all", 1.0))
#: The interval quoted over the draws, the back-test's band.
BAND = (5.0, 95.0)


def within_reach(cells: np.ndarray, shape: Sequence[int], reach: int) -> np.ndarray:
    """The flat indices of every cell within ``reach`` cells (in each direction, so a cube of
    ``2 reach + 1`` cells a side) of the cells ``cells`` (-1 outside the grid is ignored), on a
    grid of ``shape`` raveled in C order as ``target_model.grid_cell_index`` ravels it."""

    found = np.unique(np.asarray(cells)[np.asarray(cells) >= 0])
    if reach <= 0 or not found.size:
        return found
    ijk = np.stack(np.unravel_index(found, tuple(shape)), axis=1)
    span = np.arange(-reach, reach + 1)
    offsets = np.stack(np.meshgrid(span, span, span, indexing="ij"), axis=-1).reshape(-1, 3)
    near = (ijk[:, None, :] + offsets[None, :, :]).reshape(-1, 3)
    inside = ((near >= 0) & (near < np.asarray(shape))).all(axis=1)
    return np.unique(np.ravel_multi_index(tuple(near[inside].T), tuple(shape)))


def found_by_plan(
    plan_cells: Sequence[np.ndarray],
    intersection_cells: Sequence[np.ndarray],
    shape: Sequence[int],
    reach: int,
) -> np.ndarray:
    """(draws, plan holes, intersections): whether each plan hole, in each draw, passes through
    a cell within ``reach`` of one the intersection passes through in the same draw.

    ``plan_cells`` holds each plan hole's (draws, samples) cells along its deviated path and
    ``intersection_cells`` each intersection's (draws, samples) cells along its drawn position;
    -1 is outside the grid.
    """

    draws = (
        int(plan_cells[0].shape[0])
        if plan_cells
        else int(intersection_cells[0].shape[0])
        if intersection_cells
        else 0
    )
    found = np.zeros((draws, len(plan_cells), len(intersection_cells)), dtype=bool)
    for d in range(draws):
        reached = [within_reach(cells[d], shape, reach) for cells in intersection_cells]
        for h, cells in enumerate(plan_cells):
            path = np.unique(cells[d][cells[d] >= 0])
            for j, near in enumerate(reached):
                found[d, h, j] = bool(np.isin(path, near, assume_unique=True).any())
    return found


def _needed(running: np.ndarray, total: float, mark: float) -> np.ndarray:
    """Per row of running found metres (rows, holes), the holes needed to reach ``mark`` of
    ``total`` (the first found metre where ``mark`` is 0), infinite where never reached."""

    reached = running > 1e-9 if mark <= 0 else running >= mark * total - 1e-9
    return np.where(reached.any(axis=1), np.argmax(reached, axis=1) + 1.0, np.inf)


def drilled_needs(
    mineralised_m: np.ndarray, length_m: np.ndarray
) -> dict[str, dict[str, float | None]]:
    """The holes and metres drilled to each mark (:data:`MARKS`) in the order drilled, given
    each hole's mineralised metres and length in that order; ``None`` where no hole is
    mineralised."""

    found = np.cumsum(np.asarray(mineralised_m, dtype=float))[None, :]
    drilled = np.cumsum(np.asarray(length_m, dtype=float))
    total = float(found[0, -1]) if found.size else 0.0
    out = {}
    for name, mark in MARKS:
        holes = float(_needed(found, total, mark)[0]) if total > 0 else np.inf
        out[name] = {
            "holes": None if not np.isfinite(holes) else holes,
            "drilled_m": None if not np.isfinite(holes) else float(drilled[int(holes) - 1]),
        }
    return out


def _band(values: np.ndarray) -> dict[str, float | None]:
    """The 5th percentile, median and 95th percentile at the nearest rank, ``None`` where the
    rank falls on a draw beyond the plan (or before an infinite saving)."""

    low, middle, high = np.percentile(values, [BAND[0], 50.0, BAND[1]], method="nearest")

    def plain(value: float) -> float | None:
        return float(value) if np.isfinite(value) else None

    return {"p05": plain(low), "median": plain(middle), "p95": plain(high)}


@dataclass(frozen=True)
class PlanResult:
    """The plan's holes with what each finds (``holes``), the intersections with how often the
    plan finds each (``intersections``) and the measures (``summary``)."""

    holes: pd.DataFrame
    intersections: pd.DataFrame
    summary: dict[str, Any]


def plan_measures(
    found: np.ndarray,
    intersections: pd.DataFrame,
    plan: pd.DataFrame,
    drilled: dict[str, dict[str, float | None]],
    *,
    drilled_holes: int,
) -> PlanResult:
    """The plan measured against the drilling.

    ``found`` is :func:`found_by_plan`'s (draws, plan holes, intersections); ``intersections``
    the drilled intersections in that order (``hole_id``, ``from_m``, ``to_m``, ``length_m``);
    ``plan`` the plan's holes in its order (``drill_hole_id``, ``design_id``, ``region_id``,
    ``planned_depth_m``); ``drilled`` the holes drilled to each mark (:func:`drilled_needs`);
    ``drilled_holes`` how many holes the drilling's order holds.
    """

    lengths = intersections.length_m.to_numpy(float)
    total = float(lengths.sum())
    draws, holes = found.shape[0], found.shape[1]
    so_far = np.logical_or.accumulate(found, axis=1) if holes else found
    running = (so_far * lengths[None, None, :]).sum(axis=2) if holes else np.zeros((draws, 0))
    plan_m = plan.planned_depth_m.to_numpy(float) if holes else np.zeros(0)
    marks: dict[str, Any] = {}
    for name, mark in MARKS:
        needed = (
            _needed(running, total, mark) if holes and total > 0 else np.full(max(draws, 1), np.inf)
        )
        metres = np.where(
            np.isfinite(needed),
            np.cumsum(plan_m)[np.clip(needed, 1, max(holes, 1)).astype(int) - 1] if holes else 0,
            np.inf,
        )
        record: dict[str, Any] = {
            "drilled_holes": drilled[name]["holes"],
            "drilled_m": drilled[name]["drilled_m"],
            "plan_holes": _band(needed),
            "plan_m": _band(metres),
            "share_of_draws_reached": float(np.mean(np.isfinite(needed))),
        }
        if drilled[name]["holes"] is not None:
            saved = drilled[name]["holes"] - needed
            record["holes_saved"] = {
                **_band(saved),
                "share_saving": float(np.mean(saved > 0)),
                "share_costing": float(np.mean(saved < 0)),
            }
        marks[name] = record
    share = running[:, -1] / total if holes and total > 0 else np.zeros(max(draws, 1))
    hole_rows = []
    for h, row in enumerate(plan.to_dict("records")):
        hole_rows.append(
            {
                "plan_rank": h + 1,
                "drill_hole_id": row.get("drill_hole_id", ""),
                "design_id": row.get("design_id", ""),
                "region_id": row.get("region_id", ""),
                "easting": row.get("easting"),
                "northing": row.get("northing"),
                "azimuth_deg": row.get("azimuth_deg"),
                "dip_deg": row.get("dip_deg"),
                "planned_depth_m": row.get("planned_depth_m"),
                "share_of_draws_finding_any": float(found[:, h].any(axis=1).mean()),
                "intersections_found_mean": float(found[:, h].sum(axis=1).mean()),
                **{
                    f"cumulative_share_found_{key}": value
                    for key, value in _band(
                        running[:, h] / total if total > 0 else running[:, h]
                    ).items()
                },
            }
        )
    first = np.where(found.any(axis=1), np.argmax(found, axis=1), -1) if holes else None
    rows = []
    for j, item in enumerate(intersections.to_dict("records")):
        firsts = (
            pd.Series(first[:, j][first[:, j] >= 0]).value_counts()
            if first is not None
            else pd.Series(dtype=int)
        )
        rows.append(
            {
                "hole_id": item["hole_id"],
                "from_m": item["from_m"],
                "to_m": item["to_m"],
                "length_m": item["length_m"],
                "share_of_draws_found": float(found[:, :, j].any(axis=1).mean()) if holes else 0.0,
                "found_first_by": (
                    plan.drill_hole_id.iloc[int(firsts.index[0])] if len(firsts) else ""
                ),
                "found_first_share": float(firsts.iloc[0] / draws) if len(firsts) else 0.0,
            }
        )
    summary = {
        "plan_holes": int(holes),
        "drilled_holes": int(drilled_holes),
        "intersections": int(len(intersections)),
        "mineralised_m": total,
        "draws": int(draws),
        "marks": marks,
        "share_found_by_whole_plan": _band(share),
    }
    return PlanResult(pd.DataFrame(hole_rows), pd.DataFrame(rows), summary)
