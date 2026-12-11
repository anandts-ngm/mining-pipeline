"""The outputs every package writes beside its sheets: layers, tables, a QGIS project, sources,
an index, and the Methods and Sources sheets."""

from __future__ import annotations

import csv
import json
import zipfile

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.geometry import Point, box

from mining_pipeline.core.datasets.package_lineage import RunRecord, SourceFile
from mining_pipeline.products import color_ramps, map_sheets, package_outputs, sheet_tables


def test_a_graduated_style_colours_each_class_as_the_sheet_colours_it():
    import re

    values = np.array([0.5, 3.0, 40.0, 900.0])
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("concentration_ppm", unit="ppm"), values
    )
    qml = package_outputs.scale_qml("Cu_ppm", scale, values)
    ranges = [
        (float(lo), float(hi)) for lo, hi in re.findall(r'lower="([^"]+)"[^>]*upper="([^"]+)"', qml)
    ]
    colours = re.findall(r'name="color" type="QString" value="(\d+),(\d+),(\d+),255"', qml)
    if not colours:
        colours = re.findall(r'k="color" v="(\d+),(\d+),(\d+),255"', qml)
    assert len(ranges) == 12 and len(colours) == 12
    # The outer classes reach the data's own extremes.
    assert ranges[0][0] <= values.min() and ranges[-1][1] >= values.max()
    # A class takes the colour the sheet gives its (geometric, on a log scale) midpoint.
    low, high = float(scale.minimum), float(scale.maximum)
    edges = (
        np.geomspace(low, high, 13) if scale.normalization == "log" else np.linspace(low, high, 13)
    )
    middle = (
        np.sqrt(edges[5] * edges[6]) if scale.normalization == "log" else (edges[5] + edges[6]) / 2
    )
    expected = color_ramps.colourize(np.array([middle]), scale)[0][:3]
    assert tuple(int(v) for v in colours[5]) == tuple(int(v) for v in expected)


def test_a_package_writes_its_layers_tables_project_sources_and_index(tmp_path):
    points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"sample_id": ["S1", "S2"], "Cu_ppm": [10.0, 100.0]},
        geometry=[Point(500000, 5400000), Point(500100, 5400100)],
        crs="EPSG:32649",
    )
    outline = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["A"]}, geometry=[box(499900, 5399900, 500200, 5400200)], crs="EPSG:32649"
    )
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("concentration_ppm", unit="ppm"), points.Cu_ppm
    )
    style = package_outputs.scale_qml("Cu_ppm", scale, points.Cu_ppm)
    files = [
        SourceFile(
            "C:/INPUTS/lic/geochem/UB1.csv", "a" * 64, 12, "native_source", "assays-r1",
            archive_path="lic/geochem/UB1.csv", drive_file_id="1FileId000000",
            drive_path="3. Geochemistry/UB1.csv",
        )
    ]  # fmt: skip
    folder = tmp_path / "package"
    written = package_outputs.write_outputs(
        folder, "Test_Package", title="Test", epsg=32649,
        layers=[
            package_outputs.Layer("samples", points, "Samples", "Population", style=style),
            package_outputs.Layer("areas", outline, "Areas", "Outlines"),
            package_outputs.Layer("empty", points.iloc[:0], "Empty", "Outlines"),
        ],
        views=[package_outputs.View("samples", "Cu (ppm)", "Population", style, visible=True)],
        tables=[package_outputs.Table("fences", pd.DataFrame({"element": ["Cu"], "ppm": [50.0]}))],
        files=files,
    )  # fmt: skip
    assert set(written) == {"geopackage", "sources", "project"}
    layers = {name for name, _ in __import__("pyogrio").list_layers(written["geopackage"])}
    # An empty layer is not written; each written table carries its style for QGIS.
    assert {"samples", "areas"} <= layers and "empty" not in layers
    assert "layer_styles" in layers
    assert pd.read_csv(folder / "tables" / "fences.csv").ppm.tolist() == [50.0]
    rows = list(csv.DictReader((folder / "Test_Package_Sources.csv").open(encoding="utf-8")))
    assert rows[0]["archive_path"] == "lic/geochem/UB1.csv" and rows[0]["input"] == "data"
    assert rows[0]["drive_link"] == "https://drive.google.com/file/d/1FileId000000/view"
    with zipfile.ZipFile(written["project"]) as archive:
        project = archive.read(next(n for n in archive.namelist() if n.endswith(".qgs"))).decode()
    # The view replaces its table's own entry; the other table keeps one; paths are relative.
    assert "Cu (ppm)" in project and "Areas" in project and ">Samples<" not in project
    assert "Test_Package.gpkg|layername=samples" in project
    index = package_outputs.write_index(folder, "Test_Package", project="Test", package="test")
    roles = {o["file"]: o["role"] for o in json.loads(index.read_text(encoding="utf-8"))["outputs"]}
    assert roles == {
        "Test_Package.gpkg": "layers",
        "Test_Package.qgz": "project",
        "Test_Package_Sources.csv": "sources",
        "tables/fences.csv": "table",
    }


