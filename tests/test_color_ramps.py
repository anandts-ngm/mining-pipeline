import base64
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
        ("susceptibility", ["#210d70", "#9bd646", "#b826a1"]),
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
            "geophysics rainbow",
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
    # Susceptibility, like the magnetic field maps, takes the geophysics rainbow, whose lightness
    # rises and falls by design.
    ["chargeability", "resistivity", "geochemistry", "slope", "magnitude"],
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
    assert record["version"] == color_ramps.STYLE_VERSION == "6.0.0"
    assert record["palette_name"] == "RdBu_r"
    assert record["palette_reference"] == color_ramps.COLORBREWER_REFERENCE
    assert "cmcrameri-" in record["palette_version"]
    with pytest.raises(ValueError, match="regenerate"):
        color_ramps.color_scale_from_dict({**record, "version": "3.0.0"})


def test_magnetic_fields_and_susceptibility_take_the_geophysics_rainbow():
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
    # Susceptibility is drawn in the same rainbow, so every magnetic quantity reads alike: low
    # indigo, the most magnetic ground red to magenta.
    np.testing.assert_array_equal(
        color_ramps.lut("susceptibility", 257), color_ramps.lut("magnetic_field", 257)
    )
    assert (
        color_ramps.PALETTES["susceptibility"].reference == color_ramps.GEOPHYSICS_RAINBOW_REFERENCE
    )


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


def _lab(colours):
    from skimage.color import rgb2lab

    return rgb2lab(np.asarray(colours, float).reshape(-1, 1, 3)).reshape(-1, 3)


def _nearest(colour, colours) -> float:
    from skimage.color import deltaE_ciede2000

    return float(deltaE_ciede2000(np.repeat(_lab([colour]), len(colours), 0), _lab(colours)).min())


def test_the_historical_holes_sage_stands_apart_from_everything_a_view_or_sheet_draws():
    """The historical holes' colour lies far (CIEDE2000) from the current holes' magenta, from
    every deposit-model colour and the barren grey (a hole's stretch inside a deposit body takes
    that body's colour), from the proposed holes and trenches, the coincidence, trench, boundary
    and area colours, and no nearer than 14 to any palette data is drawn in; and it is light
    enough to read inside a trace's dark rim and against the view's dark backdrop."""

    from mining_pipeline.products import map_sheets

    hex_rgb = color_ramps.hex_to_rgb
    sage = hex_rgb(color_ramps.HISTORICAL_HOLE_COLOUR)

    def ramp(key):
        return [color_ramps.sample(key, t) for t in np.linspace(0, 1, 129)]

    geology = [
        matplotlib.colormaps[name](i)[:3]
        for name in color_ramps.GEOLOGY_PALETTES
        for i in range(matplotlib.colormaps[name].N)
    ]
    terrain = [matplotlib.colormaps["terrain"](0.25 + 0.75 * t)[:3] for t in np.linspace(0, 1, 129)]
    palettes = {
        "YlOrRd": ramp("geochemistry"),
        "viridis": ramp("resistivity"),
        "plasma": ramp("chargeability"),
        "rainbow": ramp("magnetic_field"),
        "RdBu_r": ramp("signed_geophysics"),
        "greys": ramp("hillshade"),
        "terrain": terrain,
        "geology": geology,
    }
    for name, colours in palettes.items():
        assert _nearest(sage, colours) > 14.0, name
    assert _nearest(sage, [hex_rgb(color_ramps.DRILL_TRACE_COLOUR)]) > 55
    # 15.3 from the polymetallic vein's sea green: no green of the deposit colours' band lies 17
    # from the sage while keeping the band's other distances.
    assert _nearest(sage, [hex_rgb(c) for c in color_ramps.DEPOSIT_MODEL_COLOURS.values()]) > 15
    assert _nearest(sage, [hex_rgb(color_ramps.DEPOSIT_BARREN_COLOUR)]) > 20
    assert _nearest(sage, [hex_rgb(color_ramps.PROPOSED_HOLE_COLOUR)]) > 25
    assert _nearest(sage, [hex_rgb(color_ramps.PROPOSED_TRENCH_COLOUR)]) > 25
    for colour in (
        color_ramps.COINCIDENCE_COLOUR,
        color_ramps.TRENCH_COLOUR,
        map_sheets.BOUNDARY_COLOUR,
        map_sheets.AREA_COLOUR,
    ):
        assert _nearest(sage, [hex_rgb(colour)]) > 25, colour
    assert _nearest(sage, [hex_rgb(color_ramps.DRILL_TRACE_HALO)]) > 50
    assert _lab([sage])[0][0] > 60
    assert color_ramps.hole_colour(True) == color_ramps.HISTORICAL_HOLE_COLOUR
    assert color_ramps.hole_colour(False) == color_ramps.DRILL_TRACE_COLOUR


