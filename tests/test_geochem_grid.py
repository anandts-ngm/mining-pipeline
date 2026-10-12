from __future__ import annotations

from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.core.geochemistry import geochem_grid
from tests.helpers.rasters import write_raster as _write_test_raster

EPSG = 32646


def test_geochemical_grid_polygonises_numeric_high_tail(tmp_path):
    rng = np.random.default_rng(7)
    values = rng.normal(20, 2, size=(100, 100)).astype("float32")
    values[30:60, 35:65] = 100.0
    path = tmp_path / "Artsat_Cu_PPM_Grid.tif"
    _write_test_raster(
        path,
        width=100,
        height=100,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(450_000, 5_110_000, 10, 10),
        nodata=-9999.0,
        values=values,
        indexes=1,
    )
    aoi = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(450_000, 5_109_000, 451_000, 5_110_000)], crs=f"EPSG:{EPSG}"
    )

    out = geochem_grid.anomaly_polygons(path, aoi, target_epsg=EPSG)

    assert len(out) >= 1
    largest = out.sort_values("area_ha", ascending=False).iloc[0]
    assert largest["element"] == "Cu"
    assert largest["source_band"] == 1
    assert largest["threshold_ppm"] == pytest.approx(100.0)
    assert largest["area_ha"] == pytest.approx(9.0)
    assert "not ore proof" in largest["limitation"]


def test_geochemical_grid_uses_northwood_value_band_and_rejects_rgb():
    assert (
        geochem_grid.analytical_band(
            SimpleNamespace(driver="NWT_GRD", count=4, name="received.grd")
        )
        == 4
    )
    with pytest.raises(ValueError, match="rendered raster"):
        geochem_grid.analytical_band(SimpleNamespace(driver="GTiff", count=3, name="rendered.tif"))
