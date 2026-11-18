"""Structural evidence read off the geological models' modelled faults, in 3-D, per model.

The geology stage's faults (``core.geology.fault_model``) are planes through their mapped traces
at each model's drawn dip, confined to an ellipse in the plane. Four kinds of site are read off
them, each a declared feature with its own reliability (a judgement, stated with the
specification), and none unless declared:

- ``fault_intersection``: where two modelled faults meet below ground. Fault intersections
  hold the densest fracture meshes and so the most permeable paths for hydrothermal fluid
  (Cox, Knackstedt and Braun 2001, Reviews in Economic Geology 14, 1-24).
- ``fault_bend``: the part of a fault below a piece of its trace that turns at least
  ``bend_threshold_deg`` from the fault's own trend, a site that opens under one sense of slip
  (a dilational jog or bend; Sibson 1987, Geology 15, 701-704). No slip sense is mapped, so a
  bend is a candidate under one sense only, as the geology package says of the mapped bends.
- ``fault_near_intrusion``: the part of a fault within ``distance_m`` of an intrusive contact
  of the same model, the path an intrusion's fluids would take out of it (judgement after Cox
  et al. 2001).
- ``intrusive_contact``: the intrusive contacts themselves. The geology source already scores
  ground near the host's contact (``geology.host_contact_distance_m``), so declaring both counts
  that contact twice unless they are declared dependent.

Each site is sampled every ``spacing_m`` on its plane and each sample becomes a zone of the
structural source (``target_sources.structural_source``), lying in that plane, existing only in
its own model's option and committing its feature's reliability. The source's options are the
geological models (one block per reach), and it follows the geology source
(``SourceModel.follows``), so a realisation reads the faults and intrusions of the same model
the host-rock source reads.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.interpretation.target_model import SourceModel
from mining_pipeline.core.interpretation.target_sources import CrushZone, structural_source
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

__all__ = [
    "FEATURES",
    "FaultPlane",
    "fault_lines_at_depth",
    "feature_zones",
    "modelled_structure_source",
]

FEATURES = ("fault_intersection", "fault_bend", "fault_near_intrusion", "intrusive_contact")
#: Defaults of each feature's own settings and their bases.
FEATURE_DEFAULTS: dict[str, dict[str, Any]] = {
    "fault_bend": {
        "bend_threshold_deg": 15.0,
        "piece_m": 100.0,
        "minimum_fault_length_m": 300.0,
        "basis": "As the geology package reads mapped bends (structural_analysis): faults at "
        "least 300 m long cut into 100 m pieces, a piece turned 15 degrees or more from the "
        "fault's length-weighted trend being a bend.",
    },
    "fault_near_intrusion": {
        "distance_m": 100.0,
        "basis": "Judgement: within four 25 m grid cells of an intrusive contact.",
    },
}
FEATURE_COLUMNS = (
    "feature", "model", "field", "faults", "easting", "northing", "elevation_m",
    "dip_direction_deg", "dip_deg", "weight",
)  # fmt: skip


@dataclass(frozen=True)
class FaultPlane:
    """One modelled fault in one model: its trace, attitude and the ellipse its offset is
    confined to, the plane through the trace's middle at the ground."""

    fault_id: str
    trace: Any
    dip_deg: float
    dip_direction_deg: float
    centre: np.ndarray
    strike_radius_m: float
    dip_radius_m: float
    strike_deg: float = 0.0

    @property
    def normal(self) -> np.ndarray:
        a, d = math.radians(self.dip_direction_deg), math.radians(self.dip_deg)
        return np.array([math.sin(d) * math.sin(a), math.sin(d) * math.cos(a), math.cos(d)])

    @property
    def along(self) -> np.ndarray:
        a = math.radians(self.dip_direction_deg - 90.0)
        return np.array([math.sin(a), math.cos(a), 0.0])

    def frame(self, points) -> tuple[np.ndarray, np.ndarray]:
        """Coordinates of ``points`` along strike and down dip from the centre, in the plane."""

        offset = np.asarray(points, dtype=float).reshape(-1, 3) - self.centre
        return offset @ self.along, offset @ self._down_unit()

    def _down_unit(self) -> np.ndarray:
        down = np.cross(self.along, self.normal)
        return down if down[2] <= 0 else -down

    def inside(self, points) -> np.ndarray:
        """Which points lie on the fault's ellipse below its centre."""

        u, v = self.frame(points)
        return (v >= 0) & ((u / self.strike_radius_m) ** 2 + (v / self.dip_radius_m) ** 2 <= 1.0)

    def samples(self, spacing: float, strip: tuple[float, float] | None = None) -> np.ndarray:
        """Points on the plane every ``spacing`` metres within the ellipse below its centre, or
        within the strip of along-strike coordinates ``strip``."""

        a, b = self.strike_radius_m, self.dip_radius_m
        low, high = strip if strip is not None else (-a, a)
        us = np.arange(max(low, -a) + spacing / 2, min(high, a), spacing)
        down = self._down_unit()
        points = []
        for u in us:
            depth = b * math.sqrt(max(0.0, 1.0 - (u / a) ** 2))
            for v in np.arange(spacing / 2, depth, spacing):
                points.append(self.centre + u * self.along + v * down)
        return np.asarray(points, dtype=float).reshape(-1, 3)


