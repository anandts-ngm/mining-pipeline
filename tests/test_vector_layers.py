"""Layer inspection and typed layer writing through pyogrio, the pipeline's only vector engine."""

from __future__ import annotations

import sqlite3

import geopandas as gpd
import pytest
from pyproj import CRS
from shapely.geometry import LineString, Point, Polygon

from mining_pipeline.core.spatial import vector_io

UTM49 = CRS.from_epsg(32649).to_wkt()


def _column_types(path, table):
    with sqlite3.connect(path) as connection:
        return {row[1]: row[2] for row in connection.execute(f'PRAGMA table_info("{table}")')}


def test_typed_layers_keep_their_schema_with_no_features(tmp_path):
    package = tmp_path / "schema.gpkg"
    fields = {"id": "int", "value": "float", "name": "str"}
    vector_io.write_typed_layer(package, "points", "Point", fields, crs_wkt=UTM49)
    vector_io.write_typed_layer(package, "readings", None, fields)

    assert vector_io.layer_names(package) == ["points", "readings"]
    points = vector_io.layer_info(package, "points")
    assert points.geometry_type == "Point" and points.feature_count == 0
    assert points.fields == ("id", "value", "name")
    assert CRS.from_user_input(points.crs).to_epsg() == 32649
    table = vector_io.layer_info(package, "readings")
    assert table.geometry_type is None and table.crs is None
    # The declared types reach the file even though no value was written.
    assert _column_types(package, "points") == {
        "fid": "INTEGER",
        "geom": "POINT",
        "id": "INTEGER",
        "value": "REAL",
        "name": "TEXT",
    }


def test_records_round_trip_with_null_geometry_and_null_values(tmp_path):
    package = tmp_path / "records.gpkg"
    vector_io.write_typed_layer(
        package,
        "planned",
        "Point",
        {"name": "str", "depth_m": "float"},
        [
            {"geometry": Point(684121.5, 5453280.2), "name": "C19", "depth_m": 203.5},
            {"geometry": None, "name": "pending", "depth_m": None},
        ],
        crs_wkt=UTM49,
    )

    assert vector_io.read_records(package, "planned") == [
        {"name": "C19", "depth_m": 203.5},
        {"name": "pending", "depth_m": None},
    ]
    frame = gpd.read_file(package, layer="planned")
    assert frame.geometry.iloc[0] == Point(684121.5, 5453280.2)
    assert frame.geometry.iloc[1] is None


def test_unknown_geometry_layer_accepts_mixed_types_and_reports_bounds(tmp_path):
    package = tmp_path / "mixed.gpkg"
    vector_io.write_typed_layer(
        package,
        "support",
        "Unknown",
        {"rule_id": "str"},
        [
            {"geometry": Polygon([(0, 0), (10, 0), (10, 5)]), "rule_id": "a"},
            {"geometry": LineString([(20, 20), (30, 25)]), "rule_id": "b"},
        ],
        crs_wkt=UTM49,
    )

    info = vector_io.layer_info(package, "support", bounds=True)
    assert info.geometry_type == "Unknown" and info.feature_count == 2
    assert info.bounds == (0.0, 0.0, 30.0, 25.0)
    assert vector_io.layer_info(package, "support").bounds is None


def test_three_dimensional_layers_report_their_flat_geometry_type(tmp_path):
    package = tmp_path / "bodies.gpkg"
    gpd.GeoDataFrame(
        {"body": ["b1"]}, geometry=[LineString([(0, 0, 900), (5, 5, 880)])], crs="EPSG:32649"
    ).to_file(package, layer="traces")  # ty: ignore[no-matching-overload]

    info = vector_io.layer_info(package, "traces")
    assert info.geometry_type == "LineString Z"
    assert info.flat_geometry_type == "LineString"


def test_adding_a_layer_keeps_the_others_and_rewriting_one_replaces_it(tmp_path):
    package = tmp_path / "package.gpkg"
    vector_io.write_typed_layer(package, "a", None, {"n": "int"}, [{"n": 1}])
    vector_io.write_typed_layer(package, "b", None, {"n": "int"}, [{"n": 2}, {"n": 3}])
    vector_io.write_typed_layer(package, "a", None, {"n": "int"}, [{"n": 4}])

    # GDAL drops and recreates a rewritten layer, so it moves to the end of the listing.
    assert vector_io.layer_names(package) == ["b", "a"]
    assert vector_io.read_records(package, "a") == [{"n": 4}]
    assert vector_io.layer_info(package, "b").feature_count == 2


@pytest.mark.parametrize(
    ("geometry_type", "fields"),
    [("Triangle", {"n": "int"}), ("Point", {"n": "date"}), ("Point", {"n": "str:32"})],
)
def test_unsupported_schemas_are_refused(tmp_path, geometry_type, fields):
    with pytest.raises(ValueError, match="unsupported"):
        vector_io.write_typed_layer(tmp_path / "x.gpkg", "x", geometry_type, fields)


def test_unreadable_datasets_raise_a_value_error(tmp_path):
    missing = tmp_path / "missing.gpkg"
    package = tmp_path / "present.gpkg"
    vector_io.write_typed_layer(package, "a", None, {"n": "int"})

    for call in (
        lambda: vector_io.layer_names(missing),
        lambda: vector_io.layer_info(missing),
        lambda: vector_io.layer_info(package, "absent"),
        lambda: vector_io.read_attributes(package, "absent"),
    ):
        with pytest.raises(vector_io.VectorDatasetError):
            call()
    assert issubclass(vector_io.VectorDatasetError, ValueError)


def test_kml_boundary_reads_without_enabling_drivers(tmp_path):
    kml = tmp_path / "licence.kml"
    kml.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<kml xmlns="http://www.opengis.net/kml/2.2"><Document><Placemark><name>L1</name>'
        "<Polygon><outerBoundaryIs><LinearRing><coordinates>"
        "113.5,49.2,0 113.6,49.2,0 113.6,49.3,0 113.5,49.3,0 113.5,49.2,0"
        "</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark></Document></kml>",
        encoding="utf-8",
    )

    result = vector_io.read_boundary_with_provenance(kml)

    assert result.source_epsg == 4326 and len(result.gdf) == 1
    assert result.gdf.geometry.iloc[0].geom_type == "Polygon"
    assert result.gdf.geometry.iloc[0].bounds == pytest.approx((113.5, 49.2, 113.6, 49.3))
