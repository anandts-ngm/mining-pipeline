"""Whether a vehicle can drive to a proposed collar or trench (``designs.search.reachability``;
the owner's request of 7 December 2026: a rig cannot drill, nor an excavator dig, on top of a
hill it cannot climb).

The ground is a square grid of cells of the slope baseline's size (``planning.SLOPE_BASELINE_M``,
25 m) over the licence and ``entry_margin_m`` beyond it, on the terrain the collars stand on: the
extent's, or the declared site terrain laid over it (``collar_sites.read_site_terrain``). Each
cell's elevation is the terrain's at its centre and its gradient the terrain's across the slope
baseline (``planning.terrain_gradient``), both read bilinearly between the rasters' cell centres
(``terrain_sampling.read_bilinear``): read from the cell holding each point, a 25 m grid over a
raster of about that cell (GEDTM30's is 19 by 28 m at 46 degrees north) reads a steady slope as
flat steps and risers up to a fifth steeper, which block moves the ground allows. A vehicle moves
from a cell to any of its eight neighbours where the move's grade (the rise between the two cells'
elevations over the distance between them) is no steeper than ``travel_grade_deg``, up or down, and
the ground's slope across the move (either cell's gradient resolved across the direction of travel)
is no steeper than ``side_slope_deg``. A move is therefore judged in its own direction: a vehicle
can climb a slope straight up that it could not drive across. A cell is not entered where the
terrain has no elevation or gradient, inside a declared no-go area (``designs.search.access``), or
where at least ``wet_share`` of it is open water or wet ground in any of the declared Sentinel-2
water masks (``water.masks``: the satellite run's ``WaterMask`` product,
``core.remote_sensing.sentinel``, NDWI above 0.2 or classed water).

Vehicles come from the open plain: in the Mongolian steppe they drive across country, so the
ground that can be crossed from the grid's outer edge (from the terrain's edge where the terrain
ends inside the grid) is reached, and so is every cell a declared track (``access.tracks``)
crosses, whatever its slope or water. A collar is reachable where its cell is reached, a trench
where any point of its dug stretch is. The route length is the length over the ground of the
shortest route to it (Dijkstra over the cells' moves) from the reached ground outside the licence
or a declared track. It measures how far a site lies in from the licence's edge or a track, so it
compares the sites of a licence; it is not a haul distance from a road.

What the rule cannot see: the terrain's cell (about 25-30 m for GEDTM30) holds no track cut up a
slope, no ford and no gully narrower than a cell, so it can refuse a site a track already
reaches, which declaring the track mends; a water mask sees the water of the day it was imaged,
not of the season a rig moves; nothing reads soft ground, boulders or the bearing of a pad.
"""

from __future__ import annotations

import glob
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

__all__ = [
    "REACH_CLASSES",
    "REACH_FIELDS",
    "REACH_FILES",
    "REACHED",
    "Reach",
    "ReachRule",
    "build_reach",
    "reach_words",
    "read_reachability",
    "reachability_paths",
]

#: The fields a design or trench row carries where the rule applies.
REACH_FIELDS = ("reachable", "route_length_m")
#: The grids written to ``06_designs``: each cell's class and the route length to it.
REACH_FILES = ("Reachable_Ground.tif", "Route_Length.tif")
#: Each cell's class in ``Reachable_Ground.tif`` (255, no data, where the terrain has none).
REACH_CLASSES = {
    1: "open water or wet ground",
    2: "inside a declared no-go area",
    3: "no move to a neighbouring cell within the limits",
    4: "drivable, not reached from the open plain",
    5: "reached from the open plain",
}
_WATER, _NO_GO, _STEEP, _CUT_OFF = 1, 2, 3, 4
#: The class of a reached cell, the only class a reachable collar stands in.
REACHED = 5
#: The name the Sentinel-2 processing gives its water mask (``sentinel.PRODUCT_KEYS``).
WATER_MASK = "WaterMask"
_LIMITS = ("travel_grade_deg", "side_slope_deg", "entry_margin_m", "wet_share")
_KEYS = frozenset({*_LIMITS, "water"})
_WATER_KEYS = frozenset({"masks", "basis"})
LABEL = "designs.search.reachability"


def _number(block: dict[str, Any], key: str, *, low: float, high: float, closed: bool) -> float:
    value = block.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{LABEL}.{key} must be a finite number, not {value!r}")
    value = float(value)
    if not (low < value or (closed and value == low)) or value > high:
        bounds = f"{'[' if closed else '('}{low:g}, {high:g}]"
        raise ValueError(f"{LABEL}.{key} must lie in {bounds}, not {value:g}")
    return value


