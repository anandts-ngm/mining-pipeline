"""One QGIS project of a licence, drawn from its packages' standard outputs."""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import Point, box

from mining_pipeline.products import color_ramps, licence_project, package_outputs
from mining_pipeline.products.qgis_project import RasterStyle, pseudocolor_style
from tests.helpers.rasters import write_raster

CRS = "EPSG:32649"
LICENCE = box(499_800, 5_399_800, 500_600, 5_400_600)


def _frame(geometries, **columns):
    return gpd.GeoDataFrame(columns, geometry=list(geometries), crs=CRS)  # ty: ignore[no-matching-overload]


def _geochemistry(folder: Path) -> Path:
    """A geochemistry package: one population drawn as two element views, and its outlines."""

    samples = _frame(
        [Point(500_100, 5_400_100), Point(500_200, 5_400_300)],
        sample_id=["S1", "S2"], Cu_ppm=[10.0, 300.0], Zn_ppm=[40.0, 90.0],
    )  # fmt: skip
    styles = {
        element: package_outputs.scale_qml(
            f"{element}_ppm",
            color_ramps.resolve_scale(
                color_ramps.quantity_style("concentration_ppm", unit="ppm"),
                samples[f"{element}_ppm"],
            ),
            samples[f"{element}_ppm"],
        )
        for element in ("Cu", "Zn")
    }
    package_outputs.write_outputs(
        folder, "Lic_Geochemistry_Package", title="Lic: surface geochemistry", epsg=32649,
        layers=[
            package_outputs.Layer("samples", samples, "Samples", "Zuun soil", styles["Cu"],
                                  label="sample_id", tip="<b>[% sample_id %]</b>"),
            package_outputs.Layer("licence", _frame([LICENCE]), "Licence", "Outlines"),
        ],
        views=[
            package_outputs.View("samples", "Cu (ppm)", "Zuun soil", styles["Cu"], visible=True),
            package_outputs.View("samples", "Zn (ppm)", "Zuun soil", styles["Zn"]),
        ],
    )  # fmt: skip
    package_outputs.write_index(folder, "Lic_Geochemistry_Package", project="Lic",
                                package="geochemistry")  # fmt: skip
    return folder


def _magnetics(folder: Path) -> Path:
    """A magnetics package: a field grid shown on opening, a class grid and anomaly picks."""

    write_raster(
        folder / "rasters" / "tmi.tif", np.linspace(-80, 80, 64, dtype="float32").reshape(8, 8),
        crs=CRS, transform=from_origin(499_900, 5_400_500, 50, 50),
    )  # fmt: skip
    field = pseudocolor_style(-80.0, 80.0, quantity="residual_tmi", resampling="nearest")
    classes = RasterStyle(kind="paletted", categories=((1, "high", "#ff0000"),), opacity=0.6)
    picks = _frame([Point(500_000, 5_400_200)], pick_id=["P1"])
    package_outputs.write_outputs(
        folder, "Lic_Magnetics_Package", title="Lic: magnetics", epsg=32649,
        layers=[
            package_outputs.Layer("anomaly_picks", picks, "Anomaly picks", "Picks", label="pick_id"),
            package_outputs.Layer("licence", _frame([LICENCE]), "Licence", "Outlines"),
        ],
        rasters=[
            package_outputs.Raster("rasters/tmi.tif", "Residual field (nT)", "Licence field",
                                   field, visible=True),
            package_outputs.Raster("rasters/tmi.tif", "Classes", "Licence field", classes),
        ],
        groups=["Outlines", "Picks", "Licence field"],
    )  # fmt: skip
    package_outputs.write_index(folder, "Lic_Magnetics_Package", project="Lic", package="magnetics")
    return folder


@pytest.fixture
def packages(tmp_path):
    return [
        _geochemistry(tmp_path / "geochem-r1" / "package"),
        _magnetics(tmp_path / "mag-r1" / "package"),
    ]


