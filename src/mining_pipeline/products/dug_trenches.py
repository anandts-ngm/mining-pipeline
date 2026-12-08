"""Dug trenches in a licence's 3-D view: each a channel cut into the ground at true scale.

``interpretation.scene`` reads the trench logs its specification declares (``trench_logs``,
``core.geology.trench_logs``) and draws every trench as a channel hung from the view's ground
along the trench's line: a floor at the dug depth and two walls up to the ground, both walls
and the floor the trench's width apart, true to scale and cell for cell along the chainage. Where
a log records no depth or width, the view's declared default stands in for it and the trench's
details and legend say so. Each wall is painted by the lithology logged on it (both walls where
the log does not name one): a code one of the view's geological maps holds takes that map's unit
colour, any other the colour standard's geology sequence continued past the maps' units, and a
stretch whose lithology is not coded is drawn in one dark earth colour, as is the floor, which
no log paints. Every measured vein and structure is a small square plane at its attitude, its side the
trench's depth or width, whichever is less, so it stays within the channel's cross-section,
centred on the trench's centre-line at half its depth, in the
geology package's colour for its structure type.

A trench logged at one chainage only is a square pit at its logged panel (:func:`marker_mesh`).
A historical trench is a channel along its centre-line, bends and all, as wide and deep as its
drawing's header states, else at the default, its walls in the colours of the zones its interval
tables log (:func:`historical_layers`).

A channel is a textured mesh (``scene_compose.textured_mesh``) carrying its trench
(``trench``), which the page draws opaque and only from inside, so the near wall never hides the
cut, lists under Drilling, labels at its start and opens in its details with the interval table.
Its ``footprint`` (:func:`footprint`) is the ground it opens: the page does not draw the ground
there, so the channel shows open from any side, and outlines it by a rim that keeps a few pixels'
width far off.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.products import color_ramps

__all__ = [
    "DUG_TRENCH_GROUP",
    "DUG_TRENCH_NOTE",
    "FLOOR_COLOUR",
    "NO_ZONE",
    "ONE_CHAINAGE_NOTE",
    "UNLOGGED_COLOUR",
    "channel_layer",
    "channel_mesh",
    "cut_channel",
    "footprint",
    "historical_layers",
    "lithology_colours",
    "marker_mesh",
    "trench_layers",
]

#: The heading the view's tree lists the dug trenches under, inside Drilling.
DUG_TRENCH_GROUP = "Dug trenches"
DUG_TRENCH_NOTE = (
    "Dug trenches are drawn as channels cut into the ground at true scale: a floor at the dug "
    "depth and two walls up to the ground, the trench's width apart, hung from the view's ground "
    "along the line the trench's log places it on. A log that records no depth or width is drawn "
    "at the view's default, and its details and legend say so. Each wall is painted by the "
    "lithology logged on it, in the geological map's unit colour where the map holds the code; "
    "the floor, and any stretch whose lithology is not coded, are dark earth. Veins and "
    "structures are small planes at their measured attitudes. The ground is not drawn over a "
    "trench, so close up its channel shows open from any side; far off, where a trench a few "
    "metres across is smaller than a pixel, its outline on the ground and a line along it keep a "
    "few pixels' width and its label marks its start. A drawing whose georeference is unverified "
    "may lie metres "
    "from where the trench was dug: its details give the position uncertainty its own check "
    "points show."
)
#: The note behind About where the view marks a trench logged at one chainage.
ONE_CHAINAGE_NOTE = (
    "A dug trench logged at one chainage only gives no line to draw it along: a square pit of "
    "its width and depth marks its one logged panel, named by its id, and its details say so."
)
#: The colours of what no log paints: the floor and a wall stretch whose lithology is not
#: coded. Both are darker than every colour of the geology sequence (at least 15 CIEDE2000 from
#: its darkest grey), so neither reads as a mapped unit.
FLOOR_COLOUR = "#1f1a17"
UNLOGGED_COLOUR = "#4a3c32"
#: Stations along a trench lie at every logged boundary and at most this far apart, so the walls
#: follow the ground the page draws between its nodes.
STATION_STEP_M = 1.0


def lithology_colours(trenches: Sequence[Any], mapped: dict[str, str]) -> dict[str, str]:
    """Each logged lithology code's colour, one per code over every trench of the view: the
    colour of the geological map unit of that code (case and surrounding spaces ignored), else
    the geology sequence continued past the maps' own units (``color_ramps.logged_unit_colours``)."""

    units = {str(unit).strip().casefold(): colour for unit, colour in mapped.items()}
    codes = sorted(
        {
            str(code).strip()
            for trench in trenches
            for code in trench.intervals.loc[trench.intervals["kind"].eq("lithology"), "code"]
            if str(code).strip()
        }
    )
    matched = {code: units[code.casefold()] for code in codes if code.casefold() in units}
    rest = color_ramps.logged_unit_colours([c for c in codes if c not in matched], mapped)
    return {**matched, **rest}