def _mask_files(water: dict[str, Any], resolve) -> list[Path]:
    masks = water.get("masks")
    if not isinstance(masks, list) or not masks or not all(isinstance(m, str) for m in masks):
        raise ValueError(f"{LABEL}.water.masks must list the water masks' paths or patterns")
    found: list[Path] = []
    for pattern in masks:
        matched = sorted(glob.glob(str(resolve(pattern))))
        if not matched:
            raise FileNotFoundError(f"{LABEL}.water.masks: nothing matches {pattern}")
        found += [Path(path) for path in matched]
    wrong = sorted(path.name for path in found if path.stem != WATER_MASK)
    if wrong:
        raise ValueError(
            f"{LABEL}.water.masks names {wrong}: only the Sentinel-2 processing's {WATER_MASK} "
            "product is read, so every mask says water the same way"
        )
    return list(dict.fromkeys(found))


@dataclass(frozen=True)
class ReachRule:
    """The settings of the rule (``designs.search.reachability``), with the water masks it
    reads."""

    travel_grade_deg: float
    side_slope_deg: float
    entry_margin_m: float
    wet_share: float
    masks: tuple[Path, ...] = ()
    water_basis: str = ""

    def record(self) -> dict[str, Any]:
        return {
            **{key: getattr(self, key) for key in _LIMITS},
            "basis": _bases(self),
            "water_masks": [str(path) for path in self.masks],
            "water_basis": self.water_basis or None,
        }

    def words(self) -> str:
        """The rule in plain words, as the run's rules and a package's Methods give it."""

        water = (
            f", never through ground at least {self.wet_share:.0%} open water or wet in the "
            "declared Sentinel-2 water masks"
            if self.masks
            else ""
        )
        return (
            "reachable by a vehicle from the open plain beyond the licence or a declared track, "
            f"over ground no steeper than {self.travel_grade_deg:g} degrees along its way and "
            f"{self.side_slope_deg:g} degrees across it{water}"
        )


def _bases(rule: ReachRule) -> dict[str, str]:
    """Each limit's basis, so a package states it with the value: the processing standard's
    where the rule keeps the standard's value, and a pointer to the specification's
    ``standard_exceptions`` where the specification changed it."""

    from mining_pipeline.core.processing_standard import operation_standard, processing_standard

    standard = operation_standard("drilling.calculate")["designs?"]["search"]["reachability"]
    reasons = processing_standard()["operations"]["drilling.calculate"]["basis"]
    return {
        key: reasons[f"designs?.search.reachability.{key}"]
        if getattr(rule, key) == standard[key]
        else f"{key} is the specification's own; its standard_exceptions give the reason."
        for key in _LIMITS
    }


def reach_words(record: dict[str, Any]) -> str:
    """The rule as a package's Methods states it, with each limit's basis, from the run's
    record of it (:meth:`Reach.record`, as ``Designs_Summary.json`` keeps it)."""

    rule = ReachRule(
        **{key: float(record[key]) for key in _LIMITS},
        masks=tuple(Path(path) for path in record.get("water_masks") or ()),
        water_basis=record.get("water_basis") or "",
    )
    margin = float(record.get("entry_margin_reached_m", rule.entry_margin_m))
    text = (
        f"{rule.words()}. The ground is read in {float(record.get('cell_m', 25.0)):g} m cells of "
        "the terrain the sites stand on. A vehicle moves to a neighbouring cell only where the "
        "rise between the two cells and the slope across its way both lie within the limits, and "
        f"it comes in from the plain at the edge of the ground read, {margin:,.0f} m or more "
        "beyond the licence, or from a declared track. Each site's route length is the length "
        "over the ground of its shortest route from outside the licence or a declared track."
    )
    bases = record.get("basis") or {}
    text += "".join(f" {bases[key]}" for key in _LIMITS if bases.get(key))
    if rule.masks:
        text += f" Water masks: {rule.water_basis}"
    return text


