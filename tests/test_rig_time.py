"""core.drilling.rig_time: a hole's time on each company rig, measured from the shift reports."""

from __future__ import annotations

import pandas as pd
import pytest

from mining_pipeline.core.drilling.contracts import Rig
from mining_pipeline.core.drilling.rig_time import (
    RigTimeSpec,
    hole_time,
    measure,
    programme_totals,
)
from tests.helpers import rig_time as synthetic


def _spec(**changes) -> RigTimeSpec:
    return RigTimeSpec(**{**synthetic.rig_time_spec(), **changes})


def _measured():
    return measure(synthetic.shift_reports(), _spec(), synthetic.LENGTHS)


def _rigs() -> dict[str, Rig]:
    return {item["name"]: Rig(**item) for item in synthetic.RIG_FILE}


def test_a_rate_is_the_depth_advanced_over_the_shifts_elapsed_whatever_rows_are_missing():
    measured = _measured()
    holes = measured.holes.set_index("hole_id")
    # H1 has no row for its second day shift: the depth it reached is recorded at the next
    # shift, and the shift is counted, so the rate is 120 m over four shifts.
    h1 = holes.loc["H1"]
    assert (h1["advanced_m"], h1["elapsed_shifts"], h1["metres_per_shift"]) == (120.0, 4, 30.0)
    assert (h1["recorded_m"], h1["unrecorded_in_stretch_m"]) == (90.0, 30.0)
    # H2's last 20 m and H3's first 10 m lie outside their stretches, with the time they took.
    assert holes.loc["H2", "after_last_shift_m"] == 20.0
    assert (holes.loc["H3", "before_first_shift_m"], holes.loc["H3", "metres_per_shift"]) == (
        10.0,
        40.0,
    )
    small = measured.rates["Small"]
    # Pooled over the holes by their time: 260 m over 10 shifts, not the mean of the holes' rates.
    assert small.metres_per_shift == pytest.approx(26.0)
    assert (small.slowest_hole, small.slowest_metres_per_shift) == ("H2", 15.0)
    assert (small.fastest_hole, small.fastest_metres_per_shift) == ("H3", 40.0)
    assert small.median_metres_per_shift == 30.0
    assert small.record(measured.shifts_per_day)["metres_per_day"] == pytest.approx(52.0)
    assert (small.deepest_m, small.deepest_hole) == (120.0, "H1")
    # Both names the crews write for the Small are read as it.
    assert holes.loc["H2", "shift_rows"] == 2


def test_rows_of_no_rig_or_a_rig_left_out_are_counted_with_their_reason_and_not_read():
    measured = _measured()
    assert measured.rows == 17 and measured.other_tables == {"casing": 1}
    assert measured.left_out_by_reason() == {
        "rig written as Unsure: the report marks the rig unverified": 1,
        "no rig written": 1,
        "rig written as L-9: no company rig": 1,
    }
    assert "H4" not in set(measured.holes["hole_id"])
    # L3's stretch holds a row of the L-9, so some of its depth may be that rig's.
    l3 = measured.holes.set_index("hole_id").loc["L3"]
    assert not l3["measured"] and "L-9 30-60 m" in l3["not_measured_because"]
    large = measured.rates["Large"]
    assert large.holes == 2 and large.metres_per_shift == pytest.approx(31.0)
    # The Large did reach 90 m in L3, whose rate is not measured.
    assert (large.deepest_m, large.deepest_hole) == (90.0, "L3")


def test_a_move_is_measured_only_where_nothing_of_either_hole_was_drilled_in_the_gap():
    moves = _measured().moves.set_index("to_hole")
    assert bool(moves.loc["H2", "measured"]) and moves.loc["H2", "gap_shifts"] == 0
    assert bool(moves.loc["L2", "measured"]) and moves.loc["L2", "gap_shifts"] == 2
    assert not moves.loc["H3", "measured"]
    assert "no recorded shift of 0-10 m" in moves.loc["H3", "not_measured_because"]
    assert not moves.loc["L3", "measured"]
    assert "end at 80 m of its 100 m" in moves.loc["L3", "not_measured_because"]
    rates = _measured().rates
    assert (rates["Small"].moves, rates["Small"].move_shifts) == (1, 0.0)
    assert (rates["Large"].moves, rates["Large"].move_shifts) == (1, 2.0)


def test_a_rig_name_or_shift_the_specification_does_not_give_is_refused():
    reports = synthetic.shift_reports()
    with pytest.raises(ValueError, match=r"write the rigs \['L-9'\]"):
        measure(reports, _spec(left_out={"Unsure": "unverified"}), synthetic.LENGTHS)
    with pytest.raises(ValueError, match=r"name the shifts \['Night'\]"):
        measure(reports, _spec(shifts=["Day", "Evening"]), synthetic.LENGTHS)
    with pytest.raises(ValueError, match="no 'shifts' rows"):
        measure(reports, _spec(shift_table="shifts"), synthetic.LENGTHS)
    with pytest.raises(ValueError, match=r"no \['rig'\] column"):
        measure(reports.drop(columns=["rig"]), _spec(), synthetic.LENGTHS)
    with pytest.raises(ValueError, match="more than one rig"):
        _spec(rigs={"Small": ["S-1"], "Large": ["S-1"]})
    with pytest.raises(ValueError, match="both as a rig's and as left out"):
        _spec(left_out={"S1": "doubtful"})


