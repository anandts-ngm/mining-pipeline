"""Where a hole's straight path runs, sampled down it, and where it runs through a body.

The model check, the deposit check, the deposit-body holes, the hole values, the drill packages
and the 3-D view all sample a hole's path and read the bodies it crosses here, so each finds the
same samples and the same stretches.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.trajectories import trace_points

__all__ = [
    "CROSSING_COLUMNS",
    "READ_BY_CELLS",
    "READ_BY_PRISM",
    "TRACE_STEP_M",
    "bodies_crossed",
    "body_crossings",
    "crossing_counts",
    "design_collars",
    "hole_samples",
    "in_cells",
]

#: How a hole's crossing of a body was read: through the body's own cells, or, for a body that
#: records none, through the prism of its plan footprint between its top and base.
READ_BY_CELLS = "cells"
READ_BY_PRISM = "footprint, top and base"
CROSSING_COLUMNS = ("hole_id", "target", "from_m", "to_m", "read_by")
#: The step along each trace at which the bodies it crosses are looked for, by the check and by
#: the 3-D view that colours a hole where it passes through one, so the two find the same
#: stretches.
TRACE_STEP_M = 2.0
#: How far a sample may stand off the line through a hole's first and last samples for the
#: hole to be measured exactly as a straight path (:func:`body_crossings`' ``exact``): a
#: millimetre, far above the rounding of a straight trace's points and far below any bend a
#: surveyed trace records.
STRAIGHT_TOLERANCE_M = 1e-3


def in_cells(points: np.ndarray, centres: np.ndarray, cell_m: float) -> np.ndarray:
    """Which ``points`` lie in one of the cubes ``cell_m`` on a side centred at ``centres``,
    which stand on one lattice, as the body inventory paints a body's cells."""

    inside = np.zeros(len(points), bool)
    if not len(centres) or not cell_m > 0:
        return inside
    low, high = centres.min(axis=0) - cell_m / 2, centres.max(axis=0) + cell_m / 2
    near = np.all((points >= low) & (points <= high), axis=1)
    if not near.any():
        return inside
    origin = centres[0]
    held = {tuple(row) for row in np.rint((centres - origin) / cell_m).astype(np.int64).tolist()}
    steps = np.floor((points[near] - origin) / cell_m + 0.5).astype(np.int64)
    inside[near] = [tuple(row) in held for row in steps.tolist()]
    return inside


def path_in_cells(
    origin: np.ndarray,
    step: np.ndarray,
    span: tuple[float, float],
    centres: np.ndarray,
    cell_m: float,
) -> list[tuple[float, float]]:
    """The depths of a straight path ``origin + step * depth`` (``step`` its change per metre),
    between the depths ``span``, inside the cubes ``cell_m`` on a side centred at ``centres``:
    each cube's entry and exit by the slab method, the stretches of all of them joined
    (``drillholes.merged_spans``), so a path grazing a cell counts the metres it runs in it,
    not a whole sample (audit DRL-01).

    A cube holds the points from its lower faces up to, not on, its upper ones, as
    :func:`in_cells` and the 3-D view's hole sketch (``SceneCellBodies.crossings``) place a
    point, so a path along a face lies in the cube above it alone and one along a body's upper
    face in none of its cubes (``tests/fixtures/cell_crossings.json``, which both sides read)."""

    from mining_pipeline.core.drilling.drillholes import merged_spans

    if not len(centres) or not cell_m > 0:
        return []
    low, high = centres - cell_m / 2, centres + cell_m / 2
    start, stop = float(span[0]), float(span[1])
    with np.errstate(divide="ignore", invalid="ignore"):
        a = (low - origin) / step
        b = (high - origin) / step
    flat = step == 0
    inside = (origin >= low) & (origin < high)
    enter = np.where(flat, np.where(inside, -np.inf, np.inf), np.minimum(a, b)).max(axis=1)
    leave = np.where(flat, np.where(inside, np.inf, -np.inf), np.maximum(a, b)).min(axis=1)
    enter, leave = np.maximum(enter, start), np.minimum(leave, stop)
    keep = leave > enter
    return merged_spans(zip(enter[keep], leave[keep], strict=True))


