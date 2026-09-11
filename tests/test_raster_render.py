"""Rendering a data raster to colour, where the failure is a picture that misleads."""

from __future__ import annotations

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.products import raster_render


def _write(path, values, nodata=np.nan):
    values = np.asarray(values, dtype="float32")
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=values.shape[0],
        width=values.shape[1],
        count=1,
        dtype="float32",
        crs="EPSG:32649",
        transform=from_origin(600000, 5400000, 10, 10),
        nodata=nodata,
    ) as writer:
        writer.write(values, 1)
    return path


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("XV_Magnetic_residual_tmi_v01.tif", "signed"),
        ("XV_Magnetic_tilt_derivative_v01.tif", "signed"),
        ("XV_Magnetic_analytic_signal_v01.tif", "magnitude"),
        ("XV_Drone_hillshade_045.tif", "hillshade"),
        ("XV_Drone_aspect.tif", "direction"),
        ("XV_Drone_DTM_0.5m.tif", "elevation"),
        ("XV_Drone_LRM_25m.tif", "signed"),
        # Upward continuation is the residual field at height, so it keeps its polarity.
        ("XV_Magnetic_upward_100m_v01.tif", "signed"),
        ("XV_Drone_slope.tif", "magnitude"),
        ("something_unlabelled.tif", "magnitude"),
    ],
)
def test_the_ramp_follows_the_quantity_not_the_file(name, expected):
    """One ramp per kind of quantity across the project - a reader learns it once."""

    assert raster_render.role_for(name) == expected


def test_a_signed_grid_is_stretched_symmetrically_about_zero(tmp_path):
    """A diverging ramp only reads if its midpoint is zero.

    Stretching to the data's own percentiles puts the colour break wherever the middle of the
    distribution happens to be, drawing a polarity boundary that does not exist.
    """

    values = np.linspace(-10.0, 90.0, 100, dtype="float32").reshape(10, 10)
    source = _write(tmp_path / "XV_residual_tmi.tif", values)

    result = raster_render.render_rgb(source, tmp_path / "out.tif")

    assert result.role == "signed"
    assert result.minimum == pytest.approx(-result.maximum)
    assert result.maximum > 0


def test_a_magnitude_grid_uses_a_percentile_stretch_not_its_outliers(tmp_path):
    """One pick is an outlier by construction; min/max would hand it the whole ramp."""

    values = np.zeros((10, 10), dtype="float32")
    values[:, :] = np.linspace(0, 100, 100).reshape(10, 10)
    values[0, 0] = 100000.0  # the anomaly
    source = _write(tmp_path / "XV_analytic_signal.tif", values)

    result = raster_render.render_rgb(source, tmp_path / "out.tif")

    assert result.role == "magnitude"
    assert result.maximum < 1000.0


def test_nodata_becomes_transparent_rather_than_a_colour(tmp_path):
    """A nodata pixel coloured at the ramp's foot reads as a real low value."""

    values = np.full((4, 4), 5.0, dtype="float32")
    values[0, :] = np.nan
    source = _write(tmp_path / "XV_susceptibility.tif", values)

    result = raster_render.render_rgb(source, tmp_path / "out.tif")

    assert result.transparent_pixels == 4
    with rasterio.open(result.path) as reader:
        assert reader.count == 4
        alpha = reader.read(4)
        assert (alpha[0, :] == 0).all()
        assert (alpha[1:, :] == 255).all()


def test_the_picture_carries_the_stretch_that_made_it(tmp_path):
    """The values are gone once it is colour, so the file has to say how it was made."""

    source = _write(tmp_path / "XV_residual_tmi.tif", np.linspace(-5, 5, 16).reshape(4, 4))

    result = raster_render.render_rgb(source, tmp_path / "out.tif")

    with rasterio.open(result.path) as reader:
        tags = reader.tags()
        assert tags["RENDERED_FROM"] == "XV_residual_tmi.tif"
        assert tags["RENDER_ROLE"] == "signed"
        assert tags["RENDER_STRETCH"] == "symmetric about zero"
        assert float(tags["RENDER_MIN"]) == pytest.approx(-float(tags["RENDER_MAX"]))
        assert "picture, not data" in tags["RENDER_NOTE"]


def test_georeferencing_survives_exactly(tmp_path):
    """A picture that has lost its CRS cannot be laid over anything."""

    source = _write(tmp_path / "XV_slope.tif", np.arange(16, dtype="float32").reshape(4, 4))

    result = raster_render.render_rgb(source, tmp_path / "out.tif")

    with rasterio.open(source) as a, rasterio.open(result.path) as b:
        assert a.transform == b.transform
        assert a.crs == b.crs
        assert (a.width, a.height) == (b.width, b.height)