def read_reachability(block, *, resolve) -> ReachRule | None:
    """The rule a specification's ``designs.search.reachability`` sets (laid over the processing
    standard's values), or None where it is turned off (null). Refuses, naming the problem, an
    unknown key, a limit that is not a number in its range, and water masks without a basis,
    that match no file or that are not the Sentinel-2 water mask."""

    if block is None:
        return None
    if not isinstance(block, dict):
        raise ValueError(f"{LABEL} must be an object or null, not {type(block).__name__}")
    unknown = sorted(str(key) for key in block if key not in _KEYS)
    if unknown:
        raise ValueError(f"{LABEL} has unknown keys {unknown}; it takes {sorted(_KEYS)}")
    masks: tuple[Path, ...] = ()
    basis = ""
    water = block.get("water")
    if water is not None:
        if not isinstance(water, dict):
            raise ValueError(f"{LABEL}.water must be an object")
        unknown = sorted(str(key) for key in water if key not in _WATER_KEYS)
        if unknown:
            raise ValueError(f"{LABEL}.water has unknown keys {unknown}")
        basis = water.get("basis")
        if not isinstance(basis, str) or not basis.strip():
            raise ValueError(f"{LABEL}.water needs a basis: which scenes, of when, and why")
        masks = tuple(_mask_files(water, resolve))
    return ReachRule(
        travel_grade_deg=_number(block, "travel_grade_deg", low=0.0, high=60.0, closed=False),
        side_slope_deg=_number(block, "side_slope_deg", low=0.0, high=60.0, closed=False),
        entry_margin_m=_number(block, "entry_margin_m", low=0.0, high=50_000.0, closed=True),
        wet_share=_number(block, "wet_share", low=0.0, high=1.0, closed=False),
        masks=masks,
        water_basis=basis,
    )


def reachability_paths(block, resolve) -> list[Path]:
    """The water masks the rule reads, each checked as the run will read it."""

    rule = read_reachability(block, resolve=resolve)
    return [] if rule is None else list(rule.masks)


@dataclass
class Reach:
    """The cells of the rule's grid (north row first), each cell's class
    (:data:`REACH_CLASSES`) and the route length to it (NaN where it is not reached), with what
    was read to make them (``summary``)."""

    rule: ReachRule
    west: float
    north: float
    cell: float
    classes: np.ndarray
    route: np.ndarray
    summary: dict[str, Any] = field(default_factory=dict)

    def _routes(self, eastings, northings) -> np.ndarray:
        x = np.asarray(eastings, float).ravel()
        y = np.asarray(northings, float).ravel()
        rows, cols = self.route.shape
        col = np.floor((x - self.west) / self.cell).astype(int)
        row = np.floor((self.north - y) / self.cell).astype(int)
        inside = (row >= 0) & (row < rows) & (col >= 0) & (col < cols)
        out = np.full(len(x), np.nan)
        out[inside] = self.route[row[inside], col[inside]]
        return out

    def screen(self, eastings, northings, keep: np.ndarray) -> tuple[np.ndarray, dict[str, int]]:
        """``keep`` with the sites no vehicle can reach removed, and how many."""

        keep = np.asarray(keep, bool).copy()
        refused = keep & ~np.isfinite(self._routes(eastings, northings))
        keep[refused] = False
        return keep, {"unreachable": int(refused.sum())}

    def fields(self, eastings, northings) -> list[dict[str, Any]]:
        """Each site's ``reachable`` and ``route_length_m`` (NaN where it is not reached)."""

        return [
            {"reachable": bool(np.isfinite(metres)), "route_length_m": round(float(metres), 1)}
            for metres in self._routes(eastings, northings)
        ]

    def _line_route(self, line) -> float:
        """The shortest route to any point of ``line``, sampled every half cell."""

        count = max(2, int(math.ceil(line.length / (self.cell / 2))) + 1)
        points = [line.interpolate(t, normalized=True) for t in np.linspace(0.0, 1.0, count)]
        routes = self._routes([p.x for p in points], [p.y for p in points])
        return float(np.nanmin(routes)) if np.isfinite(routes).any() else math.nan

    def line_refusal(self, line) -> str | None:
        """``unreachable`` where no point of a trench's dug stretch ``line`` is reached."""

        return None if math.isfinite(self._line_route(line)) else "unreachable"

    def line_fields(self, line) -> dict[str, Any]:
        metres = self._line_route(line)
        return {"reachable": math.isfinite(metres), "route_length_m": round(metres, 1)}

    def write(self, folder: Path, epsg: int) -> list[str]:
        """Write the cells' classes and route lengths into ``folder`` (``REACH_FILES``)."""

        from rasterio.transform import from_origin

        from mining_pipeline.core.spatial.raster_writers import write_index_raster

        profile = {
            "crs": f"EPSG:{int(epsg)}",
            "transform": from_origin(self.west, self.north, self.cell, self.cell),
        }
        key = "; ".join(f"{value} {words}" for value, words in REACH_CLASSES.items())
        write_index_raster(
            self.classes, profile, Path(folder) / REACH_FILES[0],
            description="vehicle reach class", metadata={"classes": f"{key}; 255 no terrain"},
        )  # fmt: skip
        write_index_raster(
            self.route.astype("float32"), profile, Path(folder) / REACH_FILES[1], unit="metre",
            description="route length over the ground from outside the licence or a track",
        )  # fmt: skip
        return list(REACH_FILES)

    def record(self) -> dict[str, Any]:
        return {**self.rule.record(), **self.summary, "files": list(REACH_FILES)}

    def words(self) -> str:
        return self.rule.words()


