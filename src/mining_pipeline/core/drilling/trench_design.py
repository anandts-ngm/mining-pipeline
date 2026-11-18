"""Straight surface trenches across the near-surface footprint of target volumes.

A drill hole is designed for a target volume's ground deeper than the minimum target depth;
the shallower ground is tested by trenching (``planning.admit_regions``). A trench is a straight
line on the plan, dug from the surface to its reach. It reads the cells of the calculation's grid
that it reaches: the uppermost ground cell of every column it crosses, which stands for the
ground from the surface down, and on a grid finer than the reach the cells whose top lies within
it. A region's footprint is its cells within that reach, projected onto the terrain.

The search is exhaustive over a regular set of lines: every azimuth of a half-turn sweep with the
directions the region's own shape names added (its principal axes, across them, and across
strike where it is tabular, the only directions searched then being those near across strike),
and for each azimuth parallel lines across the footprint. Each line runs across the footprint
and on past its edge into background on both ends. A line is kept only where all of it lies
inside the boundary and on terrain no steeper than the declared slope. Kept lines are ranked by
their expected target metres: over the realisations, the length of the trench through cells
whose combined belief reaches the cutoff, which is the persistence-weighted length of the trench
through the regions' grown footprints. Nothing here is drawn at random.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.contracts import is_file_safe_hole_id
from mining_pipeline.core.drilling.planning import (
    _weighted_quantiles,
    collar_slopes,
    region_geometry,
)

__all__ = [
    "REFUSALS",
    "TRENCH_BASES",
    "TRENCH_COLUMNS",
    "TrenchSearch",
    "design_trenches",
    "reach_cells",
]


@dataclass(frozen=True)
class TrenchSearch:
    """How trenches are searched; every default's basis is stated in :data:`TRENCH_BASES`.
    ``offset_step_m`` left out is half the grid's cell."""

    reach_m: float = 3.0
    background_margin_m: float = 10.0
    maximum_slope_deg: float = 20.0
    maximum_length_m: float = 300.0
    azimuth_step_deg: float = 10.0
    strike_tolerance_deg: float | None = 30.0
    offset_step_m: float | None = None
    step_m: float = 1.0
    options_per_region: int = 3
    trench_id_prefix: str = "TR"
    basis: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        positive = (
            self.reach_m,
            self.maximum_length_m,
            self.azimuth_step_deg,
            self.step_m,
            self.maximum_slope_deg,
        )
        if any(not math.isfinite(v) or v <= 0 for v in positive):
            raise ValueError("trench reach, length, azimuth step, step and slope must be positive")
        if not math.isfinite(self.background_margin_m) or self.background_margin_m < 0:
            raise ValueError("the trench background margin must be finite and nonnegative")
        if self.offset_step_m is not None and not (
            math.isfinite(self.offset_step_m) and self.offset_step_m > 0
        ):
            raise ValueError("the trench offset step must be positive")
        if self.maximum_slope_deg >= 90:
            raise ValueError("the trench slope limit must lie below 90 degrees")
        if self.strike_tolerance_deg is not None and not 0 <= self.strike_tolerance_deg <= 90:
            raise ValueError("the trench strike tolerance must lie between 0 and 90 degrees")
        if self.options_per_region < 1:
            raise ValueError("at least one trench option per region")
        if not is_file_safe_hole_id(self.trench_id_prefix):
            raise ValueError("trench_id_prefix must be file-safe")

    @classmethod
    def declared(cls, block: dict | None) -> TrenchSearch:
        """The settings a specification's ``designs.trenches`` block declares, the defaults where
        it declares none."""

        return cls(**(block or {}))

    def offset(self, cell: float) -> float:
        return float(self.offset_step_m) if self.offset_step_m is not None else cell / 2.0

    def record(self, cell: float) -> dict:
        values = asdict(self)
        values.pop("basis")
        values["offset_step_m"] = self.offset(cell)
        return values


