"""Delivered IP lines: discovery, georeferencing, support products, and their place in the chain."""

from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip import survey as ip_survey
from tests.helpers.ip import _write_line

EPSG = 32649


def test_discovery_needs_the_reading_header_and_a_station_file(tmp_path):
    _write_line(tmp_path / "IP")
    # A table with the right name but the wrong header is not an IP line.
    pd.DataFrame({"a": [1]}).to_excel(tmp_path / "IP" / "OTHER_data.xlsx", index=False)
    # A proper table with no station file beside it cannot be placed and is skipped.
    lonely = tmp_path / "lonely"
    lonely.mkdir()
    pd.DataFrame({"X": [0.0], "Y": [1.0], "Resistivity": [5.0], "I.P.": [1.0]}).to_excel(
        lonely / "ZN-T9_data.xlsx", index=False
    )

    deliveries = ip_survey.discover_ip_lines(tmp_path)

    assert [d.line_id for d in deliveries] == ["ZN-T1"]
    delivery = deliveries[0]
    assert delivery.stations.name == "ZN-T1_point.xlsx"
    assert delivery.topography is not None and delivery.raw_binary is not None
    assert [p.name for p in delivery.section_images] == ["ZN-T1_res2d.jpg"]
    assert len(delivery.source_files) == 5
    assert ip_survey.discover_ip_lines(tmp_path / "missing") == ()


def test_readings_are_placed_along_the_line_at_their_pseudo_depth(tmp_path):
    delivery = ip_survey.discover_ip_lines(_write_line(tmp_path / "IP"))[0]
    stations = ip_survey.read_stations(delivery, epsg=EPSG, source_crs=EPSG)
    readings = ip_survey.georeference_readings(ip_survey.read_readings(delivery), stations)

    assert (
        list(stations["station_m"])[:3] == [-100.0, -50.0, 0.0] and stations.crs.to_epsg() == EPSG
    )
    first = readings.iloc[0]
    # x = -50 sits at station -50: easting 599 950, on the line, 12.5 m below the ground there.
    assert (first["x_m"], first["easting"], first["northing"]) == (-50.0, 599_950.0, 5_000_000.0)
    assert first["ground_elevation_m"] == 1002.0 and first["block_depth_m"] == pytest.approx(12.5)
    # A reading between stations is interpolated: x = 25 lies a quarter of the way from 0 to 50? No,
    # halfway between the 0 and 50 m stations, so its ground is the mean of theirs.
    mid = readings[readings["x_m"] == 25.0].iloc[0]
    assert mid["easting"] == 600_025.0 and mid["ground_elevation_m"] == pytest.approx(1005.0)
    assert mid["log10_resistivity"] == pytest.approx(math.log10(mid["resistivity_ohm_m"]))
    assert readings["inside_line"].all()
    assert readings.crs.to_epsg() == EPSG

    record = ip_survey.line_record(delivery, stations, readings)
    assert record["station_count"] == 11 and record["electrode_spacing_m"] == 50.0
    assert record["length_m"] == 500.0 and record["instrument"] == "Elrec Pro"
    assert record["acquired_local"] == "9/6/2026 8:49:51 PM"
    assert record["inversion_delivered_as"] == "image only"
    assert record["max_block_depth_m"] == 50.0


def test_interpolation_extends_linearly_past_the_end_stations():
    chain = np.array([0.0, 100.0, 200.0])
    values = np.array([10.0, 20.0, 40.0])
    out = ip_survey._interpolate(np.array([-50.0, 50.0, 250.0]), chain, values)
    assert out.tolist() == [5.0, 15.0, 50.0]


