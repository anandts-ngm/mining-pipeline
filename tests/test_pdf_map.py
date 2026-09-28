import pytest
from shapely.geometry import LineString, box

from mining_pipeline.products import pdf_map


def test_map_geometry_is_clipped_to_the_licence_polygon():
    boundary = box(0, 0, 10, 10)
    crossing = LineString([(-100, 5), (100, 5)])

    clipped = pdf_map._clip_geometries((crossing,), boundary)

    assert len(clipped) == 1
    assert clipped[0].bounds == (0.0, 5.0, 10.0, 5.0)


def test_legend_text_resets_to_black_after_a_coloured_symbol():
    layer = pdf_map.MapLayer(
        name="Strong contrast",
        geometries=(box(0, 0, 1, 1),),
        stroke=(0.8, 0.1, 0.1),
        fill=(0.9, 0.3, 0.3),
    )

    commands = pdf_map._legend_commands(layer, 10, 20)

    assert commands[-3:-1] == ["0 0 0 RG", "0 0 0 rg"]
    assert "Strong contrast" in commands[-1]


def test_map_furniture_labels_remain_visible_after_white_scale_segment():
    scale = pdf_map._scale_bar(10, 20, 1000, 0.1)
    assert scale[-3] == "0 0 0 rg"
    assert "(0)" in scale[-2]
    north = pdf_map._north_arrow(10, 20)
    assert north[0] == "0 0 0 rg"
    assert "(N)" in north[1]


def test_heatmap_legend_is_a_gradient_bar_with_thresholds_and_value_marks():
    ramp = pdf_map.MapColorRamp(
        name="Evidence score",
        colours=((0.1, 0.2, 0.7), (0.2, 0.7, 0.5), (0.8, 0.1, 0.1)),
        ticks=((0.0, "0"), (0.35, "35 C"), (0.55, "55 B"), (0.75, "75 A"), (1.0, "100")),
        marks=((0.37, "min 37"), (0.97, "max 97")),
    )

    commands = pdf_map._color_ramp_legend_commands(ramp, 10, 100)
    joined = "\n".join(commands)

    assert "Evidence score" in joined
    for label in ("35 C", "55 B", "75 A", "min 37", "max 97"):
        assert label in joined
    # The bar is many thin interpolated slices, not one block per stop.
    assert joined.count(" re f") == ramp.segments == 64
    # Two marks: two filled triangles pointing at the bar.
    assert joined.count(" l h f") == 2
    assert pdf_map._interpolate_colour(ramp.colours, 0.0) == pytest.approx((0.1, 0.2, 0.7))
    assert pdf_map._interpolate_colour(ramp.colours, 1.0) == pytest.approx((0.8, 0.1, 0.1))
    assert pdf_map._interpolate_colour(ramp.colours, 0.25) == pytest.approx((0.15, 0.45, 0.6))


def test_close_value_marks_do_not_print_over_each_other():
    ramp = pdf_map.MapColorRamp(
        name="Evidence score",
        colours=((0.1, 0.2, 0.7), (0.8, 0.1, 0.1)),
        ticks=((0.0, "0"), (1.0, "100")),
        marks=((0.40, "min 40"), (0.43, "max 43")),
    )
    commands = pdf_map._color_ramp_legend_commands(ramp, 10, 100, width=150.0)
    label_x = [
        float(command.split()[4])
        for command in commands
        if command.startswith("BT /F1 5 Tf") and ("min 40" in command or "max 43" in command)
    ]
    assert len(label_x) == 2
    assert label_x[1] - label_x[0] >= 6 * 2.6


def test_map_labels_are_drawn_with_a_white_halo():
    commands = pdf_map.pdf_text_halo(10.0, 20.0, "0001 97", 6)
    assert commands[0].startswith("1 1 1 RG")
    assert " 1 Tr " in commands[1]
    assert " 0 Tr " in commands[3]
    assert commands[2] == "0 0 0 RG"


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"segments": 1}, "segments"),
        ({"marks": ((1.5, "x"),)}, "mark positions"),
        ({"marks": ((0.5, " "),)}, "mark labels"),
    ],
)
def test_color_ramp_validation_covers_segments_and_marks(kwargs, match):
    ramp = pdf_map.MapColorRamp(
        name="Evidence score",
        colours=((0.1, 0.2, 0.7), (0.8, 0.1, 0.1)),
        ticks=((0.0, "0"), (1.0, "100")),
        **kwargs,
    )
    with pytest.raises(ValueError, match=match):
        pdf_map._validate_color_ramps((ramp,))


def test_dense_labels_are_placed_without_overlap():
    first = pdf_map._label_position(
        100,
        100,
        "0001",
        map_left=0,
        map_bottom=0,
        map_width=200,
        map_height=200,
        occupied=[],
    )
    second = pdf_map._label_position(
        100,
        100,
        "0002",
        map_left=0,
        map_bottom=0,
        map_width=200,
        map_height=200,
        occupied=[first[2]],
    )

    assert not pdf_map._boxes_overlap(first[2], second[2])


def test_generic_geopackage_palette_uses_outlines_not_pastel_fills(tmp_path):
    import geopandas as gpd

    package = tmp_path / "layers.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(0, 0, 1, 1)], crs="EPSG:32647"
    ).to_file(package, layer="first")
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(2, 0, 3, 1)], crs="EPSG:32647"
    ).to_file(package, layer="second", mode="a")

    layers = pdf_map.layers_from_geopackages((package,))

    assert len(layers) == 2
    assert layers[0].stroke != layers[1].stroke
    assert all(layer.fill is None for layer in layers)
