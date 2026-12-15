"""Structural measurements read under their declared conventions, and the statistics of their
orientations checked against answers known in advance."""

from __future__ import annotations

import math
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError
from shapely.geometry import LineString, Point

from mining_pipeline.core.geology import orientation_statistics as stats
from mining_pipeline.core.geology import structures

EPSG = 32647
X0, Y0 = 274_000.0, 5_013_000.0


def _points(path: Path, rows: list[dict], *, layer: str = "observation", crs=EPSG) -> Path:
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.DataFrame(rows).drop(columns="xy"),
        geometry=[Point(*row["xy"]) for row in rows],
        crs=crs,
    ).to_file(path, layer=layer)
    return path


def _layer(path: Path, **overrides) -> dict:
    return {
        "title": "Field attitudes",
        "path": str(path),
        "layer": "observation",
        "convention": "dip_direction",
        "azimuth_reference": "grid",
        "dip": "dip",
        "dip_direction": "dip_dir",
        "strike": "strike",
        "identifier": "obs_id",
        "type": {"field": "kind", "values": {"bedding": ["Bedding", "S0"], "fault": ["Fault"]}},
    } | overrides


def _spec(*measurements, traces=()) -> structures.StructureSpec:
    return structures.StructureSpec.model_validate(
        {"project": "Test", "measurements": list(measurements), "traces": list(traces)}
    )


def test_attitudes_become_grid_dip_direction_and_dip_and_bad_rows_are_set_aside(tmp_path):
    rows = [
        # Strike written left-handed and right-handed: only the strike line is checked.
        {"obs_id": "A1", "kind": "Bedding", "strike": 270.0, "dip_dir": "0", "dip": 50.0, "xy": (X0, Y0)},
        {"obs_id": "A2", "kind": "S0", "strike": 90.0, "dip_dir": "000", "dip": 40.0, "xy": (X0 + 10, Y0)},
        {"obs_id": "A3", "kind": "Fault", "strike": None, "dip_dir": "135", "dip": 80.0, "xy": (X0 + 20, Y0)},
        # The strike is written as the dip direction turned 180 degrees (Nudengiin Khar's
        # NK26-022, NK26-060 and NK26-090-1): its own check.
        {"obs_id": "B1", "kind": "Bedding", "strike": 275.0, "dip_dir": "95", "dip": 70.0, "xy": (X0 + 30, Y0)},
        # A dip beyond 90 with no strike to read it against cannot be recovered.
        {"obs_id": "B2", "kind": "Bedding", "strike": None, "dip_dir": "55", "dip": 325.0, "xy": (X0 + 40, Y0)},
        {"obs_id": "B3", "kind": "Fault", "strike": None, "dip_dir": "None", "dip": 60.0, "xy": (X0 + 50, Y0)},
        # 30 degrees off perpendicular: one of the two numbers is wrong (NK26-054).
        {"obs_id": "B4", "kind": "Bedding", "strike": 300.0, "dip_dir": "60", "dip": 85.0, "xy": (X0 + 60, Y0)},
        # The dip and the strike entered in each other's fields (NK26-304-1): 325 is the strike
        # of a plane dipping towards 055 and 80 its dip, so the row is read swapped.
        {"obs_id": "S1", "kind": "Fault", "strike": 80.0, "dip_dir": "55", "dip": 325.0, "xy": (X0 + 70, Y0)},
        # A row naming no structure is counted, not read: with no attitude it is a station, with
        # one an attitude without a type.
        {"obs_id": "C1", "kind": "--- PLANAR (S) ---", "strike": None, "dip_dir": None, "dip": None, "xy": (X0, Y0 + 5)},
        {"obs_id": "C2", "kind": None, "strike": 300.0, "dip_dir": "230", "dip": 90.0, "xy": (X0, Y0 + 10)},
        {"obs_id": "C3", "kind": None, "strike": None, "dip_dir": None, "dip": None, "xy": (X0, Y0 + 15)},
    ]  # fmt: skip
    path = _points(tmp_path / "field.gpkg", rows)

    read = structures.read_measurements(_spec(_layer(path)), tmp_path, EPSG)

    kept = read.frame.set_index("identifier")
    assert list(kept.index) == ["A1", "A2", "A3", "S1"]
    assert list(kept["type"]) == ["bedding", "bedding", "fault", "fault"]
    assert list(kept["source_type"]) == ["Bedding", "S0", "Fault", "Fault"]
    assert kept.loc["A1", "dip_direction_deg"] == 0.0 and kept.loc["A1", "strike_deg"] == 270.0
    assert kept.loc["A3", "dip_direction_deg"] == 135.0 and kept.loc["A3", "dip_deg"] == 80.0
    assert kept.loc["A2", "recorded_dip_direction"] == "000"
    assert (kept.loc["S1", "dip_direction_deg"], kept.loc["S1", "dip_deg"]) == (55.0, 80.0)
    assert kept.loc["S1", "recorded_dip"] == "325.0"
    assert kept.loc["S1", "field_correction"] == structures.SWAPPED
    assert set(kept.loc[["A1", "A2", "A3"], "field_correction"]) == {""}
    assert set(kept["merged_rows"]) == {1}
    assert list(kept["source_row"]) == [1, 2, 3, 8]
    assert set(kept["source_file"]) == {str(path)}
    reasons = read.set_aside.set_index("identifier")["reason"]
    assert reasons["B1"] == "strike 275 is the dip direction 95 turned 180 degrees"
    assert reasons["B2"] == "dip 325 outside 0-90 degrees"
    assert reasons["B3"] == "no dip direction"
    assert reasons["B4"] == "strike 300 is 30 degrees from perpendicular to the dip direction 60"
    checks = read.set_aside.set_index("identifier")["check"]
    assert checks.to_dict() == {
        "B1": "strike written as the dip direction plus or minus 180 degrees",
        "B2": "dip outside 0-90 degrees",
        "B3": "no dip direction",
        "B4": "strike not perpendicular to the dip direction",
    }
    (source,) = read.sources
    assert source["no_attitude"] == {"(blank)": 1, "--- PLANAR (S) ---": 1}
    assert source["undeclared_type_values"] == {"(blank)": 1}
    assert source["corrected"] == ["S1"]
    assert (source["kept"], source["set_aside"], source["rows"]) == (4, 4, 11)