def _write(tmp_path, folders, *, terrain=True, output="licence"):
    terrain_path = None
    if terrain:
        terrain_path = write_raster(
            tmp_path / "dem.tif",
            np.add.outer(np.arange(40.0), np.arange(40.0)).astype("float32") * 3.0 + 1200.0,
            crs=CRS, transform=from_origin(499_000, 5_401_000, 50, 50),
        )  # fmt: skip
    spec = licence_project.LicenceProjectSpec(project="Lic", epsg=32649, boundary="licence.shp")
    packages = [licence_project.read_package(folder) for folder in folders]
    facts = licence_project.write_licence_project(
        tmp_path / output, spec, packages, run_ids=["geochem-r1", "mag-r1"][: len(packages)],
        boundary=_frame([LICENCE]), areas=[("Zuun", box(500_000, 5_400_000, 500_400, 5_400_400))],
        terrain=terrain_path, provenance=([], []),
    )  # fmt: skip
    return tmp_path / output / licence_project.FOLDER, facts


def _project(folder: Path) -> ET.Element:
    with zipfile.ZipFile(folder / "Lic_Licence.qgz") as archive:
        return ET.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )


def _layers(root: ET.Element) -> dict[tuple[str, ...], tuple[ET.Element, ET.Element]]:
    """Every layer's tree entry and map layer, by the path of groups it sits in and its name."""

    by_id = {layer.findtext("id"): layer for layer in root.iter("maplayer")}
    found: dict[tuple[str, ...], tuple[ET.Element, ET.Element]] = {}

    def visit(group, path):
        for child in group:
            if child.tag == "layer-tree-group":
                visit(child, (*path, child.get("name") or ""))
            elif child.tag == "layer-tree-layer":
                found[(*path, child.get("name") or "")] = (child, by_id[child.get("id")])

    tree = root.find("layer-tree-group")
    assert tree is not None
    visit(tree, ())
    return found


def _package_layer(folder: Path, stem: str, name: str) -> ET.Element:
    with zipfile.ZipFile(folder / f"{stem}.qgz") as archive:
        root = ET.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )
    return next(layer for layer in root.iter("maplayer") if layer.findtext("layername") == name)


def _xml(element: ET.Element | None) -> str:
    assert element is not None
    return ET.tostring(element, encoding="unicode")


