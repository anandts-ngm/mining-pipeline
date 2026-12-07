"""A section is drawn between the centres of its model's cells, never smoothed: each cell's tent
falls from its centre to nought at the centres of the cells touching it, so the drawing passes
through every centre's value exactly, never leaves the range of the cells around a point, never
weighs cells that do not touch, runs on without a step where the cells change size, and needs no
rule of its own past the outermost centres. Each column's uppermost cell is drawn up to the
ground line as it is drawn at its top, and nothing above it."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.spatial.model_cells import AROUND_CELLS, CellsAround, cells_around
from mining_pipeline.products.section_interpolation import (
    between,
    carried,
    cut_cells,
    tents,
    up_to_ground,
)


def _cells(centre, size, **values) -> CellsAround:
    centre = np.asarray(centre, float)
    half = np.broadcast_to(np.asarray(size, float).reshape(-1, 1) / 2.0, centre.shape)
    return CellsAround(
        np.arange(len(centre)), centre - half, centre + half,
        {name: np.asarray(field, float) for name, field in values.items()},
    )  # fmt: skip


def _holding(cells: CellsAround, points) -> np.ndarray:
    points = np.asarray(points, float)
    inside = np.all(
        (points[:, None, :] >= cells.low[None] - 1e-9) & (points[:, None, :] < cells.high[None]),
        axis=2,
    )
    return np.where(inside.any(axis=1), np.argmax(inside, axis=1), -1)


def _draw(cells: CellsAround, points, *, log=frozenset()) -> np.ndarray:
    points = np.asarray(points, float)
    cell = _holding(cells, points)
    out = np.full(len(points), np.nan)
    held = cell >= 0
    out[held] = between(tents(cells), cells.values, cell[held], points[held], log=log)["v"]
    return out


def _octree() -> CellsAround:
    """An octree's two levels: 20 m cells from 0 to 40 m up under 10 m cells from 40 to 80 m,
    over 80 m by 80 m, each cell a value of its own."""

    coarse = np.stack(np.meshgrid(*[np.arange(10.0, 80.0, 20.0)] * 2, [10.0, 30.0]), -1)
    fine = np.stack(np.meshgrid(*[np.arange(5.0, 80.0, 10.0)] * 2, np.arange(45.0, 80.0, 10.0)), -1)
    centre = np.r_[coarse.reshape(-1, 3), fine.reshape(-1, 3)]
    size = np.r_[np.full(coarse.size // 3, 20.0), np.full(fine.size // 3, 10.0)]
    values = np.random.default_rng(7).uniform(0.0, 1.0, len(centre))
    return _cells(centre, size, v=values)


def _oblique_section(step: float) -> np.ndarray:
    """A vertical section across the octree at an angle to its cells, on pixels ``step`` apart."""

    along = np.arange(1.0, 100.0, step)
    up = np.arange(0.5, 79.5, step)
    a, z = np.meshgrid(along, up)
    east, north = 3.0 + a * np.cos(0.6), 2.0 + a * np.sin(0.6)
    points = np.c_[east.ravel(), north.ravel(), z.ravel()]
    return points[np.all((points[:, :2] > 0.0) & (points[:, :2] < 80.0), axis=1)]


def test_a_section_passes_through_every_centre_and_is_bilinear_between_them():
    along, elevation = np.meshgrid([5.0, 15.0, 25.0], [995.0, 985.0])
    centre = np.c_[along.ravel(), elevation.ravel()]
    values = np.array([1.0, 4.0, 2.0, 8.0, 3.0, 6.0])
    cells = _cells(centre, 10.0, v=values)
    assert _draw(cells, centre).tolist() == values.tolist()
    # Halfway along and halfway up an edge of the grid: the mean of its two ends; in the middle
    # of a square of four centres, the mean of the four.
    middle = _draw(cells, [[10.0, 995.0], [20.0, 985.0], [5.0, 990.0], [10.0, 990.0]])
    assert middle == pytest.approx([2.5, 4.5, 4.5, (1.0 + 4.0 + 8.0 + 3.0) / 4])
    # In log10 between 10 and 1000 the middle is 100.
    logged = _cells(centre, 10.0, v=[10.0, 1000.0, 1, 1, 1, 1])
    assert _draw(logged, [[10.0, 995.0]], log={"v"}) == pytest.approx([100.0])
    # Nothing leaves the range of the centres, and equal centres give their value exactly.
    points = np.random.default_rng(3).uniform([5.0, 985.0], [25.0, 995.0], (500, 2))
    inside = _draw(cells, points)
    assert np.isfinite(inside).all() and values.min() <= inside.min() <= inside.max() <= 8.0
    flat = _draw(_cells(centre, 10.0, v=np.full(6, 7.25)), points)
    assert flat == pytest.approx(np.full(500, 7.25), abs=1e-12)


def test_past_the_outermost_centres_the_drawing_runs_on_to_the_model_s_edge():
    """Between the outermost centres and a model's edge (above the top centres, below the
    deepest, past the ends) the edge cells' tents still stand: a point there is drawn as the
    field is level with, or in line with, the centres, not as a block of its cell's value."""

    along, elevation = np.meshgrid([5.0, 15.0], [995.0, 985.0])
    cells = _cells(np.c_[along.ravel(), elevation.ravel()], 10.0, v=[1.0, 3.0, 5.0, 7.0])
    # Above the top centres halfway between them, half a cell left of the first column halfway
    # down, at the lower left corner, and outside every cell.
    out = _draw(cells, [[10.0, 999.0], [1.0, 990.0], [1.0, 981.0], [30.0, 995.0]])
    assert out[:3] == pytest.approx([2.0, 3.0, 5.0])
    assert np.isnan(out[3])


