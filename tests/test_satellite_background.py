"""A satellite natural-colour image as the faded background of the package maps and projects."""

from __future__ import annotations

import json
import zipfile
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import Point, box

from mining_pipeline.products import (
    licence_project,
    map_sheets,
    package_outputs,
    satellite_background,
    sheet_package,
)
from tests.helpers.natural_colour import CLEAR, REFLECTANCE, satellite_run
from tests.helpers.rasters import write_raster

EPSG = 32649
CRS = f"EPSG:{EPSG}"
WEST, NORTH = 500_000.0, 5_400_400.0
#: The scene's extent as a map frame (west, east, south, north).
FRAME = (WEST, WEST + 400.0, NORTH - 400.0, NORTH)
LICENCE = gpd.GeoDataFrame(geometry=[box(WEST, NORTH - 400, WEST + 400, NORTH)], crs=CRS)  # ty: ignore[no-matching-overload]


def _background(tmp_path: Path, terrain: Path | None = None):
    run = satellite_run(tmp_path / "satellite-r1", west=WEST, north=NORTH)
    background = satellite_background.read_background(run, within=LICENCE, terrain=terrain)
    assert background is not None
    return background


def _terrain(tmp_path: Path, name: str = "dem.tif", rise: float = 0.0) -> Path:
    """A terrain over the scene and around it; ``rise`` metres a cell towards the south-east,
    a slope facing the north-west sun."""

    columns, rows = np.meshgrid(np.arange(60), np.arange(60))
    return write_raster(
        tmp_path / name, (1000.0 + rise * (columns + rows)).astype("float32"), crs=CRS,
        transform=from_origin(WEST - 100.0, NORTH + 100.0, 10.0, 10.0),
    )  # fmt: skip


def test_a_package_draws_the_clearest_scene_of_the_run_it_names(tmp_path):
    from mining_pipeline.engine.workflows.package_layers import background as declared

    assert declared(None) is None
    background = _background(tmp_path)
    assert background.run_id == "satellite-r1" and background.scene.scene == CLEAR
    assert background.scene.usable_share[CLEAR] == 1.0
    assert background.title == "Sentinel-2 natural colour, 2025-10-11"
    assert background.credit.splitlines() == [
        "Background: Sentinel-2 natural colour, 2025-10-11",
        "Contains modified Copernicus Sentinel data 2025",
    ]
    statement = background.statement
    assert CLEAR in statement and "satellite-r1" in statement and "judgement" in statement
    assert "saturation cut to 50%" in statement and "50% opacity" in statement
    # A run without a Sentinel-2 natural colour draws none; a folder of another kind is refused.
    (tmp_path / "emit").mkdir()
    (tmp_path / "emit" / "Satellite_Layer_Styles.json").write_text('{"layers": []}', "utf-8")
    assert satellite_background.read_background(tmp_path / "emit") is None
    (tmp_path / "other").mkdir()
    with pytest.raises(ValueError, match="not a remote-sensing.process run"):
        satellite_background.read_background(tmp_path / "other")


@pytest.mark.parametrize(
    ("scene", "date"),
    [
        ("S2_L2A_20261004T043231_T46TGR", "2026-10-04"),
        # Nergui Undur's scenes are named by their date alone, with no time of day.
        ("S2_L2A_20251011", "2025-10-11"),
        ("S2B_MSIL2A_20250819T040551_N0511_R047_T47TPN_20250819T075113", "2025-08-19"),
        ("S2_L2A_20251311_T49TCM", None),
        ("S2_L2A", None),
        ("EMIT_L2B_MIN_001", None),
    ],
)
def test_a_scene_id_gives_its_date_only_where_it_holds_one(scene, date):
    assert satellite_background.scene_date(scene) == date


def test_the_attribution_year_is_the_scene_s_and_never_part_of_its_id(tmp_path):
    background = _background(tmp_path)
    undated = replace(background, scene=replace(background.scene, scene="S2_L2A", acquired=None))
    dated = replace(background, scene=replace(background.scene, scene="S2_L2A_20251011",
                                               acquired="2025-10-11"))  # fmt: skip
    assert dated.credit.splitlines() == [
        "Background: Sentinel-2 natural colour, 2025-10-11",
        "Contains modified Copernicus Sentinel data 2025",
    ]
    assert undated.attribution == "Contains modified Copernicus Sentinel data"
    assert undated.title == "Sentinel-2 natural colour, date not recorded"
    assert "S2_L" not in undated.credit
    assert "an unrecorded date" in undated.statement


def test_a_scene_takes_the_date_its_run_declares_before_its_id(tmp_path):
    run = satellite_run(tmp_path / "satellite-r1", west=WEST, north=NORTH)
    manifest = run / "Satellite_Evidence.json"
    record = json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else {}
    record["specification"] = {"scenes": [{"id": CLEAR, "acquisition_time": "2025-10-12T00:10Z"}]}
    manifest.write_text(json.dumps(record), encoding="utf-8")
    scene = satellite_background.natural_colour_scene(run, within=LICENCE)
    assert scene is not None and scene.acquired == "2025-10-12"


