"""The satellite package: a sealed ``remote-sensing.process`` run drawn as A4 sheets with the
standard package outputs, and filed by the licence project under Remote sensing."""

from __future__ import annotations

import json
import zipfile
from dataclasses import replace

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import pytest

from tests.helpers import satellite_run as fixture

STEM = "Lic_Satellite"


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    from mining_pipeline.engine.workflows.satellite_package import execute

    root = tmp_path_factory.mktemp("satellite")
    run = fixture.satellite_run(root / "work")
    spec = fixture.inputs(root / "inputs")
    result = execute(spec, run, root / "out")
    return run, spec, root / "out" / "package", result


def _sheets(package) -> list[str]:
    return [
        path.name.removeprefix(f"{STEM}_").split("_", 1)[1].removesuffix(".png")
        for path in sorted(package.glob(f"{STEM}_*.png"))
    ]


def _drawing(run, *, areas=()):
    from mining_pipeline.core.methodology import methodology_resource_path
    from mining_pipeline.core.remote_sensing.mineral_systems import load_library
    from mining_pipeline.products.satellite_run import read_run
    from mining_pipeline.products.satellite_sheets import Drawing

    licence = gpd.GeoDataFrame(geometry=[fixture.LICENCE], crs=fixture.EPSG)  # ty: ignore[no-matching-overload]
    return Drawing(
        project="Lic", epsg=fixture.EPSG, run=read_run(run), boundary=licence, areas=list(areas),
        terrain=None, library=load_library(methodology_resource_path("mineral_systems.json")),
        created="2026-11-17",
    )  # fmt: skip


