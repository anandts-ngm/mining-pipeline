"""Ranked rock-chip sites from the evidence lines that agree."""

from __future__ import annotations

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Polygon

from mining_pipeline.core.interpretation import sample_targets as st

EPSG = 32646
LEFT, BOTTOM = 450_000.0, 5_100_000.0
CELL = 25.0
N = 40
TOP = BOTTOM + N * CELL
RIGHT = LEFT + N * CELL


def _magnetic_raster(path, hot_cells):
    values = np.full((N, N), 1.0, dtype="float32")
    for row, column in hot_cells:
        values[row - 1 : row + 2, column - 1 : column + 2] = 50.0
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=N,
        height=N,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(LEFT, TOP, CELL, CELL),
        nodata=-9999.0,
    ) as sink:
        sink.write(values, 1)
    return path


def _cell_polygon(row, column, size=1):
    x = LEFT + column * CELL
    y = TOP - (row + size) * CELL
    return Polygon(
        [(x, y), (x + size * CELL, y), (x + size * CELL, y + size * CELL), (x, y + size * CELL)]
    )


def _ferric(path, cells):
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"ferric_index_max": [0.4] * len(cells)},
        geometry=[_cell_polygon(row, column, size=2) for row, column in cells],
        crs=f"EPSG:{EPSG}",
    )
    frame.to_file(path, layer="ferric_oxide_anomaly", driver="GPKG")
    return path


def _samples(path, cells, strength=2.0):
    points = [(LEFT + (column + 0.5) * CELL, TOP - (row + 0.5) * CELL) for row, column in cells]
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "sample_id": [f"S{i}" for i in range(len(points))],
            "anomaly_strength": [strength] * len(points),
        },
        geometry=gpd.points_from_xy([p[0] for p in points], [p[1] for p in points]),
        crs=f"EPSG:{EPSG}",
    )
    frame.to_file(path, layer="sample_element_point", driver="GPKG")
    return path


def test_doi_screen_prefers_supported_bodies_over_regularization_dominated_bodies(tmp_path):
    bodies = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"doi_constrained_fraction": [0.9, 0.1]},
        geometry=[_cell_polygon(8, 8, 3), _cell_polygon(30, 30, 3)],
        crs=f"EPSG:{EPSG}",
    )
    source = tmp_path / "bodies.gpkg"
    bodies.to_file(source, layer="magnetic_body")
    result = st.write_sample_targets(
        tmp_path / "targets",
        data_prefix="TEST",
        target_epsg=EPSG,
        magnetic_bodies=source,
        ferric_polygons=_ferric(tmp_path / "ferric.gpkg", [(8, 8), (30, 30)]),
        cell_m=CELL,
    )
    assert len(result.table) > 0
    assert (result.table.easting < LEFT + 20 * CELL).all()
    assert result.metadata["min_doi_constrained_fraction"] == 0.5


def test_three_agreeing_lines_outrank_one_loud_line(tmp_path):
    """Independent methods failing independently is what makes agreement worth more than volume."""

    # Site A: all three lines. Site B: magnetics alone, and much stronger.
    magnetic = _magnetic_raster(tmp_path / "mag.tif", hot_cells=[(10, 10), (30, 30)])
    ferric = _ferric(tmp_path / "ferric.gpkg", cells=[(10, 10)])
    samples = _samples(tmp_path / "samples.gpkg", cells=[(10, 10)])

    result = st.write_sample_targets(
        tmp_path / "out",
        data_prefix="XV022905_Test",
        target_epsg=EPSG,
        magnetic_raster=magnetic,
        ferric_polygons=ferric,
        sample_points=samples,
        cell_m=CELL,
    )
    table = result.table
    assert len(table) >= 1
    best = table.iloc[0]
    assert best["rank"] == 1
    assert best["lines_agreeing"] >= 2
    # The top site is the one near the coincidence, not the isolated magnetic high.
    assert abs(best["easting"] - (LEFT + 10.5 * CELL)) < 4 * CELL
    assert abs(best["northing"] - (TOP - 10.5 * CELL)) < 4 * CELL


def test_a_line_that_could_not_see_a_place_is_silent_not_negative(tmp_path):
    """lines_available says what could speak, so two of two is not confused with two of three."""

    magnetic = _magnetic_raster(tmp_path / "mag.tif", hot_cells=[(10, 10)])
    ferric = _ferric(tmp_path / "ferric.gpkg", cells=[(10, 10)])

    result = st.write_sample_targets(
        tmp_path / "out",
        data_prefix="XV022905_Test",
        target_epsg=EPSG,
        magnetic_raster=magnetic,
        ferric_polygons=ferric,
        sample_points=None,
        cell_m=CELL,
    )
    assert "geochemistry" not in result.lines_available
    assert set(result.lines_available) == {"magnetics", "ferric oxide"}
    if len(result.table):
        assert (result.table["lines_available"] <= 2).all()


def test_ground_already_sampled_is_flagged_rather_than_hidden(tmp_path):
    """A site beside an existing chip may still be worth revisiting; the caller decides."""

    magnetic = _magnetic_raster(tmp_path / "mag.tif", hot_cells=[(10, 10)])
    ferric = _ferric(tmp_path / "ferric.gpkg", cells=[(10, 10)])
    samples = _samples(tmp_path / "samples.gpkg", cells=[(10, 10)])

    result = st.write_sample_targets(
        tmp_path / "out",
        data_prefix="XV022905_Test",
        target_epsg=EPSG,
        magnetic_raster=magnetic,
        ferric_polygons=ferric,
        sample_points=samples,
        cell_m=CELL,
    )
    assert "already_sampled" in result.table.columns
    assert bool(result.table.iloc[0]["already_sampled"])
    assert result.table.iloc[0]["nearest_sample_m"] < st.SAMPLE_INFLUENCE_M


def test_fusing_nothing_is_refused(tmp_path):
    with pytest.raises(ValueError, match="nothing to fuse"):
        st.write_sample_targets(
            tmp_path / "out", data_prefix="XV022905_Test", target_epsg=EPSG, cell_m=CELL
        )


def test_the_written_products_carry_the_ranking_and_its_reasoning(tmp_path):
    magnetic = _magnetic_raster(tmp_path / "mag.tif", hot_cells=[(10, 10)])
    ferric = _ferric(tmp_path / "ferric.gpkg", cells=[(10, 10)])
    samples = _samples(tmp_path / "samples.gpkg", cells=[(10, 10)])

    out = tmp_path / "out"
    result = st.write_sample_targets(
        out,
        data_prefix="XV022905_Test",
        target_epsg=EPSG,
        magnetic_raster=magnetic,
        ferric_polygons=ferric,
        sample_points=samples,
        cell_m=CELL,
    )
    package = out / "XV022905_Test_Rock_Chip_Targets.gpkg"
    assert package.is_file()
    frame = gpd.read_file(package, layer="rock_chip_target")
    assert frame.crs.to_epsg() == EPSG
    assert "rationale" in frame.columns
    assert "evidence lines agree" in frame.iloc[0]["rationale"]
    # The method statement travels with the product, not only in the code.
    assert "deliberately not produced" in result.metadata["ranking"]
