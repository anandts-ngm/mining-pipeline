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

A channel is a textured mesh (``scene_compose.textured_mesh``) carrying its trench
(``trench``), which the page draws opaque and only from inside, so the near wall never hides the
cut, lists under Drilling, labels at its start and opens in its details with the interval table.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.products import color_ramps

__all__ = [
    "DUG_TRENCH_GROUP",
    "DUG_TRENCH_NOTE",
    "FLOOR_COLOUR",
    "ONE_CHAINAGE_NOTE",
    "UNLOGGED_COLOUR",
    "channel_mesh",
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
    "structures are small planes at their measured attitudes. A trench is a few metres across, so "
    "it shows only when the view is zoomed in on it; its label marks its start. A drawing whose "
    "georeference is unverified may lie metres from where the trench was dug: its details give "
    "the position uncertainty its own check points show."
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
    """Add a quad of four ``corners`` painted ``swatch``, wound so that its front faces
    ``inward`` (both ways where ``both``)."""

    base = len(points)
    normal = np.cross(corners[1] - corners[0], corners[2] - corners[0])
    order = [(0, 1, 2), (0, 2, 3)]
    if float(np.dot(normal, inward)) < 0:
        order = [(0, 2, 1), (0, 3, 2)]
    if both:
        order += [(a, c, b) for a, b, c in order]
    points.extend(corners)
    swatches.extend([swatch] * 4)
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
    (x0, y0), (x1, y1) = trench.line.coords[0][:2], trench.line.coords[-1][:2]
    along = np.array([x1 - x0, y1 - y0]) / length
    left = np.array([-along[1], along[0]])
    lithology = trench.intervals[trench.intervals["kind"].eq("lithology")]
    stretches = trench.stretches
    # The channel is drawn over the chainage its log covers: a log that begins past 0 m (a trench
    # whose first panels were saved under another id) leaves the rest to that log.
    logged = np.r_[
        trench.intervals[["from_m", "to_m"]].to_numpy(float).ravel(),
        stretches[["from_m", "to_m"]].to_numpy(float).ravel(),
    ]
    first = float(np.clip(np.nanmin(logged), 0.0, length)) if np.isfinite(logged).any() else 0.0
    marks = [first, length, *lithology[["from_m", "to_m"]].to_numpy(float).ravel()]
    marks += [*stretches[["from_m", "to_m"]].to_numpy(float).ravel()]
    steps = np.arange(first, length, STATION_STEP_M)
    stations = np.unique(np.clip([m for m in [*marks, *steps] if np.isfinite(m)], first, length))
    points: list[np.ndarray] = []
    faces: list[tuple[int, int, int]] = []
    swatches: list[int] = []

    def quad(corners: np.ndarray, inward: np.ndarray, swatch: int, both: bool = False) -> None:
        _quad(points, faces, swatches, corners, inward, swatch, both)

    used: dict[str, Any] = {"depth": [], "width": [], "drawn_m": [first, length]}
    segments = []
    for a, b in zip(stations[:-1], stations[1:], strict=True):
        middle = 0.5 * (a + b)
        depth, width = (
            _dimension(stretches, middle, "depth_m"),
            _dimension(stretches, middle, "width_m"),
        )
        used["depth"].append("recorded" if np.isfinite(depth) else "default")
        used["width"].append("recorded" if np.isfinite(width) else "default")
        depth = depth if np.isfinite(depth) else depth_m
        width = width if np.isfinite(width) else width_m
        segments.append((a, b, middle, depth, width))
    tops = np.array(
        [
            [x0, y0] + along * chainage + left * side * width / 2
            for a, b, _, _, width in segments
            for side in (1.0, -1.0)
            for chainage in (a, b)
        ]
    ).reshape(-1, 2)
    ground = np.asarray(terrain(tops[:, 0], tops[:, 1]), float)
    if not np.isfinite(ground).all():
        raise ValueError(f"{trench.trench_id} runs off the view's terrain")
    ground = ground.reshape(len(segments), 2, 2)
    corners_3d = np.concatenate([tops.reshape(len(segments), 2, 2, 2), ground[..., None]], axis=-1)
    up = np.array([0.0, 0.0, 1.0])
    for index, (_, _, middle, depth, _) in enumerate(segments):
        feet = corners_3d[index] - np.array([0.0, 0.0, depth])
        for wall, side, name in ((0, 1.0, "left"), (1, -1.0, "right")):
            row = _covering(lithology, middle, name)
            swatch = classes[str(row["code"])] if row is not None else classes["unlogged"]
            top_a, top_b = corners_3d[index, wall]
            quad(
                np.array([top_a, top_b, feet[wall, 1], feet[wall, 0]]),
                np.r_[-side * left, 0.0],
                swatch,
            )
        quad(np.array([feet[0, 0], feet[0, 1], feet[1, 1], feet[1, 0]]), up, classes["floor"])
        ends = [(0, along)] if index == 0 else []
        ends += [(1, -along)] if index == len(segments) - 1 else []
        for end, inward in ends:
            corners = [
                corners_3d[index, 0, end],
                corners_3d[index, 1, end],
                feet[1, end],
                feet[0, end],
            ]
            quad(np.array(corners), np.r_[inward, 0.0], classes["floor"])
    planes = measured_planes(trench)
    for row in planes.to_dict("records"):
        _, _, _, depth, width = segments[
            int(np.clip(np.searchsorted(stations, row["chainage_m"]) - 1, 0, len(segments) - 1))
        ]
        centre_xy = np.array([x0, y0]) + along * row["chainage_m"]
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
        layer = _layer(trench.trench_id, points, faces, swatch, table)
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


def _layer(name: str, points, faces, swatch, table: list[dict[str, Any]]) -> dict:
    """A trench's mesh as a textured mesh painted by its class ``table``, each class one
    swatch of a one-pixel strip, drawn by nearest pixel so no class blends into another."""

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
        name,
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
