"""How a section is drawn between the centres of its model's cells, for display only.

Every model is drawn cell for cell, except where the owner agreed on 18 November 2026 that a
section may be interpolated between the centres of its cells: a 2.5-D DC/IP section, and a
section cut from a 3-D model (susceptibility, the joint 3-D IP model along a line). Their cells,
drawn whole, read as blocks the smooth inversion does not hold.

Both are drawn by one rule (:func:`between`), in the model's own dimensions: a 2.5-D section in
its (along, elevation) plane, a section cut from a 3-D model in three dimensions
(:func:`cut_cells`). Each cell holding a value stands for a tent over its centre, falling
linearly along each axis to nought at the centres of the cells touching it (:func:`tents`), and
a point is drawn as the mean of the values of the cells whose tents stand over it, weighed by
the tents' heights there. Among cells of one size that is bilinear interpolation between the
four centres around a point of a 2.5-D section, and trilinear between the eight around a point
of a 3-D model, as a map is drawn bilinearly between its centres (``products.between_centres``);
where cells change size the tents of both sizes meet without a step. The drawing passes exactly
through every centre's value and never leaves the range of the cell holding a point and the
cells touching it: every peak and low drawn is a cell's own value at its cell's centre, and only
the steps between cells are filled. Nothing is smoothed. Colour stretches, thresholds, depths of
investigation and every quoted value are still read from the cells.

The rule is continuous wherever a model holds values, whatever the angle and offset at which a
section cuts a 3-D model's cells, and needs no rule of its own for the half-cell between the
outermost centres and a model's edge: there the tents of the edge cells still stand. Only cells
touching one another are weighed together, and a cell holding no value has no tent, so nothing
is drawn across air above a valley or between two models. It replaced two drawings that tore.
A 3-D model's section was drawn on a triangulation of the centres of the cells it cut, laid into
its plane: those centres changed from one stretch of the section to the next where the cells
changed size, and the section tore into blocks, stripes and wedges, worst at depth (the owner's
report of 4 December 2026 on Altan Jim's long sections). A 2.5-D section was drawn on a
triangulation of its centres, which splits each square of four centres along a diagonal of its
own choosing and draws a level as a zigzag across the cells (Buduunkhad's resistivity at its
inversion's bound, the audit of 4 December 2026). A 3-D Delaunay triangulation of the centres
does not tear at a change of size but splits each cube of eight centres unlike its neighbours
and leaves seams, and an octree's own interpolation between centres (``discretize``'s) steps
where the cells change size.

A model follows the terrain in steps of its cells, while the section's ground line follows the
terrain itself, so the uppermost cell of a column can stop several metres short of the ground
drawn over it. The drawing of that cell is carried up to the ground line as it is drawn at the
cell's top, so no blank notch lies under the line, and the page shows nothing above it
(:func:`up_to_ground`, ``ip_section_display.clip_to_ground``).

A panel at true scale keeps its whole frame, so it reaches below a model's base and past its
line's end electrodes. That ground holds no model: it is drawn in no colour, and the page hatches
it (:func:`carried`, ``ip_section_display.hatch_unmodelled``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from mining_pipeline.core.spatial.model_cells import CellsAround

__all__ = [
    "AT_CENTRE",
    "TENT_CHUNK",
    "TOUCH_TOLERANCE_M",
    "Carried",
    "Tents",
    "between",
    "carried",
    "cut_cells",
    "tents",
    "up_to_ground",
]

#: Two cells touch where the gap between them is at most this, in metres, so cell edges written
#: with rounding still meet.
TOUCH_TOLERANCE_M = 1e-3
#: A point this close to a cell's centre, in a share of its tent's reach, takes the cell's value
#: exactly, so the drawing at a centre is its cell's value, not that value less a rounding error.
AT_CENTRE = 1e-9
#: Points weighed at once in :func:`between`: a point weighs its own cell and every cell touching
#: it, some thirty in an octree, so a whole section at once would hold hundreds of megabytes.
TENT_CHUNK = 65536


@dataclass(frozen=True)
class Carried:
    """A section's drawing on a panel that reaches past its model (:func:`carried`), each array
    laid as the drawing it came from.

    ``field`` is the drawing where the model reaches, each column's highest drawn pixel carried
    up to the ground, and blank elsewhere; ``unmodelled`` marks the pixels under the ground that
    the model does not reach, below its base and past its sides, which a page hatches
    (``ip_section_display.hatch_unmodelled``); ``base`` is each column's model base, the bottom
    of its deepest pixel drawn from the model (NaN where none is), which a page draws as a
    dashed line."""

    field: np.ndarray
    unmodelled: np.ndarray
    base: np.ndarray


def carried(shown, elevation, ground, *, step: float) -> Carried:
    """A section's drawn field on a panel that reaches past its model, and where the model ends.

    ``shown`` is the field as drawn (:func:`up_to_ground`), one row per ``elevation`` (in any
    order) and one column per ``ground`` elevation, on pixels ``step`` metres a side. A panel at
    true scale keeps its whole frame (the owner's request of 19 November 2026 for panels of one
    size), so it reaches further than a model whose cells end above its foot or short of its
    sides (beyond a line's end electrodes, or between two lines). Each column's
    highest drawn pixel is carried up to the ground, half a pixel's reach above it as
    :func:`up_to_ground` draws it, and nothing is drawn above the ground. Every other pixel under
    the ground that the model does not reach is left blank and marked ``unmodelled``, for the
    page to hatch (the owner's decision of 2 December 2026): no colour is drawn where there is no
    model, so the model's last cells are not read as running on below it. A panel that no pixel
    of the model reaches is left blank and unmarked."""

    shown = np.asarray(shown, float)
    elevation = np.asarray(elevation, float)
    ground = np.asarray(ground, float)
    order = np.argsort(elevation, kind="stable")
    grid = shown[order].copy()
    z = elevation[order]
    rows, columns = grid.shape
    if not rows or not columns:
        return Carried(shown.copy(), np.zeros(shown.shape, bool), np.full(columns, np.nan))
    drawn = np.isfinite(grid)
    held = drawn.any(axis=0)
    deepest = np.argmax(drawn, axis=0)
    base = np.where(held, z[deepest] - step / 2.0, np.nan)
    below = (z[:, None] <= ground[None, :]) | (z[:, None] - step / 2.0 < ground[None, :])
    lying = drawn & below
    if lying.any():
        top = rows - 1 - np.argmax(lying[::-1], axis=0)
        up = below & (np.arange(rows)[:, None] > top[None, :]) & lying.any(axis=0)[None, :]
        grid = np.where(up, grid[top, np.arange(columns)][None, :], grid)
    grid[~below] = np.nan
    finite = np.isfinite(grid)
    unmodelled = below & ~finite & finite.any()
    field, blank = np.empty_like(grid), np.empty_like(unmodelled)
    field[order], blank[order] = grid, unmodelled
    return Carried(field, blank, base)


def up_to_ground(shown, cell_values, elevation, ground, held=None, *, reach=0.0) -> np.ndarray:
    """A field as drawn on a section's display grid, drawn up to its ground line.

    ``shown`` is the field as drawn, one column per ``ground`` elevation: ``elevation`` holds
    each row's elevation, or each pixel's. ``cell_values`` is the value of the cell holding each
    pixel and ``held`` marks the pixels a cell holds (by default those whose cell value is
    finite). A pixel at or below its column's ground keeps its drawn value; one between the
    ground and the uppermost cell of its column takes the drawing at the top of that cell (the
    cell's value where nothing is drawn there); one above the ground is blank. A column no cell
    reaches stays blank.

    ``reach`` is how far above the ground a pixel's centre may lie and still count as at the
    ground: half a pixel, so a pixel the ground line crosses is drawn whole and the page shows it
    only below the line (``ip_section_display.clip_to_ground``). Pixels are whole squares, the
    line is not, so without it a half-pixel sliver would stay blank under a sloping line."""

    shown = np.asarray(shown, float)
    cell_values = np.asarray(cell_values, float)
    elevation = np.asarray(elevation, float)
    elevation = np.broadcast_to(
        elevation[:, None] if elevation.ndim == 1 else elevation, shown.shape
    )
    ground = np.asarray(ground, float)[None, :]
    held = np.isfinite(cell_values) if held is None else np.asarray(held, bool)
    below = (elevation <= ground) | (elevation - reach < ground)
    if not below.size:
        return np.full(shown.shape, np.nan)
    lying = held & below
    top = np.argmax(np.where(lying, elevation, -np.inf), axis=0)
    columns = np.arange(shown.shape[1])
    gap = below & lying.any(axis=0) & (elevation > elevation[top, columns])
    uppermost = np.where(
        np.isfinite(shown[top, columns]), shown[top, columns], cell_values[top, columns]
    )
    return np.where(gap, uppermost, np.where(below, shown, np.nan))


@dataclass(frozen=True)
class Tents:
    """The tents of a model's cells (:func:`tents`): each cell's centre (``centre``), how far
    its tent reaches along each axis towards lower values of it (``below``) and towards higher
    (``above``), and the cells touching each (``indptr``, ``indices``, as
    ``CellsAround.touching`` gives them)."""

    centre: np.ndarray
    below: np.ndarray
    above: np.ndarray
    indptr: np.ndarray
    indices: np.ndarray

    def weights(self, points, cell) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The height over each point of its own cell's tent and of each touching cell's
        (``cell`` is the position of the cell holding each point): the point (``row``), the
        cell (``node``) and the height, for every tent that stands over the point."""

        points = np.asarray(points, float).reshape(len(np.ravel(cell)), -1)
        cell = np.asarray(cell)
        count = np.diff(self.indptr)[cell] + 1
        row = np.repeat(np.arange(len(cell)), count)
        # Each point's first entry is its own cell, the rest the cells touching it, in order.
        step = np.arange(len(row)) - (np.cumsum(count) - count)[row]
        node = cell[row].copy()
        others = step > 0
        node[others] = self.indices[self.indptr[node[others]] + step[others] - 1]
        offset = points[row] - self.centre[node]
        reach = np.where(offset < 0.0, self.below[node], self.above[node])
        height = np.prod(np.clip(1.0 - np.abs(offset) / reach, 0.0, None), axis=1)
        some = height > 0.0
        return row[some], node[some], height[some]


def tents(cells: CellsAround) -> Tents:
    """The tent over each of a model's cells (:class:`Tents`): one on its centre, falling
    linearly along each axis, on each side, to nought at the centres of the smallest cells
    touching it on that side.

    On each side along each axis, a tent reaches half the cell's own extent and half the
    smallest extent of the cells touching it that lie beyond it on that side. It is therefore
    nought at every other cell's centre, whatever their sizes, and it stands only over the cell
    and the cells touching it: the cells of an octree, or of a 2-D section's mesh, sit on the
    grid of their own size, so the cells beyond a cell's face, edge or corner start there and
    reach at least that smallest extent from it. Among cells of one size each tent reaches the
    next centres, as the weights of bilinear (in three dimensions trilinear) interpolation do;
    across a change of size a tent reaches the centres of the cells beyond, so the drawing runs
    evenly from one centre to the next rather than crowding its change into the smaller cell. A
    side no cell lies beyond (the mesh's own edge) is reached as if a cell of the same size lay
    there. Each cell's neighbours must be among ``cells`` for its tent to be right:
    ``core.spatial.model_cells.cells_around`` reads two rings of cells around the points of a
    section cut from a 3-D model for that."""

    indptr, indices = cells.touching(TOUCH_TOLERANCE_M)
    extent = cells.high - cells.low
    owner = np.repeat(np.arange(len(extent)), np.diff(indptr))
    beyond = cells.low[indices] >= cells.high[owner] - TOUCH_TOLERANCE_M
    behind = cells.high[indices] <= cells.low[owner] + TOUCH_TOLERANCE_M
    reach = []
    for lying in (behind, beyond):
        smallest = np.full(extent.shape, np.inf)
        np.minimum.at(smallest, owner, np.where(lying, extent[indices], np.inf))
        reach.append((extent + np.where(np.isfinite(smallest), smallest, extent)) / 2.0)
    return Tents(cells.centre, reach[0], reach[1], indptr, indices)


def between(
    shape: Tents, values: Mapping[str, np.ndarray], cell, points, *, log=frozenset()
) -> dict[str, np.ndarray]:
    """Fields drawn between the centres of a model's cells at ``points`` (one coordinate per
    axis of the cells), each lying in the cell at position ``cell`` among the cells of ``shape``
    (:func:`tents`); ``values`` holds each field's value of every one of those cells.

    Each cell holding a value stands for its tent, and a point is drawn as the mean of the
    values of the cells whose tents stand over it, each weighed by its tent's height there: the
    drawing passes exactly through each cell's value at its centre, where no other tent stands,
    and never leaves the range of the values of the cell holding a point and the cells touching
    it. A cell holding no value of a field has no tent in it, and a point whose own cell holds
    none stays blank. Fields named in ``log`` are weighed in log10."""

    points = np.asarray(points, float).reshape(len(np.ravel(cell)), -1)
    cell = np.asarray(cell).ravel()
    weighed = {}
    for name, field in values.items():
        raw = np.asarray(field, float)
        field = raw
        if name in log:
            with np.errstate(divide="ignore", invalid="ignore"):
                field = np.where(raw > 0, np.log10(raw), np.nan)
        weighed[name] = raw, field
    out = {name: np.full(len(cell), np.nan) for name in values}
    for start in range(0, len(cell), TENT_CHUNK):
        part = slice(start, start + TENT_CHUNK)
        own = cell[part]
        row, node, height = shape.weights(points[part], own)
        # At a cell's centre only its own tent stands; the others' are nought there but for
        # rounding, so the centre takes its cell's value exactly.
        centred = np.all(
            np.abs(points[part] - shape.centre[own]) <= AT_CENTRE * shape.below[own], axis=1
        )
        for name, (raw, field) in weighed.items():
            usable = np.isfinite(field[node])
            total = np.bincount(row[usable], height[usable], minlength=len(own))
            summed = np.bincount(
                row[usable], height[usable] * field[node[usable]], minlength=len(own)
            )
            with np.errstate(divide="ignore", invalid="ignore"):
                drawn = summed / total
            drawn = 10.0**drawn if name in log else drawn
            # A centre takes its cell's value as recorded, not as it comes back from log10.
            drawn = np.where(centred, raw[own], drawn)
            out[name][part] = np.where(np.isfinite(field[own]), drawn, np.nan)
    return out


def cut_cells(
    points, model, cell, around: Mapping[int, CellsAround], fields: Sequence[str], *,
    log=frozenset(),
) -> dict[str, np.ndarray]:  # fmt: skip
    """Fields of a section cut from 3-D cell models, drawn between the centres of each model's
    cells in three dimensions (:func:`between`).

    The points are the section's pixels that lie in a cell: each its position (``points``:
    easting, northing, elevation), the ``model`` it lies in and the number of that model's
    ``cell`` holding it. ``around`` gives each model's cells around the section
    (``core.spatial.model_cells.cells_around``) with the value of each of ``fields``. Each
    model's cells are weighed only among their own. Fields named in ``log`` are weighed in
    log10. Returns each field as drawn at each point."""

    points = np.asarray(points, float).reshape(-1, 3)
    model = np.asarray(model).ravel()
    cell = np.asarray(cell).ravel()
    out = {name: np.full(len(points), np.nan) for name in fields}
    for which in np.unique(model):
        cells = around[int(which)]
        pick = np.flatnonzero(model == which)
        local = cells.local(cell[pick])
        pick, local = pick[local >= 0], local[local >= 0]
        if not len(pick):
            continue
        drawn = between(
            tents(cells), {name: cells.values[name] for name in fields}, local, points[pick],
            log=log,
        )  # fmt: skip
        for name in fields:
            out[name][pick] = drawn[name]
    return out
