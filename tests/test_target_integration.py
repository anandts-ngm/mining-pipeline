"""The Phase 10 hundred-point matrix: rescaling, assay standing, decisions, risks."""

from __future__ import annotations

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point, Polygon

from mining_pipeline.core.interpretation import target_integration as ti


def test_weights_sum_to_one_hundred():
    assert sum(ti.WEIGHTS.values()) == 100
    assert ti.SCORE_SCHEMA_ID == "target-merit-v2.0"
    assert ti.WEIGHTS == {
        "geology": 15,
        "structure": 15,
        "alteration": 10,
        "geochemistry": 15,
        "assay": 15,
        "field_mineralization": 10,
        "geophysics": 10,
        "remote_sensing": 5,
        "regional_context": 5,
    }


def test_rescaled_clamps_and_handles_gaps():
    assert ti.rescaled(20, 20, 15) == pytest.approx(15.0)
    assert ti.rescaled(10, 20, 15) == pytest.approx(7.5)
    assert ti.rescaled(25, 20, 15) == pytest.approx(15.0)
    assert ti.rescaled(None, 20, 15) == 0.0
    assert ti.rescaled(-3, 20, 15) == 0.0


def test_assay_thresholds_exclude_bounds_and_floors():
    assays = pd.DataFrame(
        {
            "element": ["Cu"] * 25,
            "value_ppm": [float(v) for v in range(1, 24)] + [1e8, 5.0],
            "censored": [False] * 23 + [False, True],
            "over_limit": [False] * 23 + [True, False],
        }
    )
    thresholds = ti.assay_thresholds(assays, minimum_values=20)
    row = thresholds.iloc[0]
    # The over-limit sentinel and the censored bound both stay out of the percentiles.
    assert row["usable"]
    assert row["p95_ppm"] < 24.0


def test_flag_assay_anomalies_lets_over_limit_count_as_p95():
    thresholds = pd.DataFrame(
        [{"element": "Cu", "n_values": 30, "p90_ppm": 100.0, "p95_ppm": 200.0, "usable": True}]
    )
    assays = pd.DataFrame(
        {
            "sample_id": ["S1", "S2", "S3", "S4"],
            "element": ["Cu"] * 4,
            "value_ppm": [50.0, 150.0, 250.0, 10000.0],
            "censored": [False] * 4,
            "over_limit": [False, False, False, True],
        }
    )
    standings = ti.flag_assay_anomalies(assays, thresholds).set_index("sample_id")
    assert standings.loc["S1", "assay_standing"] == "sampled"
    assert standings.loc["S2", "assay_standing"] == "p90"
    assert standings.loc["S3", "assay_standing"] == "p95"
    # An over-limit floor already above the fence is anomalous, not background.
    assert standings.loc["S4", "assay_standing"] == "p95"


def test_soil_geochem_score_uses_best_class_and_reports_no_coverage():
    points = gpd.GeoDataFrame(
        {
            "Cu_class": ["weak", "very_strong"],
            "geometry": [Point(0, 0), Point(1, 1)],
        }
    )
    score, best = ti.soil_geochem_score(points, ("Cu_class",))
    assert best == "very_strong"
    assert score == pytest.approx(ti.WEIGHTS["geochemistry"])
    score, best = ti.soil_geochem_score(points.iloc[:0], ("Cu_class",))
    assert best is None and score == 0.0


def test_remote_sensing_support_earns_limited_merit_only():
    support = gpd.GeoDataFrame(
        {
            "aster_support_class": ["Low", "Moderate"],
            "geometry": [Point(0, 0), Point(1, 1)],
        }
    )

    score, best = ti.remote_support_score(support)

    assert best == "Moderate"
    assert score == pytest.approx(ti.WEIGHTS["remote_sensing"] * 0.7)