def test_an_empty_type_declared_undifferentiated_reads_the_attitudes_without_a_type(tmp_path):
    """Nudengiin Khar's NK26E-008 records 300/230/90 with no structure type: declared as
    undifferentiated, the empty type reads it, and the stations without an attitude stay
    counted, not set aside for lacking a dip."""

    rows = [
        {"obs_id": "U1", "kind": None, "strike": 300.0, "dip_dir": "230", "dip": 90.0, "xy": (X0, Y0)},
        {"obs_id": "U2", "kind": "  ", "strike": None, "dip_dir": None, "dip": None, "xy": (X0, Y0 + 5)},
        {"obs_id": "U3", "kind": None, "strike": None, "dip_dir": None, "dip": None, "xy": (X0, Y0 + 10)},
        {"obs_id": "J1", "kind": "Fault", "strike": None, "dip_dir": None, "dip": None, "xy": (X0, Y0 + 15)},
    ]  # fmt: skip
    path = _points(tmp_path / "field.gpkg", rows)
    values = {"fault": ["Fault"], "undifferentiated": [structures.BLANK]}
    layer = _layer(path, type={"field": "kind", "values": values})

    read = structures.read_measurements(_spec(layer), tmp_path, EPSG)

    kept = read.frame.set_index("identifier")
    assert list(kept.index) == ["U1"] and kept.loc["U1", "type"] == "undifferentiated"
    assert (kept.loc["U1", "dip_direction_deg"], kept.loc["U1", "source_type"]) == (230.0, "")
    # A row naming a declared type without its numbers is a recording gap, set aside.
    assert read.set_aside.set_index("identifier")["check"].to_dict() == {"J1": "no dip"}
    (source,) = read.sources
    assert source["no_attitude"] == {"(blank)": 2} and source["undeclared_type_values"] == {}


def test_the_right_hand_rule_puts_the_dip_to_the_right_of_the_strike(tmp_path):
    rows = [
        {"obs_id": "R1", "kind": "Bedding", "strike": 0.0, "dip_dir": None, "dip": 30.0, "xy": (X0, Y0)},
        {"obs_id": "R2", "kind": "Bedding", "strike": 315.0, "dip_dir": "45", "dip": 60.0, "xy": (X0, Y0 + 10)},
        # A left-hand strike breaks the declared rule: its dip direction is 180 degrees off.
        {"obs_id": "R3", "kind": "Bedding", "strike": 135.0, "dip_dir": "45", "dip": 60.0, "xy": (X0, Y0 + 20)},
    ]  # fmt: skip
    path = _points(tmp_path / "rhr.gpkg", rows)
    layer = _layer(path, convention="strike_right_hand")

    read = structures.read_measurements(_spec(layer), tmp_path, EPSG)

    directions = read.frame.set_index("identifier")["dip_direction_deg"]
    assert directions.to_dict() == {"R1": 90.0, "R2": 45.0}
    (reason,) = read.set_aside["reason"]
    assert "right-hand rule" in reason


