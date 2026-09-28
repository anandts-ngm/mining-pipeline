import base64
import io

import numpy as np
import pytest
import rasterio
from affine import Affine
from PIL import Image

from mining_pipeline.products import color_ramps
from mining_pipeline.products.scene_surfaces import raster_surface


def test_raster_scene_surface_preserves_mask_extent_units_and_colour_scale(tmp_path):
    source = tmp_path / "rtp.tif"
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=3,
        height=1,
        count=1,
        dtype="float32",
        crs="EPSG:32646",
        transform=Affine(10, 0, 450000, 0, -10, 5100000),
        nodata=-9999,
    ) as dataset:
        dataset.write(np.array([[[-100, 100, -9999]]], dtype="float32"))
    surface = raster_surface(
        source, name="RTP", epsg=32646, minimum=-100, maximum=100, units="nT", ramp="diverging"
    )
    image = np.asarray(Image.open(io.BytesIO(base64.b64decode(surface["image"].split(",")[1]))))
    assert surface["extent"] == [450000, 5099990, 450030, 5100000]
    np.testing.assert_array_equal(image[0, :2, :3], color_ramps.lut("diverging")[[0, 255]])
    np.testing.assert_array_equal(image[0, :, 3], [255, 255, 0])
    assert surface["legend"]["units"] == "nT"
    assert surface["legend"]["minimum"] == -100
    assert surface["legend"]["maximum"] == 100
    with pytest.raises(ValueError, match="same CRS"):
        raster_surface(source, name="RTP", epsg=32649, minimum=-100, maximum=100, units="nT")
    with pytest.raises(ValueError, match="increasing"):
        raster_surface(source, name="RTP", epsg=32646, minimum=0, maximum=0, units="nT")