def test_every_package_layer_is_drawn_with_its_own_style_from_a_copy_beside_the_project(
    tmp_path, packages
):
    folder, facts = _write(tmp_path, packages)
    root = _project(folder)
    layers = _layers(root)
    geochem, mag = "Lic: surface geochemistry", "Lic: magnetics"
    # Filed as the 3-D view files its runs, base at the bottom; a group per package, then the
    # package's own groups.
    tree = root.find("layer-tree-group")
    assert tree is not None
    assert [group.get("name") for group in tree.findall("layer-tree-group")] == [
        "Context", "Geochemistry", "Geophysics", "Base",
    ]  # fmt: skip
    assert set(layers) == {
        ("Context", geochem, "Outlines", "Licence"),
        ("Context", mag, "Outlines", "Licence"),
        ("Geochemistry", geochem, "Zuun soil", "Cu (ppm)"),
        ("Geochemistry", geochem, "Zuun soil", "Zn (ppm)"),
        ("Geophysics", mag, "Picks", "Anomaly picks"),
        ("Geophysics", mag, "Licence field", "Residual field (nT)"),
        ("Geophysics", mag, "Licence field", "Classes"),
        ("Base", "Sub-areas"),
        ("Base", "Licence"),
        ("Base", "Terrain hillshade (dem.tif)"),
    }
    assert facts["layers"] == len(layers) == 10
    # Each layer keeps its package's style, label and tip, read from the copy beside the project.
    for path, (stem, name) in {
        ("Geochemistry", geochem, "Zuun soil", "Cu (ppm)"): ("Lic_Geochemistry_Package", "Cu (ppm)"),
        ("Geochemistry", geochem, "Zuun soil", "Zn (ppm)"): ("Lic_Geochemistry_Package", "Zn (ppm)"),
        ("Geophysics", mag, "Picks", "Anomaly picks"): ("Lic_Magnetics_Package", "Anomaly picks"),
        ("Geophysics", mag, "Licence field", "Residual field (nT)"):
            ("Lic_Magnetics_Package", "Residual field (nT)"),
        ("Geophysics", mag, "Licence field", "Classes"): ("Lic_Magnetics_Package", "Classes"),
    }.items():  # fmt: skip
        package_folder = packages[0] if "Geochemistry" in stem else packages[1]
        original = _package_layer(package_folder, stem, name)
        _, drawn = layers[path]
        for tag in ("renderer-v2", "pipe", "labeling", "mapTip"):
            if original.find(tag) is not None:
                assert _xml(drawn.find(tag)) == _xml(original.find(tag)), (name, tag)
        source = drawn.findtext("datasource") or ""
        assert source == f"data/{stem}/{original.findtext('datasource')}"
        assert (folder / source.partition("|")[0]).is_file()
    # What each package shows on opening shows; its outlines give way to the base's.
    shown = {path[-1] for path, (node, _) in layers.items() if node.get("checked") == "Qt::Checked"}
    assert shown == {"Cu (ppm)", "Anomaly picks", "Residual field (nT)", "Sub-areas", "Licence",
                     "Terrain hillshade (dem.tif)"}  # fmt: skip
    assert all(
        node.get("checked") == "Qt::Unchecked"
        for path, (node, _) in layers.items()
        if path[0] == "Context"
    )
    assert facts["layers_shown_on_opening"] == len(shown) == 6

    # The hillshade beneath everything is a picture, resampled bilinearly; the data are drawn
    # cell by cell.
    def resampler(path):
        sampler = layers[path][1].find("pipe/rasterresampler")
        return None if sampler is None else sampler.get("zoomedInResampler")

    assert resampler(("Base", "Terrain hillshade (dem.tif)")) == "bilinear"
    assert resampler(("Geophysics", mag, "Licence field", "Residual field (nT)")) is None
    # It opens on the licence.
    assert float(root.findtext("mapcanvas/extent/xmin") or 0) == pytest.approx(499_800 - 50)
    # The project and its data move together: every path is relative and inside its folder.
    for _, layer in layers.values():
        assert not Path((layer.findtext("datasource") or "").partition("|")[0]).is_absolute()
    # A GeoPackage is copied, never linked, as QGIS may write to one it opens.
    copied = folder / "data" / "Lic_Geochemistry_Package" / "Lic_Geochemistry_Package.gpkg"
    assert not os.path.samefile(copied, packages[0] / "Lic_Geochemistry_Package.gpkg")
    assert copied.read_bytes() == (packages[0] / "Lic_Geochemistry_Package.gpkg").read_bytes()
    grid = folder / "data" / "Lic_Magnetics_Package" / "rasters" / "tmi.tif"
    assert grid.read_bytes() == (packages[1] / "rasters" / "tmi.tif").read_bytes()


def test_the_licence_project_records_its_packages_and_its_own_layers(tmp_path, packages):
    folder, facts = _write(tmp_path, packages)
    assert [(item["run_id"], item["package"], item["category"]) for item in facts["packages"]] == [
        ("geochem-r1", "geochemistry", "Geochemistry"),
        ("mag-r1", "magnetics", "Geophysics"),
    ]
    assert facts["packages"][1]["files_hard_linked"] + facts["packages"][1]["files_copied"] == 2
    index = json.loads((folder / "Lic_Licence_Index.json").read_text(encoding="utf-8"))
    assert index["package"] == "licence project"
    assert len(index["qgis_project"]["layers"]) == facts["layers"]
    files = {item["file"] for item in index["outputs"]}
    assert {
        "Lic_Licence.qgz",
        "Lic_Licence_Sources.csv",
        "Lic_Licence_Facts.json",
        "data/base/Lic_Licence_Base.gpkg",
        "data/base/Lic_Licence_Hillshade.tif",
        "data/Lic_Magnetics_Package/rasters/tmi.tif",
    } <= files


def _faults(folder: Path, stem: str, kind: str, group: str) -> Path:
    """A package of one kind whose layers include the maps' faults, shown on opening."""

    from shapely.geometry import LineString

    faults = _frame([LineString([(500_000, 5_400_000), (500_300, 5_400_300)])], source=["map"])
    package_outputs.write_outputs(
        folder, stem, title=f"Lic: {kind}", epsg=32649,
        layers=[package_outputs.Layer("faults", faults, "Mapped fault", group, visible=True)],
    )  # fmt: skip
    package_outputs.write_index(folder, stem, project="Lic", package=kind)
    return folder


