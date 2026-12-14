import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.drillholes import (
    composites,
    point_supports,
    whole_share,
    withheld_intervals,
)


def test_readings_at_different_spacings_tile_the_core_halfway_to_their_neighbours():
    sparse = [10.0, 11.0, 12.0, 13.0, 14.0]
    dense = [11.2, 11.4, 11.6, 11.8]
    start, end = point_supports(sparse + dense, maximum_spacing_m=1.0)
    order = np.argsort(sparse + dense)
    # Sorted by depth the stretches meet end to end: no overlap and no gap.
    assert np.allclose(start[order][1:], end[order][:-1])
    assert (start[0], end[0]) == pytest.approx((9.5, 10.5))
    # The 11 m reading of the sparse file reaches only halfway to the re-read's 11.2 m.
    assert (start[1], end[1]) == pytest.approx((10.5, 11.1))
    assert (start[5], end[5]) == pytest.approx((11.1, 11.3))


def test_core_beyond_the_widest_spacing_is_unread_and_shared_depths_split_their_core():
    start, end = point_supports([20.0, 20.5, 23.0, 30.0, 30.0], maximum_spacing_m=1.0)
    # The 2.5 m gap is unread: each side reaches as far as on its other side.
    assert (start[1], end[1]) == pytest.approx((20.25, 20.75))
    assert (start[2], end[2]) == pytest.approx((22.5, 23.5))
    # Two readings at 30 m with no neighbour share the 1 m they stand for.
    assert (start[3], end[3], start[4], end[4]) == pytest.approx((29.5, 30.0, 30.0, 30.5))


def test_a_re_read_over_sparse_readings_composites_without_withholding_either():
    sparse = np.arange(0.5, 8.0, 1.0)
    dense = np.array([4.25, 4.75, 5.25, 5.75])
    start, end = point_supports(np.concatenate((sparse, dense)), maximum_spacing_m=1.0)
    intervals = pd.DataFrame(
        {
            "hole_id": "A",
            "from_m": start,
            "to_m": end,
            "cu_pct": np.r_[np.full(len(sparse), 1.0), np.full(len(dense), 3.0)],
        }
    )
    table = composites(intervals, columns=["cu_pct"], length_m=4.0, minimum_coverage=0.5)
    assert table.cu_pct_coverage.tolist() == pytest.approx([1.0, 1.0])
    # Inside 4-8 m the re-read stands for 1.625 m (halfway to the readings either side of
    # each of its four) and the sparse readings for the other 2.375 m.
    assert table.cu_pct.tolist()[1] == pytest.approx((3.0 * 1.625 + 1.0 * 2.375) / 4.0)


def test_composites_are_length_weighted_and_never_average_in_unanalysed_ground():
    intervals = pd.DataFrame(
        {
            "hole_id": ["A", "A", "A", "A"],
            "from_m": [0.0, 1.0, 4.0, 8.0],
            "to_m": [1.0, 4.0, 6.0, 9.0],
            "cu_pct": [0.1, 0.4, np.nan, 2.0],
        }
    )
    table = composites(intervals, columns=["cu_pct"], length_m=5.0, minimum_coverage=0.5)
    first, second = table.iloc[0], table.iloc[1]
    assert first["cu_pct"] == pytest.approx((0.1 * 1 + 0.4 * 3) / 4)
    assert first["cu_pct_coverage"] == pytest.approx(0.8)
    # 5-10 m holds one analysed metre: too little to speak for the composite.
    assert np.isnan(second["cu_pct"])
    assert second["cu_pct_coverage"] == pytest.approx(0.2)


def test_overlapping_intervals_are_withheld_from_composites():
    intervals = pd.DataFrame(
        {
            "hole_id": ["B", "B", "B"],
            "from_m": [0.0, 1.0, 3.0],
            "to_m": [2.0, 3.0, 4.0],
            "mo_pct": [1.0, 5.0, 7.0],
        }
    )
    table = composites(intervals, columns=["mo_pct"], length_m=4.0, minimum_coverage=0.1)
    assert table.iloc[0]["mo_pct"] == pytest.approx(7.0)
    assert table.iloc[0]["mo_pct_coverage"] == pytest.approx(0.25)
    # Each withheld interval says which interval it overlaps; the third only touches the second.
    assert withheld_intervals(intervals).tolist() == [
        "overlapping interval: overlaps 1-3 m",
        "overlapping interval: overlaps 0-2 m",
        "",
    ]


