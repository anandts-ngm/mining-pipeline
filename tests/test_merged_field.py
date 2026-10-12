import json

import numpy as np
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.engine.workflows.merged_field import write_merged_field_derivatives
from tests.helpers.rasters import write_raster as _write_test_raster


def test_merged_derivatives_preserve_asymmetric_survey_mask_and_coordinates(tmp_path):
    source = tmp_path / "inputs"
    source.mkdir()
    transform = from_origin(500_000, 5_500_000, 10, 10)
    yy, xx = np.mgrid[:16, :16]
    values = (xx**2 + yy**2).astype("float32")
    values[:3, :5] = -9999
    valid = values != -9999
    _write_test_raster(
        source / "Test_Phase11_Magnetic_Merged_residual_tmi_v01.tif",
        width=16,
        height=16,
        count=1,
        dtype="float32",
        crs="EPSG:32649",
        transform=transform,
        nodata=-9999,
        values=values,
        indexes=1,
    )
    (source / "Test_Phase11_Magnetic_Campaign_Manifest_v01.json").write_text(
        json.dumps({"metrics": {}})
    )

    result = write_merged_field_derivatives(
        source, tmp_path / "outputs", data_prefix="Test", upward_heights_m=(25.0,)
    )

    assert result.grids
    for path in result.grids:
        with rasterio.open(path) as src:
            assert src.crs.to_epsg() == 32649
            assert src.transform == transform
            grid = src.read(1, masked=True)
            np.testing.assert_array_equal(~np.ma.getmaskarray(grid), valid)
            assert np.isfinite(grid.compressed()).all()
