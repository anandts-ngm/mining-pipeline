"""core.qgis_project — deterministic layered .qgz generation."""

from __future__ import annotations

import zipfile
from dataclasses import replace
from functools import partial
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from mining_pipeline.products import color_ramps
from mining_pipeline.products.qgis_3d import Point3DColorRule, Point3DStyle, Polygon3DStyle
from mining_pipeline.products.qgis_project import (
    QgzExtent,
    QgzLayer,
    RasterStyle,
    gray_style,
    layers_from_geopackages,
    line_symbol,
    polygon_fill,
    polygon_outline,
    pseudocolor_style,
    read_qgz_layers,
    rgb_style,
    style_from_scale,
    write_layered_qgz,
)


def _qgis_delivery_case(tmp_path):
    from mining_pipeline.products.qgis_profile import ProjectProfile, write_project_profile

    (tmp_path / "evidence.gpkg").touch()
    source = write_layered_qgz(
        tmp_path / "source.qgz",
        epsg=32649,
        title="Source evidence",
        layers=[QgzLayer("Evidence", "evidence.gpkg|layername=evidence", "Point")],
    )
    target = write_layered_qgz(
        tmp_path / "delivery" / "target.qgz", epsg=32649, title="Existing", layers=[]
    )
    profile = ProjectProfile.model_validate(
        {
            "title": "Selected evidence",
            "layers": [
                {
                    "source": "evidence.gpkg|layername=evidence",
                    "name": "Evidence",
                    "group": "Data",
                }
            ],
        }
    )
    return source, target, partial(write_project_profile, source, target, profile)


@pytest.mark.parametrize("invalid", ["duplicate", "unsafe"])
def test_qgis_delivery_rejects_invalid_archive_without_replacing_previous_output(tmp_path, invalid):
    source, target, operation = _qgis_delivery_case(tmp_path)
    previous = target.read_bytes()
    with zipfile.ZipFile(source, "a") as archive:
        if invalid == "duplicate":
            archive.writestr("source.qgd", b"first auxiliary database")
            with pytest.warns(UserWarning, match="Duplicate name"):
                archive.writestr("source.qgd", b"different auxiliary database")
        else:
            archive.writestr("../outside.txt", b"unsafe archive member")
    with pytest.raises(ValueError, match="duplicate members|unsafe member path"):
        operation()
    assert target.read_bytes() == previous


def test_qgis_delivery_retains_auxiliary_members_and_writes_deterministic_archive(tmp_path):
    source, target, operation = _qgis_delivery_case(tmp_path)
    auxiliary = b"QGIS auxiliary data remains bound to its original bytes"
    with zipfile.ZipFile(source, "a") as archive:
        archive.writestr("source.qgd", auxiliary)
    operation()
    with zipfile.ZipFile(target) as archive:
        assert archive.read("source.qgd") == auxiliary
        assert all(member.date_time == (1980, 1, 1, 0, 0, 0) for member in archive.infolist())
    rows = read_qgz_layers(target)
    assert len(rows) == 1
    source_file, suffix = rows[0]["datasource"].split("|", 1)
    assert (target.parent / source_file).resolve() == (tmp_path / "evidence.gpkg").resolve()
    assert suffix == "layername=evidence"


def test_qgis_delivery_retires_only_references_to_explicitly_removed_layers(tmp_path):
    from mining_pipeline.products.qgis_profile import ProjectProfile, write_project_profile

    (tmp_path / "evidence.gpkg").touch()
    source = write_layered_qgz(
        tmp_path / "source.qgz",
        epsg=32649,
        title="Qualified evidence",
        layers=[
            QgzLayer("Retained", "evidence.gpkg|layername=retained", "Point", group="Evidence"),
            QgzLayer("Removed", "evidence.gpkg|layername=removed", "Point", group="Replace"),
        ],
    )
    rows = {row["name"]: row for row in read_qgz_layers(source)}
    retained, removed = rows["Retained"]["id"], rows["Removed"]["id"]
    with zipfile.ZipFile(source) as archive:
        member = archive.namelist()[0]
        root = ET.fromstring(archive.read(member))
    references = ET.SubElement(root, "references")
    for attribute in ("id", "layerid", "layerId", "layer", "referencingLayer", "referencedLayer"):
        for layer_id in (removed, retained):
            ET.SubElement(references, "reference", {attribute: layer_id})
    for layer_id in (removed, retained):
        ET.SubElement(references, "item").text = layer_id
    basis = ET.SubElement(root, "scientific_basis", {"interpretation": removed})
    basis.text = "Unvalidated interpretation: " + removed
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(member, ET.tostring(root))
    target = tmp_path / "selected.qgz"
    profile = ProjectProfile.model_validate(
        {
            "title": "Selected evidence",
            "layers": [
                {
                    "source": rows["Retained"]["datasource"],
                    "name": "Retained",
                    "group": "Evidence",
                    "visible": True,
                }
            ],
        }
    )
    write_project_profile(source, target, profile)
    with zipfile.ZipFile(target) as archive:
        updated = ET.fromstring(archive.read(member))
    remaining = updated.find("references")
    assert remaining is not None
    assert len(remaining) == 7
    assert all(retained in [*node.attrib.values(), node.text] for node in remaining)
    updated_basis = updated.find("scientific_basis")
    assert updated_basis is not None
    assert ET.tostring(updated_basis) == ET.tostring(basis)
    assert rows["Retained"] == next(row for row in read_qgz_layers(target) if row["id"] == retained)