def test_an_ip_line_has_one_colour_apart_from_every_other_line_and_every_data_palette():
    """The surveyed IP lines take one colour everywhere (consistency audit of 7 December 2026,
    F13), at least 19 CIEDE2000 from every other line a page or view draws and 20 from every
    palette data is drawn in; for protan and deutan readers still 10 from every other line."""

    from mining_pipeline.products import magnetic_grids, map_sheets
    from tests.helpers.colour_vision import ciede2000, simulated

    hex_rgb = color_ramps.hex_to_rgb
    orchid = hex_rgb(color_ramps.IP_LINE_COLOUR)
    lines = [
        color_ramps.DRILL_TRACE_COLOUR, color_ramps.HISTORICAL_HOLE_COLOUR,
        color_ramps.PROPOSED_HOLE_COLOUR, color_ramps.TRENCH_COLOUR,
        color_ramps.PROPOSED_TRENCH_COLOUR, *color_ramps.PROPOSED_SURVEY_COLOURS.values(),
        map_sheets.BOUNDARY_COLOUR, map_sheets.AREA_COLOUR, magnetic_grids.COVERAGE_COLOUR,
    ]  # fmt: skip
    assert _nearest(orchid, [hex_rgb(colour) for colour in lines]) > 19.0
    for kind in ("protan", "deutan"):
        seen = min(
            ciede2000(simulated(orchid, kind), simulated(hex_rgb(colour), kind)) for colour in lines
        )
        assert seen > 10.0, kind
    for key in ("geochemistry", "resistivity", "chargeability", "magnetic_field",
                "signed_geophysics", "hillshade"):  # fmt: skip
        colours = [color_ramps.sample(key, t) for t in np.linspace(0, 1, 129)]
        assert _nearest(orchid, colours) > 20.0, key


def test_a_deposit_model_has_one_colour_and_a_model_without_one_is_refused():
    assert color_ramps.deposit_colour("porphyry_cu_mo") == "#f58d58"
    assert color_ramps.deposit_colour("porphyry_cu_mo", barren=True) == (
        color_ramps.DEPOSIT_BARREN_COLOUR
    )
    assert color_ramps.deposit_colour(None, barren=True) == color_ramps.DEPOSIT_BARREN_COLOUR
    with pytest.raises(ValueError, match="no colour"):
        color_ramps.deposit_colour("unknown_model")


#: Each deposit model's hue window in OKLCH degrees, as the colour comment gives it: the
#: commodity's colour where a convention gives one (Jmol's gold, copper, iron and molybdenum),
#: judgement elsewhere.
DEPOSIT_HUE_WINDOWS = {
    "intrusion_related_gold": (78, 100),
    "epithermal_ag_au": (100, 125),
    "porphyry_cu_mo": (45, 70),
    "fe_zn_skarn": (25, 48),
    "buried_intrusion": (340, 375),
    "cu_zn_vms": (310, 345),
    "greisen": (275, 315),
    "pyritic_silicified_replacement": (235, 280),
    "porphyry_mo": (195, 240),
    "polymetallic_vein": (165, 200),
    "cu_au_skarn": (135, 168),
}


def test_the_deposit_colours_are_one_family_each_in_its_commoditys_hue():
    """Every deposit-model colour lies in one band of OKLab lightness (0.62 to 0.80) and OKLCH
    chroma (0.12 to 0.16), so none is grey, pastel or dark beside another (the owner's request of
    4 December 2026 for colours in harmony, bold and clear), each in its commodity's hue window;
    the gold is the lightest of the warm colours, the epithermal's electrum darker than it and
    the Fe-Zn skarn's iron red darker than the porphyry's copper."""

    assert set(color_ramps.DEPOSIT_MODEL_COLOURS) == set(DEPOSIT_HUE_WINDOWS)
    lightness = {}
    for model, colour in color_ramps.DEPOSIT_MODEL_COLOURS.items():
        light, chroma, hue = color_ramps.oklch(colour)
        lightness[model] = light
        assert 0.615 <= light <= 0.805 and 0.115 <= chroma <= 0.165, model
        low, high = DEPOSIT_HUE_WINDOWS[model]
        assert low - 0.5 <= (hue if hue >= low - 1 else hue + 360) <= high + 0.5, (model, hue)
    assert lightness["intrusion_related_gold"] >= 0.76
    assert lightness["epithermal_ag_au"] < lightness["intrusion_related_gold"] - 0.1
    assert lightness["fe_zn_skarn"] < lightness["porphyry_cu_mo"] - 0.1


