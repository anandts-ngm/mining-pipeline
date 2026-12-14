"""Public GIS handoffs retain native coordinates instead of relabelling them."""

from __future__ import annotations

import math
import sqlite3
import zipfile
from xml.etree import ElementTree as ET

import pytest
from pyproj import CRS
from pyproj.exceptions import ProjError
from shapely.geometry import Polygon

from mining_pipeline.core.spatial import vector_io
from mining_pipeline.products import qgis_project


def _polygon_package(path, *, crs="EPSG:4326", coordinates=None):
    coordinates = coordinates or [(92.99, 45.99), (93.01, 45.99), (93.01, 46.01), (92.99, 46.01)]
    vector_io.write_typed_layer(
        path,
        "boundary",
        "Polygon",
        {"name": "str"},
        [{"geometry": Polygon(coordinates), "name": "observed"}],
        crs_wkt=CRS.from_user_input(crs).to_wkt() if crs else None,
    )


def _xml(path):
    with zipfile.ZipFile(path) as archive:
        return ET.fromstring(
            archive.read(next(name for name in archive.namelist() if name.endswith(".qgs")))
        )


def _utm46(lon, lat):
    """Independent WGS84 transverse-Mercator series for the local test footprint."""
    a, flattening, scale = 6378137.0, 1 / 298.257223563, 0.9996
    eccentricity2 = flattening * (2 - flattening)
    second = eccentricity2 / (1 - eccentricity2)
    phi = math.radians(lat)
    sin_phi, cos_phi, tan_phi = math.sin(phi), math.cos(phi), math.tan(phi)
    radius = a / math.sqrt(1 - eccentricity2 * sin_phi**2)
    t, c, alpha = tan_phi**2, second * cos_phi**2, cos_phi * math.radians(lon - 93)
    meridian = a * (
        (1 - eccentricity2 / 4 - 3 * eccentricity2**2 / 64 - 5 * eccentricity2**3 / 256) * phi
        - (3 * eccentricity2 / 8 + 3 * eccentricity2**2 / 32 + 45 * eccentricity2**3 / 1024)
        * math.sin(2 * phi)
        + (15 * eccentricity2**2 / 256 + 45 * eccentricity2**3 / 1024) * math.sin(4 * phi)
        - 35 * eccentricity2**3 / 3072 * math.sin(6 * phi)
    )
    easting = 500000 + scale * radius * (
        alpha
        + (1 - t + c) * alpha**3 / 6
        + (5 - 18 * t + t**2 + 72 * c - 58 * second) * alpha**5 / 120
    )
    northing = scale * (
        meridian
        + radius
        * tan_phi
        * (
            alpha**2 / 2
            + (5 - t + 9 * c + 4 * c**2) * alpha**4 / 24
            + (61 - 58 * t + t**2 + 600 * c - 330 * second) * alpha**6 / 720
        )
    )
    return easting, northing


def test_public_geopackage_helper_and_qgz_keep_native_crs_and_transform_extent(tmp_path):
    source = tmp_path / "geographic.gpkg"
    _polygon_package(source)
    project = tmp_path / "project.qgz"
    layers, extent = qgis_project.layers_from_geopackages(project, ((source, "Observed"),))
    qgis_project.write_layered_qgz(
        project, epsg=32646, title="Observed", layers=layers, initial_extent=extent
    )
    document = _xml(project)

    assert document.findtext("projectlayers/maplayer/srs/spatialrefsys/authid") == "EPSG:4326"
    assert document.findtext("projectCrs/spatialrefsys/authid") == "EPSG:32646"
    expected = [_utm46(lon, lat) for lon in (92.99, 93.0, 93.01) for lat in (45.99, 46.01)]
    expected_bounds = (
        min(x for x, _ in expected),
        min(y for _, y in expected),
        max(x for x, _ in expected),
        max(y for _, y in expected),
    )
    actual = tuple(
        float(document.findtext(f"mapcanvas/extent/{axis}"))
        for axis in ("xmin", "ymin", "xmax", "ymax")
    )
    assert actual == pytest.approx(expected_bounds, abs=0.5)


