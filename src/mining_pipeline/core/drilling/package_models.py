"""The models a finished drill calculation names, read the way the calculation reads them.

A drill design package draws and quotes the run's own block grid (targets, grades, geology), the
2.5-D IP sections and the 3-D magnetic models its specification names. This module holds the
geometry those share (station lines, straight section planes and planned traces) and the access to
each model at points: the IP sections in their own station and depth frame, the magnetic meshes
cell by cell, and the run's flat-indexed block grid.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from shapely.geometry import LineString

from mining_pipeline.core.spatial.model_cells import cell_boxes, cells_around

# Susceptibility classes in SI: non-magnetic, weakly, moderately and strongly magnetic.
CHI_EDGES = (0.001, 0.005, 0.01)
CHI_WORDS = ("non-magnetic", "weakly magnetic", "moderately magnetic", "strongly magnetic")


def rng(a, b, spec, unit=""):
    """'a-b unit', or 'a unit' when both ends print the same."""

    left, right = format(a, spec), format(b, spec)
    return (left if left == right else f"{left}-{right}") + (f" {unit}" if unit else "")


def fval(v, kind):
    """A model value in the precision its quantity needs: SI to two significant figures, other
    quantities by magnitude."""

    if not np.isfinite(v):
        return "-"
    if kind == "chi":
        return np.format_float_positional(v, precision=2, unique=False, fractional=False, trim="-")
    a = abs(v)
    return f"{v:,.0f}" if a >= 100 else f"{v:.1f}" if a >= 1 else f"{v:.2g}"


def rngv(a, b, kind, unit=""):
    left, right = fval(a, kind), fval(b, kind)
    return (left if left == right else f"{left}-{right}") + (f" {unit}" if unit else "")


def num(value) -> float:
    value = pd.to_numeric(value, errors="coerce")
    return float(value) if pd.notna(value) else math.nan


def text(value) -> str:
    """A table cell as words: empty where it holds nothing. pandas reads a column of words with
    gaps as text with NaN in the gaps, and NaN is true, so ``if row[...]`` alone would print
    ``nan``."""

    if value is None or (pd.api.types.is_scalar(value) and pd.isna(value)):
        return ""
    return str(value).strip()


def vertical(md, dip):
    return np.asarray(md, float) * math.sin(math.radians(abs(dip)))


def nice(value: float, up: bool) -> float:
    """The nearest 1, 2 or 5 times a power of ten above (``up``) or below ``value``."""

    exponent = math.floor(math.log10(value))
    steps = [1, 2, 5, 10]
    mantissa = value / 10**exponent
    pick = (
        min(s for s in steps if s >= mantissa - 1e-9)
        if up
        else max(s for s in steps[:-1] if s <= mantissa + 1e-9)
    )
    return pick * 10**exponent


@dataclass(frozen=True)
class Tangent:
    """A straight line through the point at ``station`` (``e``, ``n``) of a section's plane,
    along its horizontal direction (``ue``, ``un``) there, with ``per_metre`` stations to the
    metre along it: the line a path is laid along onto the section (:meth:`StationLine.path`)."""

    station: float
    e: float
    n: float
    ue: float
    un: float
    per_metre: float = 1.0

    def along(self, e, n) -> np.ndarray:
        """Each point's position on the section: its distance along the tangent from the
        tangent's point, in the section's stations."""

        de = np.atleast_1d(np.asarray(e, float)) - self.e
        dn = np.atleast_1d(np.asarray(n, float)) - self.n
        return self.station + (de * self.ue + dn * self.un) * self.per_metre


class StationLine:
    """A surveyed line as its station polyline. Offsets are positive to the left of increasing
    station."""

    def __init__(self, stations: pd.DataFrame):
        stations = stations.sort_values("station_m")
        self.s = stations.station_m.to_numpy(float)
        self.e = stations.easting.to_numpy(float)
        self.n = stations.northing.to_numpy(float)
        self.lengths = np.r_[0.0, np.cumsum(np.hypot(np.diff(self.e), np.diff(self.n)))]
        self.geometry = LineString(np.c_[self.e, self.n])

    def xy(self, s):
        return np.interp(s, self.s, self.e), np.interp(s, self.s, self.n)

    def reaching(self, low: float, high: float) -> StationLine:
        """The line carried on straight past its ends to stations ``low`` and ``high``, each
        along its end leg, for a section drawn farther along than the line was surveyed: the
        stations it adds lie on the continued legs and project onto them."""

        stations = pd.DataFrame({"station_m": self.s, "easting": self.e, "northing": self.n})
        ends = []
        for station, (inner, outer) in ((low, (1, 0)), (high, (-2, -1))):
            past = station < self.s[0] if outer == 0 else station > self.s[-1]
            if not past or len(self.s) < 2:
                continue
            share = (station - self.s[outer]) / (self.s[outer] - self.s[inner])
            ends.append(
                {
                    "station_m": station,
                    "easting": self.e[outer] + share * (self.e[outer] - self.e[inner]),
                    "northing": self.n[outer] + share * (self.n[outer] - self.n[inner]),
                }
            )
        if not ends:
            return self
        return StationLine(pd.concat([stations, pd.DataFrame(ends)], ignore_index=True))

    def project(self, e, n):
        """The station of the nearest point of the line and the signed distance to it, for
        every point at once."""

        import shapely

        e, n = np.broadcast_arrays(
            np.atleast_1d(np.asarray(e, float)), np.atleast_1d(np.asarray(n, float))
        )
        a, b = e.ravel(), n.ravel()
        along = shapely.line_locate_point(self.geometry, shapely.points(a, b))
        nearest = shapely.line_interpolate_point(self.geometry, along)
        qx, qy = shapely.get_x(nearest), shapely.get_y(nearest)
        k = np.clip(np.searchsorted(self.lengths, along), 1, len(self.lengths) - 1)
        de, dn = self.e[k] - self.e[k - 1], self.n[k] - self.n[k - 1]
        side = de * (b - qy) - dn * (a - qx)
        station = np.interp(along, self.lengths, self.s)
        offset = np.copysign(np.hypot(a - qx, b - qy), side)
        return station.reshape(e.shape), offset.reshape(e.shape)

    def tangent(self, e, n) -> Tangent:
        """The line's tangent at the foot of the point of ``e``, ``n`` (a path) nearest the
        line: the direction of the leg that foot lies on."""

        station, offset = self.project(e, n)
        nearest = int(np.argmin(np.abs(np.ravel(offset))))
        foot = float(np.ravel(station)[nearest])
        leg = int(np.clip(np.searchsorted(self.s, foot), 1, len(self.s) - 1))
        de, dn = self.e[leg] - self.e[leg - 1], self.n[leg] - self.n[leg - 1]
        metres = math.hypot(de, dn) or 1.0
        fe, fn = self.xy(foot)
        return Tangent(
            foot, float(fe), float(fn), de / metres, dn / metres,
            (self.s[leg] - self.s[leg - 1]) / metres,
        )  # fmt: skip

    def path(self, e, n) -> tuple[np.ndarray, np.ndarray]:
        """A path (a hole's trace, a trench) laid onto the line's section: each point's position
        along the line's tangent at the path's point nearest the line (:meth:`tangent`), so a
        straight path stays straight where the line bends or wanders under it, which the
        nearest-point :meth:`project` would kink wherever the leg nearest the path changes; and
        each point's own distance off the line (:meth:`project`)."""

        e, n = np.atleast_1d(np.asarray(e, float)), np.atleast_1d(np.asarray(n, float))
        if not e.size:
            return np.zeros(0), np.zeros(0)
        return self.tangent(e, n).along(e, n), self.project(e, n)[1]


class StraightPlane:
    """A vertical plane through a point along an azimuth; x is horizontal distance from it."""

    def __init__(self, e0: float, n0: float, azimuth: float):
        a = math.radians(azimuth)
        self.e0, self.n0, self.ue, self.un = e0, n0, math.sin(a), math.cos(a)

    def xy(self, x):
        x = np.asarray(x, float)
        return self.e0 + x * self.ue, self.n0 + x * self.un

    def reaching(self, low: float, high: float) -> StraightPlane:
        """The plane itself, which has no ends (:meth:`StationLine.reaching`)."""

        return self

    def project(self, e, n):
        de = np.atleast_1d(np.asarray(e, float)) - self.e0
        dn = np.atleast_1d(np.asarray(n, float)) - self.n0
        return de * self.ue + dn * self.un, -de * self.un + dn * self.ue

    def tangent(self, e=None, n=None) -> Tangent:
        """The plane's one direction (:meth:`StationLine.tangent`)."""

        return Tangent(0.0, self.e0, self.n0, self.ue, self.un)

    def path(self, e, n) -> tuple[np.ndarray, np.ndarray]:
        """A path laid onto the plane, which is straight (:meth:`StationLine.path`)."""

        return self.project(e, n)


def straight_trace(e0, n0, z0, azimuth, dip, length, step=2.5):
    """A planned hole's straight path every ``step`` m: along-hole depth, easting, northing and RL."""

    md = np.r_[np.arange(0.0, length, step), length]
    a, p = math.radians(azimuth), math.radians(abs(dip))
    return (
        md,
        e0 + md * math.cos(p) * math.sin(a),
        n0 + md * math.cos(p) * math.cos(a),
        z0 - md * math.sin(p),
    )


def runs_of(mask, md) -> list[tuple[float, float]]:
    """The along-hole spans of consecutive samples where ``mask`` holds."""

    out, start = [], None
    for i, flag in enumerate(mask):
        if flag and start is None:
            start = i
        if start is not None and (not flag or i == len(mask) - 1):
            end = i if flag else i - 1
            out.append((float(md[start]), float(md[end])))
            start = None
    return out


def class_runs(md, values, edges, half, length):
    """Runs of consecutive samples in the same value class, as (from, to, min, max, class)."""

    values = np.asarray(values, float)
    classes = np.where(np.isfinite(values), np.digitize(np.nan_to_num(values), edges), -1)
    out, start = [], None
    for i in range(len(values) + 1):
        if start is not None and (i == len(values) or classes[i] != classes[start]):
            part = values[start:i]
            out.append(
                (
                    max(0.0, float(md[start]) - half),
                    min(length, float(md[i - 1]) + half),
                    float(np.min(part)),
                    float(np.max(part)),
                    int(classes[start]),
                )
            )
            start = None
        if i < len(values) and classes[i] >= 0 and start is None:
            start = i
    return out


def source_class_runs(md, values, pick, sources, half, length) -> list[tuple]:
    """Runs of consecutive samples read from one IP model (``pick`` indexes ``sources``) in the
    same class by that model's own thresholds (``weak``, ``chargeable``), as (from, to, min,
    max, class, model), in order along the hole."""

    values, pick = np.asarray(values, float), np.asarray(pick)
    runs = []
    for k, source in enumerate(sources):
        own = np.where(pick == k, values, np.nan)
        if np.isfinite(own).any():
            edges = [source.weak, source.chargeable]
            runs += [(*run, source) for run in class_runs(md, own, edges, half, length)]
    return sorted(runs, key=lambda run: run[0])


def source_ranges(values, where, pick, sources) -> list[tuple[Any, float, float]]:
    """The least and greatest finite ``values`` at the samples ``where`` holds, per IP model
    they are read from (``pick`` indexes ``sources``), as (model, min, max), in the models'
    order."""

    values, pick = np.asarray(values, float), np.asarray(pick)
    out = []
    for k, source in enumerate(sources):
        own = values[np.asarray(where, bool) & (pick == k)]
        own = own[np.isfinite(own)]
        if len(own):
            out.append((source, float(own.min()), float(own.max())))
    return out


def source_words(values, where, pick, sources, fmt: Callable[[float, float], str]) -> str:
    """``fmt``'s words for the range of ``values`` where ``where`` holds, each IP model's range
    named after it (:func:`source_ranges`), so a quoted value always says which model it is
    read from, whichever model the hole's section draws there."""

    found = source_ranges(values, where, pick, sources)
    return ", ".join(f"{fmt(lo, hi)} ({source.model_name})" for source, lo, hi in found)


def threshold_words(sources) -> str:
    """Each IP model's chargeable threshold, as a hole's statement of its chargeable stretches
    names it."""

    return "; ".join(
        f"{source.model_name}: chargeable from {source.chargeable:.1f} mV/V, its run's threshold"
        for source in sources
    )


def merged_spans(pairs) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for f, t in sorted(pairs):
        if out and f <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], t))
        else:
            out.append((f, t))
    return out


