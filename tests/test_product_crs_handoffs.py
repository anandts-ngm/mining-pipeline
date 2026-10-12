"""Public GIS handoffs retain native coordinates instead of relabelling them."""

from __future__ import annotations

import math
import sqlite3
import zipfile
from xml.etree import ElementTree as ET

import fiona
import numpy as np
import pytest
from PIL import Image
from pyproj import CRS
from pyproj.exceptions import ProjError
from rasterio.transform import Affine, from_origin

from mining_pipeline.products import qgis_project, target_scene
from tests.helpers.rasters import write_raster as _write_test_raster


def _polygon_package(path, *, crs="EPSG:4326", coordinates=None):
    coordinates = coordinates or [(92.99, 45.99), (93.01, 45.99), (93.01, 46.01), (92.99, 46.01)]
    with fiona.open(
        path,
        "w",
        driver="GPKG",
        layer="boundary",
        schema={"geometry": "Polygon", "properties": {"name": "str"}},
        crs_wkt=CRS.from_user_input(crs).to_wkt() if crs else None,
    ) as sink:
        sink.write(
            {
                "geometry": {"type": "Polygon", "coordinates": [coordinates + coordinates[:1]]},
                "properties": {"name": "observed"},
            }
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


def _preview_pair(root, block="block", *, crs="EPSG:32646", transform=None):
    masters, previews = root / "masters", root / "previews"
    masters.mkdir(exist_ok=True)
    previews.mkdir(exist_ok=True)
    _write_test_raster(
        masters / f"{block}_ORTHO_MASTER.tif",
        width=32,
        height=32,
        count=3,
        dtype="uint8",
        crs=crs,
        transform=transform or from_origin(500000, 5094000, 4, 4),
        values=np.full((3, 32, 32), 128, dtype="uint8"),
    )
    tile = np.full((32, 32, 3), (190, 130, 70), dtype="uint8")
    tile[:2] = 255
    Image.fromarray(tile).save(previews / f"{block}_preview.jpg", quality=95)
    return previews, masters


@pytest.mark.parametrize(
    "mode", ["different_crs", "missing_crs", "rotated", "flipped", "mixed_crs"]
)
def test_public_preview_mosaic_rejects_unplaceable_master_before_output(tmp_path, mode):
    kwargs = {}
    if mode == "different_crs":
        kwargs = {"crs": "EPSG:4326", "transform": from_origin(92.99, 46.01, 0.000625, 0.000625)}
    elif mode == "missing_crs":
        kwargs = {"crs": None}
    elif mode == "rotated":
        kwargs = {"transform": from_origin(500000, 5094000, 4, 4) * Affine.rotation(17)}
    elif mode == "flipped":
        kwargs = {"transform": Affine(-4, 0, 500128, 0, -4, 5094000)}
    previews, masters = _preview_pair(tmp_path, **kwargs)
    if mode == "mixed_crs":
        _preview_pair(tmp_path, "other", crs="EPSG:32647")
    destination = tmp_path / "existing.tif"
    original = (masters / "block_ORTHO_MASTER.tif").read_bytes()
    destination.write_bytes(original)

    with pytest.raises(ValueError, match="CRS|georeferencing|north-up"):
        target_scene.write_preview_mosaic(
            previews, masters, destination, target_epsg=32646, cell_m=4
        )
    assert destination.read_bytes() == original


@pytest.mark.parametrize("target_epsg", [None, 32646])
@pytest.mark.parametrize("bad_kind", ["different_crs", "missing_crs", "rotated", "flipped"])
def test_public_preview_aspect_mismatch_cannot_bind_retained_crs(tmp_path, target_epsg, bad_kind):
    kwargs = {}
    if bad_kind == "different_crs":
        kwargs = {"crs": "EPSG:4326", "transform": from_origin(92.99, 46.01, 0.000625, 0.000625)}
    elif bad_kind == "missing_crs":
        kwargs = {"crs": None}
    elif bad_kind == "rotated":
        kwargs = {"transform": from_origin(500000, 5094000, 4, 4) * Affine.rotation(17)}
    elif bad_kind == "flipped":
        kwargs = {"transform": Affine(-4, 0, 500128, 0, -4, 5094000)}
    previews, masters = _preview_pair(tmp_path, "A_bad", **kwargs)
    Image.new("RGB", (16, 32), (190, 130, 70)).save(previews / "A_bad_preview.jpg")
    _preview_pair(tmp_path, "B_good")
    original_sources = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}

    built = target_scene.preview_drape(previews, masters, long_edge=32, target_epsg=target_epsg)

    assert isinstance(built, tuple) and len(built) == 3
    rgb, extent, skipped = built
    assert rgb.shape == (32, 32, 3)
    assert extent == (500000, 5093872, 500128, 5094000)
    assert CRS.from_wkt(extent.crs_wkt).to_epsg() == 32646
    assert skipped == ("A_bad_preview.jpg",)
    assert all(path.read_bytes() == original for path, original in original_sources.items())


def test_public_scene_rejects_degree_drape_before_html_output(tmp_path, monkeypatch):
    previews, masters = _preview_pair(
        tmp_path, crs="EPSG:4326", transform=from_origin(92.99, 46.01, 0.000625, 0.000625)
    )
    from mining_pipeline.products import magnetic_scene

    written = []

    def write_html(output, prefix, **kwargs):
        written.append(kwargs)
        path = output / f"{prefix}.html"
        path.write_text("scene", encoding="utf-8")
        return path

    monkeypatch.setattr(magnetic_scene, "write_scene_html", write_html)
    with pytest.raises(ValueError, match="CRS"):
        target_scene.write_target_scene(
            tmp_path / "scene",
            "Observed",
            project_name="Observed",
            run_id="fixture",
            target_epsg=32646,
            preview_dir=previews,
            master_dir=masters,
        )
    assert not written
    assert not list((tmp_path / "scene").glob("*.html"))


def test_matching_preview_preserves_three_tuple_and_bound_crs(tmp_path):
    previews, masters = _preview_pair(tmp_path)
    built = target_scene.preview_drape(previews, masters, long_edge=32)
    assert isinstance(built, tuple) and len(built) == 3
    rgb, extent, skipped = built
    assert rgb.shape == (32, 32, 3)
    assert extent == (500000, 5093872, 500128, 5094000)
    assert skipped == ()
    assert CRS.from_wkt(extent.crs_wkt).to_epsg() == 32646


def test_geopackage_attribute_table_does_not_acquire_a_spatial_extent(tmp_path):
    package = tmp_path / "attributes.gpkg"
    with fiona.open(
        package,
        "w",
        driver="GPKG",
        layer="readings",
        schema={"geometry": "None", "properties": {"name": "str"}},
    ) as sink:
        sink.write({"geometry": None, "properties": {"name": "unlocated"}})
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
