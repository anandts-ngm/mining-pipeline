"""What a trench reads of a drill calculation's realisations, and the grounds it is aimed at.

A trench reads, in each column it crosses, the cells within its reach of the ground: the
uppermost ground cell of the column, which stands for the ground from the surface down, and on
a grid finer than the reach the cells whose top lies within it. What the realisations say of
those cells is a plan layer, one value per column (:class:`TrenchLayer`), and the layer is all a
trench design needs of them, so the designs stage stores it with the run
(:func:`save_trench_inputs`) and a finished run can be trenched again from it without its
targets stage.

The grounds a trench is aimed at (:class:`TrenchGround`) are the target volumes and the near
misses and undecided volumes that reach the ground (:func:`cell_grounds`), the glowing
deposit-hypothesis bodies that come within reach (``body_trenches.body_grounds``, which reads
their cells as :func:`cell_grounds` does) and the shallow ground the declared surface evidence
shares (:func:`shared_grounds`). Nothing here is drawn at random.
"""

from __future__ import annotations

import io
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

__all__ = [
    "DEPOSIT_BODY_GROUND",
    "GROUND_CODES",
    "GROUND_KINDS",
    "NEAR_MISS_GROUND",
    "SHARED_GROUND",
    "TARGET_GROUND",
    "TrenchGround",
    "TrenchLayer",
    "axis_azimuth",
    "cell_grounds",
    "grown_columns",
    "load_trench_inputs",
    "reach_cells",
    "save_trench_inputs",
    "shared_grounds",
]

TARGET_GROUND, NEAR_MISS_GROUND, SHARED_GROUND = "target", "near miss", "shared anomaly"
DEPOSIT_BODY_GROUND = "deposit body"
#: The kinds of ground a trench is aimed at, in the order they are taken.
GROUND_KINDS = (TARGET_GROUND, NEAR_MISS_GROUND, DEPOSIT_BODY_GROUND, SHARED_GROUND)
#: The code a programme trench of each kind carries in its id (``<prefix>-NM01``), so a trench's
#: id says what it tests wherever it is quoted; a target volume's trench is ``<prefix>-01``.
GROUND_CODES = {
    TARGET_GROUND: "",
    NEAR_MISS_GROUND: "NM",
    DEPOSIT_BODY_GROUND: "DB",
    SHARED_GROUND: "SA",
}
#: The format of the stored layer (``Trench_Layer.npz``).
LAYER_FORMAT = "1.0.0"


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


# --------------------------------------------------------------------------- the layer a trench reads