@pytest.mark.parametrize("resampling", ["bilinear", "nearest"])
def test_continuous_raster_resampling_is_explicit_and_can_preserve_cells(tmp_path, resampling):
    project = write_layered_qgz(
        tmp_path / "field.qgz",
        epsg=32649,
        title="Continuous field",
        layers=[
            QgzLayer(
                name="RTP",
                source="rtp.tif",
                geometry="Raster",
                provider="gdal",
                raster_style=pseudocolor_style(-100, 100, quantity="rtp", resampling=resampling),
            )
        ],
    )
    sampler = _project_xml(project).find("./projectlayers/maplayer/pipe/rasterresampler")
    assert sampler is not None
    expected = "bilinear" if resampling == "bilinear" else None
    assert sampler.get("zoomedInResampler") == sampler.get("zoomedOutResampler") == expected


def test_continuous_raster_styles_draw_each_cell_unless_told_otherwise():
    """A data layer is drawn cell by cell, as the sheets draw it: 158 of the 272 rasters of
    Nudengiin Khar's licence project were smoothed between cells by default."""

    scale = color_ramps.resolve_scale(color_ramps.quantity_style("chargeability"), [1.0, 9.0])
    assert pseudocolor_style(0, 1, quantity="magnitude").resampling == "nearest"
    assert style_from_scale(scale).resampling == "nearest"


def test_duplicate_display_names_keep_distinct_layers_and_references(tmp_path):
    layers = [
        replace(_layers()[0], name="Source provenance", group=group) for group in ("A", "B", "C")
    ]
    output = tmp_path / "duplicate_names.qgz"
    write_layered_qgz(output, title="Duplicate names", layers=layers, epsg=32649)
    with zipfile.ZipFile(output) as archive:
        root = ET.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )
    identifiers = [node.findtext("id") for node in root.findall("./projectlayers/maplayer")]
    assert len(set(identifiers)) == 3
    assert {n.get("id") for n in root.findall(".//layer-tree-layer")} == set(identifiers)
    assert {n.get("id") for n in root.findall("./layerorder/layer")} == set(identifiers)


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


def test_labels_follow_their_geometry_and_dense_ones_wait_for_a_close_view(tmp_path):
    qgz = write_layered_qgz(
        tmp_path / "project.qgz",
        epsg=32647,
        title="Labels",
        layers=[
            QgzLayer("Lines", "d.gpkg|layername=lines", "MultiLineString", label_field="line_id"),
            QgzLayer("Areas", "d.gpkg|layername=areas", "MultiPolygon", label_field="name"),
            QgzLayer(
                "Samples",
                "d.gpkg|layername=samples",
                "Point",
                label_field="sample_id",
                label_hide_when_further_than=5000,
            ),  # fmt: skip
            QgzLayer("Plain", "d.gpkg|layername=plain", "Point"),
        ],
    )
    with zipfile.ZipFile(qgz) as archive:
        root = ET.fromstring(archive.read("project.qgs"))
    layers = {str(layer.findtext("layername")): layer for layer in root.iter("maplayer")}

    def setting(name: str, path: str, attribute: str) -> str | None:
        element = layers[name].find(f"labeling/settings/{path}")
        assert element is not None, (name, path)
        return element.get(attribute)

    placement = {
        name: setting(name, "placement", "placement")
        for name, layer in layers.items()
        if layer.get("labelsEnabled") == "1"
    }
    # A line is named along itself, an area and a point around their point.
    assert placement == {"Lines": "2", "Areas": "0", "Samples": "0"}
    assert layers["Plain"].find("labeling") is None
    # Outline names show at every scale; sample names only closer than 1:5,000, smaller.
    assert layers["Lines"].find("labeling/settings/rendering") is None
    assert setting("Samples", "rendering", "scaleVisibility") == "1"
    assert setting("Samples", "rendering", "scaleMax") == "5000"
    sizes = {name: setting(name, "text-style", "fontSize") for name in ("Lines", "Samples")}
    assert sizes == {"Lines": "10", "Samples": "8"}


def test_geopackage_layer_without_geometry_does_not_block_project_extent(tmp_path):
    from pyproj import CRS

    from mining_pipeline.core.spatial import vector_io

    package = tmp_path / "null-geometry.gpkg"
    vector_io.write_typed_layer(
        package,
        "planned_work",
        "Point",
        {"name": "str"},
        [{"geometry": None, "name": "pending"}],
        crs_wkt=CRS.from_epsg(32647).to_wkt(),
    )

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


