"""The systematic-grid math: geometry reconstruction, percentile classing, corridors."""

from __future__ import annotations

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point, Polygon

from mining_pipeline.core.geochemistry import assay_lab, soil_grid
from mining_pipeline.phases.phase09_soil_grid import _verdict_decision


@pytest.mark.parametrize("ambiguous_pair", [False, True])
def test_duplicate_pairing_only_requires_uniqueness_for_referenced_assays(ambiguous_pair):
    assays = pd.DataFrame(
        {
            "sample_id": ["BK26-020S", "BK26-020-1S", "unrelated", "unrelated"],
            "element": ["Cu"] * 4,
            "analyte": ["Cu"] * 4,
            "value_ppm": [10, 12, 30, 40],
            "censored": [False] * 4,
            "not_analysed": [False] * 4,
            "over_limit": [False] * 4,
        }
    )
    key = pd.DataFrame({"sample_id": ["BK26-020-1S"], "kind": ["field_duplicate"]})
    if ambiguous_pair:
        assays.loc[2, "sample_id"] = "BK26-020S"
        with pytest.raises(ValueError, match="BK26-020S"):
            soil_grid.duplicate_pairs(key, assays)
    else:
        result = soil_grid.duplicate_pairs(key, assays)
        assert result[["original_ppm", "duplicate_ppm"]].values.tolist() == [[10, 12]]


def _station_points(
    *, lines: int = 3, stations: int = 10, line_sep: float = 100.0, station_sep: float = 25.0
) -> gpd.GeoDataFrame:
    rows = []
    for line in range(lines):
        for station in range(stations):
            rows.append(
                {
                    "sample_id": f"BK26-{line * stations + station + 1:03d}S",
                    "line_id": f"L{line + 1}",
                    "control_kind": "unknown",
                    "geometry": Point(station * station_sep, line * line_sep),
                }
            )
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows, geometry="geometry", crs="EPSG:32647"
    )


def test_grid_series_keeps_the_single_s_series_and_drops_the_ss_batch():
    journal = pd.DataFrame(
        {
            "sample_id": ["BK26-001S", "BK26-010-1S", "BK26-227SS", "BK26-230-1SS", "BK26-071RC"],
        }
    )
    kept = soil_grid.grid_series(journal)["sample_id"].tolist()
    assert kept == ["BK26-001S", "BK26-010-1S"]


def test_executed_grid_recovers_spacing_separation_and_design():
    grid = soil_grid.executed_grid(_station_points())
    assert grid.line_count == 3
    assert grid.station_count == 30
    assert grid.median_station_spacing_m == pytest.approx(25.0)
    assert grid.median_line_separation_m == pytest.approx(100.0)
    # 100 m lines x 25 m stations is exactly the methodology's target design.
    assert grid.grid_type == "target"
    assert grid.extent.geometry.iloc[0].contains(Point(100.0, 100.0))


def test_executed_grid_refuses_a_grid_with_no_located_station():
    empty = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": [], "geometry": []}, geometry="geometry"
    )
    with pytest.raises(ValueError, match="no located station"):
        soil_grid.executed_grid(empty)


def test_percentile_thresholds_exclude_censored_and_starved_elements():
    values = list(np.arange(1.0, 101.0))
    tidy = pd.DataFrame(
        {
            "element": ["Cu"] * 100 + ["Ag"] * 100 + ["Au"] * 3,
            "value_ppm": values + [2.0] * 100 + [0.1, 0.2, 0.3],
            "censored": [False] * 100 + [True] * 100 + [False] * 3,
        }
    )
    thresholds = soil_grid.percentile_thresholds(tidy, elements=("Cu", "Ag", "Au"))
    by_element = thresholds.set_index("element")
    assert by_element.loc["Cu", "usable"]
    assert by_element.loc["Cu", "p75_ppm"] == pytest.approx(75.25)
    # A wall of <2 ppm silver must not manufacture thresholds out of the detection limit.
    assert not by_element.loc["Ag", "usable"]
    assert not by_element.loc["Au", "usable"]


def test_classify_percentiles_leaves_unmeasured_stations_null():
    thresholds = pd.DataFrame(
        [
            {
                "element": "Cu",
                "n_values": 100,
                "p75_ppm": 75.0,
                "p90_ppm": 90.0,
                "p95_ppm": 95.0,
                "p98_ppm": 98.0,
                "usable": True,
            }
        ]
    )
    wide = pd.DataFrame({"Cu_ppm": [10.0, 80.0, 92.0, 96.0, 99.0, None]})
    classified = soil_grid.classify_percentiles(wide, thresholds)
    assert classified["Cu_class"].tolist() == [
        "background",
        "weak",
        "moderate",
        "strong",
        "very_strong",
        None,
    ]


