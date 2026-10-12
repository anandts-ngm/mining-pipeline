"""Shared fixtures preserve explicitly requested raster geometry and metadata."""

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from tests.helpers.rasters import write_raster


def test_explicit_shape_and_partial_band_write_preserve_rasterio_semantics(tmp_path):
    values = np.array([[1, 2], [3, 4]], dtype="int16")
    transform = from_origin(500_000, 5_400_000, 10, 20)
    path = write_raster(
        str(tmp_path / "nested" / "partial.tif"),
        values,
        crs=32649,
        transform=transform,
        width=4,
        height=4,
        count=3,
        indexes=2,
        dtype="float32",
        nodata=-9999,
    )
    with rasterio.open(path) as dataset:
        assert dataset.shape == (4, 4) and dataset.count == 3
        assert dataset.transform == transform
        assert tuple(dataset.bounds) == (500_000, 5_399_920, 500_040, 5_400_000)
        np.testing.assert_array_equal(dataset.read(2), values.repeat(2, axis=0).repeat(2, axis=1))
        assert np.all(dataset.read(1) == 0) and np.all(dataset.read(3) == 0)
        assert dataset.nodata == -9999
        assert dataset.dtypes == ("float32",) * 3
        assert dataset.units == (None,) * 3
        assert dataset.descriptions == (None,) * 3


def test_shared_writer_retains_mask_calibration_and_band_identity(tmp_path):
    values = np.array([[0, 2], [4, 6]], dtype="uint16")
    mask = np.array([[0, 255], [255, 255]], dtype="uint8")
    path = write_raster(
        tmp_path / "calibrated.tif",
        values,
        crs=32649,
        transform=from_origin(500_000, 5_400_000, 10, 10),
        mask=mask,
        scales=(0.5,),
        offsets=(900,),
        units="m",
        descriptions=("Elevation codes",),
        tags={"vertical_datum": "reported datum"},
        band_tags={1: {"quantity": "elevation"}},
    )
    with rasterio.open(path) as dataset:
        np.testing.assert_array_equal(dataset.read(1), values)
        np.testing.assert_array_equal(dataset.read_masks(1), mask)
        assert dataset.nodata is None
        assert dataset.scales == pytest.approx((0.5,))
        assert dataset.offsets == pytest.approx((900,))
        assert dataset.units == ("m",)
        assert dataset.descriptions == ("Elevation codes",)
        assert dataset.tags()["vertical_datum"] == "reported datum"
        assert dataset.tags(1)["quantity"] == "elevation"
