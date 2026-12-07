"""Grids drawn and contoured between their cell centres (``products.between_centres``), the
owner's exception of 2 December 2026 to drawing every grid cell for cell."""

import numpy as np
import pytest
from affine import Affine

from mining_pipeline.products import between_centres

#: A north-up grid of 10 m cells whose north-west corner is at (1000, 2000).
TRANSFORM = Affine(10.0, 0.0, 1000.0, 0.0, -10.0, 2000.0)


def _mapped_area(values, transform=TRANSFORM):
    """The union of the cells holding a value, as one geometry."""

    import shapely
    from shapely.geometry import box

    rows, columns = np.nonzero(np.isfinite(values))
    return shapely.union_all(
        [
            box(
                transform.c + c * transform.a,
                transform.f + (r + 1) * transform.e,
                transform.c + (c + 1) * transform.a,
                transform.f + r * transform.e,
            )
            for r, c in zip(rows, columns, strict=True)
        ]
    )


def test_a_cell_drawn_between_centres_keeps_its_own_value_and_never_leaves_its_neighbours():
    values = np.array([[0.0, 4.0, 8.0], [2.0, 6.0, 10.0], [4.0, 8.0, 12.0]])
    drawn = between_centres.fine(values, 5)
    assert drawn.shape == (15, 15)
    # At an odd factor the middle square of each cell is the cell's own value.
    assert drawn[2::5, 2::5] == pytest.approx(values)
    # Between four centres the drawing is bilinear: half-way along a row between 0 and 4.
    linear = between_centres.fine(np.array([[0.0, 4.0], [0.0, 4.0]]), 4)
    assert linear[0] == pytest.approx([0.0, 0.0, 0.5, 1.5, 2.5, 3.5, 4.0, 4.0])
    # Every drawn value lies within the cells' own range: each peak and low is a cell's.
    assert drawn.min() >= values.min() and drawn.max() <= values.max()


def test_the_drawing_reaches_the_edge_of_the_mapped_cells_and_no_further():
    values = np.array([[1.0, 3.0, np.nan], [5.0, 7.0, np.nan], [np.nan, np.nan, np.nan]])
    drawn = between_centres.fine(values, 4)
    mapped = np.repeat(np.repeat(np.isfinite(values), 4, axis=0), 4, axis=1)
    # Every square of a mapped cell is drawn, none of an unmapped one.
    assert (np.isfinite(drawn) == mapped).all()
    # Along the edge the drawing runs in line with the edge centres (renormalised weights), so
    # the outer quarter of the corner cell is its own value, not blended towards a blank.
    assert drawn[0, 0] == pytest.approx(1.0)
    assert drawn[7, 7] == pytest.approx(7.0)


def test_nothing_is_drawn_across_the_corner_of_two_unmapped_cells():
    # Two mapped cells touching only at a corner: neither borrows the other's value.
    values = np.array([[1.0, np.nan], [np.nan, 9.0]])
    drawn = between_centres.fine(values, 4)
    assert np.nanmax(drawn[:4, :4]) == pytest.approx(1.0)
    assert np.nanmin(drawn[4:, 4:]) == pytest.approx(9.0)


def test_a_logarithmic_field_is_interpolated_in_its_logarithm():
    drawn = between_centres.fine(np.array([[1.0, 100.0], [1.0, 100.0]]), 2, log=True)
    # The square half-way between the two centres along the row: a quarter of a cell from the
    # first, so log10 is 0.5 there, 10 ** 0.5.
    assert drawn[0, 1] == pytest.approx(10.0**0.5)
    assert drawn[0, 2] == pytest.approx(10.0**1.5)


def test_contours_lie_between_mapped_centres_and_never_enter_an_unmapped_cell():
    rng = np.random.default_rng(0)
    values = rng.normal(size=(30, 40)).cumsum(axis=0).cumsum(axis=1)
    values[10:15, 12:20] = np.nan
    values[:, :3] = np.nan
    values[25, 30] = np.nan
    levels = list(np.linspace(np.nanmin(values), np.nanmax(values), 9)[1:-1])
    lines = between_centres.contour_lines(values, TRANSFORM, levels)
    assert lines and [line.level for line in lines] == sorted(line.level for line in lines)
    area = _mapped_area(values)
    for line in lines:
        assert area.buffer(1e-6).contains(line.geometry), line.level
    # A level the grid does not reach draws nothing.
    assert between_centres.contour_lines(values, TRANSFORM, [1e9]) == []


