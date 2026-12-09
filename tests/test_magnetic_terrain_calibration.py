"""Magnetic clearance and datum diagnostics consume physical, valid terrain elevations."""

import numpy as np
import pandas as pd
import pytest
from rasterio.transform import from_origin

from mining_pipeline.core.magnetics import ground
from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.core.magnetics.drape_terrain import measure_drape
from tests.helpers.rasters import write_raster


@pytest.fixture
def encoded_terrain(tmp_path):
    elevations = 900.0 + np.arange(200).reshape(10, 20)
    mask = np.full((10, 20), 255, dtype="uint8")
    mask[:3] = 0
    path = tmp_path / "encoded_ground.tif"
    write_raster(
        path,
        ((elevations - 23.0) * 10).astype("int32"),
        crs="EPSG:32649",
        transform=from_origin(680000, 5454000, 30, 30),
        scales=(0.1,),
        offsets=(23.0,),
        mask=mask,
        units="m",
    )
    rows, cols = np.indices(elevations.shape)
    return (
        path,
        680000 + (cols.ravel() + 0.5) * 30,
        5454000 - (rows.ravel() + 0.5) * 30,
        elevations.ravel(),
    )


def _diagnostic(consumer, fixture, monkeypatch):
    path, east, north, elevations = fixture
    if consumer == "drape":
        result = measure_drape(
            east,
            north,
            elevations + 40,
            reference_dem_paths=(path,),
            target_epsg=32649,
        )
        assert result.readings == 140
        assert result.draped
        assert result.median_clearance_m == pytest.approx(40)
        assert result.spread_m == pytest.approx(0, abs=1e-10)
    else:
        readings = pd.DataFrame(
            {
                "easting_m": east,
                "northing_m": north,
                "gps_altitude_m": elevations + 12,
                "signal_quality_code": 99,
                "satellite_count": 8,
            }
        )
        monkeypatch.setattr(ground, "_parse_gsm_walking_file", lambda path, **_options: readings)
        offset, metrics = ground.estimate_dem_vertical_alignment(
            (path,), dem_path=path, boundary=None, settings=CampaignSettings(target_epsg=32649)
        )
        assert metrics["dem_ground_alignment_observations"] == 140
        assert metrics["dem_vertical_offset_applied"]
        assert offset == pytest.approx(12)


@pytest.mark.parametrize("consumer", ["drape", "ground_alignment"])
def test_physical_elevations_and_provider_masks_reach_magnetic_diagnostics(
    consumer, encoded_terrain, monkeypatch
):
    _diagnostic(consumer, encoded_terrain, monkeypatch)


@pytest.mark.parametrize("consumer", ["drape", "ground_alignment"])
def test_magnetic_diagnostics_reject_retired_palsar_terrain(consumer, encoded_terrain, monkeypatch):
    import rasterio

    with rasterio.open(encoded_terrain[0], "r+") as dataset:
        dataset.update_tags(terrain_product_id="ALOS_PALSAR")
    with pytest.raises(ValueError, match="PALSAR.*retired"):
        _diagnostic(consumer, encoded_terrain, monkeypatch)
