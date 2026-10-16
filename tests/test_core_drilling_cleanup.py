"""Hole directions, rig envelopes and collar records keep their meaning."""

from __future__ import annotations

import math

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point

from mining_pipeline.core.drilling import historical_workings as hw
from mining_pipeline.core.drilling.contracts import Rig
from mining_pipeline.core.drilling.planning import directions


def test_rig_envelope_uses_rope_and_downhole_length():
    rig = Rig("rig", {"HQ": 800, "NQ": 1300}, 1200)
    assert rig.limit("NQ") == 1200
    assert rig.accepts("HQ", 45, 800)
    assert not rig.accepts("NQ", 60, 1250)
    assert not rig.accepts("HQ", 40, 200)
    assert not rig.accepts("UNKNOWN", 60, 200)
    np.testing.assert_allclose(directions(90, 60) * 200, [100, 0, -np.sqrt(3) * 100], atol=1e-9)


@pytest.mark.parametrize(
    ("inclination", "azimuth", "expected"),
    [
        (90.0, 0.0, (0.0, 0.0, -100.0)),
        (45.0, 90.0, (100 / math.sqrt(2), 0.0, -100 / math.sqrt(2))),
        (math.degrees(math.atan2(4, 3)), 0.0, (0.0, 60.0, -80.0)),
        (0.0, 180.0, (0.0, -100.0, 0.0)),
        (60.0, 270.0, (-50.0, 0.0, -100 * math.sqrt(3) / 2)),
    ],
)
def test_hole_directions_match_analytical_geometry(inclination, azimuth, expected):
    np.testing.assert_allclose(directions(azimuth, inclination) * 100.0, expected, atol=1e-9)


def test_waypoint_and_digitised_collars_keep_their_precedence_and_basis(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    package = raw / "1982_report.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "Name": ["C-7", "C-8", "no number"],
            "REPORT": [3694, 3694, 3694],
            "Descript": ["57.6", None, None],
            "Depth": [None, "41,5", None],
            "Comment": ["casing found", None, None],
            "Elevation": [1001.5, 1002.5, None],
            "Year": [2026, 2026.5, None],
        },
        geometry=[Point(500010, 5400000), Point(500100, 5400000), Point(500200, 5400000)],
        crs=32649,
    ).to_file(package, layer="old_well_waypoint")
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "SAMPLE_ID": ["C7", None, "C9"],
            "hole_id": [None, "DH-3694-12", None],
            "Name": [None, None, "ignored"],
            "report": [3694, 3694, None],
            "Depth": ["74.0", None, "x"],
            "Area": ["Sant", None, "Kheseg"],
            "Year": [1982, 1982.7, 1983.6],
        },
        geometry=[Point(500000, 5400000, 990.0), Point(500300, 5400000), Point(500400, 5400000)],
        crs=32649,
    ).to_file(package, layer="3694_wells")
    captured: list[dict] = []
    resolve = hw._resolve_collars

    def spy(rows, notes):
        captured.extend(rows)
        return resolve(rows, notes)

    monkeypatch.setattr(hw, "_resolve_collars", spy)
    support = hw.build_historical_workings(
        [raw], tmp_path / "out", data_prefix="T", target_epsg=32649
    )
    assert support is not None
    provenance = [
        "source_crs",
        "source_crs_basis",
        "source_x",
        "source_y",
        "source_z",
        "source_geometry_wkb",
        "source_attributes",
        "vertical_reference",
        "position_uncertainty_m",
        "scientific_role",
        "scientific_contract_fingerprint",
        "source_scientific_contract_fingerprint",
        "normalization_source_id",
        "normalization_record",
    ]
    columns = [
        "hole_number",
        "hole_id",
        "report_id",
        "label",
        "easting",
        "northing",
        "elevation_m",
        "depth_map_m",
        "area_map",
        "year",
        "position_basis",
        "position_source",
        "source_path",
        "source_layer",
        "source_record",
        "source_sha256",
        *provenance,
        "field_comment",
        "precedence",
    ]
    assert all(list(row) == columns for row in captured)
    pinned = [
        {
            key: row[key]
            for key in columns
            if key not in {"source_path", "source_sha256", *provenance}
        }
        for row in captured
    ]
    waypoint = {
        "report_id": 3694.0,
        "area_map": "",
        "position_source": "1982_report.gpkg:old_well_waypoint",
        "source_layer": "old_well_waypoint",
        "precedence": 0,
    }
    digitised = {
        "position_basis": "digitised from the georeferenced report map",
        "position_source": "1982_report.gpkg:3694_wells",
        "source_layer": "3694_wells",
        "field_comment": "",
        "precedence": 1,
    }
    expected = [
        {
            **waypoint,
            "hole_number": 7,
            "hole_id": "C-7",
            "label": "C-7",
            "easting": 500010.0,
            "northing": 5400000.0,
            "elevation_m": 1001.5,
            "depth_map_m": 57.6,
            "year": 2026,
            "position_basis": "2026 GPS waypoint at the historical collar",
            "source_record": 1,
            "field_comment": "casing found",
        },
        {
            **waypoint,
            "hole_number": 8,
            "hole_id": "C-8",
            "label": "C-8",
            "easting": 500100.0,
            "northing": 5400000.0,
            "elevation_m": 1002.5,
            "depth_map_m": 41.5,
            "year": None,
            "position_basis": "GPS waypoint at the historical collar",
            "source_record": 2,
            "field_comment": "nan",
        },
        {
            **digitised,
            "hole_number": 7,
            "report_id": 3694.0,
            "label": "C7",
            "easting": 500000.0,
            "northing": 5400000.0,
            "elevation_m": 990.0,
            "depth_map_m": 74.0,
            "area_map": "Sant",
            "year": 1982,
            "source_record": 1,
        },
        {
            **digitised,
            "hole_number": 9,
            "report_id": None,
            "label": "C9",
            "easting": 500400.0,
            "northing": 5400000.0,
            "elevation_m": None,
            "depth_map_m": None,
            "area_map": "Kheseg",
            "year": 1983,
            "source_record": 3,
        },
    ]
    assert [pd.isna(row.pop("hole_id")) for row in pinned[2:]] == [True, True]
    assert pinned == expected
    assert [item["kind"] for item in support.sources if "features" in item] == [
        "GPS waypoints",
        "digitised collars",
    ]