def fault_planes(table: pd.DataFrame, field_name: str, terrain) -> list[FaultPlane]:
    """The faults of one model (``field``) of the geology stage's fault table."""

    from shapely import wkt

    rows = table[table["field"] == field_name]
    out = []
    for row in rows.to_dict("records"):
        x, y = float(row["centre_easting"]), float(row["centre_northing"])
        z = float(np.asarray(terrain([x], [y]), dtype=float)[0])
        out.append(
            FaultPlane(
                str(row["fault_id"]),
                wkt.loads(str(row["trace_wkt"])),
                float(row["dip_deg"]),
                float(row["dip_direction_deg"]),
                np.array([x, y, z]),
                float(row["strike_radius_m"]),
                float(row["dip_radius_m"]),
                float(row["strike_deg"]),
            )
        )
    return out


def intersections(
    planes: Sequence[FaultPlane], spacing: float
) -> list[tuple[str, np.ndarray, list]]:
    """Points every ``spacing`` metres along the line where each pair of faults meets inside
    both their ellipses: ``(label, points, [plane, plane])`` per pair that meets."""

    out = []
    for i, first in enumerate(planes):
        for second in planes[i + 1 :]:
            direction = np.cross(first.normal, second.normal)
            if np.linalg.norm(direction) < 1e-6:
                continue
            direction /= np.linalg.norm(direction)
            # The point of the line nearest the first centre: on both planes, least squares.
            matrix = np.vstack([first.normal, second.normal, direction])
            rhs = np.array(
                [
                    first.normal @ first.centre,
                    second.normal @ second.centre,
                    direction @ first.centre,
                ]
            )
            origin = np.linalg.solve(matrix, rhs)
            reach = first.strike_radius_m + second.strike_radius_m + first.dip_radius_m
            steps = np.arange(-reach, reach + spacing, spacing / 4)
            line = origin + steps[:, None] * direction
            on = first.inside(line) & second.inside(line)
            if on.sum() < 2:
                continue
            kept = line[on]
            length = float(np.linalg.norm(kept[-1] - kept[0]))
            count = max(1, int(round(length / spacing)))
            marks = (np.arange(count) + 0.5) / count
            points = kept[0] + marks[:, None] * (kept[-1] - kept[0])
            out.append((f"{first.fault_id} x {second.fault_id}", points, [first, second]))
    return out