def test_the_methods_and_sources_sheets_name_every_run_and_where_its_data_came_from():
    runs = [
        RunRecord(
            "assays-r1", "assays.process", "2026-11-03T01:00:00", "0.8.1", "f", "As reported."
        ),
        RunRecord("package-r1", "geochemistry.package", "2026-11-04T01:00:00", "0.8.1", "f"),
    ]
    files = [
        SourceFile(
            f"C:/INPUTS/lic/1. Acquisition/3. Geochemistry/3.1 Assays/batch{i}/UB{i}.csv", f"{i:064x}", 250_000,
            "native_source", "assays-r1",
            archive_path=f"lic/1. Acquisition/3. Geochemistry/3.1 Assays/batch{i}/UB{i}.csv",
            drive_path=f"3. Geochemistry/batch{i}/UB{i}.csv", drive_file_id=f"1Id{i:010d}",
        )
        for i in range(33)
    ]  # fmt: skip
    files += [
        SourceFile(
            "C:/INPUTS/lic/1. Acquisition/1. Framework/1.3 Boundary/licence.gpkg", "e" * 64, 1_000_000,
            "native_source", "assays-r1", archive_path="lic/1. Acquisition/1. Framework/1.3 Boundary/licence.gpkg",
        ),
        SourceFile("C:/elsewhere/spec.json", "f" * 64, 10, "native_spec", "assays-r1"),
    ]  # fmt: skip
    sheets = package_outputs.provenance_sheets(
        "Test", statements=["Drawn as the runs wrote it."], runs=runs, files=files, epsg=32649,
        terrain=None, sources_name="Test_Sources.csv",
    )  # fmt: skip
    # However many files the runs read, the Sources sheet lists the runs, one a row.
    assert [sheet.name for sheet in sheets] == ["Methods", "Sources"]
    methods, sources = (
        " ".join(" ".join(text.get_text().split()) for text in sheet.draw().texts)
        for sheet in sheets
    )
    assert "As reported." in methods and "EPSG:32649" in methods
    archive = 34
    assert f"assays-r1 assays.process 2026-11-03 {archive}" in sources
    assert f"{(archive - 1) * 0.25 + 1:.1f} 1 3. Geochemistry; 1. Framework" in sources
    assert "package-r1 geochemistry.package 2026-11-04 - - - -" in sources
    assert "Test_Sources.csv" in sources and "UB0.csv" not in sources


def test_a_long_lineage_continues_on_further_sheets_and_never_runs_into_the_notes():
    runs = [
        RunRecord(f"run-{i:02d}", "assays.process", "2026-11-03T01:00:00", "0.8.1", "f", "")
        for i in range(70)
    ]
    files = [
        SourceFile(
            f"C:/INPUTS/lic/data/folder{i:02d}/a.csv", f"{i:064x}", 10, "native_source",
            f"run-{i:02d}", archive_path=f"lic/data/folder{i:02d}/a.csv",
        )
        for i in range(len(runs))
    ]  # fmt: skip
    sheets = package_outputs.provenance_sheets(
        "Test", statements=["Drawn."], runs=runs, files=files, epsg=32649, terrain=None,
        sources_name="Test_Sources.csv",
    )  # fmt: skip
    tokens = [run.run_id for run in runs]
    seen = []
    lowest = package_outputs._source_floor("Test_Sources.csv") - sheet_tables.table_line(
        package_outputs.SOURCE_SIZE
    )
    sources = [sheet for sheet in sheets if sheet.name.startswith("Sources")]
    for sheet in sources:
        for text in sheet.draw().texts:
            found = [token for token in tokens if token in text.get_text()]
            if found:
                seen += found
                assert text.get_position()[1] >= lowest, (sheet.name, text.get_text())
    # Every run is set once, and more runs than a sheet holds continue on a second sheet.
    assert sorted(seen) == sorted(tokens)
    assert [sheet.name for sheet in sources] == ["Sources", "Sources_2"]