def _covering(rows: pd.DataFrame, chainage: float, side: str | None = None):
    """The row covering ``chainage`` on ``side`` (rows of both walls cover either), the shortest
    where several do, so a vein logged inside its host is drawn over it; None where none does."""

    if rows.empty:
        return None
    ends = rows[["from_m", "to_m"]].to_numpy(float)
    inside = (ends[:, 0] <= chainage) & (chainage <= ends[:, 1])
    if side is not None:
        inside &= rows["wall"].isin([side, "both"]).to_numpy()
    if not inside.any():
        return None
    candidates = np.flatnonzero(inside)
    lengths = ends[candidates, 1] - ends[candidates, 0]
    return rows.iloc[int(candidates[np.argmin(lengths)])]


def _dimension(stretches: pd.DataFrame, chainage: float, column: str) -> float:
    row = _covering(stretches[stretches[column].notna()], chainage)
    return math.nan if row is None else float(row[column])


def _quad(points, faces, swatches, corners, inward, swatch: int, both: bool = False) -> None:
    """Add a quad of four ``corners`` (or a triangle of three) painted ``swatch``, wound so that
    its front faces ``inward`` (both ways where ``both``)."""

    base = len(points)
    normal = np.cross(corners[1] - corners[0], corners[2] - corners[0])
    order = [(0, 1, 2), (0, 2, 3)][: len(corners) - 2]
    if float(np.dot(normal, inward)) < 0:
        order = [(a, c, b) for a, b, c in order]
    if both:
        order += [(a, c, b) for a, b, c in order]
    points.extend(corners)
    swatches.extend([swatch] * len(corners))
    faces.extend((base + a, base + b, base + c) for a, b, c in order)


def marker_mesh(trench, terrain, *, depth_m: float, width_m: float, classes: dict[str, int]):
    """The pit marking a trench logged at one chainage (``trench_logs.MarkedTrench``) as
    points, triangles and each vertex's class index, and how its depth and width were found.

    Its log gives no direction, so the pit is square: its width on each side, centred on the
    trench's point and as deep as the log records there, else ``depth_m`` and ``width_m``. Its
    four walls are painted by the lithology logged at that chainage on either wall, its floor
    dark earth; every face winds to face into the pit, which the page draws alone."""

    middle = 0.5 * (trench.chainage_m[0] + trench.chainage_m[1])
    depth = _dimension(trench.stretches, middle, "depth_m")
    width = _dimension(trench.stretches, middle, "width_m")
    used = {
        "depth": ["recorded" if np.isfinite(depth) else "default"],
        "width": ["recorded" if np.isfinite(width) else "default"],
        "drawn_m": list(trench.chainage_m),
    }
    depth = depth if np.isfinite(depth) else depth_m
    half = (width if np.isfinite(width) else width_m) / 2
    x, y = trench.point
    # The square's ground, as a channel's: a centre-line one side long and half a side across.
    used["footprint"] = _outlined(
        {
            "line": [[round(x - half, 3), round(y, 3)], [round(x + half, 3), round(y, 3)]],
            "half_width_m": round(half, 3),
        }
    )
    corners = np.array(
        [[x - half, y - half], [x + half, y - half], [x + half, y + half], [x - half, y + half]]
    )
    ground = np.asarray(terrain(corners[:, 0], corners[:, 1]), float)
    if not np.isfinite(ground).all():
        raise ValueError(f"{trench.trench_id} lies off the view's terrain")
    tops = np.c_[corners, ground]
    feet = tops - np.array([0.0, 0.0, depth])
    lithology = trench.intervals[trench.intervals["kind"].eq("lithology")]
    row = _covering(lithology, middle)
    wall = classes[str(row["code"])] if row is not None else classes["unlogged"]
    points: list[np.ndarray] = []
    faces: list[tuple[int, int, int]] = []
    swatches: list[int] = []
    for side in range(4):
        a, b = side, (side + 1) % 4
        inward = np.r_[np.array([x, y]) - 0.5 * (corners[a] + corners[b]), 0.0]
        _quad(points, faces, swatches, np.array([tops[a], tops[b], feet[b], feet[a]]), inward, wall)
    _quad(points, faces, swatches, feet, np.array([0.0, 0.0, 1.0]), classes["floor"])
    return np.array(points), np.array(faces, dtype=np.int64), np.array(swatches), used


