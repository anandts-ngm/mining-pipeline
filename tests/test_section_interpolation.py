"""A section is drawn interpolated linearly between the centres of its model's cells, never
smoothed: through every centre's value exactly, never beyond the range of the centres around a
point, never across cells that do not touch. A point past the outermost centres is drawn as the
field is level with its cell's centre, else in line with it, so the half-cell at a model's edge
reads as no block; only a point none of those reaches keeps the value of the cell that contains
it. Each column's uppermost cell is drawn up to the ground line as it is drawn at its top, and
nothing above it."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.products.section_interpolation import (
    carried,
    centre_mesh,
    cut_cells,
    drawn,
    edges,
    up_to_ground,
)


def _squares(along, elevation, size):
    along, elevation = np.asarray(along, float), np.asarray(elevation, float)
    half = np.broadcast_to(np.asarray(size, float) / 2.0, along.shape)
    return np.c_[along - half, along + half, elevation - half, elevation + half]


def test_the_drawing_passes_through_every_centre_and_is_linear_between_them():
    along, elevation = np.meshgrid([5.0, 15.0, 25.0], [995.0, 985.0])
    along, elevation = along.ravel(), elevation.ravel()
    values = np.array([1.0, 4.0, 2.0, 8.0, 3.0, 6.0])
    mesh = centre_mesh(along, elevation, _squares(along, elevation, 10.0))
    at_centres = mesh.locate(along, elevation).interpolate(values)
    assert at_centres.tolist() == values.tolist()
    # Halfway along and halfway up an edge of the grid: the mean of its two ends.
    located = mesh.locate([10.0, 20.0, 5.0], [995.0, 985.0, 990.0])
    assert located.interpolate(values) == pytest.approx([2.5, 4.5, 4.5])
    # In log10 between 10 and 1000 the middle is 100.
    assert mesh.locate([10.0], [995.0]).interpolate([10.0, 1000.0, 1, 1, 1, 1], log=True) == (
        pytest.approx([100.0])
    )
    # Equal centres give their value exactly, and nothing leaves the range of the centres.
    points = np.random.default_rng(3).uniform([5.0, 985.0], [25.0, 995.0], (500, 2))
    inside = mesh.locate(points[:, 0], points[:, 1]).interpolate(values)
    assert np.isfinite(inside).all() and values.min() <= inside.min() <= inside.max() <= 8.0
    flat = mesh.locate(points[:, 0], points[:, 1]).interpolate(np.full(6, 7.25))
    assert (flat == 7.25).all()


def test_past_the_outermost_centres_a_point_is_drawn_from_its_cells_centre_line():
    """The half-cell between the outermost centres and a model's edge (above the top centres,
    below the deepest, past the ends) is drawn as the field is level with, or in line with, the
    centre of the cell holding each point: the edge of the triangles carried on to the cell's
    edge, so it reads as no block of the cell's own value."""

    along, elevation = np.meshgrid([5.0, 15.0], [995.0, 985.0])
    along, elevation = along.ravel(), elevation.ravel()
    values = np.array([1.0, 3.0, 5.0, 7.0])
    mesh = centre_mesh(along, elevation, _squares(along, elevation, 10.0))
    # Above the top centres halfway between them, half a cell left of the first centre halfway
    # down, at the lower left corner, and outside every cell.
    points = np.array([[10.0, 999.0], [2.0, 990.0], [1.0, 981.0], [30.0, 995.0]])
    centre = np.array([[5.0, 995.0], [5.0, 995.0], [5.0, 985.0], [np.nan, np.nan]])
    cell = np.array([1.0, 1.0, 5.0, np.nan])
    located = mesh.locate(points[:, 0], points[:, 1])
    assert not located.inside.any()
    reach = edges(
        mesh, located, points[:, 0], points[:, 1], centre, np.isfinite(cell), [0, 0, 2, -1]
    )
    out = drawn(located, values, cell, reach=reach)
    # Level with the top centres: between their 1 and 3. In line with the first column's
    # centres: between its 1 and 5. In the corner: the corner cell's centre, 5.
    assert out[:3] == pytest.approx([2.0, 3.0, 5.0])
    assert np.isnan(out[3])
    # With nothing to reach, a point keeps its cell's value, as it does in the cells' gaps.
    assert drawn(located, values, cell)[:3].tolist() == [1.0, 1.0, 5.0]