def test_a_sources_sheet_is_filled_before_the_table_goes_on_to_another():
    """Altan Jim's drill design package set one run alone on a second Sources sheet while the
    first had room for more (documents re-audit of 5 December 2026): the rows are measured as
    set, so a sheet the table runs on from is full, its notes ending within a row of the
    sheet's bottom margin."""

    runs = [
        RunRecord(f"nkh-run-{i:02d}-20261204-r1", "ip.process", "2026-12-04T01:00", "1", "f")
        for i in range(60)
    ]
    files = [
        SourceFile(
            f"C:/INPUTS/lic/A/5. Geophysics/b{i}.csv", f"{i:064x}", 10, "native_source",
            run.run_id, archive_path=f"lic/A/5. Geophysics/b{i}.csv",
        )
        for i, run in enumerate(runs)
    ]  # fmt: skip
    sheets = package_outputs.provenance_sheets(
        "Test", statements=["Drawn."], runs=runs, files=files, epsg=32649, terrain=None,
        sources_name="Test_Sources.csv",
    )  # fmt: skip
    first = next(sheet for sheet in sheets if sheet.name == "Sources").draw()
    assert any(sheet.name == "Sources_2" for sheet in sheets)
    renderer = first.canvas.get_renderer()
    notes = [text for text in first.texts if "Test_Sources.csv" in text.get_text()]
    lowest = min(
        text.get_window_extent(renderer).transformed(first.transFigure.inverted()).y0
        for text in notes
    )
    row = sheet_tables.table_line(package_outputs.SOURCE_SIZE) * 1.3
    assert lowest - package_outputs.SOURCE_BOTTOM < row + 0.005


def test_the_sources_sheet_wraps_the_archive_folders_whole_and_separates_thousands():
    sections = (
        "0. Data Governance & Control",
        "1. Geospatial Framework & Historical Data",
        "2. Remote Sensing & Satellite Imagery Archive",
    )
    runs = [
        RunRecord(
            f"nergui-mineral-systems-r{i}", "interpretation.mineral-systems", "2026-12-04T01:00",
            "1", "f",
        )
        for i in range(30)
    ]  # fmt: skip
    files = [
        SourceFile(
            f"C:/INPUTS/lic/A/{section}/b{i}.gpkg", f"{i:064x}", 7_000_000_000, "native_source",
            run.run_id, archive_path=f"lic/A/{section}/b{i}.gpkg",
        )
        for run in runs
        for i, section in enumerate(sections)
    ]  # fmt: skip
    sheets = package_outputs.provenance_sheets(
        "Test", statements=["Drawn."], runs=runs, files=files, epsg=32649, terrain=None,
        sources_name="Test_Sources.csv",
    )  # fmt: skip
    pages = [sheet.draw() for sheet in sheets if sheet.name.startswith("Sources")]
    texts = [text.get_text() for figure in pages for text in figure.texts]
    # Every folder is named whole, however long, on as many lines as its column needs; no cell
    # is cut, and the size, over a thousand megabytes, is set with its thousands separated.
    assert not [text for text in texts if "..." in text]
    folders = [" ".join(text.split()) for text in texts if "Governance" in text]
    assert len(folders) == len(runs)
    assert set(folders) == {"; ".join(sections)}
    assert "21,000.0" in texts
    # The taller rows take more of a sheet: the lineage continues on further sheets, and no row runs
    # below the sheet's floor into its notes.
    assert len(pages) > 1
    lowest = package_outputs._source_floor("Test_Sources.csv") - sheet_tables.table_line(
        package_outputs.SOURCE_SIZE
    )
    for figure in pages:
        renderer = figure.canvas.get_renderer()
        for text in figure.texts:
            if "Governance" in text.get_text():
                box = text.get_window_extent(renderer).transformed(figure.transFigure.inverted())
                assert box.y0 >= lowest and box.x1 <= 0.96