@pytest.mark.parametrize("qgis_version", ["3.34.0", "4.0.3"])
@pytest.mark.parametrize("extent_epsg", [32649, 4326])
def test_initial_extent_sets_native_project_default_view_in_project_crs(
    tmp_path, qgis_version, extent_epsg
):
    from pyproj import CRS

    extent = (
        QgzExtent(682049, 5454341, 682938, 5455354, crs_wkt=CRS.from_epsg(32649).to_wkt())
        if extent_epsg == 32649
        else QgzExtent(113.4, 49.2, 113.5, 49.3, crs_wkt=CRS.from_epsg(4326).to_wkt())
    )
    project = write_layered_qgz(
        tmp_path / "local-view.qgz",
        epsg=32649,
        title="Local drill view with regional context",
        layers=_layers(),
        initial_extent=extent,
        qgis_version=qgis_version,
    )
    root = _project_xml(project)
    view_settings = root.find("ProjectViewSettings")
    assert view_settings is not None
    default = view_settings.find("DefaultViewExtent")
    assert default is not None
    assert {key: float(default.attrib[key]) for key in ("xmin", "ymin", "xmax", "ymax")} == {
        key: float(root.findtext(f"./mapcanvas/extent/{key}") or "nan")
        for key in ("xmin", "ymin", "xmax", "ymax")
    }
    assert default.findtext("spatialrefsys/authid") == "EPSG:32649"
    assert view_settings.get("LoadProjectExtent", "0") == "0"
    assert view_settings.find("PresetFullExtent") is None
    assert len(root.findall("./projectlayers/maplayer")) == len(_layers())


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
                raster_style=pseudocolor_style(925.0, 1131.0, quantity="elevation"),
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


def test_polygon_fill_keeps_fill_and_outline_visually_distinct():
    symbol_type, properties = polygon_fill("245,130,15,55", "205,75,0,255", 1.1)
    assert symbol_type == "fill"
    assert properties["style"] == "solid"
    assert properties["color"] != properties["outline_color"]
    assert properties["outline_width"] == "1.1"


def test_raster_style_rejects_a_degenerate_stretch():
    with pytest.raises(ValueError, match="maximum must exceed"):
        gray_style(5.0, 5.0)


def test_prospect_heatmap_keeps_underlying_context_visible(tmp_path):
    style = pseudocolor_style(0.0, 100.0, quantity="magnitude", opacity=0.58)
    assert style.ramp[0][1] == "#00224e"
    assert style.ramp[-1][1] == "#fee838"
    assert len(style.ramp) == 257

    project = write_layered_qgz(
        tmp_path / "heatmap.qgz",
        epsg=32647,
        title="Prospect heatmap",
        layers=[
            QgzLayer(
                name="Prospectivity score heatmap (0-100)",
                source="score.tif",
                geometry="Raster",
                provider="gdal",
                raster_style=style,
            )
        ],
    )
    renderer = _project_xml(project).find(".//rasterrenderer[@type='singlebandpseudocolor']")
    assert renderer is not None
    assert float(renderer.get("opacity") or "nan") == pytest.approx(0.58)


@pytest.mark.parametrize("opacity", [-0.01, 1.01, float("nan")])
def test_raster_style_rejects_invalid_opacity(opacity):
    with pytest.raises(ValueError, match="opacity"):
        pseudocolor_style(0.0, 100.0, quantity="magnitude", opacity=opacity)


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


@pytest.mark.parametrize("shape", ["cube", "sphere"])
@pytest.mark.parametrize("rule_based", [False, True])
def test_point_3d_primitive_bounds_equal_declared_physical_dimensions(tmp_path, shape, rule_based):
    style = Point3DStyle(
        shape=shape,
        size_x_m=24,
        size_y_m=25,
        size_z_m=26,
        color_rules=(Point3DColorRule("Supported cells", '"supported" = 1', "215,35,45,255"),)
        if rule_based
        else (),
    )
    project = write_layered_qgz(
        tmp_path / "primitive-bounds.qgz",
        epsg=32649,
        title="Primitive dimensions",
        layers=[
            QgzLayer(
                name="Model cell dimensions",
                source="cells.gpkg|layername=cell_centres",
                geometry="Point",
                point_3d_style=style,
            )
        ],
    )
    root = _project_xml(project)
    symbols = root.findall("./projectlayers/maplayer/renderer-3d//symbol[@type='point']")
    assert symbols
    for symbol in symbols:
        options = {
            node.get("name"): float(node.get("value") or "nan")
            for node in symbol.findall("./shape-properties/Option/Option")
            if node.get("name") in {"size", "radius"}
        }
        # QGIS gives an undeclared cube a side of 10 and an undeclared sphere a radius of 10.
        # Their geometry is scaled by the symbol matrix, so checking that matrix alone cannot
        # establish the dimensions a user sees. Measure independently transformed bounds.
        half_extent = options.get("size", 10) / 2 if shape == "cube" else options.get("radius", 10)
        matrix = symbol.find("transform")
        assert matrix is not None
        values = [float(value) for value in (matrix.get("matrix") or "").split()]
        vertices = [
            tuple(half_extent * direction if axis == index else 0.0 for axis in range(3))
            for index in range(3)
            for direction in (-1, 1)
        ]
        transformed = [
            tuple(
                sum(values[row + 4 * column] * vertex[column] for column in range(3))
                + values[row + 12]
                for row in range(3)
            )
            for vertex in vertices
        ]
        bounds = [
            max(vertex[axis] for vertex in transformed)
            - min(vertex[axis] for vertex in transformed)
            for axis in range(3)
        ]
        assert bounds == pytest.approx([24, 25, 26])
        data = symbol.find("data")
        assert data is not None and data.get("alt-clamping") == "absolute"
        assert values[12:15] == [0, 0, 0]