def test_undeclared_conventions_and_incomplete_declarations_are_refused(tmp_path):
    path = tmp_path / "x.gpkg"
    with pytest.raises(ValidationError, match="convention"):
        _spec(_layer(path, convention="strike_left_hand"))
    with pytest.raises(ValidationError, match="convention"):
        _spec({k: v for k, v in _layer(path).items() if k != "convention"})
    with pytest.raises(ValidationError, match="needs its field"):
        _spec(_layer(path, convention="strike_right_hand", strike=None))
    with pytest.raises(ValidationError, match="declination"):
        _spec(_layer(path, azimuth_reference="magnetic"))
    with pytest.raises(ValidationError, match="declination"):
        _spec(_layer(path, declination_deg=2.0))
    with pytest.raises(ValidationError, match="more than one structure type"):
        _spec(_layer(path, type={"field": "kind", "values": {"bedding": ["S"], "fault": ["S "]}}))
    with pytest.raises(ValidationError):
        _spec(_layer(path, type="cleavage"))


def test_magnetic_and_true_azimuths_are_turned_onto_grid_north(tmp_path):
    rows = [{"obs_id": "M1", "kind": "Fault", "strike": None, "dip_dir": "100", "dip": 70.0, "xy": (X0, Y0)}]  # fmt: skip
    path = _points(tmp_path / "m.gpkg", rows)
    convergence = float(structures.grid_convergence([X0], [Y0], EPSG)[0])
    # West of its zone's central meridian grid north lies west of true north.
    assert convergence < 0

    true = structures.read_measurements(
        _spec(_layer(path, azimuth_reference="true")), tmp_path, EPSG
    ).frame
    magnetic = structures.read_measurements(
        _spec(_layer(path, azimuth_reference="magnetic", declination_deg=2.5)), tmp_path, EPSG
    ).frame

    assert true["dip_direction_deg"].iloc[0] == pytest.approx(100.0 - convergence, abs=0.01)
    assert magnetic["dip_direction_deg"].iloc[0] == pytest.approx(102.5 - convergence, abs=0.01)


def test_copies_of_one_record_across_captures_are_read_once(tmp_path):
    root = tmp_path / "returns"
    row = {"obs_id": "D1", "kind": "Fault", "strike": 10.0, "dip_dir": "100", "dip": 70.0, "xy": (X0, Y0)}  # fmt: skip
    for day in ("day1", "day1.zip_extracted"):
        (root / day).mkdir(parents=True)
        _points(root / day / "NK_field.gpkg", [row])
    other = row | {"obs_id": "D2", "xy": (X0 + 100, Y0)}
    (root / "day2").mkdir()
    _points(root / "day2" / "NK_field.gpkg", [other])
    layer = _layer(root, glob="**/NK_field.gpkg", identifier="observation_id")
    layer["path"] = "returns"

    read = structures.read_measurements(_spec(layer), tmp_path, EPSG)

    assert sorted(read.frame["identifier"]) == ["D1", "D2"]
    assert read.sources[0]["copies_dropped"] == 1 and read.sources[0]["files"] == 3
    assert {Path(p).parent.name for p in read.frame["source_file"]} <= {
        "day1", "day1.zip_extracted", "day2"
    }  # fmt: skip
    assert len(structures.source_paths(_spec(layer), tmp_path)) == 3


def _merged_day_layers(rows):
    """Rows as QGIS's Merge Vector Layers writes them from a device's daily layers: each tagged
    with the name and source of the day's layer, every day carrying the days before it."""

    return [
        row | {"layer": f"Field_merge — {day}", "path": f"D:/merge.gpkg|layername={day}"}
        for row, day in rows
    ]