class Grid3D:
    """The drill calculation's block grid: origin at a cell corner, one cell size, flat index in
    (E, N, Z) order."""

    def __init__(self, target_npz):
        self.origin = np.asarray(target_npz["origin"], float)
        self.cell = float(target_npz["cell"])
        self.shape = tuple(int(v) for v in target_npz["shape"])

    def index(self, e, n, z):
        e, n, z = np.broadcast_arrays(
            np.asarray(e, float), np.asarray(n, float), np.asarray(z, float)
        )
        idx = [np.floor((v - o) / self.cell) for v, o in zip((e, n, z), self.origin, strict=True)]
        ok = np.all(
            [
                np.isfinite(i) & (i >= 0) & (i < size)
                for i, size in zip(idx, self.shape, strict=True)
            ],
            axis=0,
        )
        ix, iy, iz = (np.where(ok, i, 0).astype(int) for i in idx)
        return np.where(ok, (ix * self.shape[1] + iy) * self.shape[2] + iz, -1)

    def centres(self):
        return [self.origin[a] + (np.arange(self.shape[a]) + 0.5) * self.cell for a in range(3)]


class IPModel:
    """A 2.5-D section rasterised in its own (station, elevation) frame.

    Values are read at the model's own elevation, shifted at each station by the package's terrain
    minus the model's surface (cell elevation plus depth), so the model's top meets the ground the
    holes and the block grid are drawn on even where the inversion hung its mesh from another
    terrain. Off the line a 2.5-D section speaks only for ground within its lateral support of the
    line; farther points get no value.
    """

    FIELDS = (
        "chargeability_mv_v",
        "resistivity_ohm_m",
        "metal_factor",
        "doi_ip_index",
        "doi_dc_index",
    )
    #: Where the cells the drill calculation sets aside lie (``section_cells``), 1 in a cell set
    #: aside and 0 elsewhere: outside the electrode span, or held at an inversion bound.
    SET_ASIDE = ("outside_electrode_span", "held_at_bound")

    def __init__(self, path: Path, line: StationLine, ground, lateral_m: float):
        cells = pd.read_parquet(path)
        cells = cells[cells.in_core.astype(bool)].reset_index(drop=True)
        self.dx, self.dz = 5.0, 2.5
        half = cells.cell_m.to_numpy(float) / 2
        along, elevation = cells.along_m.to_numpy(float), cells.elevation_m.to_numpy(float)
        self.x = np.arange((along - half).min() + self.dx / 2, (along + half).max(), self.dx)
        self.z = np.arange(
            (elevation - half).min() + self.dz / 2, (elevation + half).max(), self.dz
        )
        self._columns = np.searchsorted(self.x, np.c_[along - half, along + half])
        self._rows = np.searchsorted(self.z, np.c_[elevation - half, elevation + half])
        self.fields = {}
        for name in self.FIELDS:
            self.paint(name, cells[name].to_numpy(float))
        # Each raster column's uppermost row a cell covers, -1 where none does.
        covered = np.zeros((len(self.z), len(self.x)), bool)
        for (i0, i1), (j0, j1) in zip(self._columns, self._rows, strict=True):
            covered[j0:j1, i0:i1] = True
        self._top = np.where(
            covered.any(axis=0), len(self.z) - 1 - np.argmax(covered[::-1], axis=0), -1
        )
        surface = (cells.elevation_m + cells.depth_m).groupby(cells.along_m).mean()
        self.surface_s, self.surface_z = surface.index.to_numpy(float), surface.to_numpy(float)
        self.line, self.ground, self.lateral = line, ground, lateral_m
        self.cells = cells

    def paint(self, name: str, values) -> None:
        """Rasterise one value per in-core cell (``values``, in the order of :attr:`cells`) as
        the field ``name``, each cell's value over every pixel it covers."""

        field = np.full((len(self.z), len(self.x)), np.nan, np.float32)
        for value, (i0, i1), (j0, j1) in zip(values, self._columns, self._rows, strict=True):
            field[j0:j1, i0:i1] = value
        self.fields[name] = field

    def shift(self, s):
        e, n = self.line.xy(s)
        return self.ground(e, n) - np.interp(s, self.surface_s, self.surface_z)

    def sample(self, name, s, z, offset, shift, *, up_to_ground: bool = False):
        """The field ``name`` in the cell holding each point (NaN where none does). With
        ``up_to_ground`` a point above its column's uppermost cell reads that cell, as the
        sections draw each column's uppermost cell up to the ground: an inversion mesh hung from
        another terrain can leave its top cells a little below the package's ground."""

        s, z, offset, shift = np.broadcast_arrays(
            np.asarray(s, float),
            np.asarray(z, float),
            np.asarray(offset, float),
            np.asarray(shift, float),
        )
        ix = np.rint((s - self.x[0]) / self.dx).astype(int)
        iz = np.rint((z - shift - self.z[0]) / self.dz).astype(int)
        if up_to_ground:
            top = self._top[np.clip(ix, 0, len(self.x) - 1)]
            iz = np.where((top >= 0) & (iz > top), top, iz)
        ok = (
            (ix >= 0)
            & (ix < len(self.x))
            & (iz >= 0)
            & (iz < len(self.z))
            & (np.abs(offset) <= self.lateral)
        )
        out = np.full(s.shape, np.nan)
        out[ok] = self.fields[name][iz[ok], ix[ok]]
        return out


