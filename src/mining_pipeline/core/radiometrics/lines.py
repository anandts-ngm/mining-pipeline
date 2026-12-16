"""Survey lines of a gamma-ray campaign: straight runs of records, the blocks they form and their roles.

A drone flies its lines, turns, transits and climbs in one recording, so lines are found in the
records rather than declared. A line is a straight run of positioned records at survey speed
and height (``RadiometricSettings`` ``line_*``). Its records keep their own acceptance; a line
is geometry, and records rejected for another reason stay on it.

Blocks are found by direction before distance. A survey block is flown as production lines and
ties at right angles to them, and two blocks of different directions can overlap on the ground
(on the 2026 Artsat survey, north-south lines with east-west ties beside north-east lines with
north-west ties). Joining lines by distance alone would merge such blocks, and the merged block's
dominant direction would then make one block's ties production lines. So line directions are
grouped first, each direction is paired with the one at right angles to it, and only then are
the lines of one pair joined by distance. Roles come from ``survey_lines.classify_line_roles``.
"""

from __future__ import annotations

import math

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely import STRtree
from shapely.geometry import LineString

from mining_pipeline.core import survey_lines
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings

LINE_COLUMNS = [
    "line_id",
    "block_id",
    "line_role",
    "recording",
    "export",
    "start_time_ms",
    "end_time_ms",
    "records",
    "accepted_records",
    "length_m",
    "azimuth_deg",
    "straightness",
    "cross_coordinate_m",
    "spacing_from_previous_m",
    "geometry",
]


def _turn(heading: float, reference: float) -> float:
    return abs((heading - reference + 180.0) % 360.0 - 180.0)


def _runs(group: pd.DataFrame, settings: RadiometricSettings) -> list[np.ndarray]:
    """Positions, in the recording's time order, of each straight run that qualifies as a line."""

    heading = group.heading_deg.to_numpy(dtype=float)
    times = group.centre_time_ms.to_numpy(dtype=float)
    x, y = group.x.to_numpy(dtype=float), group.y.to_numpy(dtype=float)
    candidate = (
        group.qc_position.to_numpy(dtype=bool)
        & group.qc_speed.to_numpy(dtype=bool)
        & (group.clearance_m.to_numpy(dtype=float) > settings.line_min_clearance_m)
        & np.isfinite(heading)
    )
    runs: list[list[int]] = []
    current: list[int] = []
    for position in range(len(group)):
        joins = (
            candidate[position]
            and bool(current)
            and _turn(heading[position], heading[current[0]]) <= settings.line_heading_break_deg
            and times[position] - times[current[-1]] <= settings.line_max_gap_s * 1000.0
        )
        if joins:
            current.append(position)
            continue
        if current:
            runs.append(current)
        current = [position] if candidate[position] else []
    if current:
        runs.append(current)
    lines = []
    for run in runs:
        index = np.asarray(run)
        duration = (times[index[-1]] - times[index[0]]) / 1000.0
        direct = math.hypot(x[index[-1]] - x[index[0]], y[index[-1]] - y[index[0]])
        path = float(np.sum(np.hypot(np.diff(x[index]), np.diff(y[index]))))
        if (
            duration >= settings.line_min_duration_s
            and direct >= settings.line_min_length_m
            and direct >= settings.line_min_straightness * path
        ):
            lines.append(index)
    return lines


def _direction_pairs(azimuths: np.ndarray, lengths: np.ndarray, settings) -> np.ndarray:
    """Each line's direction pair: its direction, joined to the one at right angles to it."""

    axes = survey_lines.cluster_axial_angles(azimuths, gap_deg=settings.line_direction_gap_deg)
    nearest = np.array(
        [
            int(np.argmin([abs((value - axis + 90.0) % 180.0 - 90.0) for axis in axes]))
            for value in azimuths
        ]
    )
    total = {axis: float(lengths[nearest == axis].sum()) for axis in range(len(axes))}
    pair: dict[int, int] = {}
    for axis in sorted(total, key=lambda item: -total[item]):
        if axis in pair:
            continue
        pair[axis] = axis
        for other in sorted(total, key=lambda item: -total[item]):
            separation = abs((axes[other] - axes[axis] + 90.0) % 180.0 - 90.0)
            if other not in pair and abs(separation - 90.0) <= settings.line_tie_tolerance_deg:
                pair[other] = axis
                break
    return np.array([pair[axis] for axis in nearest])