def fault_lines_at_depth(table: pd.DataFrame, depth_m: float) -> pd.DataFrame:
    """Where each model's faults lie ``depth_m`` below the ground of their trace: the trace moved
    ``depth_m / tan(dip)`` towards its dip direction, kept where the fault's ellipse reaches that
    deep. One row per model and fault (``field``, ``fault_id``, ``geometry``)."""

    from shapely import affinity, wkt
    from shapely.geometry import Polygon

    rows = []
    for row in table.to_dict("records"):
        dip = math.radians(float(row["dip_deg"]))
        down = depth_m / math.sin(dip)
        a, b = float(row["strike_radius_m"]), float(row["dip_radius_m"])
        if down >= b:
            continue
        reach = a * math.sqrt(1.0 - (down / b) ** 2)
        shift = depth_m / math.tan(dip) if dip < math.radians(89.999) else 0.0
        azimuth = math.radians(float(row["dip_direction_deg"]))
        moved = affinity.translate(
            wkt.loads(str(row["trace_wkt"])), shift * math.sin(azimuth), shift * math.cos(azimuth)
        )
        strike = math.radians(float(row["dip_direction_deg"]) - 90.0)
        along = np.array([math.sin(strike), math.cos(strike)])
        across = np.array([along[1], -along[0]])
        centre = np.array([float(row["centre_easting"]), float(row["centre_northing"])])
        centre = centre + shift * np.array([math.sin(azimuth), math.cos(azimuth)])
        far = 10.0 * (a + b + depth_m)
        strip = Polygon(
            [
                tuple(centre + sa * reach * along + sb * far * across)
                for sa, sb in ((-1, -1), (1, -1), (1, 1), (-1, 1))
            ]
        )
        kept = moved.intersection(strip)
        if not kept.is_empty:
            rows.append({"field": row["field"], "fault_id": row["fault_id"], "geometry": kept})
    return pd.DataFrame(rows, columns=["field", "fault_id", "geometry"])


def bends(planes: Sequence[FaultPlane], spacing: float, settings: dict[str, Any]):
    """Points on each fault below the pieces of its trace that turn from its trend."""

    from mining_pipeline.core.geology import orientation_statistics as stats

    out = []
    for plane in planes:
        line = plane.trace
        if line.length < float(settings["minimum_fault_length_m"]):
            continue
        piece = float(settings["piece_m"])
        count = max(1, int(round(line.length / piece)))
        marks = np.linspace(0.0, line.length, count + 1)
        for a, b in zip(marks[:-1], marks[1:], strict=True):
            start, end = line.interpolate(a), line.interpolate(b)
            strike = math.degrees(math.atan2(end.x - start.x, end.y - start.y)) % 180.0
            turn = float(stats.signed_axial_difference(strike, plane.strike_deg))
            if abs(turn) < float(settings["bend_threshold_deg"]):
                continue
            ends = np.array([[start.x, start.y, plane.centre[2]], [end.x, end.y, plane.centre[2]]])
            u, _ = plane.frame(ends)
            points = plane.samples(spacing, (float(u.min()), float(u.max())))
            if len(points):
                sense = "dextral" if turn > 0 else "sinistral"
                out.append((f"{plane.fault_id} bend opening under {sense} slip", points, [plane]))
    return out


def _intrusive_contact(classes, shape, intrusive: Sequence[int], cover: Sequence[int]):
    """Cells on an intrusive contact of one model's classes (nx, ny, nz order) and each one's
    outward normal from the intrusion's indicator. Cover is not a contact: an intrusion runs on
    under it."""

    from mining_pipeline.core.geology.geological_model import contact_cells

    grid = np.asarray(classes).reshape(shape)
    known = (grid >= 0) & ~np.isin(grid, list(cover))
    on = contact_cells(grid, known, intrusive) & np.isin(grid, list(intrusive))
    indicator = np.isin(grid, list(intrusive)).astype(float)
    gradient = np.stack(np.gradient(indicator), axis=-1)
    return on, -gradient