@pytest.mark.parametrize("returns", [("day1",), ("day1", "day2")])
def test_a_reading_qgis_merged_from_two_layers_is_one_reading(tmp_path, returns):
    """Buduunkhad: one reading from two days' layers, identical but for QGIS's ``layer`` and
    ``path``, is one reading; a reading whose note changed between them, with its edit time
    unchanged, stays two flagged versions of one record, which give one pole (STR-01)."""

    s1 = {"obs_id": "S1", "kind": "Fault", "strike": 10.0, "dip_dir": "100", "dip": 70.0, "note": "", "updated_at": "2026-05-27T10:00:00", "xy": (X0, Y0)}  # fmt: skip
    s2 = s1 | {"obs_id": "S2", "kind": "Bedding", "note": "5 m long", "xy": (X0 + 50, Y0)}
    s3 = s1 | {"obs_id": "S3", "xy": (X0 + 100, Y0)}
    rows = _merged_day_layers(
        [
            (s1, "Structure_AZ_20260527"), (s2, "Structure_AZ_20260527"),
            (s1, "Structure_AZ_20260528"), (s2 | {"note": "fracture"}, "Structure_AZ_20260528"),
            (s3, "Structure_AZ_20260528"),
        ]
    )  # fmt: skip
    root = tmp_path / "returns"
    for day in returns:
        (root / day).mkdir(parents=True)
        _points(root / day / "merged.gpkg", rows)
    glob = len(returns) > 1
    layer = _layer(
        root / returns[0] / "merged.gpkg" if not glob else root,
        glob="**/merged.gpkg" if glob else None,
        identifier="observation_id" if glob else "obs_id",
    )

    read = structures.read_measurements(_spec(layer), tmp_path, EPSG)

    assert sorted(read.frame["identifier"]) == ["S1", "S2", "S3"]
    (source,) = read.sources
    assert source["rows"] == 4 and source["kept"] == 3
    assert [item["identifier"] for item in source["versions_one_attitude"]] == ["S2"]
    assert source["copies_dropped"] == 5 * len(returns) - 4
    (copy,) = source["merge_copies"]
    assert copy["identifier"] == "S1"
    assert copy["kept_merge_layer"] == "Field_merge — Structure_AZ_20260527"
    assert copy["copy_merge_layer"] == "Field_merge — Structure_AZ_20260528"
    assert copy["copy_capture"].endswith("| observation | row 3")
    assert source["edit_conflicts"] == ["S2"]


def test_versions_of_one_reading_differing_only_in_their_notes_give_one_pole(tmp_path):
    """STR-01: two syncs of one record, alike in creation, edit time, place and attitude but for
    an edited note, are one measured pole with two captures. Versions whose attitudes differ
    stay apart and are listed, and a stub identifier shared by two places is two readings."""

    base = {"kind": "Fault", "strike": 10.0, "dip_dir": "100", "dip": 70.0, "created_at": "2026-05-25T09:00:00", "updated_at": "2026-05-27T10:00:00"}  # fmt: skip
    one = base | {"obs_id": "S1", "note": "contact", "xy": (X0, Y0)}
    changed = base | {"obs_id": "S2", "note": "", "xy": (X0 + 50, Y0)}
    stub = base | {"obs_id": "BK26-S", "note": "", "xy": (X0 + 100, Y0)}
    root = tmp_path / "returns"
    for day, rows in (
        ("day1", [one, changed, stub]),
        ("day2", [one | {"note": "contact, sheared"}, changed | {"dip": 55.0}, stub | {"xy": (X0 + 130, Y0)}]),
    ):  # fmt: skip
        (root / day).mkdir(parents=True)
        _points(root / day / "field.gpkg", rows)
    layer = _layer(root, glob="**/field.gpkg", identifier="observation_id")
    layer["path"] = "returns"

    read = structures.read_measurements(_spec(layer), tmp_path, EPSG)

    frame = read.frame.sort_values(["identifier", "dip_deg"])
    assert list(frame["identifier"]) == ["BK26-S", "BK26-S", "S1", "S2", "S2"]
    s1 = frame[frame["identifier"] == "S1"].iloc[0]
    assert s1["merged_rows"] == 2 and s1["dip_deg"] == 70.0
    assert list(frame[frame["identifier"] == "S2"]["dip_deg"]) == [55.0, 70.0]
    (source,) = read.sources
    assert source["kept"] == 5
    (one_pole,) = source["versions_one_attitude"]
    assert one_pole["identifier"] == "S1" and len(one_pole["captures"]) == 2
    assert [item["identifier"] for item in source["versions_differing_attitude"]] == ["S2"]