def test_beside_the_geology_package_another_packages_mapped_structures_are_context(tmp_path):
    from mining_pipeline.products import geology_map

    folders = [
        _faults(tmp_path / "geology-r1" / "package", "Lic_Geology", "geology", "Structures"),
        _faults(
            tmp_path / "ms-r1" / "package", "Lic_Mineral_Systems", "mineral systems",
            geology_map.STRUCTURES_GROUP,
        ),
    ]  # fmt: skip
    spec = licence_project.LicenceProjectSpec(project="Lic", epsg=32649, boundary="licence.shp")
    licence_project.write_licence_project(
        tmp_path / "out", spec, [licence_project.read_package(f) for f in folders],
        run_ids=["geology-r1", "ms-r1"], boundary=_frame([LICENCE]), areas=[], terrain=None,
        provenance=([], []),
    )  # fmt: skip
    layers = _layers(_project(tmp_path / "out" / licence_project.FOLDER))
    faults = {key[:-1]: entry.get("checked") for key, (entry, _) in layers.items() if key[-1] == "Mapped fault"}  # fmt: skip
    # The geology package's faults are drawn; the mineral systems' copy waits in Context.
    assert faults == {
        ("Geology", "Lic: geology", "Structures"): "Qt::Checked",
        ("Context", "Lic: mineral systems", geology_map.STRUCTURES_GROUP): "Qt::Unchecked",
    }


def test_beside_the_ip_package_the_ip_3d_packages_lines_are_context(tmp_path):
    """The IP 3-D package draws the same lines as the IP package; both are filed under
    Geophysics, and the 3-D package's copy of the lines waits in Context."""

    folders = [
        _faults(tmp_path / "ip-r1" / "package", "Lic_IP_Package", "ip", "Lines"),
        _faults(tmp_path / "ip3d-r1" / "package", "Lic_IP_3D_Package", "ip-3d", "Lines"),
    ]
    spec = licence_project.LicenceProjectSpec(project="Lic", epsg=32649, boundary="licence.shp")
    licence_project.write_licence_project(
        tmp_path / "out", spec, [licence_project.read_package(f) for f in folders],
        run_ids=["ip-r1", "ip3d-r1"], boundary=_frame([LICENCE]), areas=[], terrain=None,
        provenance=([], []),
    )  # fmt: skip
    layers = _layers(_project(tmp_path / "out" / licence_project.FOLDER))
    lines = {key[:-1]: entry.get("checked") for key, (entry, _) in layers.items() if key[-1] == "Mapped fault"}  # fmt: skip
    assert lines == {
        ("Geophysics", "Lic: ip", "Lines"): "Qt::Checked",
        ("Context", "Lic: ip-3d", "Lines"): "Qt::Unchecked",
    }


ZUUN = box(500_000, 5_400_000, 500_400, 5_400_400)
SANT = box(499_850, 5_399_850, 499_950, 5_399_950)


def _views(root: ET.Element):
    """The project's spatial bookmarks, each name with its extent, and its map themes, each name
    with the paths of the layers it shows; every theme names layers the project holds."""

    from shapely import wkt

    paths = {layer.findtext("id"): path for path, (_, layer) in _layers(root).items()}
    bookmarks = {}
    for bookmark in root.findall("Bookmarks/Bookmark"):
        assert bookmark.findtext("spatialrefsys/authid") == "EPSG:32649"
        bookmarks[bookmark.get("name")] = wkt.loads(bookmark.get("extent") or "").bounds
    themes = {}
    for preset in root.findall("visibility-presets/visibility-preset"):
        assert {entry.get("visible") for entry in preset.findall("layer")} <= {"1"}
        themes[preset.get("name")] = {paths[entry.get("id")] for entry in preset.findall("layer")}
    return bookmarks, themes


