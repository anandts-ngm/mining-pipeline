"""Where a magnetic survey's coverage leaves anomalies and bodies open, and how far to extend it.

A survey sees a source only where it flew over it and far enough beyond it for the source's
field to fall back to the background. At the edge of the coverage the data stop, so a body an
inversion draws there, or a gridded anomaly still strong at the edge, is not closed by the data:
the readings cannot say whether it ends at the edge or continues beyond it. This module answers
four questions from a finished run's own records, and draws nothing:

- **Which bodies reach the edge** (:func:`open_bodies`): an inversion's anomaly body whose cells
  lie in the outermost ring of cells inside the ground its model was drawn over (its footprint).
  The model resolves nothing finer than a cell, so a body there is not closed inside the ground
  its readings cover.
- **Which stretches of the gridded edge are open** (:func:`edge_profile`, :func:`open_stretches`):
  where a grid is still at or above a stated level at the coverage edge and still rising towards
  it, the source's maximum lies at the edge or beyond it.
- **How far beyond the edge to fly** (:func:`extension_margin_m`): the vertical field of a
  vertically magnetised compact source (a dipole, the reduction to the pole's assumption) at
  depth ``z`` below the sensor changes sign at a horizontal distance of ``sqrt(2) z`` from it
  (Blakely 1995, *Potential Theory in Gravity and Magnetic Applications*, eq. 4.13: the
  vertical component of a vertical dipole is proportional to ``(2 z^2 - x^2) / (x^2 + z^2)^(5/2)``)
  and beyond that is a negative tail under 2 % of its peak. A source that ends at the edge
  therefore leaves its main lobe within ``sqrt(2) z`` of its end, and lines flown that far beyond
  the edge see the lobe close, or see the source continue.
- **What the extension costs** (:func:`flight_throughput`): the line-kilometres a flight and the
  flights a day the survey itself achieved, for lines laid over the extension on the existing
  lines' own grid by ``survey_lines.parallel_lines``.

The readings behind a gridded edge and an inverted body are the same readings: an open grid edge
and an open body at the same place are one observation, not two that corroborate each other.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

__all__ = [
    "DIPOLE_ZERO_CROSSING",
    "EdgeBody",
    "Throughput",
    "edge_profile",
    "extension_margin_m",
    "flight_throughput",
    "open_bodies",
    "open_stretches",
]

#: The horizontal distance, in depths below the sensor, at which the vertical field of a vertical
#: dipole changes sign (Blakely 1995, eq. 4.13): ``(2 z^2 - x^2)`` vanishes at ``x = sqrt(2) z``.
DIPOLE_ZERO_CROSSING = math.sqrt(2.0)


def extension_margin_m(depth_below_sensor_m: float) -> float:
    """How far beyond a source's end its main lobe reaches: :data:`DIPOLE_ZERO_CROSSING` times the
    source's depth below the sensor (sensor clearance plus the source's depth below ground)."""

    depth = float(depth_below_sensor_m)
    if not math.isfinite(depth) or depth < 0:
        raise ValueError("a depth below the sensor must be finite and not negative")
    return DIPOLE_ZERO_CROSSING * depth


@dataclass(frozen=True)
class EdgeBody:
    """One body's contact with the edge of the ground its model was drawn over.

    ``edge_cells`` are its cells whose plan centre lies within one cell width of the footprint's
    boundary; ``edge_length_m`` the length of boundary within one cell width of any of them;
    ``outward_bearing_deg`` the mean direction (degrees clockwise from north) from those cells to
    the nearest boundary point, None where it has none; ``edge_top_m`` and ``edge_base_m`` the
    depth below ground of the top and base faces of its edge cells, and ``top_m`` and ``base_m``
    those of all its cells."""

    target: str
    cells: int
    edge_cells: int
    edge_length_m: float
    outward_bearing_deg: float | None
    edge_top_m: float | None
    edge_base_m: float | None
    top_m: float
    base_m: float

    @property
    def is_open(self) -> bool:
        return self.edge_cells > 0

    @property
    def edge_share(self) -> float:
        return self.edge_cells / self.cells if self.cells else 0.0


def _outer_ring(footprint):
    from shapely.geometry import MultiPolygon, Polygon

    polygons = footprint.geoms if isinstance(footprint, MultiPolygon) else [footprint]
    if not all(isinstance(p, Polygon) for p in polygons) or footprint.is_empty:
        raise ValueError("a footprint must be a non-empty polygon or multipolygon")
    return footprint.boundary


def open_bodies(cells: pd.DataFrame, footprint, *, cell_m: float | None = None) -> list[EdgeBody]:
    """Each body's contact with the edge of ``footprint``, the ground its model was drawn over.

    ``cells`` holds one row per body cell: ``target``, ``easting``, ``northing``, ``depth_m``
    (depth below ground of the cell's centre) and ``cell_m`` (its edge length), the form of a
    deposit-hypotheses run's body cells. ``cell_m`` given overrides the cells' own widths."""

    import shapely

    required = {"target", "easting", "northing", "depth_m"}
    missing = required - set(cells.columns)
    if missing:
        raise ValueError(f"body cells lack {sorted(missing)}")
    if cell_m is None and "cell_m" not in cells.columns:
        raise ValueError("body cells need their cell_m, or a cell_m for all of them")
    ring = _outer_ring(footprint)
    results = []
    for target, own in cells.groupby("target", sort=True):
        widths = (
            np.full(len(own), float(cell_m)) if cell_m is not None else own.cell_m.to_numpy(float)
        )
        points = shapely.points(own.easting.to_numpy(float), own.northing.to_numpy(float))
        distance = shapely.distance(points, ring)
        at_edge = distance <= widths
        depth = own.depth_m.to_numpy(float)
        top, base = depth - widths / 2.0, depth + widths / 2.0
        bearing, length, edge_top, edge_base = None, 0.0, None, None
        if at_edge.any():
            near = shapely.shortest_line(points[at_edge], ring)
            ends = np.array([np.asarray(line.coords)[[0, -1]] for line in near])
            step = ends[:, 1] - ends[:, 0]
            moving = np.hypot(step[:, 0], step[:, 1]) > 0
            if moving.any():
                east, north = step[moving, 0].sum(), step[moving, 1].sum()
                if math.hypot(east, north) > 0:
                    bearing = math.degrees(math.atan2(east, north)) % 360.0
            reach = shapely.union_all(shapely.buffer(points[at_edge], widths[at_edge]))
            length = float(ring.intersection(reach).length)
            edge_top, edge_base = float(top[at_edge].min()), float(base[at_edge].max())
        results.append(
            EdgeBody(
                target=str(target),
                cells=len(own),
                edge_cells=int(at_edge.sum()),
                edge_length_m=length,
                outward_bearing_deg=bearing,
                edge_top_m=edge_top,
                edge_base_m=edge_base,
                top_m=float(top.min()),
                base_m=float(base.max()),
            )
        )
    return results


def _sample(values: np.ndarray, transform, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """The value of the grid cell holding each point (NaN outside the grid or in a blank cell)."""

    inverse = ~transform
    columns, rows = inverse * (np.asarray(x, float), np.asarray(y, float))
    rows, columns = np.floor(rows).astype(int), np.floor(columns).astype(int)
    inside = (rows >= 0) & (rows < values.shape[0]) & (columns >= 0) & (columns < values.shape[1])
    out = np.full(len(rows), np.nan)
    out[inside] = values[rows[inside], columns[inside]]
    return out


def edge_profile(
    values: np.ndarray,
    transform,
    coverage,
    *,
    step_m: float,
    inward_m: float,
    outward_m: float | None = None,
    edge_inset_m: float | None = None,
) -> pd.DataFrame:
    """A grid read along the boundary of ``coverage`` every ``step_m``, ring by ring (``ring``, the
    exterior and any holes of each polygon): at each boundary point its
    outward direction (``outward_bearing_deg``), the grid ``edge_inset_m`` inside the boundary
    (``edge_value``; half a grid cell when not given, so the value is the outermost cell's) and
    ``inward_m`` further in (``inner_value``), whether the grid rises towards the edge
    (``rising``), and whether the ground ``outward_m`` beyond the point (``inward_m`` when not
    given) lies outside the coverage (``faces_outside``). A point that does not face outside lies
    in a notch or gap between lines narrower than that: ground for infill, not for extension.
    ``transform`` is the grid's north-up affine (rasterio's ``Affine``)."""

    import shapely

    if step_m <= 0 or inward_m <= 0:
        raise ValueError("the step and the inward distance must be positive")
    inset = abs(transform.a) / 2.0 if edge_inset_m is None else float(edge_inset_m)
    beyond = float(inward_m if outward_m is None else outward_m)
    rows = []
    boundary = _outer_ring(coverage)
    for number, ring in enumerate(getattr(boundary, "geoms", [boundary])):
        count = max(int(math.ceil(ring.length / step_m)), 1)
        at = np.arange(count) * (ring.length / count)
        points = shapely.line_interpolate_point(ring, at)
        ahead = shapely.line_interpolate_point(ring, (at + 1.0) % ring.length)
        behind = shapely.line_interpolate_point(ring, (at - 1.0) % ring.length)
        xy = shapely.get_coordinates(points)
        tangent = shapely.get_coordinates(ahead) - shapely.get_coordinates(behind)
        norm = np.hypot(tangent[:, 0], tangent[:, 1])
        norm[norm == 0] = 1.0
        normal = np.column_stack([tangent[:, 1], -tangent[:, 0]]) / norm[:, None]
        # The normal is turned outward where a point a metre along it falls outside the coverage.
        probe = xy + normal
        outside = ~shapely.contains_xy(coverage, probe[:, 0], probe[:, 1])
        normal[~outside] *= -1.0
        edge_xy = xy - normal * inset
        inner_xy = xy - normal * (inset + inward_m)
        far = xy + normal * beyond
        faces = ~shapely.contains_xy(coverage, far[:, 0], far[:, 1])
        edge = _sample(values, transform, edge_xy[:, 0], edge_xy[:, 1])
        inner = _sample(values, transform, inner_xy[:, 0], inner_xy[:, 1])
        rows.append(
            pd.DataFrame(
                {
                    "ring": number,
                    "easting": xy[:, 0],
                    "northing": xy[:, 1],
                    "along_m": at,
                    "ring_length_m": ring.length,
                    "outward_bearing_deg": np.degrees(np.arctan2(normal[:, 0], normal[:, 1]))
                    % 360.0,
                    "edge_value": edge,
                    "inner_value": inner,
                    "rising": edge > inner,
                    "faces_outside": faces,
                }
            )
        )
    return pd.concat(rows, ignore_index=True)


def open_stretches(profile: pd.DataFrame, is_open, *, step_m: float) -> pd.DataFrame:
    """Runs of consecutive boundary points of ``profile`` (:func:`edge_profile`) where ``is_open``
    holds, each with its first and last point, length (points times ``step_m``) and mean outward
    bearing; ``members`` are its points' index labels in ``profile``. A run that wraps round the
    end of its ring is joined to the run at its start."""

    flags = np.asarray(is_open, bool)
    if len(flags) != len(profile):
        raise ValueError("one flag per profile point")
    runs = []
    for _, ring in profile.assign(_open=flags).groupby("ring", sort=False):
        mask = ring._open.to_numpy(bool)
        if not mask.any():
            continue
        if mask.all():
            groups = [np.arange(len(mask))]
        else:
            start = int(np.flatnonzero(~mask)[0])
            order = np.roll(np.arange(len(mask)), -start)
            rolled = mask[order]
            edges = np.flatnonzero(np.diff(np.r_[0, rolled.astype(int), 0]))
            groups = [order[a:b] for a, b in zip(edges[::2], edges[1::2], strict=True)]
        for members in groups:
            part = ring.iloc[members]
            angles = np.radians(part.outward_bearing_deg.to_numpy(float))
            runs.append(
                {
                    "points": len(members),
                    "length_m": len(members) * step_m,
                    "start_easting": float(part.easting.iloc[0]),
                    "start_northing": float(part.northing.iloc[0]),
                    "end_easting": float(part.easting.iloc[-1]),
                    "end_northing": float(part.northing.iloc[-1]),
                    "outward_bearing_deg": float(
                        math.degrees(math.atan2(np.sin(angles).sum(), np.cos(angles).sum())) % 360.0
                    ),
                    "members": part.index.to_numpy(),
                }
            )
    return pd.DataFrame(runs)


@dataclass(frozen=True)
class Throughput:
    """What a survey's own flights achieved: line-kilometres flown per flight and flights per
    flying day (each a median with its range over flights or days), the flights, the flying days
    and the line-kilometres in all."""

    flights: int
    flying_days: int
    line_km: float
    km_per_flight_median: float
    km_per_flight_range: tuple[float, float]
    flights_per_day_median: float
    flights_per_day_range: tuple[int, int]
    km_per_day_median: float
    km_per_day_range: tuple[float, float]

    def flights_for(self, line_km: float) -> int:
        """Flights for ``line_km`` at the median line-kilometres a flight, rounded up."""

        return int(math.ceil(float(line_km) / self.km_per_flight_median))

    def days_for(self, flights: int) -> int:
        """Flying days for ``flights`` at the median flights a day, rounded up."""

        return int(math.ceil(int(flights) / self.flights_per_day_median))


def flight_throughput(lines: pd.DataFrame) -> Throughput:
    """Throughput of a survey from its accepted lines: one row per line with ``flight`` (the
    recording it came from, one per flight), ``start_utc`` and ``length_m``. A flight's lines are
    every line it flew, production and tie alike; its day is the UTC date of its first line."""

    if not len(lines):
        raise ValueError("no lines to measure a throughput from")
    table = lines.assign(
        day=pd.to_datetime(lines.start_utc, utc=True, format="ISO8601").dt.date,
        km=lines.length_m.astype(float) / 1000.0,
    )
    flights = table.groupby("flight").agg(km=("km", "sum"), day=("day", "min"))
    days = flights.groupby("day").agg(flights=("km", "size"), km=("km", "sum"))
    return Throughput(
        flights=len(flights),
        flying_days=len(days),
        line_km=float(flights.km.sum()),
        km_per_flight_median=float(flights.km.median()),
        km_per_flight_range=(float(flights.km.min()), float(flights.km.max())),
        flights_per_day_median=float(days.flights.median()),
        flights_per_day_range=(int(days.flights.min()), int(days.flights.max())),
        km_per_day_median=float(days.km.median()),
        km_per_day_range=(float(days.km.min()), float(days.km.max())),
    )