@dataclass
class IPLine:
    """One IP section the specification reads, with the thresholds and limits the run applies.

    ``bounds`` are the base model's recorded inversion bounds (``section_cells.base_bounds``),
    or ``None`` where the section records none, in which case, as in the drill calculation, no
    cell counts as held at a bound; ``set_aside`` is what the calculation's rules set aside of
    its base model's cells (``section_cells.set_aside``). ``decision`` is its decision state as
    its run recorded it, with the specification's basis where it admits a diagnostic section
    (``package_ip``). ``doi_threshold`` is the DOI index level its IP run judged it by. The
    display fields below are filled by the products that draw the line.
    """

    line_id: str
    path: Path
    model: IPModel
    line: StationLine
    chargeable: float
    weak: float
    stations: Any
    run: str
    electrode_from: float
    electrode_to: float
    bounds: Any
    doi_threshold: float
    set_aside: Any = None
    decision: dict[str, Any] = field(default_factory=dict)
    display: dict[str, Any] = field(default_factory=dict)

    @property
    def cells(self) -> pd.DataFrame:
        """The section's core cells."""

        return self.model.cells

    @property
    def model_name(self) -> str:
        """The model as the package's statements name it."""

        return f"{self.line_id} 2.5-D IP model"

    #: Why a stretch of a hole quotes no value of it.
    unresolved = "cells held at an inversion bound or outside the electrode spread"