def _versions(tmp_path) -> dict:
    """A layer of three records synced on two days: S1's versions agree, S2's differ in dip
    (70 then 55) and S3's in type (fault then bedding); the stub BK26-S is two places."""

    base = {"kind": "Fault", "strike": 10.0, "dip_dir": "100", "dip": 70.0, "created_at": "2026-05-25T09:00:00", "updated_at": "2026-05-27T10:00:00"}  # fmt: skip
    one = base | {"obs_id": "S1", "note": "contact", "xy": (X0, Y0)}
    changed = base | {"obs_id": "S2", "note": "", "xy": (X0 + 50, Y0)}
    typed = base | {"obs_id": "S3", "note": "", "xy": (X0 + 80, Y0)}
    stub = base | {"obs_id": "BK26-S", "note": "", "xy": (X0 + 100, Y0)}
    root = tmp_path / "returns"
    for day, rows in (
        ("day1", [one, changed, typed, stub]),
        ("day2", [one | {"note": "contact, sheared"}, changed | {"dip": 55.0}, typed | {"kind": "Bedding"}, stub | {"xy": (X0 + 130, Y0)}]),
    ):  # fmt: skip
        (root / day).mkdir(parents=True)
        _points(root / day / "field.gpkg", rows)
    layer = _layer(root, glob="**/field.gpkg", identifier="observation_id")
    layer["path"] = "returns"
    return layer


def _declaration(tmp_path, layer, **rule) -> Path:
    import json

    path = tmp_path / "structures.json"
    document = {"project": "Test", "measurements": [layer], **rule}
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


WITHHELD = {
    "attitude_versions": "withheld",
    "standard_exceptions": {"attitude_versions": "Comparison of audit STR-01."},
}


def test_a_record_whose_versions_differ_is_withheld_until_a_geologist_chooses(tmp_path):
    """STR-01: under attitude_versions withheld, exactly the versions of the records whose type
    or attitude differ are set aside, with their reason, and every other row is read as under
    the method of record; an adjudication keeps the version it names, once."""

    layer = _versions(tmp_path)
    before = structures.read_measurements(
        structures.load(_declaration(tmp_path, layer)), tmp_path, EPSG
    )
    after = structures.read_measurements(
        structures.load(_declaration(tmp_path, layer, **WITHHELD)), tmp_path, EPSG
    )

    assert sorted(before.frame["identifier"]) == ["BK26-S", "BK26-S", "S1", "S2", "S2", "S3", "S3"]
    assert sorted(after.frame["identifier"]) == ["BK26-S", "BK26-S", "S1"]
    columns = ["identifier", "type", "dip_direction_deg", "dip_deg", "merged_rows", "source_row"]
    kept = before.frame[~before.frame["identifier"].isin(["S2", "S3"])]
    assert (
        after.frame[columns]
        .sort_values(columns)
        .reset_index(drop=True)
        .equals(kept[columns].sort_values(columns).reset_index(drop=True))
    )
    withheld = after.set_aside[after.set_aside["check"] == structures.VERSIONS_DIFFER]
    assert sorted(withheld["identifier"]) == ["S2", "S2", "S3", "S3"]
    assert withheld["reason"].str.contains("withheld until a geologist adjudicates").all()
    assert before.set_aside.empty
    (source,) = after.sources
    assert source["versions_withheld"] == 4 and source["attitude_versions"] == "withheld"
    s2 = next(item for item in source["versions_differing_attitude"] if item["identifier"] == "S2")
    assert s2["resolution"] == "withheld"
    assert [version["dip_deg"] for version in s2["versions"]] == [55.0, 70.0]

    adjudicated = WITHHELD | {
        "adjudications": [
            {"title": "Field attitudes", "identifier": "S2", "type": "fault", "dip_direction_deg": 100.0, "dip_deg": 55.0, "basis": "Field book p. 12, read by the mapping geologist"}
        ]
    }  # fmt: skip
    chosen = structures.read_measurements(
        structures.load(_declaration(tmp_path, layer, **adjudicated)), tmp_path, EPSG
    )
    s2 = chosen.frame[chosen.frame["identifier"] == "S2"]
    assert list(s2["dip_deg"]) == [55.0] and list(s2["merged_rows"]) == [1]
    aside = chosen.set_aside[chosen.set_aside["check"] == structures.VERSIONS_DIFFER]
    assert sorted(aside["identifier"]) == ["S2", "S3", "S3"]
    assert aside[aside["identifier"] == "S2"]["recorded_dip"].tolist() == ["70.0"]
    assert "Field book p. 12" in aside[aside["identifier"] == "S2"]["reason"].iloc[0]


