"""Every reading of a fit figure is a mark of its own: none hidden, none covering another."""

from __future__ import annotations

import itertools
import re

import numpy as np
import pytest

from mining_pipeline.products import data_marks


def _overlap(marks: data_marks.Marks, first: int, second: int) -> bool:
    """Whether two marks share more than an edge."""

    apart_x = abs(marks.x[first] - marks.x[second]) * 2
    apart_y = abs(marks.y[first] - marks.y[second]) * 2
    return (
        apart_x < marks.width[first] + marks.width[second] - 1e-9
        and apart_y < marks.height[first] + marks.height[second] - 1e-9
    )


def _dipole_dipole_line():
    """A dipole-dipole line as Nudengiin Khar's Line 1 was read: 100 m dipoles, n = 1 to 4,
    each level's midpoints offset half a dipole from the next, and every electrode set read
    twice or three times, so 2 or 3 readings share each pseudo-location."""

    x, depth, reading = [], [], []
    for n in range(1, 5):
        for midpoint in np.arange(50.0 * (n + 1), 1000.0 - 50.0 * (n + 1), 100.0):
            for _repeat in range(2 + int(midpoint) % 2 + (n % 2)):
                x.append(midpoint)
                depth.append(35.0 * (n + 1))
                reading.append(len(reading))
    return np.array(x), np.array(depth), np.array(reading)


def test_a_pseudosection_draws_one_mark_per_reading_and_none_covers_another():
    """Painted one pixel per pseudo-location, the last of a reading's repeats hid the others
    (196 readings of Nudengiin Khar's Line 1 drew 68 pixels)."""

    x, depth, reading = _dipole_dipole_line()
    marks = data_marks.pseudosection_marks(x, depth, order=reading[::-1])
    assert len(marks.x) == len(x) > len(set(zip(x, depth, strict=True)))
    assert (marks.width > 0).all() and (marks.height > 0).all()
    assert not any(
        _overlap(marks, first, second) for first, second in itertools.combinations(range(len(x)), 2)
    )
    # A location's readings split its brick into strips; the bricks of a level touch and are as
    # tall as the levels are apart.
    assert marks.height == pytest.approx(np.full(len(x), 35.0))
    shared = np.flatnonzero((x == x[0]) & (depth == depth[0]))
    assert marks.width[shared].sum() == pytest.approx(100.0)
    # The strips run in the order the readings were taken: here the last listed was taken first.
    assert list(np.argsort(marks.x[shared])) == list(range(len(shared)))[::-1]


def test_map_observations_each_get_a_square_no_other_covers():
    """57 % of Altan Jim's 2,731 observations were never drawn under 44 m bins where they lie
    13.5 m apart; each now has a square of its own, at most the survey's spacing wide."""

    rng = np.random.default_rng(7)
    along = np.arange(0.0, 600.0, 13.5)
    lines = np.arange(0.0, 500.0, 50.0)
    x = np.concatenate([along + rng.normal(0, 1.0, along.size) for _ in lines])
    y = np.concatenate(
        [np.full(along.size, line) + rng.normal(0, 1.0, along.size) for line in lines]
    )
    x, y = np.r_[x, 900.0], np.r_[y, 900.0]
    marks = data_marks.observation_marks(x, y)
    assert len(marks.x) == len(x)
    assert (marks.width > 0).all() and marks.width.max() <= np.median(marks.width) + 1e-9
    assert marks.width[-1] == pytest.approx(np.median(marks.width[:-1]), rel=0.2)
    assert not any(
        _overlap(marks, first, second) for first, second in itertools.combinations(range(len(x)), 2)
    )


def test_a_mark_is_drawn_in_the_order_given_and_never_vanishes():
    commands = data_marks.fill_commands(
        [0.0, 10.0, 20.0], [0.0, 0.0, 0.0], [5.0, 0.01, 5.0], [5.0, 5.0, 5.0],
        data_marks.ramp_colours([0.0, 1.0, np.nan], "resistivity", 0.0, 1.0),
    )  # fmt: skip
    rectangles = [line for line in commands if line.endswith(" re")]
    assert len(rectangles) == 3 and rectangles[0].startswith("0.00 0.00")
    # A sliver narrower than a pixel is widened about its centre; a reading without a value is
    # grey, not left out.
    left, _bottom, width, _height = map(float, rectangles[1].split()[:4])
    assert width == pytest.approx(data_marks.MIN_MARK_PT, abs=0.005)
    assert left + width / 2 == pytest.approx(10.005, abs=0.01)
    assert commands[commands.index(rectangles[2]) - 1] == "0.851 0.851 0.851 rg"


@pytest.mark.parametrize(
    ("span_x", "span_y", "level", "exaggerated"),
    [(1000.0, 250.0, 35.0, False), (1500.0, 175.0, 17.5, False), (6000.0, 100.0, 35.0, True)],
)
def test_a_pseudosection_is_at_true_scale_unless_its_levels_would_be_slivers(
    span_x, span_y, level, exaggerated
):
    """Nudengiin Khar's longest line, 1.5 km with levels 17.5 m apart, stays at true scale; a
    6 km line with 35 m levels is exaggerated until a level is two points tall, and says so."""

    across, up = data_marks.true_scale(span_x, span_y, 300.0, 100.0, level=level)
    assert span_x * across <= 300.0 + 1e-9 and span_y * up <= 100.0 + 1e-9
    statement = data_marks.scale_statement(across, up)
    if exaggerated:
        assert level * up == pytest.approx(data_marks.MIN_LEVEL_PT)
        assert re.match(r"vertical exaggeration x\d+\.\d, 1:[\d,]+ along the line", statement)
    else:
        assert up == across and statement.startswith("true scale, 1:")