def test_the_package_writes_every_standard_output_and_one_sheet_per_product(built):
    _, _, package, result = built
    for name in (".pdf", ".gpkg", ".qgz", "_Facts.json", "_Sources.csv", "_Index.json"):
        assert (package / f"{STEM}{name}").is_file(), name
    # The package reports what is read from the scenes nowhere; Table 1 is the mineral-system
    # package's.
    assert not list(package.glob("*_JORC_Table1.csv"))
    assert _sheets(package) == [
        "Summary", "Coverage", "Natural_colour", "Detail_areas", "IronOxideIndex_B04B02",
        "FerricIndex_B11B08", "EMIT_AlOH_Sericite_2p20um", "EMIT_group_1_mineral_id",
        f"Emissivity_{fixture.AST05}", "Methods", "Sources",
    ]  # fmt: skip
    assert result["pdf_pages"] == 11
    facts = json.loads((package / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    assert facts["run_id"] == "sat-r1" and facts["background"]["scene"] == fixture.CLEAR
    ferric = next(page for page in facts["pages"] if page["sheet"] == "FerricIndex_B11B08")
    # The dates of one product share one stretch, so they compare.
    scales = list(ferric["scales"].values())
    assert len(scales) == 2 and scales[0] == scales[1]


def test_each_scene_is_covered_and_judged_by_its_own_mask(built):
    _, _, package, result = built
    # A quarter of the cloudy date's cells are unusable; a scene without a mask is judged by
    # the run's usable fraction of its quality-screened products.
    assert result["scenes"][fixture.CLOUDY] == {"licence_covered": 1.0, "usable": "75%"}
    assert result["scenes"][fixture.CLEAR]["usable"] == "100%"
    assert result["scenes"][fixture.AST05] == {"licence_covered": 1.0, "usable": "100%"}
    gpkg = package / f"{STEM}.gpkg"
    layers = {str(name) for name, _ in pyogrio.list_layers(gpkg)}
    assert {"licence", "areas", "scene_footprints", "usable_ground", "layer_styles"} <= layers
    footprints = gpd.read_file(gpkg, layer="scene_footprints")
    assert set(footprints["scene_id"]) == {
        fixture.CLOUDY, fixture.CLEAR, fixture.EMIT_A, fixture.EMIT_B, fixture.AST05,
    }  # fmt: skip
    ground = gpd.read_file(gpkg, layer="usable_ground")
    cloudy = ground[ground["scene_id"] == fixture.CLOUDY].set_index("class")
    assert cloudy.loc["not usable (usable-pixel mask)", "licence_share"] == pytest.approx(0.25)
    assert cloudy.loc["usable (usable-pixel mask)", "licence_share"] == pytest.approx(0.75)
    # The polygons are the mask's own cells, beyond the licence too: 6 and 14 columns of 20.
    assert cloudy.loc["not usable (usable-pixel mask)", "area_ha"] == pytest.approx(30.0)


def test_provider_classes_are_drawn_cell_by_cell_in_their_own_colours(built):
    """A mineral identification is drawn by class, never blended: every drawn pixel is one of
    its classes' colours, by nearest pixel, each class named by its provider library record and
    the largest share taking the first colour; the QGIS layer carries the same classes."""

    from mining_pipeline.products.color_ramps import hex_to_rgb
    from mining_pipeline.products.satellite_sheets import plan, prepare, product_sheet
    from mining_pipeline.products.satellite_sheets import provider_classes as classes_of

    run, _, package, _ = built
    drawing = _drawing(run)
    pages = plan(drawing.run, [], drawing.frame)
    prepare(drawing, pages)
    page = next(page for page in pages if page.kind == "classes")
    product = page.products[0]
    classes = classes_of(drawing, product)
    assert [label for _, _, label in classes.values()] == [
        f"{code}: {fixture.NAMES[code]}" for code in (20, 36, 8)
    ]
    assert list(classes) == [20, 36, 8]
    figure = product_sheet(drawing, page)
    images = [image for axes in figure.axes for image in axes.get_images()]
    drawn = next(image for image in images if image.get_array().dtype == np.uint8 and
                 image.get_array().shape[:2] == (fixture.CELLS, fixture.CELLS)
                 and image.get_alpha() in (None, 1.0))  # fmt: skip
    assert drawn.get_interpolation() == "none"
    pixels = np.asarray(drawn.get_array())
    seen = {tuple(int(v) for v in pixel[:3]) for pixel in pixels.reshape(-1, 4) if pixel[3]}
    allowed = {
        tuple(round(255 * c) for c in hex_to_rgb(colour)) for colour, _, _ in classes.values()
    }
    assert seen and seen <= allowed
    index = json.loads((package / f"{STEM}_Index.json").read_text(encoding="utf-8"))
    layer = next(
        item for item in index["qgis_project"]["layers"]
        if item["title"].endswith("EMIT_group_1_mineral_id")
    )  # fmt: skip
    style = layer["raster_style"]
    assert style["kind"] == "paletted" and style["resampling"] == "nearest"
    assert [label for _code, label, _colour in style["categories"]] == [
        label for _, _, label in classes.values()
    ]


def test_a_class_that_names_no_mineral_is_drawn_clear_and_the_depth_stretched_where_found(
    tmp_path,
):
    """Nergui Undur's EMIT group 1 painted class 0, where EMIT found no feature over 98.8 % of the
    licence, as its largest class, stretched the depth beside it from 0 to 1e-06 and said each
    'holds a value over 99% of the licence'. Class 0 is now named for what it is and drawn
    clear, the depth is stretched over the cells where the feature was found, and a group found
    nowhere in the licence draws no map."""

    from mining_pipeline.products.satellite_sheets import plan, prepare, product_sheet
    from mining_pipeline.products.satellite_sheets import provider_classes as classes_of

    # Columns 0 to 11 of 20 hold class 0 and a depth of 0: ten of the licence's sixteen.
    drawing = _drawing(fixture.satellite_run(tmp_path, featureless=12))
    pages = plan(drawing.run, [], drawing.frame)
    prepare(drawing, pages)
    page = next(page for page in pages if page.kind == "classes")
    identification, depth = page.products
    classes = classes_of(drawing, identification)
    assert classes[0][1:] == (0.0, "0: no feature found (band depth 0)")
    assert [code for code, (_, opacity, _) in classes.items() if opacity] == [36, 8]
    # The stretch is the depths' where the feature was found (rows 1 to 19 hold 0.01 to 0.19),
    # never down to the zeros that fill most of the licence.
    assert drawing.scales[depth.key].minimum > 0
    figure = product_sheet(drawing, page)
    words = " ".join(text.get_text() for text in figure.texts)
    assert "holds a value over" not in words
    assert "mineral_band_depth" not in words and "EMIT_group_1_band_depth" not in words
    assert "found over 37.5% of the licence" in " ".join(words.split())
    # Where the depth is zero the map is clear, in the classes and in the depth.
    for axes in figure.axes:
        for image in axes.get_images():
            if image.get_array().shape[:2] == (fixture.CELLS, fixture.CELLS):
                pixels = np.asarray(image.get_array())
                assert not pixels[3:17, 3:10, 3].any()
    # A group found nowhere in the licence says so and draws no map.
    nothing = _drawing(fixture.satellite_run(tmp_path / "none", featureless=fixture.CELLS))
    pages = plan(nothing.run, [], nothing.frame)
    prepare(nothing, pages)
    page = next(page for page in pages if page.kind == "classes")
    figure = product_sheet(nothing, page)
    assert not [image for axes in figure.axes for image in axes.get_images()]
    assert "no map is drawn" in " ".join(" ".join(t.get_text() for t in figure.texts).split())


def test_a_raster_in_latitude_and_longitude_is_drawn_in_the_package_crs(built):
    run, _, _, _ = built
    drawing = _drawing(run)
    product = next(p for p in drawing.run.products if p.name == "EMIT_AlOH_Sericite_2p20um")
    values, extent = drawing.read(product)
    assert fixture.WEST - 100 < extent[0] < fixture.WEST + 100
    assert np.isfinite(values).any()
    assert drawing.share_with_value(product) == pytest.approx(1.0, abs=0.05)


def test_the_words_are_the_librarys_and_the_runs(built):
    """A product the library reads quotes its indicator, its feature and the library's rules;
    one it does not read says so; the run's limitations close every product's notes."""

    from mining_pipeline.products.satellite_readings import reading

    run, _, _, _ = built
    drawing = _drawing(run)
    library = drawing.library
    products = {p.name: p for p in drawing.run.products}
    ferric = " ".join(reading(products["FerricIndex_B11B08"], library))
    basis = library.groups["ferric_oxide"].indicators[3].basis
    assert basis.rstrip(".") in ferric and library.dry_vegetation.unscreened in ferric
    assert "B11 1.560-1.650 um, 20 m" in ferric and "Made as B11/B08" in ferric
    iron = " ".join(reading(products["IronOxideIndex_B04B02"], library))
    assert library.dry_vegetation.unscreened not in iron
    aloh = " ".join(reading(products["EMIT_AlOH_Sericite_2p20um"], library))
    assert "Dry vegetation:" in aloh and "unscreened" in aloh
    assert "Recorded by the run: Continuum band depth is an absorption proxy." in aloh
    classes = " ".join(reading(products["EMIT_group_1_mineral_id"], library))
    assert "declares no indicator read from EMIT_group_1_mineral_id" in classes
    emissivity = " ".join(reading(products["emissivity_10"], library))
    assert "e11^2/(e10 e12)" in emissivity
    # The cellulose depth is no mineral indicator, but the mapping reads it as its screen.
    cellulose = replace(products["EMIT_AlOH_Sericite_2p20um"], name=library.dry_vegetation.product)
    words = " ".join(reading(cellulose, library))
    assert "reads it as its dry-vegetation screen" in words and "declares no indicator" not in words
    assert library.dry_vegetation.basis in words


def test_a_sheet_holds_only_as_many_panels_as_give_every_cell_a_pixel():
    """Over Nudengiin Khar's licence, three to six panels a sheet drew 17 to 34 m a pixel
    against 20 m cells; a sheet now holds the most panels that still give each cell of its
    finest product a pixel, one where none can."""

    from types import SimpleNamespace

    from mining_pipeline.products import map_sheets
    from mining_pipeline.products.satellite_sheets import MOST_PANELS, _aspect, _most, _rects

    frame = (500_000.0, 520_000.0, 5_000_000.0, 5_015_000.0)
    for cell, below in ((20.0, 0.0), (30.0, 0.42), (90.0, 0.0), (10.0, 0.0)):
        products = [SimpleNamespace(native_m=cell)] * MOST_PANELS
        count = _most(frame, products, below=below)
        rect = _rects(count, _aspect(frame), below=below)[0]
        if count > 1:
            assert map_sheets.cell_pixels(rect, frame, cell) >= 1.0
        if count < MOST_PANELS:
            wider = _rects(count + 1, _aspect(frame), below=below)[0]
            assert map_sheets.cell_pixels(wider, frame, cell) < 1.0
    # 20 m cells over a 20 km frame take a sheet each; 90 m ASTER cells share one.
    assert _most(frame, [SimpleNamespace(native_m=20.0)]) == 1
    assert _most(frame, [SimpleNamespace(native_m=90.0)]) == MOST_PANELS


def test_a_run_without_a_product_draws_no_sheet_for_it(tmp_path):
    from mining_pipeline.products.satellite_run import read_run
    from mining_pipeline.products.satellite_sheets import plan

    folder = fixture.satellite_run(tmp_path / "work", omit=("S2", "EMIT_L2B"))
    run, frame = read_run(folder), _drawing(folder).frame
    kinds = {page.kind for page in plan(run, [("West", fixture.AREA)], frame)}
    # No Sentinel-2 natural colour: no natural-colour or detail-area sheet; no L2B: no classes.
    assert kinds == {"coverage", "scalar", "bands"}
    names = [page.name for page in plan(run, [], frame)]
    assert names == ["Coverage", "EMIT_AlOH_Sericite_2p20um", f"Emissivity_{fixture.AST05}"]


def test_the_index_and_project_carry_every_drawn_raster(built):
    _, _, package, _ = built
    index = json.loads((package / f"{STEM}_Index.json").read_text(encoding="utf-8"))
    assert index["package"] == "satellite"
    layers = index["qgis_project"]["layers"]
    groups = list(dict.fromkeys(layer["group"] for layer in layers))
    assert groups[:2] == ["Outlines", "Coverage"] and groups[-1] == "Background"
    assert "Uncertainty, fit and quality" not in groups  # the fixture holds no such layer
    roles = {item["file"]: item["role"] for item in index["outputs"]}
    natural = f"rasters/{fixture.CLEAR}/natural_colour.tif"
    assert roles[natural] == "raster" and roles["tables/products.csv"] == "table"
    for layer in layers:
        if layer["kind"] == "raster":
            assert (package / layer["source"]).is_file(), layer["source"]
    # A grid stored in latitude and longitude keeps its own CRS in the project; one in the
    # package's CRS needs none.
    crs = {layer["title"].rsplit(": ", 1)[-1]: layer["crs_wkt"] for layer in layers}
    assert "WGS 84" in crs["EMIT_AlOH_Sericite_2p20um"] and crs["FerricIndex_B11B08"] is None
    products = pd.read_csv(package / "tables" / "products.csv")
    ferric = products[products["product"] == "FerricIndex_B11B08"].iloc[0]
    assert ferric["library_group"] == "ferric_oxide" and ferric["sheet"] == "FerricIndex_B11B08"
    with zipfile.ZipFile(package / f"{STEM}.qgz") as archive:
        assert any(name.endswith(".qgs") for name in archive.namelist())


def test_the_licence_project_files_the_package_under_remote_sensing(built, tmp_path):
    from mining_pipeline.products import licence_project

    _, _, package, _ = built
    read = licence_project.read_package(package)
    assert read.kind == "satellite" and read.category == "Remote sensing"
    facts = licence_project.write_licence_project(
        tmp_path / "licence",
        licence_project.LicenceProjectSpec(project="Lic", epsg=fixture.EPSG, boundary="l.gpkg"),
        [read], run_ids=["satellite-package-r1"],
        boundary=gpd.GeoDataFrame(geometry=[fixture.LICENCE], crs=fixture.EPSG),  # ty: ignore[no-matching-overload]
        areas=[], terrain=None, provenance=([], []),
    )  # fmt: skip
    assert facts["packages"][0]["category"] == "Remote sensing"
    index = json.loads(
        (tmp_path / "licence" / "project" / "Lic_Licence_Index.json").read_text(encoding="utf-8")
    )
    drawn = [layer for layer in index["qgis_project"]["layers"] if "Coverage" in layer["group"]]
    assert drawn and all(layer["group"][0] == "Remote sensing" for layer in drawn)
    emit = next(
        layer for layer in index["qgis_project"]["layers"]
        if layer["title"].endswith("EMIT_AlOH_Sericite_2p20um")
    )  # fmt: skip
    assert "WGS 84" in emit["crs_wkt"]
    # The package's own background is not drawn again; Base draws one for every package.
    assert not any("Background" in layer["group"] for layer in index["qgis_project"]["layers"])


def test_the_operation_accepts_exactly_the_package_settings(built):
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.workflows.satellite_package import source_paths
    from mining_pipeline.products.satellite_package import PackageSpec

    _, spec, _, _ = built
    operation = operation_spec("remote-sensing.package")
    assert operation.native_keys == set(PackageSpec.model_fields)
    assert operation.run_folder_inputs == ("satellite_run",) and operation.phase_id == "02"
    document = json.loads(spec.read_text(encoding="utf-8"))
    bound = {path.name for path in source_paths(document, spec.parent)}
    assert bound == {"licence.gpkg", "areas.gpkg", "dem.tif", "mineral_systems.json"}


def test_every_map_takes_its_whole_panel(tmp_path, monkeypatch):
    from mining_pipeline.engine.workflows.satellite_package import execute
    from tests.helpers.sheets import a4_landscape, record

    panels = record(monkeypatch)
    run = fixture.satellite_run(tmp_path / "work")
    execute(fixture.inputs(tmp_path / "inputs"), run, tmp_path / "out")
    maps = [panel for panel in panels if panel.equal]
    assert maps and not [(panel.sheet, panel.title) for panel in maps if panel.shrunk]
    (pdf,) = (tmp_path / "out" / "package").glob("*.pdf")
    assert a4_landscape(pdf)


def test_a_lone_panel_takes_the_whole_map_region_whatever_the_licence_shape():
    from mining_pipeline.products import satellite_sheets

    wide, tall = satellite_sheets._rects(1, 4.0), satellite_sheets._rects(1, 0.5)
    # The panel is the region less the graticule's margins and title, for every frame shape;
    # the frame is widened to it (sheet_package.to_panel), so no part of the sheet is left empty.
    assert wide == tall
    (left, _, width, height), (x0, _, w, h) = wide[0], satellite_sheets.REGION
    assert left + width == pytest.approx(x0 + w) and width > 0.9 * w and height > 0.8 * h