def test_a_top_cell_standing_above_its_neighbours_is_drawn_on_from_the_edge_below_it():
    """The model's top cells step with the terrain: the middle one stands 10 m above its
    neighbours, so the triangles' upper edge runs down from its centre to theirs. The points
    above that edge in its column are drawn as the edge directly below them is, varying along
    the section with it, not as a block of the cell's value."""

    step = 2.5
    a, z = np.meshgrid(np.arange(0.0, 30.0, step) + step / 2, np.arange(980.0, 1010.0, step) + 1.25)
    a, z = a.ravel(), z.ravel()
    column = np.floor(a / 10.0).astype(int)
    top = np.where(column == 1, 1010.0, 1000.0)
    keep = z < top
    a, z, column = a[keep], z[keep], column[keep]
    # Two rows of 10 m cells under each column, the middle column a row higher.
    base = np.where(column == 1, 990.0, 980.0)
    row = np.floor((z - base) / 10.0).astype(int)
    cell = column * 2 + row
    centre = np.c_[column * 10.0 + 5.0, np.zeros(len(a)), base + 10.0 * row + 5.0]
    value = 10.0 * column + row
    out = cut_cells(
        a, z, np.c_[a, np.zeros(len(a))], np.zeros(len(a), int), cell, centre, {"v": value},
        step=step,
    )["v"]  # fmt: skip
    # In the middle top cell, above the edge from its centre (15, 1005) down to its
    # neighbours' (5, 995) and (25, 995): each column's points share one value, and the
    # columns differ, as the edge's values do.
    upper = (column == 1) & (z > 1000.0) & ~np.isclose(a, 13.75) & ~np.isclose(a, 16.25)
    by_column = {
        round(x, 2): set(np.round(out[upper & np.isclose(a, x)], 9)) for x in np.unique(a[upper])
    }
    assert by_column and all(len(values) == 1 for values in by_column.values())
    assert len({next(iter(values)) for values in by_column.values()}) == len(by_column)
    # Nothing leaves the range of the cells around it, and every point is drawn.
    assert np.isfinite(out).all() and value.min() <= out.min() <= out.max() <= value.max()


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


def test_the_coarse_cells_at_a_models_depth_are_drawn_on_from_the_deepest_centres():
    """At depth a model's cells are largest: the band below their centres is drawn level with
    them, varying along the section as they do, not as blocks of each cell's value."""

    step = 2.5
    a, z = np.meshgrid(
        np.arange(0.0, 200.0, step) + step / 2, np.arange(800.0, 1000.0, step) + 1.25
    )
    a, z = a.ravel(), z.ravel()
    # Two 100 m cells side by side (800-900 m) under a row of 25 m cells (900-1000 m deep 100 m
    # across four rows), values rising along the section.
    deep = z < 900.0
    column = np.where(deep, np.floor(a / 100.0), np.floor(a / 25.0)).astype(int)
    row = np.where(deep, 0, 1 + np.floor((z - 900.0) / 25.0)).astype(int)
    cell = np.where(deep, column, 2 + row * 8 + column)
    size = np.where(deep, 100.0, 25.0)
    centre = np.c_[
        (column + 0.5) * size, np.zeros(len(a)), np.where(deep, 850.0, 900.0 + (row - 0.5) * 25.0)
    ]
    value = np.where(deep, 10.0 + 20.0 * column, 10.0 + 20.0 * (column + 0.5) * 25.0 / 100.0)
    out = cut_cells(
        a, z, np.c_[a, np.zeros(len(a))], np.zeros(len(a), int), cell, centre, {"v": value},
        step=step,
    )["v"]  # fmt: skip
    band = np.isclose(z, 801.25)
    shown = dict(zip(np.round(a[band], 2), out[band], strict=True))
    # Below the deepest centres the drawing is the line between them: 10 at 50 m, 30 at 150 m,
    # 20 halfway, not the 10 and 30 of the two blocks meeting at 100 m.
    assert shown[51.25] == pytest.approx(10.0 + 20.0 * 1.25 / 100.0)
    assert shown[98.75] == pytest.approx(10.0 + 20.0 * 48.75 / 100.0)
    assert shown[101.25] == pytest.approx(10.0 + 20.0 * 51.25 / 100.0)
    # Every pixel is drawn, and nothing leaves the range of the cells.
    assert np.isfinite(out).all() and value.min() <= out.min() <= out.max() <= value.max()


