from shapely.geometry import LineString, box

from mining_pipeline.core import pdf_map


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


def test_heatmap_legend_is_compact_and_carries_decision_thresholds():
    ramp = pdf_map.MapColorRamp(
        name="Evidence score",
        colours=((0.1, 0.2, 0.7), (0.2, 0.7, 0.5), (0.8, 0.1, 0.1)),
        ticks=((0.0, "0"), (0.35, "35 C"), (0.55, "55 B"), (0.75, "75 A"), (1.0, "100")),
    )

    commands = pdf_map._color_ramp_legend_commands(ramp, 10, 100)
    joined = "\n".join(commands)

    assert "Evidence score" in joined
    assert "35 C" in joined
    assert "55 B" in joined
    assert "75 A" in joined
    assert joined.count(" re f") == len(ramp.colours)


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