def test_point_z_layer_supports_rule_based_3d_colours(tmp_path):
    project = write_layered_qgz(
        tmp_path / "graded-voxels.qgz",
        epsg=32649,
        title="Graded inversion",
        layers=[
            QgzLayer(
                name="Inversion Voxels P95 (3D)",
                source="model.gpkg|layername=inversion_voxels",
                geometry="Point",
                point_3d_style=Point3DStyle(
                    size_x_m=24.0,
                    size_y_m=25.0,
                    size_z_m=26.0,
                    color_rules=(
                        Point3DColorRule(
                            "P95-99",
                            '"susceptibility_percentile" >= 95 AND '
                            '"susceptibility_percentile" < 99',
                            "68,1,84,255",
                        ),
                        Point3DColorRule(
                            "P99-100",
                            '"susceptibility_percentile" >= 99',
                            "253,231,37,255",
                        ),
                    ),
                ),
            )
        ],
    )

    root = _project_xml(project)
    layer = root.find("./projectlayers/maplayer")
    assert layer is not None
    renderer = layer.find("renderer-3d")
    assert renderer is not None
    assert renderer.get("type") == "rulebased"
    assert renderer.get("layer") == layer.findtext("id")
    rules = renderer.findall("./rules/rule")
    assert [rule.get("description") for rule in rules] == ["P95-99", "P99-100"]
    transforms = [rule.find("symbol/transform") for rule in rules]
    assert all(transform is not None for transform in transforms)
    assert [transform.get("matrix") for transform in transforms if transform is not None] == [
        "24 0 0 0 0 25 0 0 0 0 26 0 0 0 0 1",
        "24 0 0 0 0 25 0 0 0 0 26 0 0 0 0 1",
    ]
    materials = [rule.find("symbol/material") for rule in rules]
    assert all(material is not None for material in materials)
    assert [material.get("diffuse") for material in materials if material is not None] == [
        "68,1,84,255,rgb:0.2666667,0.0039216,0.3294118,1",
        "253,231,37,255,rgb:0.9921569,0.9058824,0.145098,1",
    ]
    assert all(rule.get("key", "").startswith("{") for rule in rules)


def test_multipolygon_z_layer_carries_a_polygon_surface_renderer_for_qgis_3d(tmp_path):
    project = write_layered_qgz(
        tmp_path / "bodies.qgz",
        epsg=32649,
        title="Bodies",
        layers=[
            QgzLayer(
                name="block: mvi_amplitude p97 body (3D)",
                source="bodies.gpkg|layername=inversion_bodies",
                geometry="MultiPolygon",
                subset_string="\"body\" = 'block_mvi_amplitude_p97_Body_v01'",
                polygon_3d_style=Polygon3DStyle(
                    diffuse_color="204,31,26,255", ambient_color="102,15,13,255", opacity=0.45
                ),
            )
        ],
    )

    root = _project_xml(project)
    layer = root.find("./projectlayers/maplayer")
    assert layer is not None and layer.get("wkbType") == "MultiPolygonZ"
    renderer = layer.find("renderer-3d")
    assert renderer is not None and renderer.get("type") == "vector"
    assert renderer.get("layer") == layer.findtext("id")
    symbol = renderer.find("symbol")
    assert symbol is not None and symbol.get("type") == "polygon"
    data = symbol.find("data")
    assert data is not None
    assert data.get("alt-clamping") == "absolute" and data.get("alt-binding") == "vertex"
    assert data.get("extrusion-height") == "0" and data.get("add-back-faces") == "1"
    material = symbol.find("material")
    assert material is not None and material.get("opacity") == "0.45"
    assert material.get("diffuse") == "204,31,26,255,rgb:0.8,0.1215686,0.1019608,1"
    assert layer.findtext("subsetString") == "\"body\" = 'block_mvi_amplitude_p97_Body_v01'"

    with pytest.raises(ValueError, match="opacity"):
        Polygon3DStyle(opacity=0.0)
    with pytest.raises(ValueError, match="vector polygon"):
        write_layered_qgz(
            tmp_path / "bad-surface.qgz",
            epsg=32649,
            title="Bad",
            layers=[
                QgzLayer(
                    name="Not polygons",
                    source="points.gpkg|layername=points",
                    geometry="Point",
                    polygon_3d_style=Polygon3DStyle(),
                )
            ],
        )


@pytest.mark.parametrize("observer_side", [-1, 1])
def test_transparent_surface_contributes_once_from_either_side(tmp_path, observer_side):
    project = write_layered_qgz(
        tmp_path / "transparent-surface.qgz",
        epsg=32649,
        title="Transparent body surface",
        layers=[
            QgzLayer(
                name="Body surface",
                source="body.gpkg|layername=surface",
                geometry="MultiPolygon",
                polygon_3d_style=Polygon3DStyle(opacity=0.6),
            )
        ],
    )
    symbol = _project_xml(project).find("./projectlayers/maplayer/renderer-3d/symbol")
    assert symbol is not None
    data = symbol.find("data")
    material = symbol.find("material")
    assert data is not None and material is not None
    # QGIS tessellates each added back face with opposite winding and normal. Count the
    # copies facing each observer, independently of the serializer, before alpha blending.
    normals = [1, -1] if data.get("add-back-faces") == "1" else [1]
    visible = [
        normal
        for normal in normals
        if data.get("culling-mode") == "no-culling"
        or (data.get("culling-mode") == "back" and normal * observer_side > 0)
    ]
    assert len(visible) == 1
    opacity = float(material.get("opacity") or "nan")
    assert 1 - (1 - opacity) ** len(visible) == pytest.approx(0.6)
    assert data.get("alt-clamping") == "absolute" and data.get("alt-binding") == "vertex"
    assert data.get("offset") == data.get("height") == data.get("extrusion-height") == "0"