def test_corridors_cluster_adjacent_anomalies_and_report_openness():
    points = _station_points()
    points["Cu_class"] = "background"
    # Four adjacent anomalous stations at the east end of line 1: one corridor, open east.
    points.loc[
        points["sample_id"].isin(["BK26-007S", "BK26-008S", "BK26-009S", "BK26-010S"]), "Cu_class"
    ] = "strong"
    # One isolated hot station elsewhere: below the multi-sample bar, no corridor.
    points.loc[points["sample_id"] == "BK26-021S", "Cu_class"] = "very_strong"
    grid = soil_grid.executed_grid(points)
    corridors = soil_grid.anomaly_corridors(points, ("Cu_class",), buffer_m=50.0, minimum_samples=3)
    assert len(corridors) == 1
    corridor = corridors.iloc[0]
    assert corridor["sample_count"] == 4
    assert corridor["element_suite"] == "Cu"
    assert corridor["max_class"] == "strong"
    flagged = soil_grid.open_directions(corridors, grid.extent, edge_m=60.0)
    assert bool(flagged.iloc[0]["open_east"])
    assert not bool(flagged.iloc[0]["open_west"])


def test_infill_recommends_the_next_tighter_design_for_open_corridors():
    corridors = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "corridor_id": "COR-01",
                "element_suite": "Cu, As",
                "max_class": "strong",
                "sample_count": 6,
                "open_north": False,
                "open_south": False,
                "open_east": True,
                "open_west": False,
                "geometry": Polygon([(0, 0), (1, 0), (1, 1), (0, 1)]),
            },
            {
                "corridor_id": "COR-02",
                "element_suite": "Pb",
                "max_class": "moderate",
                "sample_count": 6,
                "open_north": False,
                "open_south": False,
                "open_east": False,
                "open_west": False,
                "geometry": Polygon([(5, 5), (6, 5), (6, 6), (5, 6)]),
            },
        ],
        geometry="geometry",
    )
    plan = soil_grid.infill_recommendations(corridors, current_grid_type="target")
    assert "infill" in plan.iloc[0]["recommendation"]
    assert plan.iloc[1]["recommendation"] == "geological review before densifying"


def test_updated_ranking_distinguishes_upgrade_hold_and_downgrade():
    prospects = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "candidate_id": "A",
                "rank": 1,
                "max_score": 90.0,
                "geometry": Polygon([(-10, -10), (110, -10), (110, 60), (-10, 60)]),
            },
            {
                "candidate_id": "B",
                "rank": 2,
                "max_score": 80.0,
                "geometry": Polygon([(500, 500), (600, 500), (600, 600), (500, 600)]),
            },
            {
                "candidate_id": "C",
                "rank": 3,
                "max_score": 70.0,
                "geometry": Polygon([(-10, 140), (110, 140), (110, 260), (-10, 260)]),
            },
        ],
        geometry="geometry",
        crs="EPSG:32647",
    )
    points = _station_points()
    points["Cu_class"] = "background"
    points["As_class"] = "background"
    inside_a = points["sample_id"].isin(["BK26-001S", "BK26-002S", "BK26-003S"])
    points.loc[inside_a, ["Cu_class", "As_class"]] = "very_strong"
    corridors = soil_grid.anomaly_corridors(
        points, ("Cu_class", "As_class"), buffer_m=30.0, minimum_samples=2
    )
    corridors = soil_grid.open_directions(
        corridors, soil_grid.executed_grid(points).extent, edge_m=40.0
    )
    ranked = soil_grid.updated_ranking(
        prospects, points, corridors, ("Cu_class", "As_class")
    ).set_index("candidate_id")
    assert ranked.loc["A", "decision"] == "UPGRADE"
    # No station ever landed in B: absence of data is HOLD, never DOWNGRADE.
    assert ranked.loc["B", "decision"] == "HOLD"
    assert ranked.loc["C", "decision"] == "DOWNGRADE"
    assert ranked.loc["A", "updated_rank"] == 1


def test_updated_ranking_holds_when_points_exist_but_no_analyte_class_is_usable():
    prospects = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "candidate_id": "A",
                "geometry": Polygon([(-10, -10), (110, -10), (110, 60), (-10, 60)]),
            }
        ],
        geometry="geometry",
        crs="EPSG:32647",
    )
    points = _station_points()
    corridors = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=points.crs)  # ty: ignore[no-matching-overload]

    ranked = soil_grid.updated_ranking(prospects, points, corridors, ()).iloc[0]

    assert ranked["samples_inside"] == 5
    assert ranked["best_class"] is None
    assert ranked["soil_geochem_score"] == 0
    assert ranked["decision"] == "HOLD"


