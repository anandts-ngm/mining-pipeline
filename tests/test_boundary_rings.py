"""A licence delivered as a closed ring has to become the area it encloses."""

from __future__ import annotations

import geopandas as gpd
import pytest
from shapely.geometry import LineString, MultiLineString, Polygon

from mining_pipeline.core.spatial import vector_io

EPSG = 32646
RING = [
    (444_931.0, 5_094_215.0),
    (462_143.0, 5_094_215.0),
    (462_143.0, 5_108_896.0),
    (444_931.0, 5_108_896.0),
    (444_931.0, 5_094_215.0),
]


def _write(tmp_path, geometry, name="boundary.gpkg"):
    path = tmp_path / name
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"Name": ["XV-022905"]}, geometry=[geometry], crs=f"EPSG:{EPSG}"
    ).to_file(path, driver="GPKG")
    return path


def test_a_closed_linestring_licence_becomes_a_polygon(tmp_path):
    """Google Earth round trips deliver the ring, not the ground inside it.

    Read as a line the boundary encloses nothing, so every point-in-polygon test is false and the
    failure surfaces far downstream as an empty clip - "all readings are outside the licence" -
    rather than as a problem with the boundary itself.
    """

    path = _write(tmp_path, LineString(RING))
    result = vector_io.read_boundary_with_provenance(path, assume_epsg=EPSG)

    assert result.closed_rings_polygonised
    geometry = result.gdf.geometry.iloc[0]
    assert geometry.geom_type == "Polygon"
    assert geometry.is_valid
    assert geometry.area == pytest.approx((462_143.0 - 444_931.0) * (5_108_896.0 - 5_094_215.0))
    # The attributes travel with it; only the geometry changed.
    assert result.gdf["Name"].iloc[0] == "XV-022905"


def test_a_polygon_boundary_is_left_exactly_as_it_came(tmp_path):
    path = _write(tmp_path, Polygon(RING))
    result = vector_io.read_boundary_with_provenance(path, assume_epsg=EPSG)

    assert not result.closed_rings_polygonised
    assert result.gdf.geometry.iloc[0].geom_type == "Polygon"


def test_an_open_line_is_not_closed_for_the_caller(tmp_path):
    """An unclosed line may be a traverse or a truncated export, not a licence.

    Joining its ends would invent an edge nobody surveyed, so it is left alone and whatever reads
    it fails on its own terms.
    """

    path = _write(tmp_path, LineString(RING[:-1]))
    result = vector_io.read_boundary_with_provenance(path, assume_epsg=EPSG)

    assert not result.closed_rings_polygonised
    assert result.gdf.geometry.iloc[0].geom_type == "LineString"
    assert result.gdf.geometry.iloc[0].area == 0.0


def test_several_closed_rings_become_several_areas(tmp_path):
    second = [(x + 30_000.0, y) for x, y in RING]
    path = _write(tmp_path, MultiLineString([RING, second]))
    result = vector_io.read_boundary_with_provenance(path, assume_epsg=EPSG)

    assert result.closed_rings_polygonised
    geometry = result.gdf.geometry.iloc[0]
    assert geometry.geom_type == "MultiPolygon"
    assert geometry.area > 0.0


def test_read_boundary_returns_the_polygonised_frame(tmp_path):
    """The plain reader is what the phases call, so the repair has to reach it too."""

    path = _write(tmp_path, LineString(RING))
    gdf = vector_io.read_boundary(path, assume_epsg=EPSG)
    assert gdf.geometry.iloc[0].geom_type == "Polygon"
    assert gdf.geometry.area.sum() > 0.0