def test_qgis_3d_point_style_rejects_invalid_layer_or_dimensions(tmp_path):
    with pytest.raises(ValueError, match="positive finite"):
        Point3DStyle(size_z_m=0.0)
    with pytest.raises(ValueError, match="colour"):
        Point3DColorRule("Bad", '"value" > 0', "not-a-colour")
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
                raster_style=pseudocolor_style(900.0, 1100.0, quantity="elevation"),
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
    assert pose.get("z") == "0"
    assert float(pose.get("pitch") or "nan") > 0.0
    assert float(pose.get("dist") or "nan") > 0.0


def test_terrain_view_can_be_named_and_lifted_by_a_datum_offset(tmp_path):
    project = write_layered_qgz(
        tmp_path / "bodies-terrain.qgz",
        epsg=32649,
        title="Bodies",
        layers=[
            QgzLayer(
                name="Residual TMI",
                source="residual.tif",
                geometry="Raster",
                provider="gdal",
                raster_style=gray_style(-100.0, 100.0),
            ),
            QgzLayer(
                name="Terrain DEM",
                source="../../dem.tif",
                geometry="Raster",
                provider="gdal",
                visible=False,
                raster_style=gray_style(800.0, 1000.0),
            ),
            QgzLayer(
                name="mvi_amplitude p97 body (3D)",
                source="bodies.gpkg|layername=inversion_bodies",
                geometry="MultiPolygon",
                polygon_3d_style=Polygon3DStyle(),
            ),
            QgzLayer(
                name="Voxels (3D)",
                source="voxels.gpkg|layername=inversion_voxels",
                geometry="Point",
                visible=False,
                point_3d_style=Point3DStyle(),
            ),
        ],
        initial_extent=QgzExtent(683000.0, 5450000.0, 687000.0, 5454000.0),
        terrain_layer_name="Terrain DEM",
        terrain_exaggeration=1.0,
        terrain_view_name="Magnetic bodies 3D",
        terrain_offset_m=26.0,
    )

    root = _project_xml(project)
    provider = root.find('./ElevationProperties/terrainProvider[@type="raster"]/TerrainProvider')
    assert provider is not None and provider.get("layer") == "Terrain DEM_mining_pipeline"
    assert float(provider.get("offset") or "nan") == pytest.approx(26.0)
    view = root.find("./mapViewDocks3D/view")
    assert view is not None and view.get("name") == "Magnetic bodies 3D"
    terrain = view.find("./qgis3d/terrain")
    assert terrain is not None
    assert float(terrain.get("elevation-offset") or "nan") == pytest.approx(26.0)
    assert float(terrain.get("exaggeration") or "nan") == pytest.approx(1.0)
    # The scene renders the visible raster and the visible 3D body surface. The DEM stays a hidden
    # terrain source, and an unticked voxel layer stays out of the scene until the user asks for it.
    assert [node.get("id") for node in terrain.findall("./layers/layer")] == [
        "Residual TMI_mining_pipeline",
        "mvi_amplitude p97 body (3D)_mining_pipeline",
    ]
    with pytest.raises(ValueError, match="finite"):
        write_layered_qgz(
            tmp_path / "bad-offset.qgz",
            epsg=32649,
            title="Bad",
            layers=_layers(),
            terrain_offset_m=float("nan"),
        )


def test_terrain_layer_must_exist_in_the_project(tmp_path):
    with pytest.raises(ValueError, match="not present"):
        write_layered_qgz(
            tmp_path / "missing-terrain.qgz",
            epsg=32649,
            title="Missing",
            layers=_layers(),
            terrain_layer_name="Nowhere",
        )


def test_saved_3d_composition_can_show_scenarios_without_showing_them_in_2d(tmp_path):
    project = write_layered_qgz(
        tmp_path / "conditional-scouts.qgz",
        epsg=32649,
        title="Conditional scouts | scenario only; HOLD",
        layers=[
            QgzLayer(
                name="Scenario collar | actual RL unknown",
                source="scouts.gpkg|layername=display_collar",
                geometry="Point",
                visible=False,
                visible_in_3d=True,
                point_3d_style=Point3DStyle(),
            ),
            QgzLayer(
                name="Native context body",
                source="context.gpkg|layername=body",
                geometry="MultiPolygon",
                visible=False,
                polygon_3d_style=Polygon3DStyle(),
            ),
            QgzLayer(
                name="Terrain",
                source="terrain.tif",
                geometry="Raster",
                provider="gdal",
                visible=False,
            ),
        ],
        terrain_layer_name="Terrain",
        terrain_exaggeration=1,
        terrain_view_name="Conditional scouts | scenario only; HOLD",
    )
    root = _project_xml(project)
    assert all(
        node.get("checked") == "Qt::Unchecked"
        for node in root.findall("./layer-tree-group/layer-tree-group/layer-tree-layer")
    )
    scene = root.find("./mapViewDocks3D/view/qgis3d/terrain")
    assert scene is not None
    assert scene.get("layer") == "Terrain_mining_pipeline"
    assert scene.get("elevation-offset") == "0"
    assert scene.get("exaggeration") == "1"
    assert [node.get("id") for node in scene.findall("./layers/layer")] == [
        "Scenario collar | actual RL unknown_mining_pipeline",
    ]
    rendered = root.findall("./projectlayers/maplayer/renderer-3d")
    assert [node.get("type") for node in rendered] == ["vector", "vector"]
    assert all(
        node.get("alt-clamping") == "absolute"
        for node in root.findall("./projectlayers/maplayer/renderer-3d/symbol/data")
    )