def test_public_mixed_native_layers_align_in_one_explicit_qgz_project(tmp_path):
    geographic, projected = tmp_path / "geographic.gpkg", tmp_path / "projected.gpkg"
    _polygon_package(geographic)
    control = [
        _utm46(lon, lat)
        for lon, lat in ((92.99, 45.99), (93.01, 45.99), (93.01, 46.01), (92.99, 46.01))
    ]
    _polygon_package(projected, crs="EPSG:32646", coordinates=control)
    project = tmp_path / "combined.qgz"
    layers, extent = qgis_project.layers_from_geopackages(
        project, ((geographic, "Source"), (projected, "Derived"))
    )
    qgis_project.write_layered_qgz(
        project, epsg=32646, title="Combined", layers=layers, initial_extent=extent
    )
    document = _xml(project)
    assert {
        layer.findtext("srs/spatialrefsys/authid")
        for layer in document.findall("projectlayers/maplayer")
    } == {"EPSG:4326", "EPSG:32646"}
    xmin = float(document.findtext("mapcanvas/extent/xmin"))
    assert 498000 < xmin < 500000


def test_public_custom_crs_is_preserved_as_wkt(tmp_path):
    custom = CRS.from_proj4(
        "+proj=tmerc +lat_0=0 +lon_0=93.123 +k=0.9996 +x_0=500000 +y_0=0 +ellps=WGS84 +units=m +no_defs"
    )
    assert custom.to_epsg() is None
    source = tmp_path / "custom.gpkg"
    _polygon_package(
        source,
        crs=custom,
        coordinates=[(500000, 5094000), (500100, 5094000), (500100, 5094100), (500000, 5094100)],
    )
    project = tmp_path / "custom.qgz"
    layers, extent = qgis_project.layers_from_geopackages(project, ((source, "Custom"),))
    qgis_project.write_layered_qgz(
        project, epsg=32646, title="Custom", layers=layers, initial_extent=extent
    )
    document = _xml(project)
    native = document.findtext("projectlayers/maplayer/srs/spatialrefsys/wkt")
    assert CRS.from_wkt(native).equals(custom)
    assert document.findtext("projectlayers/maplayer/srs/spatialrefsys/authid") != "EPSG:32646"


@pytest.mark.parametrize("name", ["Undefined Mine Grid", "Mine Undefined Local Grid"])
def test_public_defined_crs_with_undefined_name_retains_native_definition(tmp_path, name):
    custom = CRS.from_proj4(
        "+proj=tmerc +lat_0=0 +lon_0=93.123 +k=0.9996 +x_0=500000 +y_0=0 +ellps=WGS84 +units=m +no_defs"
    )
    custom = CRS.from_wkt(custom.to_wkt().replace('PROJCRS["unknown"', f'PROJCRS["{name}"', 1))
    assert custom.name == name and custom.to_epsg() is None
    source = tmp_path / "defined.gpkg"
    _polygon_package(
        source,
        crs=custom,
        coordinates=[(500000, 5094000), (500100, 5094000), (500100, 5094100), (500000, 5094100)],
    )
    connection = sqlite3.connect(source)
    try:
        declaration = connection.execute(
            "SELECT s.srs_id, s.definition FROM gpkg_geometry_columns g "
            "JOIN gpkg_spatial_ref_sys s ON s.srs_id=g.srs_id WHERE g.table_name='boundary'"
        ).fetchone()
    finally:
        connection.close()
    assert declaration is not None and declaration[0] not in (0, -1)
    assert CRS.from_wkt(declaration[1]).equals(custom)

    project = tmp_path / "defined.qgz"
    layers, extent = qgis_project.layers_from_geopackages(project, ((source, "Observed"),))
    assert len(layers) == 1 and not layers[0].crs_unknown
    assert layers[0].crs_wkt is not None and CRS.from_wkt(layers[0].crs_wkt).equals(custom)
    assert extent is not None
    assert (extent.xmin, extent.ymin, extent.xmax, extent.ymax) == (
        500000,
        5094000,
        500100,
        5094100,
    )
    qgis_project.write_layered_qgz(
        project,
        epsg=32646,
        title="Defined custom coordinates",
        layers=layers,
        initial_extent=extent,
    )
    native = _xml(project).findtext("projectlayers/maplayer/srs/spatialrefsys/wkt")
    assert native is not None and CRS.from_wkt(native).equals(custom)