def test_a_hole_takes_its_length_over_the_pooled_rate_with_the_measured_range_and_a_move():
    measured, rigs = _measured(), _rigs()
    small = hole_time(100.0, 60.0, "HQ", rigs["Small"], measured.rates["Small"], 2)
    assert small["drillable"] and not small["beyond_measured_depth"]
    assert small["shifts"] == pytest.approx(100 / 26)
    assert small["days"] == pytest.approx(100 / 26 / 2)
    # The fastest measured hole gives the low end, the slowest the high end.
    assert (small["days_low"], small["days_high"]) == pytest.approx((100 / 40 / 2, 100 / 15 / 2))
    assert small["total_days"] == pytest.approx(small["days"])
    large = hole_time(100.0, 60.0, "HQ", rigs["Large"], measured.rates["Large"], 2)
    assert large["move_days"] == 1.0
    assert large["total_days"] == pytest.approx((100 / 31 + 2) / 2)
    # Deeper than any shift measured on the rig: timed, and it says so.
    deep = hole_time(200.0, 60.0, "HQ", rigs["Small"], measured.rates["Small"], 2)
    assert deep["beyond_measured_depth"] and "120.0 m in H1" in deep["note"]


def test_a_rig_drills_a_hole_only_within_its_capacity_rope_and_inclinations():
    measured, rigs = _measured(), _rigs()
    beyond = hole_time(450.0, 60.0, "HQ", rigs["Small"], measured.rates["Small"], 2)
    assert not beyond["drillable"] and beyond.get("days") is None
    assert "beyond the Small's 400 m" in beyond["note"]
    # With no core size declared, the rig's most conservative capacity stands.
    unsized = hole_time(300.0, 60.0, None, rigs["Small"], measured.rates["Small"], 2)
    assert not unsized["drillable"] and unsized["capacity_m"] == 250.0
    assert "most conservative" in unsized["capacity_basis"]
    assert hole_time(300.0, 60.0, None, rigs["Large"], None, 2)["capacity_m"] == 900.0
    bq = hole_time(100.0, 60.0, "BQ", rigs["Large"], measured.rates["Large"], 2)
    assert not bq["drillable"] and "rated for no BQ core" in bq["note"]
    flat = hole_time(100.0, 45.0, "HQ", rigs["Large"], measured.rates["Large"], 2)
    assert not flat["drillable"] and "inclination of 45 degrees" in flat["note"]
    unmeasured = hole_time(100.0, 60.0, "HQ", rigs["Large"], None, 2)
    assert unmeasured["drillable"] and unmeasured.get("days") is None


def test_a_programme_sums_the_holes_a_rig_can_drill_each_with_one_move():
    measured, rigs = _measured(), _rigs()
    times = [
        (hole, {name: hole_time(length, 60.0, "HQ", rig, measured.rates[name], 2) for name, rig in rigs.items()})
        for hole, length in (("P1", 100.0), ("P2", 450.0))
    ]  # fmt: skip
    totals = programme_totals(times, list(rigs))
    small, large = totals["Small"], totals["Large"]
    assert (small["holes"], small["holes_timed"], small["not_drillable"]) == (2, 1, ["P2"])
    # A hole a rig cannot drill is not counted as drilled beyond its measured depth.
    assert small["beyond_measured_depth"] == []
    assert small["days"] == pytest.approx(100 / 26 / 2)
    assert large["beyond_measured_depth"] == ["P1", "P2"]
    assert large["holes_timed"] == 2 and large["move_days"] == 2.0
    assert large["total_days"] == pytest.approx((550 / 31 + 4) / 2)
    assert large["total_days_high"] == pytest.approx((550 / 25 + 4) / 2)


def test_a_hole_whose_rows_were_dated_out_of_turn_says_so():
    reports = pd.concat(
        [
            synthetic.shift_reports(),
            pd.DataFrame(
                [
                    {"rig": "S-1", "date": "2026-10-11", "shift": "Night", "from_m": 0.0,
                     "to_m": 30.0, "hole_id": "H9", "table": "drilling shifts"},
                    {"rig": "S-1", "date": "2026-10-11", "shift": "Day", "from_m": 30.0,
                     "to_m": 40.0, "hole_id": "H9", "table": "drilling shifts"},
                ]
            ),
        ],
        ignore_index=True,
    )  # fmt: skip
    holes = measure(reports, _spec(), synthetic.LENGTHS).holes.set_index("hole_id")
    assert holes.loc["H9", "rows_out_of_depth_order"] == 1
    assert holes.loc["H1", "rows_out_of_depth_order"] == 0