def test_saved_3d_composition_honours_independent_hiding_and_unknown_crs(tmp_path):
    project = write_layered_qgz(
        tmp_path / "native-context.qgz",
        epsg=32649,
        title="Native context",
        layers=[
            QgzLayer(
                name="2D raster only",
                source="context.tif",
                geometry="Raster",
                provider="gdal",
                visible_in_3d=False,
            ),
            QgzLayer(
                name="Unknown CRS body",
                source="context.gpkg|layername=unlocated",
                geometry="MultiPolygon",
                visible_in_3d=True,
                crs_unknown=True,
                polygon_3d_style=Polygon3DStyle(),
            ),
            QgzLayer(
                name="Terrain",
                source="terrain.tif",
                geometry="Raster",
                provider="gdal",
                visible=False,
            ),
        ],
        terrain_layer_name="Terrain",
    )
    root = _project_xml(project)
    assert not root.findall("./mapViewDocks3D/view/qgis3d/terrain/layers/layer")
    unknown = root.find('./projectlayers/maplayer[layername="Unknown CRS body"]/srs')
    assert unknown is not None and unknown.find("./spatialrefsys/authid") is None


def test_saved_3d_terrain_requires_declared_source_coordinates(tmp_path):
    with pytest.raises(ValueError, match="terrain.*declared CRS"):
        write_layered_qgz(
            tmp_path / "unknown-terrain.qgz",
            epsg=32649,
            title="Unlocated terrain",
            layers=[
                QgzLayer(
                    name="Terrain",
                    source="unlocated.tif",
                    geometry="Raster",
                    provider="gdal",
                    crs_unknown=True,
                    visible=False,
                )
            ],
            terrain_layer_name="Terrain",
        )
    assert not (tmp_path / "unknown-terrain.qgz").exists()


@pytest.mark.parametrize("display_elevation", [942.25, -250.0])
def test_saved_3d_camera_can_frame_display_elevation_without_shifting_data(
    tmp_path, display_elevation
):
    project = write_layered_qgz(
        tmp_path / "framed-terrain.qgz",
        epsg=32649,
        title="Terrain display",
        layers=[
            QgzLayer(
                name="Terrain",
                source="terrain.tif",
                geometry="Raster",
                provider="gdal",
                visible=False,
            )
        ],
        initial_extent=QgzExtent(682000, 5454000, 683000, 5455000),
        terrain_layer_name="Terrain",
        terrain_exaggeration=1,
        terrain_view_center_z_m=display_elevation,
    )
    root = _project_xml(project)
    origin = root.find("./mapViewDocks3D/view/qgis3d/origin")
    assert origin is not None and origin.get("z") == "0"
    pose = root.find("./mapViewDocks3D/view/camera-pose")
    assert pose is not None and float(pose.get("z") or "nan") == display_elevation
    terrain = root.find("./mapViewDocks3D/view/qgis3d/terrain")
    assert terrain is not None and terrain.get("elevation-offset") == "0"
    assert terrain.get("exaggeration") == "1"
    provider = root.find("./ElevationProperties/terrainProvider/TerrainProvider")
    assert provider is not None and provider.get("offset") == "0"
    assert provider.get("scale") == "1"
    assert root.findtext("./projectlayers/maplayer/datasource") == "terrain.tif"


@pytest.mark.parametrize("display_elevation", [float("nan"), float("inf"), -float("inf")])
def test_saved_3d_camera_rejects_nonfinite_display_elevation(tmp_path, display_elevation):
    with pytest.raises(ValueError, match="camera.*finite"):
        write_layered_qgz(
            tmp_path / "invalid-camera.qgz",
            epsg=32649,
            title="Invalid camera",
            layers=[],
            terrain_view_center_z_m=display_elevation,
        )
    assert not (tmp_path / "invalid-camera.qgz").exists()


def test_rgb_style_writes_a_stretch_per_band_for_float_composites(tmp_path):
    """A shared 0-255 stretch renders a reflectance composite black; each band gets its own."""

    project = write_layered_qgz(
        tmp_path / "composite.qgz",
        epsg=32649,
        title="Composite",
        layers=[
            QgzLayer(
                name="Satellite composite",
                source="T49UFQ_True.tif",
                geometry="Raster",
                provider="gdal",
                raster_style=rgb_style(band_limits=((0.04, 0.19), (0.05, 0.15), (0.02, 0.11))),
            )
        ],
    )
    root = _project_xml(project)
    renderer = root.find("./projectlayers/maplayer/pipe/rasterrenderer")
    assert renderer is not None and renderer.get("type") == "multibandcolor"
    stretches = {
        tag: (
            float(renderer.findtext(f"./{tag}ContrastEnhancement/minValue") or "nan"),
            float(renderer.findtext(f"./{tag}ContrastEnhancement/maxValue") or "nan"),
        )
        for tag in ("red", "green", "blue")
    }
    assert stretches["red"] == pytest.approx((0.04, 0.19))
    assert stretches["green"] == pytest.approx((0.05, 0.15))
    assert stretches["blue"] == pytest.approx((0.02, 0.11))
    # Without per-band limits every band shares the style's own bounds, as before.
    default = rgb_style()
    assert default.band_limits == () and (default.minimum, default.maximum) == (0.0, 255.0)
    with pytest.raises(ValueError, match="three pairs"):
        rgb_style(band_limits=((0.0, 1.0),))
    with pytest.raises(ValueError, match="rgb style"):
        RasterStyle(kind="gray", band_limits=((0.0, 1.0), (0.0, 1.0), (0.0, 1.0)))
    with pytest.raises(ValueError, match="finite maximum above minimum"):
        rgb_style(band_limits=((0.0, 1.0), (1.0, 1.0), (0.0, 1.0)))