#: Why each setting has its default; a specification states its own values' basis in ``basis``.
TRENCH_BASES = {
    "reach_m": (
        "Judgement (the owner, 18 November 2026: trenches are dug 1-3 m deep, to bedrock): the "
        "deepest ground a trench samples, the top of that range. A cell is in reach where it is "
        "the uppermost ground cell of its column, which stands for the ground from the surface "
        "down because the surface sources enter the model there and the model holds nothing "
        "above it (target_sources.surface_source), or where its top lies within this depth of "
        "the ground. Deeper than 1.52 m (5 ft) a trench a person enters needs a protective "
        "system (sloping, benching or shoring) unless it is cut entirely in stable rock (US "
        "OSHA 29 CFR 1926.652(a)(1)), which the field plan allows for. Trenching and its "
        "safety: Marjoribanks 2010, Geological Methods in Mineral Exploration and Mining, 2nd "
        "ed., Springer, chapter 4."
    ),
    "background_margin_m": (
        "Judgement: how far each end runs past the outer edge of the footprint's outermost cell "
        "into ground the model does not call target, so the trench exposes the contact and "
        "samples background on both sides; 10 m is several channel samples of 1-2 m past the "
        "edge. The edge is known only to a grid cell, which the footprint's growth by "
        "designs.search.region_dilation_cells already counts as possible target."
    ),
    "maximum_slope_deg": (
        "Judgement: the steepest terrain allowed anywhere along the trench, over the "
        "calculation's 25 m slope baseline (planning.collar_slopes). Operators' manuals rate a "
        "crawler excavator's climbing at about 35 degrees but limit travel to 30 degrees or "
        "less (Case CX300C) and recommend working below 15 (XCMG XE17U); a trench is dug along "
        "its own line, so the machine works along the slope it travels, and 20 degrees keeps it "
        "well inside the travel limit. Drill pads keep 15 (designs.search). Not measured on "
        "the licence's ground."
    ),
    "maximum_length_m": (
        "Judgement: the longest trench designed, 300 m, the longest scout hole the drill "
        "specifications allow (designs.search.maximum_length_m), a comparable commitment; a "
        "footprint whose crossing needs more is crossed in another direction or not at all. No "
        "excavation rate stands behind it."
    ),
    "azimuth_step_deg": (
        "Judgement: azimuths swept every 10 degrees over half a turn (a trench line has no "
        "direction), as the hole search sweeps its azimuths; the directions the region's own "
        "shape names are added exactly."
    ),
    "strike_tolerance_deg": (
        "Judgement, after the common practice of laying a trench across the strike of what it "
        "tests so that it exposes the full width and both contacts: where the region is "
        "tabular (planning.region_geometry, its plane from the realisations or declared in "
        "designs.geometry.plane) only azimuths within 30 degrees of across its strike are "
        "searched; along strike a trench would cross more target metres and show neither "
        "contact. A volume-shaped region, or a horizontal plane, has no strike, and every "
        "azimuth is searched; null searches every azimuth everywhere."
    ),
    "offset_step_m": (
        "Judgement: parallel lines every half grid cell across the footprint, so each of its "
        "columns is crossed by at least two lines of every azimuth."
    ),
    "step_m": (
        "Each line is read every metre, so the cells it crosses are counted to the metre; a "
        "grid cell is 25 m."
    ),
    "options_per_region": (
        "Judgement: the three best distinct trenches of each region are kept as options and a "
        "programme takes the best of each; two trenches are distinct where somewhere they lie "
        "at least a grid cell apart (their Hausdorff distance), since closer ones read the "
        "same cells."
    ),
    "trench_id_prefix": (
        "The programme trenches are named <prefix>-01, -02, ..., as designs.search."
        "hole_id_prefix names the holes."
    ),
}

