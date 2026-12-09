"""Grids drawn between their cell centres (``products.between_centres``), the owner's
exception of 2 December 2026 to drawing every grid cell for cell."""

import numpy as np
import pytest

from mining_pipeline.products import between_centres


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


def test_the_rules_are_the_processing_standards_with_their_reasons():
    from mining_pipeline.core.processing_standard import processing_standard

    standard = between_centres.display_standard()
    assert standard.interpolation == "linear between cell centres"
    assert standard.subdivision_max == 8
    basis = processing_standard()[between_centres.STANDARD_KEY]["basis"]
    assert basis["subdivision_max"].startswith("Judgement:")
    assert "Numerical Recipes" in basis["interpolation"]


def test_a_standard_value_without_its_reason_is_refused(monkeypatch):
    import json

    from mining_pipeline.core import processing_standard as module

    document = json.loads(module.methodology_resource_bytes(module.STANDARD_FILE))
    del document[module.MAP_DISPLAY]["basis"]["subdivision_max"]
    monkeypatch.setattr(
        module, "methodology_resource_bytes", lambda name: json.dumps(document).encode("utf-8")
    )
    module.processing_standard.cache_clear()
    try:
        with pytest.raises(ValueError, match="subdivision_max"):
            module.processing_standard()
    finally:
        monkeypatch.undo()
        module.processing_standard.cache_clear()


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
    squares a surface is drawn on, without contours: each layer interpolated between the
    centres, each square in the colour of its class, blank where a layer holds no value; the
    classes drawn are returned for the key."""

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