def test_pseudocolor_style_can_read_one_band_of_a_multiband_file_with_a_continuous_legend(
    tmp_path,
):
    style = pseudocolor_style(
        0.0, 100.0, quantity="magnitude", opacity=0.7, band=3, continuous_legend=True
    )
    project = write_layered_qgz(
        tmp_path / "bands.qgz",
        epsg=32647,
        title="Criterion bands",
        layers=[
            QgzLayer(
                name="Structure contribution",
                source="criteria.tif",
                geometry="Raster",
                provider="gdal",
                raster_style=style,
            )
        ],
    )
    renderer = _project_xml(project).find(".//rasterrenderer[@type='singlebandpseudocolor']")
    assert renderer is not None
    assert renderer.get("band") == "3"
    shader = renderer.find("rastershader/colorrampshader")
    assert shader is not None
    source_ramp = shader.find("colorramp")
    assert source_ramp is not None and source_ramp.get("type") == "gradient"
    options = {option.get("name"): option.get("value") for option in source_ramp.iter("Option")}
    assert options["color1"] == "0,34,78,255"
    assert options["color2"] == "254,232,56,255"
    assert (options["stops"] or "").startswith("0.00390625;0,35,79,255:0.0078125;0,36,81,255:")
    legend = shader.find("rampLegendSettings")
    assert legend is not None and legend.get("useContinuousLegend") == "1"
    assert len(shader.findall("item")) == 257

    plain = pseudocolor_style(0.0, 100.0, quantity="magnitude")
    assert plain.band == 1 and not plain.continuous_legend
    with pytest.raises(ValueError, match="band numbers"):
        pseudocolor_style(0.0, 100.0, quantity="magnitude", band=0)
    with pytest.raises(ValueError, match="continuous legend"):
        RasterStyle(kind="gray", continuous_legend=True)


def test_vector_layers_can_carry_a_map_tip(tmp_path):
    tip = '<b>[% "grid_id" %]</b> score [% "score" %]'
    project = write_layered_qgz(
        tmp_path / "tips.qgz",
        epsg=32647,
        title="Map tips",
        layers=[
            QgzLayer(
                name="Scored-cell grid",
                source="grid.gpkg|layername=cells",
                geometry="MultiPolygon",
                map_tip=tip,
            )
        ],
    )
    element = _project_xml(project).find(".//maplayer/mapTip")
    assert element is not None
    assert element.get("enabled") == "1"
    assert element.text == tip
    with pytest.raises(ValueError, match="map tip belongs to a vector layer"):
        write_layered_qgz(
            tmp_path / "bad.qgz",
            epsg=32647,
            title="Map tips",
            layers=[
                QgzLayer(
                    name="Raster",
                    source="r.tif",
                    geometry="Raster",
                    provider="gdal",
                    raster_style=pseudocolor_style(0.0, 1.0, quantity="magnitude"),
                    map_tip=tip,
                )
            ],
        )


def test_a_group_path_nests_groups_and_opens_only_the_outermost(tmp_path):
    layers = [
        QgzLayer("Cu", "a.gpkg|layername=cu", "Point", group=("Geochemistry", "Soil", "Zuun")),
        QgzLayer("Zn", "a.gpkg|layername=zn", "Point", group=("Geochemistry", "Soil", "Zuun")),
        QgzLayer("Holes", "b.gpkg|layername=holes", "Point", group=("Geochemistry", "Core")),
        QgzLayer("Licence", "c.gpkg|layername=licence", "Polygon", group="Base"),
    ]
    root = _project_xml(write_layered_qgz(tmp_path / "n.qgz", epsg=32649, title="N", layers=layers))
    tree = root.find("layer-tree-group")
    assert tree is not None
    top = tree.findall("layer-tree-group")
    assert [group.get("name") for group in top] == ["Geochemistry", "Base"]
    assert [group.get("expanded") for group in top] == ["1", "1"]
    soil, core = top[0].findall("layer-tree-group")
    assert (soil.get("name"), core.get("name"), soil.get("expanded")) == ("Soil", "Core", "0")
    zuun = soil.find("layer-tree-group")
    assert zuun is not None and zuun.get("name") == "Zuun"
    assert [node.get("name") for node in zuun.findall("layer-tree-layer")] == ["Cu", "Zn"]
    assert [node.get("name") for node in core.findall("layer-tree-layer")] == ["Holes"]
    # Every layer is still listed once in the project and in the drawing order.
    assert len(root.findall("projectlayers/maplayer")) == len(root.findall("layerorder/layer")) == 4