#: The columns of ``Trench_Designs.csv``, so a run with no trench still writes them.
TRENCH_COLUMNS = (
    "design_id",
    "trench_id",
    "programme",
    "programme_rank",
    "region_id",
    "option_rank",
    "orientation",
    "azimuth_deg",
    "angle_to_strike_deg",
    "length_m",
    "ground_length_m",
    "start_easting",
    "start_northing",
    "start_rl_m",
    "end_easting",
    "end_northing",
    "end_rl_m",
    "expected_target_m",
    "target_m_p10",
    "target_m_p50",
    "target_m_p90",
    "crossing_fraction",
    "expected_target_m_per_m",
    "footprint_m",
    "persistence_max",
    "regions_crossed",
    "target_m_by_region",
    "slope_max_deg",
    "slope_mean_deg",
    "reach_m",
    "background_margin_m",
)

#: Why a candidate line is refused, as :meth:`_Scorer.score` names it.
REFUSALS = ("too_long", "outside_boundary", "off_terrain", "too_steep")


def reach_cells(model, depth: np.ndarray, reach_m: float) -> np.ndarray:
    """Flat mask of the cells a trench of ``reach_m`` reads: each column's uppermost ground cell,
    and every ground cell whose top lies within ``reach_m`` of the ground (``depth`` is each
    cell centre's depth below its column's ground)."""

    shape = model.grid.shape
    below = np.asarray(model.below_ground, bool).reshape(shape)
    open_above = np.ones(shape, bool)
    open_above[:, :, :-1] = ~below[:, :, 1:]
    top_depth = np.asarray(depth, float).reshape(shape) - model.grid.cell / 2.0
    return (below & (open_above | (top_depth <= reach_m))).ravel()


@dataclass
class _Footprint:
    """A region's near-surface ground: its columns in reach with the largest persistence of the
    cells read in each, and the columns its trenches count target in (grown sideways by the
    region dilation, within the columns a trench can read)."""

    region_id: str
    columns: np.ndarray
    grown: np.ndarray
    polygon: Any = None
    centroid: np.ndarray = field(default_factory=lambda: np.full(2, np.nan))
    weight: np.ndarray = field(default_factory=lambda: np.empty(0))
    persistence_max: float = 0.0
    expected_cells: float = 0.0
    cells_in_reach: int = 0


def _footprints(model, regions, reach, dilation: int) -> list[_Footprint]:
    from scipy import ndimage
    from shapely.geometry import box
    from shapely.ops import unary_union

    grid = model.grid
    nx, ny, _ = grid.shape
    e, n, _ = grid.centres()
    half = grid.cell / 2.0
    readable = reach.reshape(grid.shape).any(axis=2)
    persistence = np.asarray(model.persistence, float)
    found = []
    for region in regions:
        cells = np.asarray(region["cells"])
        near = cells[reach[cells]]
        if not len(near):
            found.append(_Footprint(str(region["region_id"]), np.empty(0, int), np.empty(0, int)))
            continue
        i, j, _ = np.unravel_index(near, grid.shape)
        flat = i * ny + j
        columns = np.unique(flat)
        weight = np.zeros(len(columns))
        np.maximum.at(weight, np.searchsorted(columns, flat), persistence[near])
        mask = np.zeros((nx, ny), bool)
        mask.flat[columns] = True
        if dilation > 0:
            mask = ndimage.binary_dilation(mask, np.ones((3, 3), bool), iterations=dilation)
        ci, cj = np.unravel_index(columns, (nx, ny))
        squares = [
            box(e[a] - half, n[b] - half, e[a] + half, n[b] + half)
            for a, b in zip(ci, cj, strict=True)
        ]
        mass = weight if weight.sum() > 0 else np.ones(len(columns))
        found.append(
            _Footprint(
                region_id=str(region["region_id"]),
                columns=columns,
                grown=np.flatnonzero((mask & readable).ravel()),
                polygon=unary_union(squares),
                centroid=np.array([e[ci] @ mass, n[cj] @ mass]) / mass.sum(),
                weight=weight,
                persistence_max=float(persistence[near].max()),
                expected_cells=float(persistence[near].sum()),
                cells_in_reach=int(len(near)),
            )
        )
    return found