def test_decisions_follow_the_methodology_conjuncts():
    assert ti.decide(80.0, 4, True) == "GO"
    # target-merit-v2.0 makes the class and decision boundary exhaustive at exactly 75.
    assert ti.decide(75.0, 4, True) == "GO"
    # A high score without three independent evidence types degrades, never silently passes.
    assert ti.decide(80.0, 2, True) == "CONDITIONAL_GO"
    assert ti.decide(80.0, 4, False) == "CONDITIONAL_GO"
    assert ti.decide(60.0, 4, True) == "CONDITIONAL_GO"
    assert ti.decide(30.0, 3, True) == "HOLD"
    assert ti.decide(80.0, 4, True, minimum_coverage=False) == "DATA_GAP"
    assert ti.decide(80.0, 4, True, analytical_or_geophysical=False) == "CONDITIONAL_GO"
    assert ti.classify(75.0) == "A"
    assert ti.classify(50.0) == "B"
    assert ti.classify(25.0) == "C"
    assert ti.classify(24.9) == "D"


def test_recommended_work_ladder():
    go_row = pd.Series(
        {
            "decision": "GO",
            "trench_candidate_inside": True,
            "corridor_open_inside": True,
            "alteration_score": 6.0,
        }
    )
    kinds = ti.recommended_work(go_row)
    assert kinds[0] == "TRENCH"
    assert "IP_RESISTIVITY" in kinds and "SCOUT_DRILL_REVIEW" in kinds
    no_go = pd.Series({"decision": "NO_GO"})
    assert ti.recommended_work(no_go) == ("NO_GO",)
    conditional = pd.Series(
        {
            "decision": "CONDITIONAL_GO",
            "trench_candidate_inside": False,
            "corridor_open_inside": False,
            "alteration_score": 0.0,
        }
    )
    assert "DETAILED_MAPPING" in ti.recommended_work(conditional)


def test_assay_score_requires_a_real_standing():
    inside = gpd.GeoDataFrame({"geometry": [Point(0, 0)]})
    score, basis = ti.assay_score(inside)
    assert score == 0.0 and "no laboratory assay data" in basis
    inside = gpd.GeoDataFrame({"assay_standing": [None], "geometry": [Point(0, 0)]})
    score, basis = ti.assay_score(inside)
    assert score == 0.0 and "none carries a laboratory assay row" in basis
    inside = gpd.GeoDataFrame({"assay_standing": ["sampled"], "geometry": [Point(0, 0)]})
    score, _ = ti.assay_score(inside)
    assert score == ti.WEIGHTS["assay"] * 0.2


def test_risk_rows_name_what_is_actually_missing():
    row = pd.Series(
        {
            "target_id": "BUD-TGT-0001",
            "samples_inside": 3,
            "assayed_samples_inside": 0,
            "best_soil_class": None,
            "remote_sensing_score": 0.0,
            "alteration_score": 5.0,
        }
    )
    risks = {r["risk_type"] for r in ti.risk_rows(row)}
    assert "sparse_assay_data" in risks
    assert "no_soil_coverage" in risks
    assert "remote_sensing_unverified" in risks
    assert "alteration_unmapped" not in risks
    # The third dimension is always still owed at this stage.
    assert "no_trench_data" in risks


def test_provisional_geophysics_is_a_named_non_scoring_risk():
    row = pd.Series(
        {
            "target_id": "BUD-TGT-0001",
            "assayed_samples_inside": 1,
            "best_soil_class": "moderate",
            "remote_sensing_score": 1.0,
            "alteration_score": 1.0,
            "geophysics_score": 0.0,
            "tmi_support_points": 10,
            "ddip_support_cells": 5,
        }
    )

    risks = {risk["risk_type"] for risk in ti.risk_rows(row)}

    assert "provisional_geophysics" in risks
    assert "no_ground_geophysics" not in risks


def test_points_within_partitions_by_target():
    targets = gpd.GeoDataFrame({"geometry": [Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])]})
    points = gpd.GeoDataFrame({"geometry": [Point(5, 5), Point(50, 50)]})
    inside = ti.points_within(targets, points)
    assert len(inside) == 1 and len(inside[0]) == 1
