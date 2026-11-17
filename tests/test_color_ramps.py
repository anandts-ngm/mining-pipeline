import json

import matplotlib
import matplotlib.colors
import numpy as np
import pytest

from mining_pipeline.products import color_ramps, qgis_project


@pytest.mark.parametrize(
    ("ramp", "expected"),
    [
        ("signed_geophysics", ["#053061", "#f7f7f7", "#67001f"]),
        ("signed_terrain", ["#543005", "#f5f5f5", "#003c30"]),
        ("magnetic_field", ["#210d70", "#9bd646", "#b826a1"]),
        ("susceptibility", ["#fef2f3", "#5b8ba3", "#1a0c64"]),
        ("chargeability", ["#0d0887", "#cc4778", "#f0f921"]),
        ("resistivity", ["#440154", "#21918c", "#fde725"]),
        ("geochemistry", ["#ffffcc", "#fd8d3c", "#800026"]),
        ("elevation", ["#01cc66", "#beac76", "#ffffff"]),
        ("hillshade", ["#000000", "#808080", "#ffffff"]),
        ("slope", ["#000004", "#b73779", "#fcfdbf"]),
        ("direction", ["#e2d9e2", "#2f1436", "#e2d9e2"]),
        ("magnitude", ["#00224e", "#7d7c78", "#fee838"]),
    ],
)
def test_reference_palette_endpoints_and_midpoints(ramp, expected):
    assert [color_ramps.stops(ramp)[i][1] for i in (0, 128, 256)] == expected


@pytest.mark.parametrize(
    ("quantities", "palette"),
    [
        (
            (
                "magnetic_residual",
                "first_vertical_derivative",
                "second_vertical_derivative",
                "tilt_derivative",
                "mvi_x",
                "mvi_y",
                "mvi_z",
                "dc_normalised_residual",
                "ip_normalised_residual",
                "normal_score",
                "proximity_index",
            ),
            "RdBu_r",
        ),
        (
            (
                "profile_curvature",
                "plan_curvature",
                "local_relief",
                "topographic_position_index",
                "elevation_difference",
            ),
            "BrBG",
        ),
        (
            (
                "susceptibility",
                "susceptibility_si",
                "mvi_amplitude",
                "magnetization_amplitude",
                "magnetization_amplitude_si",
            ),
            "lapaz reversed",
        ),
        (
            (
                "magnetic_anomaly",
                "total_magnetic_intensity",
                "residual_tmi",
                "rtp",
                "reduced_to_pole",
                "upward_continuation",
                "analytic_signal",
                "horizontal_gradient",
            ),
            "geophysics rainbow",
        ),
        (("chargeability", "chargeability_mv_v"), "plasma"),
        (("resistivity", "conductivity", "rho_a_ohm_m", "normalized_chargeability"), "viridis"),
        (("concentration", "concentration_ppm", "element_ratio"), "YlOrRd"),
        (("elevation", "dem", "dsm", "dtm"), "terrain 0.25-1"),
        (("hillshade", "hillshade_intensity"), "gray"),
        (("slope_angle", "terrain_roughness", "terrain_ruggedness"), "magma"),
        (("aspect", "aspect_angle"), "twilight"),
        (
            (
                "exceedance_probability",
                "persistence",
                "belief",
                "relative_kriging_variance",
                "spectral_index",
            ),
            "cividis",
        ),
    ],
)
def test_each_kind_of_data_takes_its_one_palette(quantities, palette):
    for quantity in quantities:
        ramp = color_ramps.palette_of(quantity)
        assert color_ramps.PALETTE_NAMES[ramp] == palette, quantity
        np.testing.assert_allclose(
            color_ramps.colormap(quantity)(np.linspace(0.0, 1.0, 257))[:, :3],
            color_ramps.lut(ramp, 257) / 255.0,
        )