def _column_targets(model, reach, columns: np.ndarray) -> np.ndarray:
    """(realisations, columns): whether any cell a trench reads in each column is target."""

    nz = model.grid.shape[2]
    out = np.zeros((model.count, len(columns)), bool)
    if not len(columns):
        return out
    cells = (columns[:, None] * nz + np.arange(nz)[None, :]).ravel()
    owner = np.repeat(np.arange(len(columns)), nz)
    keep = reach[cells]
    cells, owner = cells[keep], owner[keep]
    hits = np.asarray(model.target[:, cells], bool)
    for k in range(len(columns)):
        out[:, k] = hits[:, owner == k].any(axis=1)
    return out


def _axis_azimuth(vector) -> float:
    return float(math.degrees(math.atan2(vector[0], vector[1])) % 180.0)


def _strike(geometry) -> float | None:
    """The strike of a region's plane, or ``None`` for a volume or a horizontal plane, neither
    of which has a direction a trench could cross."""

    if geometry.normal is None:
        return None
    strike, dip, _ = geometry.attitude()
    return float(strike % 180.0) if dip > 1e-6 else None


def _angle_to_strike(azimuth: float, strike: float | None) -> float:
    if strike is None:
        return float("nan")
    gap = abs((azimuth - strike) % 180.0)
    return float(min(gap, 180.0 - gap))


def _azimuths(model, region, footprint: _Footprint, search: TrenchSearch):
    """The azimuths searched for a region, each with what names it, and the region's strike.

    The half-turn sweep, with the directions the region's own shape names added: across and
    along its footprint's long axis, across and along the long axis of its cells
    (``planning.region_geometry``) and, where it is tabular, across and along strike. Where the
    region has a strike only those within ``strike_tolerance_deg`` of across it are kept.
    """

    found: dict[float, str] = {
        round(float(a), 6): "swept" for a in np.arange(0.0, 180.0 - 1e-9, search.azimuth_step_deg)
    }
    named: dict[float, str] = {}

    def add(azimuth: float, words: str) -> None:
        named.setdefault(round(azimuth % 180.0, 6), words)

    geometry = region.get("geometry") or region_geometry(
        model, str(region["region_id"]), np.asarray(region["cells"])
    )
    strike = _strike(geometry)
    if strike is not None:
        add(strike + 90.0, "across strike")
        add(strike, "along strike")
    long_axis = np.asarray(geometry.axes[0], float)
    # A long axis that stands nearly upright names no direction on the plan.
    if np.hypot(long_axis[0], long_axis[1]) > 0.1:
        add(_axis_azimuth(long_axis) + 90.0, "across the region's long axis")
        add(_axis_azimuth(long_axis), "along the region's long axis")
    if len(footprint.columns) >= 2:
        e, n, _ = model.grid.centres()
        ci, cj = np.unravel_index(footprint.columns, model.grid.shape[:2])
        points = np.c_[e[ci], n[cj]] - footprint.centroid
        mass = footprint.weight if footprint.weight.sum() > 0 else np.ones(len(points))
        values, vectors = np.linalg.eigh((points * mass[:, None]).T @ points)
        if values[-1] > values[0] * (1 + 1e-9):
            major = vectors[:, -1]
            add(_axis_azimuth(major) + 90.0, "across the footprint's long axis")
            add(_axis_azimuth(major), "along the footprint's long axis")
    found.update(named)
    if strike is not None and search.strike_tolerance_deg is not None:
        found = {
            azimuth: words
            for azimuth, words in found.items()
            if _angle_to_strike(azimuth, strike) >= 90.0 - search.strike_tolerance_deg - 1e-9
        }
    return found, strike