def test_the_sources_sheet_prints_a_long_run_id_whole():
    long = "nu-deposit-hypotheses-rev-20261127-surface-20261203-r1"
    runs = [RunRecord(long, "interpretation.deposit-hypotheses", "2026-12-03T01:00", "1", "f")]
    files = [
        SourceFile(
            "C:/INPUTS/lic/1. Framework/b.gpkg", "e" * 64, 10, "native_source", long,
            archive_path="lic/1. Framework/b.gpkg",
        )
    ]  # fmt: skip
    sheets = package_outputs.provenance_sheets(
        "Test", statements=["Drawn."], runs=runs, files=files, epsg=32649, terrain=None,
        sources_name="Test_Sources.csv",
    )  # fmt: skip
    sources = next(sheet for sheet in sheets if sheet.name == "Sources")
    assert long in [text.get_text() for text in sources.draw().texts]


def test_a_long_lineage_continues_the_methods_on_further_sheets_and_cuts_no_run():
    qualification = "A run of the lineage, with the method statement its facts record. " * 3
    runs = [
        RunRecord(f"run-{i:02d}", "ip.process", "2026-11-20T01:00:00", "0.9", "f", qualification)
        for i in range(40)
    ]
    sheets = package_outputs.provenance_sheets(
        "Test", statements=["Drawn."], runs=runs, files=[], epsg=32649, terrain=None,
        sources_name="Test_Sources.csv",
    )  # fmt: skip
    methods = [sheet for sheet in sheets if sheet.name.startswith("Methods")]
    assert [sheet.name for sheet in methods[:2]] == ["Methods", "Methods_2"]
    texts = [text.get_text() for sheet in methods for text in sheet.draw().texts]
    assert "..." not in texts
    named = [f"run-{i:02d}" for i in range(40) if any(f"run run-{i:02d}," in t for t in texts)]
    assert len(named) == 40
    # A short lineage keeps its one sheet.
    short = package_outputs.provenance_sheets(
        "Test", statements=["Drawn."], runs=runs[:2], files=[], epsg=32649, terrain=None,
        sources_name="Test_Sources.csv",
    )  # fmt: skip
    assert [sheet.name for sheet in short if sheet.name.startswith("Methods")] == ["Methods"]


def test_a_last_methods_sheet_that_fits_on_the_one_before_is_set_there():
    """A lineage's notes run on over sheets at full size, but a last sheet whose notes also fit
    on the sheet before at the smallest size is set there, so no sheet holds a note alone that
    the sheet before could hold; every note is kept, in order, and every sheet holds its notes
    at the smallest size or larger."""

    from mining_pipeline.products.package_outputs import (
        METHODS_FLOOR,
        METHODS_SMALLEST,
        METHODS_TOP,
        _methods_height,
        _methods_pages,
    )

    room = METHODS_TOP - METHODS_FLOOR
    notes = [f"Run run-{k:02d}: " + "a method statement of the lineage. " * 6 for k in range(80)]
    folded = 0
    for count in range(1, len(notes) + 1):
        pages = _methods_pages(notes[:count])
        assert [note for page in pages for note in page] == notes[:count]
        assert all(_methods_height(page, METHODS_SMALLEST) <= room for page in pages)
        if len(pages) > 1 and len(pages[-1]) == 1:
            assert _methods_height([*pages[-2], *pages[-1]], METHODS_SMALLEST) > room
        folded += any(_methods_height(page, 1.0) > room for page in pages[1:])
    assert folded


def test_a_project_opens_on_features_along_one_straight_line():
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"hole_id": ["H1", "H2"]},
        geometry=[Point(500000, 5400000), Point(500000, 5400300)],
        crs="EPSG:32649",
    )
    written = package_outputs.write_outputs(
        __import__("pathlib").Path(__import__("tempfile").mkdtemp()) / "package", "Line",
        title="Line", epsg=32649,
        layers=[package_outputs.Layer("collars", collars, "Collars", "Holes")],
    )  # fmt: skip
    assert written["project"].is_file()


def test_a_graduated_style_for_intervals_draws_lines_of_the_same_classes():
    import re

    values = np.array([0.5, 3.0, 40.0, 900.0])
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("concentration_ppm", unit="ppm"), values
    )
    points = package_outputs.scale_qml("Cu_ppm", scale, values)
    lines = package_outputs.scale_qml("Cu_ppm", scale, values, size_mm=2.0, geometry="line")
    assert 'type="line"' in lines and 'type="marker"' not in lines
    edges = re.compile(r'lower="([^"]+)"[^>]*upper="([^"]+)"')
    assert edges.findall(lines) == edges.findall(points)
    # The labels carry as many decimals as the scale's top needs, unless the caller says.
    assert 'label="0 - 1"' in points
    stated = package_outputs.scale_qml("Cu_ppm", scale, values, label_precision=1)
    assert 'label="0.5 - 1.2"' in stated
    assert edges.findall(stated) == edges.findall(points)


