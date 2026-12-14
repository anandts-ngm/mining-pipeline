"""Unit tests for the DEM terrain-derivative math."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.terrain import dem, stack
from tests.helpers.rasters import write_raster


def test_slope_flat_is_zero():
    z = np.full((8, 8), 100.0)
    slope = dem.slope_degrees(z, 1.0, 1.0)
    assert np.allclose(slope, 0.0)


def test_slope_tilted_plane_is_45deg():
    # z increases by 1 per cell east -> gradient 1 -> 45 degrees
    z = np.tile(np.arange(12, dtype="float64"), (12, 1))
    slope = dem.slope_degrees(z, 1.0, 1.0)
    assert np.allclose(slope[3:9, 3:9], 45.0, atol=0.01)


def test_hillshade_range_and_shape():
    z = np.random.default_rng(0).random((16, 16)) * 50
    hs = dem.hillshade(z, 1.0, 1.0)
    assert hs.shape == (16, 16)
    assert hs.dtype == np.uint8
    assert hs.min() >= 0 and hs.max() <= 255


def test_aspect_flat_is_negative_one():
    z = np.full((6, 6), 7.0)
    aspect = dem.aspect_degrees(z, 1.0, 1.0)
    assert np.allclose(aspect, -1.0)


def test_tri_flat_is_zero_and_responds_to_relief():
    flat = np.full((8, 8), 5.0)
    assert np.allclose(dem.terrain_ruggedness_index(flat), 0.0)
    rough = np.random.default_rng(0).random((12, 12)) * 100
    tri = dem.terrain_ruggedness_index(rough)
    assert tri.dtype == np.float32 and tri[2:10, 2:10].max() > 0


def test_curvature_flat_is_zero():
    z = np.full((8, 8), 5.0)
    prof, plan = dem.curvature(z, 30.0, 30.0)
    assert prof.dtype == np.float32 and plan.dtype == np.float32
    assert np.allclose(prof, 0.0) and np.allclose(plan, 0.0)


def _quadratic(xres: float, yres: float, n: int = 9) -> np.ndarray:
    """z = 100 + 0.01x^2 + 0.02y^2 + 0.5x about the middle cell, north row first."""

    half = n // 2
    x = (np.arange(n) - half) * xres
    y = (half - np.arange(n)) * yres
    xx, yy = np.meshgrid(x, y)
    return 100.0 + 0.01 * xx**2 + 0.02 * yy**2 + 0.5 * xx


def test_curvature_on_square_cells_reads_the_surface_whatever_the_cell():
    """The same analytic surface sampled on 10 m and 30 m square cells gives one curvature at
    its middle: -0.02 profile and 0.04 plan per metre for this surface."""

    for cell in (10.0, 30.0):
        profile, plan = dem.curvature(_quadratic(cell, cell), cell, cell)
        assert float(profile[4, 4]) == pytest.approx(-0.02, rel=1e-4)
        assert float(plan[4, 4]) == pytest.approx(0.04, rel=1e-4)


@pytest.mark.parametrize(("xres", "yres"), [(10.0, 30.0), (30.0, 10.0)])
def test_curvature_refuses_cells_that_are_not_square(xres, yres):
    """DEM-03: the operator divides both axes by one mean cell, so a 10 x 30 m cell read the
    surface above as -0.005 and 0.09 per metre; it refuses such cells rather than skew them."""

    with pytest.raises(ValueError, match="square cells"):
        dem.curvature(_quadratic(xres, yres), xres, yres)


@pytest.mark.parametrize(
    ("key", "refused"),
    [("curvature_plan", True), ("tpi", True), ("lrm_50m", True), ("slope", False)],
)
def test_the_terrain_stack_refuses_metric_windows_on_cells_that_are_not_square(
    tmp_path, key, refused
):
    """Curvature and the relief windows read one cell size for both axes; slope, aspect and the
    hillshades use each axis's own and are made on any north-up grid."""

    from rasterio.transform import from_origin

    dem_path = write_raster(
        tmp_path / "dem.tif",
        _quadratic(10.0, 30.0, n=40).astype("float32"),
        dtype="float32",
        crs="EPSG:32647",
        transform=from_origin(300000.0, 5100000.0, 10.0, 30.0),
    )
    outs = {key: tmp_path / f"{key}.tif"}
    if refused:
        with pytest.raises(stack.TerrainStackError, match="square cells"):
            stack.write_terrain_stack(dem_path, outs, workers=1)
    else:
        assert len(stack.write_terrain_stack(dem_path, outs, workers=1)) == 1


def test_terrain_stack_remasks_nodata(tmp_path):
    """A DEM block flagged nodata must stay nodata on slope (float) and hillshade (uint8)."""
    import rasterio
    from rasterio.transform import from_origin

    sentinel = -9999.0
    size = 20
    z = np.fromfunction(lambda r, c: (r + c).astype("float64"), (size, size))
    # mask a 4x4 interior block (away from edges so it is not just a Horn artefact)
    z[8:12, 8:12] = sentinel
    masked_idx = np.zeros((size, size), dtype=bool)
    masked_idx[8:12, 8:12] = True

    dem_path = write_raster(
        tmp_path / "dem.tif",
        z,
        dtype="float32",
        crs="EPSG:32647",
        transform=from_origin(300000.0, 5100000.0, 30.0, 30.0),
        nodata=sentinel,
    )

    outs = {"slope": tmp_path / "slope.tif", "hillshade_315": tmp_path / "hillshade.tif"}
    written = stack.write_terrain_stack(dem_path, outs, workers=1)
    assert len(written) == 2

    for key in outs:
        with rasterio.open(outs[key]) as ds:
            band = ds.read(1, masked=True)
            assert band.mask[masked_idx].all(), f"{key} did not re-mask the nodata block"
            # valid data must survive elsewhere (the whole raster is not masked away)
            assert not band.mask.all()


def test_terrain_stack_refuses_a_grid_that_is_not_north_up(tmp_path):
    """The gradients take rows as pointing south; a south-up grid would light the wrong slopes."""
    import pytest
    from affine import Affine

    z = np.fromfunction(lambda r, c: (r + c).astype("float64"), (16, 16))
    south_up = write_raster(
        tmp_path / "south_up.tif",
        z,
        dtype="float32",
        crs="EPSG:32647",
        transform=Affine(30.0, 0.0, 300000.0, 0.0, 30.0, 5100000.0),
    )
    with pytest.raises(stack.TerrainStackError, match="north-up"):
        stack.write_terrain_stack(south_up, {"hillshade_315": tmp_path / "shade.tif"}, workers=1)
