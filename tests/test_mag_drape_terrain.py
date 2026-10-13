"""Where the DEM stops, a survey flown draped carries its own terrain - and says how well."""

from __future__ import annotations

import json

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from pyproj import Transformer
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.engine.workflows.magnetics import process_campaign
from tests.helpers.rasters import write_raster as _write_test_raster

EPSG = 32646
CLEARANCE_M = 40.0


def _ground(x, y):
    return 1800.0 + 0.2 * (np.asarray(x) - 450_000.0) + 0.1 * (np.asarray(y) - 5_100_000.0)


def _survey(tmp_path, *, draped: bool):
    """200 readings on a 10 m grid; the DEM below covers only the western 13 columns."""

    source = tmp_path / "input"
    source.mkdir()
    x = 450_000 + np.tile(np.arange(20) * 10.0, 10)
    y = 5_100_000 + np.repeat(np.arange(10) * 10.0, 20)
    lon, lat = Transformer.from_crs(EPSG, 4326, always_xy=True).transform(x, y)
    altitude = _ground(x, y) + CLEARANCE_M if draped else np.full(x.size, 1900.0)
    frame = pd.DataFrame(
        {
            "Counter": np.arange(x.size),
            "Date": "2025/10/01",
            "Time": pd.date_range("2025-10-01T01:00:00Z", periods=x.size, freq="s").strftime(
                "%H:%M:%S"
            ),
            "Latitude": lat,
            "Longitude": lon,
            "Mag": 58000 + 40 * np.sin(np.arange(x.size) / 20),
            "MagValid": 1,
            "LocationSource": "G",
            "Altitude": altitude,
            "Track": np.nan,
            "SpeedOverGround": 1.0,
        }
    )
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame, geometry=gpd.points_from_xy(lon, lat), crs=4326
    ).to_file(source / "points.gpkg", layer="readings")
    columns, rows = 13, 12
    centre_x = 449_995 + (np.arange(columns) + 0.5) * 10.0
    centre_y = 5_100_105 - (np.arange(rows) + 0.5) * 10.0
    gx, gy = np.meshgrid(centre_x, centre_y)
    dem = tmp_path / "partial_dem.tif"
    _write_test_raster(
        dem,
        width=columns,
        height=rows,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(449_995, 5_100_105, 10, 10),
        nodata=-9999,
        values=_ground(gx, gy).astype("float32"),
        indexes=1,
    )
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(449_990, 5_099_990, 450_200, 5_100_100)], crs=EPSG
    )
    return source, boundary, dem


def _run(tmp_path, source, boundary, dem):
    return process_campaign(
        source_root=source,
        output_dir=tmp_path / "out",
        cache_root=tmp_path / "cache",
        project_name="Test",
        data_prefix="Test",
        target_epsg=EPSG,
        boundary=boundary,
        dem_path=dem,
        run_id="drape-test",
        settings=CampaignSettings(
            target_epsg=EPSG,
            survey_selection="all_valid",
            inversion_mode="off",
            lolo_max_lines=2,
            dem_vertical_offset_m=0.0,
            dem_vertical_offset_basis="fixture DEM shares the survey vertical frame",
        ),
        link_external_context=False,
    )


def test_a_draped_flight_fills_the_terrain_the_dem_does_not_reach(tmp_path):
    source, boundary, dem = _survey(tmp_path, draped=True)
    result = _run(tmp_path, source, boundary, dem)
    manifest = json.loads(result.manifest.read_text(encoding="utf8"))
    metrics = manifest["metrics"]
    assert metrics["terrain_source"] == "dem+drape-derived"
    assert metrics["drape_terrain_clearance_m"] == pytest.approx(CLEARANCE_M, abs=0.5)
    readings = gpd.read_file(result.geopackage, layer="magnetic_observations_10hz")
    assert readings.terrain_m.notna().all() and readings.agl_m.notna().all()
    counts = readings.terrain_source.value_counts().to_dict()
    assert counts == {"dem": 130, "drape-derived": 70}
    recovered = readings[readings.terrain_source == "drape-derived"]
    expected = _ground(recovered.geometry.x, recovered.geometry.y)
    assert np.abs(recovered.terrain_m.to_numpy() - expected).max() < 4.0
    assert manifest["checks"]["terrain_samples_complete"] is True
    qualification = next(gap for gap in manifest["data_gaps"] if "drape-derived" in gap)
    assert "70 of 200 readings" in qualification and "uncertainty" in qualification
    raster = next(path for path in result.outputs if "Drape_Derived_Terrain" in path.name)
    assert raster.is_file() and raster.with_suffix(".json").is_file()


def test_a_flight_that_held_its_height_is_not_used_as_terrain(tmp_path):
    source, boundary, dem = _survey(tmp_path, draped=False)
    result = _run(tmp_path, source, boundary, dem)
    manifest = json.loads(result.manifest.read_text(encoding="utf8"))
    assert manifest["metrics"]["terrain_source"] == "dem (partial)"
    assert manifest["checks"]["terrain_samples_complete"] is False
    assert any("was not recovered from the flight" in gap for gap in manifest["data_gaps"])
    readings = gpd.read_file(result.geopackage, layer="magnetic_observations_10hz")
    assert readings.terrain_m.isna().sum() == 70
    assert not any("Drape_Derived_Terrain" in path.name for path in result.outputs)