def _frame(line):
    """``at(chainage)``: the point ``chainage`` metres along ``line``, the unit vector to its
    left and its direction there. At a vertex of a bent line the direction is that of the two
    legs averaged, so the walls of the legs meet."""

    vertices = np.asarray(line.coords, float)[:, :2]
    legs = np.diff(vertices, axis=0)
    lengths = np.hypot(legs[:, 0], legs[:, 1])
    keep = lengths > 0
    vertices = np.vstack([vertices[:1], vertices[1:][keep]])
    legs, lengths = legs[keep], lengths[keep]
    directions = legs / lengths[:, None]
    starts = np.r_[0.0, np.cumsum(lengths)]

    def at(chainage: float):
        c = float(np.clip(chainage, 0.0, starts[-1]))
        leg = int(np.clip(np.searchsorted(starts, c, side="right") - 1, 0, len(legs) - 1))
        along = directions[leg]
        if leg > 0 and np.isclose(c, starts[leg]):
            along = directions[leg - 1] + directions[leg]
            along = along / np.hypot(*along)
        point = vertices[leg] + directions[leg] * (c - starts[leg])
        return point, np.array([-along[1], along[0]]), along

    return at


def cut_channel(
    name, line, terrain, *, span, marks, dimensions, wall, floor, batter=0.0,
    vertical_m=None, level=False, bench_m=None,
):  # fmt: skip
    """The walls, floor and end walls of a channel along ``line`` over the chainage ``span``
    (first, last), as points, triangles and each vertex's class index, with its segments
    (from, to, middle, depth, width), its stations and its frame (:func:`_frame`).

    Stations lie at every chainage of ``marks``, every bend of the line and at most
    ``STATION_STEP_M`` apart, so the walls follow the ground the page draws between its nodes.
    ``dimensions(middle)`` gives a segment's depth and its width at the ground, ``wall(middle,
    side)`` the class of its ``left`` or ``right`` wall, and ``floor`` the class of the floor,
    the end walls and the risers. A wall's top is the ground at the wall, so the channel opens
    the ground its width wide wherever the ground lies.

    By default a wall's foot lies the depth below its own top and ``batter`` metres in toward the
    centre-line for each metre of depth (a sloped wall; the floor is then the width less twice
    that), so the floor tilts across with the ground, and the end walls are upright. A proposed
    trench (``proposed_trenches``) changes the section three ways:

    - ``level``: the floor is level across the channel, the depth below the ground on its
      centre-line;
    - ``vertical_m``: the walls rise upright from the floor for their lowest ``vertical_m`` (to
      the ground where it is nearer) and are battered only above that, so the floor is the width
      less twice ``batter`` times the depth beyond ``vertical_m``. The inset is the one the depth
      gives, so the floor keeps its width and the opening its width where the ground slopes
      across the channel, the battered stretch of the higher wall being that much steeper;
    - ``bench_m``: the span is dug in benches ``bench_m`` long from its first chainage, the last
      what remains, each floor level both ways at the depth below the mean of the highest and
      lowest ground on the bench's centre-line (so no floor point lies further from the depth
      below the ground than half the ground's fall along its bench), and an upright riser where
      two floors meet.

    Every face winds so that its front faces into the channel, which the page draws alone."""

    from shapely.geometry import Point

    first, last = span
    frame = _frame(line)
    bends = [line.project(Point(xy)) for xy in list(line.coords)[1:-1]]
    steps = np.arange(first, last, STATION_STEP_M)
    edges = [m for m in np.arange(first, last, bench_m)[1:] if m < last - 1e-6] if bench_m else []
    stations = np.unique(
        np.clip(
            [m for m in [first, last, *marks, *bends, *steps, *edges] if np.isfinite(m)],
            first,
            last,
        )
    )
    segments = []
    for a, b in zip(stations[:-1], stations[1:], strict=True):
        middle = 0.5 * (a + b)
        segments.append((a, b, middle, *dimensions(middle)))
    framed = {float(c): frame(c) for c in stations}
    tops = np.array(
        [
            framed[float(chainage)][0] + framed[float(chainage)][1] * side * width / 2
            for a, b, _, _, width in segments
            for side in (1.0, -1.0)
            for chainage in (a, b)
        ]
    ).reshape(-1, 2)
    ground = np.asarray(terrain(tops[:, 0], tops[:, 1]), float)
    if not np.isfinite(ground).all():
        raise ValueError(f"{name} runs off the view's terrain")
    ground = ground.reshape(len(segments), 2, 2)
    corners_3d = np.concatenate([tops.reshape(len(segments), 2, 2, 2), ground[..., None]], axis=-1)
    levels = None
    if level or bench_m:
        bounds = np.r_[first, edges, last] if bench_m else None
        levels = _floor_levels(name, terrain, stations, framed, bounds)
    points: list[np.ndarray] = []
    faces: list[tuple[int, int, int]] = []
    swatches: list[int] = []
    up = np.array([0.0, 0.0, 1.0])

    def quad(corners, inward, swatch: int) -> None:
        _quad(points, faces, swatches, np.array(corners), inward, swatch)

    before = None
    for index, (a, b, middle, depth, _) in enumerate(segments):
        # Every bend is a station, so a segment lies on one leg and its middle gives its side.
        left = frame(middle)[1]
        feet = corners_3d[index] - np.array([0.0, 0.0, depth])
        if levels is not None:
            feet[..., 2] = levels[index] - depth
        battered = depth if vertical_m is None else max(depth - vertical_m, 0.0)
        if batter:
            inset = batter * battered * np.r_[left, 0.0]
            feet[0] -= inset
            feet[1] += inset
        # The section's corners from the ground down, each by side and end: the wall's top, the
        # knee where an upright stretch meets the battered one above it, and the foot.
        rows = [corners_3d[index], feet]
        if vertical_m is not None and batter and battered > 0:
            knees = feet.copy()
            knees[..., 2] = np.minimum(feet[..., 2] + vertical_m, corners_3d[index][..., 2])
            rows.insert(1, knees)
        for s, side, name_ in ((0, 1.0, "left"), (1, -1.0, "right")):
            inward, swatch = np.r_[-side * left, 0.0], wall(middle, name_)
            for k, (upper, lower) in enumerate(itertools.pairwise(rows)):
                # A battered stretch above a knee faces up as well as in: it lies flat at the
                # ground where the ground at the wall is nearer the floor than the knee is high.
                facing = inward + up if k == 0 and len(rows) == 3 else inward
                quad([upper[s, 0], upper[s, 1], lower[s, 1], lower[s, 0]], facing, swatch)
        quad([feet[0, 0], feet[0, 1], feet[1, 1], feet[1, 0]], up, floor)
        rise = 0.0 if before is None else float(feet[0, 0, 2] - before[-1][0, 1, 2])
        if before is not None and levels is not None and abs(rise) > 1e-6:
            # This floor starts higher or lower than the last one ended (a bench's step): an
            # upright riser closes the section between the two, facing the lower floor, across
            # the floors and on each side in the wedge between the two walls under their top.
            (low, low_end), (high, high_end) = ((before, 1), (rows, 0))[:: 1 if rise > 0 else -1]
            facing = np.r_[-np.sign(rise) * framed[float(a)][2], 0.0]
            low_feet, high_feet = low[-1][:, low_end], high[-1][:, high_end]
            quad([low_feet[0], low_feet[1], high_feet[1], high_feet[0]], facing, floor)
            for s in (0, 1):
                wedge = np.array([rows[0][s, 0], high[1][s, high_end], low[1][s, low_end]])
                if np.linalg.norm(np.cross(wedge[1] - wedge[0], wedge[2] - wedge[0])) > 1e-9:
                    quad(wedge, facing, floor)
        before = rows
        ends = [(0, framed[float(a)][2])] if index == 0 else []
        ends += [(1, -framed[float(b)][2])] if index == len(segments) - 1 else []
        for end, inward in ends:
            for upper, lower in itertools.pairwise(rows):
                corners = [upper[0, end], upper[1, end], lower[1, end], lower[0, end]]
                quad(corners, np.r_[inward, 0.0], floor)
    return points, faces, swatches, segments, stations, frame


