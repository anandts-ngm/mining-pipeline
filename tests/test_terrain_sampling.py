import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.terrain.terrain_sampling import RasterTerrain
from tests.helpers.rasters import write_raster as _write_test_raster


@pytest.mark.parametrize("cache_bytes", [1, 1024 * 1024])
def test_terrain_matches_rasterio_and_preserves_masks_and_outside(tmp_path, cache_bytes):
    path = tmp_path / "terrain.tif"
    values = np.arange(360 * 400, dtype="float32").reshape(360, 400)
    mask = np.full(values.shape, 255, "uint8")
    mask[150:160, 200:210] = 0
    _write_test_raster(
        path, values, crs="EPSG:32649", transform=from_origin(500000, 5100000, 10, 10), mask=mask
    )
    rng = np.random.default_rng(413)
    x = np.r_[rng.uniform(500000, 504000, 1000), 502055, 499995, np.nan]
    y = np.r_[rng.uniform(5096400, 5100000, 1000), 5098445, 5100005, 5100000]
    terrain = RasterTerrain(path, epsg=32649, fallback=np.nan, offset=17, cache_bytes=cache_bytes)
    actual = terrain(x, y)
    with rasterio.open(path) as ds:
        expected = (
            np.array(
                [
                    v.filled(np.nan)[0]
                    for v in ds.sample(zip(x[:1001], y[:1001], strict=True), masked=True)
                ]
            )
            + 17
        )
    np.testing.assert_allclose(actual[:1001], expected, equal_nan=True)
    assert np.isnan(actual[-3:]).all()
    assert terrain.resolution_m == 10


def test_terrain_transforms_input_coordinates(tmp_path):
    from pyproj import Transformer

    path = tmp_path / "terrain.tif"
    _write_test_raster(
        path,
        count=1,
        height=3,
        width=3,
        dtype="float32",
        crs="EPSG:32649",
        transform=from_origin(500000, 5100000, 10, 10),
        values=np.arange(9, dtype="float32").reshape(3, 3),
        indexes=1,
    )
    x, y = Transformer.from_crs(32649, 32648, always_xy=True).transform(500015, 5099985)
    assert RasterTerrain(path, epsg=32648, fallback=np.nan)([x], [y])[0] == 4


@pytest.mark.parametrize("cache_bytes", [1, 1024 * 1024])
def test_bilinear_terrain_is_continuous_between_cell_centres(tmp_path, cache_bytes):
    path = tmp_path / "terrain.tif"
    values = np.add.outer(np.arange(4.0) * 3.0, np.arange(5.0) * 2.0).astype("float32")
    mask = np.full(values.shape, 255, "uint8")
    mask[3, 4] = 0
    _write_test_raster(
        path, values, crs="EPSG:32649", transform=from_origin(500000, 5100000, 10, 10), mask=mask
    )
    nearest = RasterTerrain(path, epsg=32649, fallback=np.nan, cache_bytes=cache_bytes)
    smooth = RasterTerrain(
        path, epsg=32649, fallback=np.nan, offset=5, cache_bytes=cache_bytes, bilinear=True
    )
    # Along the second row of centres, eastward across three cell edges: the cell values step
    # by 2 at each edge, the bilinear surface rises 0.2 per metre between the centres.
    x = np.arange(500005.0, 500035.01, 2.5)
    y = np.full(x.shape, 5099985.0)
    np.testing.assert_allclose(smooth(x, y), 3.0 + (x - 500005.0) * 0.2 + 5)
    assert set(np.diff(nearest(x, y))) == {0.0, 2.0}
    # Centres keep their own value; outside the outer centres the edge row or column holds.
    np.testing.assert_allclose(smooth([500025.0], [5099975.0]), [values[2, 2] + 5])
    np.testing.assert_allclose(smooth([500001.0], [5099999.0]), [values[0, 0] + 5])
    # A point between centres one of which is masked keeps its own cell's value.
    np.testing.assert_allclose(smooth([500038.0], [5099968.0]), [values[3, 3] + 5])
    assert np.isnan(smooth([500045.0], [5099965.0]))[0]
