from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.remote_sensing import sentinel


@pytest.mark.parametrize("classification", [2, 12, 200])
def test_dark_cast_shadow_and_unknown_scl_cannot_vote_in_geological_indices(
    classification: int,
) -> None:
    arrays = {band: np.full((1, 2), 0.2, dtype="float32") for band in sentinel.SPECTRAL_BANDS}
    arrays["SCL"] = np.array([[5, classification]], dtype="uint8")
    products, _ = sentinel._build_products(arrays, np.ones((1, 2), dtype=bool))
    assert products["UsablePixelMask"][0][0, 0] == 1
    for name in sentinel.GEOLOGICAL_INDEX_PRODUCTS:
        values = products[name][0]
        assert np.isnan(values[..., 0, 1]).all()
        assert np.isfinite(values[..., 0, 0]).all()
