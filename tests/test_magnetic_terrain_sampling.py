import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.magnetics.processing import _sample_raster


@pytest.mark.parametrize(
    "target_crs",
    [32649, 4326, "+proj=tmerc +lon_0=111 +lat_0=0 +x_0=500123 +k=0.9996 +datum=WGS84 +units=m"],
)
def test_terrain_sampling_preserves_valid_zero_and_rejects_masks_and_outside(tmp_path, target_crs):
    reproject = target_crs != 32649
    path = tmp_path / "terrain.tif"
    transform = from_origin(500_000, 5_500_000, 10, 10)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=2,
        height=2,
        count=1,
        dtype="float64",
        crs="EPSG:32649",
        transform=transform,
    ) as dst:
        dst.write(np.array([[0.0, 125.0], [150.0, 175.0]]), 1)
        dst.write_mask(np.array([[255, 0], [255, 255]], dtype="uint8"))
    points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=gpd.points_from_xy(
            [500_005, 500_015, 500_005, 499_995, 500_025 if reproject else 500_020, 500_005],
            [
                5_499_995,
                5_499_995,
                5_499_985,
                5_499_995,
                5_499_995,
                5_499_975 if reproject else 5_499_980,
            ],
        ),
        crs=32649,
    )
    if reproject:
        points = points.to_crs(target_crs)

    np.testing.assert_allclose(
        _sample_raster(path, points), [0.0, np.nan, 150.0, np.nan, np.nan, np.nan], equal_nan=True
    )


def test_terrain_sampling_does_not_expand_the_nodata_sentinel(tmp_path):
    path = tmp_path / "terrain.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=2,
        height=1,
        count=1,
        dtype="float64",
        crs="EPSG:32649",
        transform=from_origin(500_000, 5_500_000, 10, 10),
        nodata=-9999.0,
    ) as dst:
        dst.write(np.array([[-9999.0, -9998.99]]), 1)
    points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=gpd.points_from_xy([500_005, 500_015], [5_499_995, 5_499_995]),
        crs=32649,
    )
    np.testing.assert_allclose(_sample_raster(path, points), [np.nan, -9998.99], equal_nan=True)
