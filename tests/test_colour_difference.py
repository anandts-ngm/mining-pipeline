"""Colour differences as a reader sees them: L*a*b*, CIEDE2000 and the nearest colour far
enough from those taken."""

import numpy as np
import pytest

from mining_pipeline.products import color_ramps, colour_difference


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ((50.0, 2.6772, -79.7751), (50.0, 0.0, -82.7485), 2.0425),
        ((50.0, 0.0, 0.0), (50.0, -1.0, 2.0), 2.3669),
        ((50.0, 2.49, -0.001), (50.0, -2.49, 0.0009), 7.1792),
        ((50.0, 2.49, -0.001), (50.0, -2.49, 0.0011), 7.2195),
        ((50.0, 2.5, 0.0), (73.0, 25.0, -18.0), 27.1492),
        ((50.0, 2.5, 0.0), (50.0, 3.1736, 0.5854), 1.0),
        ((60.2574, -34.0099, 36.2677), (60.4626, -34.1751, 39.4387), 1.2644),
    ],
)
def test_the_colour_difference_is_ciede2000_as_its_authors_tabulate_it(first, second, expected):
    """Pairs from Sharma, Wu and Dalal's (2005) table of test data, including the hue wrapping
    across 0 degrees and the achromatic pair, in both orders."""

    assert colour_difference.ciede2000(first, second) == pytest.approx(expected, abs=1e-4)
    assert colour_difference.ciede2000(second, first) == pytest.approx(expected, abs=1e-4)


def test_the_lab_colours_are_those_the_colour_science_library_gives():
    skimage_color = pytest.importorskip("skimage.color")
    colours = ["#ffffff", "#000000", "#fcf0ca", "#c09070", "#1b256b", "#73b173"]
    expected = skimage_color.rgb2lab(
        np.array([color_ramps.hex_to_rgb(colour) for colour in colours]).reshape(1, -1, 3)
    ).reshape(-1, 3)
    assert colour_difference.lab(colours) == pytest.approx(expected, abs=1e-3)


def test_a_distinct_colour_is_the_nearest_far_enough_from_every_colour_taken():
    """The nearest colour on the search grid lying the distance or more from every colour taken:
    none nearer is far enough, it is the same each time, and with nothing taken near it, it is
    the grid colour nearest the colour itself."""

    taken = ["#fcf0ca", "#c09070", "#f28093", "#a4d6a4", "#73b173"]
    chosen = colour_difference.distinct_colour("#fcf0ca", taken, distance=15.0)

    names, grid = colour_difference._search_grid()
    used = colour_difference.lab(taken)
    to_chosen = colour_difference.ciede2000(
        colour_difference.lab([chosen]), colour_difference.lab(["#fcf0ca"])
    )[0]
    assert (colour_difference.ciede2000(colour_difference.lab([chosen]), used) >= 15.0).all()
    nearer = colour_difference.ciede2000(grid, colour_difference.lab(["#fcf0ca"])) < to_chosen
    assert (
        not (colour_difference.ciede2000(grid[nearer, None, :], used[None]) >= 15.0)
        .all(axis=1)
        .any()
    )
    assert chosen == colour_difference.distinct_colour(
        "#fcf0ca", list(reversed(taken)), distance=15.0
    )
    assert colour_difference.distinct_colour("#fcf0ca", ["#000000"], distance=15.0) == "#fcf0c8"
