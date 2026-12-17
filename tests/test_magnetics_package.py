"""The magnetics package draws a finished magnetics run's own grids and layers; it computes nothing."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pyogrio
import pytest
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point, box

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.products import map_sheets, package_frame
from mining_pipeline.products.magnetics_package import PackageSpec, read_run, write_package
from tests.helpers.rasters import write_raster

EPSG = 32649
X0, Y1, CELL, ROWS, COLUMNS = 600000.0, 5400000.0, 10.0, 60, 80
PREFIX = "SYN"
#: Merged cells the run marked as interpolated carry this value; drawn, they would set the stretch.
INFERRED = 1.0e6


def _grid(folder: Path, name: str, values, **tags):
    return write_raster(
        folder / name,
        values.astype("float32"),
        crs=EPSG,
        transform=from_origin(X0, Y1, CELL, CELL),
        nodata=-9999.0,
        tags=tags,
    )


def _run(folder: Path) -> Path:
    """A sealed-looking magnetics run: a merged field with an interpolated patch, an airborne block
    MAG-B01 over the east and a walking block GROUND-B01 over the west, picks and Euler solutions.
    """

    folder.mkdir(parents=True)
    rows, columns = np.mgrid[0:ROWS, 0:COLUMNS]
    field = 50.0 * np.sin(columns / 7.0) + 30.0 * np.cos(rows / 5.0) - 80.0
    tilt = np.degrees(np.arctan(np.sin(columns / 6.0) * 3.0))
    draped = {"prediction_surface": "terrain-draped"}
    merged = field.copy()
    merged[:10, :10] = INFERRED
    stem = f"{PREFIX}_Phase11_"
    _grid(
        folder,
        f"{stem}Magnetic_Merged_residual_tmi_v01.tif",
        merged,
        merged_prediction_surface="terrain-draped",
        merged_prediction_clearance_m="26.1",
        merged_inferred_beyond_m="395",
        merged_inferred_marked_area_ha="1.0",
        merged_area_ha="48.0",
    )
    _grid(folder, f"{stem}Magnetic_Merged_tilt_derivative_v01.tif", tilt)
    clearance = json.dumps({"MAG-B01": 30.0})
    _grid(
        folder,
        f"{stem}Magnetic_residual_tmi_v01.tif",
        field,
        **draped,
        prediction_clearance_m=clearance,
    )
    _grid(folder, f"{stem}Magnetic_tilt_derivative_v01.tif", tilt)
    walked = json.dumps({"GROUND-B01": 2.0})
    _grid(
        folder,
        f"{stem}Ground_Magnetic_residual_tmi_v01.tif",
        field + 5.0,
        **draped,
        prediction_clearance_m=walked,
    )
    _grid(folder, f"{stem}Ground_Magnetic_tilt_derivative_v01.tif", tilt)
    support = folder / "merged_support"
    mask = np.zeros((ROWS, COLUMNS), dtype="uint8")
    mask[:10, :10] = 1
    write_raster(
        support / f"{stem}Magnetic_Merged_Inferred_Mask_v01.tif",
        mask,
        crs=EPSG,
        transform=from_origin(X0, Y1, CELL, CELL),
        nodata=0,
    )
    counts = folder / f"{PREFIX}_Magnetic_Detailed_Maps"
    for scope in ("airborne", "ground"):
        write_raster(
            counts / f"{scope}_reading_count.tif",
            np.full((ROWS, COLUMNS), 3, dtype="uint32"),
            crs=EPSG,
            transform=from_origin(X0, Y1, CELL, CELL),
            nodata=0,
        )
    west, east, south = X0, X0 + COLUMNS * CELL, Y1 - ROWS * CELL
    airborne = box(X0 + 380, south, east, Y1)
    walking = box(west, south, X0 + 400, Y1)
    package = folder / f"{stem}Magnetic_Campaign_Data_v01.gpkg"

    def layer(name, frame):
        gpd.GeoDataFrame(frame["columns"], geometry=frame["geometry"], crs=EPSG).to_file(  # ty: ignore[no-matching-overload]
            package, layer=name
        )

    layer(
        "survey_coverage",
        {"columns": {"block_id": ["MAG-B01"], "line_count": [8], "line_spacing_m": [50.0]},
         "geometry": [airborne]},
    )  # fmt: skip
    layer(
        "ground_magnetic_coverage",
        {"columns": {"block_id": ["GROUND-B01"], "line_count": [8], "line_spacing_m": [50.0]},
         "geometry": [walking]},
    )  # fmt: skip
    layer(
        "flight_lines",
        {"columns": {"line_id": ["L1", "T1"], "block_id": ["MAG-B01"] * 2,
                     "line_role": ["production", "tie"]},
         "geometry": [LineString([(X0 + 400, Y1 - 100), (east, Y1 - 100)]),
                      LineString([(X0 + 600, south), (X0 + 600, Y1)])]},
    )  # fmt: skip
    layer(
        "ground_magnetic_lines",
        {"columns": {"line_id": ["G1"], "block_id": ["GROUND-B01"]},
         "geometry": [LineString([(west, Y1 - 200), (X0 + 400, Y1 - 200)])]},
    )  # fmt: skip
    layer(
        "magnetic_anomaly_picks",
        {"columns": {"anomaly_id": ["AN-001", "GN-001", "AN-002"], "rank": [1, 2, 3],
                     "strength": ["high", "high", "normal"],
                     "polarity": ["positive", "negative", "positive"],
                     "residual_tmi_nt": [120.0, -60.0, 40.0],
                     "analytic_signal_nt_m": [2.5, 1.1, 0.4],
                     "block_id": ["MAG-B01", "GROUND", "MAG-B01"]},
         "geometry": [Point(X0 + 650, Y1 - 300), Point(X0 + 150, Y1 - 300),
                      Point(X0 + 400, Y1 + 900)]},
    )  # fmt: skip
    euler = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "easting": [X0 + 620.0, X0 + 660.0, X0 + 700.0],
            "northing": [Y1 - 280.0, Y1 - 320.0, Y1 - 300.0],
            "depth_below_ground_m": [30.0, 60.0, 90.0],
            "structural_index": [1.0, 2.0, 3.0],
        },
        geometry=[Point(X0 + 620, Y1 - 280), Point(X0 + 660, Y1 - 320), Point(X0 + 700, Y1 - 300)],
        crs=EPSG,
    )
    euler.to_file(
        folder / f"{PREFIX}_Phase11_Magnetic_Euler_Solutions_v01.gpkg", layer="euler_solutions"
    )
    (folder / "Operation_Facts.json").write_text(json.dumps({"operation": "magnetics.process"}))
    manifest = {
        "run_id": "syn-mag-r1",
        "settings": {"ground_sensor_height_m": 2.0, "crossover_height_tolerance_m": 5.0,
                     "upward_continuations_m": [50.0]},
        "metrics": {
            "observations_10hz": 1000, "median_agl_m": 30.0, "ground_observations": 200,
            "base_corrected_observations": 900, "base_uncorrected_observations": 100,
            "base_coverage_fraction": 0.9, "base_source_count": 2,
            "crossover_count": 10, "crossover_qa_only_count": 2,
            "crossover_rmse_before_nt": 12.0, "crossover_rmse_after_nt": 3.0,
            "lolo_lines": 4, "lolo_rmse_nt": 9.0, "lolo_bias_nt": 0.5,
            "grid_spacing_m": 10.0, "rtp_inclination_deg": 69.0,
            "euler_solutions": 3, "euler_si1_solutions": 1, "euler_si1_median_depth_m": 30.0,
            "anomaly_picks": 3, "anomaly_picks_high": 2,
            "level_blocks": json.dumps([{"block_id": "MAG-B01", "crossovers": 10, "lines": 2,
                                         "tied_lines": 2, "rms_before_nt": 12.0,
                                         "rms_after_nt": 3.0}]),
        },
        "ground_campaign": {"metrics": {"base_coverage_fraction": 1.0}},
    }  # fmt: skip
    (folder / f"{PREFIX}_Phase11_Magnetic_Campaign_Manifest_v01.json").write_text(
        json.dumps(manifest)
    )
    return folder


def _terrain(tmp_path: Path) -> Path:
    rows, columns = np.mgrid[0:ROWS, 0:COLUMNS]
    return write_raster(
        tmp_path / "terrain.tif",
        (1500.0 + 2.0 * columns + 20.0 * np.sin(rows / 8.0)).astype("float32"),
        crs=EPSG,
        transform=from_origin(X0, Y1, CELL, CELL),
        nodata=np.nan,
    )


def _spec(**values) -> PackageSpec:
    return PackageSpec(project="Synthetic", epsg=EPSG, boundary="licence.gpkg", **values)


def _licence():
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(X0 - 50, Y1 - ROWS * CELL - 50, X0 + COLUMNS * CELL + 50, Y1 + 50)], crs=EPSG
    )


def _snapshot(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): sha256_file(path)
        for path in folder.rglob("*")
        if path.is_file()
    }


def test_the_package_draws_every_grid_of_the_run_and_the_best_covered_block_of_each_area(
    tmp_path, monkeypatch
):
    from PIL import Image
    from pypdf import PdfReader

    from tests.helpers.sheets import a4_landscape, record

    panels = record(monkeypatch)
    run = _run(tmp_path / "run")
    before = _snapshot(run)
    walked = box(X0 + 50, Y1 - 450, X0 + 300, Y1 - 150)
    flown = box(X0 + 500, Y1 - 450, X0 + 760, Y1 - 150)
    facts = write_package(
        run,
        tmp_path / "out",
        _spec(detail_quantities=("residual_tmi",)),
        boundary=_licence(),
        details=[("Walked", walked), ("Flown", flown)],
        terrain=_terrain(tmp_path),
    )

    sheets = [page["sheet"] for page in facts["pages"]]
    assert sheets == [
        "Summary",
        "Coverage",
        "Reading_density",
        "Licence_residual_tmi",
        "Licence_tilt_derivative",
        "Walked_residual_tmi",
        "Flown_residual_tmi",
        # Euler depths exist on the flown block only.
        "Flown_Euler",
        "Methods",
        "Sources",
        "Terms_Used",
    ]
    areas = {item["name"]: item for item in facts["detail_areas"]}
    assert (areas["Walked"]["block_id"], areas["Flown"]["block_id"]) == ("GROUND-B01", "MAG-B01")
    assert areas["Walked"]["area_covered"] == pytest.approx(1.0)
    pages = {page["sheet"]: page for page in facts["pages"]}
    assert (
        pages["Walked_residual_tmi"]["grid"] == "SYN_Phase11_Ground_Magnetic_residual_tmi_v01.tif"
    )
    assert pages["Flown_residual_tmi"]["grid"] == "SYN_Phase11_Magnetic_residual_tmi_v01.tif"
    licence = pages["Licence_residual_tmi"]["color_scale"]
    assert licence["palette_name"] == "geophysics rainbow" and licence["normalization"] == "linear"
    # The run's sheets leave its interpolated merged cells blank, and so does the package.
    assert licence["source_maximum"] < INFERRED
    assert pages["Licence_tilt_derivative"]["color_scale"]["minimum"] == -90.0

    folder = tmp_path / "out" / "package"
    assert len(PdfReader(folder / facts["pdf"]).pages) == len(facts["pages"]) == len(sheets)
    width, height = map_sheets.SHEET_SIZE_IN
    for page in facts["pages"]:
        with Image.open(folder / page["file"]) as image:
            assert image.size == (
                round(width * map_sheets.SHEET_DPI),
                round(height * map_sheets.SHEET_DPI),
            )
    written = json.loads(
        (folder / "Synthetic_Magnetics_Package_Facts.json").read_text(encoding="utf-8")
    )
    assert written["run_id"] == "syn-mag-r1" and written["pdf_pages"] == len(sheets)
    # The closing sheets record no grid of their own.
    assert {"Methods", "Sources"} <= {
        page["sheet"] for page in facts["pages"] if "grid" not in page
    }
    assert pages["Walked_residual_tmi"]["raster"] == "rasters/Walked_residual_tmi.tif"
    # The licence is wider than it is tall and the areas taller than wide: every map still takes
    # its whole panel, and a grid sheet's map is one size for the licence and every area.
    assert not [(p.sheet, p.title) for p in panels if p.equal and p.shrunk]
    assert a4_landscape(folder / facts["pdf"])
    grids = {p.drawn for p in panels if p.equal and p.sheet.endswith("_residual_tmi.png")}
    assert len({tuple(round(value, 2) for value in box) for box in grids}) == 1
    # Reading the run, its GeoPackages included, changes no byte of it and adds no file.
    assert _snapshot(run) == before


def test_the_package_writes_every_vector_and_grid_its_sheets_draw(tmp_path):
    import pandas as pd
    import rasterio

    from mining_pipeline.core.datasets.package_lineage import RunRecord, SourceFile
    from mining_pipeline.products.qgis_project import read_qgz_layers

    run = _run(tmp_path / "run")
    facts = write_package(
        run,
        tmp_path / "out",
        _spec(detail_quantities=("residual_tmi",)),
        boundary=_licence(),
        details=[
            ("Walked", box(X0 + 50, Y1 - 450, X0 + 300, Y1 - 150)),
            ("Flown", box(X0 + 500, Y1 - 450, X0 + 760, Y1 - 150)),
        ],
        provenance=(
            [RunRecord("syn-mag-r1", "magnetics.process", "2026-11-01T00:00:00", "", str(run))],
            [SourceFile("C:/raw/flight.csv", "ab" * 32, 10, "native_source", "syn-mag-r1")],
        ),
    )
    folder = tmp_path / "out" / "package"
    stem = "Synthetic_Magnetics_Package"
    # The sheets draw each grid as an image alone and its contours are the 3-D view's (the
    # owner's request of 7 December 2026): the GeoPackage holds no contour table and no page
    # records one.
    import geopandas as gpd

    tables = set(gpd.list_layers(folder / f"{stem}.gpkg").name)
    assert not [name for name in tables if name.endswith("_contours")]
    paged = [page for page in facts["pages"] if page.get("product") == "residual_tmi"]
    assert paged and not [page for page in paged if "contours" in page]
    index = json.loads((folder / f"{stem}_Index.json").read_text(encoding="utf-8"))
    roles = {item["file"]: item["role"] for item in index["outputs"]}
    assert index["package"] == "magnetics"
    assert roles[f"{stem}.pdf"] == "report" and roles[f"{stem}_Facts.json"] == "facts"
    assert roles[f"{stem}.gpkg"] == "layers" and roles[f"{stem}.qgz"] == "project"
    assert roles[f"{stem}_Sources.csv"] == "sources"
    assert roles[f"{stem}_JORC_Table1.csv"] == "jorc table 1"
    rasters = {
        "rasters/Coverage_readings_per_hectare.tif",
        "rasters/Licence_residual_tmi.tif",
        "rasters/Licence_tilt_derivative.tif",
        "rasters/Walked_residual_tmi.tif",
        "rasters/Flown_residual_tmi.tif",
    }
    assert {file for file, role in roles.items() if role == "raster"} == rasters
    tables = {file for file, role in roles.items() if role == "table"}
    assert tables == {
        f"tables/{name}.csv"
        for name in (
            "survey_blocks",
            "detail_areas",
            "anomaly_picks",
            "euler_depths_near_picks",
        )
    }

    gpkg = folder / f"{stem}.gpkg"
    columns = {
        "licence": set(),
        "detail_areas": {"area", "block_id", "area_covered", "anomaly_picks"},
        "coverage_outlines": {"block_id", "survey"},
        "survey_coverage": {"block_id", "survey", "line_count", "line_spacing_m"},
        "survey_lines": {"line_id", "block_id", "survey"},
        "anomaly_picks": {"anomaly_id", "rank", "polarity", "residual_tmi_nt", "detail_area"},
        "euler_Flown": {"depth_below_ground_m", "structural_index"},
    }
    assert {name for name, _ in pyogrio.list_layers(gpkg)} == {*columns, "layer_styles"}
    # Each table carries the style its sheets draw it in.
    styles = pyogrio.read_dataframe(gpkg, layer="layer_styles")
    assert set(styles.f_table_name) == set(columns)
    for name, wanted in columns.items():
        assert wanted <= set(gpd.read_file(gpkg, layer=name).columns), name
    picks = gpd.read_file(gpkg, layer="anomaly_picks").set_index("anomaly_id")
    assert picks.loc["AN-001", "detail_area"] == "Flown"
    assert picks.loc["GN-001", "detail_area"] == "Walked"
    # Every pick of the run is in the package, the one no detail area holds as well.
    assert len(picks) == 3 and not picks.loc["AN-002", "detail_area"]
    table = pd.read_csv(folder / "tables" / "anomaly_picks.csv")
    assert sorted(table["anomaly_id"]) == ["AN-001", "AN-002", "GN-001"]
    # Every Euler solution of the flown frame, as its sheet colours them.
    assert len(gpd.read_file(gpkg, layer="euler_Flown")) == 3
    areas = pd.read_csv(folder / "tables" / "detail_areas.csv").set_index("area")
    assert (
        areas.loc["Flown", "block_id"] == "MAG-B01" and areas.loc["Flown", "euler_solutions"] == 3
    )
    blocks = pd.read_csv(folder / "tables" / "survey_blocks.csv").set_index("block_id")
    assert blocks.loc["MAG-B01", "crossovers"] == 10 and blocks.loc["GROUND-B01", "survey"] == (
        "walking"
    )

    # A raster holds what its sheet coloured: the merged cells the run marked as interpolated
    # and a detail area's cells outside its block are no data.
    with rasterio.open(folder / "rasters" / "Licence_residual_tmi.tif") as dataset:
        merged = dataset.read(1, masked=True)
        assert merged.mask[:10, :10].all() and not merged.mask[20:, 20:].any()
        assert dataset.tags()["source_grid"] == "SYN_Phase11_Magnetic_Merged_residual_tmi_v01.tif"
    # The sheet draws the grid between its cell centres, but the raster keeps the run's cells.
    with rasterio.open(run / "SYN_Phase11_Magnetic_Merged_residual_tmi_v01.tif") as dataset:
        source = dataset.read(1, masked=True)
    kept = ~merged.mask
    assert np.array_equal(np.asarray(merged)[kept], np.asarray(source)[kept])
    with rasterio.open(folder / "rasters" / "Walked_residual_tmi.tif") as dataset:
        walked = dataset.read(1, masked=True)
        # The walking block reaches 400 m east of the grid's west edge, where the window starts.
        inside = int(400 // CELL)
        assert dataset.transform.c == X0
        assert not walked.mask[:, :inside].any() and walked.mask[:, inside:].all()

    qgz = folder / f"{stem}.qgz"
    entries = read_qgz_layers(qgz)
    # Every path in the project is relative to it.
    assert not any(Path(item["datasource"].split("|")[0]).is_absolute() for item in entries)
    assert list(dict.fromkeys(item["group"] for item in entries)) == [
        "Outlines",
        "Anomaly picks",
        "Coverage",
        "Walked",
        "Flown",
        "Licence field",
    ]
    by_source = {item["datasource"]: item for item in entries}
    assert {f"rasters/{Path(name).name}" for name in rasters} <= set(by_source)
    assert by_source["rasters/Licence_residual_tmi.tif"]["group"] == "Licence field"
    # Each grid opens on the colour scale its sheet drew it with.
    pages = {page["sheet"]: page for page in facts["pages"]}
    with zipfile.ZipFile(qgz) as archive:
        document = ET.fromstring(archive.read(f"{stem}.qgs"))
    for layer in document.iter("maplayer"):
        source = layer.findtext("datasource") or ""
        if source.startswith("rasters/Licence_"):
            renderer = layer.find("pipe/rasterrenderer")
            assert renderer is not None
            scale = pages[Path(source).stem]["color_scale"]
            assert float(renderer.get("classificationMin", "nan")) == pytest.approx(
                scale["minimum"], abs=1e-5
            )
            assert float(renderer.get("classificationMax", "nan")) == pytest.approx(
                scale["maximum"], abs=1e-5
            )
    sources = pd.read_csv(folder / f"{stem}_Sources.csv")
    assert sources.read_by_run.tolist() == ["syn-mag-r1"]
    assert [page["sheet"] for page in facts["pages"]][-3:] == ["Methods", "Sources", "Terms_Used"]


def test_table_1_gathers_the_runs_survey_corrections_and_gridding_under_their_criteria(
    tmp_path,
):
    import pandas as pd

    from mining_pipeline.core.datasets.package_lineage import SourceFile
    from mining_pipeline.products import table1

    run = _run(tmp_path / "run")
    write_package(
        run, tmp_path / "out", _spec(detail_quantities=("residual_tmi",)), boundary=_licence(),
        details=[("Flown", box(X0 + 500, Y1 - 450, X0 + 760, Y1 - 150))],
        provenance=([], [SourceFile("C:/raw/flight.csv", "ab" * 32, 10, "native_source", "r1")]),
    )  # fmt: skip
    table = pd.read_csv(
        tmp_path / "out" / "package" / "Synthetic_Magnetics_Package_JORC_Table1.csv",
        encoding="utf-8-sig",
    ).fillna("")
    assert list(dict.fromkeys(table.criterion)) == [name for _, name in table1.CRITERIA]

    def held(criterion: str) -> str:
        return " ".join(table[table.criterion == criterion].statement)

    sampling = held(table1.SAMPLING)
    assert "UAV magnetic survey: 2 flight lines (1 production and 1 tie) in 1 block" in sampling
    assert "1,000 readings at 10 Hz" in sampling and "sensor 2.0 m above ground" in sampling
    quality = held(table1.QUALITY)
    assert "900 of 1,000 UAV readings" in quality and "IGRF-14" in quality
    assert "12.0 nT before and 3.0 nT after levelling" in quality
    # The blocks' line spacing and the production lines' bearing, read off the run's layers.
    assert "MAG-B01 (UAV): 8 lines 50 m apart" in held(table1.SPACING)
    assert "MAG-B01 (UAV): the production lines bear 090-270 degrees" in held(table1.ORIENTATION)
    assert "Leave-one-line-out check: 4 UAV lines" in held(table1.VERIFICATION)
    assert "1 file in Synthetic_Magnetics_Package_Sources.csv" in held(table1.VERIFICATION)
    assert "10 m cells" in held(table1.AGGREGATION) and "69.0 degrees" in held(table1.AGGREGATION)
    assert "Euler deconvolution: 3 solutions" in held(table1.OTHER_DATA)
    assert all(
        source.startswith("magnetics.process run syn-mag-r1")
        for source in table[table.criterion == table1.QUALITY].source
    )
    for criterion in (table1.SUBSAMPLING, table1.DRILL_HOLES, table1.GEOLOGY, table1.FURTHER):
        assert held(criterion) == table1.NOT_HELD


def test_a_sheet_says_how_its_grid_meets_the_drape_only_where_the_grid_records_that_method():
    """A sheet's note says how its own grid meets a draped surface
    (``interpretation.prediction_note``) where its raster records the method the registry gives
    its grid now; a run made before the derivatives became the model's (9 December 2026)
    recorded a Fourier tilt, and its sheet names the surface and gives that recorded method."""

    from mining_pipeline.core.magnetics.interpretation import grid_product
    from mining_pipeline.products.magnetics_package_notes import _surface_note

    tags = {
        "prediction_surface": "terrain-draped",
        "prediction_clearance_m": json.dumps({"MAG-B01": 30.0, "MAG-B02": 60.0}),
        "method": grid_product("tilt_derivative").method,
    }
    assert _surface_note(tags, "tilt_derivative", block="MAG-B02") == (
        "Taken from the equivalent-source model on the terrain draped 60 m above the smoothed DEM."
    )
    earlier = (
        "Fourier operator on the grid with its mean removed, zero-padded by up to 64 cells a side "
        "and unpadded after; a terrain-draped grid is treated as level"
    )
    note = _surface_note(tags | {"method": earlier}, "tilt_derivative", block="MAG-B01")
    assert note == (
        "Predicted on the terrain draped 30 m above the smoothed DEM. This grid's method, as its "
        f"run recorded it: {earlier}."
    )
    # A raster that records no method is described as the registry gives its grid.
    untagged = {key: value for key, value in tags.items() if key != "method"}
    assert _surface_note(untagged, "reduced_to_pole") == (
        "A Fourier operator on the field predicted on the terrain draped 45 m above the smoothed "
        "DEM (the median clearance), taken as level."
    )


def test_a_quantity_the_run_did_not_make_is_refused(tmp_path):
    run = _run(tmp_path / "run")
    with pytest.raises(ValueError, match="the run made no reduced_to_pole grid"):
        write_package(
            run, tmp_path / "out", _spec(quantities=("reduced_to_pole",)), boundary=_licence()
        )


def test_only_a_magnetics_process_run_is_drawn(tmp_path):
    run = _run(tmp_path / "run")
    (run / "Operation_Facts.json").write_text(json.dumps({"operation": "ip.process"}))
    with pytest.raises(ValueError, match="not magnetics.process"):
        read_run(run, EPSG)
    (run / f"{PREFIX}_Phase11_Magnetic_Campaign_Manifest_v01.json").unlink()
    with pytest.raises(ValueError, match="holds 0 campaign manifests"):
        read_run(run, EPSG)


def test_the_euler_sheets_pick_table_keeps_its_words_whole_and_counts_the_picks_left_out():
    """Nergui Undur's Euler sheet of Zuun broke 'Rank', 'Strength', 'Residual' and 'moderate'
    between letters in its picks table and wrapped the count of the picks it left out onto two
    lines (documents re-audit of 5 December 2026). Every word is set whole within the sheet's
    right margin, the rows stop above the footer, and a line under them counts the rest."""
    import pandas as pd

    from mining_pipeline.products import magnetics_package as package

    count = 40
    picks = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "anomaly_id": [f"AN-{number:03d}" for number in range(1, count + 1)],
            "rank": list(range(1, count + 1)),
            "strength": ["moderate"] * count,
            "residual_tmi_nt": [1174.0 - number for number in range(count)],
            "analytic_signal_nt_m": [10.56] * count,
        },
        geometry=[Point(683000.0 + 5 * number, 5451000.0) for number in range(count)],
        crs=f"EPSG:{EPSG}",
    )
    solutions = pd.DataFrame(
        {
            "easting": [683000.0] * 3, "northing": [5451000.0] * 3,
            "structural_index": [1.0, 2.0, 3.0], "depth_below_ground_m": [64.0, 107.0, 150.0],
        }
    )  # fmt: skip
    figure = map_sheets.new_sheet()
    package._pick_table(figure, picks, solutions, package._PICK_TOP)
    figure.canvas.draw()
    texts = [text for text in figure.texts if text.get_text()]
    words = {"Anomaly", "picks", "in", "the", "frame"}
    words |= {"Pick", "Rank", "Strength", "Residual", "nT", "AS", "nT/m", "Euler", "depth", "(m),"}
    words |= {"median", "within", "200", "m", "moderate", "N=1", "N=2", "N=3", "64,", "107,"}
    words |= {f"AN-{number:03d}" for number in range(1, count + 1)} | {"150", "10.56"}
    words |= {str(number) for number in range(1, count + 1)}
    words |= {f"{1174 - number:,}" for number in range(count)}
    shown = [text for text in texts if text.get_text().startswith("AN-")]
    (counted,) = [text for text in texts if text.get_text().startswith("and ")]
    assert counted.get_text() == (
        f"and {count - len(shown)} more, every pick in the package's Anomaly picks layer"
    )
    for text in texts:
        if text is counted:
            continue
        for line in text.get_text().split("\n"):
            assert set(line.split()) <= words, line
            width = package_frame.text_width_in(
                line, package._PICK_SIZE, weight=text.get_fontweight()
            )
            right = text.get_position()[0] + width / map_sheets.SHEET_SIZE_IN[0]
            assert right <= map_sheets.RIGHT_MARGIN, line
    lowest = min(text.get_window_extent().y0 for text in texts) / figure.bbox.height
    assert lowest >= package._PICK_FLOOR


def _walked_run(folder: Path) -> Path:
    """A ground-only run: its walked block fills the shared survey layers and it grids only the
    walking field, as ``magnetics.process`` writes a GSM-19W campaign."""

    folder.mkdir(parents=True)
    rows, columns = np.mgrid[0:ROWS, 0:COLUMNS]
    field = 50.0 * np.sin(columns / 7.0) + 30.0 * np.cos(rows / 5.0) - 80.0
    stem = f"{PREFIX}_Phase11_"
    _grid(folder, f"{stem}Ground_Magnetic_residual_tmi_v01.tif", field)
    _grid(folder, f"{stem}Ground_Magnetic_reduced_to_pole_v01.tif", field)
    west, east, south = X0, X0 + COLUMNS * CELL, Y1 - ROWS * CELL
    package = folder / f"{stem}Magnetic_Campaign_Data_v01.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["GROUND-B01"], "line_count": [8], "line_spacing_m": [50.0]},
        geometry=[box(west, south, east, Y1)], crs=EPSG,
    ).to_file(package, layer="survey_coverage")  # fmt: skip
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["G1", "G2"], "block_id": ["GROUND-B01"] * 2},
        geometry=[LineString([(west, Y1 - 100), (east, Y1 - 100)]),
                  LineString([(west, Y1 - 300), (east, Y1 - 300)])],
        crs=EPSG,
    ).to_file(package, layer="flight_lines")  # fmt: skip
    (folder / "Operation_Facts.json").write_text(json.dumps({"operation": "magnetics.process"}))
    manifest = {
        "run_id": "syn-walk-r1",
        "settings": {"ground_sensor_height_m": 2.0},
        "metrics": {"campaign_kind": "ground_gsm19w_only", "ground_observations": 200,
                    "grid_spacing_m": 10.0},
        "ground_campaign": {
            "metrics": {"base_corrected_observations": 180, "base_uncorrected_observations": 20,
                        "base_coverage_fraction": 0.9, "base_source_count": 1,
                        "grid_lolo_lines": 3, "grid_lolo_rmse_nt": 4.0, "grid_lolo_bias_nt": 0.1,
                        "grid_rtp_inclination_deg": 66.5, "grid_rtp_assumption_supported": False,
                        "base_bridged_observations": 12, "base_bridged_max_gap_s": 300.0,
                        "base_bridge_uncertainty_max_nt": 0.24, "base_station_fixed": True,
                        "base_reference_nt": 58_750.0, "position_error": json.dumps({"pairs": 40}),
                        "grid_training_rmse_nt": 1.5, "grid_training_skill": 0.99,
                        "grid_support_note": "Withheld lines were predicted to 9 nT RMS.",
                        "grid_equivalent_source_depth_m": 95.2, "grid_lolo_skill": 0.166},
        },
    }  # fmt: skip
    (folder / f"{PREFIX}_Phase11_Magnetic_Campaign_Manifest_v01.json").write_text(
        json.dumps(manifest)
    )
    return folder


def test_a_ground_only_run_is_summarised_and_matched_to_its_areas_as_the_walking_survey(
    tmp_path, monkeypatch
):
    """Nudengiin Khar's walking survey fills the run's shared survey layers. Read as a flown
    survey, its package called it a UAV survey with blank readings, height and inclination, and
    found no block reaching any of its six areas (consistency audit of 7 December 2026, F04): its
    layers are the walking survey's, so its summary states the walking survey's facts and each
    area is drawn from its block."""

    from mining_pipeline.products import magnetics_package, magnetics_package_notes

    run = _walked_run(tmp_path / "run")
    read = read_run(run, EPSG)
    assert set(read.coverage) == {"ground"} and set(read.lines) == {"ground"}

    notes: list[str] = []
    summary = magnetics_package._summary_notes

    def kept(context):
        notes.extend(summary(context))
        return notes

    monkeypatch.setattr(magnetics_package, "_summary_notes", kept)
    facts = write_package(
        run,
        tmp_path / "out",
        _spec(detail_quantities=("residual_tmi",)),
        boundary=_licence(),
        details=[("Walked", box(X0 + 50, Y1 - 450, X0 + 300, Y1 - 150))],
    )

    (area,) = facts["detail_areas"]
    assert area["block_id"] == "GROUND-B01" and area["scope"] == "ground"
    assert "Walked_residual_tmi" in [page["sheet"] for page in facts["pages"]]
    # A field quantity's detail sheet takes its licence sheet's colours, so areas compare.
    scales = {
        (page["sheet"], page.get("detail_area")): page["color_scale"]
        for page in facts["pages"]
        if page.get("product") == "residual_tmi"
    }
    licence = next(scale for (_, area_name), scale in scales.items() if area_name is None)
    assert scales[("Walked_residual_tmi", "Walked")] == licence
    words = " ".join(notes)
    assert "UAV" not in words and f" {map_sheets.MISSING} " not in words
    assert "Walking survey: 2 lines in 1 block, 200 readings" in words
    assert "lie within the 1 base-station record, 12 of them across gaps" in words
    assert "180 of 200 walking readings (90.0%)" in words
    assert "3 walking lines each left out" in words
    assert "inclination of 66.5 degrees" in words
    assert "12 of them across gaps of up to 300 s in a record" in words
    assert "the walking blocks are not levelled, so their crossover columns are empty" in words
    assert "one fixed base datum of 58,750 nT" in words and "40 pairs of repeated" in words
    assert "reproduce the readings they were fitted to within 1.5 nT" in words

    # A walking survey's reduction to the pole rests on an assumption the run did not accept,
    # and each grid sheet states how far apart the lines it was walked on lie.
    from types import SimpleNamespace

    rtp = " ".join(magnetics_package_notes._rtp_note(read, "ground", "reduced_to_pole"))
    assert "inclination of 66.5 degrees" in rtp and "rtp_assumption_supported is false" in rtp
    # The reason holds for a flown survey too: no rock properties test the assumption; tie
    # lines, which level the field, have no bearing on it.
    assert "measured magnetic properties" in rtp
    assert "walking" not in rtp and "tie lines" not in rtp
    context = SimpleNamespace(run=read, terrain=None, geology=())
    resolution = magnetics_package_notes._resolution_note(context, "ground")  # ty: ignore[invalid-argument-type]
    assert "10 m cells along the lines" in resolution and "50 m apart" in resolution
    assert "Reid 1980" in resolution and "predicted to 9 nT RMS" in resolution
    methods = " ".join(magnetics_package._methods(context))  # ty: ignore[invalid-argument-type]
    assert "Euler deconvolution is not solved on the walking grid" in methods
    assert "skill of only 0.17" in methods and "about one line spacing below" in methods
    # A licence sheet marks every pick but names only the strongest.
    many = gpd.GeoDataFrame({"rank": list(range(1, 51))}, geometry=[Point(X0, Y1)] * 50, crs=EPSG)  # ty: ignore[no-matching-overload]
    note = magnetics_package_notes._picks_note(None, many)  # ty: ignore[invalid-argument-type]
    assert "all 50" not in note and "50 anomaly picks is marked" in note
    assert f"the {magnetics_package_notes.LICENCE_NAMED_PICKS} strongest named" in note
