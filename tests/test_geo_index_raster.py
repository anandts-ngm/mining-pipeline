"""Single-band index and class rasters keep their NoData contract when written as COGs."""

from __future__ import annotations

import numpy as np
import pytest
import rasterio
from affine import Affine
from rasterio.crs import CRS  # ty: ignore[unresolved-import]

from mining_pipeline.core.spatial import raster_writers
from tests.helpers.rasters import is_cog


def _profile(shape):
    return {
        "crs": CRS.from_epsg(32647),
        "transform": Affine(30.0, 0, 300000, 0, -30.0, 5100000),
        "height": shape[0],
        "width": shape[1],
    }


def test_float_indices_map_nan_to_nodata_and_uint8_classes_keep_their_own(tmp_path):
    values = np.full((8, 8), 1.5, dtype="float32")
    values[0, 0] = np.nan
    index = raster_writers.write_index_raster(
        values, _profile(values.shape), tmp_path / "idx.tif", unit="ratio", description="B02/B01"
    )
    with rasterio.open(index) as dataset:
        assert dataset.nodata == raster_writers.FLOAT_NODATA
        assert dataset.read(1)[0, 0] == raster_writers.FLOAT_NODATA
        assert dataset.read(1)[1, 1] == pytest.approx(1.5)
        assert dataset.units == ("ratio",)
        assert dataset.descriptions == ("B02/B01",)
    assert is_cog(index)
    assert not (tmp_path / "idx.tmp.tif").exists()

    classes = np.zeros((8, 8), dtype="uint8")
    classes[0, 0] = raster_writers.UINT8_NODATA
    written = raster_writers.write_index_raster(
        classes, _profile(classes.shape), tmp_path / "c.tif"
    )
    with rasterio.open(written) as dataset:
        assert dataset.nodata == raster_writers.UINT8_NODATA
        assert dataset.dtypes[0] == "uint8"
