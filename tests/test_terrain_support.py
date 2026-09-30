"""Terrain values require observed support, independently of processing windows."""

from __future__ import annotations

import math

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point

from mining_pipeline.core import lineaments
from mining_pipeline.core.terrain import dem, drone_survey


def _raster(path, values, *, valid=None, block=16):
    values = np.asarray(values)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=values.shape[0],
        width=values.shape[1],
        count=1,
        dtype=values.dtype,
        crs=32649,
        transform=from_origin(500000, 5500000, 1, 1),
        tiled=True,
        blockxsize=block,
        blockysize=block,
    ) as writer:
        writer.write(values, 1)
        writer.set_band_unit(1, "m")
        if valid is not None:
            writer.write_mask(valid.astype("uint8") * 255)
    return path


def _support(valid, radius):
    result = np.zeros(valid.shape, dtype=bool)
    for row in range(radius, valid.shape[0] - radius):
        for col in range(radius, valid.shape[1] - radius):
            result[row, col] = all(
                bool(valid[r, c])
                for r in range(row - radius, row + radius + 1)
                for c in range(col - radius, col + radius + 1)
            )
    return result


def _plane():
    rows, cols = np.mgrid[:48, :64]
    values = 1000.0 + 0.1 * cols + 0.2 * rows
    valid = (rows + cols) > 12
    valid[20:24, 30:34] = False
    return values, valid


def test_local_operators_require_full_observed_footprint():
    values, valid = _plane()
    source = np.ma.array(values, mask=~valid)
    expected_support = _support(valid, 1)
    expected = {
        "slope": math.degrees(math.atan(math.hypot(0.1, 0.2))),
        "aspect": math.degrees(math.atan2(-0.1, 0.2)) % 360,
        "tri": math.sqrt(6 * (0.1**2 + 0.2**2)),
        "roughness": 0.6,
        "profile": 0.0,
        "plan": 0.0,
    }
    profile, plan = dem.curvature(source, 1, 1)
    arrays = {
        "slope": dem.slope_degrees(source, 1, 1),
        "aspect": dem.aspect_degrees(source, 1, 1),
        "tri": dem.terrain_ruggedness_index(source),
        "roughness": dem.roughness(source),
        "profile": profile,
        "plan": plan,
    }
    for name, array in arrays.items():
        band = np.ma.masked_invalid(array)
        np.testing.assert_array_equal(~np.ma.getmaskarray(band), expected_support, err_msg=name)
        np.testing.assert_allclose(band.compressed(), expected[name], atol=2e-5, err_msg=name)


@pytest.mark.parametrize("radius", [1, 2, 5])
def test_relief_uses_its_own_complete_neighborhood(radius):
    rows, cols = np.mgrid[:25, :31]
    values = (1000 + cols**2 + 2 * rows**2 + 5 * cols + 3 * rows).astype(float)
    values[10:12, 14:16] = np.nan
    actual = np.ma.masked_invalid(dem.local_relief(values, radius))
    valid = _support(np.isfinite(values), radius)
    np.testing.assert_array_equal(~np.ma.getmaskarray(actual), valid)
    # For a symmetric square, mean(i^2) = r(r+1)/3; linear terms cancel.
    np.testing.assert_allclose(actual.compressed(), -radius * (radius + 1), atol=1e-5)
    for row, col in zip(*np.where(valid), strict=True):
        expected = (
            values[row, col]
            - values[row - radius : row + radius + 1, col - radius : col + radius + 1].mean()
        )
        assert actual[row, col] == pytest.approx(expected, abs=1e-5)


def test_curvature_of_quadratic_surface_with_missing_neighbors():
    rows, cols = np.mgrid[:19, :23]
    values = (cols**2 + 2 * rows**2 + 5 * cols + 3 * rows).astype(float)
    values[8, 10] = np.inf
    valid = _support(np.isfinite(values), 1)
    p, q = 2 * cols + 5, -(4 * rows + 3)
    expected_profile = -2 * (p**2 + 2 * q**2) / (p**2 + q**2)
    expected_plan = 2 * (q**2 + 2 * p**2) / (p**2 + q**2)
    for actual, expected in zip(
        dem.curvature(values, 1, 1), (expected_profile, expected_plan), strict=True
    ):
        actual = np.ma.masked_invalid(actual)
        np.testing.assert_array_equal(~np.ma.getmaskarray(actual), valid)
        np.testing.assert_allclose(actual[valid], expected[valid], atol=5e-7)