def _area_packages(tmp_path: Path) -> list[Path]:
    """A licence of two areas, Zuun and Sant. Its geochemistry package has a population at each
    and opens on Zuun's; its magnetics package opens on the licence's field, with Sant's detail
    grids and a model of Zuun (known by its run) hidden; and Sant has drill designs."""

    def outline() -> package_outputs.Layer:
        return package_outputs.Layer("licence", _frame([LICENCE]), "Licence", "Outlines")

    def samples(x: float) -> gpd.GeoDataFrame:
        return _frame([Point(x, 5_400_100), Point(x + 50, 5_400_150)], Cu_ppm=[10.0, 30.0])

    geochemistry = tmp_path / "geochem-r1" / "package"
    package_outputs.write_outputs(
        geochemistry, "Lic_Geochemistry_Package", title="Lic: surface geochemistry", epsg=32649,
        layers=[
            package_outputs.Layer("zuun_cu", samples(500_100), "Cu (ppm)", "Zuun soil"),
            package_outputs.Layer("zuun_zn", samples(500_100), "Zn (ppm)", "Zuun soil", visible=False),
            package_outputs.Layer("sant_cu", samples(499_860), "Cu (ppm)", "Sant soil", visible=False),
            package_outputs.Layer("sant_zn", samples(499_860), "Zn (ppm)", "Sant soil", visible=False),
            outline(),
        ],
    )  # fmt: skip
    package_outputs.write_index(geochemistry, "Lic_Geochemistry_Package", project="Lic",
                                package="geochemistry")  # fmt: skip
    magnetics = tmp_path / "mag-r1" / "package"
    write_raster(
        magnetics / "rasters" / "tmi.tif", np.linspace(-80, 80, 64, dtype="float32").reshape(8, 8),
        crs=CRS, transform=from_origin(499_900, 5_400_500, 50, 50),
    )  # fmt: skip
    field = pseudocolor_style(-80.0, 80.0, quantity="residual_tmi", resampling="nearest")
    model = "Model, 50 m below ground (lic-mag-3d-zuun-r1)"
    package_outputs.write_outputs(
        magnetics, "Lic_Magnetics_Package", title="Lic: magnetics", epsg=32649, layers=[outline()],
        rasters=[
            package_outputs.Raster("rasters/tmi.tif", "Residual field (nT)", "Licence field",
                                   field, visible=True),
            package_outputs.Raster("rasters/tmi.tif", "Residual field (nT)", "Sant", field),
            package_outputs.Raster("rasters/tmi.tif", "Vertical derivative (nT/m)", "Sant", field),
            package_outputs.Raster("rasters/tmi.tif", "Susceptibility (SI)", model, field),
        ],
    )  # fmt: skip
    package_outputs.write_index(magnetics, "Lic_Magnetics_Package", project="Lic",
                                package="magnetics")  # fmt: skip
    drilling = tmp_path / "drill-sant-r1" / "package"
    collars = _frame([Point(499_900, 5_399_900)], hole_id=["SD-01"])
    package_outputs.write_outputs(
        drilling, "Sant_Drill_Design_Package", title="Lic - Sant: drill designs", epsg=32649,
        layers=[
            package_outputs.Layer("collars", collars, "Collars", "Drill designs"),
            package_outputs.Layer("survey", collars, "Planned survey every 10 m", "Drill designs",
                                  visible=False),
            outline(),
        ],
    )  # fmt: skip
    package_outputs.write_index(drilling, "Sant_Drill_Design_Package", project="Lic - Sant",
                                package="drill design")  # fmt: skip
    return [geochemistry, magnetics, drilling]


