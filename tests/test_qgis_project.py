"""core.qgis_project — deterministic layered .qgz generation."""

from __future__ import annotations

import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from mining_pipeline.core.qgis_project import (
    Point3DStyle,
    QgzExtent,
    QgzLayer,
    copy_qgz_rebased,
    diverging_style,
    gray_style,
    layers_from_geopackages,
    line_symbol,
    polygon_outline,
    pseudocolor_style,
    read_qgz_layers,
    rgb_style,
    write_layered_qgz,
)


def _layers() -> list[QgzLayer]:
    return [
        QgzLayer(
            name="License Boundary (L23222)",
            source="../05_KMZ_KML_to_GPKG/boundary.gpkg|layername=license_boundary",
            geometry="MultiPolygon",
            symbol=polygon_outline("227,26,28,255", 0.8),
        ),
        QgzLayer(
            name="faults_structures_line",
            source="../06_Master_GeoPackage_Schema/master.gpkg|layername=faults_structures_line",
            geometry="LineString",
            symbol=line_symbol("0,0,0,255", 0.4, dash=True),
        ),
        QgzLayer(
            name="pXRF_reading_table",
            source="../06_Master_GeoPackage_Schema/master.gpkg|layername=pXRF_reading_table",
            geometry="None",
            visible=False,
        ),
    ]


def test_write_layered_qgz_roundtrip(tmp_path):
    qgz = write_layered_qgz(
        tmp_path / "project.qgz", epsg=32647, title="Test Master", layers=_layers()
    )
    entries = read_qgz_layers(qgz)
    assert [e["name"] for e in entries] == [
        "License Boundary (L23222)",
        "faults_structures_line",
        "pXRF_reading_table",
    ]
    assert len({e["id"] for e in entries}) == 3  # unique, deterministic ids
    assert entries[0]["geometry"] == "Polygon"
    assert entries[1]["geometry"] == "Line"
    assert entries[2]["geometry"] == "No geometry"
    assert all("|layername=" in e["datasource"] for e in entries)


def test_geopackage_layer_without_geometry_does_not_block_project_extent(tmp_path):
    import fiona

    package = tmp_path / "null-geometry.gpkg"
    with fiona.open(
        package,
        "w",
        driver="GPKG",
        layer="planned_work",
        schema={"geometry": "Point", "properties": {"name": "str"}},
        crs="EPSG:32647",
    ) as target:
        target.write({"geometry": None, "properties": {"name": "pending"}})

    layers, extent = layers_from_geopackages(tmp_path / "project.qgz", ((package, "Follow-up"),))

    assert [layer.name for layer in layers] == ["Planned Work"]
    assert extent is None


def test_qgz_tree_projectlayers_and_order_consistent(tmp_path):
    extent = QgzExtent(296_000, 5_030_000, 313_000, 5_053_000)
    qgz = write_layered_qgz(
        tmp_path / "p.qgz",
        epsg=32647,
        title="T",
        layers=_layers(),
        initial_extent=extent,
    )
    with zipfile.ZipFile(qgz) as zf:
        root = ET.fromstring(zf.read(next(n for n in zf.namelist() if n.endswith(".qgs"))))

    assert root.find("projectCrs/spatialrefsys/authid") is not None
    assert root.findtext("projectCrs/spatialrefsys/authid") == "EPSG:32647"
    assert root.findtext("mapcanvas/extent/xmin") == "296000"
    assert root.findtext("mapcanvas/extent/ymin") == "5030000"
    assert root.findtext("mapcanvas/extent/xmax") == "313000"
    assert root.findtext("mapcanvas/extent/ymax") == "5053000"
    assert root.findtext("mapcanvas/destinationsrs/spatialrefsys/authid") == "EPSG:32647"

    tree_ids = [n.get("id") for n in root.iter("layer-tree-layer")]
    maplayer_ids = [ml.findtext("id") for ml in root.iter("maplayer")]
    order_ids = [n.get("id") for n in root.find("layerorder").iter("layer")]  # ty: ignore[unresolved-attribute]
    assert tree_ids == maplayer_ids == order_ids

    # visibility flag round-trips into the tree
    checked = {n.get("name"): n.get("checked") for n in root.iter("layer-tree-layer")}
    assert checked["pXRF_reading_table"] == "Qt::Unchecked"
    assert checked["faults_structures_line"] == "Qt::Checked"

    # symbology embedded for the styled layers only
    renderers = [ml.find("renderer-v2") for ml in root.iter("maplayer")]
    assert renderers[0] is not None and renderers[1] is not None
    assert renderers[2] is None


