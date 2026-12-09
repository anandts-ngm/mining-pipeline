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


def _observation(rock, *, updated_at=None):
    columns = {"observation_id": ["A1"], "rock_type": [rock]}
    if updated_at is not None:
        columns["updated_at"] = [updated_at]
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        columns, geometry=[Point(500000, 5100000)], crs="EPSG:32647"
    )


@pytest.mark.parametrize(
    "times",
    [(None, None), ("2026-06-12T09:00:00", "2026-06-12T09:00:00"), ("2026-06-12T09:00:00", None)],
)
def test_same_place_edits_without_a_newer_time_are_kept_as_a_conflict(tmp_path, times):
    """GEOL-02: two versions of one record and nothing that says which came last."""

    _archive(
        tmp_path, "20260610_11AZ", {"observation": _observation("granite", updated_at=times[0])}
    )
    _archive(
        tmp_path, "20260613_14SH", {"observation": _observation("diorite", updated_at=times[1])}
    )

    dataset = fm.read_campaign(tmp_path)
    observations = dataset.layers["observation"]
    assert sorted(observations["rock_type"]) == ["diorite", "granite"]
    assert observations["edit_conflict"].all()
    assert dataset.edit_conflicts["observation"] == ("A1",)
    # Same place, so not the "one identifier at two locations" data-entry error.
    assert "observation" not in dataset.identifier_conflicts
    assert "observation" not in dataset.duplicates


def test_versions_that_differ_only_in_how_a_value_is_missing_are_one_record(tmp_path):
    """Real Sant captures: a device writes an empty photo as NULL, the master as NaN."""

    device = _observation("granite")
    device["photo_2"] = [None]
    master = _observation("granite")
    master["photo_2"] = [float("nan")]
    _archive(tmp_path, "20260802_EC", {"observation": device})
    _archive(tmp_path, "20260805_EE", {"observation": master})
    dataset = fm.read_campaign(tmp_path)
    assert dataset.count("observation") == 1 and not dataset.edit_conflicts


def test_versions_that_fill_each_others_gaps_merge_into_one_record(tmp_path):
    """Real Kheseg Uul: the staging master adds derived columns a device capture leaves empty.

    A value beside an empty cell is not a disagreement; keeping one version would drop the
    other's values, and flagging both would double the observation.
    """

    device = _observation("granite", updated_at="2026-08-19T01:17:56")
    device["note"] = ["fresh outcrop"]
    master = _observation("granite", updated_at="2026-08-19 01:17:56+00:00")
    master["confirmed_sample"] = [True]
    _archive(tmp_path, "20260819_EE", {"observation": device})
    _archive(tmp_path, "20260901_EC", {"observation": master})
    dataset = fm.read_campaign(tmp_path)
    record = dataset.layers["observation"]
    assert len(record) == 1 and not dataset.edit_conflicts and not dataset.superseded_edits
    assert record.iloc[0]["note"] == "fresh outcrop" and bool(record.iloc[0]["confirmed_sample"])


def test_an_exact_resync_is_one_record_and_no_conflict(tmp_path):
    for name in ("20260610_11AZ", "20260613_14AZ"):
        _archive(tmp_path, name, {"observation": _observation("granite")})
    dataset = fm.read_campaign(tmp_path)
    assert dataset.count("observation") == 1 and dataset.duplicates["observation"] == 1
    assert not dataset.edit_conflicts and not dataset.superseded_edits
    assert "edit_conflict" not in dataset.layers["observation"].columns


def test_a_strictly_newer_edit_keeps_an_audit_of_what_it_replaced(tmp_path):
    _archive(
        tmp_path,
        "20260610_11AZ",
        {"observation": _observation("granite", updated_at="2026-06-10T08:00:00")},
    )
    _archive(
        tmp_path,
        "20260613_14AZ",
        {"observation": _observation("diorite", updated_at="2026-06-13T17:00:00")},
    )
    dataset = fm.read_campaign(tmp_path)
    assert dataset.layers["observation"]["rock_type"].tolist() == ["diorite"]
    (audit,) = dataset.superseded_edits["observation"]
    assert audit["identifier"] == "A1"
    assert audit["kept_capture"].startswith("20260613_14AZ") and audit[
        "replaced_capture"
    ].startswith("20260610_11AZ")
    assert (
        audit["kept_time"] == "2026-06-13T17:00:00"
        and audit["replaced_time"] == "2026-06-10T08:00:00"
    )
    assert dataset.duplicates["observation"] == 1


