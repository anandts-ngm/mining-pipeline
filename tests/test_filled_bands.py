"""Filled colour bands: a grid as a surface a reader can see, with its caveats attached."""

from __future__ import annotations

import sqlite3

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin

from mining_pipeline.products.filled_bands import bands_from_grid, write_filled_bands

CELL = 10.0


def _grid(size: int = 60, *, rough: bool = False):
    """A ramp with a peak, so the bands have something to follow.

    ``rough`` adds texture. It matters: a field smooth enough to give every band a straight
    edge cannot produce the simplification slivers the overlap exists to close, so the seam
    test would pass against code that had no fix in it at all.
    """

    y, x = np.mgrid[0:size, 0:size]
    field = (x / size) * 800.0 - 200.0
    field = field + 600.0 * np.exp(-(((x - size * 0.7) ** 2 + (y - size * 0.4) ** 2) / 60.0))
    if rough:
        rng = np.random.default_rng(7)
        field = field + 90.0 * np.sin(x / 2.5) * np.cos(y / 3.1)
        field = field + rng.normal(0.0, 45.0, field.shape)
    return field.astype("float32"), from_origin(600_000.0, 5_400_000.0, CELL, CELL)


def test_bands_cover_the_grid_without_seams():
    values, transform = _grid()
    bands = bands_from_grid(
        values, transform, epsg=32649, minimum=-200.0, maximum=900.0, classes=12
    )
    assert bands.band_count > 1
    assert bands.seamless, f"{bands.interior_gap_m2:.1f} m2 of gaps would draw as white seams"


def test_the_default_simplify_cannot_cut_a_grid_corner():
    """At the default tolerance nothing is simplified, so no sliver can be created.

    A tolerance below half a cell cannot remove a vertex from a boundary that steps in whole
    cells, which is why the default is safe rather than merely lucky.
    """

    values, transform = _grid(rough=True)
    for overlap in (0.0, 0.45):
        bands = bands_from_grid(
            values,
            transform,
            epsg=32649,
            minimum=-200.0,
            maximum=900.0,
            classes=12,
            overlap_cells=overlap,
        )
        assert bands.interior_gap_m2 == pytest.approx(0.0, abs=1.0)


def test_the_overlap_closes_the_seams_an_aggressive_simplify_opens():
    """Smoother band edges cost slivers, and the buffer is what pays for them."""

    values, transform = _grid(rough=True)
    seamed = bands_from_grid(
        values,
        transform,
        epsg=32649,
        minimum=-200.0,
        maximum=900.0,
        classes=12,
        simplify_cells=0.8,
        overlap_cells=0.0,
    )
    closed = bands_from_grid(
        values,
        transform,
        epsg=32649,
        minimum=-200.0,
        maximum=900.0,
        classes=12,
        simplify_cells=0.8,
        overlap_cells=0.45,
    )
    assert seamed.interior_gap_m2 > 1_000.0, "simplifying that hard must open real gaps"
    assert closed.interior_gap_m2 < seamed.interior_gap_m2 * 0.05
    assert closed.seamless is False or closed.interior_gap_m2 < 500.0


def test_every_row_says_it_is_presentation_only():
    values, transform = _grid()
    bands = bands_from_grid(
        values,
        transform,
        epsg=32649,
        minimum=-200.0,
        maximum=900.0,
        classes=8,
        source="tmi_20m.tif",
    )
    frame = bands.frame
    assert (frame["presentation_only"] == 1).all()
    assert (frame["source_grid"] == "tmi_20m.tif").all(), (
        "a banded surface must point at the grid it came from, or it gets measured off"
    )


def test_bands_are_ordered_and_do_not_overlap_in_value():
    values, transform = _grid()
    frame = bands_from_grid(
        values, transform, epsg=32649, minimum=-200.0, maximum=900.0, classes=10
    ).frame
    assert frame["band"].is_monotonic_increasing
    assert (frame["nt_high"] > frame["nt_low"]).all()
    assert (frame["nt_low"].to_numpy()[1:] >= frame["nt_high"].to_numpy()[:-1] - 1e-6).all()


def test_tails_are_carried_rather_than_clipped():
    """Values outside the display stretch belong in the end bands, not nowhere."""

    values, transform = _grid()
    frame = bands_from_grid(
        values, transform, epsg=32649, minimum=0.0, maximum=100.0, classes=6
    ).frame
    assert frame["nt_low"].min() < 0.0
    assert frame["nt_high"].max() > 100.0


def test_a_grid_with_no_finite_cells_is_refused():
    values, transform = _grid()
    with pytest.raises(ValueError):
        bands_from_grid(
            np.full_like(values, np.nan),
            transform,
            epsg=32649,
            minimum=0.0,
            maximum=1.0,
            classes=4,
        )


def test_a_backwards_stretch_is_refused():
    values, transform = _grid()
    with pytest.raises(ValueError):
        bands_from_grid(values, transform, epsg=32649, minimum=900.0, maximum=-200.0)


def test_written_layer_carries_its_own_style(tmp_path):
    values, transform = _grid()
    bands = bands_from_grid(
        values, transform, epsg=32649, minimum=-200.0, maximum=900.0, classes=10
    )
    gpkg = write_filled_bands(bands, tmp_path / "field.gpkg", layer="anomaly_filled")
    written = gpd.read_file(gpkg, layer="anomaly_filled")
    assert len(written) == bands.band_count
    assert written.crs.to_epsg() == 32649
    with sqlite3.connect(gpkg) as connection:
        style = connection.execute(
            "select styleQML from layer_styles where f_table_name='anomaly_filled'"
        ).fetchone()
    assert style is not None, "the layer QGIS opens must not need a project to look like anything"
    assert "graduatedSymbol" in style[0]
    # unstroked, or the surface reads as a contour plot
    assert 'k="outline_style" v="no"' in style[0]


def test_real_nodata_holes_are_not_counted_as_seams():
    """A grid masked to surveyed ground has holes on purpose, and they must stay holes.

    Measuring gaps by closing the union counts every one of those as a seam, so a faithful
    surface over line-based coverage reports itself broken. The gap is the surveyed ground no
    band reached, not every hole in the outline.
    """

    values, transform = _grid(rough=True)
    holed = values.copy()
    holed[20:26, 5:55] = np.nan  # a strip between flight lines
    holed[40:44, 10:50] = np.nan
    bands = bands_from_grid(holed, transform, epsg=32649, minimum=-200.0, maximum=900.0, classes=12)
    assert bands.seamless, (
        f"{bands.interior_gap_m2:.0f} m2 reported, but the only holes are deliberate nodata"
    )


def test_a_band_that_fails_to_cover_is_still_reported():
    """The metric must not become blind - shrinking the bands has to show up as a gap."""

    values, transform = _grid(rough=True)
    shrunk = bands_from_grid(
        values,
        transform,
        epsg=32649,
        minimum=-200.0,
        maximum=900.0,
        classes=12,
        simplify_cells=1.5,
        overlap_cells=0.0,
    )
    assert shrunk.interior_gap_m2 > 100.0
