"""What lies along a survey line: the ground a sheet of the line draws, read from finished runs.

A line is its located stations (``core.drilling.package_models.StationLine``): a point's
chainage is the station of the nearest point of the line, and its offset the signed distance to
it, positive to the left of increasing chainage. A sheet draws one stretch of the line, from one
chainage to another, and a corridor either side of that stretch (flat at its ends, so a sample
beyond the last station is not drawn at the end of the line). Along the stretch this module finds
where polygons lie under the line (the units of a map, the plan footprints of bodies), where
mapped traces cross it, the samples and drill traces inside the corridor with their chainage and
offset, a grid's value under each point, and the cells of 3-D models on the vertical plane
through the stations. Nothing here changes a value it reads; it only places it along the line.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.package_models import StationLine, sample_cells

__all__ = [
    "CHAINAGE_STEP_M",
    "SectionModel",
    "corridor",
    "crossed_intervals",
    "grid_profile",
    "hole_traces",
    "inside_corridor",
    "model_section",
    "stretch",
    "trace_crossings",
    "unit_intervals",
]

#: The step along the line at which the polygons under it are found: a unit or footprint
#: narrower than this along the line can be missed, and an interval's ends are good to it.
CHAINAGE_STEP_M = 1.0


@dataclass(frozen=True)
class SectionModel:
    """One 3-D cell model drawn along a line: its file, the cell field drawn, the DOI index it
    is judged by (``None`` where it holds none) and the level at or below which a cell is
    resolved, with ``label`` naming it and ``support`` its run's decision record."""

    label: str
    path: Path
    field: str
    doi_field: str | None
    doi_level: float
    support: Any = None


def _points(line: StationLine, start: float, end: float, step: float) -> tuple[np.ndarray, ...]:
    chainage = np.arange(start, end + step / 2, step)
    east, north = line.xy(chainage)
    return chainage, np.asarray(east, float), np.asarray(north, float)


def stretch(line: StationLine, start: float, end: float):
    """The line between chainages ``start`` and ``end`` as a LineString, through every station
    between them."""

    from shapely.geometry import LineString

    inner = line.s[(line.s > start) & (line.s < end)]
    chainage = np.r_[start, inner, end]
    east, north = line.xy(chainage)
    return LineString(np.c_[east, north])


def corridor(line: StationLine, start: float, end: float, half_width: float):
    """The ground within ``half_width`` of the stretch, flat across its ends."""

    return stretch(line, start, end).buffer(half_width, cap_style="flat", join_style="mitre")


def inside_corridor(line: StationLine, area, east, north) -> pd.DataFrame:
    """For each point: whether it lies in the corridor ``area`` (its edges included, so a sample
    at the end of the line is drawn there), its chainage and its offset."""

    import shapely

    east, north = np.asarray(east, float), np.asarray(north, float)
    chainage, offset = line.project(east, north) if len(east) else (np.zeros(0), np.zeros(0))
    return pd.DataFrame(
        {
            "inside": shapely.intersects_xy(area, east, north) if len(east) else np.zeros(0, bool),
            "chainage_m": chainage,
            "offset_m": offset,
        }
    )


def _runs(flags: np.ndarray, chainage: np.ndarray, step: float) -> list[tuple[float, float]]:
    """The chainage intervals over which ``flags`` holds, each sample standing for ``step``."""

    out, begin = [], None
    for index, flag in enumerate(flags):
        if flag and begin is None:
            begin = index
        if begin is not None and (not flag or index == len(flags) - 1):
            last = index if flag else index - 1
            out.append(
                (
                    max(float(chainage[0]), float(chainage[begin]) - step / 2),
                    min(float(chainage[-1]), float(chainage[last]) + step / 2),
                )
            )
            begin = None
    return out


def crossed_intervals(
    line: StationLine, geometry, start: float, end: float, step: float = CHAINAGE_STEP_M
) -> list[tuple[float, float]]:
    """The chainage intervals of the stretch that lie inside ``geometry`` (a polygon in plan)."""

    import shapely

    chainage, east, north = _points(line, start, end, step)
    return _runs(shapely.contains_xy(geometry, east, north), chainage, step)


def unit_intervals(
    line: StationLine, units, start: float, end: float, step: float = CHAINAGE_STEP_M
) -> pd.DataFrame:
    """The map units under the stretch, in order along it: ``from_m``, ``to_m`` and ``unit``.

    ``units`` is a map's polygons with their ``unit`` (``products.geology_map`` reads them).
    Where polygons overlap, the later in the map's order is taken; ground under no polygon is
    left out, so a gap between intervals is unmapped ground."""

    import shapely

    chainage, east, north = _points(line, start, end, step)
    found = np.full(len(chainage), None, dtype=object)
    near = units.sindex.query(stretch(line, start, end), predicate="intersects")
    for position in sorted(near):
        row = units.iloc[int(position)]
        found[shapely.contains_xy(row.geometry, east, north)] = str(row["unit"])
    rows = []
    for unit in dict.fromkeys(value for value in found if value is not None):
        for low, high in _runs(found == unit, chainage, step):
            rows.append({"from_m": low, "to_m": high, "unit": unit})
    frame = pd.DataFrame(rows, columns=["from_m", "to_m", "unit"])
    return frame.sort_values("from_m").reset_index(drop=True)