def test_support_products_are_written_read_back_and_carried_by_atlas_and_project(tmp_path):
    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.core.spatial import vector_io

    source = tmp_path / "source"
    _write_line(source / "IP")
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(599_000.0, 4_999_000.0, 601_000.0, 5_001_000.0)],
        crs=f"EPSG:{EPSG}",
    )
    out = tmp_path / "deliverables"

    support = ip_survey.build_ip_line_support(
        source,
        out,
        data_prefix="XV_Test",
        target_epsg=EPSG,
        boundary=boundary,
        station_source_crs=EPSG,
    )

    assert support is not None and support.line_count == 1 and support.block_count == 30
    assert support.manifest is not None and support.geopackage is not None
    assert [p.name for p in support.outputs] == [
        "XV_Test_Phase11_IP_Line_Support_v01.gpkg",
        "XV_Test_Phase11_IP_Line_Support_v01.json",
        "XV_Test_IP_ZN-T1_res2d.jpg",
    ]
    assert vector_io.layer_names(support.geopackage) == [
        "ip_line",
        "ip_station",
        "ip_delivered_model_block",
    ]
    manifest = json.loads(support.manifest.read_text(encoding="utf-8"))
    assert manifest["lines"][0]["intersects_licence"] is True
    assert (
        manifest["quality"]["model_blocks"] == 30
        and manifest["quality"]["non_positive_resistivity"] == 0
    )
    assert {s["role"] for s in manifest["sources"]} == {
        "delivered inverted model table (block centres)",
        "station coordinates",
        "topography along the line",
        "receiver raw file",
        "delivered inverted section (image)",
    }
    assert all(len(s["sha256"]) == 64 for s in manifest["sources"])
    assert support.notes[0].startswith("IP line ZN-T1: 11 stations over 500 m at 50 m spacing")

    loaded = ip_survey.load_ip_support(out, "XV_Test")
    assert loaded is not None and loaded.block_count == 30 and loaded.line_count == 1
    assert loaded.images == (out / "XV_Test_IP_ZN-T1_res2d.jpg",)
    assert ip_survey.load_ip_support(out, "other") is None
    assert (
        ip_survey.build_ip_line_support(tmp_path / "empty", out, data_prefix="X", target_epsg=EPSG)
        is None
    )

    # The QGIS project lists the three layers in their own group, read-only.
    from mining_pipeline.products import magnetics as magnetic_products

    layers = magnetic_products._ip_qgis_layers(out / "project.qgz", out, "XV_Test")
    assert [layer.name for layer in layers] == [
        "ZN-T1 - acquired IP line",
        "ZN-T1 - IP station",
        "ZN-T1 - IP delivered model block (contractor inversion)",
    ]
    assert all(layer.subset_string == "\"line_id\" = 'ZN-T1'" for layer in layers)
    assert all(layer.group == magnetic_products.IP_GROUP and layer.read_only for layer in layers)
    assert magnetic_products._ip_qgis_layers(out / "project.qgz", out, "nobody") == ()

    # The scene names each line on the ground and says how it was inverted.
    loaded = ip_survey.load_ip_support(out, "XV_Test")
    assert loaded is not None
    overlays = ip_survey.scene_overlays(loaded, {"ZN-T1"}, set())
    assert len(overlays) == 1 and overlays[0]["classes"][0]["key"] == "ZN-T1"
    assert overlays[0]["classes"][0]["label"].startswith("ZN-T1 - inverted 2.5-D (")
    assert all(ring["label"] == "ZN-T1 (inverted 2.5-D)" for ring in overlays[0]["rings"])
    both = ip_survey.scene_overlays(loaded, {"ZN-T1"}, {"ZN-T1"})
    assert both[0]["rings"][0]["label"] == "ZN-T1 (inverted 2.5-D + 3-D)"
    none = ip_survey.scene_overlays(loaded)
    assert "not inverted by the pipeline" in none[0]["classes"][0]["label"]
    assert ip_survey.scene_overlays(None) == []
    # Nothing inverted yet in this folder: the coverage reads the products, not the intent.
    assert ip_survey.inversion_coverage(out, "XV_Test") == (frozenset(), frozenset())


def test_a_line_delivered_without_the_data_suffix_is_still_discovered(tmp_path):
    """ZN-L1 arrived as ``ZN-L1_data.xls`` and ZN-L6 as plain ``ZN-L6.xls``.

    Globbing the ``_data`` spelling alone left the second line on disk and invisible, which
    is indistinguishable from never having pulled it.
    """

    folder = _write_line(tmp_path / "IP", line_id="ZN-T6")
    (folder / "ZN-T6_data.xlsx").rename(folder / "ZN-T6.xlsx")

    deliveries = ip_survey.discover_ip_lines(tmp_path)

    assert [d.line_id for d in deliveries] == ["ZN-T6"]
    assert deliveries[0].readings is not None and deliveries[0].readings.name == "ZN-T6.xlsx"
    assert deliveries[0].stations.name == "ZN-T6_point.xlsx"
    assert deliveries[0].raw_binary is not None


def test_the_data_spelling_wins_where_a_folder_carries_both(tmp_path):
    folder = _write_line(tmp_path / "IP", line_id="ZN-T7")
    import shutil

    shutil.copy(folder / "ZN-T7_data.xlsx", folder / "ZN-T7.xlsx")

    deliveries = ip_survey.discover_ip_lines(tmp_path)

    assert [d.line_id for d in deliveries] == ["ZN-T7"]
    assert deliveries[0].readings is not None and deliveries[0].readings.name == "ZN-T7_data.xlsx"