def _floor_levels(name, terrain, stations, framed, bounds):
    """The ground a level floor is hung from at each end of each segment between ``stations``
    (one row per segment): the ground on the centre-line at the station, or within a bench
    (``bounds``, the chainages its benches run between) the mean of the highest and lowest
    ground on its centre-line, the same at both ends."""

    centres = np.array([framed[float(c)][0] for c in stations])
    ground = np.asarray(terrain(centres[:, 0], centres[:, 1]), float)
    if not np.isfinite(ground).all():
        raise ValueError(f"{name} runs off the view's terrain")
    if bounds is None:
        return np.c_[ground[:-1], ground[1:]]
    heights = []
    for start, end in zip(bounds[:-1], bounds[1:], strict=True):
        on = ground[(stations >= start) & (stations <= end)]
        heights.append(0.5 * (on.max() + on.min()))
    middles = 0.5 * (stations[:-1] + stations[1:])
    bench = np.clip(np.searchsorted(bounds, middles, side="right") - 1, 0, len(heights) - 1)
    return np.repeat(np.asarray(heights)[bench][:, None], 2, axis=1)


def footprint(line, span, half_width_m: float) -> dict[str, Any]:
    """The ground a channel opens, which the page leaves out of the ground it draws and outlines:
    its centre-line over the chainage ``span`` (first, last) and half its widest width."""

    from shapely.ops import substring

    piece = substring(line, span[0], span[1])
    coords = [[round(float(x), 3), round(float(y), 3)] for x, y, *_ in piece.coords]
    return _outlined({"line": coords, "half_width_m": round(float(half_width_m), 3)})


def _outlined(footprint: dict[str, Any]) -> dict[str, Any]:
    """A footprint with the colour its outline is drawn in: the trench colour the sheets, the
    QGIS project and the view share (``color_ramps.TRENCH_COLOUR``)."""

    from mining_pipeline.products import color_ramps

    return {**footprint, "outline_rgb": list(color_ramps.hex_to_rgb(color_ramps.TRENCH_COLOUR))}