def _components(geometries, distance_m: float) -> np.ndarray:
    tree = STRtree(geometries)
    parent = list(range(len(geometries)))

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for left, geometry in enumerate(geometries):
        for right in tree.query(geometry, predicate="dwithin", distance=distance_m):
            a, b = root(left), root(int(right))
            if a != b:
                parent[b] = a
    return np.array([root(index) for index in range(len(geometries))])


def survey_lines_of(
    records: pd.DataFrame, settings: RadiometricSettings, epsg: int
) -> tuple[gpd.GeoDataFrame, pd.Series]:
    """The campaign's line frame, and each record's ``line_id`` (missing off the lines).

    ``records`` are quality-flagged records (``corrections.quality_flags``) with ``heading_deg``.
    """

    rows = []
    members = []
    for recording, group in records.groupby("recording", sort=False):
        group = group.sort_values("centre_time_ms", kind="stable")
        for run in _runs(group, settings):
            part = group.iloc[run]
            x, y = part.x.to_numpy(dtype=float), part.y.to_numpy(dtype=float)
            geometry = LineString(np.column_stack((x, y)))
            direct = math.hypot(x[-1] - x[0], y[-1] - y[0])
            rows.append(
                {
                    "recording": recording,
                    "export": part.export.iloc[0],
                    "start_time_ms": float(part.centre_time_ms.iloc[0]),
                    "end_time_ms": float(part.centre_time_ms.iloc[-1]),
                    "records": len(part),
                    "accepted_records": int(part.accepted.sum()),
                    "length_m": geometry.length,
                    "azimuth_deg": math.degrees(math.atan2(x[-1] - x[0], y[-1] - y[0])) % 360.0,
                    "straightness": direct / geometry.length,
                    "geometry": geometry,
                }
            )
            members.append(part.index)
    if not rows:
        empty = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            columns=LINE_COLUMNS, geometry="geometry", crs=f"EPSG:{epsg}"
        )
        return empty, pd.Series(pd.NA, index=records.index, dtype="string", name="line_id")
    lines = gpd.GeoDataFrame(rows, geometry="geometry", crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
    lines["members"] = members
    pairs = _direction_pairs(
        lines.azimuth_deg.to_numpy(dtype=float), lines.length_m.to_numpy(dtype=float), settings
    )
    block_of = np.empty(len(lines), dtype=object)
    for pair in np.unique(pairs):
        chosen = np.flatnonzero(pairs == pair)
        roots = _components(lines.geometry.iloc[chosen].to_numpy(), settings.block_join_distance_m)
        for position, root in zip(chosen, roots, strict=True):
            block_of[position] = f"{pair}:{root}"
    # Blocks are numbered by their south-west corners, west first, as magnetic blocks are.
    corners = lines.geometry.bounds.groupby(block_of).agg({"minx": "min", "miny": "min"})
    order = corners.sort_values(["minx", "miny"]).index
    number = {key: index for index, key in enumerate(order, start=1)}
    lines["block_id"] = [f"RAD-B{number[key]:02d}" for key in block_of]
    lines["cross_coordinate_m"] = np.nan
    for _block_id, part in lines.groupby("block_id", sort=False):
        axis = survey_lines.line_axis(part)
        # As for magnetic blocks: a block without an axis keeps no cross coordinate.
        if math.isnan(axis):
            continue
        axis = math.radians(axis)
        normal = np.array((-math.cos(axis), math.sin(axis)))
        centres = np.column_stack((part.geometry.centroid.x, part.geometry.centroid.y))
        lines.loc[part.index, "cross_coordinate_m"] = centres @ normal
    lines = survey_lines.classify_line_roles(lines, settings.line_tie_tolerance_deg)
    lines = lines.sort_values(
        ["block_id", "line_role", "cross_coordinate_m", "start_time_ms"], ignore_index=True
    )
    lines["line_id"] = [f"RAD-L{index:03d}" for index in range(1, len(lines) + 1)]
    line_id = pd.Series(pd.NA, index=records.index, dtype="string", name="line_id")
    for identifier, index in zip(lines.line_id, lines.members, strict=True):
        line_id.loc[index] = identifier
    return lines[LINE_COLUMNS], line_id
