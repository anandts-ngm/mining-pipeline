"""Nonfinite received values cannot become valid scientific raster support."""

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.spatial.raster_writers import write_masked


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
