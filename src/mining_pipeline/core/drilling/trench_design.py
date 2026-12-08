"""Surface trenches as a field programme: where each is dug, across what, how, what it costs to
dig and sample, and what it would settle.

A drill hole is designed for ground deeper than the minimum target depth; the shallower ground
is tested by trenching. A trench is a straight line on the plan, dug from the surface to its
reach. It reads the cells of the calculation's grid that it reaches: the uppermost ground cell
of every column it crosses, which stands for the ground from the surface down, and on a grid
finer than the reach the cells whose top lies within it. What a trench reads is therefore a
plan layer, one value per column (:class:`TrenchLayer`), and the layer is all a trench design
needs of the realisations, so it is stored with the run and a finished run can be trenched
again from it.

Trenches are aimed at four kinds of ground (:class:`TrenchGround`): the target volumes that
reach the ground; the near misses and undecided volumes that do (each drilled too, at any
depth, the owner's decision of 7 December 2026); the glowing deposit-hypothesis
bodies that come within reach (``body_trenches``, the owner's request of 1 December 2026); and
the shallow ground that the declared surface evidence shares (IP sections, soil anomalies and
mapped veins by default), where at least two kinds of it argue for a target, whether or not any
realisation makes one there.

Each ground is crossed by lines over a half-turn of azimuths with the directions its own shape
names added; where its strike is known, from the declared plane, the measured and logged
attitudes near it, the mapped vein traces near it or its own tabular shape, in that order, only
lines near across strike are searched. Each line runs across the ground's footprint and on past
its edge into background at both ends. It is laid on the terrain metre by metre: dug as a trench
where the ground is no steeper than the trench limit, as a stepped trench up to the stepped
limit, as hand-dug pits at a spacing where it is steeper but no steeper than the pit limit, and
not dug where steeper still; an end in background that cannot be dug is cut short. A line is
refused only where it leaves the licence or the analysis extent, is too long, leaves the
terrain, or has nothing it can dig, where the specification declares an access
(``designs.search.access``, ``collar_sites``), where its dug stretch touches a no-go area or lies
farther than the declared distance from every track, and, where the vehicle reach applies
(``designs.search.reachability``, ``site_reach``), where no vehicle can drive to any point of its
dug stretch. A ground whose only lines that can be dug across it are ones the vehicle reach
refuses keeps them, flagged (``collar_sites.SITE_FLAG``, status ``proposed, no accessible
site``), so it is trenched where its evidence says, as its holes are (the owner's decision of 8
December 2026 for holes, extended to trenches); the dig plan's slope limits are held, since
ground too steep for pits leaves no line to dig. The terrain is the calculation's, or a finer
declared site terrain laid over it (``designs.search.site_terrain``).

Each line's dug metres and pits are counted against the realisations: the expected target
metres, their spread, the chance it crosses target, and the information its channel samples
would give about the competing interpretations (``information.expected_information_gain``, the
measure the holes are chosen on), which is what it would settle. A ground whose best trench
would settle nothing (an information gain below ``minimum_information_nats``) is considered and
not proposed, its lines kept in the tables with the reason (the owner's decision of 25 November
2026); a deposit body's trench is not held to it, since its samples read the body its deposit
models are about, and only its lines that read the body's own columns are kept. The volume to
dig, the channel samples and, where the specification declares prices, the cost follow from the
plan. Nothing here is drawn at random except the readings the information gain samples, from the
run's fixed information stream.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.values import as_float
from mining_pipeline.core.drilling.collar_sites import SITE_FLAG, UNREACHABLE, flagged
from mining_pipeline.core.drilling.information import information_words
from mining_pipeline.core.drilling.planning import _weighted_quantiles, collar_slopes
from mining_pipeline.core.drilling.trench_grounds import (
    DEPOSIT_BODY_GROUND,
    GROUND_KINDS,
    NEAR_MISS_GROUND,
    TARGET_GROUND,
    TrenchGround,
    TrenchLayer,
    axis_azimuth,
    grown_columns,
    reach_cells,
)
from mining_pipeline.core.drilling.trench_settings import TrenchSearch
from mining_pipeline.strict_json import finite_or_none

__all__ = [
    "CONSIDERED",
    "GROUND_COLUMNS",
    "REFUSALS",
    "TRENCH_COLUMNS",
    "along_strike_words",
    "design_trenches",
    "dig_plan",
    "ground_columns",
    "ground_strike",
    "reach_cells",
    "strike_length",
    "trench_columns",
]

#: How each metre of a line is dug, from the gentlest ground to the steepest.
TRENCH, STEPPED, PIT, NONE = 0, 1, 2, 3
#: The status of a ground, and of its lines, whose best trench would settle nothing in the
#: models: it is listed with the reason and not proposed.
CONSIDERED = "considered, not proposed"
#: What a trench's status adds where no vehicle reaches any point of it and it was kept anyway
#: (``collar_sites.SITE_FLAG``): ``proposed, no accessible site``.
UNSITED = ", no accessible site"

#: The columns of ``Trench_Designs.csv``, so a run with no trench still writes them.
TRENCH_COLUMNS = (
    "design_id",
    "trench_id",
    "programme",
    "programme_rank",
    "region_id",
    "ground_kind",
    "option_rank",
    "ground_trench",
    "along_strike_m",
    "orientation",
    "azimuth_deg",
    "strike_deg",
    "strike_source",
    "angle_to_strike_deg",
    "length_m",
    "ground_length_m",
    "line_length_m",
    "start_easting",
    "start_northing",
    "start_rl_m",
    "end_easting",
    "end_northing",
    "end_rl_m",
    "slope_handling",
    "trench_m",
    "stepped_m",
    "pits",
    "undug_m",
    "shortened_m",
    "pieces",
    "pit_chainages_m",
    "volume_m3",
    "trench_volume_m3",
    "pit_volume_m3",
    "samples",
    "trench_samples",
    "pit_samples",
    "cost_usd",
    "cost_basis",
    "status",
    "site_flag",
    "information_gain_nats",
    "information_gain_se_nats",
    "added_information_nats",
    "added_information_se_nats",
    "expected_target_m",
    "target_m_p10",
    "target_m_p50",
    "target_m_p90",
    "crossing_fraction",
    "expected_target_m_per_m",
    "belief_m",
    "footprint_m",
    "persistence_max",
    "regions_crossed",
    "target_m_by_region",
    "slope_max_deg",
    "slope_mean_deg",
    "reach_m",
    "background_margin_m",
    "purpose",
)

#: The columns of ``Trench_Grounds.csv``: every ground considered, trenched or not.
GROUND_COLUMNS = (
    "ground_id",
    "ground_kind",
    "ground_status",
    "holds",
    "cells_in_reach",
    "footprint_columns",
    "persistence_max_in_reach",
    "expected_target_cells_in_reach",
    "belief_max_in_reach",
    "families",
    "depth_top_m",
    "centroid_easting",
    "centroid_northing",
    "strike_deg",
    "strike_source",
    "strike_record",
    "strike_length_m",
    "candidates",
    "too_long",
    "outside_boundary",
    "off_terrain",
    "too_steep",
    "feasible",
    "options",
    "stations",
    "programme_trench",
    "programme_trenches",
    "status",
    "reason",
    "count_reason",
)

#: Why a candidate line is refused, as :meth:`_Scorer.score` names it.
REFUSALS = ("too_long", "outside_boundary", "off_terrain", "too_steep")
#: Why a declared access (``designs.search.access``) refuses a line, counted per ground only
#: where one is declared: its dug stretch touches a no-go area, or lies wholly farther than the
#: declared distance from every track.
ACCESS_REFUSALS = ("in_no_go", "beyond_track")
#: Why the vehicle reach (``designs.search.reachability``) refuses a line, counted per ground
#: only where it applies: no vehicle can drive to any point of its dug stretch.
REACH_REFUSALS = ("unreachable",)


# --------------------------------------------------------------------------- footprints and strike


@dataclass
class _Footprint:
    """A ground's columns on the plan: their union of squares, weighted centre, and the columns
    its trenches count it in (grown sideways by the region dilation)."""

    polygon: Any
    centroid: np.ndarray
    grown: np.ndarray


def _footprint(layer: TrenchLayer, ground: TrenchGround, dilation: int) -> _Footprint:
    from shapely.geometry import box
    from shapely.ops import unary_union

    xs, ys = layer.centres()
    half = layer.cell / 2.0
    positions = ground.columns
    squares = [box(xs[p] - half, ys[p] - half, xs[p] + half, ys[p] + half) for p in positions]
    mass = ground.weight if ground.weight.sum() > 0 else np.ones(len(positions))
    return _Footprint(
        polygon=unary_union(squares),
        centroid=np.array([xs[positions] @ mass, ys[positions] @ mass]) / mass.sum(),
        grown=grown_columns(layer, positions, dilation),
    )


def _angle_to_strike(azimuth: float, strike: float | None) -> float:
    if strike is None:
        return float("nan")
    gap = abs((azimuth - strike) % 180.0)
    return float(min(gap, 180.0 - gap))


def ground_strike(ground: TrenchGround, footprint: _Footprint, search: TrenchSearch, *,
                  measured=None, traces=None) -> tuple[float | None, str, dict[str, Any]]:  # fmt: skip
    """The strike a ground's trenches are laid across, where it came from and its record: the
    declared plane, else the measured and logged attitudes of ``search.attitude_types`` near
    the ground (their Fisher mean), else the mapped traces of those types near it (their
    length-weighted axial mean), else the ground's own tabular plane."""

    from mining_pipeline.core.geology.orientation_statistics import axial_mean

    if ground.plane_source == "declared plane":
        return ground.plane_strike, "declared plane", {}
    near = footprint.polygon.buffer(search.attitude_radius_m)
    if measured is not None and len(measured):
        from shapely import points

        chosen = measured[measured["type"].astype(str).isin(list(search.attitude_types))]
        if len(chosen):
            inside = near.contains(
                points(chosen["easting"].to_numpy(float), chosen["northing"].to_numpy(float))
            )
            chosen = chosen[np.asarray(inside, bool)]
        if len(chosen) >= 2:
            from mining_pipeline.core.drilling.measured_plane import measured_plane

            plane = measured_plane(chosen, types=search.attitude_types)
            if plane["dip_deg"] > 1e-6:
                strike = (plane["dip_azimuth_deg"] - 90.0) % 180.0
                plane.pop("measurements", None)
                # A trench log's planes are placed along its trench; a layer's own points are
                # recorded where they were read.
                logged = (
                    int((chosen["georeference"].astype(str) != "recorded").sum())
                    if "georeference" in chosen
                    else 0
                )
                return float(strike), "measured attitudes", {**plane, "logged_in_trenches": logged}
        elif len(chosen) == 1:
            row = chosen.iloc[0]
            if float(row["dip_deg"]) > 1e-6:
                strike = (float(row["dip_direction_deg"]) - 90.0) % 180.0
                return float(strike), "measured attitudes", {
                    "count": 1,
                    "dip_azimuth_deg": float(row["dip_direction_deg"]),
                    "dip_deg": float(row["dip_deg"]),
                    "types": [str(row["type"])],
                }  # fmt: skip
    if traces is not None and len(traces):
        chosen = traces[traces["type"].astype(str).isin(list(search.attitude_types))]
        azimuths, lengths = [], []
        for geometry in chosen.geometry:
            clipped = geometry.intersection(near)
            for line in getattr(clipped, "geoms", [clipped]):
                coords = np.asarray(getattr(line, "coords", []))
                if len(coords) < 2:
                    continue
                steps = np.diff(coords[:, :2], axis=0)
                length = np.hypot(steps[:, 0], steps[:, 1])
                keep = length > 0
                azimuths += list(np.degrees(np.arctan2(steps[keep, 0], steps[keep, 1])) % 180.0)
                lengths += list(length[keep])
        if azimuths:
            mean, resultant = axial_mean(azimuths, lengths)
            return float(mean), "mapped traces", {
                "segments": len(azimuths),
                "length_m": round(float(np.sum(lengths)), 1),
                "mean_resultant_length": round(float(resultant), 3),
                "types": list(search.attitude_types),
            }  # fmt: skip
    if ground.plane_strike is not None:
        return ground.plane_strike, ground.plane_source, {}
    return None, "", {}


