"""QField capture ingest.

Two things here are easy to get wrong and expensive to notice later: the master database is
bundled verbatim into every archive synced after it was compiled, so naive concatenation
multiplies the campaign; and the master and the field template disagree about column names, so
naive concatenation of the ones that survive produces half-empty columns instead.
"""

from __future__ import annotations

import zipfile

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import LineString, Point

from mining_pipeline.core.geology import field_mapping as fm


def _archive(tmp_path, name, layers):
    """A QField-shaped zip: one GeoPackage of the given layers, inside a folder."""

    work = tmp_path / f"_build_{name}"
    work.mkdir(parents=True, exist_ok=True)
    gpkg = work / "BH_field.gpkg"
    for layer, frame in layers.items():
        frame.to_file(gpkg, layer=layer, driver="GPKG")
    archive = tmp_path / f"{name}.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.write(gpkg, arcname=f"{name}/BH_field.gpkg")
    return archive


def _points(ids, *, id_column="observation_id", start=0):
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {id_column: list(ids), "rock_type": ["granite"] * len(ids)},
        geometry=[Point(500000 + start + i, 5100000) for i in range(len(ids))],
        crs="EPSG:32647",
    )


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("observation", "observation"),
        ("Observation_20260602", "observation"),
        ("Structure2_20260602", "structure"),
        ("Sample_20260602", "sample"),
        ("track", "track"),
        ("qfield_plan_route", "plan_route"),
        ("license_boundary_buduunkhad_l23222", "license_boundary"),
        # Daily captures name the same thing differently every morning.
        ("route_0610", "plan_route"),
        ("route_20260608", "plan_route"),
        ("point_20260608-2", "plan_point"),
        ("points_0611", "plan_point"),
        ("20260613_points", "plan_point"),
        # A trench collar station is not a planned traverse point.
        ("shurf_point", None),
        ("shurf_line", None),
        ("some_other_backdrop", None),
    ],
)
def test_layer_kind_sees_through_date_stamps_and_ordinals(name, expected):
    assert fm.layer_kind(name) == expected


def test_geologist_is_taken_from_the_archive_name(tmp_path):
    _archive(tmp_path, "20260610_11AZ", {"observation": _points(["A1"])})
    _archive(tmp_path, "20260613_SH", {"observation": _points(["B1"], start=10)})
    captures = fm.discover_captures(tmp_path)
    assert sorted({c.geologist for c in captures}) == ["AZ", "SH"]


def test_attachment_sidecar_zip_is_not_a_failed_capture(tmp_path):
    _archive(tmp_path, "20260610_11AZ", {"observation": _points(["A1"])})
    with zipfile.ZipFile(tmp_path / "20260610_11AZ_attachments.zip", "w") as bundle:
        bundle.writestr("DCIM/photo.jpg", b"jpeg")

    dataset = fm.read_campaign(tmp_path)

    assert dataset.count("observation") == 1
    assert not dataset.ingest_failures


def test_delete_named_zip_is_not_a_capture_candidate(tmp_path):
    _archive(tmp_path, "20260610_11AZ", {"observation": _points(["A1"])})
    with zipfile.ZipFile(tmp_path / "Delete (1).zip", "w") as bundle:
        bundle.writestr("discarded/note.txt", b"not a capture")

    dataset = fm.read_campaign(tmp_path)

    assert dataset.count("observation") == 1
    assert not dataset.ingest_failures


def test_master_column_names_are_aliased_onto_the_field_vocabulary(tmp_path):
    master = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"obs_id": ["M1", "M2"], "rock_discription": ["coarse", "fine"]},
        geometry=[Point(500000, 5100000), Point(500001, 5100000)],
        crs="EPSG:32647",
    )
    _archive(tmp_path, "20260610_11AZ", {"Observation_20260602": master})

    dataset = fm.read_campaign(tmp_path)
    observations = dataset.layers["observation"]
    assert "observation_id" in observations.columns
    assert "rock_description" in observations.columns
    assert sorted(observations["observation_id"]) == ["M1", "M2"]


def test_master_and_field_captures_are_unioned_not_replaced(tmp_path):
    # The real campaign: the master stops where the later field days begin, so the two
    # identifier ranges do not intersect and both sets have to survive.
    _archive(
        tmp_path,
        "20260610_11AZ",
        {
            "Observation_20260602": _points(["BK-1", "BK-2"], id_column="obs_id"),
            "observation": _points(["BK-9"], start=50),
        },
    )
    dataset = fm.read_campaign(tmp_path)
    assert sorted(dataset.layers["observation"]["observation_id"]) == ["BK-1", "BK-2", "BK-9"]


def test_the_same_master_bundled_into_three_archives_is_counted_once(tmp_path):
    master = _points(["BK-1", "BK-2", "BK-3"], id_column="obs_id")
    for name in ("20260610_11AZ", "20260610_11OB", "20260610_11SH"):
        _archive(tmp_path, name, {"Observation_20260602": master})

    dataset = fm.read_campaign(tmp_path)
    assert dataset.count("observation") == 3
    assert dataset.duplicates["observation"] == 6