def test_a_polygonised_boundary_carries_no_third_ordinate(tmp_path):
    """KML writes longitude, latitude, altitude; a licence never meant the altitude.

    Keeping it produces a polygon whose rings yield three values per vertex, which breaks every
    consumer reading a boundary as ``x, y`` - including the 3-D scene, where it surfaced as an
    unpack error far from anything to do with the boundary.
    """

    ring_3d = [(x, y, 0.0) for x, y in RING]
    path = _write(tmp_path, LineString(ring_3d))
    result = vector_io.read_boundary_with_provenance(path, assume_epsg=EPSG)

    geometry = result.gdf.geometry.iloc[0]
    assert result.closed_rings_polygonised
    assert geometry.geom_type == "Polygon"
    assert not geometry.has_z
    # The consumers' own idiom has to work.
    for x, y in geometry.exterior.coords:
        assert isinstance(x, float) and isinstance(y, float)
    assert geometry.area > 0.0


def _bare(tmp_path, name):
    """A boundary file whose layer reports no CRS."""

    path = tmp_path / name
    gpd.GeoDataFrame({"Name": ["XV-022905"]}, geometry=[Polygon(RING)]).to_file(path)  # ty: ignore[no-matching-overload]
    return path


@pytest.mark.parametrize("name", ["bare.gpkg", "bare.shp"])
def test_a_boundary_without_a_crs_is_refused_unless_one_is_declared(tmp_path, name):
    """Projected numbers stamped with the geographic default would put the licence nowhere: a
    file that reports no CRS takes the one its configuration declares, and only KML, whose
    coordinates are longitude and latitude by definition, falls back to the geographic CRS."""

    path = _bare(tmp_path, name)
    with pytest.raises(ValueError, match="declares no CRS"):
        vector_io.read_boundary(path)
    with pytest.raises(ValueError, match="declares no CRS"):
        vector_io.read_boundary_in(path, EPSG)

    result = vector_io.read_boundary_with_provenance(path, declared_epsg=EPSG)
    assert result.gdf.crs.to_epsg() == EPSG
    assert result.crs_evidence == "configured-assumption"
    assert result.gdf.geometry.iloc[0].bounds == pytest.approx(
        (444_931.0, 5_094_215.0, 462_143.0, 5_108_896.0)
    )


def test_a_declared_crs_never_overrides_the_one_a_file_reports(tmp_path):
    path = _write(tmp_path, Polygon(RING))
    result = vector_io.read_boundary_with_provenance(path, declared_epsg=4326)

    assert result.gdf.crs.to_epsg() == EPSG
    assert result.crs_evidence == "reader-reported"


def test_a_kml_boundary_is_read_on_wgs84(tmp_path):
    path = tmp_path / "licence.kml"
    lonlat = Polygon([(97.10, 45.90), (97.30, 45.90), (97.30, 46.00), (97.10, 46.00)])
    gpd.GeoDataFrame({"Name": ["XV-022905"]}, geometry=[lonlat], crs="EPSG:4326").to_file(  # ty: ignore[no-matching-overload]
        path, driver="KML"
    )

    frame = vector_io.read_boundary(path)
    assert frame.crs.to_epsg() == 4326
    assert frame.geometry.iloc[0].bounds == pytest.approx((97.10, 45.90, 97.30, 46.00))
    projected = vector_io.read_boundary_in(path, EPSG)
    assert projected.crs.to_epsg() == EPSG


def test_a_named_boundary_layer_is_read_rather_than_the_first(tmp_path):
    path = tmp_path / "areas.gpkg"
    shifted = Polygon([(x + 50_000.0, y) for x, y in RING])
    gpd.GeoDataFrame({"Name": ["other"]}, geometry=[shifted], crs=f"EPSG:{EPSG}").to_file(  # ty: ignore[no-matching-overload]
        path, layer="first", driver="GPKG"
    )
    gpd.GeoDataFrame({"Name": ["licence"]}, geometry=[Polygon(RING)], crs=f"EPSG:{EPSG}").to_file(  # ty: ignore[no-matching-overload]
        path, layer="licence", driver="GPKG"
    )

    assert vector_io.read_boundary(path)["Name"].iloc[0] == "other"
    assert vector_io.read_boundary(path, layer="licence")["Name"].iloc[0] == "licence"
