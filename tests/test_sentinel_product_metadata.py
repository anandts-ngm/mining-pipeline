from __future__ import annotations

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.remote_sensing import sentinel


@pytest.mark.parametrize("binary", [False, True])
def test_sentinel_cogs_retain_dimensionless_units_and_source_metadata(tmp_path, binary):
    output = tmp_path / "product.tif"
    sentinel._write_product(
        output,
        np.ones((2, 2), dtype="float32"),
        ("Source reflectance ratio" if not binary else "Usable QA",),
        binary=binary,
        transform=from_origin(600000, 5100000, 10, 10),
        epsg=32649,
        quality_mask_applied=not binary,
        metadata={
            "source_archive_sha256": "a" * 64,
            "quantity": "quality_flags" if binary else "spectral_index",
        },
    )
    with rasterio.open(output) as dataset:
        assert dataset.units == ("1",)
        assert dataset.tags(ns="IMAGE_STRUCTURE")["LAYOUT"] == "COG"
        assert dataset.read(1)[0, 0] == 1
        assert dataset.tags()["source_archive_sha256"] == "a" * 64
        assert dataset.tags()["quantity"] == ("quality_flags" if binary else "spectral_index")
