"""How a section is drawn between the centres of its model's cells, for display only.

Every model is drawn cell for cell, except where the owner agreed on 18 November 2026 that a
section may be interpolated between the centres of its cells: a 2.5-D DC/IP section, and a
section cut from a 3-D model (susceptibility, the joint 3-D IP model along a line). Their cells,
drawn whole, read as blocks the smooth inversion does not hold.

The interpolation is linear on a Delaunay triangulation of the centres in the section's own
(along, elevation) frame, each point the weighted mean of the three centres around it (its
barycentric weights), so it passes exactly through every centre's value and never leaves the
range of the three: every peak and low drawn is a cell's own value at its cell's centre, and only
the steps between cells are filled. Nothing is smoothed.

A triangle is used only where its three cells touch one another in the section, along an edge or
at a corner (:func:`centre_mesh`). The hull of the centres spans every hollow their outline
leaves, such as a valley in the ground the cells lie under, and a triangle across one would
interpolate between cells far apart.

No triangle covers the half-cell between the outermost centres and the model's edge: under the
ground, above the uppermost centres; at depth, below the deepest, where a model's cells are
largest; and past the centres at a section's ends. A point there is drawn as the field is level
with its own cell's centre; else as its own column is drawn nearest it in its cell (above a top
cell that stands higher than its neighbours, the triangles' edge directly below); else in line
with its cell's centre (a column wholly past a section's last centres); else at it
(:class:`Reach`, :func:`edges`, :func:`drawn`). The drawing thus runs on from the edge of the
triangles to the cell's edge without a step. Drawn in
its cell's own value instead, each such half-cell read as a block, the widest at depth, where a
mesh's cells are coarse. Only a point that none of the three reaches keeps its cell's value, and a
point no cell contains stays blank. Colour stretches, thresholds, depths of investigation and
every quoted value are still read from the cells.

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

from dataclasses import dataclass
from typing import Any

import numpy as np

__all__ = [
    "TOUCH_TOLERANCE_M",
    "Barycentric",
    "Carried",
    "CentreMesh",
    "Reach",
    "carried",
    "centre_mesh",
    "cut_cells",
    "drawn",
    "edges",
    "up_to_ground",
]

#: Two cells of a section touch where the gap between their outlines is at most this, in metres,
#: so cell edges written with rounding still meet.
TOUCH_TOLERANCE_M = 1e-3
#: A point this close to a centre in barycentric weight takes the centre's value exactly, so the
#: drawing at a cell's centre is its cell's value, not that value less a rounding error.
AT_CENTRE = 1e-9


@dataclass(frozen=True)
class Barycentric:
    """Where points lie among a :class:`CentreMesh`'s centres: for each point the three centres
    of the triangle holding it (``nodes``, -1 where no triangle used for drawing holds it) and its
    weight on each (``weights``, summing to one)."""

    nodes: np.ndarray
    weights: np.ndarray

    @property
    def inside(self) -> np.ndarray:
        return self.nodes[:, 0] >= 0

    def interpolate(self, values, *, log: bool = False) -> np.ndarray:
        """``values`` (one per centre) at each point, linear between the three centres around it,
        or between their log10 where ``log``; NaN where no triangle holds the point or a centre
        around it holds no value (or, under ``log``, none above zero)."""

        values = np.asarray(values, float)
        out = np.full(len(self.nodes), np.nan)
        inside = self.inside
        if not inside.any():
            return out
        nodes, weights = self.nodes[inside], self.weights[inside]
        corner = values[nodes]
        if log:
            with np.errstate(divide="ignore", invalid="ignore"):
                field = np.where(corner > 0, np.log10(corner), np.nan)
        else:
            field = corner
        # The heaviest centre is the reference: three equal values give that value exactly, and a
        # point at a centre takes it with no rounding error.
        first = np.argmax(weights, axis=1)
        rows = np.arange(len(nodes))
        reference = field[rows, first]
        mixed = reference + np.sum(weights * (field - reference[:, None]), axis=1)
        result = 10.0**mixed if log else mixed
        at_centre = weights[rows, first] >= 1.0 - AT_CENTRE
        out[inside] = np.where(
            at_centre & np.isfinite(field[rows, first]), corner[rows, first], result
        )
        return out


@dataclass(frozen=True)
class CentreMesh:
    """The centres of a section's cells, triangulated for linear interpolation between them:
    ``triangulation`` (``scipy.spatial.Delaunay``, ``None`` where the centres span no area) and
    ``kept``, the triangles whose three cells touch one another, which alone are drawn."""

    triangulation: Any
    kept: np.ndarray

    def locate(self, along, elevation) -> Barycentric:
        """The centres around each point (``along``, ``elevation``) and its weights on them."""

        points = np.c_[np.ravel(np.asarray(along, float)), np.ravel(np.asarray(elevation, float))]
        nodes = np.full((len(points), 3), -1)
        weights = np.zeros((len(points), 3))
        if self.triangulation is None or not len(points):
            return Barycentric(nodes, weights)
        finite = np.isfinite(points).all(axis=1)
        simplex = np.full(len(points), -1)
        simplex[finite] = self.triangulation.find_simplex(points[finite])
        held = simplex >= 0
        held[held] = self.kept[simplex[held]]
        if not held.any():
            return Barycentric(nodes, weights)
        transform = self.triangulation.transform[simplex[held]]
        first = np.einsum("ijk,ik->ij", transform[:, :2, :], points[held] - transform[:, 2, :])
        weights[held] = np.c_[first, 1.0 - first.sum(axis=1)]
        nodes[held] = self.triangulation.simplices[simplex[held]]
        return Barycentric(nodes, weights)


def centre_mesh(along, elevation, outline) -> CentreMesh:
    """The cells' centres (``along``, ``elevation``, one per cell, in the section's frame)
    triangulated, keeping the triangles whose three cells touch one another.

    ``outline`` gives each cell's extent in the section, (along from, along to, elevation from,
    elevation to): its square for a 2-D section's cell, the part of the section a 3-D model's cell
    is drawn on for a section cut from one. Two cells touch where neither outline lies more than
    :data:`TOUCH_TOLERANCE_M` beyond the other, along or up."""

    from scipy.spatial import Delaunay, QhullError

    points = np.c_[np.asarray(along, float), np.asarray(elevation, float)]
    outline = np.asarray(outline, float).reshape(-1, 4)
    empty = CentreMesh(None, np.zeros(0, bool))
    if len(points) < 3 or not np.isfinite(points).all():
        return empty
    try:
        triangulation = Delaunay(points)
    except QhullError:
        return empty
    simplices = triangulation.simplices
    kept = np.ones(len(simplices), bool)
    for a, b in ((0, 1), (1, 2), (2, 0)):
        first, second = outline[simplices[:, a]], outline[simplices[:, b]]
        apart_along = np.maximum(first[:, 0] - second[:, 1], second[:, 0] - first[:, 1])
        apart_up = np.maximum(first[:, 2] - second[:, 3], second[:, 2] - first[:, 3])
        kept &= (apart_along <= TOUCH_TOLERANCE_M) & (apart_up <= TOUCH_TOLERANCE_M)
    return CentreMesh(triangulation, kept)


@dataclass(frozen=True)
class Reach:
    """Where the points of a section that lie in a cell but that no triangle used for drawing
    reaches are drawn from (:func:`edges`, :func:`drawn`), in this order:

    - ``level``: the field level with the point's cell's centre;
    - the drawing at the nearest drawn point of the point's own column in its own cell:
      ``order`` sorts the points by cell, column and elevation, and ``first`` and ``last`` give,
      in that order, the bounds of each point's run of its cell and column;
    - ``in_line``: the field in line with the cell's centre, for a column wholly past a
      section's last centres;
    - ``at``: the field at the cell's centre.

    Each of ``level``, ``in_line`` and ``at`` is the indices of the points it moves and where
    those lie among the centres."""

    level: tuple[np.ndarray, Barycentric]
    order: np.ndarray
    first: np.ndarray
    last: np.ndarray
    elevation: np.ndarray
    in_line: tuple[np.ndarray, Barycentric]
    at: tuple[np.ndarray, Barycentric]


def edges(
    mesh: CentreMesh, located: Barycentric, along, elevation, centre, held, cell
) -> Reach | None:
    """Where the points of a section that lie in a cell (``held``) but that no triangle used for
    drawing reaches (``located``, :meth:`CentreMesh.locate`) are drawn from (:class:`Reach`).
    ``along`` and ``elevation`` are the points' places in the section (on a grid, so a column's
    points share their ``along``), ``centre`` their cells' centres there, (along, elevation) per
    point, and ``cell`` the cell holding each. ``None`` where every point is reached.

    A model's top cells step with the terrain: where one stands above its neighbours, the
    triangles' upper edge runs down from its centre to theirs, and the points above that edge in
    its column do not lie level with its centre inside any triangle. The edge directly below
    them, in their own column, varies along the section as the centres do; their cell's value
    would be a block, and the field in line with the centre would not join the edge below."""

    along = np.ravel(np.asarray(along, float))
    elevation = np.ravel(np.asarray(elevation, float))
    centre = np.asarray(centre, float).reshape(-1, 2)
    cell = np.ravel(np.asarray(cell))
    index = np.flatnonzero(np.ravel(np.asarray(held, bool)) & ~located.inside)
    if not len(index):
        return None
    order = np.lexsort((elevation, along, cell))
    starts = np.flatnonzero(
        np.r_[True, (cell[order][1:] != cell[order][:-1]) | (along[order][1:] != along[order][:-1])]
    )
    run = np.cumsum(np.isin(np.arange(len(order)), starts)) - 1
    ends = np.r_[starts[1:], len(order)] - 1
    return Reach(
        level=(index, mesh.locate(along[index], centre[index, 1])),
        order=order,
        first=starts[run],
        last=ends[run],
        elevation=elevation[order],
        in_line=(index, mesh.locate(centre[index, 0], elevation[index])),
        at=(index, mesh.locate(centre[index, 0], centre[index, 1])),
    )


def _from_column(between: np.ndarray, held: np.ndarray, reach: Reach) -> np.ndarray:
    """``between`` with each held point it leaves blank given the drawing at the nearest drawn
    point of its own column in its own cell (:class:`Reach`), where there is one."""

    sorted_values = between[reach.order]
    drawn_here = np.isfinite(sorted_values)
    gap = held[reach.order] & ~drawn_here
    if not gap.any() or not drawn_here.any():
        return between
    positions = np.arange(len(sorted_values))
    below = np.maximum.accumulate(np.where(drawn_here, positions, -1))
    above = np.minimum.accumulate(np.where(drawn_here, positions, len(positions))[::-1])[::-1]
    below = np.where(below >= reach.first, below, -1)
    above = np.where(above <= reach.last, above, -1)
    z = reach.elevation
    far = np.inf
    to_below = np.where(below >= 0, np.abs(z - z[np.maximum(below, 0)]), far)
    to_above = np.where(above >= 0, np.abs(z[np.maximum(above, 0)] - z), far)
    nearest = np.where(to_below <= to_above, below, above)
    taken = gap & (nearest >= 0)
    out = between.copy()
    out[reach.order[taken]] = sorted_values[nearest[taken]]
    return out


def drawn(
    located: Barycentric, values, cell_values, *, log: bool = False, reach: Reach | None = None
) -> np.ndarray:
    """A field as drawn at points :func:`CentreMesh.locate` placed: interpolated between the
    centres around each point (``values``, one per centre; in log10 where ``log``); where no
    triangle used for drawing holds it, or a centre around it holds no value, as ``reach``
    (:class:`Reach`, :func:`edges`) draws it: level with its cell's centre, else as its column
    is drawn nearest it in its cell, else in line with its cell's centre, else at it; and only
    then the value of the cell that contains it (``cell_values``, one per point). A point no
    cell contains (NaN in ``cell_values``) stays blank."""

    cell_values = np.ravel(np.asarray(cell_values, float))
    between = located.interpolate(values, log=log)
    held = np.isfinite(cell_values)

    def fill(moves: tuple[np.ndarray, Barycentric]) -> None:
        index, moved = moves
        empty = ~np.isfinite(between[index])
        if empty.any():
            between[index[empty]] = moved.interpolate(values, log=log)[empty]

    if reach is not None:
        fill(reach.level)
        between = _from_column(between, held, reach)
        fill(reach.in_line)
        fill(reach.at)
    return np.where(held & np.isfinite(between), between, cell_values)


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


def cut_cells(
    along, elevation, plan, model, cell, centre, fields: dict[str, np.ndarray], *, step: float,
    log=frozenset(),
) -> dict[str, np.ndarray]:  # fmt: skip
    """Fields of a vertical section cut from 3-D cell models, drawn interpolated between the
    centres of the cells the section cuts.

    The points are the section's pixels that lie in a cell, on a grid ``step`` metres a side:
    each its ``along`` and ``elevation`` in the section's frame and its ``plan`` position
    (easting, northing), the ``model`` and the ``cell`` of that model holding it, that cell's
    ``centre`` (easting, northing, elevation) and each field's value of that cell (``fields``).

    A cell's centre in the section is its centre's elevation, at the point of the section nearest
    its centre in plan, kept within the stretch of the section the cell is drawn on: a section
    through the centres of a row of cells has them exactly, and one that only clips a cell's
    corner puts its centre on the corner it clips, not beside it in another cell's. Its outline
    in the section is that stretch and the elevations it is drawn over, the outlines
    :func:`centre_mesh` judges touching by. Each model's cells are interpolated among themselves,
    never with another model's. Fields named in ``log`` are interpolated in log10. Returns each
    field as drawn at each point (:func:`drawn`), a point past the triangles drawn from its cell's
    centre in the section (:func:`edges`)."""

    along = np.asarray(along, float).ravel()
    elevation = np.asarray(elevation, float).ravel()
    plan = np.asarray(plan, float).reshape(-1, 2)
    model = np.asarray(model).ravel()
    cell = np.asarray(cell).ravel()
    centre = np.asarray(centre, float).reshape(-1, 3)
    columns = {name: np.asarray(values, float).ravel() for name, values in fields.items()}
    out = {name: values.copy() for name, values in columns.items()}
    half = step / 2.0
    for which in np.unique(model):
        pick = np.flatnonzero(model == which)
        _, node = np.unique(cell[pick], return_inverse=True)
        node = node.ravel()
        # Each cell's pixels by their place along the section: the first and last of each.
        order = np.lexsort((along[pick], node))
        breaks = np.flatnonzero(np.diff(node[order])) + 1
        first = pick[order[np.r_[0, breaks]]]
        last = pick[order[np.r_[breaks - 1, len(order) - 1]]]
        bottom = np.full(len(first), np.inf)
        top = np.full(len(first), -np.inf)
        np.minimum.at(bottom, node, elevation[pick])
        np.maximum.at(top, node, elevation[pick])
        low, high = along[first], along[last]
        way = plan[last] - plan[first]
        length = np.einsum("ij,ij->i", way, way)
        reach = np.einsum("ij,ij->i", centre[first, :2] - plan[first], way)
        share = np.divide(reach, length, out=np.zeros(len(first)), where=length > 0)
        place = np.clip(low + share * (high - low), low - half, high + half)
        mesh = centre_mesh(
            place, centre[first, 2], np.c_[low - half, high + half, bottom - half, top + half]
        )
        located = mesh.locate(along[pick], elevation[pick])
        reach = edges(
            mesh, located, along[pick], elevation[pick], np.c_[place, centre[first, 2]][node],
            np.ones(len(pick), bool), node,
        )  # fmt: skip
        for name, values in columns.items():
            out[name][pick] = drawn(
                located, values[first], values[pick], log=name in log, reach=reach
            )
    return out
