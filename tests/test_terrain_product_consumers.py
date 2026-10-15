"""Shared terrain identities select renderers and slope support without filename authority."""

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.products.geology_synthesis import phase02_raster_support
from tests.helpers.rasters import write_raster
from tests.helpers.terrain import terrain_products


def _retired(directory):
    path = directory / "ALOS-PALSAR_DEM_12p5m_SlopeDeg.tif"
    write_raster(
        path,
        np.full((4, 4), 80, dtype="float32"),
        crs=32647,
        transform=from_origin(300000, 5100000, 30, 30),
        units="degree",
    )
    return path


def test_shared_support_selects_current_family_and_preserves_original_archives(tmp_path):
    current = terrain_products(tmp_path)
    alternative = terrain_products(tmp_path, product_id="ALOS_AW3D30", prefix="alternative")
    retired = _retired(tmp_path)
    support = phase02_raster_support([retired, *alternative, *current])
    assert {item[0] for item in support} == set(current)
    assert {item[3] for item in support} == {"elevation", "slope_angle", "hillshade_intensity"}
    assert all("COPERNICUS_GLO30" in item[1] for item in support)
    assert retired.is_file()
    with rasterio.open(current[1], "r+") as dataset:
        dataset.write(np.full((4, 4), 80, dtype="float32"), 1)
    with pytest.raises(ValueError, match="payload"):
        phase02_raster_support(current)