def channel_mesh(trench, terrain, *, depth_m: float, width_m: float, classes: dict[str, int]):
    """The channel of ``trench`` as points, triangles and each vertex's class index, and how
    each segment's depth and width were found.

    Each segment between stations (every logged boundary, at most ``STATION_STEP_M`` apart) has
    its own quads, so a class never blends into its neighbour's. A wall's top is the ground at the
    wall, its foot the dug depth below it, and the floor joins the two feet; every face winds so
    that its front faces into the trench, which the page draws alone. ``classes`` maps each
    lithology code, ``floor``, ``unlogged`` and each structure type to its class index."""

    from mining_pipeline.core.geology.trench_logs import measured_planes

    length = float(trench.length_m)
    lithology = trench.intervals[trench.intervals["kind"].eq("lithology")]
    stretches = trench.stretches
    # The channel is drawn over the chainage its log covers: a log that begins past 0 m (a trench
    # whose first panels were saved under another id) leaves the rest to that log.
    logged = np.r_[
        trench.intervals[["from_m", "to_m"]].to_numpy(float).ravel(),
        stretches[["from_m", "to_m"]].to_numpy(float).ravel(),
    ]
    first = float(np.clip(np.nanmin(logged), 0.0, length)) if np.isfinite(logged).any() else 0.0
    marks = [*lithology[["from_m", "to_m"]].to_numpy(float).ravel()]
    marks += [*stretches[["from_m", "to_m"]].to_numpy(float).ravel()]
    used: dict[str, Any] = {"depth": [], "width": [], "drawn_m": [first, length]}

    def dimensions(middle: float) -> tuple[float, float]:
        depth = _dimension(stretches, middle, "depth_m")
        width = _dimension(stretches, middle, "width_m")
        used["depth"].append("recorded" if np.isfinite(depth) else "default")
        used["width"].append("recorded" if np.isfinite(width) else "default")
        return (depth if np.isfinite(depth) else depth_m, width if np.isfinite(width) else width_m)

    def wall(middle: float, side: str) -> int:
        row = _covering(lithology, middle, side)
        return classes[str(row["code"])] if row is not None else classes["unlogged"]

    channel = cut_channel(
        trench.trench_id,
        trench.line,
        terrain,
        span=(first, length),
        marks=marks,
        dimensions=dimensions,
        wall=wall,
        floor=classes["floor"],
    )
    points, faces, swatches, segments, stations, frame = channel
    used["width_m"] = max(width for *_, width in segments)
    up = np.array([0.0, 0.0, 1.0])

    def quad(corners: np.ndarray, inward: np.ndarray, swatch: int, both: bool = False) -> None:
        _quad(points, faces, swatches, corners, inward, swatch, both)

    planes = measured_planes(trench)
    for row in planes.to_dict("records"):
        _, _, _, depth, width = segments[
            int(np.clip(np.searchsorted(stations, row["chainage_m"]) - 1, 0, len(segments) - 1))
        ]
        centre_xy, _, _ = frame(row["chainage_m"])
        centre = np.r_[centre_xy, float(terrain(centre_xy[:1], centre_xy[1:])[0]) - depth / 2]
        direction, dip = math.radians(row["dip_direction_deg"]), math.radians(row["dip_deg"])
        strike = np.array(
            [math.sin(direction - math.pi / 2), math.cos(direction - math.pi / 2), 0.0]
        )
        down = np.array(
            [
                math.sin(direction) * math.cos(dip),
                math.cos(direction) * math.cos(dip),
                -math.sin(dip),
            ]
        )
        half = min(depth, width) / 2
        corners = np.array(
            [
                centre + half * (s * strike + d * down)
                for s, d in ((-1, -1), (1, -1), (1, 1), (-1, 1))
            ]
        )
        quad(corners, up, classes[row["structure_type"] or "undifferentiated"], both=True)
    return np.array(points), np.array(faces, dtype=np.int64), np.array(swatches), used, len(planes)


def _class_table(trench, colours: dict[str, str], *, planes: bool = True) -> list[dict[str, Any]]:
    """The classes a trench's channel is painted in, in legend order: its lithology codes by
    chainage, the unlogged wall, the floor, then, with ``planes``, its planes' structure types."""

    from mining_pipeline.core.geology.trench_logs import measured_planes
    from mining_pipeline.products.geology_sheets import TYPE_COLOURS

    rows = trench.intervals
    lithology = rows[rows["kind"].eq("lithology")].sort_values("from_m", kind="stable")
    classes = []
    for code, name in dict.fromkeys(zip(lithology["code"], lithology["name"], strict=True)):
        if code not in {item["key"] for item in classes}:
            name = _plain(name) or ""
            label = f"{code} · {name}" if name and name != code else str(code)
            classes.append({"key": str(code), "label": label, "colour": colours[str(code)]})
    classes.append(
        {"key": "unlogged", "label": "Wall, lithology not coded", "colour": UNLOGGED_COLOUR}
    )
    classes.append({"key": "floor", "label": "Floor and ends, not logged", "colour": FLOOR_COLOUR})
    if not planes:
        return classes
    for kind in dict.fromkeys(
        measured_planes(trench)["structure_type"].replace("", "undifferentiated")
    ):
        classes.append({"key": kind, "label": kind.capitalize(), "colour": TYPE_COLOURS[kind]})
    return classes