def test_qgz_extent_rejects_non_finite_or_inverted_values():
    with pytest.raises(ValueError, match="finite"):
        QgzExtent(float("nan"), 0, 1, 1)
    with pytest.raises(ValueError, match="positive width"):
        QgzExtent(1, 0, 1, 1)


def test_write_layered_qgz_is_deterministic(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    a = write_layered_qgz(first / "project.qgz", epsg=32647, title="T", layers=_layers())
    b = write_layered_qgz(second / "project.qgz", epsg=32647, title="T", layers=_layers())
    with zipfile.ZipFile(a) as za, zipfile.ZipFile(b) as zb:
        xa = za.read(next(n for n in za.namelist() if n.endswith(".qgs")))
        xb = zb.read(next(n for n in zb.namelist() if n.endswith(".qgs")))
    assert xa == xb
    assert a.read_bytes() == b.read_bytes()


def test_copy_qgz_rebased_preserves_and_relocates_datasources(tmp_path):
    source_data = tmp_path / "sealed" / "data.gpkg"
    source_data.parent.mkdir()
    source_data.write_bytes(b"sealed-data")
    source_project = write_layered_qgz(
        tmp_path / "sealed" / "project.qgz",
        epsg=32647,
        title="Source",
        layers=[
            QgzLayer(
                name="Evidence",
                source="data.gpkg|layername=evidence",
                geometry="Polygon",
            )
        ],
    )
    copied_data = tmp_path / "results" / "data" / "data.gpkg"
    copied_data.parent.mkdir(parents=True)
    copied_data.write_bytes(source_data.read_bytes())
    first = copy_qgz_rebased(
        source_project,
        tmp_path / "results" / "projects" / "project.qgz",
        copied_sources={source_data: copied_data},
    )
    second = copy_qgz_rebased(
        source_project,
        tmp_path / "results-2" / "projects" / "project.qgz",
        copied_sources={source_data: tmp_path / "results-2" / "data" / "data.gpkg"},
    )

    first_source = read_qgz_layers(first)[0]["datasource"].partition("|")[0]
    assert (first.parent / Path(first_source)).resolve() == copied_data.resolve()
    with zipfile.ZipFile(first) as archive:
        first_xml = archive.read(next(name for name in archive.namelist() if name.endswith(".qgs")))
    with zipfile.ZipFile(second) as archive:
        second_xml = archive.read(
            next(name for name in archive.namelist() if name.endswith(".qgs"))
        )
    assert first_xml == second_xml


def test_copy_qgz_rebased_fails_when_datasource_is_missing(tmp_path):
    source_project = write_layered_qgz(
        tmp_path / "source.qgz",
        epsg=32647,
        title="Source",
        layers=[
            QgzLayer(
                name="Missing",
                source="missing.gpkg|layername=missing",
                geometry="Polygon",
            )
        ],
    )

    with pytest.raises(FileNotFoundError):
        copy_qgz_rebased(source_project, tmp_path / "results" / "project.qgz")


def test_copy_qgz_rebased_can_require_every_datasource_to_be_curated(tmp_path):
    source_data = tmp_path / "source.gpkg"
    source_data.write_bytes(b"source")
    source_project = write_layered_qgz(
        tmp_path / "source.qgz",
        epsg=32647,
        title="Source",
        layers=[
            QgzLayer(
                name="Source",
                source="source.gpkg|layername=source",
                geometry="Polygon",
            )
        ],
    )

    with pytest.raises(ValueError, match="has no curated copy"):
        copy_qgz_rebased(
            source_project,
            tmp_path / "results" / "project.qgz",
            require_mapped_sources=True,
        )


def _project_xml(path: Path) -> ET.Element:
    with zipfile.ZipFile(path) as archive:
        member = next(name for name in archive.namelist() if name.endswith(".qgs"))
        return ET.fromstring(archive.read(member))


def test_raster_layers_carry_an_explicit_stretch(tmp_path):
    """QGIS supplies no contrast enhancement of its own.

    A raster layer written without a ``<pipe>`` reads back with the renderer stretched across the
    entire float range, so a band holding a few hundred metres of relief renders as one flat
    grey. The stretch has to be in the project.
    """

    project = write_layered_qgz(
        tmp_path / "styled.qgz",
        epsg=32649,
        title="Styled",
        layers=[
            QgzLayer(
                name="Elevation",
                source="dtm.tif",
                geometry="Raster",
                provider="gdal",
                raster_style=pseudocolor_style(925.0, 1131.0, ramp="terrain"),
            ),
            QgzLayer(
                name="Hillshade",
                source="hs.tif",
                geometry="Raster",
                provider="gdal",
                raster_style=gray_style(0.0, 255.0),
            ),
            QgzLayer(
                name="Ortho",
                source="ortho.tif",
                geometry="Raster",
                provider="gdal",
                raster_style=rgb_style(),
            ),
        ],
    )

    root = _project_xml(project)
    kinds = {}
    for layer in root.iter("maplayer"):
        renderer = layer.find("./pipe/rasterrenderer")
        assert renderer is not None
        kinds[layer.findtext("layername")] = renderer.get("type")
    assert kinds == {
        "Elevation": "singlebandpseudocolor",
        "Hillshade": "singlebandgray",
        "Ortho": "multibandcolor",
    }

    ramp = root.find(
        ".//rasterrenderer[@type='singlebandpseudocolor']/rastershader/colorrampshader"
    )
    assert ramp is not None
    stops = [float(item.get("value") or "nan") for item in ramp.findall("item")]
    assert stops[0] == pytest.approx(925.0)
    assert stops[-1] == pytest.approx(1131.0)
    assert stops == sorted(stops)

    grey = root.find(".//rasterrenderer[@type='singlebandgray']/contrastEnhancement")
    assert grey is not None
    assert grey.findtext("algorithm") == "StretchToMinimumMaximum"
    assert float(grey.findtext("maxValue") or "nan") == pytest.approx(255.0)


def test_diverging_style_puts_zero_on_the_neutral_centre():
    """Signed residuals must be stretched symmetrically.

    An asymmetric stretch moves zero off the ramp's neutral colour, which paints flat ground as
    a consistent rise or hollow — the opposite of what a local-relief model is read for.
    """

    style = diverging_style(13.8)
    assert style.minimum == pytest.approx(-13.8)
    assert style.maximum == pytest.approx(13.8)
    midpoint = style.ramp[len(style.ramp) // 2]
    assert midpoint[0] == pytest.approx(0.5)


def test_raster_style_rejects_a_degenerate_stretch():
    with pytest.raises(ValueError, match="maximum must exceed"):
        gray_style(5.0, 5.0)


def test_a_raster_style_belongs_to_a_raster_layer(tmp_path):
    with pytest.raises(ValueError, match="GDAL raster"):
        write_layered_qgz(
            tmp_path / "bad.qgz",
            epsg=32649,
            title="Bad",
            layers=[
                QgzLayer(
                    name="Vector",
                    source="v.gpkg|layername=v",
                    geometry="Polygon",
                    raster_style=gray_style(0.0, 1.0),
                )
            ],
        )


def test_point_z_layer_carries_an_absolute_cube_renderer_for_qgis_3d(tmp_path):
    project = write_layered_qgz(
        tmp_path / "voxels.qgz",
        epsg=32649,
        title="Inversion",
        layers=[
            QgzLayer(
                name="Inversion Voxels P95 (3D)",
                source="model.gpkg|layername=inversion_voxels",
                geometry="Point",
                subset_string=(
                    '"mvi_amplitude_percentile" >= 95 OR "susceptibility_percentile" >= 95'
                ),
                point_3d_style=Point3DStyle(
                    size_x_m=24.0,
                    size_y_m=25.0,
                    size_z_m=26.0,
                ),
            )
        ],
    )

    root = _project_xml(project)
    layer = root.find("./projectlayers/maplayer")
    assert layer is not None
    renderer = layer.find("renderer-3d")
    assert renderer is not None
    assert renderer.get("type") == "vector"
    assert renderer.get("layer") == layer.findtext("id")
    symbol = renderer.find("symbol")
    assert symbol is not None
    assert symbol.get("shape") == "cube"
    data = symbol.find("data")
    transform = symbol.find("transform")
    assert data is not None and data.get("alt-clamping") == "absolute"
    assert transform is not None
    assert transform.get("matrix") == "24 0 0 0 0 25 0 0 0 0 26 0 0 0 0 1"
    assert layer.findtext("subsetString") == (
        '"mvi_amplitude_percentile" >= 95 OR "susceptibility_percentile" >= 95'
    )


def test_qgis_3d_point_style_rejects_invalid_layer_or_dimensions(tmp_path):
    with pytest.raises(ValueError, match="positive finite"):
        Point3DStyle(size_z_m=0.0)
    with pytest.raises(ValueError, match="vector point"):
        write_layered_qgz(
            tmp_path / "bad-3d.qgz",
            epsg=32649,
            title="Bad",
            layers=[
                QgzLayer(
                    name="Not points",
                    source="polygons.gpkg|layername=polygons",
                    geometry="Polygon",
                    point_3d_style=Point3DStyle(),
                )
            ],
        )


def test_terrain_is_declared_as_a_project_property(tmp_path):
    """QGIS takes 3D terrain from the project, not from the view.

    The per-view ``<terrain type="dem">`` element is read back as flat ground, which fails
    silently: the 3D panel opens, and shows a plane.
    """

    project = write_layered_qgz(
        tmp_path / "terrain.qgz",
        epsg=32649,
        title="Terrain",
        layers=[
            QgzLayer(
                name="Drone DTM",
                source="dtm.tif",
                geometry="Raster",
                provider="gdal",
                visible=False,
                raster_style=pseudocolor_style(900.0, 1100.0, ramp="terrain"),
            ),
            QgzLayer(
                name="Drone hillshade",
                source="hs.tif",
                geometry="Raster",
                provider="gdal",
                raster_style=gray_style(0.0, 255.0),
            ),
        ],
        initial_extent=QgzExtent(670000.0, 5444000.0, 674000.0, 5448000.0),
        terrain_layer_name="Drone DTM",
        terrain_exaggeration=2.0,
    )

    root = _project_xml(project)
    provider = root.find('./ElevationProperties/terrainProvider[@type="raster"]/TerrainProvider')
    assert provider is not None
    assert provider.get("layer") == "Drone DTM_mining_pipeline"
    assert provider.get("layerSource") == "dtm.tif"
    # The project's own elevation model stays in true metres; only the 3D view exaggerates.
    assert float(provider.get("scale") or "nan") == pytest.approx(1.0)

    terrain = root.find("./mapViewDocks3D/view/qgis3d/terrain")
    assert terrain is not None
    assert float(terrain.get("exaggeration") or "nan") == pytest.approx(2.0)
    # A restored scene keeps its own terrain rather than adopting the project's provider, so the
    # DEM has to be named here too - and as an attribute of <terrain>. Putting the layer on the
    # generator is the QGIS 3 arrangement, which loads as flat ground without complaint.
    generator = terrain.find("./generator")
    assert generator is not None
    assert generator.get("type") == "dem"
    assert generator.get("layer") is None
    assert terrain.get("layer") == "Drone DTM_mining_pipeline"

    # The ground is textured with whatever the scene renders, so the visible rasters are draped.
    draped = [node.get("id") for node in terrain.findall("./layers/layer")]
    assert draped == ["Drone hillshade_mining_pipeline"]

    pose = root.find("./mapViewDocks3D/view/camera-pose")
    assert pose is not None
    assert float(pose.get("pitch") or "nan") > 0.0
    assert float(pose.get("dist") or "nan") > 0.0


def test_terrain_layer_must_exist_in_the_project(tmp_path):
    with pytest.raises(ValueError, match="not present"):
        write_layered_qgz(
            tmp_path / "missing-terrain.qgz",
            epsg=32649,
            title="Missing",
            layers=_layers(),
            terrain_layer_name="Nowhere",
        )
