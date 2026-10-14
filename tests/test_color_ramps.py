import json

import numpy as np
import pytest

from mining_pipeline.products import color_ramps, qgis_project


@pytest.mark.parametrize(
    ("ramp", "expected"),
    [
        ("sequential", ["#00224e", "#7d7c78", "#fee838"]),
        ("diverging", ["#3b4cc0", "#dddddd", "#b40426"]),
        ("gray", ["#000000", "#808080", "#ffffff"]),
    ],
)
def test_reference_palette_endpoints_and_midpoints(ramp, expected):
    assert [color_ramps.stops(ramp)[i][1] for i in (0, 128, 256)] == expected


def test_quantity_policy_distinguishes_total_fields_anomalies_and_logarithmic_properties():
    assert (
        color_ramps.quantity_style("total_magnetic_intensity", unit="nT").normalization == "linear"
    )
    assert color_ramps.quantity_style("magnetic_residual", unit="nT").normalization == "symmetric"
    assert color_ramps.quantity_style("resistivity", unit="ohm m").normalization == "log"
    assert color_ramps.quantity_style("aspect", unit="degree").normalization == "cyclic"
    assert color_ramps.quantity_style("hillshade", unit="1").ramp == "gray"
    assert (
        color_ramps.quantity_style("chargeability", unit="mV/V", signed=True).normalization
        == "symmetric"
    )


def test_comparisons_share_one_signed_scale_and_physical_zero_is_neutral():
    style = color_ramps.quantity_style("magnetic_residual", unit="nT")
    scale = color_ramps.resolve_scale(
        style, [-2.0, 0.0, 2.0], comparison_values=([-2000.0, 0.0, 2000.0],)
    )
    assert scale.minimum == -scale.maximum
    assert scale.maximum > 1000
    assert color_ramps.normalize([0.0], scale)[0] == 0.5
    assert color_ramps.colourize([0.0], scale)[0, 3] == 255
    assert color_ramps.color_scale_from_dict(scale.as_dict()) == scale
    assert scale.as_dict()["center"] == 0.0


def test_logarithmic_display_uses_positive_physical_values_without_changing_data():
    values = np.ma.array(
        [0.0, -2.0, 1.0, 10.0, 100.0, np.nan, 999999.0], mask=[0, 0, 0, 0, 0, 0, 1]
    )
    before = values.copy()
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("resistivity", unit="ohm m"), values, limits=(1.0, 100.0)
    )
    positions = color_ramps.normalize(values, scale)
    np.testing.assert_allclose(positions[2:5], [0.0, 0.5, 1.0])
    np.testing.assert_array_equal(np.ma.getmaskarray(positions), [1, 1, 0, 0, 0, 1, 1])
    assert scale.nonpositive_count == 2
    rgba = color_ramps.colourize(values, scale)
    np.testing.assert_array_equal(rgba[:, 3], [0, 0, 255, 255, 255, 0, 0])
    np.testing.assert_array_equal(values.data, before.data)
    np.testing.assert_array_equal(values.mask, before.mask)


def test_sequential_palette_has_no_artificial_lightness_reversals_and_old_key_is_safe():
    colours = color_ramps.lut("spectral").astype(float) / 255
    linear = np.where(colours <= 0.04045, colours / 12.92, ((colours + 0.055) / 1.055) ** 2.4)
    luminance = linear @ np.array([0.2126, 0.7152, 0.0722])
    assert np.all(np.diff(luminance) >= -0.002)
    assert color_ramps.stops("spectral") == color_ramps.stops("sequential")
    assert color_ramps.sample("diverging", 0.0)[2] > color_ramps.sample("diverging", 0.0)[0]
    assert color_ramps.sample("diverging", 1.0)[0] > color_ramps.sample("diverging", 1.0)[2]


def test_direction_wraps_and_masked_values_do_not_change_limits():
    style = color_ramps.quantity_style("aspect", unit="degree")
    scale = color_ramps.resolve_scale(style, [0.0, 90.0, 360.0])
    np.testing.assert_array_equal(
        color_ramps.colourize([0.0, 360.0], scale)[0], color_ramps.colourize([0.0, 360.0], scale)[1]
    )
    values = np.ma.array([0.0, 1.0, 1e8], mask=[0, 0, 1])
    assert color_ramps.stretch_limits(values) == pytest.approx((0.02, 0.98))
    assert color_ramps.normalize([-1.0], scale).mask[0]


def test_log_scale_cannot_invent_a_positive_observation_or_accept_nonpositive_limits():
    style = color_ramps.quantity_style("conductivity", unit="S/m")
    scale = color_ramps.resolve_scale(style, [0.0, -1.0, np.nan])
    assert scale.finite_count == 0 and scale.source_minimum is None
    with pytest.raises(ValueError, match="positive"):
        color_ramps.resolve_scale(style, [1.0, 10.0], limits=(0.0, 10.0))


def test_qgis_and_shared_logarithmic_normalization_use_identical_physical_nodes():
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("resistivity", unit="ohm m"),
        [1.0, 10.0, 100.0],
        limits=(1.0, 100.0),
    )
    style = qgis_project.style_from_scale(scale)
    pipe = qgis_project._raster_pipe_element(style)
    items = pipe.findall(".//colorrampshader/item")
    middle = items[len(items) // 2]
    assert float(middle.attrib["value"]) == pytest.approx(10.0)
    assert middle.get("color") == color_ramps.stops(scale.palette)[128][1]
    assert middle.get("label") == "10 ohm m"
    masked = pipe.find(".//rasterTransparency/singleValuePixelList/pixelListEntry")
    assert (
        masked is not None
        and masked.get("max") == "0"
        and masked.get("percentTransparent") == "100"
    )
    renderer = pipe.find(".//rasterrenderer")
    assert renderer is not None
    assert json.loads(renderer.attrib["scientificColorScale"]) == scale.as_dict()


def test_signed_scale_rejects_asymmetric_explicit_bounds():
    with pytest.raises(ValueError, match="symmetric"):
        color_ramps.resolve_scale(
            color_ramps.quantity_style("rtp", unit="nT"), [-10.0, 0.0, 20.0], limits=(-10.0, 20.0)
        )


@pytest.mark.parametrize(
    "quantity", ["resistivity_ohm_m", "rho_a_ohm_m", "rho_a_predicted_ohm_m", "conductivity_s_m"]
)
def test_canonical_electrical_fields_share_the_positive_log_policy(quantity):
    assert color_ramps.quantity_style(quantity).normalization == "log"


@pytest.mark.parametrize("quantity", ["dc_normalised_residual", "ip_normalised_residual"])
def test_canonical_normalized_residuals_keep_physical_zero_center(quantity):
    assert color_ramps.quantity_style(quantity).normalization == "symmetric"
