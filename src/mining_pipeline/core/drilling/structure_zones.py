"""Observed crush zones, from logged hole intervals and from placed trench interval tables.

Each zone keeps the path it was observed along (down the hole, along the trench floor), so its
true thickness across any sampled plane follows from that direction rather than from the
apparent length logged. Trench zones come from the digitized historical interval tables and from
trenches logged as QField wall panels (:mod:`~mining_pipeline.core.drilling.trench_panels`),
which are placed the same way.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.hole_evidence import HoleEvidence
from mining_pipeline.core.drilling.positions import position_draws

__all__ = ["crush_zones"]

#: Points per metre of observed span used to follow a hole's path through a zone.
_STEP_M = 2.5


def crush_zones(
    spec: dict[str, Any],
    holes: HoleEvidence,
    *,
    terrain,
    resolve: Callable[[Any], Path],
    seed: int,
    exclude_holes: Iterable[str] = (),
    epsg: int | None = None,
):
    """Observed crush zones, the measured attitude population, and a table of every zone.

    ``spec`` is the specification's ``structure`` block. Hole zones are the logged intervals
    naming a crush token, followed down the hole's mean position draw. A span no longer than
    ``located_length_m`` is taken as the zone itself; a longer one only says crushing occurs
    somewhere in it, so the crushed part is drawn per realisation. Trench zones are the declared
    zone codes of the trench interval tables, placed by chainage along peg-fitted centre-lines,
    with their drawn bounds and their drawn bearings turned by the declared
    ``trench_azimuth_correction_deg`` where there is one, and the zones of the trenches ``trench_panels`` declares, placed by
    chainage along centre-lines fitted to their panel points (in ``epsg`` where given). Holes in
    ``exclude_holes`` contribute nothing, so a held-out hole's own zones cannot predict its own
    analyses.
    """

    from mining_pipeline.core.drilling.logged_holes import token_intervals
    from mining_pipeline.core.drilling.trench_panels import panel_trenches
    from mining_pipeline.core.drilling.trench_tables import (
        measured_attitudes,
        read_trench_logs,
        rotated_bearings,
        zone_attitude,
    )
    from mining_pipeline.core.interpretation.target_sources import CrushZone
    from mining_pipeline.core.spatial.vector_io import read_layer_as_written

    excluded = set(exclude_holes)
    observed = set(spec.get("observations", ["holes", "trenches"]))
    unknown = observed - {"holes", "trenches"}
    if unknown:
        raise ValueError(f"structure observations must be holes and/or trenches, not {unknown}")
    located = float(spec["located_length_m"])
    # A generator of its own, so the zones do not depend on what drew from another generator
    # before and a hold-out fold sees the same positions for the holes it keeps.
    rng = np.random.default_rng(int(seed))
    zones: list[CrushZone] = []
    rows = []
    positions = holes.positions()
    groups = sorted(holes.classes.groupby("hole_id"), key=lambda item: str(item[0]))
    logged = []
    for hole_id, block in groups if "holes" in observed else ():
        position = positions.get(str(hole_id))
        if position is None:
            continue
        spans = token_intervals(
            block[["from_m", "to_m", "text"]].itertuples(index=False, name=None),
            spec["crush_tokens"],
            maximum_gap_m=float(spec["maximum_gap_m"]),
        )
        if not spans:
            continue
        depths = [
            np.linspace(start, end, max(2, math.ceil((end - start) / _STEP_M) + 1))
            for start, end in spans
        ]
        logged.append((hole_id, position, spans, depths))
    # A held-out hole is drawn too, so the holes it leaves behind keep the same positions.
    drawn = position_draws(
        [(position, np.concatenate(depths)) for _, position, _, depths in logged],
        terrain=terrain,
        draws=int(spec["position_draws"]),
        rng=rng,
    )
    for (hole_id, _, spans, depths), paths in zip(logged, drawn, strict=True):
        if hole_id in excluded:
            continue
        mean = paths.mean(axis=0)
        # The spread across an unknown plane: the mean of the variances along the three axes.
        spread = np.sqrt(paths.var(axis=0).sum(axis=1) / 3.0)
        offset = 0
        for (start, end), along in zip(spans, depths, strict=True):
            points = mean[offset : offset + len(along)]
            sd = float(spread[offset : offset + len(along)].mean())
            offset += len(along)
            bounded = end - start <= located
            zones.append(CrushZone(points, along, sd, str(hole_id), bounded))
            rows.append(
                {
                    "source": "hole",
                    "group": str(hole_id),
                    "from_m": start,
                    "to_m": end,
                    "observed_length_m": end - start,
                    "bounded": bounded,
                    "x": float(points[:, 0].mean()),
                    "y": float(points[:, 1].mean()),
                    "z": float(points[:, 2].mean()),
                    "position_sd_m": sd,
                }
            )
    logs = read_trench_logs(resolve(spec["trench_tables"]))
    # Only the interval tables' drawn bearings are turned. The wall-panel trenches below carry
    # no attitudes, and their centre-lines are fitted to GPS points already in grid coordinates.
    correction = spec.get("trench_azimuth_correction_deg")
    if correction is not None:
        logs = rotated_bearings(logs, float(correction))
    lines_spec = spec["trench_centrelines"]
    lines = read_layer_as_written(resolve(lines_spec["path"]), lines_spec["layer"])
    lines = lines[lines.status.isin(lines_spec["statuses"])].set_index("hole_id")
    # Each placed trench: its log, the centre-line its chainage runs along, the line's position
    # uncertainty, how far below ground its zones lie and how it was placed.
    placed = []
    for log in logs:
        if log.trench_id in lines.index:
            line = lines.loc[log.trench_id]
            placed.append(
                (
                    log,
                    line.geometry,
                    float(line.sd_m),
                    float(spec["trench_depth_m"]),
                    f"interval table on a peg-fitted centre-line ({line.status})",
                )
            )
    panels_spec = spec.get("trench_panels")
    if panels_spec is not None:
        trenches, _ = panel_trenches(
            panels_spec, resolve=resolve, maximum_gap_m=float(spec["maximum_gap_m"]), epsg=epsg
        )
        logs = [*logs, *(trench.log for trench in trenches)]
        placed += [
            (
                trench.log,
                trench.line,
                trench.sd_m,
                float(panels_spec["depth_m"]),
                f"wall panels on a centre-line fitted to {trench.panels} panel points "
                f"(RMS {trench.fit.rms_m:.1f} m)",
            )
            for trench in trenches
        ]
    attitude_types = spec["attitude_types"]
    for log, geometry, sd_m, depth_below_ground, placement in (
        placed if "trenches" in observed else ()
    ):
        if log.zones.empty:
            continue
        crushed = log.zones[log.zones.ZONE.isin(spec["trench_zones"])]
        for start, end in crushed[["FROM", "TO"]].to_numpy(float):
            chainage = np.linspace(start, end, max(2, math.ceil((end - start) / _STEP_M) + 1))
            xy = np.array(
                [
                    (point.x, point.y)
                    for point in (geometry.interpolate(min(c, geometry.length)) for c in chainage)
                ]
            )
            ground = np.asarray(terrain(xy[:, 0], xy[:, 1]), dtype=float)
            points = np.column_stack((xy, ground - depth_below_ground))
            attitude = zone_attitude(
                log.structures,
                start,
                end,
                types=attitude_types,
                tolerance_m=float(spec["attitude_tolerance_m"]),
            )
            zones.append(
                CrushZone(
                    points,
                    chainage,
                    sd_m,
                    f"trench {log.trench_id}",
                    True,
                    *(attitude or (None, None)),
                )
            )
            rows.append(
                {
                    "source": "trench",
                    "group": log.trench_id,
                    "from_m": start,
                    "to_m": end,
                    "observed_length_m": end - start,
                    "bounded": True,
                    "x": float(points[:, 0].mean()),
                    "y": float(points[:, 1].mean()),
                    "z": float(points[:, 2].mean()),
                    "position_sd_m": sd_m,
                    "dip_azimuth_deg": attitude[0] if attitude else None,
                    "dip_deg": attitude[1] if attitude else None,
                    "placement": placement,
                }
            )
    attitudes = measured_attitudes(logs, types=attitude_types)
    return zones, attitudes, pd.DataFrame(rows)