def _plain(value):
    """A value as the page's JSON holds it: a missing number as null."""

    if isinstance(value, float | np.floating):
        return None if not math.isfinite(float(value)) else round(float(value), 3)
    if isinstance(value, np.integer):
        return int(value)
    return value


def _summary(values: pd.Series, used: list[str], default: float) -> dict[str, Any]:
    recorded = values.dropna().astype(float)
    return {
        "recorded_m": [round(float(recorded.min()), 2), round(float(recorded.max()), 2)]
        if len(recorded)
        else None,
        "default_m": default if "default" in used else None,
        "defaulted_share": round(used.count("default") / len(used), 3) if used else 1.0,
    }


def _record(trench, used, planes: int, *, depth_m: float, width_m: float, start_z: float):
    """What the page shows of a trench: its place, dimensions, georeference and every interval."""

    first, last = used["drawn_m"]
    (x0, y0), (x1, y1) = (trench.line.interpolate(c).coords[0][:2] for c in (first, last))
    return {
        "id": trench.trench_id,
        "source": trench.source,
        "layout": trench.layout,
        "files": list(trench.files),
        "start": [round(x0, 2), round(y0, 2), round(start_z, 2)],
        "end": [round(x1, 2), round(y1, 2)],
        "length_m": round(trench.length_m, 2),
        "drawn_m": [round(first, 2), round(last, 2)],
        "azimuth_deg": round(trench.azimuth_deg, 1),
        "depth": _summary(trench.stretches["depth_m"], used["depth"], depth_m),
        "width": _summary(trench.stretches["width_m"], used["width"], width_m),
        "georeference": {key: _plain(value) for key, value in trench.georeference.items()},
        "placement": trench.placement,
        "planes": planes,
        "intervals": _intervals(trench),
        "footprint": footprint(trench.line, (first, last), used["width_m"] / 2),
    }


def _marker_record(trench, used, *, depth_m: float, width_m: float, start_z: float):
    """What the page shows of a trench logged at one chainage: where its pit stands, at which
    chainage, how deep and wide it is drawn, its georeference and every interval. It has no
    line, so no length, direction or end."""

    x, y = trench.point
    first, last = used["drawn_m"]
    return {
        "id": trench.trench_id,
        "source": trench.source,
        "layout": trench.layout,
        "files": list(trench.files),
        "one_chainage": True,
        "start": [round(x, 2), round(y, 2), round(start_z, 2)],
        "end": [round(x, 2), round(y, 2)],
        "length_m": None,
        "drawn_m": [round(first, 2), round(last, 2)],
        "azimuth_deg": None,
        "depth": _summary(trench.stretches["depth_m"], used["depth"], depth_m),
        "width": _summary(trench.stretches["width_m"], used["width"], width_m),
        "georeference": {key: _plain(value) for key, value in trench.georeference.items()},
        "placement": None,
        "planes": 0,
        "intervals": _intervals(trench),
        "footprint": used["footprint"],
    }


def _intervals(trench) -> list[dict[str, Any]]:
    """Every logged interval of ``trench`` as the page lists it: by kind, then chainage."""

    from mining_pipeline.core.geology.trench_logs import KINDS

    intervals = []
    order = {kind: number for number, kind in enumerate(KINDS)}
    rows = trench.intervals.assign(order=trench.intervals["kind"].map(order))
    for row in rows.sort_values(["order", "from_m", "to_m"], kind="stable").to_dict("records"):
        attitude = (
            f"{row['dip_direction_deg']:03.0f}/{row['dip_deg']:02.0f}"
            if pd.notna(row["dip_deg"]) and pd.notna(row["dip_direction_deg"])
            else None
        )
        intervals.append(
            {
                "kind": row["kind"],
                "from_m": _plain(row["from_m"]),
                "to_m": _plain(row["to_m"]),
                "code": row["code"],
                "name": _plain(row["name"]) or None,
                "intensity": _plain(row["intensity"]) or None,
                "thickness": _plain(row["thickness"]) or _plain(row["thickness_m"]),
                "attitude": attitude,
                "attitude_check": row["attitude_check"] or None,
                "structure_type": _plain(row["structure_type"]) or None,
                "wall": row["wall"],
                "description": _plain(row["description"]) or None,
                "source": [row["source_file"], row["source_layer"], int(row["source_row"])],
            }
        )
    return intervals