def _water(rule: ReachRule, shape, transform, epsg: int) -> tuple[np.ndarray, list[dict]]:
    """Whether each cell is wet in any declared mask (its share of water at least
    ``wet_share``), with each mask's count of wet cells."""

    import rasterio
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    wet = np.zeros(shape, bool)
    records = []
    for path in rule.masks:
        share = np.full(shape, np.nan, dtype="float32")
        with rasterio.open(path) as source:
            if source.crs is None:
                raise ValueError(f"{LABEL}.water: {path} declares no coordinate reference system")
            if source.count != 1:
                raise ValueError(f"{LABEL}.water: {path} holds {source.count} bands, not one")
            # The mask is 1 for water, 0 for dry ground and NaN where the scene could not tell;
            # the average of a cell's pixels that could tell is its share of water.
            reproject(
                rasterio.band(source, 1),
                share,
                src_nodata=source.nodata if source.nodata is not None else np.nan,
                dst_transform=transform,
                dst_crs=f"EPSG:{int(epsg)}",
                dst_nodata=np.nan,
                resampling=Resampling.average,
            )
        found = np.isfinite(share) & (share >= rule.wet_share)
        wet |= found
        records.append(
            {
                "path": str(path),
                "cells_read": int(np.isfinite(share).sum()),
                "cells_wet": int(found.sum()),
            }
        )
    return wet, records


def _pairs(dr: int, dc: int, rows: int, cols: int):
    """The slices of every cell and of its neighbour ``dr`` rows south and ``dc`` columns east."""

    a = (slice(0, rows - dr), slice(max(0, -dc), cols - max(0, dc)))
    b = (slice(dr, rows), slice(max(0, dc), cols - max(0, -dc)))
    return a, b