def test_diverging_palettes_are_drawn_only_about_a_meaningful_centre():
    for quantity, palette in color_ramps.QUANTITY_PALETTES.items():
        style = color_ramps.quantity_style(quantity)
        centred = style.normalization == "symmetric"
        assert centred == color_ramps.PALETTES[palette].diverging, quantity
    # A magnetic field keeps a reference model's datum: it takes a sequential stretch, not a
    # centre, and no scale is centred anywhere but on physical zero.
    assert color_ramps.quantity_style("residual_tmi").normalization == "linear"
    with pytest.raises(ValueError, match="unsupported"):
        color_ramps.QuantityStyle("residual_tmi", "signed_geophysics", "centred")  # ty: ignore[invalid-argument-type]
    assert color_ramps.quantity_style("local_relief").normalization == "symmetric"
    with pytest.raises(ValueError, match="diverging"):
        color_ramps.QuantityStyle("signed", "signed_geophysics", "linear")
    with pytest.raises(ValueError, match="diverging"):
        color_ramps.QuantityStyle("susceptibility", "susceptibility", "symmetric")
    # A signed reading of a magnitude takes the signed palette; a signed name read as a magnitude
    # takes the magnitude palette.
    assert color_ramps.palette_of("chargeability", signed=True) == "signed_geophysics"
    assert color_ramps.palette_of("local_relief", signed=True) == "signed_terrain"
    assert color_ramps.palette_of("magnetic_residual", signed=False) == "magnitude"


def test_signed_geophysics_is_red_positive_and_blue_negative():
    low, high = (color_ramps.sample("signed_geophysics", p) for p in (0.0, 1.0))
    assert low[2] > low[0] and high[0] > high[2]


def test_elevation_takes_only_the_land_part_of_terrain():
    first = color_ramps.hex_to_rgb(color_ramps.stops("elevation")[0][1])
    np.testing.assert_allclose(first, matplotlib.colormaps["terrain"](0.25)[:3], atol=1 / 255)
    assert first[1] > first[2], "the lowest land is green, not the blue of water"


@pytest.mark.parametrize(
    "ramp",
    ["susceptibility", "chargeability", "resistivity", "geochemistry", "slope", "magnitude"],
)
def test_sequential_palettes_have_no_lightness_reversals(ramp):
    colours = color_ramps.lut(ramp).astype(float) / 255
    linear = np.where(colours <= 0.04045, colours / 12.92, ((colours + 0.055) / 1.055) ** 2.4)
    steps = np.diff(linear @ np.array([0.2126, 0.7152, 0.0722]))
    assert np.all(steps >= -0.002) or np.all(steps <= 0.002)


def test_unregistered_palette_names_are_gone():
    for retired in ("spectral", "sequential", "diverging", "terrain", "aspect", "gray"):
        assert retired not in color_ramps.PALETTES
    with pytest.raises(ValueError, match="registered palette"):
        color_ramps.QuantityStyle("magnitude", "spectral", "linear")


def test_categorical_classes_take_tab10_then_tab20_beyond_ten():
    tab10, tab20 = (
        matplotlib.colormaps[name](np.arange(size)) for name, size in (("tab10", 10), ("tab20", 20))
    )
    assert color_ramps.categorical_colours(10) == tuple(matplotlib.colors.to_hex(c) for c in tab10)
    eleven = color_ramps.categorical_colours(11)
    assert eleven == tuple(matplotlib.colors.to_hex(c) for c in tab20[:11])
    assert len(color_ramps.categorical_colours(25)) == 25
    assert color_ramps.categorical_colours(0) == ()


def test_a_colour_record_of_an_earlier_standard_is_refused():
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("first_vertical_derivative", unit="nT/m"), [-1.0, 2.0]
    )
    record = scale.as_dict()
    assert record["version"] == color_ramps.STYLE_VERSION == "4.0.0"
    assert record["palette_name"] == "RdBu_r"
    assert record["palette_reference"] == color_ramps.COLORBREWER_REFERENCE
    assert "cmcrameri-" in record["palette_version"]
    with pytest.raises(ValueError, match="regenerate"):
        color_ramps.color_scale_from_dict({**record, "version": "3.0.0"})


