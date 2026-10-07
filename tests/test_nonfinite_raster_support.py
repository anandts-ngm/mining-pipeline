"""Nonfinite received values cannot become valid scientific raster support."""

import hashlib

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.core.spatial.crs import reproject_clip_cog
from mining_pipeline.core.spatial.raster_writers import write_masked


@pytest.mark.parametrize("nodata", [-9999.0, None])
def test_clipped_cog_masks_nonfinite_values_and_preserves_measured_zero(tmp_path, nodata):
    source = tmp_path / "received.tif"
    values = np.array([[0.0, 3.5, np.nan], [np.inf, -np.inf, 7.0]], dtype="float32")
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=3,
        height=2,
        count=1,
        dtype="float32",
        crs="EPSG:32649",
        transform=from_origin(500000, 5400000, 10, 10),
        nodata=nodata,
    ) as dataset:
        dataset.write(values, 1)
        dataset.set_band_unit(1, "1")
        dataset.update_tags(source_observation="received spectral ratio")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(500000, 5399980, 500030, 5400000)], crs=32649
    )
    output, clipped = reproject_clip_cog(source, tmp_path / "support.tif", boundary, dst_epsg=32649)
    assert clipped and output is not None
    with rasterio.open(output) as dataset:
        published = dataset.read(1, masked=True)
        np.testing.assert_array_equal(
            np.ma.getmaskarray(published), [[False, False, True], [True, True, False]]
        )
        np.testing.assert_array_equal(published.compressed(), [0.0, 3.5, 7.0])
        assert dataset.units == ("1",)
        assert dataset.tags()["source_observation"] == "received spectral ratio"
        assert dataset.tags(ns="IMAGE_STRUCTURE")["LAYOUT"] == "COG"
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_multiband_clipped_cog_preserves_each_bands_finite_support(tmp_path):
    source = tmp_path / "received_multiband.tif"
    values = np.array([[[0.0, np.nan], [3.5, 7.0]], [[2.0, 4.0], [np.inf, 0.0]]], dtype="float32")
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=2,
        height=2,
        count=2,
        dtype="float32",
        crs="EPSG:32649",
        transform=from_origin(500000, 5400000, 10, 10),
    ) as dataset:
        dataset.write(values)
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(500000, 5399980, 500020, 5400000)], crs=32649
    )
    output, _ = reproject_clip_cog(
        source, tmp_path / "multiband.tif", boundary, dst_epsg=32649, nodata_fallback=-9999
    )
    with rasterio.open(output) as dataset:
        actual = dataset.read(masked=True)
        np.testing.assert_array_equal(
            actual.mask, [[[False, True], [False, False]], [[False, False], [True, False]]]
        )
        np.testing.assert_array_equal(actual[0].compressed(), [0.0, 3.5, 7.0])
        np.testing.assert_array_equal(actual[1].compressed(), [2.0, 4.0, 0.0])


@pytest.mark.parametrize("windowed", [True, False])
def test_writer_rejects_band_specific_holes_after_shared_mask_creation(tmp_path, windowed):
    from rasterio.windows import Window

    path = tmp_path / "existing_shared_mask.tif"
    original = np.ones((2, 2, 2), dtype="float32")
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=2,
        height=2,
        count=2,
        dtype="float32",
        crs="EPSG:32649",
        transform=from_origin(500000, 5400000, 10, 10),
        nodata=-9999,
    ) as dataset:
        write_masked(dataset, np.ma.array(original, mask=False))
        values = original[:, :1].copy() if windowed else original.copy()
        values[0, 0, 0] = np.nan
        with pytest.raises(ValueError, match="without an existing shared mask"):
            write_masked(
                dataset,
                np.ma.array(values, mask=False),
                window=Window.from_slices((0, 1), (0, 2)) if windowed else None,
            )
    with rasterio.open(path) as dataset:
        np.testing.assert_array_equal(dataset.read(), original)
        assert not np.ma.getmaskarray(dataset.read(masked=True)).any()


def test_per_band_nodata_cannot_discard_a_valid_measurement(tmp_path):
    with rasterio.open(
        tmp_path / "zero_nodata.tif",
        "w",
        driver="GTiff",
        width=2,
        height=1,
        count=2,
        dtype="float32",
        crs="EPSG:32649",
        transform=from_origin(500000, 5400000, 10, 10),
        nodata=0,
    ) as dataset:
        values = np.ma.array([[[0.0, 2.0]], [[np.nan, 3.0]]], mask=False)
        with pytest.raises(ValueError, match="discard valid measurements"):
            write_masked(dataset, values)