def build_reach(terrain, *, rule: ReachRule, licence, access=None, epsg: int) -> Reach:
    """The cells a vehicle reaches from the open plain under ``rule`` over ``licence`` and the
    rule's margin beyond it, on ``terrain`` (the surface the collars stand on), with the no-go
    areas and tracks of a declared ``access`` (``collar_sites.SiteAccess``)."""

    import shapely
    from rasterio.features import rasterize
    from rasterio.transform import from_origin
    from scipy import ndimage
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components, dijkstra

    from mining_pipeline.core.drilling.planning import SLOPE_BASELINE_M, terrain_gradient
    from mining_pipeline.core.terrain.terrain_sampling import read_bilinear

    terrain = read_bilinear(terrain)
    cell = SLOPE_BASELINE_M
    margin = rule.entry_margin_m
    minx, miny, maxx, maxy = licence.bounds
    west = math.floor((minx - margin) / cell) * cell
    south = math.floor((miny - margin) / cell) * cell
    north = math.ceil((maxy + margin) / cell) * cell
    cols = int(round((math.ceil((maxx + margin) / cell) * cell - west) / cell))
    rows = int(round((north - south) / cell))
    shape = (rows, cols)
    transform = from_origin(west, north, cell, cell)
    xs = west + (np.arange(cols) + 0.5) * cell
    ys = north - (np.arange(rows) + 0.5) * cell
    x, y = (a.ravel() for a in np.meshgrid(xs, ys))
    z = np.asarray(terrain(x, y), float).reshape(shape)
    gx, gy = (np.asarray(a, float).reshape(shape) for a in terrain_gradient(terrain, x, y))
    ground = np.isfinite(z) & np.isfinite(gx) & np.isfinite(gy)
    wet, masks = _water(rule, shape, transform, epsg)
    no_go = np.zeros(shape, bool)
    track = np.zeros(shape, bool)
    if access is not None and access.no_go:
        no_go = np.asarray([bool(name) for name in access.inside(x, y)], bool).reshape(shape)
    if access is not None and access.tracks is not None:
        lines = list(access.tracks.geometries)
        track = rasterize(lines, out_shape=shape, transform=transform, all_touched=True) > 0
    # A declared track is passable whatever the masks say of its cells: a 10 m water pixel beside
    # a ford is no reason to doubt a track the field team drew.
    open_ = ground & ~no_go & (~wet | track)
    # Cells the terrain cannot read that join the grid's edge lie outside it; the open cells
    # beside them are as much the plain's edge as the grid's own outer cells.
    edge = np.zeros(shape, bool)
    edge[0, :] = edge[-1, :] = edge[:, 0] = edge[:, -1] = True
    labels, _ = ndimage.label(~ground, structure=np.ones((3, 3), bool))
    outside = np.isin(labels, np.unique(labels[edge & ~ground])) & ~ground
    beside = ndimage.binary_dilation(outside, structure=np.ones((3, 3), bool))
    entry = open_ & (edge | beside | track)

    tan_grade = math.tan(math.radians(rule.travel_grade_deg))
    tan_side = math.tan(math.radians(rule.side_slope_deg))
    index = np.arange(rows * cols).reshape(shape)
    heads, tails, lengths = [], [], []
    for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
        a, b = _pairs(dr, dc, rows, cols)
        run = cell * math.hypot(dr, dc)
        rise = z[b] - z[a]
        # Moving dc columns east and dr rows south, the ground across the move is the gradient
        # along (dr, dc) / hypot: the unit vector at right angles to (east dc, north -dr).
        across = math.hypot(dr, dc)
        side = np.maximum(np.abs(gx[a] * dr + gy[a] * dc), np.abs(gx[b] * dr + gy[b] * dc)) / across
        ok = open_[a] & open_[b] & (np.abs(rise) <= run * tan_grade) & (side <= tan_side)
        heads.append(index[a][ok])
        tails.append(index[b][ok])
        lengths.append(np.hypot(run, rise[ok]))
    head, tail = np.concatenate(heads), np.concatenate(tails)
    graph = coo_matrix((np.concatenate(lengths), (head, tail)), shape=(rows * cols,) * 2).tocsr()
    _, parts = connected_components(graph, directed=False)
    reached = (np.isin(parts, parts[entry.ravel()]).reshape(shape)) & open_
    inside = shapely.contains_xy(licence, x, y).reshape(shape)
    # The route is measured from where the vehicle leaves the reached ground outside the licence
    # (or a track, or an entry inside it), not from the edge of the ground read, so it does not
    # grow with the entry margin.
    sources = np.flatnonzero((entry | (reached & ~inside)).ravel())
    route = np.full(rows * cols, np.inf)
    if len(sources):
        route = np.asarray(
            dijkstra(graph, directed=False, indices=sources, min_only=True), float
        ).ravel()
    degree = np.bincount(np.concatenate([head, tail]), minlength=rows * cols).reshape(shape)
    classes = np.full(shape, 255, dtype=np.uint8)
    classes[ground & wet & ~track] = _WATER
    classes[ground & no_go] = _NO_GO
    classes[open_ & ~reached & (degree == 0)] = _STEEP
    classes[open_ & ~reached & (degree > 0)] = _CUT_OFF
    classes[open_ & reached] = REACHED

    reached_margin = margin
    rim = outside & ndimage.binary_dilation(ground, structure=np.ones((3, 3), bool))
    if rim.any():
        points = shapely.points(x.reshape(shape)[rim], y.reshape(shape)[rim])
        nearest = float(shapely.distance(licence, points).min()) - cell / 2
        reached_margin = max(0.0, min(margin, nearest))
    summary = {
        "cell_m": cell,
        "grid": {"west": west, "north": north, "rows": rows, "columns": cols, "epsg": int(epsg)},
        "entry_margin_reached_m": round(reached_margin, 1),
        "entry_cells": int(entry.sum()),
        "track_cells": int((open_ & track).sum()),
        "cells_in_licence": {
            words: int((inside & (classes == value)).sum())
            for value, words in REACH_CLASSES.items()
        },
        "cells_in_licence_without_terrain": int((inside & ~ground).sum()),
        "share_of_licence_reached": round(
            float((inside & (classes == REACHED)).sum() / max(1, int(inside.sum()))), 4
        ),
        "water": masks,
    }
    return Reach(
        rule=rule,
        west=west,
        north=north,
        cell=cell,
        classes=classes,
        route=np.where(reached, route.reshape(shape), np.nan),
        summary=summary,
    )