def test_the_deposit_colours_stay_apart_for_every_reader_and_from_what_they_are_drawn_beside():
    """The model colours lie 18 CIEDE2000 or more apart, 7.9 or more for protan and deutan
    readers and 6 for tritan readers (Machado, Oliveira and Fernandes 2009); and they keep clear
    of what a body is drawn beside: the white glow, the coincidence blue, the holes and trenches,
    the relief grey and the backdrop. The barren grey, which only the maps draw beside them, lies
    24.5 or more from each (24.8 from the VMS's magenta: a search holding it to 25 cost the
    colour-blind readers 0.8 of their nearest pair)."""

    from itertools import combinations

    from mining_pipeline.products import map_sheets
    from tests.helpers.colour_vision import ciede2000, simulated

    hex_rgb = color_ramps.hex_to_rgb
    models = [hex_rgb(value) for value in color_ramps.DEPOSIT_MODEL_COLOURS.values()]
    pairs = list(combinations(models, 2))
    assert min(ciede2000(a, b) for a, b in pairs) >= 18.0
    for kind, least in (("protan", 7.9), ("deutan", 7.9), ("tritan", 6.0)):
        seen = min(ciede2000(simulated(a, kind), simulated(b, kind)) for a, b in pairs)
        assert seen >= least, (kind, seen)
    beside = {
        color_ramps.DEPOSIT_GLOW_COLOUR: 28.0,
        color_ramps.COINCIDENCE_COLOUR: 15.0,
        color_ramps.DRILL_TRACE_COLOUR: 15.0,
        color_ramps.HISTORICAL_HOLE_COLOUR: 15.0,
        color_ramps.PROPOSED_HOLE_COLOUR: 17.5,
        color_ramps.TRENCH_COLOUR: 15.0,
        color_ramps.PROPOSED_TRENCH_COLOUR: 27.0,
        color_ramps.DEPOSIT_BARREN_COLOUR: 24.5,
        map_sheets.BOUNDARY_COLOUR: 17.0,
        color_ramps.RELIEF_COLOUR: 22.0,
        "#4a5868": 29.0,  # the top of the page's backdrop
    }
    for colour, least in beside.items():
        nearest = min(ciede2000(hex_rgb(colour), model) for model in models)
        assert nearest >= least, (colour, nearest)


def test_a_shell_takes_its_levels_colour_on_its_quantitys_fixed_scale():
    """A shell's level is placed on its quantity's fixed logarithmic scale: susceptibility and
    magnetisation amplitude on 10^-5 to 10^-1 SI, chargeability on 1 to 100 mV/V, resistivity on
    1 to 100,000 ohm m, and a conductor by the resistivity it is (1000 over its mS/m, or 1 over
    its S/m); a level beyond either end takes that end's colour, and a level in a unit the scale
    does not know, or no level, is refused."""

    position = color_ramps.shell_scale_position
    assert position("susceptibility", 0.01, "SI") == pytest.approx(0.75)
    assert position("mvi_amplitude", 1e-3) == pytest.approx(0.5)
    assert position("chargeability", 10.0, "mV/V") == pytest.approx(0.5)
    assert position("resistivity", 1000.0, "ohm m") == pytest.approx(0.6)
    assert position("conductivity", 1.0, "mS/m") == position("resistivity", 1000.0, "ohm m")
    assert position("conductivity", 0.001, "S/m") == position("conductivity", 1.0)
    assert position("susceptibility", 0.5, "SI") == 1.0
    assert position("chargeability", 0.0, "mV/V") == 0.0
    assert position("conductivity", 0.0, "mS/m") == 1.0
    assert color_ramps.shell_scale_colour("chargeability", 100.0) == color_ramps.sample(
        "chargeability", 1.0
    )
    with pytest.raises(ValueError, match="mV/V"):
        position("chargeability", 10.0, "%")
    with pytest.raises(ValueError, match="finite level"):
        position("susceptibility", None)
    with pytest.raises(ValueError, match="no shell scale"):
        position("deposit_body", 0.01, "SI")
    for name, scale in color_ramps.SHELL_SCALES.items():
        assert scale.palette == color_ramps.palette_of(name) and scale.basis