def test_bookmarks_and_map_themes_are_written_as_qgis_writes_them(tmp_path):
    from mining_pipeline.products.qgis_views import QgzBookmark, QgzTheme

    # Two layers share a name: a theme names layers by their place, not by name.
    layers = [
        QgzLayer("Cu", "a.gpkg|layername=zuun", "Point", group="Zuun"),
        QgzLayer("Cu", "a.gpkg|layername=sant", "Point", group="Sant", visible=False),
        QgzLayer("Licence", "b.gpkg|layername=licence", "Polygon", group="Base"),
    ]
    root = _project_xml(
        write_layered_qgz(
            tmp_path / "views.qgz",
            epsg=32649,
            title="Views",
            layers=layers,
            bookmarks=[
                QgzBookmark("Licence", (499_750.0, 5_399_750.0, 500_650.0, 5_400_650.0)),
                QgzBookmark("Sant", (499_900.5, 5_399_900.0, 500_100.0, 5_400_100.25)),
            ],
            themes=[
                QgzTheme("Licence", (True, False, True)),
                QgzTheme("Sant", (False, True, True)),
            ],
        )
    )
    # A project's bookmarks and themes stand directly under <qgis>, where QGIS reads them.
    bookmarks = root.findall("Bookmarks/Bookmark")
    assert [b.get("name") for b in bookmarks] == ["Licence", "Sant"]
    assert len({b.get("id") for b in bookmarks}) == 2
    assert bookmarks[1].get("extent") == (
        "POLYGON((499900.5 5399900.0, 500100.0 5399900.0, 500100.0 5400100.25, "
        "499900.5 5400100.25, 499900.5 5399900.0))"
    )
    assert all(b.findtext("spatialrefsys/authid") == "EPSG:32649" for b in bookmarks)
    ids = [layer.findtext("id") for layer in root.findall("projectlayers/maplayer")]
    shown = {
        preset.get("name"): [(entry.get("id"), entry.get("visible")) for entry in preset]
        for preset in root.findall("visibility-presets/visibility-preset")
    }
    # Each theme lists only the layers it shows, so applying it hides every other one.
    assert shown == {
        "Licence": [(ids[0], "1"), (ids[2], "1")],
        "Sant": [(ids[1], "1"), (ids[2], "1")],
    }
    # A project given neither has none, as before.
    plain = _project_xml(
        write_layered_qgz(tmp_path / "plain.qgz", epsg=32649, title="P", layers=layers)
    )
    assert plain.find("Bookmarks") is None and plain.find("visibility-presets") is None


def test_a_map_theme_must_say_of_every_layer_whether_it_shows_it(tmp_path):
    from mining_pipeline.products.qgis_views import QgzBookmark, QgzTheme

    layers = [QgzLayer("Cu", "a.gpkg|layername=cu", "Point")]
    write = partial(write_layered_qgz, tmp_path / "bad.qgz", epsg=32649, title="T", layers=layers)
    with pytest.raises(ValueError, match="names 2 layers; the project holds 1"):
        write(themes=[QgzTheme("Zuun", (True, False))])
    with pytest.raises(ValueError, match="named more than once"):
        write(themes=[QgzTheme("Zuun", (True,)), QgzTheme("Zuun", (False,))])
    with pytest.raises(ValueError, match="positive width"):
        QgzBookmark("Zuun", (500_000.0, 5_400_000.0, 500_000.0, 5_400_100.0))
    with pytest.raises(ValueError, match="finite"):
        QgzBookmark("Zuun", (float("nan"), 5_400_000.0, 500_100.0, 5_400_100.0))


def test_terrain_support_ramps_render_with_current_palette():
    from mining_pipeline.products import color_ramps

    for quantity, palette in (("elevation", "elevation"), ("slope_angle", "slope")):
        style = pseudocolor_style(0.0, 100.0, quantity=quantity)
        assert style.ramp == color_ramps.stops(palette)


def test_a_colour_is_written_as_qgis_takes_it_opaque_or_at_an_opacity():
    from mining_pipeline.products.qgis_project import qgis_rgba

    assert qgis_rgba("#ff8000") == "255,128,0,255"
    assert qgis_rgba("#ff8000", 0.6) == "255,128,0,153"


def test_every_colour_form_the_packages_write_reads_as_its_own_channels():
    """The one colour writer gives, for every form the packages hand it, the text they wrote
    each their own way before (the presentation review of 11 December 2026, PRS-07): a hex
    colour's channels as its own two digits read them, whether rounded or cut, a named colour,
    red, green and blue from 0 to 1, and a colour already in 8-bit channels, and an opacity of
    n/255 as n."""

    import numpy as np
    from matplotlib.colors import to_rgb

    from mining_pipeline.products.qgis_project import qgis_rgba

    for byte in range(256):
        hex_colour = f"#{byte:02x}{255 - byte:02x}{byte // 2:02x}"
        digits = ",".join(str(int(hex_colour[i : i + 2], 16)) for i in (1, 3, 5))
        assert qgis_rgba(hex_colour, byte / 255) == f"{digits},{byte}"
        cut = ",".join(str(int(v * 255)) for v in color_ramps.hex_to_rgb(hex_colour))
        assert qgis_rgba(hex_colour) == f"{cut},255"
        assert qgis_rgba(np.divide([byte, 255 - byte, byte // 2], 255)) == f"{digits},255"
    for name in ("white", "teal", "black"):
        rounded = ",".join(str(round(v * 255)) for v in to_rgb(name))
        assert qgis_rgba(name, 0.25) == f"{rounded},64"
    for colour in color_ramps.sample_colours("resistivity", 7):
        rounded = ",".join(str(round(v * 255)) for v in colour)
        assert qgis_rgba(colour) == f"{rounded},255"