def _lines(footprint: _Footprint, azimuths: dict[float, str], search: TrenchSearch, cell: float):
    """Every candidate line: (azimuth, orientation, start, end, metres across the footprint,
    distance from the footprint's centre)."""

    from shapely.geometry import LineString

    polygon = footprint.polygon
    assert polygon is not None
    reach = math.hypot(*np.subtract(polygon.bounds[2:], polygon.bounds[:2])) + 2 * cell
    step = search.offset(cell)
    parts = [polygon] if polygon.geom_type == "Polygon" else list(polygon.geoms)
    corners = np.asarray([point for part in parts for point in part.exterior.coords])[:, :2]
    for azimuth, words in sorted(azimuths.items()):
        a = math.radians(azimuth)
        along = np.array([math.sin(a), math.cos(a)])
        across = np.array([along[1], -along[0]])
        spread = (corners - footprint.centroid) @ across
        for k in range(math.floor(spread.min() / step), math.ceil(spread.max() / step) + 1):
            centre = footprint.centroid + k * step * across
            probe = LineString([centre - reach * along, centre + reach * along])
            crossed = probe.intersection(polygon)
            if crossed.is_empty or crossed.length <= 0:
                continue
            points = np.asarray(
                [p for piece in getattr(crossed, "geoms", [crossed]) for p in piece.coords]
            )[:, :2]
            t = (points - centre) @ along
            t0 = float(t.min()) - search.background_margin_m
            t1 = float(t.max()) + search.background_margin_m
            yield (
                azimuth, words, centre + t0 * along, centre + t1 * along, float(crossed.length),
                abs(k) * step,
            )  # fmt: skip


class _Scorer:
    """Reads a line against the realisations: the cells it crosses in every region's grown
    footprint, counted to the metre, and the terrain under it."""

    def __init__(self, model, footprints, reach, terrain, boundary, search: TrenchSearch):
        nx, ny, _ = model.grid.shape
        self.model, self.terrain, self.boundary, self.search = model, terrain, boundary, search
        self.universe = np.unique(np.concatenate([f.grown for f in footprints] + [np.empty(0)]))
        self.universe = self.universe.astype(int)
        self.position = np.full(nx * ny, -1)
        self.position[self.universe] = np.arange(len(self.universe))
        self.targets = _column_targets(model, reach, self.universe).astype(float)
        self.persistence = model.weights @ self.targets
        self.member = {f.region_id: np.isin(self.universe, f.grown) for f in footprints}

    def score(self, start, end) -> dict | str:
        """The line's row, or the reason it is refused (one of :data:`REFUSALS`)."""

        from shapely.geometry import LineString

        search, grid, weights = self.search, self.model.grid, self.model.weights
        length = float(np.hypot(*(end - start)))
        if length > search.maximum_length_m + 1e-9:
            return "too_long"
        line = LineString([start, end])
        if not self.boundary.covers(line):
            return "outside_boundary"
        count = max(1, int(math.ceil(length / search.step_m)))
        xy = start[None, :] + ((np.arange(count) + 0.5) / count)[:, None] * (end - start)[None, :]
        ends = np.vstack([start, xy, end])
        ground = np.asarray(self.terrain(ends[:, 0], ends[:, 1]), float)
        slopes = collar_slopes(self.terrain, ends[:, 0], ends[:, 1])
        if not (np.isfinite(ground).all() and np.isfinite(slopes).all()):
            return "off_terrain"
        if slopes.max() > search.maximum_slope_deg:
            return "too_steep"
        nx, ny, _ = grid.shape
        i = np.floor((xy[:, 0] - grid.origin[0]) / grid.cell).astype(int)
        j = np.floor((xy[:, 1] - grid.origin[1]) / grid.cell).astype(int)
        on = (i >= 0) & (i < nx) & (j >= 0) & (j < ny)
        index = np.where(on, self.position[np.where(on, i * ny + j, 0)], -1)
        crossed = index[index >= 0]
        counts = np.bincount(crossed, minlength=len(self.universe)) * (length / count)
        metres = self.targets @ counts
        by_region = {
            name: round(float(weights @ (self.targets[:, mask] @ counts[mask])), 3)
            for name, mask in self.member.items()
        }
        by_region = {name: value for name, value in by_region.items() if value > 0}
        q10, q50, q90 = _weighted_quantiles(metres, weights, (0.1, 0.5, 0.9))
        expected = float(weights @ metres)
        steps = np.diff(ends, axis=0)
        return {
            "length_m": length,
            "ground_length_m": float(
                np.hypot(np.hypot(steps[:, 0], steps[:, 1]), np.diff(ground)).sum()
            ),
            "start_easting": float(start[0]),
            "start_northing": float(start[1]),
            "start_rl_m": float(ground[0]),
            "end_easting": float(end[0]),
            "end_northing": float(end[1]),
            "end_rl_m": float(ground[-1]),
            "expected_target_m": expected,
            "target_m_p10": q10,
            "target_m_p50": q50,
            "target_m_p90": q90,
            "crossing_fraction": float(weights @ (metres > 0)),
            "expected_target_m_per_m": expected / length,
            "persistence_max": float(self.persistence[crossed].max()) if len(crossed) else 0.0,
            "regions_crossed": "; ".join(by_region),
            "target_m_by_region": json.dumps(by_region),
            "slope_max_deg": float(slopes.max()),
            "slope_mean_deg": float(slopes.mean()),
            "reach_m": search.reach_m,
            "background_margin_m": search.background_margin_m,
            "_line": line,
        }


