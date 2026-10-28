"""GeoPackage styles: a handed-over file must not open in QGIS's random default fill."""

from __future__ import annotations

import sqlite3
from xml.etree import ElementTree as ET

import geopandas as gpd
import pytest
from shapely.geometry import LineString

from mining_pipeline.products import color_ramps, qgis_project


def _gpkg(tmp_path, layer="contours"):
    path = tmp_path / "product.gpkg"
    frame = gpd.GeoDataFrame(
        {"value": [0.0, 50.0, 100.0]},
        geometry=[
            LineString([(0, 0), (1, 1)]),
            LineString([(1, 0), (2, 1)]),
            LineString([(2, 0), (3, 1)]),
        ],
        crs="EPSG:32649",
    )  # ty: ignore[no-matching-overload]
    frame.to_file(path, layer=layer, driver="GPKG")
    return path


def test_graduated_symbols_walk_the_ramp():
    edges, symbols = qgis_project.graduated_symbols(
        "magnitude", -200.0, 900.0, geometry="line", classes=8
    )
    assert len(edges) == 9 and len(symbols) == 8
    assert edges[0] == pytest.approx(-200.0) and edges[-1] == pytest.approx(900.0)
    colours = [props["line_color"] for _, props in symbols]
    assert len(set(colours)) == 8, "every class needs its own colour or the ramp is wasted"
    # low end cold, high end hot: the ramp must not come out reversed
    first = [int(v) for v in colours[0].split(",")[:3]]
    last = [int(v) for v in colours[-1].split(",")[:3]]
    assert first[2] > first[0], "the bottom of a spectral ramp is blue"
    assert last[0] > last[2], "the top of a spectral ramp is not blue"


def test_graduated_symbols_reject_a_backwards_range():
    with pytest.raises(ValueError):
        qgis_project.graduated_symbols("magnitude", 10.0, 10.0, geometry="line")


def test_graduated_qml_is_parseable_and_classified():
    edges, symbols = qgis_project.graduated_symbols(
        "magnitude", 0.0, 100.0, geometry="line", classes=5
    )
    document = qgis_project.graduated_qml("value", edges, symbols, geometry_type=1)
    root = ET.fromstring(document.split("\n", 1)[-1])
    renderer = root.find("renderer-v2")
    assert renderer is not None
    assert renderer.get("type") == "graduatedSymbol"
    assert renderer.get("attr") == "value"
    assert len(renderer.findall(".//range")) == 5
    assert len(renderer.findall(".//symbol")) == 5


def test_graduated_qml_rejects_mismatched_edges():
    _, symbols = qgis_project.graduated_symbols("magnitude", 0.0, 1.0, geometry="line", classes=4)
    with pytest.raises(ValueError):
        qgis_project.graduated_qml("value", [0.0, 1.0], symbols, geometry_type=1)


def test_styles_land_in_the_geopackage_as_defaults(tmp_path):
    path = _gpkg(tmp_path)
    edges, symbols = qgis_project.graduated_symbols(
        "magnitude", 0.0, 100.0, geometry="line", classes=6
    )
    document = qgis_project.graduated_qml("value", edges, symbols, geometry_type=1)
    written = qgis_project.write_geopackage_styles(path, {"contours": document})
    assert written == 1
    with sqlite3.connect(path) as connection:
        rows = connection.execute(
            "select f_table_name, useAsDefault, styleQML from layer_styles"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0][0] == "contours"
    assert rows[0][1] == 1, "a style QGIS does not apply by default is no use to a reader"
    assert "graduatedSymbol" in rows[0][2]


def test_rewriting_a_style_replaces_rather_than_accumulates(tmp_path):
    path = _gpkg(tmp_path)
    document = qgis_project.single_symbol_qml(
        qgis_project.line_symbol("255,0,0,255", 0.4), geometry_type=1
    )
    qgis_project.write_geopackage_styles(path, {"contours": document})
    qgis_project.write_geopackage_styles(path, {"contours": document})
    with sqlite3.connect(path) as connection:
        count = connection.execute("select count(*) from layer_styles").fetchone()[0]
    assert count == 1, "a rebuild must not leave two default styles fighting"


def test_a_malformed_style_is_refused_before_it_reaches_the_file(tmp_path):
    path = _gpkg(tmp_path)
    with pytest.raises(ET.ParseError):
        qgis_project.write_geopackage_styles(path, {"contours": "<qgis><unclosed></qgis>"})
    with sqlite3.connect(path) as connection:
        tables = {
            name
            for (name,) in connection.execute("select name from sqlite_master where type='table'")
        }
    assert "layer_styles" not in tables, "a refused write must not leave the table behind"