def test_layers_without_an_identifier_deduplicate_on_content(tmp_path):
    # Planned routes and the licence boundary carry no id column, so an identifier-only rule
    # would leave one copy per archive and treble the apparent ground.
    routes = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"route_name": ["north", "south"]},
        geometry=[
            LineString([(500000, 5100000), (500100, 5100000)]),
            LineString([(500000, 5100100), (500100, 5100100)]),
        ],
        crs="EPSG:32647",
    )
    for name in ("20260610_11AZ", "20260610_11OB"):
        _archive(tmp_path, name, {"qfield_plan_route": routes})

    dataset = fm.read_campaign(tmp_path)
    assert dataset.count("plan_route") == 2
    assert dataset.duplicates["plan_route"] == 2


def test_content_deduplication_survives_a_blob_column(tmp_path):
    # QField layers can carry raw bytes; decoding those as UTF-8 to compare them raises.
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"thumbnail": [b"\x80\x02\x03", b"\x80\x02\x04"]},
        geometry=[Point(500000, 5100000), Point(500001, 5100000)],
        crs="EPSG:32647",
    )
    _archive(tmp_path, "20260610_11AZ", {"qfield_plan_route": frame})

    dataset = fm.read_campaign(tmp_path)
    assert dataset.count("plan_route") == 2


def test_distinct_records_sharing_a_geometry_are_both_kept(tmp_path):
    routes = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"route_name": ["north", "north-repeat"]},
        geometry=[
            LineString([(500000, 5100000), (500100, 5100000)]),
            LineString([(500000, 5100000), (500100, 5100000)]),
        ],
        crs="EPSG:32647",
    )
    _archive(tmp_path, "20260610_11AZ", {"qfield_plan_route": routes})
    # Same line, different attributes: two records, not one.
    assert fm.read_campaign(tmp_path).count("plan_route") == 2


def test_reprojection_is_applied_when_asked(tmp_path):
    frame = _points(["A1"]).to_crs(epsg=4326)
    _archive(tmp_path, "20260610_11AZ", {"observation": frame})
    dataset = fm.read_campaign(tmp_path, target_epsg=32647)
    assert dataset.layers["observation"].crs.to_epsg() == 32647


def test_missing_crs_layer_is_excluded_when_target_crs_is_required(tmp_path):
    _archive(tmp_path, "20260610_11AZ", {"observation": _points(["A1"])})
    unreferenced = _points(["A2"], start=10).set_crs(None, allow_override=True)
    with pytest.warns(UserWarning, match="'crs' was not provided"):
        _archive(tmp_path, "20260611_12AZ", {"observation": unreferenced})

    dataset = fm.read_campaign(tmp_path, target_epsg=32647)

    assert dataset.layers["observation"]["observation_id"].tolist() == ["A1"]
    assert len(dataset.ingest_failures) == 1
    failure = dataset.ingest_failures[0]
    assert failure.layer == "observation"
    assert failure.stage == "normalise_layer"
    assert "no declared CRS" in failure.error


def test_an_empty_root_is_an_error_rather_than_an_empty_campaign(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(fm.FieldMappingError, match="no QField archives"):
        fm.read_campaign(tmp_path / "empty")


def test_a_corrupt_archive_does_not_lose_the_others(tmp_path):
    _archive(tmp_path, "20260610_11AZ", {"observation": _points(["A1"])})
    (tmp_path / "20260611_XX.zip").write_bytes(b"not a zip at all")
    dataset = fm.read_campaign(tmp_path)
    assert dataset.count("observation") == 1
    assert len(dataset.ingest_failures) == 1
    assert dataset.ingest_failures[0].input_kind == "qfield_archive"
    assert dataset.ingest_failures[0].stage == "open_archive"


def test_only_corrupt_archives_are_a_data_error_with_failed_count(tmp_path):
    (tmp_path / "20260611_XX.zip").write_bytes(b"not a zip at all")

    with pytest.raises(fm.FieldMappingError, match=r"1 failed") as raised:
        fm.read_campaign(tmp_path)
    assert raised.value.ingest_failures[0].stage == "open_archive"


def test_unreadable_layer_is_retained_while_other_layers_are_ingested(tmp_path, monkeypatch):
    _archive(
        tmp_path,
        "20260610_11AZ",
        {
            "observation": _points(["A1"]),
            "sample": _points(["S1"], id_column="sample_id"),
        },
    )
    original = gpd.read_file

    def selective_read(*args, layer=None, **kwargs):
        if layer == "observation":
            raise OSError("synthetic unreadable observation layer")
        return original(*args, layer=layer, **kwargs)

    monkeypatch.setattr(gpd, "read_file", selective_read)
    dataset = fm.read_campaign(tmp_path)

    assert dataset.count("observation") == 0
    assert dataset.count("sample") == 1
    assert len(dataset.ingest_failures) == 1
    assert dataset.ingest_failures[0].layer == "observation"
    assert "synthetic unreadable" in dataset.ingest_failures[0].error


def test_geometryless_register_table_is_reported_without_a_parse_failure(tmp_path, monkeypatch):
    _archive(
        tmp_path,
        "20260610_11AZ",
        {
            "observation": _points(["A1"]),
            "sample_register": _points(["S1"], id_column="sample_id"),
        },
    )
    original = gpd.read_file

    def nonspatial_register(*args, layer=None, **kwargs):
        if layer == "sample_register":
            return pd.DataFrame({"sample_id": ["S1"]})
        return original(*args, layer=layer, **kwargs)

    monkeypatch.setattr(gpd, "read_file", nonspatial_register)
    dataset = fm.read_campaign(tmp_path)

    assert dataset.count("observation") == 1
    assert dataset.unrecognised_layers == {"sample_register (attribute table)": 1}
    assert not dataset.ingest_failures


def test_no_readable_capture_layer_is_a_data_error(tmp_path, monkeypatch):
    _archive(tmp_path, "20260610_11AZ", {"observation": _points(["A1"])})

    def unreadable(*_args, **_kwargs):
        raise OSError("synthetic unreadable database")

    monkeypatch.setattr(gpd, "read_file", unreadable)
    with pytest.raises(fm.FieldMappingError, match="none of 1 QField capture"):
        fm.read_campaign(tmp_path)


def test_unrecognised_layers_are_reported_rather_than_dropped_in_silence(tmp_path):
    """A layer nobody mapped must not look like data nobody collected."""

    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"note": ["a", "b", "c"]},
        geometry=[Point(500000 + i, 5100000) for i in range(3)],
        crs="EPSG:32647",
    )
    _archive(
        tmp_path,
        "20260610_11AZ",
        {"observation": _points(["A1"]), "camp_location": frame},
    )
    dataset = fm.read_campaign(tmp_path)

    assert dataset.count("observation") == 1
    assert dataset.unrecognised_layers == {"camp_location": 3}