def test_magnetic_fields_take_the_geophysics_rainbow_and_susceptibility_lapaz_reversed():
    # The rainbow is the table chosen on 4 September 2026, its eight stops kept exactly.
    rainbow = color_ramps.PALETTES["magnetic_field"]
    assert [colour for _, colour in rainbow.table] == [
        "#210d70", "#1c5cc2", "#29adb8", "#5ccc59", "#d9e033", "#f58c1c", "#d92121", "#b826a1",
    ]  # fmt: skip
    for position, colour in rainbow.table:
        np.testing.assert_allclose(
            color_ramps.sample("magnetic_field", position),
            color_ramps.hex_to_rgb(colour),
            atol=1.5 / 255,
        )
    scale = color_ramps.resolve_scale(color_ramps.quantity_style("rtp", unit="nT"), [-90.0, -10.0])
    assert scale.as_dict()["center"] is None and scale.minimum < scale.maximum < 0
    # Lapaz reversed: Crameri's map, darker where the ground is more magnetic.
    import cmcrameri.cm  # noqa: F401

    np.testing.assert_allclose(
        color_ramps.lut("susceptibility", 257) / 255.0,
        matplotlib.colormaps["cmc.lapaz_r"](np.linspace(0.0, 1.0, 257))[:, :3],
        atol=1 / 255,
    )
    low, high = (color_ramps.sample("susceptibility", p) for p in (0.0, 1.0))
    assert sum(low) > sum(high)
    assert color_ramps.PALETTES["susceptibility"].reference == color_ramps.CRAMERI_REFERENCE


def test_quantity_policy_distinguishes_total_fields_anomalies_and_logarithmic_properties():
    assert (
        color_ramps.quantity_style("total_magnetic_intensity", unit="nT").normalization == "linear"
    )
    assert color_ramps.quantity_style("magnetic_residual", unit="nT").normalization == "symmetric"
    assert color_ramps.quantity_style("resistivity", unit="ohm m").normalization == "log"
    assert color_ramps.quantity_style("concentration_ppm", unit="ppm").normalization == "log"
    assert color_ramps.quantity_style("aspect", unit="degree").normalization == "cyclic"
    assert color_ramps.quantity_style("hillshade", unit="1").ramp == "hillshade"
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


def test_qgis_pseudocolor_styles_are_asked_for_by_quantity():
    style = qgis_project.pseudocolor_style(1.0, 1000.0, quantity="resistivity", unit="ohm m")
    assert style.ramp == color_ramps.stops("resistivity")
    assert style.color_scale is not None and style.color_scale.normalization == "log"
    signed = qgis_project.pseudocolor_style(-5.0, 5.0, quantity="profile_curvature")
    assert signed.ramp == color_ramps.stops("signed_terrain")
    with pytest.raises(ValueError, match="symmetric"):
        qgis_project.pseudocolor_style(-5.0, 9.0, quantity="profile_curvature")


def test_signed_scale_rejects_asymmetric_explicit_bounds():
    with pytest.raises(ValueError, match="symmetric"):
        color_ramps.resolve_scale(
            color_ramps.quantity_style("first_vertical_derivative", unit="nT/m"),
            [-10.0, 0.0, 20.0],
            limits=(-10.0, 20.0),
        )


@pytest.mark.parametrize(
    "quantity", ["resistivity_ohm_m", "rho_a_ohm_m", "rho_a_predicted_ohm_m", "conductivity_s_m"]
)
def test_canonical_electrical_fields_share_the_positive_log_policy(quantity):
    assert color_ramps.quantity_style(quantity).normalization == "log"


@pytest.mark.parametrize("quantity", ["dc_normalised_residual", "ip_normalised_residual"])
def test_canonical_normalized_residuals_keep_physical_zero_center(quantity):
    assert color_ramps.quantity_style(quantity).normalization == "symmetric"