def test_across_a_change_of_cell_size_the_drawing_runs_evenly_from_centre_to_centre():
    """20 m cells under 10 m cells: on the line through a coarse centre and between two fine
    ones, a field rising with elevation is drawn rising evenly from the coarse centre to the
    fine centres above, with no flat band in the coarse cell and no crowded step in the fine."""

    coarse = np.c_[[10.0, 30.0], [10.0, 10.0]]
    fine = np.c_[[5.0, 15.0, 25.0, 35.0], [25.0, 25.0, 25.0, 25.0]]
    centre = np.r_[coarse, fine]
    cells = _cells(centre, [20.0, 20.0, 10.0, 10.0, 10.0, 10.0], v=centre[:, 1])
    z = np.arange(10.0, 25.01, 0.5)
    assert _draw(cells, np.c_[np.full(len(z), 10.0), z]) == pytest.approx(z)


def test_along_a_row_of_cells_beside_smaller_ones_the_drawing_runs_on_without_notches():
    """20 m cells under 10 m cells of other values: along the row through the 20 m centres the
    drawing runs evenly from centre to centre, the smaller cells on the row's diagonals not
    shortening its tents (which would leave each centre's value alone around it and let the
    cells above weigh more between the centres, notching a steep edge every cell), and a little
    above the row it stays between the row and the cells above."""

    coarse = np.c_[np.arange(10.0, 80.0, 20.0), np.full(4, 10.0)]
    fine = np.c_[np.arange(5.0, 80.0, 10.0), np.full(8, 25.0)]
    centre = np.r_[coarse, fine]
    cells = _cells(
        centre, np.r_[np.full(4, 20.0), np.full(8, 10.0)], v=np.r_[coarse[:, 0], [100.0] * 8]
    )
    x = np.arange(10.0, 70.01, 0.5)
    assert _draw(cells, np.c_[x, np.full(len(x), 10.0)]) == pytest.approx(x)
    above = _draw(cells, np.c_[x, np.full(len(x), 13.0)])
    # A fifth of the way to the cells above: four fifths the row's value, one fifth theirs.
    assert above == pytest.approx(0.8 * x + 0.2 * 100.0)