def _structure(identifier, *, dip, created_at, updated_at, x=500000):
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "structure_id": [identifier],
            # The form derives the sample number from the record's own, as NK26-929-SS.
            "sample_id": [f"{identifier}-SS"],
            "dip": [dip],
            "created_at": [created_at],
            "updated_at": [updated_at],
        },
        geometry=[Point(x, 5100000)],
        crs="EPSG:32647",
    )


def test_one_reading_whose_identifier_was_edited_between_syncs_is_one_record(tmp_path):
    """Nudengiin Khar: NK26-929, synced at 06:04, is NK26-029 as corrected at 15:50, the same
    reading at the same point created at the same instant. The later version is kept and the
    replaced one listed with the identifier it carried. A reading created at the same instant
    at the same place with another value, or at another place, stays its own record."""

    made = "2026-06-20T09:12:44"
    _archive(tmp_path, "20260621_06SH", {"structure": pd.concat([
        _structure("NK26-929", dip=60.0, created_at=made, updated_at="2026-06-21T06:04:00"),
        _structure("NK26-777", dip=35.0, created_at=made, updated_at="2026-06-21T06:04:00"),
        _structure("NK26-930", dip=60.0, created_at=made, updated_at="2026-06-21T06:04:00", x=500900),
    ])})  # fmt: skip
    _archive(tmp_path, "20260621_15SH", {"structure": _structure(
        "NK26-029", dip=60.0, created_at=made, updated_at="2026-06-21T15:50:00"
    )})  # fmt: skip

    dataset = fm.read_campaign(tmp_path)

    kept = dataset.layers["structure"]
    assert sorted(kept["structure_id"]) == ["NK26-029", "NK26-777", "NK26-930"]
    assert "edit_conflict" not in kept.columns
    (audit,) = dataset.superseded_edits["structure"]
    assert (audit["identifier"], audit["replaced_identifier"]) == ("NK26-029", "NK26-929")
    assert audit["replaced_time"] == "2026-06-21T06:04:00"


def test_a_time_one_copy_stores_as_a_date_and_the_other_as_text_is_one_value(tmp_path):
    """Real Urtiin Gol tracks: the device GeoPackage types ``start_time`` as a date-time and the
    compiled master writes the same moment as text."""

    device = _observation("granite")
    device["start_time"] = pd.to_datetime(["2026-08-11 00:52:24.819"], utc=True)
    master = _observation("granite")
    master["start_time"] = ["2026-08-11 00:52:24.819000+00:00"]
    _archive(tmp_path, "20260811_EC", {"observation": device})
    _archive(tmp_path, "20260901_EC", {"observation": master})
    dataset = fm.read_campaign(tmp_path)
    assert dataset.count("observation") == 1 and not dataset.edit_conflicts


def test_an_edit_time_written_with_a_zone_still_orders_the_versions(tmp_path):
    """The compiled master writes edit times with ``+00:00``; the device writes them bare.

    Parsed in the first row's format, the zoned time read as no time at all, so the later edit
    could not be shown to be later.
    """

    _archive(
        tmp_path,
        "20260610_11AZ",
        {"observation": _observation("granite", updated_at="2026-06-10T08:00:00")},
    )
    _archive(
        tmp_path,
        "20260613_14EC",
        {"observation": _observation("diorite", updated_at="2026-06-13 17:00:00+00:00")},
    )
    dataset = fm.read_campaign(tmp_path)
    assert dataset.layers["observation"]["rock_type"].tolist() == ["diorite"]
    assert not dataset.edit_conflicts
    (audit,) = dataset.superseded_edits["observation"]
    assert audit["replaced_time"] == "2026-06-10T08:00:00"


