"""How deep an interpreted body lies and how big it is, from its own cells and the ground.

A body the body inventory draws (``body_inventory.volume_inventory``) is a set of cubic cells on
its 25 m lattice, each with its depth below the ground of the model it was cut from. Its
dimensions are read here the way the inventory and the 3-D view read them, so every reader of a
body gives the same numbers:

- its top and base depth below ground are the inventory's (``target_geometry.depth_record``):
  the shallowest top face and the deepest base face of its cells, each below the ground over that
  cell, a top above the ground read as 0;
- its height is the vertical distance from its highest top face to its lowest base face, and its
  mean vertical thickness its volume over its plan area: the mean vertical distance through it
  over its footprint, the body inventory's true-thickness rule (``mean_thickness_across``) taken
  across the horizontal plane;
- its plan length and width are the extents of its footprint (the squares of the columns it
  occupies) along the horizontal principal axes of the columns' centres, so a cell's square
  projected on the axis widens their centres' spread, as the inventory widens its extents
  (``target_geometry.orientation_of``); and the bearing
  of its long axis is the first axis's, read only where the footprint is at least
  ``MIN_STRIKE_ELONGATION`` times longer than wide, the rule the 3-D view's shell parts follow
  (``magnetics.bodies.part_metrics``), since a nearly round footprint has no long axis.

A deposit-hypotheses run written before 20 November 2026 recorded no cells: its bodies are read as
the prism of their footprint between their top and base, as the drill calculation reads them
(:func:`of_footprint`); such a prism holds more ground than the body, so its volume and thickness
are not given.

These are the dimensions of a geophysical anomaly on a model's cells (:data:`ANOMALY_STATEMENT`).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation import target_geometry as tg
from mining_pipeline.core.magnetics.bodies import MIN_STRIKE_ELONGATION

__all__ = [
    "ANOMALY_STATEMENT",
    "CELLS",
    "FOOTPRINT",
    "MIN_STRIKE_ELONGATION",
    "BodyDimensions",
    "dimension_words",
    "of_cells",
    "of_footprint",
]

#: What the dimensions are, said wherever they are given. The owner's standing rule is that no
#: tonnage is taken from geophysics.
ANOMALY_STATEMENT = (
    "These are the dimensions of a geophysical anomaly as the inversion model's cells draw it (the "
    "cells the body inventory cut at the body's level), not of an orebody: an inversion body has "
    "no edge but the threshold it is cut at, and its depth and extent move with that threshold. "
    "No tonnage, grade or resource is given, and none should be derived from them."
)
#: How a body was measured: on its own cells, or as the prism of its footprint.
CELLS, FOOTPRINT = "cells", "footprint prism"
DEPTH_FROM_CELLS = (
    "the body inventory's rule on its cells: the shallowest top face and the deepest base face, "
    "each below the model's ground over that cell, a top above the ground read as 0"
)
DEPTH_RECORDED = (
    "as the run recorded them, the body inventory's rule on the model's ground; the run's cells "
    "carry no depth below ground (written before 2 December 2026)"
)
PRISM_BASIS = (
    "read as the prism of its plan footprint between its top and base, as the drill calculation "
    "reads a body of a run written before 20 November 2026, which recorded no cells: its plan "
    "dimensions are its footprint's, and its volume, height and thickness are not given, since "
    "the prism holds more ground than the body"
)
#: The finest and coarsest spacing a footprint is sampled at to find its axes, when it has no
#: cells to give them; a twentieth of its square root between the two.
FOOTPRINT_SAMPLE_M = (1.0, 5.0)
#: The corners of a column's square, in half cells from its centre.
CORNERS = ((-1.0, -1.0), (-1.0, 1.0), (1.0, -1.0), (1.0, 1.0))


@dataclass(frozen=True)
class BodyDimensions:
    """A body's size and depth below ground. ``None`` where a quantity is not measured:
    the volume, cells, height and thickness of a body read as a prism, the depths where no ground
    was given, and the bearing of a footprint too round to have a long axis."""

    measured_on: str
    cells: int | None
    cell_m: float | None
    volume_m3: float | None
    depth_to_top_m: float | None
    depth_to_base_m: float | None
    depth_basis: str
    vertical_extent_m: float | None
    mean_vertical_thickness_m: float | None
    plan_area_m2: float
    plan_length_m: float
    plan_width_m: float
    long_axis_bearing_deg: float | None
    basis: str

    def record(self) -> dict[str, Any]:
        return asdict(self)

    def with_depths(self, top: float, base: float, basis: str) -> BodyDimensions:
        """The same body with the top and base depths ``top`` and ``base``, measured as
        ``basis`` says (a run's recorded depths, where its cells carry no ground)."""

        return replace(
            self,
            depth_to_top_m=_finite(top),
            depth_to_base_m=_finite(base),
            depth_basis=basis,
        )


def _finite(value) -> float | None:
    try:
        number = float(value)
    except TypeError, ValueError:
        return None
    return number if math.isfinite(number) else None


def _plan_axes(columns: np.ndarray, outline: np.ndarray) -> tuple[float, float, float | None]:
    """Length, width and long-axis bearing of a footprint whose columns are centred at
    ``columns`` (plan easting, northing) and whose outline passes through ``outline``.

    The axes are the principal axes of the column centres, each column counting once; each
    extent is the outline's along the axis, which for a body of cells is the spread of its
    columns' corners, so a cell's square projected on the axis widens the spread of their
    centres (``target_geometry.orientation_of`` widens its extents the same way). The bearing is
    clockwise from grid north, between 0 and 180 since an axis has no sense, and ``None`` below
    ``MIN_STRIKE_ELONGATION``."""

    centred = columns - columns.mean(axis=0)
    # North and east where every direction is a principal axis: one column, or equal spreads.
    major, minor = np.array([0.0, 1.0]), np.array([1.0, 0.0])
    if len(columns) > 1:
        values, vectors = np.linalg.eigh(centred.T @ centred / len(columns))
        if not np.isclose(values[0], values[1]):
            major, minor = vectors[:, 1], vectors[:, 0]
    length, width = float(np.ptp(outline @ major)), float(np.ptp(outline @ minor))
    if width > length:
        length, width, major = width, length, minor
    bearing = math.degrees(math.atan2(float(major[0]), float(major[1]))) % 180.0
    elongated = width > 0 and length / width >= MIN_STRIKE_ELONGATION
    return length, width, (round(bearing, 6) % 180.0 if elongated else None)


def of_cells(
    points,
    cell: float,
    *,
    depths=None,
    terrain_of: Callable | None = None,
) -> BodyDimensions:
    """The dimensions of a body made of the cubic cells of side ``cell`` centred at ``points``
    (easting, northing, elevation). The ground is the depth below it of each cell's centre
    (``depths``, as the body inventory's depth cube gives it) or the ground elevation at any
    easting and northing (``terrain_of``); without either, the depths are ``None``."""

    centres = np.asarray(points, dtype=float).reshape(-1, 3)
    if not len(centres):
        raise ValueError("a body's dimensions need at least one cell")
    cell = float(cell)
    if not math.isfinite(cell) or cell <= 0:
        raise ValueError("a body's cells need a positive size")
    # Columns by their centres to the millimetre: cell centres a cell apart never round together.
    columns = np.unique(np.round(centres[:, :2], 3), axis=0)
    volume = len(centres) * cell**3
    plan_area = len(columns) * cell**2
    corners = (columns[:, None, :] + 0.5 * cell * np.array(CORNERS)[None, :, :]).reshape(-1, 2)
    length, width, bearing = _plan_axes(columns, corners)
    top = bottom = None
    depth_basis = "not measured: no ground was given"
    if depths is not None or terrain_of is not None:
        measured = tg.depth_record(
            centres,
            cell,
            depths=None if depths is None else np.asarray(depths, dtype=float).reshape(-1),
            terrain_of=terrain_of,
            weighting="volume",
        )
        top, bottom = _finite(measured["depth_to_top_m"]), _finite(measured["depth_to_bottom_m"])
        depth_basis = (
            DEPTH_FROM_CELLS
            if top is not None and bottom is not None
            else f"not measured: {measured['depth_basis']}"
        )
        if top is not None and bottom is not None:
            bottom = max(top, bottom)
    return BodyDimensions(
        measured_on=CELLS,
        cells=len(centres),
        cell_m=cell,
        volume_m3=volume,
        depth_to_top_m=top,
        depth_to_base_m=bottom,
        depth_basis=depth_basis,
        vertical_extent_m=float(np.ptp(centres[:, 2])) + cell,
        mean_vertical_thickness_m=volume / plan_area,
        plan_area_m2=plan_area,
        plan_length_m=length,
        plan_width_m=width,
        long_axis_bearing_deg=bearing,
        basis=(
            "the body's own cells: volume their count times a cell's; height from the highest "
            "top face to the lowest base face; mean vertical thickness the volume over the plan "
            "area; plan length and width the extents of its columns' squares along the principal "
            "axes of their centres; long-axis bearing clockwise from grid north, given where the "
            f"footprint is at least {MIN_STRIKE_ELONGATION:g} times longer than wide"
        ),
    )


def of_footprint(footprint, depth_from_m: float, depth_to_m: float) -> BodyDimensions:
    """The dimensions of a body known only as the prism of its plan ``footprint`` (a shapely
    polygon) between its top and base depths: its plan dimensions, its footprint's, and its
    depths as given; its volume, cells, height and thickness are not measured."""

    import shapely

    area = float(footprint.area)
    spacing = min(max(math.sqrt(area) / 20.0, FOOTPRINT_SAMPLE_M[0]), FOOTPRINT_SAMPLE_M[1])
    low_x, low_y, high_x, high_y = footprint.bounds
    xs = np.arange(low_x + spacing / 2.0, high_x, spacing)
    ys = np.arange(low_y + spacing / 2.0, high_y, spacing)
    grid_x, grid_y = np.meshgrid(xs, ys)
    inside = shapely.contains_xy(footprint, grid_x, grid_y)
    columns = np.column_stack((grid_x[inside], grid_y[inside]))
    if not len(columns):
        point = footprint.representative_point()
        columns = np.array([[point.x, point.y]])
    length, width, bearing = _plan_axes(columns, shapely.get_coordinates(footprint))
    return BodyDimensions(
        measured_on=FOOTPRINT,
        cells=None,
        cell_m=None,
        volume_m3=None,
        depth_to_top_m=_finite(depth_from_m),
        depth_to_base_m=_finite(depth_to_m),
        depth_basis="as the run recorded them",
        vertical_extent_m=None,
        mean_vertical_thickness_m=None,
        plan_area_m2=area,
        plan_length_m=length,
        plan_width_m=width,
        long_axis_bearing_deg=bearing,
        basis=PRISM_BASIS,
    )


def _metres(value: float | None, spec: str = ",.0f") -> str:
    return "unknown" if value is None else format(value, spec)


def dimension_words(record) -> str:
    """A body's dimensions in one sentence (``record`` a :class:`BodyDimensions` or its
    :meth:`~BodyDimensions.record`, or a table row holding its fields).

    Its depths are read from the ground over each of its cells, its height in elevation from its
    highest cell top to its lowest cell base, so on sloping ground, or where its top cells stand
    above the ground, the height is more than the depths' difference; the sentence says so
    there rather than leave the two to read as a contradiction."""

    found = record.record() if isinstance(record, BodyDimensions) else dict(record)

    def value(key: str) -> float | None:
        return _finite(found.get(key))

    top, base = value("depth_to_top_m"), value("depth_to_base_m")
    depth = (
        ("from the ground surface" if top == 0 else f"from {_metres(top, '.1f')} m")
        + f" to {_metres(base, '.1f')} m below ground"
        if top is not None or base is not None
        else "at a depth not recorded"
    )
    bearing = value("long_axis_bearing_deg")
    plan = (
        f"{_metres(value('plan_length_m'))} m long and {_metres(value('plan_width_m'))} m wide in "
        "plan, "
        + (
            f"its long axis bearing {bearing:.0f} degrees"
            if bearing is not None
            else "nearly round, with no long axis"
        )
    )
    cells, volume = value("cells"), value("volume_m3")
    if found.get("measured_on") == FOOTPRINT or cells is None or volume is None:
        return (
            f"Read as the prism of its footprint (its run recorded no cells): {depth}; {plan}; "
            "its volume and thickness are not measured."
        )
    height = value("vertical_extent_m")
    apart = (
        height is not None and top is not None and base is not None and height > base - top + 0.05
    )
    return (
        f"{cells:,.0f} cells of {value('cell_m') or 0:g} m ({volume:,.0f} m3); {depth}; "
        f"{_metres(height)} m high from its highest cell top to its lowest cell base"
        + (
            " (in elevation, while each depth is from the ground over its own cell)"
            if apart
            else ""
        )
        + f", {_metres(value('mean_vertical_thickness_m'))} m thick vertically on average; {plan}."
    )