def _azimuths(ground: TrenchGround, footprint: _Footprint, layer: TrenchLayer, strike,
              search: TrenchSearch) -> dict[float, str]:  # fmt: skip
    """The azimuths searched for a ground, each with what names it: the half-turn sweep, with
    the directions its shape names added (across and along its cells' and its footprint's long
    axes, across and along strike); where it has a strike only those within
    ``strike_tolerance_deg`` of across it are kept."""

    found: dict[float, str] = {
        round(float(a), 6): "swept" for a in np.arange(0.0, 180.0 - 1e-9, search.azimuth_step_deg)
    }
    named: dict[float, str] = {}

    def add(azimuth: float, words: str) -> None:
        named.setdefault(round(azimuth % 180.0, 6), words)

    if strike is not None:
        add(strike + 90.0, "across strike")
        add(strike, "along strike")
    for azimuth, words in ground.axes.items():
        add(azimuth, words)
    if len(ground.columns) >= 2:
        xs, ys = layer.centres()
        points = np.c_[xs[ground.columns], ys[ground.columns]] - footprint.centroid
        mass = ground.weight if ground.weight.sum() > 0 else np.ones(len(points))
        values, vectors = np.linalg.eigh((points * mass[:, None]).T @ points)
        if values[-1] > values[0] * (1 + 1e-9):
            major = vectors[:, -1]
            add(axis_azimuth(major) + 90.0, "across the footprint's long axis")
            add(axis_azimuth(major), "along the footprint's long axis")
    found.update(named)
    if strike is not None and search.strike_tolerance_deg is not None:
        found = {
            azimuth: words
            for azimuth, words in found.items()
            if _angle_to_strike(azimuth, strike) >= 90.0 - search.strike_tolerance_deg - 1e-9
        }
    return found


def _corners(footprint: _Footprint) -> np.ndarray:
    polygon = footprint.polygon
    parts = [polygon] if polygon.geom_type == "Polygon" else list(polygon.geoms)
    return np.asarray([point for part in parts for point in part.exterior.coords])[:, :2]


def _directions(azimuth: float) -> tuple[np.ndarray, np.ndarray]:
    """The unit vectors along a line of ``azimuth`` and square to it, 90 degrees clockwise."""

    a = math.radians(azimuth)
    along = np.array([math.sin(a), math.cos(a)])
    return along, np.array([along[1], -along[0]])


def _crossing(footprint: _Footprint, azimuth: float, offset: float, search: TrenchSearch,
              cell: float):  # fmt: skip
    """The line at ``azimuth`` lying ``offset`` metres square to it from the footprint's centre,
    run across the footprint and ``background_margin_m`` past it at both ends: (start, end,
    metres across the footprint), or None where it misses the footprint."""

    from shapely.geometry import LineString

    polygon = footprint.polygon
    reach = math.hypot(*np.subtract(polygon.bounds[2:], polygon.bounds[:2])) + 2 * cell
    along, across = _directions(azimuth)
    centre = footprint.centroid + offset * across
    crossed = LineString([centre - reach * along, centre + reach * along]).intersection(polygon)
    if crossed.is_empty or crossed.length <= 0:
        return None
    points = np.asarray(
        [p for piece in getattr(crossed, "geoms", [crossed]) for p in piece.coords]
    )[:, :2]
    t = (points - centre) @ along
    t0 = float(t.min()) - search.background_margin_m
    t1 = float(t.max()) + search.background_margin_m
    return centre + t0 * along, centre + t1 * along, float(crossed.length)


def _lines(footprint: _Footprint, azimuths: dict[float, str], search: TrenchSearch, cell: float):
    """Every candidate line: (azimuth, orientation, start, end, metres across the footprint,
    distance from the footprint's centre, and that distance signed: square to the line, 90
    degrees clockwise of its azimuth)."""

    step = search.offset(cell)
    corners = _corners(footprint)
    for azimuth, words in sorted(azimuths.items()):
        spread = (corners - footprint.centroid) @ _directions(azimuth)[1]
        for k in range(math.floor(spread.min() / step), math.ceil(spread.max() / step) + 1):
            found = _crossing(footprint, azimuth, k * step, search, cell)
            if found is not None:
                yield azimuth, words, *found, abs(k) * step, k * step