def test_two_spellings_of_one_field_that_disagree_are_recorded(tmp_path):
    """GEOL-02: the template's ``Observation_ID`` beside the master's ``obs_id`` in one layer.

    The master spelling is renamed to ``observation_id``, which then differs from the template's
    only by case; folding them kept the first value and dropped the second without a word.
    """

    both = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "Observation_ID": ["A1", "B1"],
            "obs_id": ["A2", None],
            "rock_type": ["granite", "basalt"],
        },
        geometry=[Point(500000, 5100000), Point(500100, 5100000)],
        crs="EPSG:32647",
    )
    _archive(tmp_path, "20260610_11AZ", {"observation": both})

    dataset = fm.read_campaign(tmp_path)
    observations = dataset.layers["observation"]
    assert "observation_id" in observations.columns  # the canonical spelling survives the fold
    (conflict,) = dataset.alias_conflicts["observation"]
    assert conflict["column"] == "observation_id"
    assert conflict["values"] == {"Observation_ID": "A1", "observation_id": "A2"}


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


def _qgis_merged(records):
    """Structure records as QGIS's Merge Vector Layers writes them: each tagged with the name
    and source of the layer it was merged from."""

    source = "D:/merge/Field_merge.gpkg|layername="
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "structure_id": [identifier for identifier, _, _ in records],
            "dip": [60.0] * len(records),
            "note": [note for _, note, _ in records],
            "updated_at": ["2026-05-27T10:26:04"] * len(records),
            "layer": [f"Field_merge — {day}" for _, _, day in records],
            "path": [f"{source}{day}" for _, _, day in records],
        },
        geometry=[Point(500000, 5100000)] * len(records),
        crs="EPSG:32647",
    )


def test_copies_differing_only_in_qgis_merge_columns_are_one_record():
    """Buduunkhad: a device's daily layers each carried the days before them, and QGIS merged
    them, so one reading arrived from two days' layers identical but for ``layer`` and ``path``.
    """

    merged = _qgis_merged(
        [("S1", "contact", "Structure_AZ_20260527"), ("S1", "contact", "Structure_AZ_20260528")]
    )
    result = fm._deduplicate(merged.assign(source_capture=["a", "b"]), "structure")

    assert len(result.frame) == 1 and result.dropped == 1 and not result.conflicts
    assert "edit_conflict" not in result.frame.columns
    (copy,) = result.merge_copies
    assert copy["identifier"] == "S1"
    assert (copy["kept_capture"], copy["copy_capture"]) == ("a", "b")
    assert copy["kept_merge_layer"] == "Field_merge — Structure_AZ_20260527"
    assert copy["copy_merge_layer"] == "Field_merge — Structure_AZ_20260528"
    assert copy["copy_merge_path"].endswith("layername=Structure_AZ_20260528")


def test_merged_copies_whose_content_differs_stay_an_edit_conflict():
    """A note changed between the two days' layers with the edit time unchanged is two versions
    no edit time orders: both are kept and flagged, whatever the merge columns say."""

    merged = _qgis_merged(
        [("S2", "5 m long", "Structure_AZ_20260527"), ("S2", "fracture", "Structure_AZ_20260528")]
    )
    result = fm._deduplicate(merged, "structure")

    assert len(result.frame) == 2 and result.conflicts == ("S2",)
    assert result.frame["edit_conflict"].all() and not result.merge_copies


def test_a_layer_column_alone_is_content_not_merge_provenance():
    """QGIS adds ``layer`` and ``path`` together; a template's own ``layer`` field is a value."""

    merged = _qgis_merged(
        [("S3", "", "Structure_AZ_20260527"), ("S3", "", "Structure_AZ_20260528")]
    ).drop(columns="path")
    result = fm._deduplicate(merged, "structure")

    assert fm.merge_provenance(merged) == ()
    assert len(result.frame) == 2 and result.conflicts == ("S3",)


def test_records_without_identifiers_also_collapse_across_merge_columns():
    merged = _qgis_merged(
        [("", "fault", "Structure_AZ_20260527"), ("", "fault", "Structure_AZ_20260528")]
    ).drop(columns="structure_id")
    result = fm._deduplicate(merged, "structure")

    assert len(result.frame) == 1 and result.dropped == 1
    (copy,) = result.merge_copies
    assert copy["identifier"] == "" and copy["copy_merge_layer"].endswith("20260528")