def test_a_value_on_a_shell_scale_takes_the_colour_its_shell_is_drawn_in():
    """A section drawn on a shell scale colours each value as a shell at that level is drawn: the
    scale's palette brought into the solids' band, a value beyond either end (zero and below
    too) at that end, a conductor at the resistivity it is, and a value that is no number left
    transparent; the band keeps every colour in the solids' lightness and chroma."""

    from mining_pipeline.products.scene_compose import shell_colour

    values = np.array([[10.0, 100.0, 0.5, 0.0, -3.0, np.nan]])
    rgba = color_ramps.shell_scale_rgba(values, "chargeability", "mV/V")
    band = color_ramps.shell_scale_band("chargeability")
    assert rgba.shape == (1, 6, 4) and rgba.dtype == np.uint8
    assert rgba[0, :, 3].tolist() == [255, 255, 255, 255, 255, 0]
    assert rgba[0, 0, :3].tolist() == band[128].tolist()
    assert rgba[0, 1, :3].tolist() == band[-1].tolist()
    assert all(rgba[0, k, :3].tolist() == band[0].tolist() for k in (2, 3, 4))
    for quantity, level, unit in (
        ("chargeability", 12.5, "mV/V"),
        ("susceptibility", 0.02, "SI"),
        ("resistivity", 3000.0, "ohm m"),
    ):
        drawn = np.round(np.asarray(shell_colour(quantity, level, unit)) * 255)
        assert (
            np.abs(color_ramps.shell_scale_rgba([level], quantity, unit)[0, :3] - drawn).max() <= 3
        )
    conductor = color_ramps.shell_scale_rgba([10.0, 0.0], "conductivity", "mS/m")
    assert (
        conductor[:, :3].tolist()
        == color_ramps.shell_scale_rgba([100.0, 1e9], "resistivity")[:, :3].tolist()
    )
    for name in color_ramps.SHELL_SCALES:
        drawn = np.array(
            [color_ramps.oklch(tuple(c / 255)) for c in color_ramps.shell_scale_band(name)]
        )
        assert drawn[:, 0].min() >= 0.555 and drawn[:, 0].max() <= 0.865
        assert drawn[:, 1].max() <= 0.165


def test_a_shell_scale_legend_gives_the_bar_its_colours_and_decades():
    """The legend's bar of a shell scale is written whole by the pipeline: its colours as the
    solids draw them, evenly from the scale's minimum to its maximum, and a tick at each decade
    with its place along the bar and its text, powers of ten beyond 1000 and below 1."""

    legend = color_ramps.shell_scale_legend("susceptibility")
    band = color_ramps.shell_scale_band("susceptibility")
    assert (legend["unit"], legend["minimum"], legend["maximum"], legend["normalization"]) == (
        "SI",
        1e-5,
        0.1,
        "log",
    )
    assert len(legend["colours"]) == color_ramps.SHELL_BAR_COLOURS
    assert legend["colours"][0] == "#{:02x}{:02x}{:02x}".format(*band[0])
    assert legend["colours"][-1] == "#{:02x}{:02x}{:02x}".format(*band[-1])
    # The whole band rides with the bar, for the sections and volumes the page colours itself.
    carried = np.frombuffer(base64.b64decode(legend["band"]), dtype=np.uint8).reshape(-1, 3)
    assert np.array_equal(carried, band)
    assert [(d["text"], d["position"]) for d in legend["decades"]] == [
        ("10⁻⁵", 0.0),
        ("10⁻⁴", 0.25),
        ("10⁻³", 0.5),
        ("10⁻²", 0.75),
        ("10⁻¹", 1.0),
    ]
    assert [d["text"] for d in color_ramps.shell_scale_legend("chargeability")["decades"]] == [
        "1",
        "10",
        "100",
    ]
    resistivity = color_ramps.shell_scale_legend("resistivity")["decades"]
    assert [d["text"] for d in resistivity] == ["1", "10", "100", "1000", "10⁴", "10⁵"]
    assert [d["position"] for d in resistivity] == pytest.approx([0, 0.2, 0.4, 0.6, 0.8, 1])


def test_a_solid_keeps_its_hue_in_the_band_the_deposit_bodies_share():
    """``solid_colour`` keeps a colour's hue and brings its lightness and chroma into the band:
    the ramps' darkest ends lighten, their most saturated colours calm, and a colour already in
    the band barely moves; OKLCH reads and writes sRGB both ways."""

    for colour in ("#d92121", "#0d0887", "#fdcb26", "#f58d58"):
        rgb = color_ramps.hex_to_rgb(colour)
        light, chroma, hue = color_ramps.oklch(color_ramps.from_oklch(*color_ramps.oklch(rgb)))
        assert (light, chroma, hue) == pytest.approx(color_ramps.oklch(rgb), abs=1e-4)
        solid = color_ramps.oklch(color_ramps.solid_colour(rgb))
        assert 0.56 - 1e-6 <= solid[0] <= 0.86 + 1e-6 and solid[1] <= 0.16 + 1e-6
        assert abs((solid[2] - hue + 180) % 360 - 180) < 1.0
    deep = color_ramps.oklch(color_ramps.solid_colour(color_ramps.hex_to_rgb("#0d0887")))
    assert deep[0] == pytest.approx(0.56, abs=1e-3)
    banded = color_ramps.hex_to_rgb(color_ramps.DEPOSIT_MODEL_COLOURS["porphyry_cu_mo"])
    from tests.helpers.colour_vision import ciede2000

    assert ciede2000(banded, color_ramps.solid_colour(banded)) < 2.0
