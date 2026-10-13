"""Drill-hole geometry and intercepts, pinned on cases where the wrong answer is plausible."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling import drillholes

EPSG = 32649

COLLARS = pd.DataFrame(
    {
        "hole_id": ["DH-1", "DH-2"],
        "easting": [600000.0, 600100.0],
        "northing": [5400000.0, 5400000.0],
        "elevation_m": [1000.0, 990.0],
    }
)


def _intervals() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "hole_id": ["DH-1", "DH-1", "DH-1", "DH-1", "DH-2", "DH-3"],
            "from_m": [0.0, 10.0, 20.0, 30.0, 0.0, 0.0],
            "to_m": [10.0, 20.0, 30.0, 40.0, 5.0, 5.0],
            "cu_pct": [0.1, 0.5, 0.6, 0.05, 2.0, 9.9],
        }
    )


def test_a_vertical_interval_runs_from_its_own_top_to_its_own_bottom():
    """Plotting a sample at its midpoint loses the thickness that makes it economic."""

    traces, _unplaced, basis = drillholes.interval_traces(COLLARS, _intervals(), epsg=EPSG)

    first = traces[(traces["hole_id"] == "DH-1") & (traces["from_m"] == 10.0)].iloc[0]
    assert first["elevation_from_m"] == pytest.approx(990.0)
    assert first["elevation_to_m"] == pytest.approx(980.0)
    coords = list(first.geometry.coords)
    assert len(coords) == 2
    assert coords[0] == pytest.approx((600000.0, 5400000.0, 990.0))
    assert coords[1] == pytest.approx((600000.0, 5400000.0, 980.0))
    assert basis.path_basis == drillholes.VERTICAL_BASIS


def test_an_unplaced_hole_is_returned_not_dropped():
    """34 holes with assays and 33 located collars; the difference is data, not noise."""

    traces, unplaced, basis = drillholes.interval_traces(COLLARS, _intervals(), epsg=EPSG)

    assert "DH-3" not in set(traces["hole_id"])
    assert list(unplaced["hole_id"]) == ["DH-3"]
    assert basis.unplaced_holes == ("DH-3",)
    assert basis.unplaced_intervals == 1
    assert any("cannot be placed" in note for note in basis.notes)
    # And the grade that came with it survives, so nothing is quietly deleted.
    assert unplaced.iloc[0]["cu_pct"] == pytest.approx(9.9)


def test_a_surveyed_hole_is_desurveyed_rather_than_assumed_vertical():
    collars = COLLARS.assign(dip_deg=[60.0, 90.0], azimuth_deg=[90.0, 0.0])

    traces, _unplaced, basis = drillholes.interval_traces(
        collars,
        _intervals(),
        epsg=EPSG,
        dip_column="dip_deg",
        azimuth_column="azimuth_deg",
    )

    row = traces[(traces["hole_id"] == "DH-1") & (traces["from_m"] == 0.0)].iloc[0]
    end = list(row.geometry.coords)[1]
    # 10 m down a 60-degree hole bearing east: 5 m east, 8.66 m down.
    assert end[0] == pytest.approx(600000.0 + 10.0 * math.cos(math.radians(60.0)))
    assert end[2] == pytest.approx(1000.0 - 10.0 * math.sin(math.radians(60.0)))
    assert basis.path_basis == drillholes.SURVEYED_BASIS


def test_inclined_interval_preserves_collar_and_separate_interval_coordinates():
    collars = pd.DataFrame(
        [
            {
                "hole_id": "H1",
                "easting": 500000,
                "northing": 5400000,
                "elevation_m": 900,
                "dip_deg": 30,
                "azimuth_deg": 45,
            }
        ]
    )
    intervals = pd.DataFrame([{"hole_id": "H1", "from_m": 20, "to_m": 40, "cu_pct": 1}])
    traces, _, _ = drillholes.interval_traces(
        collars, intervals, epsg=32649, dip_column="dip_deg", azimuth_column="azimuth_deg"
    )
    row = traces.iloc[0]
    assert row.collar_easting_m == 500000
    assert row.collar_northing_m == 5400000
    assert row.collar_elevation_m == 900
    run = math.sqrt(3) * 10 / math.sqrt(2)
    np.testing.assert_allclose(
        list(row.geometry.coords),
        [(500000 + run, 5400000 + run, 890), (500000 + 2 * run, 5400000 + 2 * run, 880)],
        atol=1e-9,
    )
    assert row.interval_from_easting_m == pytest.approx(500000 + run)
    assert row.interval_from_northing_m == pytest.approx(5400000 + run)
    assert row.interval_to_easting_m == pytest.approx(500000 + 2 * run)
    assert row.interval_to_northing_m == pytest.approx(5400000 + 2 * run)


def test_depths_that_do_not_advance_carry_no_geometry_and_are_counted():
    intervals = pd.DataFrame(
        {
            "hole_id": ["DH-1", "DH-1"],
            "from_m": [10.0, 20.0],
            "to_m": [10.0, None],
            "cu_pct": [1.0, 1.0],
        }
    )

    traces, _unplaced, basis = drillholes.interval_traces(COLLARS, intervals, epsg=EPSG)

    assert len(traces) == 0
    assert basis.dropped_intervals == 2
    assert any("no usable from/to depth" in note for note in basis.notes)


def test_an_intercept_is_length_weighted_not_an_average_of_samples():
    """A 1.5 m sample and a 12 m sample do not carry the same weight."""

    intervals = pd.DataFrame(
        {
            "hole_id": ["DH-1", "DH-1"],
            "from_m": [0.0, 1.5],
            "to_m": [1.5, 13.5],
            "cu_pct": [4.0, 1.0],
        }
    )

    found = drillholes.intercepts(intervals, element="cu_pct", unit="%", cutoff=0.5)

    assert len(found) == 1
    intercept = found[0]
    # Arithmetic mean would be 2.5; length-weighted is (4*1.5 + 1*12) / 13.5 = 1.33.
    assert intercept.grade == pytest.approx((4.0 * 1.5 + 1.0 * 12.0) / 13.5)
    assert intercept.length_m == pytest.approx(13.5)
    assert intercept.max_grade == pytest.approx(4.0)
    assert intercept.samples == 2
    assert intercept.grade_thickness == pytest.approx(intercept.grade * 13.5)


def test_a_run_splits_where_below_cutoff_material_exceeds_the_allowance():
    intervals = pd.DataFrame(
        {
            "hole_id": ["DH-1"] * 5,
            "from_m": [0.0, 10.0, 20.0, 30.0, 40.0],
            "to_m": [10.0, 20.0, 30.0, 40.0, 50.0],
            "cu_pct": [1.0, 0.01, 0.01, 0.01, 1.0],
        }
    )

    tight = drillholes.intercepts(
        intervals, element="cu_pct", unit="%", cutoff=0.5, max_internal_waste_m=5.0
    )
    generous = drillholes.intercepts(
        intervals, element="cu_pct", unit="%", cutoff=0.5, max_internal_waste_m=40.0
    )

    assert [(item.from_m, item.to_m) for item in tight] == [(0.0, 10.0), (40.0, 50.0)]
    assert [(item.from_m, item.to_m) for item in generous] == [(0.0, 50.0)]
    # The waste that was bridged is counted, so the continuity is not overstated in silence.
    assert generous[0].internal_waste_m == pytest.approx(30.0)


def test_an_unanalysed_interval_ends_a_run_rather_than_bridging_it():
    """A hole that was not assayed is not a hole that came back barren."""

    intervals = pd.DataFrame(
        {
            "hole_id": ["DH-1"] * 3,
            "from_m": [0.0, 10.0, 20.0],
            "to_m": [10.0, 20.0, 30.0],
            "cu_pct": [1.0, None, 1.0],
        }
    )

    found = drillholes.intercepts(
        intervals, element="cu_pct", unit="%", cutoff=0.5, max_internal_waste_m=50.0
    )

    assert [(item.from_m, item.to_m) for item in found] == [(0.0, 10.0), (20.0, 30.0)]


def test_a_run_shorter_than_the_reporting_floor_is_not_an_intercept():
    intervals = pd.DataFrame({"hole_id": ["DH-1"], "from_m": [0.0], "to_m": [1.0], "cu_pct": [5.0]})

    assert (
        drillholes.intercepts(intervals, element="cu_pct", unit="%", cutoff=0.5, min_length_m=2.0)
        == []
    )


def test_the_metal_summary_reports_coverage_beside_the_peak():
    """A peak sample with no coverage behind it is how a barren campaign reads as a discovery."""

    summary = drillholes.metal_summary(_intervals(), element="cu_pct", unit="%", cutoff=0.4)

    assert summary.element == "cu_pct"
    assert summary.analysed_intervals == 6
    assert summary.holes_analysed == 3
    assert summary.max_grade == pytest.approx(9.9)
    assert summary.max_grade_hole == "DH-3"
    assert summary.holes_above_cutoff == 3
    assert summary.best_intercept is not None
    # The best intercept on grade-thickness is DH-3's 9.9 % over 5 m (49.5) ahead of DH-1's
    # 0.55 % over 20 m (11.0) - and DH-3 is the hole with no located collar, which is exactly
    # why an unplaced hole must not be dropped before the metals are summarised.
    assert summary.best_intercept.hole_id == "DH-3"
    assert summary.best_intercept.grade_thickness == pytest.approx(9.9 * 5.0)
    assert summary.detail[0].grade_thickness >= summary.detail[-1].grade_thickness
    assert [item.hole_id for item in summary.detail][0] == "DH-3"


def test_a_collar_table_missing_its_coordinates_is_named_not_silently_empty():
    with pytest.raises(ValueError, match="easting"):
        drillholes.interval_traces(COLLARS.drop(columns=["easting"]), _intervals(), epsg=EPSG)
