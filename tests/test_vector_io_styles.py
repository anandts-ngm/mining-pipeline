"""Styles attached at the shared write point, so a handed-over layer looks like itself."""

from __future__ import annotations

import sqlite3
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import LineString, Point, Polygon

from mining_pipeline.core.spatial import vector_io
from mining_pipeline.products import color_ramps, qgis_project


def _attr(element, name: str) -> str:
    """An attribute that must be there; ElementTree types every one as optional."""

    value = element.get(name)
    assert value is not None, f"the renderer is missing {name!r}"
    return value


def _lines(count: int = 20):
    return gpd.GeoDataFrame(
        {"anomaly_nt": np.linspace(-300.0, 900.0, count)},
        geometry=[LineString([(i, 0), (i + 1, 1)]) for i in range(count)],
        crs="EPSG:32649",
    )  # ty: ignore[no-matching-overload]


def _points(count: int = 20):
    return gpd.GeoDataFrame(
        {"residual_nt": np.linspace(-500.0, 500.0, count)},
        geometry=[Point(i, i) for i in range(count)],
        crs="EPSG:32649",
    )  # ty: ignore[no-matching-overload]


def test_a_layer_written_without_a_style_carries_none(tmp_path):
    path = vector_io.write_layer(_lines(), tmp_path / "plain.gpkg", "contours")
    with sqlite3.connect(path) as connection:
        tables = {
            name
            for (name,) in connection.execute("select name from sqlite_master where type='table'")
        }
    assert "layer_styles" not in tables, "styling must stay opt-in, not appear by surprise"


def test_a_style_travels_with_the_layer(tmp_path):
    frame = _lines()
    path = qgis_project.write_styled_layer(
        frame,
        tmp_path / "styled.gpkg",
        "contours",
        style=qgis_project.value_style(frame, "anomaly_nt"),
    )
    with sqlite3.connect(path) as connection:
        row = connection.execute(
            "select f_table_name, useAsDefault, styleQML from layer_styles"
        ).fetchone()
    assert row[0] == "contours"
    assert row[1] == 1
    assert "graduatedSymbol" in row[2]


def test_geometry_decides_the_symbol_kind(tmp_path):
    line_doc = qgis_project.value_style(_lines(), "anomaly_nt")
    point_doc = qgis_project.value_style(_points(), "residual_nt")
    assert "SimpleLine" in line_doc and "SimpleMarker" not in line_doc
    assert "SimpleMarker" in point_doc and "SimpleLine" not in point_doc
    assert "<layerGeometryType>1</layerGeometryType>" in line_doc
    assert "<layerGeometryType>0</layerGeometryType>" in point_doc


def test_a_signed_quantity_gets_a_diverging_ramp_centred_on_zero():
    """A polarity map with its break off zero invents a boundary that is not there."""

    frame = _points()
    document = qgis_project.value_style(frame, "residual_nt", quantity="residual_nt")
    root = ET.fromstring(document.split("\n", 1)[-1])
    renderer = root.find("renderer-v2")
    assert renderer is not None
    ranges = renderer.findall(".//range")
    low = float(_attr(ranges[0], "lower"))
    high = float(_attr(ranges[-1], "upper"))
    assert low == pytest.approx(-high), "a diverging stretch has to be symmetric"
    # midpoint class should be the ramp's own midpoint colour, i.e. near-white
    middle = renderer.find(f'.//symbol[@name="{_attr(ranges[len(ranges) // 2], "symbol")}"]')
    assert middle is not None
    props = {_attr(p, "k"): _attr(p, "v") for p in middle.iter("prop")}
    red, green, blue = (int(v) for v in props["color"].split(",")[:3])
    assert min(red, green, blue) > 150, "the centre of a diverging ramp is pale, not saturated"


def test_an_explicit_stretch_wins_so_vector_and_raster_agree():
    frame = _lines()
    document = qgis_project.value_style(frame, "anomaly_nt", minimum=-214.0, maximum=951.0)
    root = ET.fromstring(document.split("\n", 1)[-1])
    renderer = root.find("renderer-v2")
    assert renderer is not None
    ranges = renderer.findall(".//range")
    assert float(_attr(ranges[0], "lower")) == pytest.approx(-214.0)
    assert float(_attr(ranges[-1], "upper")) == pytest.approx(951.0)
    # and the colour is the ramp's colour for that value, not for the column's own range
    first = renderer.find(f'.//symbol[@name="{_attr(ranges[0], "symbol")}"]')
    assert first is not None
    props = {_attr(p, "k"): _attr(p, "v") for p in first.iter("prop")}
    mid = (-214.0 + float(_attr(ranges[0], "upper"))) / 2.0
    expected = color_ramps.sample("magnitude", (mid + 214.0) / (951.0 + 214.0))
    got = tuple(int(v) for v in props["line_color"].split(",")[:3])
    want = tuple(round(channel * 255) for channel in expected)
    # one count of slack: both sides quantise the same float to 0-255 independently
    assert all(abs(a - b) <= 1 for a, b in zip(got, want, strict=True)), f"{got} vs {want}"


def test_a_missing_column_is_named(tmp_path):
    with pytest.raises(KeyError):
        qgis_project.value_style(_lines(), "not_a_column")


def test_a_column_with_no_finite_values_is_refused():
    frame = _lines()
    frame["anomaly_nt"] = np.nan
    with pytest.raises(ValueError):
        qgis_project.value_style(frame, "anomaly_nt")


def test_mixed_geometry_is_refused_rather_than_guessed():
    frame = gpd.GeoDataFrame(
        {"v": [1.0, 2.0]},
        geometry=[Point(0, 0), Polygon([(0, 0), (1, 0), (1, 1)])],
        crs="EPSG:32649",
    )  # ty: ignore[no-matching-overload]
    with pytest.raises(ValueError):
        qgis_project.value_style(frame, "v")
