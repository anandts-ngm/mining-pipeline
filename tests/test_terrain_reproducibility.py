"""Repeatability and physical invariants for terrain interpretation kernels."""

from __future__ import annotations

import numpy as np
import pytest
from rasterio.transform import from_origin

from mining_pipeline.core.lineaments import LineamentParams, extract_lineaments
from tests.helpers.rasters import write_raster as _write_test_raster


def _raster(path, values):
    _write_test_raster(
        path,
        count=1,
        height=values.shape[0],
        width=values.shape[1],
        dtype=values.dtype,
        nodata=-9999 if values.dtype.kind == "f" else None,
        crs="EPSG:32647",
        transform=from_origin(300000, 5100000, 12.5, 12.5),
        values=values,
        indexes=1,
    )
    return path


def _hillshades(tmp_path):
    rows, cols = np.mgrid[:200, :200]
    pattern = (abs(rows - cols) < 6) | (abs(rows + cols - 200) < 6) | ((rows // 30) % 2 == 0)
    values = np.full(rows.shape, 128, dtype="uint8")
    values[pattern] = 20
    return [_raster(tmp_path / f"hs_az{azimuth}.tif", values) for azimuth in (315, 45)]


def test_hough_repeats_the_same_geometries_and_records_an_explicit_seed(tmp_path):
    paths = _hillshades(tmp_path)
    runs = [extract_lineaments(paths) for _ in range(3)]
    assert len(runs[0]) > 0
    expected = sorted(runs[0].geometry.to_wkb())
    assert all(sorted(frame.geometry.to_wkb()) == expected for frame in runs[1:])
    assert all(frame["hough_seed"].eq(0).all() for frame in runs)
    assert all(frame["validation_status"].str.contains("Machine draft").all() for frame in runs)


def test_hough_seed_is_selectable_and_does_not_mutate_numpy_global_rng(tmp_path):
    paths = _hillshades(tmp_path)
    original = np.random.get_state()
    try:
        np.random.seed(318)
        before = np.random.get_state()
        first = extract_lineaments(paths, params=LineamentParams(hough_seed=721))
        second = extract_lineaments(paths, params=LineamentParams(hough_seed=721))
        after = np.random.get_state()
    finally:
        np.random.set_state(original)
    assert sorted(first.geometry.to_wkb()) == sorted(second.geometry.to_wkb())
    assert first["hough_seed"].eq(721).all()
    assert before[0] == after[0] and before[2:] == after[2:]
    np.testing.assert_array_equal(before[1], after[1])
    # NumPy integer scalars satisfy the runtime integral contract.
    other_seed = extract_lineaments(paths, params=LineamentParams(hough_seed=np.int64(0)))  # ty: ignore[invalid-argument-type]
    assert sorted(other_seed.geometry.to_wkb()) != sorted(first.geometry.to_wkb())


@pytest.mark.parametrize("value", [None, True, -1, 1.5, float("nan")])
def test_hough_rejects_unrecordable_or_invalid_seed(value):
    with pytest.raises(ValueError, match="seed"):
        LineamentParams(hough_seed=value)