def feature_zones(
    features: dict[str, dict[str, Any]],
    planes_by_model: Sequence[Sequence[FaultPlane]],
    classes: np.ndarray,
    grid: VoxelGrid,
    *,
    intrusive: Sequence[int],
    cover: Sequence[int] = (),
    terrain,
    spacing: float,
    position_sd_m: float,
    fields: Sequence[str],
) -> tuple[list[CrushZone], pd.DataFrame]:
    """The declared features of every model as zones of the structural source, and a table of
    every sampled point."""

    from scipy.spatial import KDTree

    from mining_pipeline.core.geology import orientation_statistics as stats

    zones: list[CrushZone] = []
    rows: list[dict[str, Any]] = []
    centres = np.column_stack(
        [axis.ravel() for axis in np.meshgrid(*grid.centres(), indexing="ij")]
    )

    def add(feature: str, model: int, label: str, points, normal, weight: float) -> None:
        points = np.asarray(points, dtype=float).reshape(-1, 3)
        if not len(points):
            return
        ground = np.asarray(terrain(points[:, 0], points[:, 1]), dtype=float)
        points = points[np.isfinite(ground) & (points[:, 2] < ground)]
        normals = (
            np.broadcast_to(np.asarray(normal, dtype=float), (len(points), 3))
            if np.ndim(normal) == 1
            else np.asarray(normal)[: len(points)]
        )
        for point, n in zip(points, normals, strict=True):
            n = n / np.linalg.norm(n)
            up = n if n[2] >= 0 else -n
            direction, dip = stats.plane_from_pole(up)
            along = np.array(
                [
                    math.sin(math.radians(direction - 90.0)),
                    math.cos(math.radians(direction - 90.0)),
                    0.0,
                ]
            )
            half = spacing / 2.0
            zones.append(
                CrushZone(
                    np.vstack([point - half * along, point + half * along]),
                    np.array([0.0, spacing]),
                    position_sd_m,
                    f"{feature}: {label} (model {fields[model]})",
                    True,
                    float(direction),
                    float(dip),
                    weight=weight,
                    scenario=model,
                )
            )
            rows.append(
                {
                    "feature": feature, "model": model, "field": fields[model], "faults": label,
                    "easting": point[0], "northing": point[1], "elevation_m": point[2],
                    "dip_direction_deg": direction, "dip_deg": dip, "weight": weight,
                }
            )  # fmt: skip

    for model, planes in enumerate(planes_by_model):
        if "fault_intersection" in features:
            weight = float(features["fault_intersection"]["reliability"])
            for label, points, pair in intersections(planes, spacing):
                for plane in pair:
                    add("fault_intersection", model, label, points, plane.normal, weight)
        if "fault_bend" in features:
            settings = features["fault_bend"]
            for label, points, (plane,) in bends(planes, spacing, settings):
                add(
                    "fault_bend", model, label, points, plane.normal, float(settings["reliability"])
                )
        wants_contact = {"fault_near_intrusion", "intrusive_contact"} & set(features)
        if not wants_contact:
            continue
        on, outward = _intrusive_contact(classes[model], grid.shape, intrusive, cover)
        flat = np.flatnonzero(on.ravel())
        if "fault_near_intrusion" in features and len(flat):
            settings = features["fault_near_intrusion"]
            tree = KDTree(centres[flat])
            for plane in planes:
                points = plane.samples(spacing)
                if not len(points):
                    continue
                near = tree.query(points, distance_upper_bound=float(settings["distance_m"]))[0]
                chosen = points[np.isfinite(near)]
                add(
                    "fault_near_intrusion",
                    model,
                    f"{plane.fault_id} near an intrusive contact",
                    chosen,
                    plane.normal,
                    float(settings["reliability"]),
                )
        if "intrusive_contact" in features and len(flat):
            step = max(1, int(round(spacing / grid.cell)))
            index = np.argwhere(on)
            index = index[(index % step == 0).all(axis=1)]
            if len(index):
                normals = outward[index[:, 0], index[:, 1], index[:, 2]]
                keep = np.linalg.norm(normals, axis=1) > 0
                flat_index = np.ravel_multi_index(tuple(index[keep].T), grid.shape)
                add(
                    "intrusive_contact",
                    model,
                    "intrusive contact",
                    centres[flat_index],
                    normals[keep],
                    float(features["intrusive_contact"]["reliability"]),
                )
    return zones, pd.DataFrame(rows, columns=list(FEATURE_COLUMNS))