def test_each_area_has_a_bookmark_and_a_map_theme_of_its_own_layers(tmp_path):
    folders = _area_packages(tmp_path)
    spec = licence_project.LicenceProjectSpec(project="Lic", epsg=32649, boundary="licence.shp")
    facts = licence_project.write_licence_project(
        tmp_path / "out", spec, [licence_project.read_package(folder) for folder in folders],
        run_ids=["geochem-r1", "mag-r1", "drill-sant-r1"], boundary=_frame([LICENCE]),
        areas=[("Zuun", ZUUN), ("Sant", SANT)], terrain=None, provenance=([], []),
    )  # fmt: skip
    root = _project(tmp_path / "out" / licence_project.FOLDER)
    bookmarks, themes = _views(root)
    # The licence at the extent the project opens on, each area at its outline widened as that
    # is: by 5% of its longer side, and at least 50 m.
    assert bookmarks == {
        "Licence": (499_750, 5_399_750, 500_650, 5_400_650),
        "Zuun": (499_950, 5_399_950, 500_450, 5_400_450),
        "Sant": (499_800, 5_399_800, 500_000, 5_400_000),
    }
    geochem, mag, drill = "Lic: surface geochemistry", "Lic: magnetics", "Lic - Sant: drill designs"
    base = {("Base", "Sub-areas"), ("Base", "Licence")}
    licence_field = ("Geophysics", mag, "Licence field", "Residual field (nT)")
    collars = ("Drilling", drill, "Drill designs", "Collars")
    # The licence's theme is the project as it opens.
    opening = {path for path, (node, _) in _layers(root).items() if node.get("checked") == "Qt::Checked"}  # fmt: skip
    assert themes["Licence"] == opening == {
        ("Geochemistry", geochem, "Zuun soil", "Cu (ppm)"), licence_field, collars, *base,
    }  # fmt: skip
    # An area's theme hides the other areas' layers and keeps the licence's. Where a package
    # shows none of the area's own layers on opening, it shows the first of them: Sant's first
    # element and first detail grid, and the model whose run names Zuun.
    assert themes["Zuun"] == {
        ("Geochemistry", geochem, "Zuun soil", "Cu (ppm)"), licence_field,
        ("Geophysics", mag, "Model, 50 m below ground (lic-mag-3d-zuun-r1)", "Susceptibility (SI)"),
        *base,
    }  # fmt: skip
    assert themes["Sant"] == {
        ("Geochemistry", geochem, "Sant soil", "Cu (ppm)"), licence_field,
        ("Geophysics", mag, "Sant", "Residual field (nT)"), collars, *base,
    }  # fmt: skip
    assert facts["bookmarks"][1] == {"name": "Zuun", "extent": [499_950, 5_399_950, 500_450, 5_400_450]}  # fmt: skip
    assert facts["themes"] == [
        {"name": "Licence", "layers_shown": 5},
        {"name": "Zuun", "layers_shown": 5},
        {"name": "Sant", "layers_shown": 6},
    ]


@pytest.mark.parametrize("areas", [[("Zuun", ZUUN)], []], ids=["one area", "no area"])
def test_a_licence_of_one_area_or_none_has_the_licence_view_beside_it(tmp_path, packages, areas):
    spec = licence_project.LicenceProjectSpec(project="Lic", epsg=32649, boundary="licence.shp")
    licence_project.write_licence_project(
        tmp_path / "out", spec, [licence_project.read_package(folder) for folder in packages],
        run_ids=["geochem-r1", "mag-r1"], boundary=_frame([LICENCE]), areas=areas, terrain=None,
        provenance=([], []),
    )  # fmt: skip
    bookmarks, themes = _views(_project(tmp_path / "out" / licence_project.FOLDER))
    assert list(bookmarks) == list(themes) == ["Licence", *(name for name, _ in areas)]
    # Every layer of the one area's packages is either Zuun's (its soil) or the licence's (the
    # field), so Zuun's theme shows what the project shows as it opens.
    assert all(shown == themes["Licence"] for shown in themes.values())


@pytest.mark.parametrize("names", [("Zuun", "zuun"), ("Zuun", "Licence")])
def test_areas_named_alike_or_as_the_licence_view_are_refused(tmp_path, packages, names):
    spec = licence_project.LicenceProjectSpec(project="Lic", epsg=32649, boundary="licence.shp")
    with pytest.raises(ValueError, match="each needs a name of its own"):
        licence_project.write_licence_project(
            tmp_path / "out", spec, [licence_project.read_package(folder) for folder in packages],
            run_ids=["geochem-r1", "mag-r1"], boundary=_frame([LICENCE]),
            areas=[(name, ZUUN) for name in names], terrain=None, provenance=([], []),
        )  # fmt: skip


