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


def test_on_a_known_plane_the_drill_calculation_s_terrain_misreads_its_slope_and_height(tmp_path):
    """TRN-02 (audit of 13cc647d), the controlled analytic surface: a 17 degree plane rising
    east, stored at 30 m cells. The drill calculation reads its terrain from the cell holding
    each point (``collar_sites.extent_terrain``), so its collar slopes, read across the 25 m
    baseline, spread from flat to steeper than the plane, and heights along a line step a cell at
    a time. The same surface read bilinearly (``read_bilinear``) gives the plane's slope at every
    site and its height at every point between the outer centres. This holds the defect the
    backlog records, not a fix: a cell-by-cell read stays the calculation's method until a
    bilinear read is compared with surveyed ground and approved, and this test changes with it."""

    import math

    from mining_pipeline.core.drilling.collar_sites import extent_terrain
    from mining_pipeline.core.drilling.planning import collar_slopes
    from mining_pipeline.core.terrain.terrain_sampling import read_bilinear

    cell, cells, rise = 30.0, 100, math.tan(math.radians(17.0))
    centres = (np.arange(cells) + 0.5) * cell
    path = tmp_path / "plane.tif"
    _write_test_raster(
        path, np.tile(rise * centres, (cells, 1)), crs="EPSG:32647",
        transform=from_origin(0, cells * cell, cell, cell),
    )  # fmt: skip
    cellwise = extent_terrain({"terrain": path, "epsg": 32647}, lambda named: named)
    smooth = read_bilinear(cellwise)
    rng = np.random.default_rng(0)
    east, north = rng.uniform(600, 2400, 300), rng.uniform(600, 2400, 300)

    np.testing.assert_allclose(collar_slopes(smooth, east, north), 17.0, atol=0.01)
    along = np.arange(1000.0, 1300.01, 1.0)
    level = np.full(along.shape, 1500.0)
    np.testing.assert_allclose(smooth(along, level), rise * along, atol=1e-6)

    read = collar_slopes(cellwise, east, north)
    assert read.min() < 1.0 and read.max() > 19.0
    steps = np.diff(cellwise(along, level))
    assert set(np.round(steps, 6)) == {0.0, round(rise * cell, 6)}