def test_the_rule_comes_from_the_standard_and_a_stale_adjudication_is_refused(tmp_path):
    """The declaration takes attitude_versions from the processing standard: restating it is
    refused, and so is changing it without a reason. An adjudication is refused under the
    method of record, and where it names no version of a record whose versions differ."""

    layer = _versions(tmp_path)
    assert structures.load(_declaration(tmp_path, layer)).attitude_versions == "each"
    with pytest.raises(ValueError, match="restates the processing standard"):
        structures.load(_declaration(tmp_path, layer, attitude_versions="each"))
    with pytest.raises(ValueError, match="standard_exceptions"):
        structures.load(_declaration(tmp_path, layer, attitude_versions="withheld"))
    adjudication = {"title": "Field attitudes", "identifier": "S2", "type": "fault", "dip_direction_deg": 100.0, "dip_deg": 62.0, "basis": "Revisit"}  # fmt: skip
    with pytest.raises(ValidationError, match="only under attitude_versions withheld"):
        structures.load(_declaration(tmp_path, layer, adjudications=[adjudication]))
    declared = structures.load(
        _declaration(tmp_path, layer, **WITHHELD, adjudications=[adjudication])
    )
    with pytest.raises(ValueError, match="names no version"):
        structures.read_measurements(declared, tmp_path, EPSG)
    agreeing = adjudication | {"identifier": "S1", "dip_deg": 70.0}
    declared = structures.load(_declaration(tmp_path, layer, **WITHHELD, adjudications=[agreeing]))
    with pytest.raises(ValueError, match="name no record"):
        structures.read_measurements(declared, tmp_path, EPSG)


def test_traces_keep_their_declared_types_and_count_the_rest(tmp_path):
    path = tmp_path / "map.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"turul_kod": ["F", "B", "X"]},
        geometry=[LineString([(X0, Y0), (X0, Y0 + 500)]), LineString([(X0, Y0), (X0 + 300, Y0)]),
                  LineString([(X0, Y0), (X0 + 10, Y0 + 10)])],
        crs=EPSG,
    ).to_file(path, layer="TsagaanDel_line")  # fmt: skip
    spec = _spec(
        traces=[
            {"title": "Map traces", "path": str(path), "layer": "TsagaanDel_line ",
             "type": {"field": "turul_kod", "values": {"fault": ["F"], "bedding": ["B"]}}},
        ]
    )  # fmt: skip

    traces = structures.read_traces(spec, tmp_path, EPSG)

    assert list(traces.frame["type"]) == ["fault", "bedding"]
    assert traces.sources[0]["undeclared_type_values"] == {"X": 1}
    assert traces.sources[0]["length_km"] == pytest.approx(0.8)


# ---- statistics with known answers --------------------------------------------------------------
def _scatter(trend: float, plunge: float, count: int, spread_deg: float, seed: int) -> np.ndarray:
    """``count`` unit vectors scattered about a line, ``spread_deg`` standard deviation."""

    rng = np.random.default_rng(seed)
    centre = stats.line_vectors(trend, plunge)[0]
    noise = rng.normal(0.0, math.radians(spread_deg), (count, 3))
    vectors = centre + noise - np.outer(noise @ centre, centre)
    return vectors / np.linalg.norm(vectors, axis=1)[:, None]


def test_poles_and_lines_follow_the_dip_conventions():
    pole = stats.pole_vectors([90.0], [30.0])[0]
    assert stats.line_from_vector(pole) == pytest.approx((270.0, 60.0))
    assert stats.line_from_vector(-pole) == pytest.approx((270.0, 60.0))
    assert stats.plane_from_pole(pole) == pytest.approx((90.0, 30.0))
    assert stats.line_from_vector([0.0, -1.0, 0.0]) == pytest.approx((0.0, 0.0))
    x, y = stats.net_positions([90.0, 0.0], [0.0, 90.0])
    assert (x[0], y[0]) == pytest.approx((1.0, 0.0)) and (x[1], y[1]) == pytest.approx((0.0, 0.0))
    trend, plunge = stats.net_lines(*stats.net_positions([200.0], [35.0]))
    assert (trend[0], plunge[0]) == pytest.approx((200.0, 35.0))