def _record(footprint: _Footprint) -> dict:
    return {
        "region_id": footprint.region_id,
        "cells_in_reach": footprint.cells_in_reach,
        "footprint_columns": int(len(footprint.columns)),
        "persistence_max_in_reach": footprint.persistence_max,
        "expected_target_cells_in_reach": footprint.expected_cells,
        "strike_deg": None,
        "candidates": 0,
        **dict.fromkeys(REFUSALS, 0),
        "feasible": 0,
        "options": 0,
        "programme_trench": "",
        "status": "",
        "reason": "",
    }


def design_trenches(
    model,
    regions,
    depth: np.ndarray,
    *,
    terrain,
    boundary,
    search: TrenchSearch,
    dilation_cells: int,
) -> tuple[pd.DataFrame, list[dict]]:
    """Ranked trench options of every region in ``regions`` (``target_model.target_regions``'
    regions, each optionally with its ``geometry``) that reaches the ground, the best of each
    region numbered as the programme, and a record per region of what was searched.

    ``depth`` is each cell centre's depth below its column's ground; ``terrain`` samples the
    calculation's terrain; ``boundary`` is the ground a trench must stay inside (the licence
    within the analysis extent, as for holes). Target is counted in the columns of every
    region's footprint grown by ``dilation_cells`` (``designs.search.region_dilation_cells``),
    so a trench crossing two regions counts both, and each region's share is reported.
    """

    cell = float(model.grid.cell)
    reach = reach_cells(model, depth, search.reach_m)
    footprints = _footprints(model, regions, reach, int(dilation_cells))
    scorer = _Scorer(model, footprints, reach, terrain, boundary, search)
    rows, records = [], []
    for region, footprint in zip(regions, footprints, strict=True):
        record = _record(footprint)
        records.append(record)
        if not len(footprint.columns):
            record["status"] = "not reached"
            record["reason"] = (
                f"no cell of it lies within the trench's reach of the ground ({search.reach_m:g} m"
                ", or the uppermost ground cell of its column)"
            )
            continue
        azimuths, strike = _azimuths(model, region, footprint, search)
        record["strike_deg"] = strike
        found = []
        for azimuth, words, start, end, inside, offset in _lines(footprint, azimuths, search, cell):
            record["candidates"] += 1
            scored = scorer.score(start, end)
            if isinstance(scored, str):
                record[scored] += 1
                continue
            found.append(
                {
                    "region_id": footprint.region_id,
                    "orientation": words,
                    "azimuth_deg": round(azimuth, 3),
                    "angle_to_strike_deg": _angle_to_strike(azimuth, strike),
                    "footprint_m": inside,
                    "_offset": offset,
                    **scored,
                }
            )
        record["feasible"] = len(found)
        kept = _options(found, search, cell)
        for rank, row in enumerate(kept, start=1):
            row["option_rank"] = rank
            row["design_id"] = f"{footprint.region_id}-TR{rank:02d}"
        record["options"] = len(kept)
        if kept:
            record["status"] = "trenched"
        elif found:
            record["status"] = "no target crossed"
            record["reason"] = "no feasible trench crosses target in any realisation"
        else:
            record["status"] = "no feasible trench"
            record["reason"] = _infeasible_reason(record, search)
        rows += kept
    return _programme(rows, records, search, cell), records