def test_a_layer_is_of_the_areas_its_most_particular_name_names():
    patterns = licence_project._area_patterns(
        ["Zuun", "Zuun North", "Khar", "Altan Jim"], "Nudengiin Khar"
    )

    def named(*texts: str) -> set[str]:
        return set(licence_project._named(patterns, texts))

    # The layer's title first, then its group, then its package's title.
    assert named("Cu (ppm)", "Zuun soil", "Lic: geochemistry") == {"Zuun"}
    assert named("Zuun North: Cu", "Soil", "Nudengiin Khar - Altan Jim: drill designs") == {
        "Zuun North"
    }
    assert named("Collars", "Drill designs", "Nudengiin Khar - Altan Jim: drill designs") == {
        "Altan Jim"
    }
    # Whole words in any case and punctuation, so a run id names its area.
    assert named("Chargeability", "25 m below ground (nkh-ip-3d-altan-jim-20261116-r1)") == {
        "Altan Jim"
    }
    assert named("Zuunbayan soil", "Soil", "Lic") == set()
    # The licence's own name is no area's, and a text may name several.
    assert named("Field", "Licence field", "Nudengiin Khar licence: magnetics") == set()
    assert named("Field", "Khar", "Nudengiin Khar licence") == {"Khar"}
    assert named("Zuun and Altan Jim lines", "Lines", "Lic") == {"Zuun", "Altan Jim"}


def test_a_package_file_changed_since_its_index_is_refused(tmp_path, packages):
    gpkg = packages[1] / "Lic_Magnetics_Package.gpkg"
    gpkg.write_bytes(gpkg.read_bytes() + b"\0")
    with pytest.raises(ValueError, match="no longer matches the SHA-256"):
        _write(tmp_path, packages)


def test_a_package_the_project_cannot_draw_faithfully_is_refused(tmp_path, packages):
    index = packages[0] / "Lic_Geochemistry_Package_Index.json"
    document = json.loads(index.read_text(encoding="utf-8"))
    index.write_text(json.dumps({**document, "qgis_project": None}), encoding="utf-8")
    with pytest.raises(ValueError, match="records no QGIS project layers"):
        licence_project.read_package(packages[0])
    index.write_text(json.dumps({**document, "colour_standard": "0.1"}), encoding="utf-8")
    with pytest.raises(ValueError, match="colour standard"):
        licence_project.read_package(packages[0])
    index.write_text(json.dumps({**document, "package": "brochure"}), encoding="utf-8")
    with pytest.raises(ValueError, match="'brochure' package"):
        licence_project.read_package(packages[0])
    with pytest.raises(ValueError, match="0 package indexes"):
        licence_project.read_package(tmp_path)


def test_the_workflow_reads_its_specification_and_lists_every_file_behind_it(tmp_path, packages):
    from mining_pipeline.engine.workflows import licence_project as workflow

    _frame([LICENCE]).to_file(tmp_path / "licence.gpkg")
    _frame([box(500_000, 5_400_000, 500_400, 5_400_400)]).to_file(tmp_path / "zuun.gpkg")
    write_raster(
        tmp_path / "dem.tif", np.full((40, 40), 1200.0, "float32"),
        crs=CRS, transform=from_origin(499_000, 5_401_000, 50, 50),
    )  # fmt: skip
    spec = tmp_path / "licence_project.json"
    spec.write_text(
        json.dumps(
            {
                "project": "Lic",
                "epsg": 32649,
                "title": "Lic: every package",
                "terrain": "dem.tif",
                "boundary": "licence.gpkg",
                "areas": [{"name": "Zuun", "path": "zuun.gpkg"}],
            }
        ),
        encoding="utf-8",
    )
    result = workflow.execute(spec, tmp_path / "out", package_runs=[p.parent for p in packages])
    assert result["project"] == "project/Lic_Licence.qgz"
    assert [item["package"] for item in result["packages"]] == ["geochemistry", "magnetics"]
    sources = (tmp_path / "out" / "project" / "Lic_Licence_Sources.csv").read_text("utf-8")
    assert "licence_project.json" in sources and "licence.gpkg" in sources
    with pytest.raises(ValueError, match="at least one package run"):
        workflow.execute(spec, tmp_path / "none", package_runs=[])