def test_unknown_geopackage_crs_is_not_fabricated_from_project_crs(tmp_path):
    source = tmp_path / "unknown.gpkg"
    _polygon_package(source, crs=None, coordinates=[(0, 0), (10, 0), (10, 10), (0, 10)])
    connection = sqlite3.connect(source)
    try:
        connection.execute("UPDATE gpkg_geometry_columns SET srs_id=0 WHERE table_name='boundary'")
        connection.execute("UPDATE gpkg_contents SET srs_id=0 WHERE table_name='boundary'")
        connection.execute(
            "UPDATE gpkg_spatial_ref_sys SET srs_name='Local coordinates without a georeference' "
            "WHERE srs_id IN (0, -1)"
        )
        connection.commit()
    finally:
        connection.close()
    project = tmp_path / "unknown.qgz"
    layers, extent = qgis_project.layers_from_geopackages(project, ((source, "Unknown"),))
    qgis_project.write_layered_qgz(
        project, epsg=32646, title="Unknown", layers=layers, initial_extent=extent
    )
    document = _xml(project)
    assert not document.findtext("projectlayers/maplayer/srs/spatialrefsys/authid")
    assert extent is None


@pytest.mark.parametrize("name", ["Undefined SRS", "Local coordinates without a georeference"])
def test_public_placeholder_local_crs_is_unknown_without_name_heuristics(tmp_path, name):
    source = tmp_path / "local_unknown.gpkg"
    _polygon_package(source, crs=None, coordinates=[(0, 0), (10, 0), (10, 10), (0, 10)])
    connection = sqlite3.connect(source)
    try:
        declaration = connection.execute(
            "SELECT s.srs_id, s.definition FROM gpkg_geometry_columns g "
            "JOIN gpkg_spatial_ref_sys s ON s.srs_id=g.srs_id WHERE g.table_name='boundary'"
        ).fetchone()
        assert declaration is not None
        assert 'UNIT["unknown",0]' in declaration[1]
        connection.execute(
            "UPDATE gpkg_spatial_ref_sys SET srs_name=?, definition=? WHERE srs_id=?",
            (
                name,
                declaration[1].replace('LOCAL_CS["Undefined SRS"', f'LOCAL_CS["{name}"'),
                declaration[0],
            ),
        )
        connection.commit()
    finally:
        connection.close()

    project = tmp_path / "local_unknown.qgz"
    layers, extent = qgis_project.layers_from_geopackages(project, ((source, "Unknown"),))
    assert len(layers) == 1 and layers[0].crs_unknown and layers[0].crs_wkt is None
    assert extent is None
    qgis_project.write_layered_qgz(
        project, epsg=32646, title="Unknown local coordinates", layers=layers, initial_extent=extent
    )
    assert not _xml(project).findtext("projectlayers/maplayer/srs/spatialrefsys/authid")