def read_ip_line(path: Path, ground, lateral_m: float, doi_level: float, read_stations) -> IPLine:
    """One 2.5-D section as the drill calculation reads it.

    The section's cells carry their own positions, including the in-core cells beyond the end
    electrodes, so the line is built from them: along_m is the station inside the electrode spread
    and continues beyond it. Its chargeable and weakly chargeable thresholds are the ones its
    class section records (``section_products.chargeable_threshold`` and ``weakly_chargeable``);
    a section that records neither is refused (ValueError), since no other rule may stand in for
    them. ``read_stations`` reads a GeoPackage layer (the located stations, when the section's IP
    run wrote them). The DOI level is the one the section's run recorded, or ``doi_level`` for a
    section that records none. The cells the calculation sets aside, outside the electrode span
    of the readings its chargeability fit used or held at a bound its fits record, are set aside
    by the calculation's own rules (``section_cells``) and painted into the model
    (``IPModel.SET_ASIDE``); a section written without its fitted readings takes its located
    stations' span, else its cells'.
    """

    import json

    from mining_pipeline.core.interpretation.section_cells import (
        BOUND_RULES,
        OUTSIDE_SPAN,
        base_bounds,
        read_electrode_span,
        set_aside,
    )
    from mining_pipeline.core.ip.model_support import recorded_doi_threshold

    cells = pd.read_parquet(path, columns=["line_id", "along_m", "easting", "northing", "in_core"])
    cells = cells[cells.in_core.astype(bool)]
    geometry = (
        cells.groupby("along_m")[["easting", "northing"]]
        .mean()
        .reset_index()
        .rename(columns={"along_m": "station_m"})
    )
    line = StationLine(geometry)
    model = IPModel(path, line, ground, lateral_m)
    meta_path = path.with_name(path.name.replace("_Model_v01.parquet", "_Metadata_v01.json"))
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    classes = meta.get("class_section") or {}
    chargeable = num(classes.get("chargeable_threshold_mv_v"))
    weak = num(classes.get("weakly_chargeable_threshold_mv_v"))
    if not (np.isfinite(chargeable) and np.isfinite(weak)):
        raise ValueError(
            f"{path.name}: the section records no chargeable and weakly chargeable thresholds "
            "(its class section), so the drill calculation cannot read it; run its IP "
            "processing again"
        )
    line_id = str(cells.line_id.iloc[0])
    stations = None
    support = next(iter(sorted(path.parents[2].glob("*IP_Line_Support_v01.gpkg"))), None)
    if support is not None:
        stations = read_stations(support, "ip_station")
        stations = stations[stations.line_id.astype(str) == line_id].sort_values("station_m")
    data = path.with_name(path.name.replace("_Model_v01.parquet", "_Data_v01.parquet"))
    if data.is_file():
        span = read_electrode_span(path)
    elif stations is not None and len(stations):
        span = (float(stations.station_m.min()), float(stations.station_m.max()))
    else:
        span = (float(line.s.min()), float(line.s.max()))
    parts = path.parts
    bounds = base_bounds(meta)
    aside = set_aside(model.cells, span, bounds)
    model.paint(IPModel.SET_ASIDE[0], aside.by_rule[OUTSIDE_SPAN])
    model.paint(
        IPModel.SET_ASIDE[1], np.logical_or.reduce([aside.by_rule[rule] for rule, _ in BOUND_RULES])
    )
    return IPLine(
        line_id=line_id,
        path=path,
        model=model,
        line=line,
        chargeable=chargeable,
        weak=weak,
        stations=stations,
        run=parts[parts.index("runs") + 1] if "runs" in parts else path.parent.name,
        electrode_from=float(span[0]),
        electrode_to=float(span[1]),
        bounds=bounds,
        doi_threshold=recorded_doi_threshold(meta) or doi_level,
        set_aside=aside,
    )


