"""How many holes the calculation's own plan needs to find what the drilling found."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.backtest_plan import (
    drilled_needs,
    found_by_plan,
    plan_measures,
    within_reach,
)

SHAPE = (10, 10, 10)


def _flat(*ijk):
    return int(np.ravel_multi_index(ijk, SHAPE))


def test_the_reach_is_a_cube_of_cells_about_each_cell_cut_at_the_grid():
    assert within_reach(np.array([_flat(5, 5, 5), -1]), SHAPE, 0).tolist() == [_flat(5, 5, 5)]
    assert len(within_reach(np.array([_flat(5, 5, 5)]), SHAPE, 1)) == 27
    # At a corner only the cells inside the grid count.
    assert len(within_reach(np.array([_flat(0, 0, 0)]), SHAPE, 1)) == 8
    assert within_reach(np.array([-1, -1]), SHAPE, 1).size == 0


def test_a_plan_hole_finds_an_intersection_within_reach_in_the_same_draw():
    # Two draws. The intersection lies in cell (5, 5, 5) in the first and (5, 5, 8) in the
    # second; the plan hole passes through (5, 6, 5) in both.
    intersection = np.array([[_flat(5, 5, 5)], [_flat(5, 5, 8)]])
    hole = np.array([[_flat(5, 6, 5), -1], [_flat(5, 6, 5), -1]])
    found = found_by_plan([hole], [intersection], SHAPE, 1)
    assert found.shape == (2, 1, 1)
    assert found[:, 0, 0].tolist() == [True, False]
    # Without reach a neighbouring cell is not the intersection's.
    assert not found_by_plan([hole], [intersection], SHAPE, 0).any()


def _plan(count):
    return pd.DataFrame(
        {
            "drill_hole_id": [f"ZDH-{k + 1:02d}" for k in range(count)],
            "design_id": [f"TV01-{k}" for k in range(count)],
            "region_id": "TV01",
            "planned_depth_m": 100.0,
        }
    )


INTERSECTIONS = pd.DataFrame(
    {"hole_id": ["A", "B"], "from_m": [0.0, 10.0], "to_m": [30.0, 20.0], "length_m": [30.0, 10.0]}
)


def test_the_holes_needed_are_counted_in_the_plan_s_order_against_the_holes_drilled():
    # Four draws, three plan holes, the drilling's two intersections (30 m and 10 m). The
    # drilling found A with its second hole and B with its fourth.
    drilled = drilled_needs(np.array([0.0, 30.0, 0.0, 10.0]), np.full(4, 100.0))
    assert drilled["first"] == {"holes": 2.0, "drilled_m": 200.0}
    assert drilled["50pct"]["holes"] == 2.0 and drilled["all"]["holes"] == 4.0
    found = np.zeros((4, 3, 2), dtype=bool)
    found[0, 0, 0] = found[0, 1, 1] = True  # A at once, B with the second hole
    found[1, 2, 0] = True  # A only, with the third hole
    found[2, 0, :] = True  # both with the first hole
    # In the fourth draw the plan finds nothing.
    result = plan_measures(found, INTERSECTIONS, _plan(3), drilled, drilled_holes=4)
    marks = result.summary["marks"]
    # Holes to the first find: 1, 3, 1 and more than the plan has.
    assert marks["first"]["share_of_draws_reached"] == 0.75
    assert marks["first"]["plan_holes"]["median"] in (1.0, 3.0)
    assert marks["first"]["plan_holes"]["p95"] is None
    # Everything is found in two draws: after two holes and after one.
    assert marks["all"]["share_of_draws_reached"] == 0.5
    saved = marks["all"]["holes_saved"]
    assert saved["share_saving"] == 0.5 and saved["share_costing"] == 0.5
    assert result.summary["share_found_by_whole_plan"]["median"] in (0.75, 1.0)
    holes = result.holes
    assert holes.share_of_draws_finding_any.tolist() == [0.5, 0.25, 0.25]
    assert holes.cumulative_share_found_median.iloc[-1] in (0.75, 1.0)
    rows = result.intersections.set_index("hole_id")
    assert rows.loc["A", "share_of_draws_found"] == 0.75
    assert rows.loc["B", "share_of_draws_found"] == 0.5
    assert rows.loc["A", "found_first_by"] == "ZDH-01"
    assert rows.loc["A", "found_first_share"] == pytest.approx(0.5)


def test_a_plan_with_no_hole_finds_nothing_and_a_drilling_with_no_intersection_reaches_no_mark():
    drilled = drilled_needs(np.array([0.0, 30.0]), np.full(2, 100.0))
    empty = plan_measures(
        np.zeros((0, 0, 2), dtype=bool), INTERSECTIONS, _plan(0), drilled, drilled_holes=2
    )
    assert empty.summary["plan_holes"] == 0
    assert all(mark["share_of_draws_reached"] == 0.0 for mark in empty.summary["marks"].values())
    assert empty.holes.empty
    nothing = drilled_needs(np.zeros(3), np.full(3, 100.0))
    assert all(mark == {"holes": None, "drilled_m": None} for mark in nothing.values())
