"""Mapped faults as surfaces of the geological model, their unmeasured attitudes drawn as scenarios.

A fault is read from the trace layers of a structure declaration (``core.geology.structures``).
A geologist digitises one fault in several pieces, so pieces whose ends lie within
``join_distance_m`` of each other and whose strikes agree within ``join_angle_deg`` are joined
into one fault, and a fault shorter than ``minimum_length_m`` is not modelled. A fault attitude
measured within ``measured_radius_m`` of the trace, striking within
``measured_strike_tolerance_deg`` of the trace there, is that fault's attitude in every model:
it is data, not an assumption. Every other fault's dip and dip direction are unknown. The base
model takes it vertical, the side being unknown, and each scenario draws the fault's angle from
vertical uniformly over the declared dip range on either side of the trace, stratified across
the scenarios (a Latin hypercube per fault).

The surface is the trace swept down its dip. A mapped fault ends, so its offset is confined to
an ellipse in its plane: centred at the ground on the middle of the trace (the smallest fault
the trace allows, its widest section at the surface), half the trace's extent along strike
times ``tip_extension``, and that divided by the fault's aspect ratio down dip. No offset is
measured, so none is drawn: GemPy solves the offset from the units' contacts on both sides
(``gempy_solve``).
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.geology import orientation_statistics as stats
from mining_pipeline.core.geology.gempy_solve import FaultSurface

__all__ = [
    "FAULT_BASES",
    "Fault",
    "FaultAttitude",
    "FaultSettings",
    "fault_attitudes",
    "fault_surface",
    "join_faults",
    "read_faults",
]

MEASURED = "measured"
ASSUMED = "assumed"


@dataclass(frozen=True)
class FaultSettings:
    """How mapped faults become surfaces; every default's basis is in :data:`FAULT_BASES`."""

    traces: tuple[str, ...] | None = None
    join_distance_m: float = 25.0
    join_angle_deg: float = 30.0
    minimum_length_m: float = 100.0
    measured_radius_m: float = 100.0
    measured_strike_tolerance_deg: float = 30.0
    dip_range_deg: tuple[float, float] = (45.0, 90.0)
    aspect_ratio: float = 2.15
    aspect_ratio_range: tuple[float, float] = (0.5, 3.5)
    tip_extension: float = 1.0
    contact_distance_m: float = 25.0
    point_spacing_m: float = 50.0
    basis: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        low, high = self.dip_range_deg
        if not 0.0 < low <= high <= 90.0:
            raise ValueError("geology.faults.dip_range_deg must lie within (0, 90], low first")
        a, b = self.aspect_ratio_range
        if not 0.0 < a <= b or self.aspect_ratio <= 0:
            raise ValueError("fault aspect ratios must be positive, the range low first")
        positive = (
            self.join_distance_m,
            self.minimum_length_m,
            self.measured_radius_m,
            self.tip_extension,
            self.point_spacing_m,
        )
        if any(not math.isfinite(v) or v <= 0 for v in positive):
            raise ValueError("fault distances, lengths and the tip extension must be positive")
        if self.contact_distance_m < 0:
            raise ValueError("geology.faults.contact_distance_m must be nonnegative")

    @classmethod
    def from_spec(cls, spec: dict[str, Any]) -> FaultSettings:
        values = dict(spec)
        for key in ("dip_range_deg", "aspect_ratio_range"):
            if key in values:
                values[key] = tuple(float(v) for v in values[key])
        if values.get("traces") is not None:
            values["traces"] = tuple(str(v) for v in values["traces"])
        return cls(**values)

    def record(self) -> dict[str, Any]:
        values = asdict(self)
        values["bases"] = {key: FAULT_BASES[key] for key in FAULT_BASES}
        return values


