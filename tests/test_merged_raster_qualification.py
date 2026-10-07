"""Standalone merged magnetic grids retain their qualified decision use."""

import numpy as np
import rasterio
from affine import Affine

from mining_pipeline.products.magnetic_atlas import write_merged_raster


def test_merged_cog_preserves_diagnostic_qualification_and_physical_values(tmp_path):
    transform = Affine(25, 0, 685_000, 0, -25, 5_453_000)
    field = np.array([[0.0, -12.5, np.nan], [8.0, 25.0, 40.0]])
    output = write_merged_raster(
        tmp_path,
        "Test",
        32649,
        {
            "field": field,
            "transform": transform,
            "metrics": {"merged_observations": 100, "unrelated_metric": 500},
        },
    )

    with rasterio.open(output) as dataset:
        tags = dataset.tags()
        assert tags.get("campaign_status") == "PROVISIONAL_NON_SCORING"
        assert tags.get("target_scoring_allowed") == "false"
        assert tags.get("decision_use") == "diagnostic_only"
        assert "not independently qualified" in tags.get("decision_basis", "")
        assert tags["units"] == "nT"
        assert tags["merged_observations"] == "100"
        assert "unrelated_metric" not in tags
        assert dataset.crs.to_epsg() == 32649
        assert dataset.transform == transform
        assert dataset.nodata == -9999
        values = dataset.read(1, masked=True)
        np.testing.assert_array_equal(values.mask, [[False, False, False], [False, False, True]])
        np.testing.assert_array_equal(values.compressed(), [8, 25, 40, 0, -12.5])