def test_a_smaller_cell_on_a_cell_s_corner_cuts_its_tent_and_keeps_the_drawing_exact():
    """A 10 m cell on the corner of a 20 m cell, between 20 m cells across both its faces: the
    20 m cell's tent reaches the centres across its faces, so the small cell's centre lies
    under it, and the small cell's own tent cuts it down to nought there. The drawing passes
    through every centre, is continuous (its largest step halves with the pixels) and stays
    within the range of each pixel's cell and the cells touching it."""

    big = np.c_[[10.0, 30.0, 10.0], [10.0, 10.0, 30.0]]
    small = np.c_[[25.0, 35.0, 25.0, 35.0], [25.0, 25.0, 35.0, 35.0]]
    centre = np.r_[big, small]
    values = np.array([1.0, 5.0, 3.0, 9.0, 2.0, 7.0, 4.0])
    cells = _cells(centre, [20.0, 20.0, 20.0, 10.0, 10.0, 10.0, 10.0], v=values)
    shape = tents(cells)
    assert 3 in shape.cut_indices[shape.cut_indptr[0] : shape.cut_indptr[1]]
    assert _draw(cells, centre).tolist() == values.tolist()

    def drawn(step: float) -> tuple[np.ndarray, np.ndarray]:
        a, b = np.meshgrid(np.arange(0.25, 40.0, step), np.arange(0.25, 40.0, step))
        return np.c_[a.ravel(), b.ravel()], _draw(cells, np.c_[a.ravel(), b.ravel()])

    def largest_step(step: float) -> float:
        side = len(np.arange(0.25, 40.0, step))
        field = drawn(step)[1].reshape(side, side)
        return float(
            max(np.abs(np.diff(field, axis=0)).max(), np.abs(np.diff(field, axis=1)).max())
        )

    assert largest_step(0.25) <= 0.6 * largest_step(0.5)
    points, field = drawn(0.5)
    indptr, indices = cells.touching()
    cell = _holding(cells, points)
    near = [values[np.r_[i, indices[indptr[i] : indptr[i + 1]]]] for i in cell]
    assert np.all(field >= np.array([v.min() for v in near]) - 1e-12)
    assert np.all(field <= np.array([v.max() for v in near]) + 1e-12)


def test_an_octree_section_is_continuous_exact_at_centres_and_within_its_neighbours():
    """A section across an octree's change of cell size at an angle to its cells: no tear (the
    largest step between neighbouring pixels halves as the pixels do), no block of a cell's own
    value, every centre drawn as its cell's value and every pixel within the range of its cell
    and the cells touching it."""

    cells = _octree()
    values = cells.values["v"]

    def largest_step(step: float) -> float:
        points = _oblique_section(step)
        along = np.unique(np.round(points[:, 0], 9))
        drawn = _draw(cells, points)
        largest = 0.0
        # Up each column and along each row of the section.
        for key, run in ((0, 2), (2, 0)):
            order = np.lexsort((points[:, run], np.round(points[:, key], 9)))
            same = np.isclose(np.diff(points[order, key]), 0.0)
            largest = max(largest, float(np.abs(np.diff(drawn[order]))[same].max()))
        assert len(along) > 10
        return largest

    coarse, fine = largest_step(1.0), largest_step(0.5)
    assert fine <= 0.6 * coarse
    points = _oblique_section(0.5)
    drawn = _draw(cells, points)
    own = values[_holding(cells, points)]
    assert np.isfinite(drawn).all()
    # Only in a model's corners, past its outermost centres on every axis, does a cell's own
    # tent stand alone over an area; among the centres no pixel takes its cell's value but at
    # the centre itself, not even on a plane through it beside a change of size.
    among = np.all((points >= [10.0, 10.0, 10.0]) & (points <= [70.0, 70.0, 75.0]), axis=1)
    alone = among & np.isclose(drawn, own, rtol=0.0, atol=1e-12)
    centred = np.isclose(points, cells.centre[_holding(cells, points)], atol=1e-9).all(axis=1)
    assert among.mean() > 0.5 and centred[alone].all()
    assert _draw(cells, cells.centre).tolist() == values.tolist()
    indptr, indices = cells.touching()
    cell = _holding(cells, points)
    low = np.array([values[np.r_[i, indices[indptr[i] : indptr[i + 1]]]].min() for i in cell])
    high = np.array([values[np.r_[i, indices[indptr[i] : indptr[i + 1]]]].max() for i in cell])
    assert np.all((drawn >= low - 1e-12) & (drawn <= high + 1e-12))


def test_no_cell_holding_no_value_is_weighed_and_its_own_points_stay_blank():
    """Air above a valley: a cell holding no value has no tent, so the cells beside it are drawn
    among themselves, and a point in it stays blank."""

    along = np.array([5.0, 15.0, 25.0, 5.0, 15.0, 25.0])
    elevation = np.array([995.0, 995.0, 995.0, 985.0, 985.0, 985.0])
    cells = _cells(np.c_[along, elevation], 10.0, v=[1.0, np.nan, 9.0, 3.0, 5.0, 7.0])
    out = _draw(cells, [[15.0, 997.0], [7.0, 995.0], [10.0, 989.0]])
    assert np.isnan(out[0])
    # At the first top cell's centre line, a little towards the air cell: only its own column
    # and the cells below are weighed, never the air.
    assert out[1] == pytest.approx(1.0)
    # Below the air cell's corner: the three cells around it that hold values, by their tents'
    # heights there (0.2 for the one above, 0.3 for each beside).
    assert out[2] == pytest.approx((0.2 * 1.0 + 0.3 * 3.0 + 0.3 * 5.0) / 0.8)