def test_the_fisher_mean_recovers_a_known_cluster_and_its_concentration():
    vectors = _scatter(40.0, 30.0, 400, 5.0, seed=1)

    mean = stats.fisher_mean(vectors)

    assert (mean.trend, mean.plunge) == pytest.approx((40.0, 30.0), abs=1.0)
    # Scatter of s radians about an axis is close to a Fisher distribution of k = 1 / s**2.
    assert mean.k == pytest.approx((180.0 / math.pi / 5.0) ** 2, rel=0.2)
    assert mean.alpha95 is not None and 0.2 < mean.alpha95 < 1.0
    assert mean.shape_k > 1.0


def test_steep_poles_on_opposite_rims_are_one_cluster():
    """Poles of near-vertical planes striking north fall on both the east and west rims; turned
    into one hemisphere first, their mean is horizontal east-west, not a meaningless vertical."""

    poles = stats.pole_vectors([90.0, 270.0, 88.0, 272.0], [88.0, 89.0, 87.0, 86.0])

    mean = stats.fisher_mean(poles)

    assert mean.plunge == pytest.approx(0.0, abs=4.0)
    assert min(abs(mean.trend - 90.0), abs(mean.trend - 270.0)) < 4.0
    assert mean.alpha95 is not None and mean.alpha95 < 10.0


def test_a_cylindrical_fold_gives_its_axis_from_the_pi_girdle():
    """Bedding wrapped about an axis plunging 20 towards 060: every pole lies on the plane normal
    to that axis, so the eigenvector of the smallest eigenvalue is the axis."""

    axis = stats.line_vectors(60.0, 20.0)[0]
    helper = np.cross(axis, [0.0, 0.0, 1.0])
    helper /= np.linalg.norm(helper)
    other = np.cross(axis, helper)
    rng = np.random.default_rng(3)
    angles = rng.uniform(-1.2, 1.2, 60)
    poles = np.outer(np.cos(angles), other) + np.outer(np.sin(angles), helper)
    poles += rng.normal(0.0, 0.03, poles.shape)
    poles /= np.linalg.norm(poles, axis=1)[:, None]

    fold = stats.fold_axis(poles, samples=300, confidence=0.95, seed=0)

    assert (fold.trend, fold.plunge) == pytest.approx((60.0, 20.0), abs=3.0)
    assert 0.0 < fold.cone < 6.0
    assert fold.plunge_range[0] < 20.0 < fold.plunge_range[1]
    assert fold.shape_k < 1.0
    assert fold.girdle_dip == pytest.approx(70.0, abs=3.0)
    assert fold.girdle_dip_direction == pytest.approx(240.0, abs=3.0)


def test_kamb_density_is_three_sigma_for_uniform_poles_and_peaks_on_a_cluster():
    rng = np.random.default_rng(5)
    uniform = rng.normal(size=(4000, 3))
    uniform /= np.linalg.norm(uniform, axis=1)[:, None]
    x, y, density, cone = stats.kamb_density(uniform, sigma=3.0, nodes=31)
    inside = np.isfinite(density)
    assert np.nanmean(density) == pytest.approx(3.0, rel=0.1)
    assert inside.sum() > 600 and math.isnan(density[0, 0])
    assert 0.0 < cone < 10.0

    cluster = _scatter(0.0, 90.0, 50, 4.0, seed=2)
    _, _, peaked, _ = stats.kamb_density(cluster, sigma=3.0, nodes=31)
    # Kamb's cone is wide for few poles (32 degrees for 50), so the peak is a plateau.
    assert peaked[15, 15] == np.nanmax(peaked) > 10.0
    assert peaked[15, 0] < 1.0


def test_axial_means_and_roses_treat_strikes_as_lines():
    mean, resultant = stats.axial_mean([170.0, 10.0])
    assert mean == pytest.approx(0.0, abs=1e-9) or mean == pytest.approx(180.0)
    assert resultant == pytest.approx(math.cos(math.radians(20.0)))
    edges, totals = stats.axial_histogram(
        [5.0, 185.0, 95.0, 355.0], [1.0, 2.0, 3.0, 4.0], bin_deg=10
    )
    assert len(edges) == 18
    assert totals[0] == 3.0 and totals[9] == 3.0 and totals[17] == 4.0
    with pytest.raises(ValueError, match="divide 180"):
        stats.axial_histogram([1.0], bin_deg=7.0)
    assert stats.signed_axial_difference([20.0, 170.0], 0.0) == pytest.approx([20.0, -10.0])
