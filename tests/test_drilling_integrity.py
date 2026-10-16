"""Source-qualified collar identity survives historical processing."""

from __future__ import annotations

import json

from mining_pipeline.core.drilling import historical_workings as hw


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
