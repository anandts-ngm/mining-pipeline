"""One display stretch per quantity kind, and drapes whose transparency follows their data."""

from __future__ import annotations

from xml.etree import ElementTree as ET

import numpy as np
import pytest
from affine import Affine

from mining_pipeline.products import color_ramps, magnetic_maps, pdf_map
from tests.helpers.rasters import write_raster as _write_test_raster

EPSG = 32647


def test_magnitude_stretch_spans_the_2nd_to_98th_percentiles_of_finite_values():
    values = np.r_[np.arange(101, dtype=float), np.nan, np.inf]
    assert color_ramps.stretch_limits(values) == pytest.approx((2.0, 98.0))
    assert color_ramps.stretch_limits(values, "elevation") == pytest.approx((2.0, 98.0))


def test_signed_stretch_is_the_magnitude_span_widened_symmetrically_about_zero():
    values = np.r_[np.linspace(-20.0, 0.0, 50), np.linspace(0.0, 300.0, 50)]
    low, high = color_ramps.stretch_limits(values)
    signed = color_ramps.stretch_limits(values, "signed")
    assert signed[0] == -signed[1]
    assert signed[1] == pytest.approx(max(abs(low), abs(high)))
    # A signed stretch never clips harder than a magnitude stretch of the same values.
    assert signed[0] <= low and signed[1] >= high


def test_empty_and_flat_fields_still_get_a_usable_span():
    assert color_ramps.stretch_limits([]) == (0.0, 1.0)
    assert color_ramps.stretch_limits([np.nan], "signed") == (-1.0, 1.0)
    low, high = color_ramps.stretch_limits(np.full(10, 42.0))
    assert low == 42.0 and high > low
    assert color_ramps.stretch_limits(np.zeros(10), "signed") == (-1.0, 1.0)


def test_vector_and_raster_styles_share_the_stretch():
    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.products import qgis_project

    values = np.r_[np.linspace(-20.0, 0.0, 50), np.linspace(0.0, 300.0, 50)]
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"residual_nt": values},
        geometry=[Point(float(index), 0.0) for index in range(len(values))],
        crs=f"EPSG:{EPSG}",
    )
    document = qgis_project.value_style(frame, "residual_nt", role="signed")
    ranges = ET.fromstring(document.split("\n", 1)[-1]).findall(".//range")
    low, high = color_ramps.stretch_limits(values, "signed")
    assert float(ranges[0].get("lower", "nan")) == pytest.approx(low)
    assert float(ranges[-1].get("upper", "nan")) == pytest.approx(high)


def test_a_drape_pixel_matching_the_background_colour_stays_opaque():
    """Transparency comes from where the data is, never from what colour a pixel happens to be."""

    background = np.full((2, 3, 3), magnetic_maps.BACKGROUND, dtype=np.uint8)
    opaque = pdf_map.PdfImage(width=3, height=2, rgb=background.tobytes())
    assert (magnetic_maps._pdf_image_rgba(opaque)[..., 3] == 255).all()
    masked = pdf_map.PdfImage(
        width=3, height=2, rgb=background.tobytes(), alpha=bytes([0, 255, 255, 255, 255, 0])
    )
    alpha = magnetic_maps._pdf_image_rgba(masked)[..., 3]
    assert alpha.tolist() == [[0, 255, 255], [255, 255, 0]]


def _plane(rows: int, columns: int, slope: tuple[float, float]) -> np.ndarray:
    """Elevation (m) on 20 m cells rising ``slope`` metres per metre along rows and columns."""

    row_slope, column_slope = slope
    return np.add.outer(np.arange(rows) * row_slope, np.arange(columns) * column_slope) * 20.0


def _bright_slope() -> tuple[float, float]:
    """A sunlit plane whose hillshade lands exactly on the atlas background grey."""

    # Elevation falling along both rows and columns is the orientation this hillshade lights
    # brightest; some steepness of it shades to exactly the background grey.
    for gradient in np.linspace(0.01, 2.0, 2000):
        slope = (-gradient, -gradient)
        shade = magnetic_maps._hillshade(_plane(8, 8, slope), 20.0)[4, 4]
        if round(120 + shade * 135) == magnetic_maps.BACKGROUND[0]:
            return slope
    raise AssertionError("no plane gives the background grey")