def _exact_stretches(
    hole: str, target: str, samples: pd.DataFrame, inside, centres, cell_m: float
) -> list[dict]:
    """The stretches of one hole's path inside a body's cells, measured exactly
    (:func:`path_in_cells`) along the line its samples lie on. A path whose samples do not lie
    on one line (a surveyed, curving trace) or too few to fix one is read sample by sample as
    before, from ``inside``."""

    depth = ((samples["from_m"] + samples["to_m"]) / 2).to_numpy(float)
    xyz = samples[["easting", "northing", "elevation_m"]].to_numpy(float)
    if len(depth) >= 2 and depth[-1] > depth[0]:
        step = (xyz[-1] - xyz[0]) / (depth[-1] - depth[0])
        origin = xyz[0] - step * depth[0]
        off = np.abs(origin + np.outer(depth, step) - xyz).max()
        if off <= STRAIGHT_TOLERANCE_M:
            span = (float(samples["from_m"].min()), float(samples["to_m"].max()))
            return [
                dict(zip(CROSSING_COLUMNS, (hole, target, a, b, READ_BY_CELLS), strict=True))
                for a, b in path_in_cells(origin, step, span, centres, cell_m)
            ]
    return _stretches(hole, target, samples, inside, READ_BY_CELLS)


def _stretches(hole: str, target: str, samples: pd.DataFrame, inside, read_by: str) -> list[dict]:
    """The runs of consecutive ``samples`` of one hole inside a body, each from the top of its
    first sample to the base of its last."""

    out, start = [], None
    flags = np.asarray(inside, bool)
    tops, bases = samples["from_m"].to_numpy(float), samples["to_m"].to_numpy(float)
    for index, flag in enumerate([*flags.tolist(), False]):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            out.append(
                dict(
                    zip(
                        CROSSING_COLUMNS,
                        (hole, target, float(tops[start]), float(bases[index - 1]), read_by),
                        strict=True,
                    )
                )
            )
            start = None
    return out


def body_crossings(
    samples: pd.DataFrame,
    collar_elevation: Mapping[str, float],
    bodies,
    cells: pd.DataFrame | None = None,
    *,
    exact: bool = False,
) -> pd.DataFrame:
    """Every stretch of a hole's ``samples`` (``hole_id``, ``from_m``, ``to_m``, ``easting``,
    ``northing``, ``elevation_m``, down each hole) inside a body, with how it was read
    (:data:`CROSSING_COLUMNS`).

    A body whose own cells ``cells`` holds (``target``, ``easting``, ``northing``,
    ``elevation_m``, ``cell_m``: the deposit-hypotheses run's body cells) is crossed where a
    sample lies in one of them, so a hole passing beside a dipping or bent body inside the box
    around it does not cross it, and the stretch is where it runs through the cells. A body
    that records no cells is read as it was before the runs wrote them: inside its plan footprint
    and between its top and base (``depth_from_m``, ``depth_to_m``) below the hole's collar, the
    prism around it, which holds far more ground than a dipping or bent body; one without a
    finite top and base is crossed by none.

    A sample counts whole where its centre lies in a cell, so a path grazing a body for 9.4 m
    reads 10 m in 2 m samples. ``exact`` (an alternative off by default, audit DRL-01) measures
    a body's cells along each straight path instead (:func:`path_in_cells`); samples still say
    which holes pass near it.
    """

    import shapely

    rows: list[dict] = []
    if samples.empty or not len(bodies):
        return pd.DataFrame(rows, columns=list(CROSSING_COLUMNS))
    holes = samples["hole_id"].astype(str)
    depth = (holes.map(collar_elevation) - samples["elevation_m"]).to_numpy(float)
    xyz = samples[["easting", "northing", "elevation_m"]].to_numpy(float)
    points = shapely.points(xyz[:, 0], xyz[:, 1])
    owned = {
        str(target): part
        for target, part in (
            cells.groupby(cells["target"].astype(str)) if cells is not None else ()
        )
    }
    tops = pd.to_numeric(bodies["depth_from_m"], errors="coerce").to_numpy(float)
    bases = pd.to_numeric(bodies["depth_to_m"], errors="coerce").to_numpy(float)
    for name, shape, top, base in zip(
        bodies["target"].astype(str), bodies.geometry, tops, bases, strict=True
    ):
        own = owned.get(name)
        if own is not None and len(own):
            centres = own[["easting", "northing", "elevation_m"]].to_numpy(float)
            cell_m = float(own["cell_m"].iloc[0])
            inside, read_by = in_cells(xyz, centres, cell_m), READ_BY_CELLS
        elif math.isfinite(top) and math.isfinite(base):
            inside = shapely.contains(shape, points) & (depth >= top) & (depth <= base)
            read_by = READ_BY_PRISM
        else:
            continue
        if exact and read_by == READ_BY_CELLS:
            # Every point of a path lies within half a sample of a sample's centre, so a path
            # entering the body's box has a sample within one sample's length of the box.
            reach = cell_m / 2 + float(np.nanmax(samples["to_m"] - samples["from_m"]))
            low, high = centres.min(axis=0) - reach, centres.max(axis=0) + reach
            near = np.all((xyz >= low) & (xyz <= high), axis=1)
            for hole in sorted(set(holes[near])):
                mine = (holes == hole).to_numpy()
                rows += _exact_stretches(hole, name, samples[mine], inside[mine], centres, cell_m)
            continue
        for hole in sorted(set(holes[inside])):
            mine = (holes == hole).to_numpy()
            rows += _stretches(hole, name, samples[mine], inside[mine], read_by)
    return pd.DataFrame(rows, columns=list(CROSSING_COLUMNS))


