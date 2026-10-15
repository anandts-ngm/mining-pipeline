"""Observed crush zones, from logged hole intervals and from placed trench interval tables.

Each zone keeps the path it was observed along (down the hole, along the trench floor), so its
true thickness across any sampled plane follows from that direction rather than from the
apparent length logged.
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
):
    """Observed crush zones, the measured attitude population, and a table of every zone.

    ``spec`` is the specification's ``structure`` block. Hole zones are the logged intervals
    naming a crush token, followed down the hole's mean position draw. A span no longer than
    ``located_length_m`` is taken as the zone itself; a longer one only says crushing occurs
    somewhere in it, so the crushed part is drawn per realisation. Trench zones are the declared
    zone codes of the trench interval tables, placed by chainage along peg-fitted centre-lines,
    with their drawn bounds. Holes in ``exclude_holes`` contribute nothing, so a held-out
    hole's own zones cannot predict its own analyses.
    """

    import geopandas as gpd

    from mining_pipeline.core.drilling.logged_holes import token_intervals
    from mining_pipeline.core.drilling.trench_tables import (
        measured_attitudes,
        read_trench_logs,
        zone_attitude,
    )
    from mining_pipeline.core.interpretation.target_sources import CrushZone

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
        paths = position_draws(
            position,
            np.concatenate(depths),
            terrain=terrain,
            draws=int(spec["position_draws"]),
            rng=rng,
        )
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
    lines_spec = spec["trench_centrelines"]
    lines = gpd.read_file(resolve(lines_spec["path"]), layer=lines_spec["layer"])
    lines = lines[lines.status.isin(lines_spec["statuses"])].set_index("hole_id")
    attitude_types = spec["attitude_types"]
    depth_below_ground = float(spec["trench_depth_m"])
    for log in logs if "trenches" in observed else ():
        if log.trench_id not in lines.index or log.zones.empty:
            continue
        line = lines.loc[log.trench_id]
        geometry = line.geometry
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
                    float(line.sd_m),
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
                    "position_sd_m": float(line.sd_m),
                    "dip_azimuth_deg": attitude[0] if attitude else None,
                    "dip_deg": attitude[1] if attitude else None,
                }
            )
    attitudes = measured_attitudes(logs, types=attitude_types)
    return zones, attitudes, pd.DataFrame(rows)
