"""Presentation grids preserve source values and never bridge independent survey blocks."""

import json
import sqlite3
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from affine import Affine
from shapely.geometry import Point, box

from mining_pipeline.core.magnetics import cartography
from mining_pipeline.products import color_ramps, magnetic_maps, qgis_project
from mining_pipeline.products import magnetics as magnetic_products
from tests.helpers.rasters import write_raster as _write_test_raster


def _survey():
    transform = Affine(10, 0, 0, 0, -10, 120)
    values = np.full((12, 30), np.nan)
    values[:, :3] = 0
    values[:, 6:9] = 100
    values[:, 23:26] = -100
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["A", "B"]},
        geometry=[box(0, 0, 30, 120).union(box(60, 0, 90, 120)), box(230, 0, 260, 120)],
        crs=32649,
    )
    return values, transform, coverage


def test_interpolation_is_bounded_by_block_distance_and_preserves_original_cells():
    values, transform, coverage = _survey()
    surface = cartography.fill_between_lines(
        values, transform, coverage, max_gap_m=15, smoothing_m=0
    )
    np.testing.assert_array_equal(
        surface.interpolated[np.isfinite(values)], values[np.isfinite(values)]
    )
    assert np.isnan(surface.interpolated[:, 4]).all()  # farther than 15 m from either strip
    assert (surface.support[:, 3] == 2).all()
    assert np.isnan(surface.interpolated[:, 9:23]).all()  # independent blocks never joined
    assert (surface.support[np.isfinite(values)] == 1).all()
    smooth = cartography.fill_between_lines(values, transform, coverage)
    assert np.isfinite(smooth.smoothed[:, 3:6]).all()
    assert np.isnan(smooth.smoothed[:, 9:23]).all()
    assert np.allclose(smooth.smoothed[:, 23:26], -100)  # no cross-block smoothing


def test_contour_bands_cover_surface_without_overlap_and_rtp_zero_is_central():
    values = np.add.outer(np.arange(20), np.arange(20)) * 20.0 - 100
    lower, upper = color_ramps.stretch_limits(values, "signed")
    assert lower == -upper
    bands, contours, _edges, interval = cartography.contour_layers(
        values, Affine(10, 0, 0, 0, -10, 200), 32649, lower, upper
    )
    assert len(bands) and len(contours) and interval == 50
    assert bands.is_valid.all() and contours.is_valid.all()
    assert bands.area.sum() == pytest.approx(bands.geometry.union_all().area)
    assert bands.area.sum() == pytest.approx(190 * 190)
    for row in contours.itertuples():
        x, y = row.geometry.coords[0]
        assert row.anomaly_nt == pytest.approx(((x - 5) / 10 + (195 - y) / 10) * 20 - 100)


def test_measured_lines_do_not_connect_sources_or_time_gaps():
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "line_id": ["A"] * 6,
            "source_file": ["a"] * 5 + ["b"],
            "timestamp_utc": pd.to_datetime([0, 0.1, 0.2, 20, 21, 22], unit="s", utc=True).map(
                lambda value: value.isoformat()
            ),
            "levelled_nt": [0, 10, 20, 30, 40, 50],
        },
        geometry=[Point(x, 0) for x in [0, 2, 4, 6, 50, 52]],
        crs=32649,
    )
    segments = cartography.measured_line_segments(frame)
    assert len(segments) == 2
    assert segments.anomaly_nt.tolist() == [5, 15]
    assert segments.length.sum() == 4


def test_observation_grid_uses_medians_and_counts_without_filling_empty_cells():
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"levelled_nt": [1, 2, 90, 8]},
        geometry=[Point(2, 18), Point(3, 18), Point(4, 18), Point(18, 2)],
        crs=32649,
    )
    grid, counts = cartography.bin_observations(frame, (2, 2), Affine(10, 0, 0, 0, -10, 20))
    assert grid[0, 0] == 2 and grid[1, 1] == 8
    assert np.isnan(grid[0, 1]) and np.isnan(grid[1, 0])
    np.testing.assert_array_equal(counts, [[3, 0], [0, 1]])


def test_observation_grid_can_show_absolute_tmi_without_substituting_anomaly():
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"mag_nt": [58100, 58200, 58300], "levelled_nt": [-200, -100, 0]},
        geometry=[Point(2, 18), Point(3, 18), Point(4, 18)],
        crs=32649,
    )
    grid, counts = cartography.bin_observations(
        frame, (2, 2), Affine(10, 0, 0, 0, -10, 20), value_column="mag_nt"
    )
    assert grid[0, 0] == 58200 and counts.sum() == 3
    assert np.isfinite(grid).sum() == 1