def test_one_identifier_at_two_places_keeps_both_and_says_so(tmp_path):
    """Two records under one id are two records - and a data-entry error worth surfacing.

    The real campaign carries the stub ids ``BK26-`` and ``BK26-S`` on rows kilometres apart.
    Collapsing on the identifier alone deleted real field measurements and called it a resync.
    """

    clashing = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"observation_id": ["BK26-", "BK26-"], "rock_type": ["granite", "basalt"]},
        geometry=[Point(500000, 5100000), Point(509000, 5109000)],
        crs="EPSG:32647",
    )
    _archive(tmp_path, "20260610_11AZ", {"observation": clashing})
    dataset = fm.read_campaign(tmp_path)

    assert dataset.count("observation") == 2
    assert dataset.identifier_conflicts["observation"] == ("BK26-",)


def test_an_edit_at_the_same_place_keeps_the_later_copy(tmp_path):
    """Same id, same location, different attributes: one record, corrected."""

    early = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "observation_id": ["A1"],
            "rock_type": ["granite"],
            "updated_at": ["2026-06-10T08:00:00"],
        },
        geometry=[Point(500000, 5100000)],
        crs="EPSG:32647",
    )
    late = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "observation_id": ["A1"],
            "rock_type": ["diorite"],
            "updated_at": ["2026-06-13T17:00:00"],
        },
        geometry=[Point(500000, 5100000)],
        crs="EPSG:32647",
    )
    # The earlier edit sorts first by archive name, so order must come from the record, not the file.
    _archive(tmp_path, "20260610_11AZ", {"observation": early})
    _archive(tmp_path, "20260613_14AZ", {"observation": late})

    dataset = fm.read_campaign(tmp_path)
    assert dataset.count("observation") == 1
    assert dataset.layers["observation"].iloc[0]["rock_type"] == "diorite"


def test_case_variant_field_names_are_folded_so_a_geopackage_can_hold_them(tmp_path):
    """``Route_ID`` and ``route_id`` are one field, and a GeoPackage cannot hold both.

    Captures made on different days spell the same field differently. GeoPackage field names are
    case-insensitive, so concatenating the spellings and writing the result fails outright with
    ``FieldError: Error adding field`` - on the real campaign, three spellings of ``Route_ID``
    stopped the phase after every upstream phase had already sealed.
    """

    first = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"Route_ID": ["R1"], "note": ["a"]},
        geometry=[LineString([(500000, 5100000), (500100, 5100000)])],
        crs="EPSG:32647",
    )
    second = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"route_id": ["R2"], "note": ["b"]},
        geometry=[LineString([(500000, 5100100), (500100, 5100100)])],
        crs="EPSG:32647",
    )
    _archive(tmp_path, "20260610_11AZ", {"qfield_plan_route": first})
    _archive(tmp_path, "20260613_14SH", {"qfield_plan_route": second})

    routes = fm.read_campaign(tmp_path).layers["plan_route"]

    folded = [c for c in routes.columns if str(c).casefold() == "route_id"]
    assert len(folded) == 1, f"expected one route id column, got {folded}"
    # Both records keep their value: each capture populated only its own spelling.
    assert sorted(routes[folded[0]].dropna()) == ["R1", "R2"]

    # And the merged layer is now writable, which is the whole point.
    destination = tmp_path / "out.gpkg"
    routes.to_file(destination, layer="plan_route", driver="GPKG")
    assert destination.is_file()