def test_a_project_lists_rasters_in_their_groups_in_the_order_given(tmp_path):
    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.products.qgis_project import RasterStyle

    folder = tmp_path / "package"
    (folder / "rasters").mkdir(parents=True)
    with rasterio.open(
        folder / "rasters" / "grid.tif", "w", driver="GTiff", width=4, height=4, count=1,
        dtype="float32", crs="EPSG:32649", transform=from_origin(500000, 5400400, 100, 100),
    ) as target:  # fmt: skip
        target.write(np.ones((1, 4, 4), "float32"))
    outline = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["A"]}, geometry=[box(500000, 5400000, 500400, 5400400)], crs="EPSG:32649"
    )
    style = RasterStyle(kind="paletted", categories=((1, "one", "#ff0000"),), opacity=0.5)
    written = package_outputs.write_outputs(
        folder, "Grid", title="Grid", epsg=32649,
        layers=[package_outputs.Layer("areas", outline, "Areas", "Outlines", label="name")],
        rasters=[package_outputs.Raster("rasters/grid.tif", "The grid", "Grids", style)],
        groups=["Grids", "Outlines"],
    )  # fmt: skip
    with zipfile.ZipFile(written["project"]) as archive:
        project = archive.read(next(n for n in archive.namelist() if n.endswith(".qgs"))).decode()
    assert "rasters/grid.tif" in project and "The grid" in project
    # The groups stand in the order given, whatever order their layers came in.
    assert project.index('name="Grids"') < project.index('name="Outlines"')
    # Rasters alone still open the project on their own extent.
    alone = package_outputs.write_outputs(
        folder, "Only", title="Only", epsg=32649, layers=[],
        rasters=[package_outputs.Raster("rasters/grid.tif", "The grid", "Grids", style)],
    )  # fmt: skip
    assert alone["project"].is_file()


