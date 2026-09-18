"""Ferric-oxide staining from harmonised drone imagery."""

from __future__ import annotations

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.interpretation import ferric_oxide as fo

EPSG = 32646
LEFT, TOP = 450_000.0, 5_100_000.0
CELL = 1.0


def _rgba(red, green, blue, alpha=255, shape=(40, 40)):
    return (
        np.full(shape, red, dtype="uint8"),
        np.full(shape, green, dtype="uint8"),
        np.full(shape, blue, dtype="uint8"),
        np.full(shape, alpha, dtype="uint8"),
    )


def test_rust_reads_higher_than_grey_and_vegetation_is_excluded():
    """Iron oxide reflects red and absorbs blue; that difference is the whole signal."""

    rust = fo.ferric_index(*_rgba(170, 90, 55)[:3])
    grey = fo.ferric_index(*_rgba(130, 130, 130)[:3])
    assert np.nanmean(rust) > np.nanmean(grey)
    assert np.nanmean(grey) == pytest.approx(0.0, abs=1e-6)

    # Green vegetation is removed rather than allowed to register as mildly ferric.
    leaves = fo.ferric_index(*_rgba(60, 140, 50)[:3])
    assert np.isnan(leaves).all()


def test_shadow_and_glare_carry_no_index():
    assert np.isnan(fo.ferric_index(*_rgba(2, 2, 2)[:3])).all()
    assert np.isnan(fo.ferric_index(*_rgba(254, 254, 254)[:3])).all()


def test_transparent_pixels_are_not_ground():
    red, green, blue, _ = _rgba(170, 90, 55)
    alpha = np.zeros_like(red)
    assert np.isnan(fo.ferric_index(red, green, blue, alpha=alpha)).all()


def test_the_index_is_unchanged_by_a_uniform_exposure_change():
    """A ratio survives a brightness change, which is why blocks can share one threshold.

    It does not survive a colour change, which is why the harmonisation has to come first; this
    pins the part the index itself guarantees.
    """

    bright = fo.ferric_index(*_rgba(200, 106, 65)[:3])
    dim = fo.ferric_index(*_rgba(100, 53, 32)[:3])
    assert np.nanmean(bright) == pytest.approx(np.nanmean(dim), abs=0.05)


def _write_ortho(path, patch_value=(200, 80, 50), background=(130, 128, 132), size=60):
    """A grey block with natural variation and one rust-coloured square in the middle.

    The background carries noise on purpose: a Tukey fence describes the spread of a population,
    and a perfectly uniform one has no spread to describe, so a synthetic block of identical
    pixels would exercise the degenerate case rather than the intended one.
    """

    rng = np.random.default_rng(0)
    noise = rng.normal(0.0, 6.0, size=(3, size, size))
    red = np.clip(background[0] + noise[0], 0, 255).astype("uint8")
    green = np.clip(background[1] + noise[1], 0, 255).astype("uint8")
    blue = np.clip(background[2] + noise[2], 0, 255).astype("uint8")
    red[25:35, 25:35] = patch_value[0]
    green[25:35, 25:35] = patch_value[1]
    blue[25:35, 25:35] = patch_value[2]
    alpha = np.full((size, size), 255, dtype="uint8")
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=size,
        height=size,
        count=4,
        dtype="uint8",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(LEFT, TOP, CELL, CELL),
    ) as sink:
        for band, data in enumerate((red, green, blue, alpha), start=1):
            sink.write(data, band)
    return path


def test_a_stained_patch_becomes_an_anomaly_polygon(tmp_path):
    ortho = _write_ortho(tmp_path / "Khetsuu hutul_B001_ORTHO_MASTER.tif")
    layer = fo.write_ferric_layer(
        [ortho], tmp_path / "out", data_prefix="XV022905_Test", target_epsg=EPSG, cell_m=CELL
    )
    assert layer.blocks == 1
    assert layer.anomaly_count >= 1
    assert layer.polygons is not None and layer.polygons.is_file()

    import geopandas as gpd

    frame = gpd.read_file(layer.polygons, layer="ferric_oxide_anomaly")
    assert frame.crs.to_epsg() == EPSG
    # The polygon's statistics come from its own pixels, not the block's.
    assert frame["ferric_index_max"].max() > layer.fence
    # The rust square is 10 x 10 m; the polygon should be about that, not the whole block.
    assert frame["area_m2"].max() == pytest.approx(100.0, rel=0.5)


def test_a_block_in_the_wrong_projection_is_refused(tmp_path):
    ortho = _write_ortho(tmp_path / "wrong_crs_ORTHO_MASTER.tif")
    with pytest.raises(ValueError, match="EPSG"):
        fo.write_ferric_layer(
            [ortho], tmp_path / "out", data_prefix="XV022905_Test", target_epsg=32647, cell_m=CELL
        )