def test_missing_geopackage_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        qgis_project.write_geopackage_styles(tmp_path / "absent.gpkg", {"a": "<qgis/>"})


def test_the_ramp_is_the_shared_one_not_a_local_invention():
    edges, symbols = qgis_project.graduated_symbols(
        "magnitude", 0.0, 1.0, geometry="marker", classes=4
    )
    mid = color_ramps.sample("magnitude", 0.125)
    expected = f"{round(mid[0] * 255)},{round(mid[1] * 255)},{round(mid[2] * 255)},255"
    assert symbols[0][1]["color"] == expected


def _class_colours(document: str):
    root = ET.fromstring(document.split("\n", 1)[-1])
    renderer = root.find("renderer-v2")
    assert renderer is not None
    out = []
    for entry in renderer.findall(".//range"):
        symbol = renderer.find(f'.//symbol[@name="{entry.get("symbol")}"]')
        assert symbol is not None
        props = {p.get("k"): p.get("v") for p in symbol.iter("prop")}
        raw = props.get("line_color") or props.get("color") or ""
        low, high = entry.get("lower"), entry.get("upper")
        assert low is not None and high is not None
        out.append(
            (
                (float(low) + float(high)) / 2.0,
                tuple(int(v) for v in raw.split(",")[:3]),
            )
        )
    return out


def test_colour_is_a_function_of_value_not_of_the_layers_own_range():
    """A contour at 400 must be the colour a pixel at 400 is, whatever else the layer holds.

    Colouring each layer across its own min..max is the bug this guards: two layers of the same
    quantity then disagree, and the map contradicts the raster under it.
    """

    stretch = (-214.0, 951.0)
    wide, wide_symbols = qgis_project.graduated_symbols(
        "magnitude", *stretch, geometry="line", edges=[-300.0, 0.0, 400.0, 800.0, 1150.0]
    )
    narrow, narrow_symbols = qgis_project.graduated_symbols(
        "magnitude", *stretch, geometry="line", edges=[0.0, 400.0]
    )
    wide_doc = qgis_project.graduated_qml("v", wide, wide_symbols, geometry_type=1)
    narrow_doc = qgis_project.graduated_qml("v", narrow, narrow_symbols, geometry_type=1)
    # the 0..400 class exists in both; it must be the same colour in both
    wide_colour = dict(_class_colours(wide_doc))[200.0]
    narrow_colour = dict(_class_colours(narrow_doc))[200.0]
    assert wide_colour == narrow_colour


def test_explicit_edges_are_coloured_at_their_own_midpoints():
    edges = [-1000.0, 0.0, 500.0, 5000.0]
    returned, symbols = qgis_project.graduated_symbols(
        "magnitude", 0.0, 500.0, geometry="fill", edges=edges, outline=False
    )
    assert list(returned) == edges
    document = qgis_project.graduated_qml("v", returned, symbols, geometry_type=2)
    for midpoint, colour in _class_colours(document):
        position = min(1.0, max(0.0, (midpoint - 0.0) / 500.0))
        red, green, blue = color_ramps.sample("magnitude", position)
        expected = (round(red * 255), round(green * 255), round(blue * 255))
        assert colour == expected


def test_edges_that_do_not_increase_are_refused():
    with pytest.raises(ValueError):
        qgis_project.graduated_symbols(
            "magnitude", 0.0, 10.0, geometry="line", edges=[0.0, 5.0, 5.0, 10.0]
        )


def test_the_file_is_not_left_locked_after_writing_styles(tmp_path):
    """sqlite3's context manager commits without closing, and Windows then holds the file.

    A deliverable that cannot be moved after it is styled is worse than an unstyled one.
    """

    path = _gpkg(tmp_path)
    document = qgis_project.single_symbol_qml(
        qgis_project.line_symbol("255,0,0,255", 0.4), geometry_type=1
    )
    qgis_project.write_geopackage_styles(path, {"contours": document})
    moved = tmp_path / "moved.gpkg"
    path.rename(moved)  # raises PermissionError on Windows if the handle leaked
    assert moved.is_file()


def test_asking_for_classes_and_edges_at_once_is_refused():
    """Honouring one and dropping the other silently is how a caller gets a count it never asked for."""

    with pytest.raises(ValueError):
        qgis_project.graduated_symbols(
            "magnitude", 0.0, 100.0, geometry="line", classes=7, edges=[0.0, 50.0, 100.0]
        )