def test_an_all_nodata_raster_renders_rather_than_dividing_by_zero(tmp_path):
    source = _write(tmp_path / "XV_susceptibility.tif", np.full((3, 3), np.nan, dtype="float32"))

    result = raster_render.render_rgb(source, tmp_path / "out.tif")

    assert result.transparent_pixels == 9
    with rasterio.open(result.path) as reader:
        assert (reader.read(4) == 0).all()


def test_a_flat_raster_does_not_collapse_the_stretch(tmp_path):
    """Every value identical gives high == low, and the division would be by zero."""

    source = _write(tmp_path / "XV_analytic_signal.tif", np.full((3, 3), 7.0, dtype="float32"))

    result = raster_render.render_rgb(source, tmp_path / "out.tif")

    assert result.maximum > result.minimum
    with rasterio.open(result.path) as reader:
        assert (reader.read(4) == 255).all()


def test_aspect_is_stretched_over_the_circle_not_its_own_range(tmp_path):
    """A compass bearing's range is 0-360 whatever the data happens to contain."""

    source = _write(tmp_path / "XV_Drone_aspect.tif", np.linspace(10, 40, 16).reshape(4, 4))

    result = raster_render.render_rgb(source, tmp_path / "out.tif")

    assert (result.minimum, result.maximum) == (0.0, 360.0)


def test_hillshade_stays_grey(tmp_path):
    """Shaded relief is light, not a quantity; a rainbow on it is noise."""

    source = _write(tmp_path / "XV_Drone_hillshade.tif", np.linspace(0, 255, 16).reshape(4, 4))

    result = raster_render.render_rgb(source, tmp_path / "out.tif")

    with rasterio.open(result.path) as reader:
        red, green, blue = reader.read(1), reader.read(2), reader.read(3)
    assert (red == green).all() and (green == blue).all()


def test_upsampling_makes_a_bigger_picture_and_says_it_is_not_a_finer_one(tmp_path):
    """An 84x84 inversion slice is unusable in a report, and enlarging it in Word is worse.

    Resampling adds no information and the file has to say so, or the next reader takes the
    render cell for the mesh cell.
    """

    values = np.linspace(0, 100, 100, dtype="float32").reshape(10, 10)
    source = _write(tmp_path / "XV_susceptibility.tif", values)

    result = raster_render.render_rgb(source, tmp_path / "out.tif", target_cell_m=2.0)

    with rasterio.open(source) as a, rasterio.open(result.path) as b:
        assert a.res[0] == 10.0 and b.res[0] == pytest.approx(2.0)
        assert (b.width, b.height) == (a.width * 5, a.height * 5)
        # Same ground, not a shifted or grown extent.
        assert b.bounds.left == pytest.approx(a.bounds.left)
        assert b.bounds.top == pytest.approx(a.bounds.top)
        tags = b.tags()
        assert tags["NATIVE_CELL_M"] == "10"
        assert tags["RENDER_CELL_M"] == "2"
        assert "smoother, not finer" in tags["RENDER_RESAMPLING"]


def test_a_coarser_target_is_ignored_rather_than_throwing_detail_away(tmp_path):
    source = _write(
        tmp_path / "XV_susceptibility.tif", np.arange(100, dtype="float32").reshape(10, 10)
    )

    result = raster_render.render_rgb(source, tmp_path / "out.tif", target_cell_m=50.0)

    with rasterio.open(result.path) as reader:
        assert reader.res[0] == 10.0
        assert reader.tags()["RENDER_RESAMPLING"] == "none"


def test_values_are_interpolated_before_colouring_not_after(tmp_path):
    """Interpolating colours on a rainbow invents hues that are nowhere on the ramp.

    A step from one end of the stretch to the other must pass through the ramp's own middle
    colours, not blend the two ends into something that reads as a value never measured.
    """

    values = np.zeros((2, 2), dtype="float32")
    values[:, 1] = 100.0
    source = _write(tmp_path / "XV_susceptibility.tif", values)

    result = raster_render.render_rgb(source, tmp_path / "out.tif", target_cell_m=0.25)

    with rasterio.open(result.path) as reader:
        rgb = np.stack([reader.read(1), reader.read(2), reader.read(3)])
    table = raster_render.color_ramps.lut("spectral", 256)
    # Every rendered pixel must be a colour that exists on the ramp.
    pixels = {
        tuple(int(v) for v in rgb[:, y, x])
        for y in range(rgb.shape[1])
        for x in range(rgb.shape[2])
    }
    on_ramp = {tuple(int(v) for v in row) for row in table}
    assert pixels <= on_ramp
