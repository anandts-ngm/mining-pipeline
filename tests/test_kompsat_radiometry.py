from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.remote_sensing import kompsat


def _stack(path: Path, *, calibrated: bool, shifted: bool = False) -> Path:
    values = np.full((4, 16, 16), 100, dtype="uint16")
    values[3] = 200
    values[:, 0, 0] = 65535
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=16,
        width=16,
        count=4,
        dtype="uint16",
        crs="EPSG:32647",
        transform=from_origin(300000 + int(shifted) * 4, 5100000, 4, 4),
        nodata=65535,
    ) as dataset:
        dataset.write(values)
        if calibrated:
            dataset.scales = (0.001, 0.001, 0.002, 0.001)
            dataset.offsets = (0.0, 0.0, 0.1, 0.1)
            for band in range(1, 5):
                dataset.set_band_unit(band, "1")
                dataset.update_tags(
                    band,
                    quantity="toa_reflectance",
                    calibration_reference="synthetic analytical fixture",
                )
    return path


def test_uncalibrated_digital_numbers_cannot_be_emitted_as_ndvi(tmp_path: Path) -> None:
    source = _stack(tmp_path / "dn.tif", calibrated=False)
    with pytest.raises(kompsat.KompsatProcessingError, match="reflectance"):
        kompsat._write_ndvi(source, tmp_path / "ndvi.tif")


def test_ndvi_uses_band_specific_gain_offset_and_preserves_source_mask(tmp_path: Path) -> None:
    source = _stack(tmp_path / "reflectance.tif", calibrated=True)
    result = tmp_path / "ndvi.tif"
    low, high = kompsat._write_ndvi(source, result)
    # Red=100*.002+.1=.3, NIR=200*.001+.1=.3: the physical ratio is zero.
    assert low == pytest.approx(0.0, abs=1e-6)
    assert high == pytest.approx(0.0, abs=1e-6)
    with rasterio.open(result) as dataset:
        assert dataset.read_masks(1)[0, 0] == 0
        assert dataset.read(1)[1, 1] == pytest.approx(0.0, abs=1e-6)
        assert dataset.tags(1)["quantity"] == "ndvi"
        assert dataset.tags(1)["radiometric_basis"] == "toa_reflectance"


def test_exposure_screen_rejects_raw_dn_and_misaligned_grids(tmp_path: Path) -> None:
    calibrated = _stack(tmp_path / "reflectance.tif", calibrated=True)
    ndvi = tmp_path / "ndvi.tif"
    kompsat._write_ndvi(calibrated, ndvi)
    raw = _stack(tmp_path / "raw.tif", calibrated=False)
    with pytest.raises(kompsat.KompsatProcessingError, match="reflectance"):
        kompsat._draft_outcrop_polygons(ndvi, raw)
    shifted = _stack(tmp_path / "shifted.tif", calibrated=True, shifted=True)
    with pytest.raises(kompsat.KompsatProcessingError, match="different grids"):
        kompsat._draft_outcrop_polygons(ndvi, shifted)


def test_unavailable_ndvi_preserves_grid_with_explicit_empty_diagnostic(tmp_path: Path) -> None:
    source = _stack(tmp_path / "raw.tif", calibrated=False)
    result = tmp_path / "unavailable.tif"
    assert kompsat._write_ndvi(
        source, result, unavailable_reason="Missing reflectance calibration"
    ) == (None, None)
    with rasterio.open(result) as dataset:
        assert not dataset.read_masks(1).any()
        assert dataset.crs.to_epsg() == 32647
        assert dataset.tags(1)["qualification"] == "unavailable"
        assert dataset.tags(1)["limitation"] == "Missing reflectance calibration"
    with pytest.raises(kompsat.KompsatProcessingError, match="qualified reflectance"):
        kompsat._draft_outcrop_polygons(result, source)
