from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.spatial.vrt_mosaic import build_vrt_mosaic


@pytest.mark.parametrize("nodata", [None, 0, 255])
def test_explicit_mask_overrides_data_nodata_and_preserves_overlapping_pixels(tmp_path, nodata):
    sources: list[Path] = []
    expected = np.full((3, 32, 32), 255, dtype="uint8")
    expected[:, :, 16:] = 0
    for name, value, start, stop in (("white", 255, 0, 16), ("black", 0, 16, 32)):
        path = tmp_path / f"{name}.tif"
        mask = np.zeros((32, 32), dtype="uint8")
        mask[:, start:stop] = 255
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            width=32,
            height=32,
            count=3,
            dtype="uint8",
            crs="EPSG:32647",
            transform=from_origin(314000, 5096000, 1, 1),
            nodata=nodata,
        ) as writer:
            writer.write(np.full((3, 32, 32), value, dtype="uint8"))
            writer.write_mask(mask)
        sources.append(path)
    destination = tmp_path / "mosaic.vrt"
    assert build_vrt_mosaic(tuple(sources), destination) is not None
    with rasterio.open(destination) as reader:
        np.testing.assert_array_equal(reader.dataset_mask(), np.full((32, 32), 255))
        np.testing.assert_array_equal(reader.read(), expected)


def test_explicit_mask_preserves_holes_with_nodata_255(tmp_path):
    source = tmp_path / "source.tif"
    mask = np.full((16, 16), 255, dtype="uint8")
    mask[:8, :8] = 0
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=16,
        height=16,
        count=3,
        dtype="uint8",
        crs="EPSG:32647",
        transform=from_origin(314000, 5096000, 1, 1),
        nodata=255,
    ) as writer:
        writer.write(np.full((3, 16, 16), 180, dtype="uint8"))
        writer.write_mask(mask)
    destination = tmp_path / "mosaic.vrt"
    build_vrt_mosaic((source,), destination)
    with rasterio.open(destination) as reader:
        np.testing.assert_array_equal(reader.dataset_mask(), mask)