def test_detailed_maps_are_portable_and_embed_matching_vector_styles(tmp_path):
    values, transform, coverage = _survey()
    campaign = tmp_path / "campaign.gpkg"
    coverage.to_file(campaign, layer="survey_coverage", driver="GPKG")
    observations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "line_id": ["A"] * 6,
            "source_file": ["source"] * 6,
            "timestamp_utc": pd.date_range("2026-09-17", periods=6, freq="s"),
            "levelled_nt": [0, 5, 10, 50, 55, 60],
        },
        geometry=[Point(x, y) for x, y in [(5, 5), (5, 15), (5, 25), (75, 5), (75, 15), (75, 25)]],
        crs=32649,
    )
    observations.to_file(campaign, layer="magnetic_observations_10hz", driver="GPKG")
    rasters = []
    for name in ("residual_tmi", "reduced_to_pole"):
        path = tmp_path / f"test_Magnetic_{name}_v01.tif"
        _write_test_raster(
            path,
            height=12,
            width=30,
            count=1,
            dtype="float32",
            crs=32649,
            transform=transform,
            nodata=-9999,
            values=np.nan_to_num(values, nan=-9999).astype("float32"),
            indexes=1,
        )
        rasters.append(path)
    layers = magnetic_maps.write_maps(tmp_path, "test", campaign, rasters)
    assert sum(layer.visible for layer in layers) == 1
    assert len({layer.name for layer in layers}) == len(layers)
    project = qgis_project.write_layered_qgz(
        tmp_path / "map.qgz", epsg=32649, title="Test", layers=layers
    )
    with zipfile.ZipFile(project) as archive:
        tree = ET.fromstring(archive.read("map.qgs"))
    rendered = tree.findall(".//maplayer/renderer-v2[@type='graduatedSymbol']")
    assert len(rendered) >= 2
    for layer in layers:
        assert not Path(layer.source.split("|")[0]).is_absolute()
        assert (tmp_path / layer.source.split("|")[0]).is_file()
    root = magnetic_maps.map_directory(tmp_path, "test")
    with sqlite3.connect(root / "Detailed_Magnetic_Maps.gpkg") as db:
        assert (
            db.execute("select count(*) from layer_styles where useAsDefault=1").fetchone()[0] >= 2
        )
    methods = json.loads((root / "Map_Methods.json").read_text())
    rtp = next(field for field in methods["fields"] if field["field"] == "airborne_rtp")
    assert rtp["colour_limits_nt"][0] == -rtp["colour_limits_nt"][1]
    for field in methods["fields"]:
        assert field["colour_limits_nt"][0] == -field["colour_limits_nt"][1]
        assert field["color_scale"]["palette"] == "diverging"
        assert field["color_scale"]["normalization"] == "symmetric"
        assert field["color_scale"]["center"] == 0
    observed = next(
        field for field in methods["fields"] if field["field"] == "airborne_observed_tmi"
    )
    traverses = next(
        field for field in methods["fields"] if field["field"] == "airborne_measured_lines"
    )
    assert traverses["color_scale"] == observed["color_scale"]
    assert methods["fields"][0]["readings_binned"] == 6


@pytest.mark.parametrize(
    "gap_type, expected",
    [("unsurveyed_between_flight_blocks", True), ("flight_block_outside_licence", False)],
)
def test_only_actual_coverage_gaps_get_the_red_overlay(tmp_path, gap_type, expected):
    package = tmp_path / "campaign.gpkg"
    gaps = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"gap_type": [gap_type], "area_m2": [100.0]},
        geometry=[box(0, 0, 10, 10)],
        crs=32649,
    )
    gaps.to_file(package, layer="coverage_gaps", driver="GPKG")
    layer = qgis_project.QgzLayer(
        "Coverage Gaps", "campaign.gpkg|layername=coverage_gaps", "MultiPolygon"
    )
    overlays = magnetic_products._coverage_gap_qgis_layers(layer, package)
    assert bool(overlays) is expected
    if not expected:
        return
    overlay = overlays[0]
    assert overlay.visible and overlay.read_only
    assert overlay.source == layer.source
    assert overlay.subset_string == "\"gap_type\" = 'unsurveyed_between_flight_blocks'"
    assert overlay.symbol[1]["color"] == "255,0,0,90"
    project = qgis_project.write_layered_qgz(
        tmp_path / "gaps.qgz", epsg=32649, title="Gaps", layers=list(overlays)
    )
    with zipfile.ZipFile(project) as archive:
        xml = ET.fromstring(archive.read("gaps.qgs"))
    colour = xml.find('.//renderer-v2/symbols/symbol/layer/prop[@k="color"]')
    assert colour is not None and colour.get("v") == "255,0,0,90"