def ip_columns(lines: list[IPLine], lateral_m: float, e, n):
    """Per column: the nearest IP line whose lateral support reaches it (-1 if none), its station
    and offset."""

    e, n = np.atleast_1d(np.asarray(e, float)), np.atleast_1d(np.asarray(n, float))
    pick = np.full(e.shape, -1)
    station, offset = np.full(e.shape, np.nan), np.full(e.shape, np.inf)
    for k, line in enumerate(lines):
        s, o = line.line.project(e, n)
        better = (np.abs(o) <= lateral_m) & (np.abs(o) < np.abs(offset))
        pick[better], station[better], offset[better] = k, s[better], o[better]
    return pick, station, offset


def within_spread(lines: list[IPLine], pick, station) -> np.ndarray:
    """Which columns their picked line (:func:`ip_columns`) reads inside its electrode spread,
    the only stretch of a section the drill calculation reads."""

    pick, station = np.asarray(pick), np.asarray(station, float)
    inside = np.zeros(pick.shape, bool)
    for k, line in enumerate(lines):
        own = pick == k
        inside[own] = (station[own] >= line.electrode_from) & (station[own] <= line.electrode_to)
    return inside


def ip_sample(
    lines: list[IPLine], pick, station, offset, z, *, up_to_ground: bool = False
) -> dict[str, np.ndarray]:
    """Every field of each point's picked line (:func:`ip_columns`) in the cell holding it;
    ``up_to_ground`` reads a point above its column's uppermost cell in that cell
    (``IPModel.sample``)."""

    z = np.asarray(z, float)
    out = {name: np.full(z.shape, np.nan) for name in (*IPModel.FIELDS, *IPModel.SET_ASIDE)}
    for k, line in enumerate(lines):
        cols = pick == k
        if not cols.any():
            continue
        shift = line.model.shift(station[cols])
        for name in out:
            out[name][..., cols] = line.model.sample(
                name, station[cols], z[..., cols], offset[cols], shift, up_to_ground=up_to_ground
            )
    return out