def bodies_crossed(crossings: pd.DataFrame) -> dict[str, list[str]]:
    """The bodies each hole passes through, from its stretches inside them
    (:func:`body_crossings`), in the order of the bodies the crossings were read from."""

    found: dict[str, list[str]] = {}
    for hole, name in crossings[["hole_id", "target"]].drop_duplicates().itertuples(index=False):
        found.setdefault(str(hole), []).append(str(name))
    return found


def crossing_counts(bodies, cells: pd.DataFrame | None, crossings: pd.DataFrame) -> dict[str, Any]:
    """How ``bodies`` were read against the holes (``crossings``, :func:`body_crossings`): the
    stretches crossed through cells and through prisms, and the bodies that record no cells,
    which are read as their prisms."""

    held = set(cells["target"].astype(str)) if cells is not None else set()
    return {
        "read_by_cells": int((crossings["read_by"] == READ_BY_CELLS).sum()),
        "read_by_prism": int((crossings["read_by"] == READ_BY_PRISM).sum()),
        "bodies_without_cells": sorted(set(bodies["target"].astype(str)) - held),
    }


def hole_samples(collars: pd.DataFrame, step_m: float) -> pd.DataFrame:
    """The centre of every ``step_m`` of each hole's straight trace from its collar's
    ``elevation_m``, with the span it stands for, hole after hole and down each hole."""

    frames = []
    columns = ("easting", "northing", "elevation_m", "azimuth_deg", "dip_deg", "length_m")
    values = collars[list(columns)].to_numpy(float)
    for hole, (e, n, z, azimuth, dip, length) in zip(
        collars.hole_id.astype(str), values, strict=True
    ):
        tops = np.arange(0.0, length, step_m)
        bottoms = np.minimum(tops + step_m, length)
        depths = (tops + bottoms) / 2
        xyz = trace_points((e, n, z), azimuth, dip, depths)
        frames.append(
            pd.DataFrame(
                {
                    "hole_id": hole,
                    "from_m": tops,
                    "to_m": bottoms,
                    "depth_m": depths,
                    "easting": xyz[:, 0],
                    "northing": xyz[:, 1],
                    "elevation_m": xyz[:, 2],
                }
            )
        )
    return pd.concat(frames, ignore_index=True)


def design_collars(rows: pd.DataFrame, *, ids: str = "design_id", lengths=None) -> pd.DataFrame:
    """Design rows (``easting``, ``northing``, ``rl_m``, ``azimuth_deg``, ``dip_deg`` negative
    down as the runs store it, ``planned_depth_m``) as the collar records :func:`hole_samples`
    reads: ``hole_id`` from the column ``ids``, ``elevation_m`` the row's RL, ``dip_deg``
    positive down, and ``length_m`` the planned depth, or each of ``lengths`` where given."""

    return pd.DataFrame(
        {
            "hole_id": rows[ids].astype(str).to_numpy(),
            "easting": rows["easting"].to_numpy(float),
            "northing": rows["northing"].to_numpy(float),
            "elevation_m": rows["rl_m"].to_numpy(float),
            "azimuth_deg": rows["azimuth_deg"].to_numpy(float),
            "dip_deg": np.abs(rows["dip_deg"].to_numpy(float)),
            "length_m": (
                rows["planned_depth_m"].to_numpy(float)
                if lengths is None
                else np.asarray(lengths, dtype=float)
            ),
        }
    )