FAULT_BASES = {
    "traces": "The declaration's trace layers whose lines are read as faults; left out, every "
    "trace typed fault.",
    "join_distance_m": "Judgement: a fault digitised in pieces leaves gaps of a few tens of "
    "metres between them (about 20 m on the Altan Jim map); 25 m is under one 50 m model cell.",
    "join_angle_deg": "Judgement: pieces of one fault strike alike; 30 degrees keeps a crossing "
    "fault, which meets at a larger angle, a fault of its own.",
    "minimum_length_m": "Judgement: a fault shorter than two 50 m model cells cannot offset "
    "anything the model resolves, as a map unit under the resolvable area cannot shape it.",
    "measured_radius_m": "Judgement: a fault attitude within two model cells of a trace was "
    "measured on that fault; farther away it may be another.",
    "measured_strike_tolerance_deg": "Judgement: an attitude whose strike is more than 30 "
    "degrees from the trace there is not that fault's plane.",
    "dip_range_deg": "Unmeasured dips drawn uniformly over 45-90 degrees on either side of the "
    "trace. Anderson (1951, The Dynamics of Faulting, 2nd ed., Oliver and Boyd) puts normal "
    "faults near 60 degrees and strike-slip faults vertical; the three faults measured on the "
    "Nudengiin Khar licence in 2026 dip 45, 50 and 70 degrees. Reverse faults near 30 degrees "
    "are left out: the mapped traces run straight across the relief, which a gently dipping "
    "fault would not (judgement).",
    "aspect_ratio": "The base model's ratio of a fault's extent along strike to its extent down "
    "dip: 2.15, the mean of isolated faults (Nicol, Watterson, Walsh and Childs 1996, Journal "
    "of Structural Geology 18, 235-248).",
    "aspect_ratio_range": "Each scenario draws the ratio log-uniformly over 0.5-3.5, the range "
    "of the 54 earthquake slip surfaces Nicol et al. (1996) compiled; faults that reach the "
    "surface ranged 0.5-8.4 there.",
    "tip_extension": "Judgement: the offset fades to zero at the mapped tips (1.0); the map's "
    "tips are where the fault was last seen, so a larger value continues it under cover.",
    "contact_distance_m": "Judgement: a mapped contact within half a 50 m model cell of a fault "
    "trace runs along the fault, so its orientation is the fault's in each model.",
    "point_spacing_m": "Judgement: the trace is sampled every 50 m, one model cell, for the "
    "fault's surface points and orientations.",
}


@dataclass(frozen=True)
class Fault:
    """A joined mapped fault: its trace (one line, ordered along strike), length-weighted axial
    strike, the trace pieces it was joined from and, where measured, its attitude."""

    fault_id: str
    line: Any
    strike_deg: float
    pieces: tuple[str, ...]
    measured: tuple[float, float] | None = None
    measurement_ids: tuple[str, ...] = ()

    @property
    def length_m(self) -> float:
        return float(self.line.length)

    def extent_along_strike(self) -> tuple[np.ndarray, float]:
        """The middle of the trace's extent along its strike (x, y) and half that extent."""

        coords = np.asarray(self.line.coords, dtype=float)[:, :2]
        direction = np.array(
            [math.sin(math.radians(self.strike_deg)), math.cos(math.radians(self.strike_deg))]
        )
        along = coords @ direction
        middle = 0.5 * (along.min() + along.max())
        centroid = coords.mean(axis=0)
        centre = centroid + (middle - centroid @ direction) * direction
        return centre, 0.5 * float(along.max() - along.min())


@dataclass(frozen=True)
class FaultAttitude:
    """One fault's attitude and finite extent in one model."""

    fault_id: str
    dip_deg: float
    dip_direction_deg: float
    aspect_ratio: float
    kind: str


def _chord_strike(line) -> float:
    (x0, y0), (x1, y1) = np.asarray(line.coords, dtype=float)[[0, -1], :2]
    return math.degrees(math.atan2(x1 - x0, y1 - y0)) % 180.0


def _segments_strike(line) -> float:
    coords = np.asarray(line.coords, dtype=float)[:, :2]
    steps = np.diff(coords, axis=0)
    lengths = np.hypot(steps[:, 0], steps[:, 1])
    keep = lengths > 0
    strikes = np.degrees(np.arctan2(steps[keep, 0], steps[keep, 1])) % 180.0
    return stats.axial_mean(strikes, lengths[keep])[0]