def test_a_cut_section_weighs_each_model_among_its_own_cells():
    """Two 3-D models side by side along a section: each is drawn between its own cells'
    centres, so the step between them stays where one model gives way to the other."""

    first = _cells([[5.0, 0.0, 985.0], [15.0, 0.0, 985.0]], 10.0, v=[1.0, 3.0])
    second = _cells([[25.0, 0.0, 985.0], [35.0, 0.0, 985.0]], 10.0, v=[100.0, 300.0])
    points = np.c_[np.arange(1.25, 40.0, 2.5), np.zeros(16), np.full(16, 985.0)]
    model = (points[:, 0] > 20.0).astype(int)
    cell = np.floor(points[:, 0] / 10.0).astype(int) % 2
    out = cut_cells(points, model, cell, {0: first, 1: second}, ("v",))["v"]
    shown = dict(zip(points[:, 0], out, strict=True))
    assert shown[6.25] == pytest.approx(1.0 + 2.0 * 1.25 / 10.0)
    assert shown[18.75] == 3.0 and shown[21.25] == 100.0
    assert shown[28.75] == pytest.approx(100.0 + 200.0 * 3.75 / 10.0)


def test_the_cells_read_around_a_section_hold_two_rings_around_its_cells():
    """The cells read around a section hold every cell touching a cell the section cuts, and
    every cell touching those, so each tent standing over the section reaches as it should."""

    pv = pytest.importorskip("pyvista")
    model = _octree()
    corners = np.array(
        [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]]
    )
    points = model.low[:, None, :] + corners[None] * (model.high - model.low)[:, None, :]
    connectivity = np.c_[np.full(len(model.ids), 8), np.arange(8 * len(model.ids)).reshape(-1, 8)]
    grid = pv.UnstructuredGrid(
        connectivity.ravel(), np.full(len(model.ids), pv.CellType.HEXAHEDRON), points.reshape(-1, 3)
    )
    section = _oblique_section(2.5)[::7]
    read = cells_around(grid, {"v": model.values["v"]}, section)
    indptr, indices = model.touching()
    cut = np.unique(_holding(model, section))
    ring = np.unique(
        np.r_[cut, indices[np.concatenate([np.arange(indptr[i], indptr[i + 1]) for i in cut])]]
    )
    second = np.unique(
        np.r_[ring, indices[np.concatenate([np.arange(indptr[i], indptr[i + 1]) for i in ring])]]
    )
    assert set(second) <= set(read.ids.tolist())
    assert read.values["v"] == pytest.approx(model.values["v"][read.ids])
    assert AROUND_CELLS >= 6.5


def test_a_panel_past_its_model_is_marked_unmodelled_below_its_base_and_beside_it():
    """A panel reaches below a model's last cells and past its line's ends: there the drawing is
    blank and every pixel under the ground is marked unmodelled, for the page to hatch; each
    column's highest drawn pixel is still carried up to the ground, and nothing lies above it;
    the model's own pixels are as drawn; each column's base is the bottom of its deepest pixel
    drawn from the model."""

    z = np.arange(900.0, 1000.0, 2.5) + 1.25
    ground = np.array([990.0, 990.0, 995.0, 995.0, 998.0])
    shown = np.full((len(z), 5), np.nan)
    # The model spans the middle three columns, from 950 m (960 m in the third) up to 985 m.
    for column, bottom in ((1, 950.0), (2, 960.0), (3, 950.0)):
        rows = (z > bottom) & (z < 985.0)
        shown[rows, column] = 10.0 * column + (z[rows] - 900.0) / 100.0
    out = carried(shown, z, ground, step=2.5)
    below = (z[:, None] <= ground[None, :]) | (z[:, None] - 1.25 < ground[None, :])
    model = np.isfinite(shown)
    top = np.flatnonzero(model[:, 2])[-1]
    up = model.any(axis=0)[None, :] & below & (np.arange(len(z))[:, None] > top)
    # The model's own pixels are as drawn, and above its top each column's highest is carried up
    # to the ground.
    assert np.array_equal(out.field[model], shown[model])
    assert np.allclose(out.field[up[:, 2], 2], shown[top, 2]) and up[:, 2].any()
    assert np.array_equal(np.isfinite(out.field), model | up)
    # Below the model's base, and in the end columns past its sides, every pixel under the
    # ground is unmodelled and drawn in no colour; above the ground nothing is either.
    assert np.array_equal(out.unmodelled, below & ~(model | up))
    assert out.unmodelled[:, [0, 4]][below[:, [0, 4]]].all()
    assert out.unmodelled[z < 950.0, 1].all() and out.unmodelled[z < 960.0, 2].all()
    assert np.isnan(out.field[out.unmodelled]).all() and np.isnan(out.field[~below]).all()
    assert np.isnan(out.base[[0, 4]]).all() and out.base[1:4] == pytest.approx(
        [951.25 - 1.25, 961.25 - 1.25, 951.25 - 1.25]
    )
    # Rows laid from the top down are read alike.
    flipped = carried(shown[::-1], z[::-1], ground, step=2.5)
    assert np.array_equal(flipped.field[::-1], out.field, equal_nan=True)
    assert np.array_equal(flipped.unmodelled[::-1], out.unmodelled)
    assert np.array_equal(flipped.base, out.base, equal_nan=True)
    # A panel the model does not reach at all is left blank, with nothing to hatch.
    empty = carried(np.full_like(shown, np.nan), z, ground, step=2.5)
    assert np.isnan(empty.field).all() and not empty.unmodelled.any()