@dataclass
class ModelledStructure:
    """The source, the table of its sampled sites and what was read, for the run's records."""

    source: SourceModel | None
    table: pd.DataFrame
    record: dict[str, Any] = field(default_factory=dict)


def modelled_structure_source(
    spec: dict[str, Any],
    geology: dict[str, Any],
    grid: VoxelGrid,
    *,
    class_names: Sequence[str],
    terrain,
    seed: int,
) -> ModelledStructure:
    """``targets.sources.modelled_structure``: its declared ``features`` (each with its
    ``reliability`` and ``basis``, and its own settings over :data:`FEATURE_DEFAULTS`),
    ``reach_m`` (how far each site's support runs along its plane, competing options),
    ``minimum_half_width_m``, ``position_sd_m`` (the mapped trace's position uncertainty),
    ``intrusive_classes`` (the rock classes that are intrusions), ``cover_classes`` (``cover``
    by default) and ``spacing_m`` (two grid cells by default)."""

    declared = dict(spec.get("features") or {})
    unknown = sorted(set(declared) - set(FEATURES))
    if unknown or not declared:
        raise ValueError(
            f"targets.sources.modelled_structure.features must name some of {FEATURES}"
            + (f", not {unknown}" if unknown else "")
        )
    features = {
        name: {**FEATURE_DEFAULTS.get(name, {}), **value} for name, value in declared.items()
    }
    for name, value in features.items():
        if "reliability" not in value or not 0.0 <= float(value["reliability"]) < 1.0:
            raise ValueError(f"modelled_structure feature {name} needs a reliability in [0, 1)")
    faults = geology.get("faults")
    if faults is None or not len(faults):
        raise ValueError(
            "targets.sources.modelled_structure reads the geology stage's modelled faults; "
            "declare geology.faults"
        )
    fields = list(geology.get("fields") or [])
    if not fields:
        fields = [f for f in dict.fromkeys(faults["field"]) if f != "unit_index"]
    classes = np.asarray(geology["classes"])
    if len(fields) != len(classes):
        raise ValueError("the fault table and the geological models do not match")
    intrusive_names = list(spec.get("intrusive_classes", []))
    missing = sorted(set(intrusive_names) - set(class_names))
    if missing:
        raise ValueError(f"modelled_structure.intrusive_classes names no class: {missing}")
    if ({"fault_near_intrusion", "intrusive_contact"} & set(features)) and not intrusive_names:
        raise ValueError("modelled_structure needs intrusive_classes for intrusion features")
    intrusive = [class_names.index(name) for name in intrusive_names]
    cover = [
        i for i, name in enumerate(class_names) if name in spec.get("cover_classes", ["cover"])
    ]
    spacing = float(spec.get("spacing_m", 2.0 * grid.cell))
    planes = [fault_planes(faults, name, terrain) for name in fields]
    zones, table = feature_zones(
        features,
        planes,
        classes,
        grid,
        intrusive=intrusive,
        cover=cover,
        terrain=terrain,
        spacing=spacing,
        position_sd_m=float(spec["position_sd_m"]),
        fields=fields,
    )
    record = {
        "features": {
            name: {**value, "sites": int((table["feature"] == name).sum())}
            for name, value in features.items()
        },
        "models": len(fields),
        "spacing_m": spacing,
        "reach_m": [float(v) for v in spec["reach_m"]],
        "basis": spec.get("basis", ""),
    }
    if not zones:
        return ModelledStructure(None, table, record)
    source = structural_source(
        "modelled_structure",
        grid,
        zones,
        attitudes=np.zeros((0, 2)),
        attitude_sd_deg=0.0,
        reach_m=[float(v) for v in spec["reach_m"]],
        draws=len(fields),
        reliability=1.0,
        minimum_half_width_m=float(spec["minimum_half_width_m"]),
        seed=seed,
    )
    source.follows = "geology"
    return ModelledStructure(source, table, record)