def sample_cells(
    paths: list[Path],
    requests: dict[str, np.ndarray],
    fields: dict[str, tuple[str, ...]],
    *,
    required: tuple[str, ...] = (),
    per_model: Callable[[dict[str, np.ndarray]], float] | None = None,
    cells: bool = False,
) -> dict[str, dict]:
    """Every field of ``fields`` at every requested point of the cell models at ``paths``, loading
    each model once, with the index of the model that gave each point (``model``, -1 where none
    reaches it).

    A field is read under the first of its names a model holds, and is NaN where the model holds
    none; a model holding none of a ``required`` field's names is refused. Where several models
    reach a point the one with the smallest cell there keeps it, so a walking survey's fine core
    wins over an airborne block's coarser cells, as in the drill calculation's magnetics source.
    ``per_model``, given each model's whole fields, says one number of it while it is loaded; the
    numbers are returned with every request's values under ``"per_model"``, in model order.
    With ``cells``, each request also gives the number of the cell holding each point in the
    model that gave it (``cell``, -1 where none) and, by model, the cells around the points it
    gave, with their extents and every field's value (``around``,
    ``core.spatial.model_cells.cells_around``), which a drawing that interpolates between the
    cells' centres in three dimensions needs; the values read are the same either way.
    """

    import pyvista as pv

    out = {
        k: {
            **{name: np.full(len(p), np.nan) for name in fields},
            "size": np.full(len(p), np.inf),
            "model": np.full(len(p), -1),
            **({"cell": np.full(len(p), -1), "around": {}} if cells else {}),
        }
        for k, p in requests.items()
    }
    numbers: list[float] = []
    for index, path in enumerate(paths):
        mesh = pv.read(path)
        values = {}
        for name, candidates in fields.items():
            held = next((c for c in candidates if c in mesh.cell_data), None)
            if held is None and name in required:
                raise KeyError(f"{path} holds none of {list(candidates)}")
            values[name] = (
                np.asarray(mesh.cell_data[held], float) if held else np.full(mesh.n_cells, np.nan)
            )
        if per_model is not None:
            numbers.append(per_model(values))
        size = cell_volumes(mesh)
        boxes = cell_boxes(mesh) if cells else None
        for k, points in requests.items():
            if not len(points):
                continue
            ids = np.asarray(mesh.find_containing_cell(np.asarray(points, float)))
            hit = ids >= 0
            better = np.zeros(len(points), bool)
            better[hit] = size[ids[hit]] < out[k]["size"][hit]
            for name in fields:
                out[k][name][better] = values[name][ids[better]]
            out[k]["size"][better] = size[ids[better]]
            out[k]["model"][better] = index
            if boxes is not None:
                out[k]["cell"][better] = ids[better]
                if better.any():
                    out[k]["around"][index] = cells_around(
                        mesh, values, np.asarray(points, float)[better], boxes
                    )
        del mesh
    for result in out.values():
        result["per_model"] = np.asarray(numbers, float)
    return out