@pytest.mark.parametrize("kind", ["regional", "simple", "stack"])
def test_dark_hillshade_zero_survives_public_writers(kind, tmp_path):
    values = np.broadcast_to(-20.0 * np.arange(32), (32, 32)).copy()
    valid = np.ones(values.shape, dtype=bool)
    valid[10:12, 10:12] = False
    source = _raster(tmp_path / "dem.tif", values, valid=valid)
    shade = tmp_path / "hillshade.tif"
    if kind == "regional":
        dem.derive_terrain(source, {"hillshade": shade})
    elif kind == "simple":
        drone_survey.write_terrain_products(
            source,
            dtm_output=tmp_path / "dtm.tif",
            hillshade_output=shade,
            slope_output=tmp_path / "slope.tif",
        )
    else:
        destinations = {
            key: tmp_path / f"{key}.tif"
            for key in drone_survey.terrain_stack_keys(azimuths=(315.0,), lrm_radii_m=(2.0,))
        }
        destinations["hillshade_315"] = shade
        drone_survey.write_terrain_stack(
            source, destinations, azimuths=(315.0,), lrm_radii_m=(2.0,), workers=1
        )
    with rasterio.open(shade) as reader:
        band = reader.read(1, masked=True)
        expected = _support(valid, 1)
        np.testing.assert_array_equal(~np.ma.getmaskarray(band), expected)
        assert band[20, 20] == 0
        assert reader.tags()["terrain_support"] == "complete_neighborhood"


@pytest.mark.parametrize("shape", [(1, 1), (2, 8), (7, 7)])
def test_no_supported_terrain_is_not_fabricated(shape):
    values = np.full(shape, np.nan) if shape == (7, 7) else np.ones(shape)
    for result in (dem.slope_degrees(values, 1, 1), dem.hillshade(values, 1, 1)):
        assert np.ma.getmaskarray(np.ma.masked_invalid(result)).all()


def _d8_oracle(values):
    cells = {
        tuple(index): float(values[tuple(index)]) for index in np.argwhere(np.isfinite(values))
    }
    receivers = {}
    for (row, col), height in cells.items():
        downhill = []
        for (r, c), neighbor in cells.items():
            if max(abs(r - row), abs(c - col)) == 1 and neighbor < height:
                downhill.append(((height - neighbor) / math.hypot(r - row, c - col), (r, c)))
        receivers[row, col] = max(downhill, key=lambda item: item[0])[1] if downhill else None
    counts = dict.fromkeys(cells, 0)
    for cell in cells:
        while cell is not None:
            counts[cell] += 1
            cell = receivers[cell]
    return counts, receivers


@pytest.mark.parametrize("seed", [3, 7, 23])
def test_d8_counts_only_observed_cells_and_conserves_outlet_mass(seed):
    values = np.random.default_rng(seed).uniform(0, 100, (7, 8))
    values[3, :] = np.nan
    values[5, 5] = np.inf
    expected, receivers = _d8_oracle(values)
    actual = np.ma.masked_invalid(dem.flow_accumulation_d8(values))
    np.testing.assert_array_equal(~np.ma.getmaskarray(actual), np.isfinite(values))
    for cell, count in expected.items():
        assert actual[cell] == count
    assert sum(actual[cell] for cell, receiver in receivers.items() if receiver is None) == len(
        expected
    )


def test_public_d8_is_unfilled_and_labels_unknown_catchment_support(tmp_path):
    values = np.random.default_rng(11).uniform(0, 100, (9, 11))
    valid = np.ones(values.shape, dtype=bool)
    valid[3:5, 4:7] = False
    source = _raster(tmp_path / "dem.tif", values, valid=valid)
    path = tmp_path / "flow.tif"
    written, _ = dem.derive_terrain(source, {"flow": path})
    assert path in written
    expected, _ = _d8_oracle(np.where(valid, values, np.nan))
    with rasterio.open(path) as reader:
        actual = reader.read(1, masked=True)
        np.testing.assert_array_equal(~np.ma.getmaskarray(actual), valid)
        for cell, count in expected.items():
            assert actual[cell] == count
        assert reader.tags()["flow_domain"] == "finite_observed_cells"
        assert reader.tags()["catchment_completeness"] == "unknown"


