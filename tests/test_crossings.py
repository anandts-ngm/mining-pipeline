"""How far a planned path runs through a body's cells: sampled every 2 m, as the method of
record counts it, and measured exactly along the path (audit DRL-01, off by default)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.drilling import body_holes
from mining_pipeline.core.drilling.body_holes import DepositBody, body_metres
from mining_pipeline.core.drilling.contracts import TrajectorySearch
from mining_pipeline.core.drilling.crossings import TRACE_STEP_M, path_in_cells

DOWN = np.array([0.0, 0.0, -1.0])


def _body(centres, cell_m: float) -> DepositBody:
    centres = np.asarray(centres, float)
    half = cell_m / 2
    return DepositBody(
        target="run B1", body="B1", area="A", rank=1, ranked=1, model="m", label="m",
        factor=10.0, band="strong", depth_from_m=0.0, depth_to_m=100.0,
        footprint=box(*(centres[:, :2].min(axis=0) - half), *(centres[:, :2].max(axis=0) + half)),
        centres=centres, cell_m=cell_m,
    )  # fmt: skip


def _vertical(design: str, easting: float, northing: float, length: float) -> dict:
    return {
        "design_id": design, "easting": easting, "northing": northing, "rl_m": 0.0,
        "azimuth_deg": 0.0, "dip_deg": -90.0, "planned_depth_m": length,
    }  # fmt: skip


def test_a_graze_of_9_4_m_reads_10_m_sampled_and_9_4_m_measured():
    """A cell 9.4 m on a side spanning 10.3 to 19.7 m down a vertical hole: the 2 m samples
    centred at 11, 13, 15, 17 and 19 m lie in it, so the sampled count is 10 m and the hole
    passes a 10 m minimum it does not reach; measured along the path it is 9.4 m and does not."""

    body = _body([[5.0, 5.0, -15.0]], 9.4)
    rows = pd.DataFrame([_vertical("H1", 5.0, 5.0, 40.0)])
    sampled = body_metres(rows, body, TRACE_STEP_M).iloc[0]
    exact = body_metres(rows, body, TRACE_STEP_M, exact=True).iloc[0]
    assert sampled["body_m"] == pytest.approx(10.0)
    assert exact["body_m"] == pytest.approx(9.4)
    assert (exact["body_from_m"], exact["body_to_m"]) == pytest.approx((10.3, 19.7))
    holes = rows.assign(drill_hole_id="H1")
    assert body_holes.tested_by(holes, body, TRACE_STEP_M, 10.0) is not None
    assert body_holes.tested_by(holes, body, TRACE_STEP_M, 10.0, exact=True) is None


def test_a_path_touching_a_cell_at_a_corner_runs_no_metres_through_it():
    corner = np.array([10.0, 10.0, 0.0])
    step = np.array([1.0, 1.0, -1.0]) / np.sqrt(3.0)
    origin = corner - step * 20.0
    assert path_in_cells(origin, step, (0.0, 40.0), np.array([[5.0, 5.0, -5.0]]), 10.0) == []


def test_a_path_along_or_across_a_shared_face_counts_each_metre_once():
    pair = np.array([[5.0, 5.0, -5.0], [15.0, 5.0, -5.0]])
    along = path_in_cells(np.array([10.0, 5.0, 0.0]), DOWN, (0.0, 30.0), pair, 10.0)
    assert along == pytest.approx([(0.0, 10.0)])
    across = path_in_cells(
        np.array([-5.0, 5.0, -5.0]), np.array([1.0, 0.0, 0.0]), (0.0, 40.0), pair, 10.0
    )
    assert across == pytest.approx([(5.0, 25.0)])


def test_disjoint_stretches_are_reported_in_all_and_longest_apart():
    """Two cells 10 m on a side, 6 m apart down a vertical hole: 20 m in all and 10 m in the
    longest unbroken stretch, which the method of record's minimum (a total) does not tell
    apart from one 20 m stretch."""

    body = _body([[5.0, 5.0, -5.0], [5.0, 5.0, -21.0]], 10.0)
    rows = pd.DataFrame([_vertical("H1", 5.0, 5.0, 60.0)])
    exact = body_metres(rows, body, TRACE_STEP_M, exact=True).iloc[0]
    assert exact["body_m"] == pytest.approx(20.0)
    assert exact["body_longest_m"] == pytest.approx(10.0)
    sampled = body_metres(rows, body, TRACE_STEP_M).iloc[0]
    assert sampled["body_longest_m"] <= sampled["body_m"]


def test_a_path_through_a_stack_of_cells_measures_the_same_whatever_the_cells_size():
    """The same 30 m column painted in cells 10 m and 5 m on a side: measured, 30 m both ways;
    the sampled count moves with where the samples fall."""

    coarse = [[5.0, 5.0, -5.0 - 10.0 * k] for k in range(3)]
    fine = [[x, y, -2.5 - 5.0 * k] for x in (2.5, 7.5) for y in (2.5, 7.5) for k in range(6)]
    rows = pd.DataFrame([_vertical("H1", 3.0, 3.0, 50.0)])
    for cells, size in ((coarse, 10.0), (fine, 5.0)):
        measured = body_metres(rows, _body(cells, size), TRACE_STEP_M, exact=True).iloc[0]
        assert measured["body_m"] == pytest.approx(30.0)
        assert measured["body_longest_m"] == pytest.approx(30.0)


def test_the_exact_crossing_is_a_setting_off_by_default():
    assert TrajectorySearch().exact_crossings is False
    assert TrajectorySearch.declared({"exact_crossings": True}).exact_crossings is True