def test_supports_that_meet_only_by_rounding_are_composited_not_withheld():
    # Three shots at one depth share its core in thirds. The last third ends one unit in the
    # last place past the middle of the next gap, where the next reading's core begins.
    depths = [180.4, 181.4, 181.4, 181.4, 182.4, 183.4]
    start, end = point_supports(depths, maximum_spacing_m=1.0)
    crossing = end[:-1] - start[1:]
    assert 0 < crossing.max() < 1e-12
    intervals = pd.DataFrame({"hole_id": "A", "from_m": start, "to_m": end, "zn_pct": 1.0})
    intervals.index = list("abcdef")
    reasons = withheld_intervals(intervals)
    assert reasons.index.tolist() == list("abcdef") and reasons.eq("").all()
    table = composites(intervals, columns=["zn_pct"], length_m=1.0, minimum_coverage=0.5)
    # 180-184 m is read from 179.9 to 183.9 m: nothing is lost around the shared depth.
    assert table.zn_pct_coverage.tolist() == pytest.approx([0.1, 1.0, 1.0, 1.0, 0.9])
    # Recorded depths that overlap by a centimetre are a real overlap, and stay withheld.
    typed = pd.DataFrame({"hole_id": "A", "from_m": [10.0, 11.99], "to_m": [12.0, 14.0]})
    assert withheld_intervals(typed).tolist() == [
        "overlapping interval: overlaps 11.99-14 m",
        "overlapping interval: overlaps 10-12 m",
    ]


def test_a_composite_never_covers_more_than_its_length():
    """Two stretches that only touch, one a ten-billionth of a metre past the other's start
    (inside the overlap tolerance, so neither is withheld), add up to slightly more than the
    composite; its coverage is the whole of it, which the drill logs' contract caps at 1
    (Nergui Undur's 2026 core pXRF wrote 1.000000000000007 and the 3-D view refused it)."""

    intervals = pd.DataFrame(
        {"hole_id": "A", "from_m": [0.0, 0.5], "to_m": [0.5 + 1e-10, 1.0], "cu_pct": [1.0, 2.0]}
    )
    assert withheld_intervals(intervals).eq("").all()
    table = composites(intervals, columns=["cu_pct"], length_m=1.0, minimum_coverage=0.5)
    assert table.cu_pct_coverage.tolist() == [1.0]
    assert whole_share(1.000000000000007) == 1.0 and whole_share(0.25) == 0.25


@pytest.mark.parametrize(("start", "end"), [(-2, 0), (0, float("inf")), (4, 3), (2, 2)])
def test_invalid_depths_never_contribute_to_composites(start, end):
    intervals = pd.DataFrame(
        {"hole_id": ["C", "C"], "from_m": [start, 10.0], "to_m": [end, 12.0], "cu_pct": [9.0, 1.0]}
    )
    table = composites(intervals, columns=["cu_pct"], length_m=2.0, minimum_coverage=0.5)
    assert table[["from_m", "to_m"]].to_numpy().tolist() == [[10.0, 12.0]]
    assert table.iloc[0]["cu_pct"] == pytest.approx(1.0)
    assert withheld_intervals(intervals).tolist() == [
        f"invalid depth interval: {float(start):g} to {float(end):g} m",
        "",
    ]


@pytest.mark.parametrize("missing_id", [None, "", "   "])
def test_an_interval_with_no_hole_identity_is_withheld_from_composites(missing_id):
    intervals = pd.DataFrame(
        {
            "hole_id": [missing_id, "D"],
            "from_m": [0.0, 2.0],
            "to_m": [2.0, 4.0],
            "cu_pct": [9.0, 1.0],
        }
    )
    table = composites(intervals, columns=["cu_pct"], length_m=2.0, minimum_coverage=0.5)
    assert table["hole_id"].tolist() == ["D"]
    assert table[["from_m", "to_m"]].to_numpy().tolist() == [[2.0, 4.0]]
    assert withheld_intervals(intervals).tolist() == ["missing hole identity", ""]


def test_string_depths_are_ordered_as_numbers_so_adjacent_intervals_do_not_overlap():
    intervals = pd.DataFrame(
        {"hole_id": ["E", "E"], "from_m": ["2", "10"], "to_m": ["10", "12"], "cu_pct": [1.0, 2.0]}
    )
    table = composites(intervals, columns=["cu_pct"], length_m=12.0, minimum_coverage=0.5)
    assert table.iloc[0]["cu_pct"] == pytest.approx((1.0 * 8 + 2.0 * 2) / 10)
    assert table.iloc[0]["cu_pct_coverage"] == pytest.approx(10 / 12)


def test_coded_spans_join_one_code_and_withhold_two():
    from itertools import permutations

    from mining_pipeline.core.drilling.drillholes import CONFLICT, coded_spans

    rows = [(0.0, 0.7, "GD"), (0.0, 0.7, "SK"), (0.2, 0.9, "GD"), (1.0, 2.0, "SK")]
    for order in permutations(rows):
        assert coded_spans(order) == [
            (0.0, 0.7, CONFLICT),
            (0.7, 0.9, "GD"),
            (1.0, 2.0, "SK"),
        ]
    assert coded_spans([(0.0, 1.0, "A"), (1.0, 2.0, "A"), (2.0, 2.0, "B")]) == [(0.0, 2.0, "A")]