def test_sources_never_name_a_persons_folder(tmp_path, monkeypatch):
    from pathlib import Path

    checkout = tmp_path / "home" / "someone" / "elsewhere" / "repo-copy"
    (checkout / "src" / "mining_pipeline").mkdir(parents=True)
    (checkout / "pyproject.toml").write_text("", encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home" / "someone"))
    assert (
        package_outputs._shown(str(checkout / "config" / "a.json"))
        == "mining-pipeline/config/a.json"
    )
    cache = tmp_path / "home" / "someone" / "AppData" / "tool" / "x.exe"
    assert package_outputs._shown(str(cache)) == "x.exe"


def test_a_table_cell_never_runs_into_the_next_column():
    figure = map_sheets.new_sheet()
    wide = "W" * 200
    sheet_tables.table(figure, [("Folder", "Files"), (wide, "3")], x=0.05, y=0.9,
                       widths=(0.2, 0.05), size=6.0)  # fmt: skip
    renderer = figure.canvas.get_renderer()
    cell = next(text for text in figure.texts if text.get_text().startswith("WWW"))
    assert cell.get_window_extent(renderer).width <= 0.2 * figure.bbox.width
    # A word too wide for its column is broken across lines, never cut.
    assert cell.get_text().replace("\n", "") == wide


def test_the_index_records_each_project_layer_as_the_project_draws_it(tmp_path):
    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.products.qgis_project import RasterStyle, pseudocolor_style

    folder = tmp_path / "package"
    (folder / "rasters").mkdir(parents=True)
    with rasterio.open(
        folder / "rasters" / "rho.tif", "w", driver="GTiff", width=4, height=4, count=1,
        dtype="float32", crs="EPSG:32649", transform=from_origin(500000, 5400400, 100, 100),
    ) as target:  # fmt: skip
        target.write(np.full((1, 4, 4), 50.0, "float32"))
    points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"sample_id": ["S1", "S2"], "Cu_ppm": [10.0, 100.0]},
        geometry=[Point(500100, 5400100), Point(500200, 5400200)],
        crs="EPSG:32649",
    )
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("concentration_ppm", unit="ppm"), points.Cu_ppm
    )
    qml = package_outputs.scale_qml("Cu_ppm", scale, points.Cu_ppm)
    tip = "<b>[% sample_id %]</b>"
    resistivity = pseudocolor_style(1.0, 1000.0, quantity="resistivity", unit="ohm m")
    classes = RasterStyle(kind="paletted", categories=((1, "one", "#ff0000"),), opacity=0.5)
    package_outputs.write_outputs(
        folder, "Rec", title="Rec: test", epsg=32649,
        layers=[
            package_outputs.Layer("samples", points, "Samples", "Soil", qml, label="sample_id",
                                  tip=tip),
            package_outputs.Layer("tips", points, "Tipped", "Soil", qml, label="sample_id",
                                  tip=tip),
        ],
        views=[package_outputs.View("samples", "Cu (ppm)", "Soil", qml, visible=True,
                                    label="sample_id", label_scale=5000)],
        rasters=[package_outputs.Raster("rasters/rho.tif", "Resistivity", "Grids", resistivity),
                 package_outputs.Raster("rasters/rho.tif", "Classes", "Grids", classes)],
    )  # fmt: skip
    (folder / "Rec_Facts.json").write_text("{}", encoding="utf-8")
    index = package_outputs.write_index(folder, "Rec", project="P", package="test")
    document = json.loads(index.read_text(encoding="utf-8"))
    project = document["qgis_project"]
    assert (project["file"], project["title"], project["epsg"]) == ("Rec.qgz", "Rec: test", 32649)
    records = {record["title"]: record for record in project["layers"]}
    assert list(records) == ["Cu (ppm)", "Tipped", "Resistivity", "Classes"]
    view = records["Cu (ppm)"]
    assert view["source"] == "Rec.gpkg|layername=samples" and view["qml"] == qml
    assert (view["kind"], view["geometry"], view["visible"]) == ("vector", "Point", True)
    assert (records["Tipped"]["label"], records["Tipped"]["tip"]) == ("sample_id", tip)
    grid = records["Resistivity"]
    assert (grid["kind"], grid["provider"], grid["source"]) == ("raster", "gdal", "rasters/rho.tif")
    # A raster style reads back exactly, its colour scale (logarithmic here) with it.
    assert package_outputs.raster_style(grid["raster_style"]) == resistivity
    assert package_outputs.raster_style(records["Classes"]["raster_style"]) == classes
    # Every output is still listed; the index does not list itself.
    assert "Rec_Index.json" not in {item["file"] for item in document["outputs"]}
    assert {"Rec.qgz", "Rec.gpkg", "rasters/rho.tif"} <= {i["file"] for i in document["outputs"]}
    # A layer drawn in another project keeps its style, label and tip, from its new place.
    layer = package_outputs.project_layer(
        records["Tipped"], folder="data/Rec", group=("Geochemistry", "Rec"), visible=False
    )
    assert layer.source == "data/Rec/Rec.gpkg|layername=tips"
    assert (layer.renderer_qml, layer.label_field, layer.map_tip) == (qml, "sample_id", tip)
    assert (layer.group, layer.visible, layer.read_only) == (("Geochemistry", "Rec"), False, True)
    # A view's labels, drawn only closer than their scale, travel the same way; a layer whose
    # labels show at every scale, or an index written before label scales, records none.
    assert (view["label"], view["label_scale"], records["Tipped"]["label_scale"]) == (
        "sample_id",
        5000,
        None,
    )
    drawn = package_outputs.project_layer(view, folder="data/Rec", group=("G",), visible=True)
    assert (drawn.label_field, drawn.label_hide_when_further_than) == ("sample_id", 5000)
    legacy = {key: value for key, value in view.items() if key != "label_scale"}
    assert (
        package_outputs.project_layer(
            legacy, folder="data/Rec", group=("G",), visible=True
        ).label_hide_when_further_than
        is None
    )


def test_a_package_without_a_project_records_none_and_drops_earlier_layers(tmp_path):
    folder = tmp_path / "package"
    folder.mkdir()
    (folder / "Old_Index.json").write_text(
        json.dumps({"qgis_project": {"layers": [{"title": "stale"}]}}), encoding="utf-8"
    )
    package_outputs.write_outputs(folder, "Old", title="Old", epsg=32649, layers=[])
    index = package_outputs.write_index(folder, "Old", project="P", package="test")
    assert json.loads(index.read_text(encoding="utf-8"))["qgis_project"] is None