def test_dem_hillshade_drape_is_transparent_only_where_the_dem_has_no_data(tmp_path):
    rows, columns = 40, 60
    elevation = 2_000.0 + _plane(rows, columns, _bright_slope())
    elevation[:, :15] = np.nan  # the western quarter has no DEM coverage
    dem = tmp_path / "dem.tif"
    _write_test_raster(
        dem,
        width=columns,
        height=rows,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=Affine(20.0, 0.0, 500_000.0, 0.0, -20.0, 5_000_800.0),
        nodata=np.nan,
        values=elevation.astype("float32"),
        indexes=1,
    )
    extent = (500_000.0, 5_000_000.0, 501_200.0, 5_000_800.0)

    ((name, rgba, _extent),) = magnetic_maps.context_drapes(
        magnetic_maps.AtlasContext(dem=dem), extent, epsg=EPSG, pixels=120
    )

    assert name == "DEM hillshade"
    covered = rgba[:, 40:]
    # The sunlit slope renders in the background grey, and it is still data.
    assert (covered[..., :3] == magnetic_maps.BACKGROUND).all(axis=2).any()
    assert (covered[..., 3] == 255).all()
    assert (rgba[:, :25, 3] == 0).all()


def _grid(path, values):
    rows, columns = values.shape
    _write_test_raster(
        path,
        width=columns,
        height=rows,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=Affine(10.0, 0.0, 500_000.0, 0.0, -10.0, 5_000_000.0),
        nodata=-9999.0,
        values=values.astype("float32"),
        indexes=1,
    )
    return path


def test_trial_grids_get_one_stretch_in_either_project(tmp_path):
    """The trial project and the Phase 10 project list the same rasters in the same colours."""

    from mining_pipeline.products import magnetics

    skewed = np.linspace(-40.0, 400.0, 400).reshape(20, 20)
    residual = _grid(
        tmp_path / "X_Phase10_Magnetic_Trial_TMI_Residual_WMM_Removed_10m_v01.tif", skewed
    )
    gradient = _grid(
        tmp_path / "X_Phase10_Magnetic_Trial_TMI_Total_Gradient_Amplitude_10m_v01.tif", skewed
    )
    project = tmp_path / "trial.qgz"

    listed = {layer.name: layer for layer in magnetics.qgis_trial_raster_layers(project, tmp_path)}
    for raster, role in ((residual, "signed"), (gradient, "magnitude")):
        own = magnetics._trial_raster_layer(project, raster, "Provisional magnetic rasters")
        style = own.raster_style
        assert style is not None
        assert listed[own.name].raster_style == style
        assert (style.minimum, style.maximum) == pytest.approx(
            color_ramps.stretch_limits(skewed, role), rel=1e-6
        )
    signed = listed[residual.stem.replace("_", " ")].raster_style
    assert signed is not None and signed.minimum == -signed.maximum


def test_campaign_magnitudes_take_the_magnitude_ramp():
    from pathlib import Path

    from mining_pipeline.products import magnetics

    for name, role in (
        ("X_Phase11_Magnetic_analytic_signal_v01.tif", "magnitude"),
        ("X_Phase11_Magnetic_horizontal_gradient_v01.tif", "magnitude"),
        ("X_Phase11_Magnetic_residual_tmi_v01.tif", "signed"),
        ("X_Phase11_Magnetic_reduced_to_pole_v01.tif", "signed"),
        ("X_Phase11_Ground_Magnetic_tilt_derivative_v01.tif", "signed"),
    ):
        assert magnetics._grid_role(Path(name)) == role, name


def test_voxel_percentile_classes_follow_the_magnitude_ramp(tmp_path):
    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.products import magnetics

    package = tmp_path / "scope_Inversion_Voxels_v01.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "susceptibility_percentile": [96.0, 99.95],
            "scalar_sensitivity_percentile": [80.0, 90.0],
            "cell_dx_m": [25.0, 25.0],
            "cell_dy_m": [25.0, 25.0],
            "cell_dz_m": [12.5, 12.5],
        },
        geometry=[Point(0.0, 0.0), Point(25.0, 0.0)],
        crs=f"EPSG:{EPSG}",
    ).to_file(package, layer="inversion_voxels", driver="GPKG")

    _subset, style = magnetics._voxel_qgis_display(((package, "voxels"),), model_kind="scalar")

    colours = [rule.color for rule in style.color_rules]
    expected = [
        ",".join(str(round(channel * 255)) for channel in color_ramps.sample("spectral", position))
        + ",255"
        for position in (0.0, 0.25, 0.5, 0.75, 1.0)
    ]
    assert colours == expected
    assert colours[-1] == "254,232,56,255"