def test_adverse_laboratory_verdicts_never_resolve_to_pass():
    from mining_pipeline.core.qaqc import Decision

    decision, note = _verdict_decision(
        pd.DataFrame({"verdict": ["PASS", "WARNING", "INVESTIGATE"]}),
        "verdict",
        adverse=("WARNING", "INVESTIGATE"),
        absent="none",
    )

    assert decision is Decision.PENDING
    assert "2 adverse row(s)" in note


def _certificate(job: str, sample_id: str, value: float) -> assay_lab.SgsCertificate:
    analyte = assay_lab.Analyte(
        name="Cu",
        element="Cu",
        variant="Cu",
        method="IC40A",
        unit="PPM",
        lower_detection_ppm=1.0,
        upper_detection_ppm=10000.0,
    )
    results = pd.DataFrame(
        [
            {
                "sample_id": sample_id,
                "analyte": "Cu",
                "element": "Cu",
                "method": "IC40A",
                "value_ppm": value,
                "censored": False,
                "over_limit": False,
                "not_analysed": False,
            }
        ]
    )
    from pathlib import Path

    return assay_lab.SgsCertificate(
        source=Path(f"{job}.CSV"),
        job=job,
        batch=job,
        received=None,
        reported=None,
        analytes=(analyte,),
        results=results,
    )


def test_combine_certificates_merges_jobs_and_refuses_contradictions():
    combined = assay_lab.combine_certificates(
        [_certificate("UB1", "BK26-001S", 10.0), _certificate("UB2", "BK26-002S", 20.0)]
    )
    assert combined.job == "UB1 + UB2"
    assert sorted(combined.results["sample_id"]) == ["BK26-001S", "BK26-002S"]
    with pytest.raises(assay_lab.AssayLabError, match="conflicting results"):
        assay_lab.combine_certificates(
            [_certificate("UB1", "BK26-001S", 10.0), _certificate("UB2", "BK26-001S", 99.0)]
        )


def test_grid_series_takes_the_pattern_its_campaign_codes_the_grid_with():
    """Nergui Undur codes its systematic 100 x 100 m grid ``NU26-1-SS``.

    Under the default that reads as Buduunkhad's orientation batch and the grid disappears,
    which is a statement about the naming and not about the ground.
    """

    journal = pd.DataFrame(
        {"sample_id": ["NU26-1-SS", "NU-26-77-SS", "NU26-12-1-SS", "NU26-85-RC", "NU26-1"]}
    )

    kept = soil_grid.grid_series(journal, pattern=r"^[A-Za-z]+\d*-\d+(?:-\d+)?-SS$")[
        "sample_id"
    ].tolist()

    assert kept == ["NU26-1-SS", "NU-26-77-SS", "NU26-12-1-SS"]
    # The default still belongs to the campaign it was written for.
    assert soil_grid.grid_series(journal)["sample_id"].tolist() == []


def test_an_area_with_no_certificate_reports_a_gap_rather_than_crashing():
    """Kheseg Uul's assays were submitted and not yet issued; Zuun has none at all.

    The empty tables were built from column names alone, which gives every column object
    dtype - and `tidy[tidy["routine"]]` on an empty object Series is read by pandas as a list
    of column labels rather than a boolean mask, returning a frame with no columns. Phase 09
    then died on a missing 'censored' instead of reporting that no assays had arrived.
    """

    wide, tidy = soil_grid.validate_assays(None, set())

    assert list(tidy.columns) == ["sample_id", "element", "value_ppm", "censored", "routine"]
    assert tidy["routine"].dtype == bool and tidy["censored"].dtype == bool
    routine = tidy[tidy["routine"]]
    assert list(routine.columns) == list(tidy.columns)

    thresholds = soil_grid.percentile_thresholds(routine, elements=("Cu", "Pb"))

    assert list(thresholds["element"]) == ["Cu", "Pb"]
    assert not thresholds["usable"].any()
    assert thresholds["n_values"].eq(0).all()


def test_an_area_with_no_anomalous_sample_returns_typed_empty_corridors():
    """`element_suite.str.contains(',')` is asked of this frame, and `[]` is float64."""

    import geopandas as gpd

    points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"sample_id": [], "Cu_class": []},
        geometry=gpd.GeoSeries(dtype="geometry"),
        crs="EPSG:32649",
    )

    corridors = soil_grid.anomaly_corridors(points, class_columns=("Cu_class",), buffer_m=100.0)

    assert len(corridors) == 0
    assert corridors["element_suite"].dtype == object
    # The operation the caller actually performs must not raise on the empty frame.
    assert corridors["element_suite"].str.contains(",").sum() == 0
