"""A design keeps its minimum separation from every hole along the whole of both paths, measured
exactly between their segments, not between points sampled along them (audit DRL-07)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from mining_pipeline.core.drilling.contracts import Rig, TrajectorySearch
from mining_pipeline.core.drilling.planning import (
    clearance,
    design_path,
    paths_apart,
    segments_of,
)


def _row(easting, northing, azimuth, dip, length, rl=500.0):
    return {
        "easting": easting,
        "northing": northing,
        "rl_m": rl,
        "azimuth_deg": azimuth,
        "dip_deg": dip,
        "planned_depth_m": length,
    }


def _distance(path, other) -> float:
    return clearance(np.asarray(path, float), segments_of([np.asarray(other, float)]))


def test_two_diverging_holes_whose_collars_breach_the_separation_are_not_apart():
    # The audit's counterexample: two 100 m holes diverging from collars 49.5 m apart. Sampled
    # every 2.5 m from 1.25 m down, the nearest samples were 50.75 m apart and passed 50 m.
    one = _row(0.0, 0.0, 270.0, -45.0, 100.0)
    two = _row(49.5, 0.0, 90.0, -45.0, 100.0)
    for step in (1.0, 2.5, 5.0):
        search = TrajectorySearch(step_m=step, minimum_separation_m=50.0)
        a, b = design_path(one, search), design_path(two, search)
        assert _distance(a, b) == pytest.approx(49.5)
        assert not paths_apart(a, b, 50.0)
        assert paths_apart(a, b, 49.5)


def test_segment_distances_match_their_analytic_values():
    cases = [
        # Crossing in plan at different depths: skew lines 10 m apart vertically.
        ([[0, -50, 0], [0, 50, 0]], [[-50, 0, -10], [50, 0, -10]], 10.0),
        # Touching at an end.
        ([[0, 0, 0], [10, 0, 0]], [[10, 0, 0], [10, 10, 0]], 0.0),
        # Crossing.
        ([[-5, 0, 0], [5, 0, 0]], [[0, -5, 0], [0, 5, 0]], 0.0),
        # Parallel and overlapping, 3 m apart.
        ([[0, 0, 0], [10, 0, 0]], [[5, 3, 0], [15, 3, 0]], 3.0),
        # Parallel, end to end along one line, a 4 m gap.
        ([[0, 0, 0], [10, 0, 0]], [[14, 0, 0], [20, 0, 0]], 4.0),
        # The nearest point is one path's end against the other's middle.
        ([[0, 0, 0], [0, 0, -100]], [[30, 0, -150], [30, 0, -60]], 30.0),
        # Unequal lengths, end against end.
        ([[0, 0, 0], [0, 0, -10]], [[3, 4, -10], [3, 4, -300]], 5.0),
        # A point against a segment.
        ([[0, 0, 0]], [[-10, 2, 0], [10, 2, 0]], 2.0),
    ]
    for path, other, expected in cases:
        assert _distance(path, other) == pytest.approx(expected, abs=1e-9)
        assert _distance(other, path) == pytest.approx(expected, abs=1e-9)
        assert _distance(path[::-1], other[::-1]) == pytest.approx(expected, abs=1e-9)


def test_a_curved_context_hole_is_measured_along_its_whole_polyline():
    # A deviated hole drawn as a polyline bending towards the design between its vertices.
    bend = [[0, 0, 0], [0, 0, -100], [60, 0, -200]]
    design = [[45, -50, -150], [45, 50, -150]]
    # The segment from (0, 0, -100) to (60, 0, -200) passes nearest (45, 0, -150) at
    # |(45, -150) - foot| on that line: distance from (45,-150) to the line through (0,-100)
    # with direction (60,-100)/|.|.
    direction = np.array([60.0, -100.0]) / math.hypot(60.0, 100.0)
    offset = np.array([45.0, -50.0])
    expected = abs(offset[0] * direction[1] - offset[1] * direction[0])
    assert _distance(design, bend) == pytest.approx(expected)
    many = segments_of([np.array(bend, float), np.array([[500, 500, 0], [500, 500, -50]], float)])
    assert clearance(np.array(design, float), many) == pytest.approx(expected)


def test_a_design_near_a_kept_hole_between_samples_breaks_the_separation():
    from mining_pipeline.core.drilling.collar_sites import limit_flags

    search = TrajectorySearch(maximum_length_m=300.0, minimum_separation_m=50.0, step_m=10.0)
    rigs = [Rig("C1300", {"HQ": 450}, 1200)]
    # A context hole starting 49 m under the design's end: sampled every 10 m from 5 m down,
    # the design's deepest sample stood 54 m from it and the pair passed.
    design = _row(0.0, 0.0, 0.0, -90.0, 200.0)
    context = np.array([[0.0, 0.0, 251.0], [0.0, 0.0, 200.0]])
    assert limit_flags(design, search, rigs, [context])[-1] == (
        "within 50 m of a drilled or context hole"
    )
    assert limit_flags(design, search, rigs, [context - [0.0, 0.0, 2.0]]) == []