def trench_layers(
    trenches: Sequence[Any],
    terrain,
    *,
    areas: Sequence[tuple[str, Any]],
    mapped_colours: dict[str, str],
    depth_m: float,
    width_m: float,
    marked: Sequence[Any] = (),
) -> tuple[list[dict], list[dict]]:
    """Every trench as its channel (a textured mesh in the drilling category, under the area
    holding its start, shown when the page opens) and every trench logged at one chainage
    (``trench_logs.MarkedTrench``, ``marked``) as the square pit marking it
    (:func:`marker_mesh`), and what the facts record of each; a trench off the view's terrain
    is recorded with the reason and not drawn."""

    from shapely.geometry import Point

    from mining_pipeline.products.licence_scene import layer_area

    colours = lithology_colours([*trenches, *marked], mapped_colours)
    layers, facts = [], []
    for trench, one_chainage in [
        *((item, False) for item in trenches),
        *((item, True) for item in marked),
    ]:
        table = _class_table(trench, colours, planes=not one_chainage)
        index = {item["key"]: number for number, item in enumerate(table)}
        try:
            if one_chainage:
                points, faces, swatch, used = marker_mesh(
                    trench, terrain, depth_m=depth_m, width_m=width_m, classes=index
                )
                planes = 0
            else:
                points, faces, swatch, used, planes = channel_mesh(
                    trench, terrain, depth_m=depth_m, width_m=width_m, classes=index
                )
        except ValueError as exc:
            facts.append(
                {
                    "id": trench.trench_id,
                    "source": trench.source,
                    "drawn": False,
                    "reason": str(exc),
                }
            )
            continue
        start = (
            trench.point
            if one_chainage
            else trench.line.interpolate(used["drawn_m"][0]).coords[0][:2]
        )
        area = layer_area(areas, start=Point(start))
        start_z = float(np.asarray(terrain(np.array([start[0]]), np.array([start[1]])), float)[0])
        dimensions = {"depth_m": depth_m, "width_m": width_m, "start_z": start_z}
        record = (
            _marker_record(trench, used, **dimensions)
            if one_chainage
            else _record(trench, used, planes, **dimensions)
        )
        layer = channel_layer(trench.trench_id, points, faces, swatch, table)
        layer.update({"category": "drilling", "trench": record, **({"area": area} if area else {})})
        layers.append(layer)
        fact = {
            "id": trench.trench_id,
            "source": trench.source,
            "layout": trench.layout,
            "area": area,
            "drawn": True,
            "length_m": record["length_m"],
            "depth": record["depth"],
            "width": record["width"],
            "georeference": trench.georeference["status"],
            "position_sd_m": trench.georeference["position_sd_m"],
            "intervals": trench.intervals["kind"].value_counts().to_dict(),
            "planes": planes,
        }
        if one_chainage:
            fact |= {"one_chainage": True, "chainage_m": record["drawn_m"]}
        facts.append(fact)
    return layers, facts


#: A historical trench's wall where its interval tables log no zone.
NO_ZONE = "Wall, no zone logged"