def test_the_background_keeps_half_its_saturation_and_is_shaded_by_the_relief(tmp_path):
    background = _background(tmp_path)
    image = background.image(FRAME, EPSG, pixels=40)
    assert image is not None and image.shape == (40, 40, 4)
    # Clear where the scene holds no value, opaque elsewhere.
    assert (image[:, :4, 3] == 0).all() and (image[:, 5:, 3] == 1).all()
    plain = satellite_background.srgb(np.asarray(REFLECTANCE) / 0.3)
    grey = float(np.dot(satellite_background.LUMA, plain))
    assert image[20, 20, :3] == pytest.approx(grey + 0.5 * (plain - grey))
    # Half the natural colour's chroma.
    chroma = np.ptp(image[20, 20, :3])
    assert chroma == pytest.approx(0.5 * np.ptp(plain))
    # Flat ground keeps its colour; a slope facing the sun is brighter, one facing away darker.
    columns, rows = np.meshgrid(np.arange(40), np.arange(40))
    flat = map_sheets.hillshade(np.zeros((40, 40)), 10.0)
    towards = map_sheets.hillshade(20.0 * (columns + rows), 10.0)
    away = map_sheets.hillshade(-20.0 * (columns + rows), 10.0)
    assert background.image(FRAME, EPSG, pixels=40, light=flat) == pytest.approx(image)
    lit = background.image(FRAME, EPSG, pixels=40, light=towards)
    shaded = background.image(FRAME, EPSG, pixels=40, light=away)
    assert lit is not None and shaded is not None
    assert (lit[20, 20, :3] > image[20, 20, :3]).all()
    assert (shaded[20, 20, :3] < image[20, 20, :3]).all()
    # Nothing is drawn of a frame the scene does not reach.
    assert background.image((WEST + 1000, WEST + 1400, NORTH, NORTH + 400), EPSG) is None


def test_the_view_s_picture_keeps_the_natural_colour_on_the_scene_s_cells(tmp_path):
    """The 3-D view's picture is the natural colour neither faded nor shaded, on the scene's own
    cells; a larger frame than its side allows is drawn on whole blocks of cells, each the mean
    of their reflectance and clear where any holds no value."""

    background = _background(tmp_path)
    drawn = background.picture(FRAME, EPSG, most_side=2048)
    assert drawn is not None
    image, extent = drawn
    # The scene's 40 by 40 cells of 10 m over the frame, north row first.
    assert image.shape == (40, 40, 4) and image.dtype == np.uint8
    assert extent == (WEST, NORTH - 400.0, WEST + 400.0, NORTH)
    natural = satellite_background.natural_rgba(np.asarray(REFLECTANCE)[:, None, None])[0, 0]
    assert (image[:, :4, 3] == 0).all() and (image[:, 4:] == natural).all()
    # The sheets' natural colour is the same encoding: 0 to 0.3 reflectance with one sRGB gamma.
    assert natural[:3].tolist() == [
        round(255 * value) for value in satellite_background.srgb(np.asarray(REFLECTANCE) / 0.3)
    ]
    # At most 12 pixels a side: blocks of 4 by 4 cells, ten of them across, the frame's whole
    # blocks only; the block over the first four columns, which hold no value, is clear.
    blocked, box = background.picture(FRAME, EPSG, most_side=12) or (None, None)
    assert blocked is not None and blocked.shape == (10, 10, 4)
    assert box == (WEST, NORTH - 400.0, WEST + 400.0, NORTH)
    assert (blocked[:, 0, 3] == 0).all() and (blocked[:, 1:] == natural).all()
    # Blocks of 3 leave the last cell at the east and south edges out.
    thirds, box = background.picture(FRAME, EPSG, most_side=14) or (None, None)
    assert thirds is not None and thirds.shape == (13, 13, 4)
    assert box == (WEST, NORTH - 390.0, WEST + 390.0, NORTH)
    # A block mixing cells with and without a value is clear, so no colour is made up.
    assert (thirds[:, 1, 3] == 0).all() and (thirds[:, 2:] == natural).all()
    # Nothing is drawn of a frame the scene does not reach.
    assert (
        background.picture((WEST + 1000, WEST + 1400, NORTH, NORTH + 400), EPSG, most_side=64)
        is None
    )


