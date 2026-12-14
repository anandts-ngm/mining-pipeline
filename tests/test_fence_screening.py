"""One verdict against a fence, whoever gives it (``verdicts.screen``).

The verdict was written five times, and two of the copies read an over-range result's ceiling as
its value, so a ceiling at or below the fence said "not above" of a result whose true value may
lie on either side. Each caller is run over one table of counterexamples here.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

FENCE = 10.0

#: (case, value, censored, limit, over range, verdict by the laboratory rule)
CASES = [
    ("measured above", 20.0, False, np.nan, False, True),
    ("measured at the fence", 10.0, False, np.nan, False, False),
    ("measured below", 5.0, False, np.nan, False, False),
    ("over range, ceiling above", 50.0, False, np.nan, True, True),
    # Over range is a strict qualifier: the true value exceeds its ceiling, so a ceiling at
    # the fence is above it (CHEM-12).
    ("over range, ceiling at the fence", 10.0, False, np.nan, True, True),
    ("over range, ceiling below", 8.0, False, np.nan, True, None),
    ("below a limit under the fence", np.nan, True, 2.0, False, False),
    ("below a limit at the fence", np.nan, True, 10.0, False, False),
    ("below a limit above the fence", np.nan, True, 20.0, False, None),
    ("below an unrecorded limit", np.nan, True, np.nan, False, None),
    ("never read", np.nan, False, np.nan, False, None),
]
EXPECTED = [case[-1] for case in CASES]


def _table() -> pd.DataFrame:
    return pd.DataFrame(
        CASES, columns=["case", "value_ppm", "censored", "limit_ppm", "over_range", "expected"]
    )


def _states(verdicts) -> list[bool | None]:
    return [None if pd.isna(value) else bool(value) for value in verdicts]


def test_the_rule_itself():
    from mining_pipeline.core.geochemistry.verdicts import screen

    table = _table()
    verdict = screen(
        table.value_ppm,
        FENCE,
        censored=table.censored,
        limits=table.limit_ppm,
        over_range=table.over_range,
    )
    assert str(verdict.dtype) == "boolean"
    assert _states(verdict) == EXPECTED
    # Without a fence nothing is judged.
    nothing = screen(table.value_ppm, None, censored=table.censored, limits=table.limit_ppm)
    assert nothing.isna().all()
    unfenced = screen(table.value_ppm, np.full(len(table), np.nan), censored=table.censored)
    assert unfenced.isna().all()
    # With results below detection left unjudged, only they change.
    held = screen(
        table.value_ppm,
        FENCE,
        censored=table.censored,
        limits=table.limit_ppm,
        over_range=table.over_range,
        below_limit_judged=False,
    )
    assert _states(held) == [
        None if c else e for c, e in zip(table.censored, EXPECTED, strict=True)
    ]


def test_the_laboratory_runs_verdicts():
    from mining_pipeline.core.geochemistry.assay_populations import screen_results

    table = _table()
    observations = pd.DataFrame(
        {
            "element": "Cu",
            "method": "IC40A",
            "value_ppm": table.value_ppm,
            "censored": table.censored,
            "detection_limit_ppm": table.limit_ppm,
            "over_limit": table.over_range,
        }
    )
    fences = pd.DataFrame({"element": ["Cu"], "method": ["IC40A"], "threshold_ppm": [FENCE]})
    assert _states(screen_results(observations, fences)) == EXPECTED


def test_the_drill_readings_verdicts():
    from mining_pipeline.core.drilling.deposit_check import judge_readings

    table = _table()
    readings = pd.DataFrame(
        {
            "hole_id": "DH1",
            "element": "Cu",
            "value_ppm": table.value_ppm,
            "censored": table.censored,
            "detection_limit_ppm": table.limit_ppm,
            "over_limit": table.over_range,
        }
    )
    fences = pd.DataFrame({"element": ["Cu"], "fence_ppm": [FENCE]})
    judged = judge_readings(readings, fences, "core")
    assert _states(judged.anomalous) == EXPECTED
    # Readings that record no over-range column are judged as measured, as before.
    plain = judge_readings(readings.drop(columns="over_limit"), fences, "core")
    measured = [
        (value > FENCE) if over else expected
        for value, over, expected in zip(table.value_ppm, table.over_range, EXPECTED, strict=True)
    ]
    assert _states(plain.anomalous) == measured


def test_the_deposit_scorings_verdicts():
    from mining_pipeline.core.interpretation import deposit_sources

    table = _table()
    values = pd.DataFrame(
        {
            "sample_id": [f"S{n}" for n in range(len(table))],
            "easting": np.arange(len(table), dtype=float),
            "northing": 0.0,
            "element": "Cu",
            "value_ppm": table.value_ppm,
            "censored": table.censored,
            "limit_ppm": table.limit_ppm,
            "over_range": table.over_range,
            "anomalous": pd.array([None] * len(table), dtype="boolean"),
        }
    )
    fences = pd.DataFrame(
        {"element": ["Cu"], "method": ["IC40A"], "threshold_ppm": [FENCE], "reason": [""]}
    )
    cuts = {"fallback_minimum_results": 20, "fallback_percentile": 95.0}
    judged = deposit_sources.judged_samples([("assay/soil", values, fences)], cuts)
    assert judged.fence_rule.unique().tolist() == ["run"]
    assert _states(judged.anomalous) == EXPECTED


def test_the_indicator_the_surfaces_krige():
    from mining_pipeline.core.geostatistics import censored_indicator

    table = _table()
    indicator = censored_indicator(
        table.value_ppm.to_numpy(float),
        FENCE,
        detection_limits=table.limit_ppm.to_numpy(float),
        censored=table.censored.to_numpy(bool),
        over_range=table.over_range.to_numpy(bool),
    )
    assert [None if np.isnan(v) else bool(v) for v in indicator] == EXPECTED
    assert indicator.dtype == float


@pytest.mark.parametrize("below_limit_judged", [False, True])
def test_the_pxrf_runs_verdicts(below_limit_judged):
    """A pXRF reading is never over range. Its samples below detection are unjudged by the pXRF
    rule of record; the laboratory rule, a change of method the owner has not taken, would judge
    those under a recorded limit at or below the fence not above it."""

    from mining_pipeline.core.geochemistry.pxrf_campaign.workflow import screen_samples

    table = _table()[~_table().over_range].reset_index(drop=True)
    background = 1.0 + np.arange(40) % 5
    samples = pd.DataFrame(
        {
            "sample_id": [f"S{n}" for n in range(len(table) + len(background))],
            "Cu_ppm": np.r_[table.value_ppm, background],
            "Cu_raw": np.r_[np.where(table.censored, "<LOD", "value"), ["value"] * 40],
            "Cu_detection_limit_ppm": np.r_[table.limit_ppm, np.full(40, np.nan)],
        }
    )
    samples.loc[table.index[table.case.eq("never read")], "Cu_raw"] = None
    (row,) = screen_samples(
        samples, ("Cu",), "soil", below_limit_judged=below_limit_judged
    ).to_dict("records")
    fence = row["threshold_ppm"]
    assert fence is not None and 5.0 < fence < 20.0
    verdict = _states(samples.Cu_anomalous[: len(table)])
    expected = []
    for value, censored, limit in zip(
        table.value_ppm.to_numpy(float),
        table.censored.to_numpy(bool),
        table.limit_ppm.to_numpy(float),
        strict=True,
    ):
        if censored:
            known = below_limit_judged and bool(limit <= fence)
            expected.append(False if known else None)
        elif np.isnan(value):
            expected.append(None)
        else:
            expected.append(bool(value > fence))
    assert verdict == expected