def trace_crossings(line: StationLine, traces, start: float, end: float) -> pd.DataFrame:
    """Where mapped traces (lines in plan, with their other columns kept) cross the stretch:
    one row per crossing point with its ``chainage_m``."""

    path = stretch(line, start, end)
    rows = []
    for position in traces.sindex.query(path, predicate="intersects"):
        record = traces.iloc[int(position)]
        crossing = path.intersection(record.geometry)
        parts = getattr(crossing, "geoms", [crossing])
        points = [part for part in parts if part.geom_type == "Point"]
        # A trace running along the line meets it in a segment; its middle stands for it.
        points += [part.interpolate(0.5, normalized=True) for part in parts if part.length > 0]
        for point in points:
            chainage, _offset = line.project(point.x, point.y)
            rows.append(
                {
                    **{key: record[key] for key in traces.columns if key != "geometry"},
                    "chainage_m": float(chainage[0]),
                }
            )
    columns = [*(key for key in traces.columns if key != "geometry"), "chainage_m"]
    frame = pd.DataFrame(rows, columns=columns)
    return frame.sort_values("chainage_m").reset_index(drop=True)


def hole_traces(line: StationLine, area, samples: pd.DataFrame) -> pd.DataFrame:
    """The drill traces that enter the corridor ``area``, every sample of each with its
    chainage, offset and whether it lies in the corridor.

    ``samples`` are points down each hole (``hole_id``, ``depth_m``, ``easting``, ``northing``,
    ``elevation_m``; ``core.drilling.model_check.hole_samples`` gives them). A hole is kept
    whole where any of its samples lies in the corridor. Each hole's chainage is laid along the
    line's tangent at its point nearest the line (``StationLine.path``), so a straight hole is
    drawn straight however the line bends under it."""

    if not len(samples):
        return samples.assign(chainage_m=[], offset_m=[], inside=[])
    samples = samples.reset_index(drop=True)
    placed = inside_corridor(line, area, samples.easting, samples.northing)
    for _hole, rows in samples.groupby(samples.hole_id.astype(str), sort=False):
        chainage, _offset = line.path(rows.easting, rows.northing)
        placed.loc[rows.index, "chainage_m"] = chainage
    frame = pd.concat([samples, placed], axis=1)
    entering = set(frame.loc[frame.inside, "hole_id"].astype(str))
    return frame[frame.hole_id.astype(str).isin(entering)].reset_index(drop=True)


def grid_profile(path: Path, east, north) -> np.ndarray:
    """The value of the grid cell under each point, NaN off the grid and where it holds no
    data. The grid must be in the points' CRS; the caller reads it in its own."""

    import rasterio

    east, north = np.asarray(east, float), np.asarray(north, float)
    with rasterio.open(path) as source:
        grid = source.read(1, masked=True).astype(float).filled(np.nan)
        rows, columns = rasterio.transform.rowcol(source.transform, east, north, op=np.floor)
    rows, columns = np.asarray(rows, int), np.asarray(columns, int)
    inside = (rows >= 0) & (rows < grid.shape[0]) & (columns >= 0) & (columns < grid.shape[1])
    values = np.full(east.shape, np.nan)
    values[inside] = grid[rows[inside], columns[inside]]
    return values


def model_section(
    models: Sequence[SectionModel], points: np.ndarray, *, cells: bool = False
) -> dict[str, Any]:
    """The cells of ``models`` at ``points`` (easting, northing, elevation), as inverted.

    Where several models hold a point the one with the smallest cell there gives it, so a
    walking survey's fine core wins over a coarser block. Returns ``value``; ``doi``, the DOI
    index of that cell over its own model's level (a cell is resolved at or below 1, NaN where
    its model holds no index); and ``model``, the position in ``models`` of the model that gave
    each point (-1 where none holds it). With ``cells``, also the number of that cell in its
    model (``cell``, -1 where none) and, by the model's position, its cells around the points
    (``around``, ``core.spatial.model_cells.CellsAround``), for a drawing that interpolates
    between the cells' centres in three dimensions."""

    points = np.asarray(points, float).reshape(-1, 3)
    value = np.full(len(points), np.nan)
    doi = np.full(len(points), np.nan)
    size = np.full(len(points), np.inf)
    which = np.full(len(points), -1)
    cell = np.full(len(points), -1)
    around = {}
    for index, model in enumerate(models):
        fields: dict[str, tuple[str, ...]] = {"value": (model.field,)}
        if model.doi_field is not None:
            fields["doi"] = (model.doi_field,)
        found = sample_cells(
            [model.path], {"points": points}, fields, required=("value",), cells=cells
        )["points"]
        better = (found["model"] >= 0) & (found["size"] < size)
        value[better] = found["value"][better]
        doi[better] = found["doi"][better] / model.doi_level if "doi" in found else np.nan
        size[better] = found["size"][better]
        which[better] = index
        if cells:
            cell[better] = found["cell"][better]
            if 0 in found["around"]:
                around[index] = found["around"][0]
    out: dict[str, Any] = {"value": value, "doi": doi, "model": which}
    if cells:
        out |= {"cell": cell, "around": around}
    return out