def _options(found: list[dict], search: TrenchSearch, cell: float) -> list[dict]:
    """The best distinct lines that cross target, by expected target metres, then metres per
    metre dug, then the shorter, then the nearer the footprint's centre (a line along a cell's
    edge reads the same cells as one through their middle); two lines are one option where they
    lie within a grid cell of
    each other everywhere (their Hausdorff distance), since they read the same cells."""

    found = sorted(
        found,
        key=lambda r: (
            -r["expected_target_m"], -r["expected_target_m_per_m"], r["length_m"],
            r["_offset"], r["azimuth_deg"], r["start_easting"], r["start_northing"],
        ),
    )  # fmt: skip
    kept: list[dict] = []
    for row in found:
        if len(kept) >= search.options_per_region or row["expected_target_m"] <= 0:
            break
        if all(row["_line"].hausdorff_distance(k["_line"]) >= cell for k in kept):
            kept.append(row)
    return kept


def _infeasible_reason(record: dict, search: TrenchSearch) -> str:
    words = {
        "too_long": f"longer than {search.maximum_length_m:g} m",
        "outside_boundary": "leaving the licence or the analysis extent",
        "off_terrain": "reaching ground the terrain has no elevation for",
        "too_steep": f"crossing terrain steeper than {search.maximum_slope_deg:g} degrees",
    }
    parts = [f"{record[key]} {words[key]}" for key in REFUSALS if record[key]]
    return f"none of the {record['candidates']} candidate trenches is feasible: " + ", ".join(parts)


def _programme(rows: list[dict], records: list[dict], search: TrenchSearch, cell: float):
    """The options with the programme marked: the best option of each region, regions taken by
    their expected target cells in reach, a region whose best trench is one already chosen
    sharing it."""

    order = sorted(
        (r for r in records if r["options"]),
        key=lambda r: (-r["expected_target_cells_in_reach"], r["region_id"]),
    )
    best = {row["region_id"]: row for row in rows if row["option_rank"] == 1}
    chosen: list[dict] = []
    for record in order:
        row = best[record["region_id"]]
        same = next((c for c in chosen if row["_line"].hausdorff_distance(c["_line"]) < cell), None)
        if same is not None:
            record["programme_trench"] = same["trench_id"]
            continue
        row["programme"] = True
        row["programme_rank"] = len(chosen) + 1
        row["trench_id"] = f"{search.trench_id_prefix}-{len(chosen) + 1:02d}"
        record["programme_trench"] = row["trench_id"]
        chosen.append(row)
    for row in rows:
        row.setdefault("programme", False)
        row.setdefault("programme_rank", None)
        row.setdefault("trench_id", "")
    table = pd.DataFrame(
        [{key: row[key] for key in TRENCH_COLUMNS} for row in rows], columns=list(TRENCH_COLUMNS)
    )
    if not len(table):
        return table
    rank = pd.to_numeric(table.programme_rank, errors="coerce").fillna(np.inf)
    return (
        table.assign(_rank=rank)
        .sort_values(["_rank", "region_id", "option_rank"], kind="stable")
        .drop(columns="_rank")
        .reset_index(drop=True)
    )