def test_public_defined_engineering_crs_retains_metres_and_rejects_unknown_transform(tmp_path):
    custom = CRS.from_wkt(
        'LOCAL_CS["Undefined Mine Grid",LOCAL_DATUM["Mine survey datum",32767],'
        'UNIT["metre",1],AXIS["Easting",EAST],AXIS["Northing",NORTH]]'
    )
    source = tmp_path / "engineering.gpkg"
    _polygon_package(
        source, crs=custom, coordinates=[(100, 200), (110, 200), (110, 210), (100, 210)]
    )
    project = tmp_path / "engineering.qgz"
    original = b"previous delivery must survive an undefined transform"
    project.write_bytes(original)

    layers, extent = qgis_project.layers_from_geopackages(project, ((source, "Local survey"),))
    assert len(layers) == 1 and not layers[0].crs_unknown
    assert layers[0].crs_wkt is not None and CRS.from_wkt(layers[0].crs_wkt).equals(custom)
    assert extent is not None
    assert (extent.xmin, extent.ymin, extent.xmax, extent.ymax) == (100, 200, 110, 210)
    with pytest.raises(ProjError):
        qgis_project.write_layered_qgz(
            project,
            epsg=32646,
            title="Unregistered local survey",
            layers=layers,
            initial_extent=extent,
        )
    assert project.read_bytes() == original


def test_geopackage_attribute_table_does_not_acquire_a_spatial_extent(tmp_path):
    package = tmp_path / "attributes.gpkg"
    vector_io.write_typed_layer(package, "readings", None, {"name": "str"}, [{"name": "unlocated"}])
    layers, extent = qgis_project.layers_from_geopackages(
        tmp_path / "table.qgz", ((package, "Readings"),)
    )
    assert len(layers) == 1 and layers[0].geometry == "None"
    assert extent is None


def test_manually_supplied_native_override_and_project_extent_remain_compatible(tmp_path):
    project = tmp_path / "legacy.qgz"
    bounds = [499000, 5093000, 501000, 5095000]
    extent = qgis_project.QgzExtent(*(float(value) for value in bounds))
    assert extent.crs_wkt is None
    layer = qgis_project.QgzLayer(
        "Native", "source.gpkg|layername=boundary", "MultiPolygon", epsg=4326
    )
    qgis_project.write_layered_qgz(
        project, epsg=32646, title="Legacy", layers=[layer], initial_extent=extent
    )
    document = _xml(project)
    assert document.findtext("projectlayers/maplayer/srs/spatialrefsys/authid") == "EPSG:4326"
    assert float(document.findtext("mapcanvas/extent/xmin")) == 499000


def test_helper_explicit_project_crs_binds_extent_without_changing_native_layer(tmp_path):
    source = tmp_path / "geographic.gpkg"
    _polygon_package(source)
    layers, extent = qgis_project.layers_from_geopackages(
        tmp_path / "explicit.qgz", ((source, "Observed"),), project_epsg=32646
    )
    assert len(layers) == 1 and layers[0].epsg == 4326
    assert extent is not None
    assert extent.crs_wkt is not None
    assert CRS.from_wkt(extent.crs_wkt).to_epsg() == 32646
    assert extent.xmin == pytest.approx(_utm46(92.99, 45.99)[0], abs=0.5)


@pytest.mark.parametrize(
    ("epsg", "unit"), [(4326, "degrees"), (32646, "meters"), (2277, "feet"), (4807, "<unknown>")]
)
def test_qgz_canvas_unit_does_not_invent_metres_or_feet(tmp_path, epsg, unit):
    path = tmp_path / "units.qgz"
    qgis_project.write_layered_qgz(
        path, epsg=epsg, title="Units", layers=[], initial_extent=qgis_project.QgzExtent(1, 1, 2, 2)
    )
    assert _xml(path).findtext("mapcanvas/units") == unit


def _grid(path, crs, transform):
    import numpy as np
    import rasterio

    with rasterio.open(
        path, "w", driver="GTiff", width=4, height=4, count=1, dtype="float32",
        crs=crs, transform=transform,
    ) as dataset:  # fmt: skip
        dataset.write(np.arange(16, dtype="float32").reshape(1, 4, 4))