def test_no_triangle_joins_cells_that_do_not_touch():
    """Cells under a valley: the centres' hull spans the hollow between its two sides, but no
    point there is interpolated between cells 100 m apart."""

    # Two blocks of 10 m cells at 0-20 and 110-130 m along, 980-1000 m, on a 90 m cell between
    # them reaching up to 985 m.
    along = np.array([5.0, 15.0, 5.0, 15.0, 115.0, 125.0, 115.0, 125.0, 65.0])
    elevation = np.array([995.0, 995.0, 985.0, 985.0, 995.0, 995.0, 985.0, 985.0, 940.0])
    size = np.array([10.0] * 8 + [90.0])
    values = np.array([1.0] * 4 + [9.0] * 4 + [5.0])
    mesh = centre_mesh(along, elevation, _squares(along, elevation, size))
    assert not mesh.kept.all()
    # Over the valley floor, above the 90 m cell's top, no triangle is drawn.
    assert not mesh.locate([65.0, 40.0], [990.0, 992.0]).inside.any()
    # Inside the cells that touch, the drawing is between their centres.
    assert mesh.locate([10.0], [990.0]).interpolate(values) == pytest.approx([1.0])


def test_a_cut_section_interpolates_each_model_among_its_own_cells():
    """Two models side by side along a section: each is drawn between its own cells' centres,
    so the step between them stays where one model gives way to the other."""

    # 10 m cells in two rows (980-990 and 990-1000 m), the first model's two columns at 0-20 m
    # along a section in easting, the second model's at 20-40 m; values change along only.
    step = 2.5
    a, z = np.meshgrid(np.arange(0.0, 40.0, step) + step / 2, np.arange(980.0, 1000.0, step) + 1.25)
    a, z = a.ravel(), z.ravel()
    column, upper = np.floor(a / 10.0).astype(int), (z > 990.0).astype(int)
    centre = np.c_[column * 10.0 + 5.0, np.zeros(len(a)), 985.0 + 10.0 * upper]
    value = np.array([1.0, 3.0, 100.0, 300.0])[column]
    model = (column >= 2).astype(int)
    out = cut_cells(
        a, z, np.c_[a, np.zeros(len(a))], model, column * 2 + upper, centre, {"v": value},
        step=step,
    )["v"]  # fmt: skip
    row = np.isclose(z, 988.75)
    shown = dict(zip(np.round(a[row], 2), out[row], strict=True))
    # Between the first model's centres at 5 and 15 m along, linear.
    assert shown[6.25] == pytest.approx(1.0 + 2.0 * 1.25 / 10.0)
    assert shown[13.75] == pytest.approx(1.0 + 2.0 * 8.75 / 10.0)
    # Past a model's last centre each pixel is drawn in line with its cell's centre, never a
    # blend of the two models.
    assert shown[18.75] == 3.0 and shown[21.25] == 100.0
    assert shown[28.75] == pytest.approx(100.0 + 200.0 * 3.75 / 10.0)
    # At a cut cell's centre in the section the drawing is the cell's own value, and halfway up
    # to the centre above it the mean of the two.
    along, up = np.r_[a, 5.0, 5.0], np.r_[z, 985.0, 990.0]
    rise = np.r_[value + 0.5 * upper, 1.0, 1.0]
    at = cut_cells(
        along, up, np.c_[along, np.zeros(len(along))], np.r_[model, 0, 0],
        np.r_[column * 2 + upper, 0, 0], np.r_[centre, [[5.0, 0.0, 985.0]] * 2], {"w": rise},
        step=step,
    )["w"]  # fmt: skip
    assert at[-2] == 1.0 and at[-1] == pytest.approx(1.25)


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
