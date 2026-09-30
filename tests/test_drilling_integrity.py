"""Interval topology and source-qualified collar identity survive historical processing."""

from __future__ import annotations

import json

import pandas as pd
import pytest

from mining_pipeline.core.drilling import drillholes
from mining_pipeline.core.drilling import historical_workings as hw


def _intervals(starts, ends, grades=None):
    return pd.DataFrame(
        {
            "hole_id": "DH-3694-1",
            "from_m": starts,
            "to_m": ends,
            "cu_pct": grades if grades is not None else [1.0] * len(starts),
        }
    )


def _collar(number, *, report="3694", source="map", easting=500000, precedence=1):
    return {
        "hole_number": number,
        "hole_id": f"DH-{report}-{number}" if report else "",
        "report_id": report,
        "label": f"C-{number}",
        "easting": easting,
        "northing": 5400000,
        "position_source": source,
        "source_path": source,
        "precedence": precedence,
    }


def test_unsampled_gap_splits_intercepts_even_with_large_waste_allowance():
    found = drillholes.intercepts(
        _intervals([0, 100], [1, 101]),
        element="cu_pct",
        unit="%",
        cutoff=0.5,
        max_internal_waste_m=200,
    )
    assert [(x.from_m, x.to_m, x.length_m) for x in found] == [(0, 1, 1), (100, 101, 1)]


def test_overlaps_are_withheld_and_reported_while_independent_interval_survives():
    summary = drillholes.metal_summary(
        _intervals([0, 5, 20], [10, 15, 22]), element="cu_pct", unit="%", cutoff=0.5
    )
    assert [(x.from_m, x.to_m, x.length_m) for x in summary.detail] == [(20, 22, 2)]
    assert summary.analysed_length_m == 2
    assert len(summary.interval_issues) == 2
    assert {x["issue"] for x in summary.interval_issues} == {"overlapping interval"}


@pytest.mark.parametrize("start,end", [(-2, 0), (0, float("inf")), (4, 3), (2, 2)])
def test_invalid_depths_never_contribute_to_intercepts_or_coverage(start, end):
    summary = drillholes.metal_summary(
        _intervals([start, 10], [end, 12]), element="cu_pct", unit="%", cutoff=0.5
    )
    assert [(x.from_m, x.to_m) for x in summary.detail] == [(10, 12)]
    assert summary.analysed_length_m == 2
    assert len(summary.interval_issues) == 1


def test_string_depths_are_sorted_numerically_before_compositing():
    found = drillholes.intercepts(
        _intervals(["2", "10"], ["10", "12"], [1, 2]), element="cu_pct", unit="%", cutoff=0.5
    )
    assert len(found) == 1
    assert (found[0].from_m, found[0].to_m, found[0].length_m, found[0].grade) == (2, 12, 10, 1.2)


@pytest.mark.parametrize("missing_id", [None, "", "   "])
def test_missing_hole_identity_is_retained_as_an_issue_not_analysed_coverage(missing_id):
    intervals = _intervals([0, 2], [2, 4])
    intervals.loc[0, "hole_id"] = missing_id
    summary = drillholes.metal_summary(intervals, element="cu_pct", unit="%", cutoff=0.5)
    assert summary.analysed_length_m == 2
    assert [(x.from_m, x.to_m) for x in summary.detail] == [(2, 4)]
    assert summary.interval_issues[0]["issue"] == "missing hole identity"


def test_distinct_nearby_holes_survive_gps_precedence():
    collars = hw._resolve_collars(
        [_collar(1, source="gps", precedence=0), _collar(2, easting=500050)], []
    )
    assert set(collars.hole_number) == {1, 2}


def test_same_number_in_different_reports_is_not_a_duplicate_hole():
    collars = hw._resolve_collars(
        [_collar(1, source="gps", precedence=0), _collar(1, report="9999", easting=500050)], []
    )
    assert set(collars.hole_id) == {"DH-3694-1", "DH-9999-1"}
    assert not collars.duplicate_position.any()


def test_proven_gps_replacement_keeps_both_source_positions():
    collars = hw._resolve_collars(
        [_collar(1, source="gps", precedence=0), _collar(1, easting=500050)], []
    )
    assert len(collars) == 1
    assert collars.iloc[0].easting == 500000
    provenance = json.loads(collars.iloc[0].position_records)
    assert {x["source_path"] for x in provenance} == {"gps", "map"}
    assert {x["easting"] for x in provenance} == {500000, 500050}


def test_unknown_report_does_not_inherit_nearby_hole_identity():
    collars = hw._resolve_collars(
        [_collar(1, report="", source="gps", precedence=0), _collar(1, easting=500050)], []
    )
    assert len(collars) == 2
    assert collars.hole_id.is_unique


def test_conflicting_equal_priority_positions_are_retained_explicitly():
    collars = hw._resolve_collars(
        [
            _collar(1, source="gps1", precedence=0),
            _collar(1, source="gps2", easting=500050, precedence=0),
        ],
        [],
    )
    assert len(collars) == 2
    assert collars.position_status.eq("conflicting_positions").all()


@pytest.mark.parametrize("independent_hole", [True, False])
def test_ambiguous_collar_handoff_preserves_assays_without_choosing_a_position(
    tmp_path, independent_hole
):
    import geopandas as gpd
    from shapely.geometry import LineString, Point

    from mining_pipeline.engine.workflows.drilling_3d import write_drilling_3d

    source = tmp_path / "TEST_Phase11_Historical_Workings_v01.gpkg"
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "hole_id": ["H1", "H1", "H2"],
            "easting": [500000.0, 500050.0, 500100.0],
            "northing": [5400000.0] * 3,
            "elevation_m": [1000.0] * 3,
            "position_basis": ["survey"] * 3,
            "elevation_basis": ["survey"] * 3,
        },
        geometry=[Point(500000, 5400000), Point(500050, 5400000), Point(500100, 5400000)],
        crs=32649,
    )
    if not independent_hole:
        collars = collars.iloc[:2].copy()
    collars.to_file(source, layer="historical_collar")
    intervals = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"hole_id": ["H1", "H2"], "from_m": [0.0, 0.0], "to_m": [2.0, 2.0], "cu_pct": [1.0, 2.0]},
        geometry=[None, None],
        crs=32649,
    )
    for layer in ("historical_sample", "historical_lithology"):
        intervals.to_file(source, layer=layer)
    if independent_hole:
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"hole_id": ["H2"]},
            geometry=[LineString([(500100, 5400000, 1000), (500100, 5400000, 998)])],
            crs=32649,
        ).to_file(source, layer="historical_trace")
    result = write_drilling_3d(tmp_path, tmp_path / "out", data_prefix="TEST", epsg=32649)
    assert (result.placed_samples, result.unplaced_samples) == (
        int(independent_hole),
        2 - int(independent_hole),
    )
    assert len(gpd.read_file(result.geopackage, layer="drill_collar")) == 2 + int(independent_hole)
    assert gpd.read_file(result.geopackage, layer="drill_intercept").hole_id.tolist() == (
        ["H2"] if independent_hole else []
    )
    assert pd.read_csv(result.output_dir / "TEST_Unplaced_Drill_Samples.csv").hole_id.tolist() == (
        ["H1"] if independent_hole else ["H1", "H2"]
    )
    assert set(pd.read_csv(result.output_dir / "TEST_Historical_Drill_Intercepts.csv").hole_id) == {
        "H1",
        "H2",
    }
    doc = json.loads(result.document.read_text(encoding="utf-8"))
    assert doc["sample_geometry"]["ambiguous_holes"] == ["H1"]
