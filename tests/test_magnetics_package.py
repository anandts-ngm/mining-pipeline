"""The magnetics package draws a finished magnetics run's own grids and layers; it computes nothing."""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point, box

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.products import map_sheets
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
        {"columns": {"anomaly_id": ["AN-001", "GN-001"], "rank": [1, 2],
                     "strength": ["high", "high"], "polarity": ["positive", "negative"],
                     "residual_tmi_nt": [120.0, -60.0], "analytic_signal_nt_m": [2.5, 1.1],
                     "block_id": ["MAG-B01", "GROUND"]},
         "geometry": [Point(X0 + 650, Y1 - 300), Point(X0 + 150, Y1 - 300)]},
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
            "anomaly_picks": 2, "anomaly_picks_high": 2,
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


def test_the_package_draws_every_grid_of_the_run_and_the_best_covered_block_of_each_area(tmp_path):
    from PIL import Image
    from pypdf import PdfReader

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

    assert [page["sheet"] for page in facts["pages"]] == [
        "Summary",
        "Coverage",
        "Licence_residual_tmi",
        "Licence_tilt_derivative",
        "Walked_residual_tmi",
        "Flown_residual_tmi",
        # Euler depths exist on the flown block only.
        "Flown_Euler",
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
    assert licence["palette_name"] == "RdBu_r" and licence["normalization"] == "centred"
    # The run's sheets leave its interpolated merged cells blank, and so does the package.
    assert licence["source_maximum"] < INFERRED
    assert pages["Licence_tilt_derivative"]["color_scale"]["minimum"] == -90.0

    folder = tmp_path / "out" / "package"
    assert len(PdfReader(folder / facts["pdf"]).pages) == len(facts["pages"]) == 7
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
    assert written["run_id"] == "syn-mag-r1" and written["pdf_pages"] == 7
    # Reading the run, its GeoPackages included, changes no byte of it and adds no file.
    assert _snapshot(run) == before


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