def test_qgis_resamples_the_background_and_the_hillshade_as_pictures_and_data_by_cell(tmp_path):
    """The natural colour and the hillshade beneath a project's layers are pictures, resampled
    bilinearly; a grey data layer keeps its cells."""

    from mining_pipeline.products.image_kinds import ImageKind
    from mining_pipeline.products.qgis_project import gray_style

    assert _background(tmp_path).style().resampling == "bilinear"
    assert ImageKind.PICTURE.qgis_resampling == "bilinear"
    assert ImageKind.DATA.qgis_resampling == gray_style(0.0, 1.0).resampling == "nearest"


def test_a_map_frame_draws_the_background_over_its_hillshade_only_where_one_is_named(tmp_path):
    import matplotlib

    matplotlib.use("Agg")
    terrain = _terrain(tmp_path)
    background = _background(tmp_path, terrain)
    plain = sheet_package.FrameShade(terrain, EPSG)(FRAME)
    assert isinstance(plain, map_sheets.Relief)
    # The terrain's own 10 m cells over the frame and two more beyond each of its edges.
    assert plain.shade.shape == (44, 44)
    assert plain.extent == (WEST - 20.0, WEST + 420.0, NORTH - 420.0, NORTH + 20.0)
    ground = sheet_package.FrameShade(terrain, EPSG, background)(FRAME)
    assert isinstance(ground, map_sheets.Ground)
    assert ground.relief is not None and np.array_equal(ground.relief.shade, plain.shade)
    # The background on the scene's own 10 m cells, which cover the frame exactly.
    assert ground.image.shape == (40, 40, 4) and ground.extent == FRAME
    assert ground.opacity == satellite_background.BACKGROUND_OPACITY == 0.5
    assert ground.credit == background.credit
    # Without terrain the background is drawn alone; beyond the scene the hillshade alone.
    alone = sheet_package.FrameShade(None, EPSG, background)(FRAME)
    assert isinstance(alone, map_sheets.Ground) and alone.relief is None
    beyond = (WEST - 100.0, WEST - 20.0, NORTH - 80.0, NORTH)
    assert isinstance(
        sheet_package.FrameShade(terrain, EPSG, background)(beyond), map_sheets.Relief
    )
    # The hillshade is drawn as before and the background over it, at its opacity, with its
    # credit; a hillshade alone names no background. Both are pictures, drawn bilinearly.
    figure = map_sheets.new_sheet()
    axes = map_sheets.base_map(figure, (0.1, 0.1, 0.5, 0.8), FRAME, epsg=EPSG, relief=ground)
    assert [image.get_alpha() for image in axes.get_images()] == [0.6, 0.5]
    assert {image.get_interpolation() for image in axes.get_images()} == {"bilinear"}
    assert any(text.get_text() == background.credit for text in axes.texts)
    small = map_sheets.base_map(
        figure, (0.7, 0.1, 0.2, 0.2), FRAME, epsg=EPSG, relief=ground, furniture=False
    )
    assert len(small.get_images()) == 2 and not small.texts
    bare = map_sheets.base_map(figure, (0.1, 0.1, 0.5, 0.8), FRAME, epsg=EPSG, relief=plain)
    assert [image.get_alpha() for image in bare.get_images()] == [0.6]
    assert not any("Copernicus" in text.get_text() for text in bare.texts)
    # Over a hillshade a package drew itself (the drill design plans'), the background is drawn
    # on its own cells, every one of them, over the ground they cover.
    axes = figure.add_axes((0.1, 0.1, 0.5, 0.8))
    background.draw(axes, FRAME, EPSG, plain)
    (image,) = axes.get_images()
    assert image.get_array().shape[:2] == (40, 40) and image.get_alpha() == 0.5
    assert tuple(image.get_extent()) == FRAME and image.get_interpolation() == "bilinear"
    assert [text.get_text() for text in axes.texts] == [background.credit]


def _project_layers(qgz: Path) -> list[tuple[str, str]]:
    """Every layer of a project in tree order: its group and its name."""

    with zipfile.ZipFile(qgz) as archive:
        root = ET.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )
    found = []

    def visit(group, name):
        for child in group:
            if child.tag == "layer-tree-group":
                visit(child, child.get("name") or "")
            elif child.tag == "layer-tree-layer":
                found.append((name, child.get("name") or ""))

    tree = root.find("layer-tree-group")
    assert tree is not None
    visit(tree, "")
    return found


def _package(folder: Path, stem: str, background=None) -> Path:
    samples = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"sample_id": ["S1", "S2"]},
        geometry=[Point(WEST + 100, NORTH - 100), Point(WEST + 300, NORTH - 300)],
        crs=CRS,
    )
    package_outputs.write_outputs(
        folder, stem, title="Lic: surface geochemistry", epsg=EPSG,
        layers=[package_outputs.Layer("samples", samples, "Samples", "Zuun soil")],
        background=background,
    )  # fmt: skip
    package_outputs.write_index(folder, stem, project="Lic", package="geochemistry")
    return folder