# --------------------------------------------------------------------------- digging a line


def dig_plan(slopes: np.ndarray, in_ground: np.ndarray, spacing: float, search: TrenchSearch):
    """How a line read in samples ``spacing`` metres long is dug: ``dug`` (the samples dug as
    trench), ``kind`` of each (:data:`TRENCH`, :data:`STEPPED`, :data:`PIT`, :data:`NONE` by its
    ``slopes``) and the samples a pit is dug at, or None where nothing can be dug.

    The stretch from the first to the last sample in the ground (``in_ground``) is dug as trench
    where the ground is no steeper than the stepped limit; the background beyond it at each end
    is dug outward from the ground's edge until the first sample too steep for that, where the
    line is cut short. Steeper ground shorter than the pit spacing between two dug stretches is
    dug through as a stepped trench, and a dug stretch shorter than the pit spacing is then not
    dug as trench. Within
    the ground's stretch, ground not dug as trench but no steeper than the pit limit is sampled
    by pits at the pit spacing."""

    slopes = np.asarray(slopes, float)
    kind = np.select(
        [slopes <= search.maximum_slope_deg, slopes <= search.stepped_slope_deg,
         slopes <= search.pit_slope_deg],
        [TRENCH, STEPPED, PIT],
        NONE,
    )  # fmt: skip
    inside = np.flatnonzero(in_ground)
    if not len(inside):
        return None
    first, last = int(inside[0]), int(inside[-1])
    diggable = kind <= STEPPED
    dug = np.zeros(len(kind), bool)
    dug[first : last + 1] = diggable[first : last + 1]
    k = first - 1
    while k >= 0 and diggable[k] and dug[k + 1]:
        dug[k] = True
        k -= 1
    k = last + 1
    while k < len(kind) and diggable[k] and dug[k - 1]:
        dug[k] = True
        k += 1
    shortest = max(1, int(math.ceil(search.pit_spacing_m / spacing - 1e-9)))
    runs = _runs(dug)
    for (_, stop), (start, _) in zip(runs, runs[1:], strict=False):
        if start - stop < shortest:
            dug[stop:start] = True
            kind[stop:start] = STEPPED
    for start, stop in _runs(dug):
        if stop - start < shortest:
            dug[start:stop] = False
    pits: list[int] = []
    gap = max(1, int(round(search.pit_spacing_m / spacing)))
    open_ground = np.zeros(len(kind), bool)
    open_ground[first : last + 1] = (~dug[first : last + 1]) & (kind[first : last + 1] <= PIT)
    for start, stop in _runs(open_ground):
        # Pits stand at the spacing, centred in their stretch so a short stretch is sampled in
        # its middle.
        length = stop - start
        count = max(1, int(length // gap) + (1 if length % gap else 0))
        offset = (length - (count - 1) * gap) / 2.0
        for n in range(count):
            at = int(min(stop - 1, max(start, round(start + offset + n * gap - 0.5))))
            pits.append(at)
    if not dug.any() and not pits:
        return None
    return {"dug": dug, "kind": kind, "pits": sorted(set(pits)), "first": first, "last": last}


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """The contiguous runs of true samples, as (start, stop) index pairs."""

    mask = np.asarray(mask, bool)
    if not mask.any():
        return []
    padded = np.concatenate([[False], mask, [False]])
    edges = np.flatnonzero(np.diff(padded.astype(int)))
    return list(zip(edges[::2].tolist(), edges[1::2].tolist(), strict=True))


class _Scorer:
    """Reads a line against the layer: the columns its dug samples and pits cross, the terrain
    under it, and what it would cost to dig and sample."""

    def __init__(self, layer: TrenchLayer, footprints, terrain, boundary, search: TrenchSearch,
                 channel, seed, samples: int, access=None, reach=None):  # fmt: skip
        self.layer, self.terrain, self.boundary, self.search = layer, terrain, boundary, search
        self.channel, self.seed, self.samples = channel, seed, int(samples)
        self.access, self.reach = access, reach
        self.lookup = layer.lookup()
        self.columns_target = layer.targets(np.arange(len(layer.columns))).astype(float)
        self.member = {name: np.isin(np.arange(len(layer.columns)), f.grown)
                       for name, f in footprints.items()}  # fmt: skip
        #: Each deposit body's own columns, ungrown: a line tests a body only where it reads one.
        self.own: dict[str, np.ndarray] = {}

    def _positions(self, xy: np.ndarray) -> np.ndarray:
        layer = self.layer
        nx, ny = layer.plan_shape
        i = np.floor((xy[:, 0] - layer.origin[0]) / layer.cell).astype(int)
        j = np.floor((xy[:, 1] - layer.origin[1]) / layer.cell).astype(int)
        on = (i >= 0) & (i < nx) & (j >= 0) & (j < ny)
        return np.where(on, self.lookup[np.where(on, i * ny + j, 0)], -1)

    def score(self, start, end, ground_id: str, *, relax_reach: bool = False) -> dict | str:
        """The line's row, or the reason it is refused (one of :data:`REFUSALS`, of
        :data:`ACCESS_REFUSALS` where an access is declared, or of :data:`REACH_REFUSALS` where
        the vehicle reach applies). ``relax_reach`` keeps a line no vehicle reaches, its row
        carrying ``collar_sites.SITE_FLAG``."""

        from shapely.geometry import LineString

        search, layer, weights = self.search, self.layer, self.layer.weights
        length = float(np.hypot(*(end - start)))
        if length > search.maximum_length_m + 1e-9:
            return "too_long"
        if not self.boundary.covers(LineString([start, end])):
            return "outside_boundary"
        count = max(1, int(math.ceil(length / search.step_m)))
        spacing = length / count
        along = (end - start) / length
        t = (np.arange(count) + 0.5) * spacing
        xy = start[None, :] + t[:, None] * along[None, :]
        edges = start[None, :] + (np.arange(count + 1) * spacing)[:, None] * along[None, :]
        ground = np.asarray(self.terrain(edges[:, 0], edges[:, 1]), float)
        slopes = collar_slopes(self.terrain, xy[:, 0], xy[:, 1])
        if not (np.isfinite(ground).all() and np.isfinite(slopes).all()):
            return "off_terrain"
        positions = self._positions(xy)
        mine = self.member[ground_id]
        in_ground = (positions >= 0) & mine[np.maximum(positions, 0)]
        plan = dig_plan(slopes, in_ground, spacing, search)
        if plan is None:
            return "too_steep"
        dug, kind, pits = plan["dug"], plan["kind"], plan["pits"]
        rise = np.diff(ground)
        ground_len = np.hypot(spacing, rise)
        # The metres a trench or pit exposes, by sample: a dug sample its length, a pit its
        # width; the columns read where they lie inside the layer.
        exposed = np.where(dug, spacing, 0.0)
        exposed[pits] += search.pit_width_m
        read = (exposed > 0) & (positions >= 0)
        counts = np.bincount(positions[read], weights=exposed[read], minlength=len(layer.columns))
        metres = self.columns_target @ counts
        by_region = {
            name: round(float(weights @ (self.columns_target[:, mask] @ counts[mask])), 3)
            for name, mask in self.member.items()
        }
        by_region = {name: value for name, value in by_region.items() if value > 0}
        q10, q50, q90 = _weighted_quantiles(metres, weights, (0.1, 0.5, 0.9))
        expected = float(weights @ metres)
        sampled = np.flatnonzero(dug | np.isin(np.arange(count), pits))
        lo, hi = int(sampled[0]), int(sampled[-1])
        dug_start = start + (lo * spacing) * along
        dug_end = start + ((hi + 1) * spacing) * along
        dug_line = LineString([dug_start, dug_end])
        access = {}
        if self.access is not None:
            refused = self.access.line_refusal(dug_line)
            if refused:
                return refused
            access = self.access.line_fields(dug_line)
        if self.reach is not None:
            refused = self.reach.line_refusal(dug_line)
            if refused and not relax_reach:
                return refused
            access.update(self.reach.line_fields(dug_line))
            if refused:
                access[SITE_FLAG] = UNREACHABLE
        dug_length = (hi + 1 - lo) * spacing
        stepped = dug & (kind == STEPPED)
        core = np.zeros(count, bool)
        core[plan["first"] : plan["last"] + 1] = True
        undug_core = core & ~dug & ~np.isin(np.arange(count), pits)
        trench_ground_m = float(ground_len[dug].sum())
        section = search.section_m2()
        trench_volume = trench_ground_m * section
        pit_volume = len(pits) * search.pit_m3()
        trench_samples = 0
        for a, b in _runs(dug):
            inside = float(in_ground[a:b].sum() * spacing)
            outside = float((b - a) * spacing) - inside
            trench_samples += int(math.ceil(inside / search.sample_in_ground_m - 1e-9))
            trench_samples += int(math.ceil(outside / search.sample_background_m - 1e-9))
        samples = trench_samples + len(pits)
        cost, cost_words = search.costs.cost(
            ground_m=trench_ground_m,
            volume_m3=trench_volume + pit_volume,
            samples=samples,
            pits=len(pits),
        )
        margin = (~core) & ~dug
        shortened = float(margin.sum() * spacing)
        pieces = [
            [round((a - lo) * spacing, 1), round((b - lo) * spacing, 1),
             "stepped trench" if stepped[a:b].any() else "trench"]
            for a, b in _runs(dug)
        ]  # fmt: skip
        pit_at = [round((p + 0.5 - lo) * spacing, 1) for p in pits]
        handling = _handling(
            dug=float(dug.sum() * spacing),
            stepped=float(stepped.sum() * spacing),
            pits=len(pits),
            undug=float(undug_core.sum() * spacing),
            shortened=shortened,
        )
        crossed = positions[read]
        return {
            "length_m": float(dug_length),
            "ground_length_m": float(ground_len[lo : hi + 1].sum()),
            "line_length_m": length,
            "start_easting": float(dug_start[0]),
            "start_northing": float(dug_start[1]),
            "start_rl_m": float(ground[lo]),
            "end_easting": float(dug_end[0]),
            "end_northing": float(dug_end[1]),
            "end_rl_m": float(ground[hi + 1]),
            "slope_handling": handling,
            "trench_m": float(dug.sum() * spacing),
            "stepped_m": float(stepped.sum() * spacing),
            "pits": len(pits),
            "undug_m": float(undug_core.sum() * spacing),
            "shortened_m": shortened,
            "pieces": json.dumps(pieces),
            "pit_chainages_m": json.dumps(pit_at),
            "volume_m3": float(trench_volume + pit_volume),
            "trench_volume_m3": float(trench_volume),
            "pit_volume_m3": float(pit_volume),
            "samples": int(samples),
            "trench_samples": int(trench_samples),
            "pit_samples": len(pits),
            "cost_usd": cost,
            "cost_basis": cost_words,
            "expected_target_m": expected,
            "target_m_p10": q10,
            "target_m_p50": q50,
            "target_m_p90": q90,
            "crossing_fraction": float(weights @ (metres > 0)),
            "expected_target_m_per_m": expected / max(dug_length, 1e-9),
            "belief_m": float(layer.belief @ counts),
            "persistence_max": float(layer.persistence[crossed].max()) if len(crossed) else 0.0,
            "regions_crossed": "; ".join(by_region),
            "target_m_by_region": json.dumps(by_region),
            "slope_max_deg": float(slopes[lo : hi + 1].max()),
            "slope_mean_deg": float(slopes[lo : hi + 1].mean()),
            "reach_m": search.reach_m,
            "background_margin_m": search.background_margin_m,
            **access,
            "_line": dug_line,
            "_bins": _bins(positions, dug, pits),
            "_dug_in_ground": float((exposed * in_ground).sum()),
            **(
                {"body_m": float(counts[self.own[ground_id]].sum())}
                if ground_id in self.own
                else {}
            ),
        }

    def information(self, bins: list[int]):
        """The expected information gain of a line's channel samples about the competing
        interpretations: one reading per column of each dug stretch and one per pit."""

        from mining_pipeline.core.drilling.information import (
            InformationGain,
            expected_information_gain,
        )

        layer = self.layer
        if not bins:
            return InformationGain(0.0)
        positions = np.asarray(bins, int)
        outcome = layer.units(positions) * 2 + layer.targets(positions)
        return expected_information_gain(
            outcome,
            layer.weights,
            layer.groups,
            classes=len(layer.class_names) + 1,
            channel=self.channel,
            samples=self.samples,
            seed=self.seed,
        )


def _bins(positions: np.ndarray, dug: np.ndarray, pits: list[int]) -> list[int]:
    """The columns a line's channel samples are read in: one per column of each dug stretch,
    in order along it, and one per pit."""

    bins: list[int] = []
    pit_set = set(pits)
    previous = None
    for k, position in enumerate(positions.tolist()):
        if position < 0:
            previous = None
            continue
        if k in pit_set:
            bins.append(position)
            previous = None
            continue
        if dug[k]:
            if position != previous:
                bins.append(position)
            previous = position
        else:
            previous = None
    return bins


def _handling(*, dug: float, stepped: float, pits: int, undug: float, shortened: float) -> str:
    """How a line is dug, in words."""

    parts = []
    if dug > 0:
        parts.append("stepped trench" if stepped > 0 else "trench")
    if stepped > 0:
        parts.append(f"{stepped:.0f} m stepped")
    if pits:
        parts.append(f"{pits} pit{'s' if pits != 1 else ''} where too steep for a trench")
    if undug > 0:
        parts.append(f"{undug:.0f} m too steep to dig")
    if shortened > 0:
        parts.append(f"shortened {shortened:.0f} m at its ends")
    if dug <= 0 and pits:
        parts[0] = f"pits only ({parts[0]})"
    return "; ".join(parts)


# --------------------------------------------------------------------------- the search


def _record(ground: TrenchGround, footprint: _Footprint | None, depth_top, *,
            access: bool = False, reach: bool = False) -> dict:  # fmt: skip
    columns = ground_columns([ground], access=access, reach=reach)
    record = dict.fromkeys(columns)
    record.update(
        {
            "ground_id": ground.ground_id,
            "ground_kind": ground.kind,
            "footprint_columns": int(len(ground.columns)),
            "candidates": 0,
            **dict.fromkeys(_refusals(access, reach), 0),
            "feasible": 0,
            **({"fallback": False, "fallback_lines": 0} if reach else {}),
            "options": 0,
            "programme_trench": "",
            "programme_trenches": "",
            "status": "",
            "reason": "",
            "count_reason": "",
            "depth_top_m": depth_top,
        }
    )
    record.update({k: v for k, v in ground.record.items() if k in columns})
    if footprint is not None and record.get("centroid_easting") is None:
        record["centroid_easting"] = float(footprint.centroid[0])
        record["centroid_northing"] = float(footprint.centroid[1])
    return record


def design_trenches(
    layer: TrenchLayer,
    grounds: list[TrenchGround],
    *,
    terrain,
    boundary,
    search: TrenchSearch,
    dilation_cells: int,
    channel=None,
    information_seed=0,
    information_samples: int = 1024,
    measured=None,
    traces=None,
    access=None,
    reach=None,
) -> tuple[pd.DataFrame, list[dict]]:
    """Ranked trench options of every ground that reaches the trench's reach, the best of each
    the ground's first trench, the trenches a ground with a strike adds along it while each adds
    enough to what its ground's trenches already tell (:func:`_along_strike`), all numbered as
    the programme in the order of what they would settle, and a record per ground of what was
    searched (``Trench_Grounds.csv``).

    ``terrain`` samples the ground the trenches are dug on (the calculation's terrain, or a finer
    declared site terrain laid over it); ``boundary`` is the ground a trench must stay inside (the
    licence within the analysis extent, as for holes); ``access`` (``collar_sites.SiteAccess``),
    where declared, refuses a line whose dug stretch touches a no-go area or lies farther than
    its distance from every track, and gives each trench its distance to a track; ``reach``
    (``site_reach.Reach``), where it applies, refuses a line no point of whose dug stretch a
    vehicle can drive to, and gives each trench the shortest route to it; a ground's footprint
    counts its columns grown by ``dilation_cells`` (``designs.search.region_dilation_cells``), and target
    is counted wherever a trench reads it, each ground's share reported. ``channel`` is the run's
    logging channel (every bin read as predicted where None), ``information_seed`` and
    ``information_samples`` the run's information stream; ``measured`` (attitudes) and
    ``traces`` (mapped lines) are the specification's ``geology.structures``, which give a
    ground the strike its trenches are laid across."""

    from mining_pipeline.core.drilling.information import LoggingChannel

    cell = float(layer.cell)
    footprints = {
        g.ground_id: _footprint(layer, g, int(dilation_cells)) for g in grounds if len(g.columns)
    }
    scorer = _Scorer(
        layer,
        footprints,
        terrain,
        boundary,
        search,
        LoggingChannel() if channel is None else channel,
        information_seed,
        information_samples,
        access,
        reach,
    )
    every = np.arange(len(layer.columns))
    scorer.own = {
        g.ground_id: np.isin(every, g.columns)
        for g in grounds
        if g.kind == DEPOSIT_BODY_GROUND and len(g.columns)
    }
    rows, records = [], []
    following: dict[str, list[dict]] = {}
    for ground in grounds:
        footprint = footprints.get(ground.ground_id)
        depth_top = float(layer.top_depth_m[ground.columns].min()) if len(ground.columns) else None
        record = _record(
            ground, footprint, depth_top, access=access is not None, reach=reach is not None
        )
        records.append(record)
        if footprint is None:
            record["status"] = "not reached"
            record["reason"] = (
                f"no cell of it lies within the trench's reach of the ground ({search.reach_m:g} m"
                ", or the uppermost ground cell of its column)"
            )
            continue
        strike, source, strike_record = ground_strike(
            ground, footprint, search, measured=measured, traces=traces
        )
        record["strike_deg"] = strike
        record["strike_source"] = source
        record["strike_record"] = (
            json.dumps(finite_or_none(strike_record), allow_nan=False) if strike_record else ""
        )
        azimuths = _azimuths(ground, footprint, layer, strike, search)
        found: list[dict[str, Any]] = []
        unreached = []
        for line in _lines(footprint, azimuths, search, cell):
            record["candidates"] += 1
            scored = scorer.score(line[2], line[3], ground.ground_id)
            if isinstance(scored, str):
                record[scored] += 1
                if scored in REACH_REFUSALS:
                    unreached.append(line)
                continue
            if scored["_dug_in_ground"] <= 0:
                record["too_steep"] += 1
                continue
            found.append(_line_row(ground, line, strike, source, scored))
        body = ground.kind == DEPOSIT_BODY_GROUND
        reads = _reads(found, body)
        record["feasible"] = len(reads)
        if not reads and unreached:
            # The owner's decision of 8 December 2026, extended from holes to trenches: a ground
            # whose every line that can be dug across it is one no vehicle reaches keeps its best
            # such line, flagged, rather than going without a trench.
            relaxed = []
            for line in unreached:
                scored = scorer.score(line[2], line[3], ground.ground_id, relax_reach=True)
                if not isinstance(scored, str) and scored["_dug_in_ground"] > 0:
                    relaxed.append(_line_row(ground, line, strike, source, scored))
            reads = _reads(relaxed, body)
            record["fallback"] = True
            record["fallback_lines"] = len(reads)
        kept = _options(reads, search, cell, scorer, body=body)
        for rank, row in enumerate(kept, start=1):
            row["option_rank"] = rank
            row["design_id"] = f"{ground.ground_id}-TR{rank:02d}"
        record["options"] = len(kept)
        if (
            kept
            and strike is not None
            and (body or kept[0]["information_gain_nats"] >= search.minimum_information_nats)
        ):
            following[ground.ground_id] = _along_strike(
                ground, footprint, kept[0], strike, source, search, cell, scorer, record
            )
        if kept:
            record["status"] = "trenched"
        elif found:
            record["status"] = "no feasible trench"
            record["reason"] = (
                "no feasible line reads the body's own columns"
                if body
                else "no feasible line exposes the ground"
            )
        else:
            record["status"] = "no feasible trench"
            record["reason"] = _infeasible_reason(record, search, access, reach)
        rows += kept
    return _programme(rows, records, grounds, search, cell, following), records


def _line_row(ground: TrenchGround, line, strike, source, scored: dict) -> dict[str, Any]:
    """A scored line's row: the ground it crosses, how it is laid across the ground's strike and
    what the scorer read along it (``line`` is one of :func:`_lines`)."""

    azimuth, words, _start, _end, inside, offset, signed = line
    return {
        "region_id": ground.ground_id,
        "ground_kind": ground.kind,
        "orientation": words,
        "azimuth_deg": round(azimuth, 3),
        "strike_deg": strike,
        "strike_source": source,
        "angle_to_strike_deg": _angle_to_strike(azimuth, strike),
        "footprint_m": inside,
        "_offset": offset,
        "_azimuth": azimuth,
        "_signed_offset": signed,
        **scored,
        **_body_fields(ground, scored),
    }


def _reads(found: list[dict], body: bool) -> list[dict]:
    """The lines a ground's trench is chosen from: every line, or a deposit body's lines that
    read its own columns."""

    return [row for row in found if row["body_m"] > 0] if body else found


def _screen_key(row: dict):
    # Expected target metres are compared to a tenth of a metre, so a trench crossing a trace of
    # target in a few realisations does not outrank one crossing far more mean belief.
    return (
        -round(row["expected_target_m"], 1), -row["belief_m"], -row["expected_target_m_per_m"],
        row["length_m"], row["_offset"], row["azimuth_deg"], row["start_easting"],
        row["start_northing"],
    )  # fmt: skip


def _rank_key(row: dict):
    return (-round(row["information_gain_nats"], 4), *_screen_key(row))


def _body_screen_key(row: dict):
    return (-round(row["body_m"], 1), *_screen_key(row))


def _body_rank_key(row: dict):
    return (-round(row["information_gain_nats"], 4), *_body_screen_key(row))


def _body_fields(ground: TrenchGround, scored: dict) -> dict:
    """A deposit-body line's body columns: the body its ground is, and whether it reads it."""

    if ground.kind != DEPOSIT_BODY_GROUND:
        return {}
    from mining_pipeline.core.drilling.body_trenches import BODY_TRENCH_FIELDS

    fields = {key: ground.record.get(key) for key in BODY_TRENCH_FIELDS}
    return fields | {
        "body_m": scored["body_m"],
        "body_crossing_share": 1.0 if scored["body_m"] > 0 else 0.0,
    }


def trench_columns(rows) -> list[str]:
    """The columns of ``Trench_Designs.csv``: every trench's, the access and reach fields where
    the rows carry them (an access is declared, the vehicle reach applies) and the body columns
    where a deposit-body trench is among ``rows``."""

    from mining_pipeline.core.drilling.body_trenches import BODY_TRENCH_FIELDS
    from mining_pipeline.core.drilling.collar_sites import ACCESS_FIELDS
    from mining_pipeline.core.drilling.site_reach import REACH_FIELDS

    body = any(row.get("ground_kind") == DEPOSIT_BODY_GROUND for row in rows)
    sited = [key for key in (*ACCESS_FIELDS, *REACH_FIELDS) if any(key in row for row in rows)]
    return [*TRENCH_COLUMNS, *sited, *(BODY_TRENCH_FIELDS if body else ())]


#: The columns ``Trench_Grounds.csv`` adds where the vehicle reach applies, after ``feasible``:
#: whether the ground was searched again with the reach set aside, and how many lines that kept.
FALLBACK_COLUMNS = ("fallback", "fallback_lines")


def _refusals(access: bool, reach: bool = False) -> tuple[str, ...]:
    return (*REFUSALS, *(ACCESS_REFUSALS if access else ()), *(REACH_REFUSALS if reach else ()))


def ground_columns(grounds, *, access: bool = False, reach: bool = False) -> list[str]:
    """The columns of ``Trench_Grounds.csv``: every ground's, the counts of the lines a declared
    access refused (``access``) and the vehicle reach refused (``reach``) after the other
    refusals, and the body columns where a deposit-body ground is among ``grounds``."""

    from mining_pipeline.core.drilling.body_trenches import BODY_GROUND_FIELDS

    body = any(g.kind == DEPOSIT_BODY_GROUND for g in grounds)
    columns = list(GROUND_COLUMNS)
    at = columns.index(REFUSALS[-1]) + 1
    columns[at:at] = _refusals(access, reach)[len(REFUSALS) :]
    if reach:
        at = columns.index("feasible") + 1
        columns[at:at] = FALLBACK_COLUMNS
    return [*columns, *(BODY_GROUND_FIELDS if body else ())]


def _options(found: list[dict], search: TrenchSearch, cell: float, scorer: _Scorer, *,
             body: bool = False) -> list[dict]:  # fmt: skip
    """The best distinct lines of a ground: the ``screen_lines`` that cross the most target and
    then the most mean belief scored for the information their samples would give, ranked by
    it, then by expected target metres, mean belief crossed, metres per metre dug and the
    shorter; two lines are one option where they lie within a grid cell of each other
    everywhere (their Hausdorff distance), since they read the same cells. A deposit body's
    lines (``body``) are screened first by the metres they expose across its own columns, and
    ranked by them after the information."""

    screen, rank = (_body_screen_key, _body_rank_key) if body else (_screen_key, _rank_key)
    screened = sorted(found, key=screen)[: search.screen_lines]
    for row in screened:
        _gain(row, scorer)
    kept: list[dict] = []
    for row in sorted(screened, key=rank):
        if len(kept) >= search.options_per_region:
            break
        if all(row["_line"].hausdorff_distance(k["_line"]) >= cell for k in kept):
            kept.append(row)
    return kept


def _gain(row: dict, scorer: _Scorer) -> None:
    """Score a line's channel samples alone for the information they would give, keeping the
    estimate so the trenches added beside it can be scored on the same draws."""

    gain = scorer.information(row["_bins"])
    row["_gain"] = gain
    row["information_gain_nats"] = float(gain.nats)
    row["information_gain_se_nats"] = float(gain.standard_error)


# --------------------------------------------------------------------------- along strike


def _strike_unit(strike: float) -> np.ndarray:
    return _directions(strike)[0]


def strike_length(footprint: _Footprint, strike: float) -> float:
    """How far a footprint runs along ``strike``: its extent projected on the strike."""

    along = _corners(footprint) @ _strike_unit(strike)
    return float(along.max() - along.min())


def _along_strike(ground: TrenchGround, footprint: _Footprint, first: dict, strike: float,
                  source: str, search: TrenchSearch, cell: float, scorer: _Scorer,
                  record: dict) -> list[dict]:  # fmt: skip
    """The trenches a ground adds along its strike to its ``first``, in the order they are
    chosen, each with the information it adds (``_added``) given the ground's trenches chosen
    before it; ``record`` (the ground's) gains its strike length, its stations and why the count
    stopped (``_count``).

    The stations lie square to the first trench every ``strike_spacing_m`` on both sides of it,
    as far as a line there still crosses the footprint; the line at a station is laid parallel
    to the first trench and scored by the same rules (the boundary, terrain, length, dig plan,
    access and vehicle reach, the reach set aside where the ground's first trench is kept
    without it). The next trench is the station whose readings add most to those already
    chosen on the ground (a column already read is not read again), ranked as every trench by
    that added information, then its expected target metres and the rest. Up to
    ``continuity_trenches`` (the continuity floor) it is added while what it adds is at least
    ``minimum_information_nats``; beyond the floor only while it also adds at least
    ``minimum_share_of_first`` of what the first trench tells alone; ``maximum_per_ground``
    bounds both. A trench the floor takes that the share would not is listed in the count
    (``floor``), so the words can say so."""

    from mining_pipeline.core.drilling.information import InformationGain

    spacing = search.strike_spacing_m
    body = ground.kind == DEPOSIT_BODY_GROUND
    relax = bool(record.get("fallback"))
    azimuth, start = first["_azimuth"], first["_signed_offset"]
    sign = 1.0 if _directions(azimuth)[1] @ _strike_unit(strike) >= 0 else -1.0
    record["strike_length_m"] = strike_length(footprint, strike)
    stations, refused, candidates = 1, {}, []
    for direction in (-1, 1):
        step = 1
        while True:
            offset = start + direction * step * spacing
            found = _crossing(footprint, azimuth, offset, search, cell)
            if found is None:
                break
            stations += 1
            step += 1
            line = (azimuth, first["orientation"], *found, abs(offset), offset)
            scored = scorer.score(found[0], found[1], ground.ground_id, relax_reach=relax)
            if isinstance(scored, str):
                refused[scored] = refused.get(scored, 0) + 1
                continue
            if scored["_dug_in_ground"] <= 0:
                refused["too_steep"] = refused.get("too_steep", 0) + 1
                continue
            row = _line_row(ground, line, strike, source, scored)
            if body and row["body_m"] <= 0:
                refused["misses the body"] = refused.get("misses the body", 0) + 1
                continue
            row["along_strike_m"] = sign * (offset - start)
            _gain(row, scorer)
            candidates.append(row)
    record["stations"] = stations
    first["along_strike_m"] = 0.0
    first_nats = float(first["_gain"].nats)
    share = search.minimum_share_of_first * first_nats
    count: dict[str, Any] = {"refused": refused, "spacing_m": spacing, "first_nats": first_nats,
                             "share_nats": share, "floor": []}  # fmt: skip
    record["_count"] = count
    rank = _body_rank_key if body else _rank_key
    bins, read, current = list(first["_bins"]), set(first["_bins"]), first["_gain"]
    chosen: list[dict] = []
    while True:
        if not candidates:
            count["stop"] = (
                "every station taken"
                if chosen
                else ("stations refused" if refused else "no station")
            )
            break
        if search.maximum_per_ground is not None and 1 + len(chosen) >= search.maximum_per_ground:
            count["stop"] = "cap"
            break
        scored_next = []
        for row in candidates:
            new = [b for b in row["_bins"] if b not in read]
            joint = scorer.information(bins + new) if new else current
            added = joint.minus(current) if new else InformationGain(0.0)
            scored_next.append(({**row, "information_gain_nats": added.nats}, row, new, joint,
                                added))  # fmt: skip
        _, row, new, joint, added = min(scored_next, key=lambda item: rank(item[0]))
        beyond_floor = 1 + len(chosen) >= search.continuity_trenches
        held_to_share = beyond_floor and share > search.minimum_information_nats
        if added.nats < (share if held_to_share else search.minimum_information_nats):
            count["stop"] = "share" if held_to_share else "minimum"
            count["next"] = {
                "along_strike_m": row["along_strike_m"],
                "nats": float(added.nats),
                "se": float(added.standard_error),
            }
            break
        if not beyond_floor and added.nats < share:
            count["floor"].append(row)
        row["_added"] = added
        chosen.append(row)
        candidates.remove(row)
        bins += new
        read.update(new)
        current = joint
    return chosen


def _infeasible_reason(record: dict, search: TrenchSearch, access=None, reach=None) -> str:
    words = {
        "too_long": f"longer than {search.maximum_length_m:g} m",
        "outside_boundary": "leaving the licence or the analysis extent",
        "off_terrain": "reaching ground the terrain has no elevation for",
        "too_steep": f"on ground steeper than {search.pit_slope_deg:g} degrees wherever it "
        "crosses the ground, too steep even for pits",
        "in_no_go": "crossing a declared no-go area",
        "beyond_track": "farther than "
        f"{getattr(access, 'max_distance_m', None) or 0:g} m from every declared track",
        "unreachable": "where no vehicle can drive to any point of its dug stretch from the "
        "open plain",
    }
    refusals = _refusals(access is not None, reach is not None)
    parts = [f"{record[key]} {words[key]}" for key in refusals if record[key]]
    return f"none of the {record['candidates']} candidate trenches is feasible: " + ", ".join(parts)


def _programme(rows: list[dict], records: list[dict], grounds, search: TrenchSearch, cell: float,
               following: dict[str, list[dict]]):  # fmt: skip
    """The options with the programme marked: the best option of each ground as its first
    trench, a ground whose best trench is one already chosen sharing it, and the trenches each
    ground adds along its strike (``following``, :func:`_along_strike`), ranked by the
    information each gives (a further trench by what it adds to its ground's trenches before
    it), then expected target metres, and named by the kind of ground they test. A ground whose
    best trench would settle nothing (``minimum_information_nats``) is considered and not
    proposed, except a deposit body's, whose samples read the body its deposit models are about
    (``body_trenches.BODY_TRENCH_BASES``). A further trench within a grid cell of a trench
    already chosen is that trench and ends its ground's count; one that would take the
    programme past ``budget_usd`` ends it too."""

    kind_order = {kind: k for k, kind in enumerate(GROUND_KINDS)}
    kinds = {g.ground_id: g.kind for g in grounds}
    order = sorted(
        (r for r in records if r["options"]),
        key=lambda r: (kind_order[r["ground_kind"]], -(r["expected_target_cells_in_reach"] or 0.0),
                       r["ground_id"]),
    )  # fmt: skip
    best = {row["region_id"]: row for row in rows if row["option_rank"] == 1}
    by_ground = {r["ground_id"]: r for r in records}
    chosen: list[dict] = []
    shared: dict[str, dict] = {}
    for record in order:
        row = best[record["ground_id"]]
        same = next((c for c in chosen if row["_line"].hausdorff_distance(c["_line"]) < cell), None)
        if same is not None:
            shared[record["ground_id"]] = same
            continue
        body = record["ground_kind"] == DEPOSIT_BODY_GROUND
        if not body and row["information_gain_nats"] < search.minimum_information_nats:
            record["status"] = CONSIDERED
            record["reason"] = _settles_nothing(row, search)
            continue
        row["_added"] = row["_gain"]
        chosen.append(row)
    further = _further(chosen, following, by_ground, cell)
    ordered = _ranked(chosen, further, by_ground, kinds, search)
    numbered = 0
    for rank, row in enumerate(ordered, start=1):
        row["programme"] = True
        row["programme_rank"] = rank
        row["added_information_nats"] = float(row["_added"].nats)
        row["added_information_se_nats"] = float(row["_added"].standard_error)
        if row.get("option_rank") != 1:
            continue
        # A near miss, deposit body or shared anomaly's id already carries its kind's code (NM01,
        # DB01, SA01).
        if kinds[row["region_id"]] == TARGET_GROUND:
            numbered += 1
            row["trench_id"] = f"{search.trench_id_prefix}-{numbered:02d}"
        else:
            row["trench_id"] = f"{search.trench_id_prefix}-{row['region_id']}"
    rows += _name_along_strike(chosen, ordered, by_ground)
    for ground_id, row in shared.items():
        by_ground[ground_id]["programme_trench"] = row["trench_id"]
        by_ground[ground_id]["programme_trenches"] = row["trench_id"]
    for record in records:
        if record["status"] == "trenched":
            record["count_reason"] = _count_words(
                record, search, shared=shared.get(record["ground_id"])
            )
        record.pop("_count", None)
    for row in rows:
        row.setdefault("programme", False)
        row.setdefault("programme_rank", None)
        row.setdefault("trench_id", "")
        row.setdefault("option_rank", None)
        row.setdefault("information_gain_nats", math.nan)
        row.setdefault("information_gain_se_nats", math.nan)
        row.setdefault(SITE_FLAG, None)
        record = by_ground[row["region_id"]]
        considered = record["status"] == CONSIDERED
        row["status"] = CONSIDERED if considered else "proposed" if row["programme"] else "option"
        if not considered and flagged(row):
            row["status"] += UNSITED
        row["purpose"] = (
            f"Considered, not proposed: {record['reason']}."
            if considered
            else _purpose(row, record)
        )
    columns = trench_columns(rows)
    table = pd.DataFrame([{key: row.get(key) for key in columns} for row in rows], columns=columns)
    if not len(table):
        return table
    rank = pd.to_numeric(table.programme_rank, errors="coerce").fillna(np.inf)
    return (
        table.assign(_rank=rank)
        .sort_values(["_rank", "region_id", "option_rank"], kind="stable")
        .drop(columns="_rank")
        .reset_index(drop=True)
    )


def _further(chosen: list[dict], following: dict[str, list[dict]], by_ground: dict[str, dict],
             cell: float) -> dict[str, list[dict]]:  # fmt: skip
    """Each proposed ground's trenches along its strike, in the order they were chosen, cut where
    one lies within a grid cell of a trench already taken: it reads the same cells, and the ones
    after it were chosen given it."""

    taken = list(chosen)
    found: dict[str, list[dict]] = {}
    for first in chosen:
        ground = first["region_id"]
        kept = []
        for row in following.get(ground, []):
            same = next(
                (c for c in taken if row["_line"].hausdorff_distance(c["_line"]) < cell), None
            )
            if same is not None:
                count = by_ground[ground].setdefault("_count", {})
                count["stop"] = "same"
                count["same"] = same
                break
            kept.append(row)
            taken.append(row)
        found[ground] = kept
    return found


def _ranked(chosen: list[dict], further: dict[str, list[dict]], by_ground: dict[str, dict],
            kinds: dict[str, str], search: TrenchSearch) -> list[dict]:  # fmt: skip
    """The programme in rank order: every ground's trenches merged by the information each
    adds, then the kind of ground and the ranking's other measures, each ground's in the order
    they were chosen, so none comes before one it was chosen given. Where ``budget_usd`` is
    declared, a further trench that would take the programme's cost, every first trench
    counted, past it is left out with the ones after it on its ground."""

    kind_order = {kind: k for k, kind in enumerate(GROUND_KINDS)}

    def key(row: dict):
        ranked = _rank_key({**row, "information_gain_nats": row["_added"].nats})
        return (*ranked[:1], kind_order[kinds[row["region_id"]]], *ranked[1:])

    queues = {first["region_id"]: [first, *further.get(first["region_id"], [])] for first in chosen}
    spent = sum(_cost(first) for first in chosen)
    ordered: list[dict] = []
    while any(queues.values()):
        ground = min((g for g in queues if queues[g]), key=lambda g: key(queues[g][0]))
        row = queues[ground].pop(0)
        if row.get("option_rank") != 1 and search.budget_usd is not None:
            cost = _cost(row)
            if spent + cost > search.budget_usd + 1e-9:
                count = by_ground[ground].setdefault("_count", {})
                count["stop"] = "budget"
                count["spent"] = spent
                queues[ground] = []
                continue
            spent += cost
        ordered.append(row)
    return ordered


def _cost(row: dict) -> float:
    value = row.get("cost_usd")
    return float(value) if isinstance(value, int | float) and math.isfinite(value) else 0.0


def _name_along_strike(chosen: list[dict], ordered: list[dict], by_ground: dict[str, dict]):
    """Name each ground's further trenches after its first, -2, -3, ... in their order along
    its strike, number their designs after the ground's options and mark each trench's place on
    its ground (``ground_trench``); returns the further trenches' rows."""

    rows = []
    for first in chosen:
        ground = first["region_id"]
        record = by_ground[ground]
        mine = [first, *(r for r in ordered if r["region_id"] == ground and r is not first)]
        if len(mine) > 1:
            mine.sort(key=lambda r: r["along_strike_m"])
        first["ground_trench"] = 1
        number = 1
        for row in mine:
            if row is first:
                continue
            number += 1
            row["ground_trench"] = number
            row["trench_id"] = f"{first['trench_id']}-{number}"
            row["design_id"] = f"{ground}-TR{record['options'] + number - 1:02d}"
            rows.append(row)
        record["programme_trench"] = first["trench_id"]
        record["programme_trenches"] = "; ".join(r["trench_id"] for r in mine)
        record.setdefault("_count", {})["trenches"] = len(mine)
    return rows


def _count_words(record: dict, search: TrenchSearch, *, shared=None) -> str:
    """Why a trenched ground has the trenches it has, in plain words: its strike length, the
    stations along it at the spacing, the trenches taken, whether they are enough to test its
    continuity along strike (``continuity_trenches``), the rule that ended the count
    (:data:`COUNT_RULES`) and why, and any trench the continuity floor took that the share of the
    first would not have."""

    if shared is not None:
        return f"its best trench is {shared['trench_id']}, which another ground's trench already is"
    count = record.get("_count") or {}
    trenches = int(count.get("trenches") or 1)
    if record.get("strike_deg") is None:
        return "no strike is known, so it is crossed by one trench, which tests its width"
    if "stop" not in count:
        return "one trench across it"
    spacing = float(count.get("spacing_m") or search.strike_spacing_m)
    length = float(record.get("strike_length_m") or 0.0)
    enough = search.continuity_trenches
    share = float(count.get("share_nats") or 0.0)
    laid = (
        f"{trenches} trenches {spacing:g} m apart along its {length:.0f} m strike length"
        if trenches > 1
        else f"one trench across its {length:.0f} m strike length"
    )
    tested = (
        f"enough to test its continuity along strike (at least {enough})"
        if trenches >= enough
        else f"too few to test its continuity along strike (at least {enough}), so it tests its "
        "width only"
    )
    refused = count.get("refused") or {}
    refusals = (
        "; at the stations refused: "
        + ", ".join(f"{n} {_station_refusal(key)}" for key, n in sorted(refused.items()))
        if refused
        else ""
    )
    stop = count["stop"]
    if stop == "no station":
        why = f"no line {spacing:g} m along strike from its first trench still crosses it"
    elif stop in ("stations refused", "every station taken"):
        others = int(record.get("stations") or 1) - 1
        state = (
            "refused" if stop == "stations refused" else "taken or refused" if refused else "taken"
        )
        why = (
            f"the one other station where a line crosses it is {state}"
            if others == 1
            else f"every one of the {others} other stations where a line crosses it is {state}"
        )
    elif stop in ("minimum", "share"):
        following = count["next"]
        bar = (
            f"below the {search.minimum_information_nats:g} nats a trench must add"
            if stop == "minimum"
            else f"under the {share:.4f} nats a trench beyond the continuity floor must add, "
            f"{search.minimum_share_of_first:g} of the {float(count['first_nats']):.4f} nats its "
            "first tells alone"
        )
        why = (
            f"the next trench, {following['along_strike_m']:+.0f} m along strike from its first, "
            f"would add {following['nats']:.4f} nats (standard error {following['se']:.4f}) to "
            + ("what the first tells" if trenches == 1 else f"what the {trenches} before it tell")
            + f", {bar}"
        )
    elif stop == "cap":
        why = f"designs.trenches.maximum_per_ground allows {search.maximum_per_ground}"
    elif stop == "budget":
        why = (
            f"the next would take the programme past its budget of USD "
            f"{float(search.budget_usd or 0.0):,.0f} (USD {float(count.get('spent') or 0.0):,.0f} "
            "already)"
        )
    else:
        same = count["same"]
        why = (
            f"the next would lie within a grid cell of {same.get('trench_id') or same['design_id']}"
            ", another trench of the programme"
        )
    floor = [row for row in count.get("floor") or () if row.get("programme")]
    taken = (
        "; "
        + ", ".join(f"{row['trench_id']} ({float(row['_added'].nats):.4f} nats)" for row in floor)
        + (" is" if len(floor) == 1 else " are")
        + f" taken for the continuity floor, though under the {share:.4f} nats a trench beyond "
        "it must add"
        if floor
        else ""
    )
    if stop not in ("no station", "cap", "budget", "same"):
        taken += refusals
    rule = COUNT_RULES["floor" if floor and stop in _FLOOR_STOPS else stop]
    return f"{laid}, {tested}; the count ends {rule}: {why}{taken}"


#: The rule that ended a ground's count of trenches along its strike, as ``count_reason`` names
#: it, by the reason the count stopped. A count the continuity floor raised, by taking a trench
#: that adds under the share of the first, ends at the floor where the share or the stations then
#: stopped it (:data:`_FLOOR_STOPS`); a count whose trenches each clear the share ends at the share.
COUNT_RULES = {
    "floor": "at the continuity floor",
    "share": "at the share of the first",
    "no station": "with the stations exhausted",
    "stations refused": "with the stations exhausted",
    "every station taken": "with the stations exhausted",
    "minimum": "at the minimum information",
    "cap": "at the maximum per ground",
    "budget": "at the budget",
    "same": "at another trench",
}

#: The stops after which a count the continuity floor raised is said to end at the floor; a
#: declared cap or budget, a trench already taken, or a next trench settling nothing keeps its own
#: name.
_FLOOR_STOPS = ("share", "every station taken", "stations refused")


def _station_refusal(key: str) -> str:
    """A station's refused line, in words."""

    words = {
        "too_long": "too long",
        "outside_boundary": "leaving the licence or the analysis extent",
        "off_terrain": "off the terrain",
        "too_steep": "with nothing in the ground it can dig",
        "in_no_go": "crossing a no-go area",
        "beyond_track": "too far from a track",
        "unreachable": "where no vehicle reaches",
        "misses the body": "reading none of the body's own columns",
    }
    return words.get(key, key)


def _settles_nothing(row: dict, search: TrenchSearch) -> str:
    """Why a ground's best trench is not proposed, in plain words."""

    return (
        f"its best trench ({row['design_id']}, {row['length_m']:.0f} m at azimuth "
        f"{row['azimuth_deg']:.0f}) would settle nothing in the models: its channel samples are "
        + information_words(
            row["information_gain_nats"], ".4f", error=row["information_gain_se_nats"]
        )
        + f", below the {search.minimum_information_nats:g} nats a proposed trench must tell, "
        f"and it crosses target in {row['crossing_fraction']:.2f} of the plausible models"
    )


def _purpose(row: dict, record: dict) -> str:
    """Why a trench is proposed and what it would settle, in plain words."""

    kind, ground = record["ground_kind"], record["ground_id"]
    top = record.get("persistence_max_in_reach") or 0.0
    if kind == TARGET_GROUND:
        what = (
            f"target volume {ground}, which reaches the ground (persistence up to {top:.2f} there)"
        )
    elif kind == NEAR_MISS_GROUND:
        named = (
            f"undecided volume {record['holds']} ({ground})"
            if record.get("ground_status") == "undecided" and record.get("holds")
            else f"near miss {ground}"
        )
        what = (
            f"{named}, ground whose persistence came near the bar without clearing it (up to "
            f"{top:.2f} within the trench's reach); NOT A TARGET"
        )
    else:
        what = (
            f"shared anomaly {ground}, shallow ground where "
            f"{str(record.get('families') or '').replace('; ', ' and ')} argue for a "
            f"target (mean belief up to {(record.get('belief_max_in_reach') or 0.0):.2f}); NOT A "
            "TARGET"
        )
    strike = row.get("strike_deg")
    across = (
        f"laid at azimuth {row['azimuth_deg']:.0f}, {row['angle_to_strike_deg']:.0f} degrees from "
        f"the strike {strike:.0f} of the {row['strike_source']}"
        if strike is not None and np.isfinite(float(strike))
        else f"laid at azimuth {row['azimuth_deg']:.0f} ({row['orientation']}; no strike is known)"
    )
    along = along_strike_words(row, record)
    if kind == DEPOSIT_BODY_GROUND:
        from mining_pipeline.core.drilling.body_trenches import body_purpose

        return body_purpose(row, record, across) + (f" {along}" if along else "")
    settle = (
        f"it crosses target in {row['crossing_fraction']:.2f} of the plausible models (expected "
        f"{row['expected_target_m']:.1f} m of target) and its channel samples are "
        + information_words(row["information_gain_nats"])
    )
    return f"Tests {what}; {across}; {settle}." + (f" {along}" if along else "")


def along_strike_words(row: dict, record: dict) -> str:
    """Where a programme trench stands among its ground's trenches along the strike, and what it
    adds to those chosen before it, in plain words; nothing for a ground with one trench.
    ``row`` is its row of ``Trench_Designs.csv`` and ``record`` its ground's of
    ``Trench_Grounds.csv``, as written or as read back."""

    ids = [name for name in str(record.get("programme_trenches") or "").split("; ") if name]
    place = as_float(row.get("ground_trench"))
    if not math.isfinite(place) or len(ids) < 2 or str(row.get("programme")).lower() != "true":
        return ""
    number = int(place)
    ground, first = row.get("region_id"), record.get("programme_trench")
    if number == 1:
        return (
            f"It is the first chosen of the {len(ids)} trenches across {ground} along its strike "
            f"(in their order along it: {', '.join(ids)}), which together test its continuity "
            "along strike as well as its width."
        )
    added = information_words(
        row.get("added_information_nats"),
        error=row.get("added_information_se_nats"),
        what="the competing interpretations further",
    )
    return (
        f"It is trench {number} of the {len(ids)} across {ground} along its strike, laid parallel "
        f"to {first} {float(row['along_strike_m']):+.0f} m along the strike from it, to test the "
        f"ground's continuity; given the trenches chosen before it there, its channel samples "
        f"are {added}."
    )