def test_a_contour_crosses_between_two_centres_where_linear_interpolation_reaches_it():
    values = np.array([[0.0, 10.0], [0.0, 10.0]])
    (line,) = between_centres.contour_lines(values, TRANSFORM, [2.5])
    xs = {round(x, 9) for x, _ in line.geometry.geoms[0].coords}
    # The centres are at x 1005 and 1015: a quarter of the way from the first.
    assert xs == {1007.5}


def test_the_ground_each_layer_leads_is_shared_out_without_gaps_or_overlaps():
    import shapely

    x = np.linspace(0.0, 1.0, 20)
    first = np.tile(x, (12, 1))
    second = 1.0 - first
    third = np.full_like(first, 0.55)
    stack = np.array([first, second, third])
    stack[:, 0, 0] = np.nan
    regions = between_centres.leading(stack, TRANSFORM)
    assert all(not region.is_empty for region in regions)
    for a in range(3):
        for b in range(a + 1, 3):
            assert shapely.intersection(regions[a], regions[b]).area < 1e-6
    # Together they cover the ground between the mapped centres; the cell nothing maps is in
    # none of them.
    hull = between_centres.band(np.where(np.isfinite(stack[0]), 0.0, np.nan), TRANSFORM, -1.0)
    assert shapely.union_all(regions).area == pytest.approx(hull.area, rel=1e-6)
    # Where two layers tie, the earlier takes the ground, as numpy.argmax gives it.
    tied = between_centres.leading(np.array([first, first]), TRANSFORM)
    assert not tied[0].is_empty and tied[1].is_empty


def test_the_levels_are_the_processing_standards_with_their_reasons():
    from mining_pipeline.core.interpretation.deposit_bands import EVIDENCE_BANDS
    from mining_pipeline.core.processing_standard import processing_standard

    standard = between_centres.display_standard()
    assert standard.interpolation == "linear between cell centres"
    assert standard.deposit_maps.weight_levels == (0.25, 0.5, 0.75)
    # The Bayes factors are the bounds of Kass and Raftery's bands, the deposit bands' own.
    assert sorted(standard.deposit_maps.factor_levels) == sorted(b for b, _ in EVIDENCE_BANDS)
    assert standard.zonation.cell_quantiles == (0.5, 0.9)
    assert standard.zonation.probability_levels == (0.5, 0.9)
    assert standard.zonation.index_levels == (0.0,)
    basis = processing_standard()[between_centres.STANDARD_KEY]["basis"]
    assert basis["deposit_maps.weight_levels"].startswith("Judgement:")
    assert "Kass and Raftery" in basis["deposit_maps.factor_levels"]
    assert "Numerical Recipes" in basis["interpolation"] and "Watson" in basis["interpolation"]


def test_a_standard_value_without_its_reason_is_refused(monkeypatch):
    import json

    from mining_pipeline.core import processing_standard as module

    document = json.loads(module.methodology_resource_bytes(module.STANDARD_FILE))
    del document[module.MAP_DISPLAY]["basis"]["zonation.probability_levels"]
    monkeypatch.setattr(
        module, "methodology_resource_bytes", lambda name: json.dumps(document).encode("utf-8")
    )
    module.processing_standard.cache_clear()
    try:
        with pytest.raises(ValueError, match="zonation.probability_levels"):
            module.processing_standard()
    finally:
        monkeypatch.undo()
        module.processing_standard.cache_clear()


def test_an_outline_layer_lists_each_level_as_a_class_hidden_when_the_page_opens():
    values = np.tile(np.linspace(0.0, 1.0, 10), (6, 1))
    lines = between_centres.contour_lines(values, TRANSFORM, [0.25, 0.75])
    layer = between_centres.outline_layer(
        "Test · relative weight, contours",
        [(f"weight:{line.level:g}", f"relative weight {line.level:g}", "#336699", line.geometry)
         for line in lines],
    )  # fmt: skip
    assert layer is not None and layer["visible_default"] is False
    assert [item["key"] for item in layer["classes"]] == ["weight:0.25", "weight:0.75"]
    assert {ring["cls"] for ring in layer["rings"]} == {"weight:0.25", "weight:0.75"}
    assert all(len(ring["pts"]) > 1 for ring in layer["rings"])
    assert between_centres.outline_layer("Nothing", []) is None