def historical_layers(
    trenches: Sequence[dict],
    tables: Sequence[Any],
    terrain,
    *,
    areas: Sequence[tuple[str, Any]],
    depth_m: float,
    width_m: float,
) -> tuple[list[dict], list[dict]]:
    """Historical trenches (``id``, ``geometry``, optional ``status``, ``source`` and ``sd_m``) as
    channels cut along their centre-lines (:func:`_channel`), each listed, labelled and picked as a
    dug trench (``trench`` with ``historical``), and what the facts record of each.

    A trench is as wide and deep as its drawing's header states (``trench_tables.
    trench_dimensions``), else the view's ``depth_m`` and ``width_m``; its walls take the colours
    of the zones its interval tables log along it (``trench_tables.trench_zones``), the rest of
    each wall and its floor the colours no log paints. A trench off the view's terrain is
    recorded with the reason and not drawn."""

    from matplotlib.colors import to_hex
    from shapely.geometry import Point

    from mining_pipeline.core.drilling.trench_tables import trench_dimensions, trench_zones
    from mining_pipeline.products.licence_scene import layer_area

    folders = tuple(Path(table) for table in tables)
    layers, facts = [], []
    for trench in trenches:
        line = trench["geometry"]
        if line is None or line.is_empty or not line.length > 0:
            continue
        name, length = str(trench["id"]), float(line.length)
        zones, zone_files = trench_zones(folders, name)
        stated = trench_dimensions(folders, name) or {}
        depth = stated.get("depth_m") or depth_m
        width = stated.get("width_m") or width_m
        table = [
            {"key": zone, "label": zone, "colour": to_hex(colour)}
            for zone, colour in dict.fromkeys((zone, colour) for *_, zone, colour in zones)
        ]
        table += [
            {"key": "unlogged", "label": NO_ZONE, "colour": UNLOGGED_COLOUR},
            {"key": "floor", "label": "Floor and ends, not logged", "colour": FLOOR_COLOUR},
        ]
        index = {item["key"]: number for number, item in enumerate(table)}
        logged = pd.DataFrame(zones, columns=["from_m", "to_m", "code", "colour"]).assign(
            wall="both"
        )

        def wall(middle: float, side: str, logged=logged, index=index) -> int:
            row = _covering(logged, middle, side)
            return index[str(row["code"])] if row is not None else index["unlogged"]

        try:
            points, faces, swatch, *_ = cut_channel(
                name,
                line,
                terrain,
                span=(0.0, length),
                marks=[edge for start, end, *_ in zones for edge in (start, end)],
                dimensions=lambda _middle, depth=depth, width=width: (depth, width),
                wall=wall,
                floor=index["floor"],
            )
        except ValueError as exc:
            facts.append({"id": name, "drawn": False, "reason": str(exc)})
            continue
        (x0, y0), (x1, y1) = line.coords[0][:2], line.coords[-1][:2]
        start_z = float(np.asarray(terrain(np.array([x0]), np.array([y0])), float)[0])
        area = layer_area(areas, start=Point(x0, y0))
        sd = trench.get("sd_m")
        status = f" ({trench['status']})" if trench.get("status") else ""
        record = {
            "id": name,
            "historical": True,
            "source": str(trench.get("source") or ""),
            "layout": "historical interval tables" if zones else "centre-line only",
            "files": [path.name for path in [*zone_files, stated.get("table")] if path],
            "start": [round(x0, 2), round(y0, 2), round(start_z, 2)],
            "end": [round(x1, 2), round(y1, 2)],
            "length_m": round(length, 2),
            "drawn_m": [0.0, round(length, 2)],
            "azimuth_deg": round(math.degrees(math.atan2(x1 - x0, y1 - y0)) % 360.0, 1),
            "depth": _stated(stated.get("depth_m"), depth_m),
            "width": _stated(stated.get("width_m"), width_m),
            "georeference": {
                "status": "unverified",
                "position_sd_m": _plain(float(sd)) if sd is not None else None,
                "basis": f"centre-line{status}, {trench.get('source') or 'source not named'}",
                "checks": [],
            },
            "placement": None,
            "planes": 0,
            "intervals": [
                {
                    "kind": "zone",
                    "from_m": _plain(start),
                    "to_m": _plain(end),
                    "code": zone,
                    "name": None,
                    "intensity": None,
                    "thickness": None,
                    "attitude": None,
                    "attitude_check": None,
                    "structure_type": None,
                    "wall": "both",
                    "description": None,
                    "source": [zone_files[0].name if zone_files else "", "zones", number],
                }
                for number, (start, end, zone, _) in enumerate(zones, start=1)
            ],
            "footprint": footprint(line, (0.0, length), width / 2),
        }
        layer = channel_layer(name, points, faces, np.asarray(swatch), table)
        layer.update({"category": "drilling", "trench": record, **({"area": area} if area else {})})
        layers.append(layer)
        facts.append(
            {
                "id": name,
                "drawn": True,
                "channel": True,
                "area": area,
                "length_m": record["length_m"],
                "depth_m": depth,
                "width_m": width,
                "dimensions_source": f"{stated['table'].name}: WIDTH_HEADER, DEPTH_HEADER"
                if stated
                else "the view's default dimensions",
                "zones": len(zones),
            }
        )
    return layers, facts


def _stated(value: float | None, default: float) -> dict[str, Any]:
    """A historical trench's dimension in the form of a dug trench's (:func:`_summary`)."""

    if value is not None:
        return {"recorded_m": [value, value], "default_m": None, "defaulted_share": 0.0}
    return {"recorded_m": None, "default_m": default, "defaulted_share": 1.0}


def channel_layer(
    name: str, points, faces, swatch, table: list[dict[str, Any]], group: str | None = None
) -> dict:
    """A trench's mesh as a textured mesh painted by its class ``table``, each class one
    swatch of a one-pixel strip, drawn by nearest pixel so no class blends into another; the
    page lists it under ``group``, its own name where none is given."""

    from mining_pipeline.products.scene_compose import textured_mesh

    strip = np.array(
        [
            [
                [*(round(255 * c) for c in color_ramps.hex_to_rgb(item["colour"])), 255]
                for item in table
            ]
        ],
        dtype=np.uint8,
    )
    uv = np.c_[(swatch + 0.5) / len(table), np.full(len(swatch), 0.5)]
    return textured_mesh(
        name,
        group or name,
        points,
        faces,
        uv,
        strip,
        legend={
            "palette": "geology units",
            "classes": [
                {"label": table[i]["label"], "colour": table[i]["colour"]}
                for i in sorted({int(s) for s in swatch})
            ],
        },
        visible=True,
        nearest=True,
    )