@dataclass(frozen=True)
class TrenchLayer:
    """What a trench reads of the realisations, one value per column that has a cell in reach.

    ``target`` holds, packed one bit per column (bit ``c % 8`` of byte ``c // 8``), whether any
    cell a trench reads in the column is target in each realisation; ``classes`` the loggable
    class each geological model puts in the column's uppermost cell in reach (-1 where none);
    ``persistence`` the weighted share of the realisations in which the column is target;
    ``belief`` and ``support`` (per source, mean target mass less mean mass against) the
    largest among the column's cells in reach; ``top_depth_m`` the depth below the ground of the
    top of its uppermost cell in reach (negative where that cell's top stands above the ground
    at the column's centre).
    """

    origin: np.ndarray
    cell: float
    shape: tuple[int, int, int]
    reach_m: float
    columns: np.ndarray
    target: np.ndarray
    weights: np.ndarray
    groups: np.ndarray
    group_names: tuple[str, ...]
    geology_index: np.ndarray
    classes: np.ndarray
    class_names: tuple[str, ...]
    persistence: np.ndarray
    belief: np.ndarray
    support: dict[str, np.ndarray]
    top_depth_m: np.ndarray

    @property
    def count(self) -> int:
        return int(len(self.weights))

    @property
    def plan_shape(self) -> tuple[int, int]:
        return int(self.shape[0]), int(self.shape[1])

    def centres(self) -> tuple[np.ndarray, np.ndarray]:
        """The plan coordinates of every column's centre."""

        i, j = np.unravel_index(self.columns, self.plan_shape)
        return (
            float(self.origin[0]) + (i + 0.5) * self.cell,
            float(self.origin[1]) + (j + 0.5) * self.cell,
        )

    def lookup(self) -> np.ndarray:
        """For every plan column (i * ny + j), its position in ``columns``, -1 where none."""

        out = np.full(self.plan_shape[0] * self.plan_shape[1], -1)
        out[self.columns] = np.arange(len(self.columns))
        return out

    def targets(self, positions) -> np.ndarray:
        """(realisations, len(positions)) booleans: whether each column is target."""

        positions = np.asarray(positions, int)
        bit = np.left_shift(np.uint8(1), (positions & 7).astype(np.uint8))
        return (self.target[:, positions >> 3] & bit) != 0

    def units(self, positions) -> np.ndarray:
        """(realisations, len(positions)): the class each realisation's geological model puts in
        each column's uppermost cell in reach, ``len(class_names)`` where it puts none."""

        unit = self.classes[:, np.asarray(positions, int)][self.geology_index].astype(int)
        return np.where(unit < 0, len(self.class_names), unit)

    @classmethod
    def build(cls, model, depth: np.ndarray, reach_m: float) -> TrenchLayer:
        """The layer of ``model`` (a ``target_model.RealisationSet``) a trench of ``reach_m``
        reads; ``depth`` is each cell centre's depth below its column's ground."""

        grid = model.grid
        shape = tuple(int(v) for v in grid.shape)
        reach = reach_cells(model, depth, reach_m)
        cells = np.flatnonzero(reach)
        i, j, k = np.unravel_index(cells, shape)
        flat = i * shape[1] + j
        order = np.lexsort((-k, flat))
        cells, flat = cells[order], flat[order]
        columns, first = np.unique(flat, return_index=True)
        count = model.count
        packed = np.zeros((count, (len(columns) + 7) // 8), np.uint8)
        if len(cells):
            # One column's cells in reach are adjacent after the sort; a column is target where
            # any of them is.
            for start in range(0, count, 256):
                rows = np.arange(start, min(count, start + 256))
                hits = np.asarray(model.target[rows[:, None], cells[None, :]], bool)
                column_hits = np.maximum.reduceat(hits, first, axis=1)
                packed[rows] = np.packbits(column_hits, axis=1, bitorder="little")
        layer = cls(
            origin=np.asarray(grid.origin, float),
            cell=float(grid.cell),
            shape=shape,  # ty: ignore[invalid-argument-type]
            reach_m=float(reach_m),
            columns=columns.astype(np.int64),
            target=packed,
            weights=np.asarray(model.weights, float),
            groups=np.asarray(model.groups),
            group_names=tuple(str(g) for g in model.group_names),
            geology_index=np.asarray(model.geology_index),
            # The uppermost cell in reach comes first in each column after the sort.
            classes=np.asarray(model.classes, np.int8)[:, cells[first]]
            if len(cells)
            else np.zeros((np.asarray(model.classes).shape[0], 0), np.int8),
            class_names=tuple(str(c) for c in model.class_names),
            persistence=np.zeros(len(columns)),
            belief=_column_max(np.asarray(model.belief_mean, float)[cells], first),
            support={
                name: _column_max(
                    np.asarray(model.source_target_mean[name], float)[cells]
                    - np.asarray(model.source_against_mean[name], float)[cells],
                    first,
                )
                for name in model.source_target_mean
            },
            top_depth_m=np.asarray(depth, float)[cells[first]] - grid.cell / 2.0
            if len(cells)
            else np.zeros(0),
        )
        persistence = layer.weights @ layer.targets(np.arange(len(columns))).astype(float)
        object.__setattr__(layer, "persistence", persistence)
        return layer


def _column_max(values: np.ndarray, first: np.ndarray) -> np.ndarray:
    if not len(values):
        return np.zeros(0)
    return np.maximum.reduceat(values, first)


# --------------------------------------------------------------------------- the grounds trenched


@dataclass
class TrenchGround:
    """A ground a trench is aimed at: its kind, its columns in reach (positions in the layer's
    ``columns``) with each one's weight (the largest persistence of its cells in reach, or for a
    shared anomaly the mean belief), the directions its own shape names, the strike of its own
    tabular or declared plane, and what it is (``record``)."""

    ground_id: str
    kind: str
    columns: np.ndarray
    weight: np.ndarray
    axes: dict[float, str] = field(default_factory=dict)
    plane_strike: float | None = None
    plane_source: str = ""
    record: dict[str, Any] = field(default_factory=dict)


def axis_azimuth(vector) -> float:
    return float(math.degrees(math.atan2(vector[0], vector[1])) % 180.0)


def _strike(geometry) -> float | None:
    """The strike of a region's plane, or ``None`` for a volume or a horizontal plane, neither
    of which has a direction a trench could cross."""

    if geometry.normal is None:
        return None
    strike = geometry.attitude()[0]
    return float(strike % 180.0) if math.isfinite(strike) else None


def cell_grounds(
    model, layer: TrenchLayer, depth: np.ndarray, grounds, *, kind: str
) -> list[TrenchGround]:
    """Each of ``grounds`` (``region_id``, ``cells`` and optionally a ``geometry`` from
    ``planning.region_geometry``, a ``status`` and the volumes it ``holds``) as a trench
    ground of ``kind``: its columns in reach, each weighted by the largest persistence among the
    ground's cells a trench reads there, and the directions its cells' shape names. ``depth`` is
    each cell centre's depth below its column's ground."""

    from mining_pipeline.core.drilling.planning import region_geometry

    lookup = layer.lookup()
    shape = layer.shape
    reach = reach_cells(model, depth, layer.reach_m)
    persistence = np.asarray(model.persistence, float)
    found = []
    for ground in grounds:
        cells = np.asarray(ground["cells"], int)
        cells = cells[reach[cells]]
        ci, cj, _ = np.unravel_index(cells, shape)
        position = lookup[ci * shape[1] + cj]
        cells, position = cells[position >= 0], position[position >= 0]
        columns = np.unique(position)
        weight = np.zeros(len(columns))
        if len(columns):
            np.maximum.at(weight, np.searchsorted(columns, position), persistence[cells])
        record = {
            "holds": "; ".join(ground.get("holds", ())),
            "ground_status": ground.get("status", kind),
            "cells_in_reach": int(len(cells)),
            "persistence_max_in_reach": float(persistence[cells].max()) if len(cells) else 0.0,
            "expected_target_cells_in_reach": float(persistence[cells].sum()),
            "belief_max_in_reach": float(layer.belief[columns].max()) if len(columns) else 0.0,
        }
        axes: dict[float, str] = {}
        plane_strike, plane_source = None, ""
        if len(columns):
            whole = np.asarray(ground["cells"], int)
            geometry = ground.get("geometry") or region_geometry(model, ground["region_id"], whole)
            plane_strike = _strike(geometry)
            if plane_strike is not None:
                plane_source = (
                    "declared plane"
                    if str(geometry.shape_class).endswith("(declared plane)")
                    else "the ground's tabular shape"
                )
            long_axis = np.asarray(geometry.axes[0], float)
            # A long axis that stands nearly upright names no direction on the plan.
            if np.hypot(long_axis[0], long_axis[1]) > 0.1:
                azimuth = axis_azimuth(long_axis)
                axes[round((azimuth + 90.0) % 180.0, 6)] = "across the region's long axis"
                axes.setdefault(round(azimuth, 6), "along the region's long axis")
        found.append(
            TrenchGround(
                ground_id=str(ground["region_id"]),
                kind=kind,
                columns=columns.astype(np.int64),
                weight=weight,
                axes=axes,
                plane_strike=plane_strike,
                plane_source=plane_source,
                record=record,
            )
        )
    return found


def shared_grounds(
    layer: TrenchLayer,
    families: Mapping[str, Mapping[str, Any]],
    *,
    minimum: int,
    maximum: int,
    traces=None,
    taken: np.ndarray | None = None,
) -> tuple[list[TrenchGround], dict[str, Any]]:
    """The shallow grounds the declared surface evidence shares (``SA01``, ...), and a record
    of what was found.

    For each family (its target ``sources`` and mapped ``traces`` types), a column is argued
    for where one of its sources' net support (``layer.support``) is above zero, or where a
    trace of one of its types (``traces``, a frame of lines with ``type``) crosses the column.
    A shared anomaly is an 8-connected group of columns where at least ``minimum`` families
    argue for a target; one touching a column of ``taken`` (positions of target and near-miss
    footprints) is that ground and is left out. At most ``maximum`` are kept, those with the
    most families agreeing and then the highest summed mean belief."""

    from scipy import ndimage

    record: dict[str, Any] = {"families": {}, "minimum": int(minimum), "left_out": []}
    count = len(layer.columns)
    votes = []
    names = []
    for name, family in families.items():
        argued = np.zeros(count, bool)
        used = []
        for source in family.get("sources", []) or []:
            if source in layer.support:
                argued |= layer.support[source] > 0
                used.append(source)
        crossed = _trace_columns(layer, traces, family.get("traces", []) or [])
        if crossed is not None:
            argued |= crossed
        record["families"][name] = {
            "sources_read": used,
            "sources_absent": [
                s for s in family.get("sources", []) or [] if s not in layer.support
            ],
            "traces": list(family.get("traces", []) or []),
            "trace_columns": int(crossed.sum()) if crossed is not None else 0,
            "columns_argued": int(argued.sum()),
        }
        if used or (crossed is not None and crossed.any()):
            votes.append(argued)
            names.append(name)
    if len(votes) < minimum:
        record["why"] = (
            f"fewer than {minimum} kinds of surface evidence are read ({', '.join(names) or 'none'})"
        )
        return [], record
    stacked = np.vstack(votes)
    agree = stacked.sum(axis=0)
    plan = np.zeros(layer.plan_shape, bool)
    plan.flat[layer.columns[agree >= minimum]] = True
    labels, found = ndimage.label(plan, structure=np.ones((3, 3), bool))
    if not found:
        record["why"] = f"no column has {minimum} or more kinds of surface evidence agreeing"
        return [], record
    lookup = layer.lookup()
    taken_mask = np.zeros(count, bool)
    if taken is not None and len(taken):
        taken_mask[np.asarray(taken, int)] = True
    candidates = []
    for label in range(1, found + 1):
        positions = lookup[np.flatnonzero(labels.ravel() == label)]
        positions = np.sort(positions[positions >= 0])
        touching = grown_columns(layer, positions, 1)
        if taken_mask[touching].any():
            record["left_out"].append(
                {
                    "columns": int(len(positions)),
                    "reason": "it touches a target or near-miss footprint, which is trenched as that ground",
                }
            )
            continue
        candidates.append(
            (
                -int(agree[positions].max()),
                -float(layer.belief[positions].sum()),
                int(layer.columns[positions[0]]),
                positions,
            )
        )
    candidates.sort(key=lambda item: item[:3])
    grounds = []
    xs, ys = layer.centres()
    for k, (_, _, _, positions) in enumerate(candidates, start=1):
        if k > maximum:
            record["left_out"].append(
                {
                    "columns": int(len(positions)),
                    "reason": f"beyond the {maximum} shared anomalies kept",
                }
            )
            continue
        agreeing = [names[f] for f in range(len(names)) if stacked[f, positions].any()]
        weight = np.maximum(layer.belief[positions], 1e-12)
        grounds.append(
            TrenchGround(
                ground_id=f"{GROUND_CODES[SHARED_GROUND]}{k:02d}",
                kind=SHARED_GROUND,
                columns=positions.astype(np.int64),
                weight=layer.belief[positions].copy(),
                record={
                    "holds": "",
                    "ground_status": SHARED_GROUND,
                    "cells_in_reach": int(len(positions)),
                    "persistence_max_in_reach": float(layer.persistence[positions].max()),
                    "expected_target_cells_in_reach": float(layer.persistence[positions].sum()),
                    "belief_max_in_reach": float(layer.belief[positions].max()),
                    "families": "; ".join(agreeing),
                    "centroid_easting": float(xs[positions] @ weight / weight.sum()),
                    "centroid_northing": float(ys[positions] @ weight / weight.sum()),
                },
            )
        )
    return grounds, record


def _trace_columns(layer: TrenchLayer, traces, types) -> np.ndarray | None:
    """Whether a trace of ``types`` crosses each column, or None where none is declared."""

    if traces is None or not len(types) or not len(traces):
        return None
    from shapely.geometry import box
    from shapely.strtree import STRtree

    chosen = traces[traces["type"].astype(str).isin(list(types))]
    if not len(chosen):
        return np.zeros(len(layer.columns), bool)
    xs, ys = layer.centres()
    half = layer.cell / 2.0
    tree = STRtree(list(chosen.geometry))
    squares = [box(x - half, y - half, x + half, y + half) for x, y in zip(xs, ys, strict=True)]
    hits = tree.query(squares, predicate="intersects")
    out = np.zeros(len(layer.columns), bool)
    out[np.unique(hits[0])] = True
    return out


def grown_columns(layer: TrenchLayer, positions: np.ndarray, dilation: int) -> np.ndarray:
    """The positions of the layer's columns within ``dilation`` columns of ``positions``."""

    from scipy import ndimage

    plan = np.zeros(layer.plan_shape, bool)
    plan.flat[layer.columns[np.asarray(positions, int)]] = True
    if dilation > 0:
        plan = ndimage.binary_dilation(plan, np.ones((3, 3), bool), iterations=int(dilation))
    found = layer.lookup()[np.flatnonzero(plan.ravel())]
    return np.sort(found[found >= 0])


# --------------------------------------------------------------------------- storing what is trenched


def save_trench_inputs(path: Path, layer: TrenchLayer, grounds, channel) -> None:
    """Write ``layer``, the cell grounds (target volumes and near misses) and the run's logging
    ``channel`` to ``path``, so a finished run can be trenched again without its targets stage
    (:func:`load_trench_inputs`). Shared anomalies are found again from the layer."""

    from mining_pipeline.core.datasets.atomic import atomic_bytes

    kept = [g for g in grounds if g.kind != SHARED_GROUND]
    offsets = np.cumsum([0, *(len(g.columns) for g in kept)])
    meta = {
        "format_version": LAYER_FORMAT,
        "group_names": list(layer.group_names),
        "class_names": list(layer.class_names),
        "sources": list(layer.support),
        "channel": {
            "class_error": channel.class_error,
            "on_target": channel.on_target,
            "off_target": channel.off_target,
        },
        "grounds": [
            {
                "ground_id": g.ground_id,
                "kind": g.kind,
                "axes": [[azimuth, words] for azimuth, words in g.axes.items()],
                "plane_strike": g.plane_strike,
                "plane_source": g.plane_source,
                "record": g.record,
            }
            for g in kept
        ],
    }
    buffer = io.BytesIO()
    np.savez_compressed(
        buffer,
        origin=layer.origin,
        cell=np.float64(layer.cell),
        shape=np.asarray(layer.shape),
        reach_m=np.float64(layer.reach_m),
        columns=layer.columns,
        target=layer.target,
        weights=layer.weights,
        groups=layer.groups,
        geology_index=layer.geology_index,
        classes=layer.classes,
        persistence=layer.persistence,
        belief=layer.belief,
        support=np.vstack([layer.support[name] for name in layer.support])
        if layer.support
        else np.zeros((0, len(layer.columns))),
        top_depth_m=layer.top_depth_m,
        ground_columns=np.concatenate([g.columns for g in kept]) if kept else np.zeros(0, int),
        ground_weights=np.concatenate([g.weight for g in kept]) if kept else np.zeros(0),
        ground_offsets=offsets,
        meta=np.frombuffer(json.dumps(meta, default=_plain).encode("utf-8"), np.uint8),
    )
    atomic_bytes(Path(path), buffer.getvalue())


def load_trench_inputs(path: Path):
    """The layer, cell grounds and logging channel :func:`save_trench_inputs` wrote."""

    from mining_pipeline.core.drilling.information import LoggingChannel

    with np.load(Path(path), allow_pickle=False) as data:
        meta = json.loads(bytes(data["meta"]).decode("utf-8"))
        if meta.get("format_version") != LAYER_FORMAT:
            raise ValueError(f"{path}: unknown trench layer format {meta.get('format_version')}")
        support = data["support"]
        layer = TrenchLayer(
            origin=data["origin"],
            cell=float(data["cell"]),
            shape=tuple(int(v) for v in data["shape"]),  # ty: ignore[invalid-argument-type]
            reach_m=float(data["reach_m"]),
            columns=data["columns"],
            target=data["target"],
            weights=data["weights"],
            groups=data["groups"],
            group_names=tuple(meta["group_names"]),
            geology_index=data["geology_index"],
            classes=data["classes"],
            class_names=tuple(meta["class_names"]),
            persistence=data["persistence"],
            belief=data["belief"],
            support={name: support[k] for k, name in enumerate(meta["sources"])},
            top_depth_m=data["top_depth_m"],
        )
        offsets = data["ground_offsets"]
        grounds = [
            TrenchGround(
                ground_id=item["ground_id"],
                kind=item["kind"],
                columns=data["ground_columns"][offsets[k] : offsets[k + 1]].astype(np.int64),
                weight=data["ground_weights"][offsets[k] : offsets[k + 1]],
                axes={float(a): str(w) for a, w in item["axes"]},
                plane_strike=item["plane_strike"],
                plane_source=item["plane_source"],
                record=item["record"],
            )
            for k, item in enumerate(meta["grounds"])
        ]
    return layer, grounds, LoggingChannel(**meta["channel"])


def _plain(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    return str(value)
