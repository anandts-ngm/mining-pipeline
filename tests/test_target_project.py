"""One QGIS project holding every evidence line behind the targets."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point, Polygon

from mining_pipeline.products import target_project as tp
from tests.helpers.rasters import write_raster as _write_test_raster

EPSG = 32646
LEFT, TOP = 450_000.0, 5_100_000.0


def _points(path, layer, n=4):
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"sample_id": [f"S{i}" for i in range(n)], "anomalous_count": list(range(n))},
        geometry=[Point(LEFT + 50 * i, TOP - 50 * i) for i in range(n)],
        crs=f"EPSG:{EPSG}",
    ).to_file(path, layer=layer, driver="GPKG")
    return path


def _polygons(path, layer):
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"level": [0.01]},
        geometry=[
            Polygon([(LEFT, TOP - 200), (LEFT + 200, TOP - 200), (LEFT + 200, TOP), (LEFT, TOP)])
        ],
        crs=f"EPSG:{EPSG}",
    ).to_file(path, layer=layer, driver="GPKG")
    return path


def _raster(path, *, spread=True):
    values = (
        np.linspace(0, 100, 40 * 40, dtype="float32").reshape(40, 40)
        if spread
        else np.zeros((40, 40), dtype="float32")
    )
    _write_test_raster(
        path,
        width=40,
        height=40,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(LEFT, TOP, 25.0, 25.0),
        nodata=-9999.0,
        values=values,
        indexes=1,
    )
    return path


def _project(tmp_path, **overrides):
    kwargs = {
        "targets": _points(tmp_path / "targets.gpkg", "rock_chip_target", n=3),
        "sample_points": _points(tmp_path / "samples.gpkg", "sample_element_point"),
        "magnetic_bodies": _polygons(tmp_path / "bodies.gpkg", "magnetic_body"),
        "magnetic_amplitude": _raster(tmp_path / "mvi.tif"),
    }
    kwargs.update(overrides)
    return tp.write_combined_project(
        tmp_path / "out" / "project.qgz",
        title="Test - rock-chip targeting",
        target_epsg=EPSG,
        **kwargs,
    )


def _read(project_path):
    with zipfile.ZipFile(project_path) as archive:
        name = next(n for n in archive.namelist() if n.endswith(".qgs"))
        return ET.fromstring(archive.read(name))


def test_every_layer_source_resolves_from_the_project_folder(tmp_path):
    """A project whose paths do not resolve is worse than no project: it looks complete."""

    project = _project(tmp_path)
    root = _read(project.path)

    sources = [layer.findtext("datasource") or "" for layer in root.iter("maplayer")]
    assert sources
    for source in sources:
        target = (project.path.parent / source.split("|")[0]).resolve()
        assert target.exists(), f"broken source: {source}"


def test_products_that_do_not_exist_are_reported_not_written_as_broken_layers(tmp_path):
    """A licence part-way through its programme must still open cleanly."""

    project = _project(tmp_path, ferric_anomalies=None, orthomosaic=None)
    assert "Ferric-oxide anomalies" in project.missing
    assert "Orthomosaic (harmonised, display)" in project.missing
    assert "Rock-chip targets (ranked)" in project.layers


def test_the_targets_lead_and_the_project_opens_on_them(tmp_path):
    project = _project(tmp_path)
    assert project.layers[0] == "Rock-chip targets (ranked)"

    root = _read(project.path)
    extent = root.find(".//mapcanvas/extent")
    assert extent is not None
    xmin = float(extent.findtext("xmin"))
    xmax = float(extent.findtext("xmax"))
    # The canvas brackets the three target points rather than the whole survey.
    assert xmin < LEFT < xmax


def test_the_anomalous_sample_layer_is_a_subset_not_a_duplicate(tmp_path):
    """Two layers off one file only make sense if one of them is filtered."""

    project = _project(tmp_path)
    root = _read(project.path)
    # QGIS carries an OGR filter inside the datasource string, not as its own element.
    sources = [layer.findtext("datasource") or "" for layer in root.iter("maplayer")]
    filtered = [source for source in sources if "subset=" in source]
    assert len(filtered) == 1, "exactly one of the two sample layers should be filtered"
    assert "anomalous_count > 0" in filtered[0]
    # And the pair really does read one file, so the filter is what distinguishes them.
    sample_sources = [source for source in sources if "sample_element_point" in source]
    assert len(sample_sources) == 2


def test_the_project_carries_its_crs(tmp_path):
    project = _project(tmp_path)
    root = _read(project.path)
    authid = root.find(".//projectCrs//authid")
    assert authid is not None and authid.text == f"EPSG:{EPSG}"


def test_assembling_nothing_is_refused(tmp_path):
    with pytest.raises(ValueError, match="nothing to assemble"):
        tp.write_combined_project(tmp_path / "out" / "empty.qgz", title="Empty", target_epsg=EPSG)


def test_point_layers_get_marker_symbols_and_lines_get_line_symbols(tmp_path):
    """A fill symbol on a point layer draws nothing, which reads as data that failed to load.

    QGIS pairs SimpleMarker with points, SimpleLine with lines and SimpleFill with polygons.
    Anything else loads, counts its features and renders empty space.
    """

    from shapely.geometry import LineString as _LineString

    boundary = tmp_path / "boundary.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["XV-022905"]},
        geometry=[_LineString([(LEFT, TOP), (LEFT + 500, TOP), (LEFT + 500, TOP - 500)])],
        crs=f"EPSG:{EPSG}",
    ).to_file(boundary, layer="licence", driver="GPKG")

    project = _project(tmp_path, boundary=boundary, boundary_layer="licence")
    root = _read(project.path)

    classes = {}
    for layer in root.iter("maplayer"):
        renderer = layer.find(".//renderer-v2")
        if renderer is None:
            continue
        symbol_layer = renderer.find(".//layer")
        if symbol_layer is not None:
            classes[layer.findtext("layername")] = symbol_layer.get("class")

    assert classes["Rock-chip targets (ranked)"] == "SimpleMarker"
    assert classes["Assayed samples, anomalous"] == "SimpleMarker"
    assert classes["Assayed samples, all"] == "SimpleMarker"
    assert classes["Magnetic bodies (MVI)"] == "SimpleFill"
    assert classes["Licence boundary"] == "SimpleLine"


def test_a_symbol_that_does_not_match_its_geometry_is_refused(tmp_path):
    """The writer refuses the mismatch rather than producing a layer that renders nothing."""

    from mining_pipeline.products.qgis_project import QgzLayer, write_layered_qgz

    targets = _points(tmp_path / "pts.gpkg", "rock_chip_target", n=2)
    with pytest.raises(ValueError, match="draws nothing"):
        write_layered_qgz(
            tmp_path / "bad.qgz",
            epsg=EPSG,
            title="Bad",
            layers=[
                QgzLayer(
                    name="Points with a fill symbol",
                    source=f"{targets.name}|layername=rock_chip_target",
                    geometry="Point",
                    symbol=("fill", {"color": "255,0,0,255"}),
                )
            ],
        )


def _boundary_in_degrees(path, layer, *, declared_epsg):
    """A boundary exported through Google Earth: degrees, however the file labels them."""

    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["XV-022905"]},
        geometry=[
            LineString(
                [(92.29, 46.00), (92.51, 46.00), (92.51, 46.13), (92.29, 46.13), (92.29, 46.00)]
            )
        ],
        crs="EPSG:4326",
    )
    frame.set_crs(epsg=declared_epsg, allow_override=True, inplace=True)
    frame.to_file(path, layer=layer, driver="GPKG")
    return path


def _layer_epsg(root, name):
    for layer in root.iter("maplayer"):
        if layer.findtext("layername") == name:
            return layer.findtext(".//srs//authid")
    raise AssertionError(f"no layer named {name}")


def test_a_layer_in_another_projection_declares_its_own_crs(tmp_path):
    """Otherwise QGIS reads its degrees as metres and draws it a degree from the origin.

    Nothing about that failure looks like a projection problem on screen: the layer loads, the
    styling applies, and the ground it covers is simply not where the map is.
    """

    project = _project(
        tmp_path,
        boundary=_boundary_in_degrees(
            tmp_path / "licence.gpkg", "license_boundary", declared_epsg=4326
        ),
        boundary_layer="license_boundary",
    )

    assert _layer_epsg(_read(project.path), "Licence boundary") == "EPSG:4326"


def test_projected_coordinates_near_origin_keep_declared_crs(tmp_path):
    """Coordinate magnitude cannot override the source's declared projection."""

    project = _project(
        tmp_path,
        boundary=_boundary_in_degrees(
            tmp_path / "mislabelled.gpkg", "license_boundary", declared_epsg=EPSG
        ),
        boundary_layer="license_boundary",
    )

    assert _layer_epsg(_read(project.path), "Licence boundary") != "EPSG:4326"


def test_unlabelled_vector_cannot_inherit_project_crs(tmp_path):
    import pytest

    with pytest.raises(ValueError, match="source CRS"):
        _project(
            tmp_path,
            boundary=_boundary_in_degrees(
                tmp_path / "unknown.gpkg", "license_boundary", declared_epsg=None
            ),
            boundary_layer="license_boundary",
        )


def test_a_layer_already_in_the_project_crs_is_left_to_inherit_it(tmp_path):
    """Restating the project CRS on every layer is noise that hides the ones that differ."""

    root = _read(_project(tmp_path).path)

    for layer in root.iter("maplayer"):
        if layer.findtext("layername") == "Rock-chip targets (ranked)":
            assert layer.findtext(".//srs//authid") == f"EPSG:{EPSG}"