def test_a_package_project_draws_the_background_beneath_every_layer(tmp_path):
    import rasterio

    background = _background(tmp_path, _terrain(tmp_path))
    folder = _package(tmp_path / "with" / "package", "Lic_Geochemistry_Package", background)
    bare = _package(tmp_path / "bare" / "package", "Lic_Geochemistry_Package")
    raster = folder / f"rasters/background_{CLEAR}.tif"
    with rasterio.open(raster) as dataset:
        assert (dataset.count, dataset.dtypes[0], dataset.nodata) == (3, "uint8", 0.0)
        assert dataset.crs.to_epsg() == EPSG and dataset.res == pytest.approx((10.0, 10.0))
        assert dataset.tags()["scene"] == CLEAR and dataset.tags()["opacity"] == "0.5"
        values = dataset.read()
    # Cells the scene holds no value in are no data, so QGIS leaves them clear.
    assert (values[:, :, 0] == 0).all() and (values[:, :, -1] > 0).all()
    assert _project_layers(folder / "Lic_Geochemistry_Package.qgz") == [
        ("Zuun soil", "Samples"),
        ("Background", "Sentinel-2 natural colour, 2025-10-11"),
    ]
    index = json.loads((folder / "Lic_Geochemistry_Package_Index.json").read_text("utf-8"))
    record = index["qgis_project"]["layers"][-1]
    assert record["source"] == f"rasters/background_{CLEAR}.tif" and record["visible"]
    style = record["raster_style"]
    assert (style["kind"], style["opacity"], style["minimum"], style["maximum"]) == (
        "rgb", 0.5, 0.0, 255.0,
    )  # fmt: skip
    # The background does not move the extent the project opens on.
    opened = json.loads((bare / "Lic_Geochemistry_Package_Index.json").read_text("utf-8"))
    assert index["qgis_project"]["extent"] == opened["qgis_project"]["extent"]
    assert not (bare / "rasters").exists()
    # The Methods sheet says what the background is and where it came from.
    methods = package_outputs.provenance_sheets(
        "Lic", statements=[], runs=[], files=[], epsg=EPSG, terrain=None, sources_name="x.csv",
        background=background,
    )[0].draw()  # fmt: skip
    assert any(
        "Background: the Sentinel-2 L2A natural colour" in text.get_text() for text in methods.texts
    )


def test_the_licence_project_draws_one_background_over_its_hillshade(tmp_path):
    terrain = _terrain(tmp_path)
    background = _background(tmp_path, terrain)
    folder = _package(tmp_path / "geochem-r1" / "package", "Lic_Geochemistry_Package", background)
    spec = licence_project.LicenceProjectSpec(project="Lic", epsg=EPSG, boundary="licence.shp")
    facts = licence_project.write_licence_project(
        tmp_path / "licence", spec, [licence_project.read_package(folder)], run_ids=["geochem-r1"],
        boundary=LICENCE, areas=[], terrain=terrain, provenance=([], []), background=background,
    )  # fmt: skip
    project = tmp_path / "licence" / licence_project.FOLDER
    layers = _project_layers(project / "Lic_Licence.qgz")
    # The package's own background is neither drawn nor copied: the base draws one for every
    # package, over the opaque hillshade and beneath everything else.
    assert layers[-2:] == [
        ("Background", "Sentinel-2 natural colour, 2025-10-11"),
        ("Base", "Terrain hillshade (dem.tif)"),
    ]
    assert sum(name == "Sentinel-2 natural colour, 2025-10-11" for _, name in layers) == 1
    assert not list((project / "data" / "Lic_Geochemistry_Package").rglob("background_*"))
    assert (project / "data" / "base" / "Lic_Licence_Background.tif").is_file()
    assert facts["background"]["scene"] == CLEAR and facts["background"]["opacity"] == 0.5
    assert facts["packages"][0]["layers"] == 1


@pytest.mark.parametrize(
    "operation",
    [
        "geochemistry.package",
        "geology.package",
        "magnetics.package",
        "ip.package",
        "ip.volume-package",
        "drilling.database-package",
        "drilling.package",
        "drilling.trench-package",
        "interpretation.licence-project",
        "interpretation.scene",
    ],
)
def test_each_map_drawing_package_binds_the_satellite_run_it_names(operation):
    from mining_pipeline.engine.phase_registry import operation_spec

    spec = operation_spec(operation)
    assert "satellite_run" in spec.input_keys and "satellite_run" in spec.run_folder_inputs


def test_the_mineral_systems_package_draws_on_the_satellite_run_its_mapping_read():
    from mining_pipeline.engine.phase_registry import operation_spec

    mapping = operation_spec("interpretation.mineral-systems")
    package = operation_spec("interpretation.mineral-systems-package")
    assert "satellite_run" in mapping.run_folder_inputs
    assert package.run_folder_inputs == ("mineral_systems_run",)