def sample_magnetics(
    paths: list[Path],
    requests: dict[str, np.ndarray],
    *,
    kind: str = "scalar",
    cells: bool = False,
) -> dict[str, dict]:
    """Each requested point's value of the ``kind`` of magnetic model at ``paths``
    (:data:`MAGNETIC_FIELDS`, under ``chi``, in SI) and its own DOI index (``doi``)
    (:func:`sample_cells`, with each point's ``cell`` and its ``centre`` where ``cells``); every
    model must hold a DOI index."""

    return sample_cells(
        paths,
        requests,
        {"chi": (MAGNETIC_FIELDS[kind],), "doi": MAGNETIC_DOI_FIELDS},
        required=("chi", "doi"),
        cells=cells,
    )


#: The cell field each kind of magnetic model is read from, as the magnetics run writes it: the
#: scalar model's susceptibility and the MVI model's magnetisation amplitude (the length of its
#: magnetisation vector in units of the inducing field, its effective susceptibility), both SI.
MAGNETIC_FIELDS = {"scalar": "susceptibility_si", "mvi": "magnetization_amplitude_si"}
#: A magnetic model's DOI index: the sensitivity index where the run wrote one, else the reference
#: pair's.
MAGNETIC_DOI_FIELDS = ("sensitivity_doi_index", "doi_index")


def magnetic_doi_field(mesh) -> str:
    return next((name for name in MAGNETIC_DOI_FIELDS if name in mesh.cell_data), "doi_index")


def cell_volumes(mesh) -> np.ndarray:
    sizes = mesh.compute_cell_sizes(length=False, area=False, volume=True)
    return np.asarray(sizes.cell_data["Volume"], float)