def test_a_sheet_draws_a_surface_between_its_centres_at_the_pages_resolution():
    from mining_pipeline.products import color_ramps, map_sheets

    values = np.array([[0.0, 1.0], [1.0, 2.0]])
    figure = map_sheets.new_sheet()
    axes = figure.add_axes((0.1, 0.1, 0.5, 0.8))
    axes.set_xlim(0.0, 20.0)
    axes.set_ylim(0.0, 20.0)
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("relative_weight", unit="1"), values, limits=(0.0, 2.0)
    )
    image = map_sheets.draw_surface(axes, values, (0.0, 20.0, 0.0, 20.0), scale)
    assert image is not None
    drawn = image.get_array()
    # Each 10 m cell spans hundreds of page pixels, so it is split into the most squares the
    # standard allows, each interpolated between the centres: no longer two blocks of colour.
    assert drawn.shape[:2] == (16, 16)
    assert len({tuple(pixel) for pixel in drawn.reshape(-1, 4)}) > 4
    assert tuple(image.get_extent()) == (0.0, 20.0, 0.0, 20.0)


def test_a_sheet_draws_a_map_of_classes_between_its_centres_on_the_surfaces_squares():
    """The deposit maps' model ranked first and their coverage are drawn as images on the
    squares a surface is drawn on (the owner's request of 7 December 2026, the contours left to
    the 3-D view): each layer interpolated between the centres, each square in the colour of
    its class, blank where a layer holds no value; the classes drawn are returned for the key."""

    from mining_pipeline.products import map_sheets

    first = np.array([[np.nan, 0.0], [1.0, 0.0]])
    second = np.array([[0.0, 1.0], [0.0, 1.0]])
    figure = map_sheets.new_sheet()
    axes = figure.add_axes((0.1, 0.1, 0.5, 0.8))
    axes.set_xlim(0.0, 20.0)
    axes.set_ylim(0.0, 20.0)
    colours = {0: "#ff0000", 1: "#0000ff", 2: "#00ff00"}
    image, drawn = map_sheets.draw_classes(axes, [first, second], (0.0, 20.0, 0.0, 20.0), colours)
    assert image is not None and drawn == [0, 1]
    pixels = np.asarray(image.get_array())
    assert pixels.shape == (16, 16, 4)
    assert tuple(image.get_extent()) == (0.0, 20.0, 0.0, 20.0)
    # The cell nothing observes stays blank; the west of the south row is the first layer's,
    # the east the second's, each in its class's colour.
    assert pixels[0, 0, 3] == 0
    assert tuple(pixels[-1, 0]) == (255, 0, 0, 255)
    assert tuple(pixels[-1, -1]) == (0, 0, 255, 255)
    counts = np.array([[0.0, 1.0], [1.0, 2.0]])
    _image, rounded = map_sheets.draw_classes(
        axes, [counts], (0.0, 20.0, 0.0, 20.0), colours,
        classify=lambda layers: np.floor(layers[0] + 0.5),
    )  # fmt: skip
    assert rounded == [0, 1, 2]


def test_a_continuous_grid_is_contoured_at_a_round_interval_chosen_from_its_stretch():
    """The interval is the smallest 1, 2, 2.5 or 5 times a power of ten spanning the colour
    stretch in at most twelve intervals; every fifth level from zero is an index contour, and
    beyond the stretch only index contours are drawn, at the interval the rule gives the whole
    range where that is wider."""

    assert between_centres.nice_interval(-150.0, 300.0) == 50.0
    assert between_centres.nice_interval(0.0, 0.5) == pytest.approx(0.05)
    assert between_centres.nice_interval(-90.0, 90.0) == 20.0
    assert between_centres.nice_interval(1.0, 1.0) is None
    values = np.array([[-200.0, -100.0, 0.0], [100.0, 250.0, 2000.0]])
    levels = between_centres.grid_levels(values, -150.0, 300.0)
    assert (levels.interval, levels.outer_interval) == (50.0, 250.0)
    inside = [level for level in levels.levels if -150.0 <= level <= 300.0]
    assert inside == [-150.0 + 50.0 * step for step in range(10)]
    flags = dict(zip(levels.levels, levels.index, strict=True))
    assert [level for level in inside if flags[level]] == [0.0, 250.0]
    beyond = [level for level in levels.levels if level < -150.0 or level > 300.0]
    assert beyond == [500.0, 750.0, 1000.0, 1250.0, 1500.0, 1750.0, 2000.0]
    assert all(flags[level] for level in beyond)
    standard = between_centres.display_standard().continuous_grids
    assert (standard.interval_steps, standard.most_intervals, standard.index_every) == (
        (1.0, 2.0, 2.5, 5.0),
        12,
        5,
    )