def test_each_column_s_uppermost_cell_is_drawn_up_to_the_ground_and_nothing_above_it():
    """The cells follow the terrain in steps under a ground line that slopes between them: no
    pixel between the ground and the model below it is blank, each takes the drawing at the top
    of its column's uppermost cell, a pixel inside a cell keeps its drawn value, and no pixel
    above the ground is drawn."""

    elevation = np.arange(950.0, 1000.0, 2.5) + 1.25
    along = np.arange(0.0, 40.0, 2.5) + 1.25
    ground = 990.0 + along / 4.0  # 990.3 to 999.7 m
    # 10 m cells, their tops at 990 m under the first 30 m and at 1000 m beyond, where the
    # uppermost cell rises above the ground; each cell's value is its column and its level.
    tops = np.where(along < 30.0, 990.0, 1000.0)
    held = elevation[:, None] <= tops[None, :]
    level = np.floor(elevation[:, None] / 10.0) + 0.0 * along[None, :]
    cell = np.where(held, 10.0 * np.floor(along[None, :] / 10.0) + level, np.nan)
    shown = np.where(held, cell + 0.5, np.nan)
    out = up_to_ground(shown, cell, elevation, ground)
    below = elevation[:, None] <= ground[None, :]
    # Nothing above the ground; nothing blank between the ground and the model below it.
    assert np.isnan(out[~below]).all() and np.isfinite(out[below]).all()
    # Inside the cells the drawing is unchanged; above them each pixel takes the drawing at
    # the top of its column's uppermost cell, the 980-990 m cell.
    assert np.array_equal(out[held & below], shown[held & below])
    gap = below & ~held
    assert gap[:, along < 30.0].any() and not gap[:, along > 30.0].any()
    columns = np.nonzero(gap)[1]
    assert np.array_equal(out[gap], 10.0 * np.floor(along[columns] / 10.0) + 98.5)
    # Where nothing is drawn at a column's top, its uppermost cell's own value.
    bare = up_to_ground(np.where(held, np.nan, shown), cell, elevation, ground)
    assert np.array_equal(bare[gap], 10.0 * np.floor(along[columns] / 10.0) + 98.0)
    # A column no cell reaches stays blank, and a grid laid pixel by pixel is read alike.
    outside = along[None, :] < 5.0
    empty = up_to_ground(
        np.where(outside, np.nan, shown), np.where(outside, np.nan, cell), elevation, ground
    )
    assert np.isnan(empty[:, along < 5.0]).all()
    grid = np.broadcast_to(elevation[:, None], shown.shape)
    assert np.array_equal(up_to_ground(shown, cell, grid, ground), out, equal_nan=True)
    # Rows laid from the top down are read alike.
    flipped = up_to_ground(shown[::-1], cell[::-1], elevation[::-1], ground)
    assert np.array_equal(flipped[::-1], out, equal_nan=True)
    # With half a pixel's reach every pixel the ground line crosses is drawn whole, for the page
    # to clip at the line, and none lying wholly above the ground.
    whole = up_to_ground(shown, cell, elevation, ground, reach=1.25)
    crossed = (elevation[:, None] - 1.25 < ground[None, :]) & ~below
    assert crossed.any() and np.isfinite(whole[crossed]).all()
    assert np.isnan(whole[(elevation[:, None] - 1.25 >= ground[None, :])]).all()
    assert np.array_equal(whole[below], out[below])
