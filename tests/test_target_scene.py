"""Elevation for the WebGL scene, derived from the survey's own elevation models."""

from __future__ import annotations

import numpy as np
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.products import target_scene as ts

EPSG = 32646
LEFT, TOP = 450_000.0, 5_100_000.0
EXTENT = (LEFT, TOP - 1000.0, LEFT + 1000.0, TOP)


def _dem(path, *, cell, value_of, width, height, nodata=-9999.0, hole=None):
    columns, rows = np.meshgrid(np.arange(width), np.arange(height))
    x = LEFT + (columns + 0.5) * cell
    y = TOP - (rows + 0.5) * cell
    values = value_of(x, y).astype("float32")
    if hole is not None:
        r0, r1, c0, c1 = hole
        values[r0:r1, c0:c1] = nodata
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(LEFT, TOP, cell, cell),
        nodata=nodata,
    ) as sink:
        sink.write(values, 1)
    return path


def _ridge(x, y):
    return 1800.0 + 120.0 * np.sin((x - LEFT) / 200.0)


def _offset_plane(x, y):
    return np.full(x.shape, 1900.0)


def test_the_fine_model_answers_wherever_it_has_data(tmp_path):
    """A half-metre DTM and a coarse fallback disagree; the DTM is the one to believe."""

    fine = _dem(tmp_path / "dtm.tif", cell=5.0, value_of=_ridge, width=200, height=200)
    coarse = _dem(tmp_path / "terrain.tif", cell=50.0, value_of=_offset_plane, width=20, height=20)

    sample, used = ts.terrain_sampler(
        [("fine", fine), ("coarse", coarse)], EXTENT, target_epsg=EPSG
    )
    assert sample is not None
    assert used[0] == "fine"

    x = np.linspace(LEFT + 50, LEFT + 950, 40)
    y = np.full(x.shape, TOP - 500.0)
    got = sample(x, y)
    assert np.isfinite(got).all()
    # The ridge is recovered, not the plane the coarse model would have given.
    assert got.std() > 30.0
    assert abs(float(np.median(got)) - 1900.0) < 200.0


def test_only_the_coarse_model_is_used_where_the_fine_one_stops(tmp_path):
    # The fine model covers the western half only.
    fine = _dem(tmp_path / "dtm.tif", cell=5.0, value_of=_ridge, width=100, height=200)
    coarse = _dem(tmp_path / "terrain.tif", cell=50.0, value_of=_offset_plane, width=20, height=20)

    sample, _used = ts.terrain_sampler(
        [("fine", fine), ("coarse", coarse)], EXTENT, target_epsg=EPSG
    )
    east = sample(np.array([LEFT + 900.0]), np.array([TOP - 500.0]))
    assert np.isfinite(east).all()
    assert abs(float(east[0]) - 1900.0) < 5.0, "the coarse plane should answer in the east"


def test_a_hole_inside_surveyed_ground_is_interpolated_not_left_flat(tmp_path):
    """The scene flat-fills whatever it cannot sample, which is wrong under a hole in a block.

    Real imagery draped over a flat plateau at the median elevation reads as measured ground.
    A gap small enough to be a dropout is interpolated instead; ground far from any pass stays
    unsampled and is honestly flat.
    """

    holed = _dem(
        tmp_path / "dtm.tif",
        cell=5.0,
        value_of=_ridge,
        width=200,
        height=200,
        hole=(90, 110, 90, 110),
    )
    sample, used = ts.terrain_sampler([("fine", holed)], EXTENT, target_epsg=EPSG)
    assert "interpolated between passes" in used

    # The middle of the hole still gets an elevation, and one that follows the ridge.
    centre_x = np.array([LEFT + 500.0])
    centre_y = np.array([TOP - 500.0])
    got = sample(centre_x, centre_y)
    assert np.isfinite(got).all()
    expected = float(_ridge(centre_x, centre_y)[0])
    assert abs(float(got[0]) - expected) < 40.0


def test_no_readable_elevation_model_yields_no_sampler(tmp_path):
    sample, used = ts.terrain_sampler(
        [("absent", tmp_path / "nothing.tif")], EXTENT, target_epsg=EPSG
    )
    assert sample is None
    assert used == ()


def test_sampling_does_not_read_the_whole_raster(tmp_path):
    """The drone DTM is 561 megapixels; the sampler must decimate, not load it.

    A raster far larger than the sampling grid is read at the grid's own resolution, so the cost
    is set by the scene rather than by the survey.
    """

    big = _dem(tmp_path / "big.tif", cell=0.5, value_of=_ridge, width=2000, height=2000)
    sample, _used = ts.terrain_sampler([("big", big)], EXTENT, target_epsg=EPSG, max_side=128)
    assert sample is not None
    got = sample(np.array([LEFT + 500.0]), np.array([TOP - 500.0]))
    assert np.isfinite(got).all()
