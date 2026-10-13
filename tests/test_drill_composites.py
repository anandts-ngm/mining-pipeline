import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.drillholes import composites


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