def join_faults(lines: Sequence[tuple[str, Any]], settings: FaultSettings) -> list[Fault]:
    """The mapped fault pieces ``(label, LineString)`` joined into faults, longest first.

    Two pieces are one fault where an end of one lies within ``join_distance_m`` of an end of
    the other and their chords strike within ``join_angle_deg``; joining is transitive. The
    joined trace orders the pieces along the group's strike and bridges each gap straight.
    """

    from shapely.geometry import LineString

    pieces = [(label, line) for label, line in lines if line.length > 0]
    parent = list(range(len(pieces)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    ends = [np.asarray(line.coords, dtype=float)[[0, -1], :2] for _, line in pieces]
    strikes = [_chord_strike(line) for _, line in pieces]
    for i in range(len(pieces)):
        for j in range(i + 1, len(pieces)):
            gap = np.min(np.linalg.norm(ends[i][:, None, :] - ends[j][None, :, :], axis=2))
            turn = abs(float(stats.signed_axial_difference(strikes[i], strikes[j])))
            if gap <= settings.join_distance_m and turn <= settings.join_angle_deg:
                parent[root(i)] = root(j)
    groups: dict[int, list[int]] = {}
    for i in range(len(pieces)):
        groups.setdefault(root(i), []).append(i)
    joined = []
    for members in groups.values():
        lengths = [pieces[i][1].length for i in members]
        trend = stats.axial_mean([strikes[i] for i in members], lengths)[0]
        direction = np.array([math.sin(math.radians(trend)), math.cos(math.radians(trend))])
        ordered = sorted(members, key=lambda i: float(np.mean(ends[i] @ direction)))
        coords: list[tuple[float, float]] = []
        for i in ordered:
            part = np.asarray(pieces[i][1].coords, dtype=float)[:, :2]
            if float(part[-1] @ direction) < float(part[0] @ direction):
                part = part[::-1]
            coords.extend(map(tuple, part))
        line = LineString(coords)
        joined.append((line, tuple(pieces[i][0] for i in ordered)))
    joined.sort(key=lambda item: -item[0].length)
    return [
        Fault(f"F{number:02d}", line, _segments_strike(line), labels)
        for number, (line, labels) in enumerate(joined, start=1)
    ]


def _local_strike(line, distance: float, step: float = 25.0) -> float:
    start = line.interpolate(max(distance - step, 0.0))
    end = line.interpolate(min(distance + step, line.length))
    return math.degrees(math.atan2(end.x - start.x, end.y - start.y)) % 180.0


def attach_measured(faults: list[Fault], measured, settings: FaultSettings) -> list[Fault]:
    """Each fault with the Fisher mean of the fault attitudes measured on or near its trace."""

    from shapely.geometry import Point

    if measured is None or not len(measured):
        return faults
    rows = measured[measured["type"].astype(str) == "fault"]
    out = []
    for fault in faults:
        chosen = []
        for row in rows.itertuples(index=False):
            point = Point(float(row.easting), float(row.northing))
            if fault.line.distance(point) > settings.measured_radius_m:
                continue
            strike = (float(row.dip_direction_deg) - 90.0) % 180.0
            local = _local_strike(fault.line, fault.line.project(point))
            if abs(float(stats.signed_axial_difference(strike, local))) <= (
                settings.measured_strike_tolerance_deg
            ):
                chosen.append(row)
        if chosen:
            poles = stats.pole_vectors(
                [r.dip_direction_deg for r in chosen], [r.dip_deg for r in chosen]
            )
            direction, dip = stats.plane_from_pole(stats.line_vectors(*_mean(poles))[0])
            fault = dataclasses.replace(
                fault,
                measured=(float(direction), float(dip)),
                measurement_ids=tuple(str(r.measurement_id) for r in chosen),
            )
        out.append(fault)
    return out


def _mean(poles) -> tuple[float, float]:
    mean = stats.fisher_mean(poles)
    return mean.trend, mean.plunge


def read_faults(declaration: Path, *, epsg: int, extent, measured, settings: FaultSettings):
    """The joined faults of ``declaration``'s fault traces inside ``extent`` (xmin, ymin, xmax,
    ymax), with their measured attitudes, and notes on what was left out."""

    from shapely.geometry import box

    from mining_pipeline.core.geology import structures

    declaration = Path(declaration)
    traces = structures.read_traces(structures.load(declaration), declaration.parent, epsg).frame
    traces = traces[traces["type"].astype(str) == "fault"]
    if settings.traces is not None:
        unknown = sorted(set(settings.traces) - set(traces["source_title"]))
        if unknown:
            raise ValueError(f"geology.faults.traces names no fault trace layer: {unknown}")
        traces = traces[traces["source_title"].isin(settings.traces)]
    window = box(*extent)
    lines = []
    for row in traces.itertuples(index=False):
        clipped = row.geometry.intersection(window)
        parts = getattr(clipped, "geoms", [clipped])
        for number, part in enumerate(parts):
            if part.geom_type == "LineString" and part.length > 0:
                suffix = f".{number + 1}" if len(parts) > 1 else ""
                lines.append((f"{row.source_title}#{row.source_row}{suffix}", part))
    joined = join_faults(lines, settings)
    kept = [fault for fault in joined if fault.length_m >= settings.minimum_length_m]
    notes = []
    short = len(joined) - len(kept)
    if short:
        notes.append(
            f"{short} mapped fault(s) shorter than {settings.minimum_length_m:g} m inside the "
            "model block are not modelled"
        )
    numbered = [
        dataclasses.replace(fault, fault_id=f"F{number:02d}")
        for number, fault in enumerate(kept, start=1)
    ]
    return attach_measured(numbered, measured, settings), notes


def fault_attitudes(
    faults: Sequence[Fault], settings: FaultSettings, *, count: int, seed: int
) -> tuple[list[FaultAttitude], list[list[FaultAttitude]]]:
    """The base model's attitude of every fault and ``count`` scenarios' draws.

    A measured fault keeps its measured attitude and the base aspect ratio in every model. An
    unmeasured fault is vertical in the base model; each scenario draws its angle from vertical
    uniformly over the dip range on either side (a negative angle dips to the left of the trace
    looking along its strike) and its aspect ratio log-uniformly, both stratified per fault.
    """

    rng = np.random.default_rng(seed)
    low, high = settings.dip_range_deg
    reach = 90.0 - low
    floor = 90.0 - high

    def stratified() -> np.ndarray:
        return (rng.permutation(count) + rng.random(count)) / count

    base: list[FaultAttitude] = []
    drawn: list[list[FaultAttitude]] = [[] for _ in range(count)]
    for fault in faults:
        tilt = stratified()
        ratio = stratified()
        if fault.measured is not None:
            direction, dip = fault.measured
            attitude = FaultAttitude(
                fault.fault_id, dip, direction, settings.aspect_ratio, MEASURED
            )
            base.append(attitude)
            for number in range(count):
                drawn[number].append(attitude)
            continue
        base.append(
            FaultAttitude(
                fault.fault_id,
                90.0,
                (fault.strike_deg + 90.0) % 360.0,
                settings.aspect_ratio,
                ASSUMED,
            )
        )
        a, b = (math.log(v) for v in settings.aspect_ratio_range)
        for number in range(count):
            # Uniform over [-reach, -floor] and [floor, reach], equally either side.
            signed = (2.0 * tilt[number] - 1.0) * (reach - floor)
            signed = signed + math.copysign(floor, signed) if signed else floor
            side = 90.0 if signed >= 0 else -90.0
            drawn[number].append(
                FaultAttitude(
                    fault.fault_id,
                    round(90.0 - abs(signed), 3),
                    round((fault.strike_deg + side) % 360.0, 3),
                    round(math.exp(a + ratio[number] * (b - a)), 4),
                    ASSUMED,
                )
            )
    return base, drawn


def plane_normal(dip_direction_deg: float, dip_deg: float) -> np.ndarray:
    """The upward unit normal of a plane dipping ``dip_deg`` towards ``dip_direction_deg``."""

    a, d = math.radians(dip_direction_deg), math.radians(dip_deg)
    return np.array([math.sin(d) * math.sin(a), math.sin(d) * math.cos(a), math.cos(d)])


def dip_vector(dip_direction_deg: float, dip_deg: float) -> np.ndarray:
    """The unit vector pointing down the dip of the plane."""

    a, d = math.radians(dip_direction_deg), math.radians(dip_deg)
    return np.array([math.cos(d) * math.sin(a), math.cos(d) * math.cos(a), -math.sin(d)])


def fault_surface(
    fault: Fault, attitude: FaultAttitude, settings: FaultSettings, terrain_of
) -> FaultSurface:
    """The fault as GemPy takes it in one model: the trace at the ground and swept down its dip
    to the bottom of its ellipse, each orientation the plane at that point of the trace (its
    local strike, the fault's dip and side), and the ellipse confining its offset."""

    line = fault.line
    count = max(3, int(math.ceil(line.length / settings.point_spacing_m)) + 1)
    marks = np.linspace(0.0, line.length, count)
    xy = np.array([(p.x, p.y) for p in (line.interpolate(m) for m in marks)])
    ground = np.asarray(terrain_of(xy[:, 0], xy[:, 1]), dtype=float)
    finite = np.isfinite(ground)
    if not finite.any():
        raise ValueError(f"fault {fault.fault_id}: the terrain has no elevation on its trace")
    ground = np.where(finite, ground, np.nanmedian(ground))
    trace = np.column_stack((xy, ground))
    centre_xy, half = fault.extent_along_strike()
    strike_radius = half * settings.tip_extension
    dip_radius = strike_radius / attitude.aspect_ratio
    centre_z = float(np.asarray(terrain_of([centre_xy[0]], [centre_xy[1]]), dtype=float)[0])
    if not math.isfinite(centre_z):
        centre_z = float(np.median(ground))
    normals, downs = [], []
    for mark in marks:
        local = _local_strike(line, float(mark))
        # The plane at each point dips to the same side of the trace as the fault as a whole.
        direction = min(
            ((local + 90.0) % 360.0, (local - 90.0) % 360.0),
            key=lambda value: abs((value - attitude.dip_direction_deg + 180.0) % 360.0 - 180.0),
        )
        normals.append(plane_normal(direction, attitude.dip_deg))
        downs.append(dip_vector(direction, attitude.dip_deg))
    normals = np.asarray(normals)
    swept = trace + dip_radius * np.asarray(downs)
    return FaultSurface(
        key=fault.fault_id,
        points=np.vstack((trace, swept)),
        orientation_points=trace,
        normals=normals,
        centre=np.array([centre_xy[0], centre_xy[1], centre_z]),
        normal=plane_normal(attitude.dip_direction_deg, attitude.dip_deg),
        strike_radius_m=float(strike_radius),
        dip_radius_m=float(dip_radius),
    )


def fault_table(faults: Sequence[Fault], base, drawn, fields: Sequence[str]) -> pd.DataFrame:
    """One row per model and fault: the attitude and extent each model took, and how."""

    by_id = {fault.fault_id: fault for fault in faults}
    rows = []
    for field_name, attitudes in (("unit_index", base), *zip(fields, drawn, strict=True)):
        for attitude in attitudes:
            fault = by_id[attitude.fault_id]
            centre, half = fault.extent_along_strike()
            rows.append(
                {
                    "field": field_name,
                    "fault_id": fault.fault_id,
                    "kind": attitude.kind,
                    "dip_deg": attitude.dip_deg,
                    "dip_direction_deg": attitude.dip_direction_deg,
                    "strike_deg": round(fault.strike_deg, 3),
                    "aspect_ratio": attitude.aspect_ratio,
                    "length_m": round(fault.length_m, 1),
                    "centre_easting": round(float(centre[0]), 2),
                    "centre_northing": round(float(centre[1]), 2),
                    "half_extent_m": round(half, 2),
                    "measurements": ", ".join(fault.measurement_ids),
                    "pieces": "; ".join(fault.pieces),
                    "trace_wkt": fault.line.wkt,
                }
            )
    return pd.DataFrame(rows)