def test_terrain_stack_is_invariant_to_tiling_with_holes_and_worker_count(tmp_path):
    values, valid = _plane()
    keys = drone_survey.terrain_stack_keys(azimuths=(0.0, 90.0), lrm_radii_m=(2.0, 5.0))
    previous = None
    for block, workers in ((16, 1), (32, 1), (16, 2)):
        label = f"{block}-{workers}"
        source = _raster(tmp_path / f"dem-{label}.tif", values, valid=valid, block=block)
        destinations = {key: tmp_path / label / f"{key}.tif" for key in keys}
        drone_survey.write_terrain_stack(
            source,
            destinations,
            azimuths=(0.0, 90.0),
            lrm_radii_m=(2.0, 5.0),
            tpi_radius_m=3,
            workers=workers,
        )
        current = {}
        for key, path in destinations.items():
            with rasterio.open(path) as reader:
                band = reader.read(1, masked=True)
            radius = 5 if key == "lrm_05m" else 2 if key == "lrm_02m" else 3 if key == "tpi" else 1
            support = _support(valid, radius)
            np.testing.assert_array_equal(~np.ma.getmaskarray(band), support, err_msg=key)
            if previous is not None:
                np.testing.assert_allclose(band[support], previous[key][support], atol=2e-5)
            current[key] = band
        previous = current


def test_lineament_filter_respects_masks_and_keeps_a_supported_ridge(tmp_path):
    pytest.importorskip("skimage")
    values = np.full((128, 128), 100, dtype="uint8")
    valid = np.ones(values.shape, dtype=bool)
    valid[35:65, 35:65] = False
    values[~valid] = 240
    paths = [_raster(tmp_path / f"shade_az{az}.tif", values, valid=valid) for az in (0, 45)]

    def support():
        return lineaments._consensus_support(
            paths, canny_sigma=2.0, min_family_support=2, edge_tolerance_px=1
        )[0]

    assert not support().any()
    values[:, 95:103] = 0
    for path in paths:
        _raster(path, values, valid=valid)
    actual = support()
    assert (actual[15:110, 90:108] == 2).any()
    # Gaussian radius 8, then Sobel and non-maximum comparison each need one pixel.
    assert not actual[25:75, 25:75].any()
    assert not actual[:10].any()


def test_unsupported_strong_edge_cannot_seed_a_supported_weak_lineament(tmp_path):
    pytest.importorskip("skimage")
    rows = np.arange(150)[:, None]
    values = np.zeros((150, 160), dtype="float32")
    values[:, 60:] = 0.07 + 0.93 * np.exp(-rows / 2)
    values[:, 120:] = 1.0
    valid = np.ones(values.shape, dtype=bool)
    valid[:3] = False
    paths = [_raster(tmp_path / f"shade_az{az}.tif", values, valid=valid) for az in (0, 45)]
    support, *_ = lineaments._consensus_support(
        paths, canny_sigma=2.0, min_family_support=2, edge_tolerance_px=0
    )
    # The left step is weak throughout its supported length; its strong seed
    # is confined to the unsupported top neighborhood. The right step is strong.
    assert not support[15:140, 55:65].any()
    assert (support[20:130, 115:125] == 2).any()


@pytest.mark.parametrize("steep_patch", [False, True])
def test_missing_terrain_does_not_create_outcrop_candidates(steep_patch, tmp_path):
    values, valid = _plane()
    if steep_patch:
        rows, cols = np.mgrid[:48, :64]
        values[8:17, 44:59] = (1000 + 2.0 * cols + 0.2 * rows)[8:17, 44:59]
    source = _raster(tmp_path / "dem.tif", values, valid=valid)
    keys = drone_survey.terrain_stack_keys(azimuths=(315.0,), lrm_radii_m=(2.0,))
    destinations = {key: tmp_path / f"{key}.tif" for key in keys}
    drone_survey.write_terrain_stack(
        source, destinations, azimuths=(315.0,), lrm_radii_m=(2.0,), workers=1
    )
    height = _raster(tmp_path / "height.tif", np.zeros(values.shape, dtype="float32"))
    candidates = drone_survey.draft_outcrop_candidates(
        destinations["slope"],
        destinations["roughness"],
        height,
        target_epsg=32649,
        min_slope_deg=30,
        min_area_m2=1,
    )
    if steep_patch:
        assert candidates.geometry.covers(Point(500050.5, 5499987.5)).any()
        assert candidates.total_bounds[0] >= 500043
        assert candidates.total_bounds[2] <= 500060
    else:
        assert candidates.empty