def _raster_srs(project):
    """Each raster layer's saved CRS: its authid, WKT and geographic flag, by layer name."""

    document = _xml(project)
    return {
        layer.findtext("layername"): (
            layer.findtext("srs/spatialrefsys/authid"),
            layer.findtext("srs/spatialrefsys/wkt"),
            layer.findtext("srs/spatialrefsys/geographicflag"),
        )
        for layer in document.findall("projectlayers/maplayer")
        if layer.findtext("provider") == "gdal"
    }


def test_a_raster_layer_keeps_its_own_crs_in_a_project_of_another(tmp_path):
    """GIS-01: a GDAL raster given no CRS by its caller is saved with the CRS its file holds,
    never the project's, so a geographic DEM in a UTM project is not read as metres."""

    from rasterio.transform import from_origin

    _grid(tmp_path / "geographic.tif", "EPSG:4326", from_origin(96.0, 45.2, 0.01, 0.01))
    _grid(tmp_path / "projected.tif", "EPSG:32647", from_origin(266000, 5006000, 30, 30))
    custom = CRS.from_proj4("+proj=tmerc +lat_0=0 +lon_0=97.3 +k=1 +x_0=0 +y_0=0 +ellps=GRS80")
    _grid(tmp_path / "custom.tif", custom.to_wkt(), from_origin(0, 0, 30, 30))
    layers = [
        qgis_project.QgzLayer(name, f"{name}.tif", "Raster", provider="gdal")
        for name in ("geographic", "projected", "custom")
    ]
    project = tmp_path / "project.qgz"
    qgis_project.write_layered_qgz(project, epsg=32647, title="Mixed", layers=layers)
    saved = _raster_srs(project)
    assert saved["geographic"][0] == "EPSG:4326" and saved["geographic"][2] == "true"
    assert saved["projected"][0] == "EPSG:32647" and saved["projected"][2] == "false"
    assert CRS.from_wkt(saved["custom"][1]).equals(custom)
    # A raster in the project's own CRS is written exactly as before: by the project's EPSG.
    reference = tmp_path / "reference.qgz"
    qgis_project.write_layered_qgz(
        reference, epsg=32647, title="Mixed",
        layers=[qgis_project.QgzLayer("projected", "projected.tif", "Raster", provider="gdal",
                                      epsg=32647)],
    )  # fmt: skip
    assert _raster_srs(reference)["projected"] == saved["projected"]
    # A CRS the caller declares still wins over the file's.
    declared = tmp_path / "declared.qgz"
    qgis_project.write_layered_qgz(
        declared, epsg=32647, title="Declared",
        layers=[qgis_project.QgzLayer("geographic", "geographic.tif", "Raster", provider="gdal",
                                      epsg=32647)],
    )  # fmt: skip
    assert _raster_srs(declared)["geographic"][0] == "EPSG:32647"


def test_the_magnetic_project_names_a_geographic_dem_in_its_own_crs(tmp_path):
    """GIS-01: the magnetic interpretation project's terrain layer, a DEM in latitude and
    longitude under a UTM project, keeps EPSG:4326."""

    import geopandas as gpd
    from rasterio.transform import from_origin
    from shapely.geometry import box

    from mining_pipeline.core.magnetics.contracts import CampaignStatus
    from mining_pipeline.products import magnetics

    dem = tmp_path / "dem.tif"
    _grid(dem, "EPSG:4326", from_origin(96.0, 45.2, 0.01, 0.01))
    deliverables = tmp_path / "deliverables"
    deliverables.mkdir()
    gpkg = deliverables / "X_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    vector_io.write_layer(
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"block_id": ["B01"]},
            geometry=[box(266_500.0, 5_005_400.0, 267_000.0, 5_005_800.0)],
            crs="EPSG:32647",
        ),
        gpkg,
        "survey_coverage",
    )
    project = magnetics.write_qgis(
        deliverables, "Test", "X", 32647, gpkg, (), (),
        CampaignStatus.PROVISIONAL_NON_SCORING, None, dem_path=dem,
    )  # fmt: skip
    assert _raster_srs(project)["Terrain DEM"][0] == "EPSG:4326"
