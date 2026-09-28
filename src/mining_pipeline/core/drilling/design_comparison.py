"""Evaluate supplied drill hypotheses on native cells without requiring a geophysical high."""

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd
from shapely.geometry import LineString, Point

from mining_pipeline.core.drilling.planning import (
    collar_slopes,
    directions,
    trajectories_below_terrain,
)


@dataclass(frozen=True)
class Design:
    design_id: str
    easting: float
    northing: float
    azimuth_deg: float
    dip_deg: float
    length_m: float
    hypothesis: str
    source: str
    group: str = "Alternative"
    target_from_m: float = 0
    target_to_m: float | None = None

    def __post_init__(self):
        if not self.design_id or any(
            c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
            for c in self.design_id
        ):
            raise ValueError("design_id must use letters, digits, underscores or hyphens")
        if not all(
            math.isfinite(x)
            for x in (
                self.easting,
                self.northing,
                self.azimuth_deg,
                self.dip_deg,
                self.length_m,
                self.target_from_m,
            )
        ):
            raise ValueError("design coordinates, angles and lengths must be finite")
        if not 0 <= self.azimuth_deg < 360 or not -90 <= self.dip_deg < 0 or self.length_m <= 0:
            raise ValueError(
                "use grid azimuth [0,360), negative dip [-90,0) and positive downhole length"
            )
        end = self.length_m if self.target_to_m is None else self.target_to_m
        if not math.isfinite(end) or not 0 <= self.target_from_m < end <= self.length_m:
            raise ValueError("target interval must lie within the proposed hole")
        if not self.hypothesis.strip() or not self.source.strip():
            raise ValueError("each design needs its test hypothesis and source")


def evaluate_designs(designs, volumes, *, terrain, boundary, rigs, settings, integrated=None):
    """Return design constraints, per-model support and midpoint profiles at the stated step.

    Support and high response are separate: a low-response geological hypothesis remains in
    the comparison. Unsupported cells are never assigned a zero response or a predicted grade.
    Target intervals and partial final steps are split before sampling, so metres reconcile.
    """
    designs = [d if isinstance(d, Design) else Design(**d) for d in designs]
    if len({d.design_id for d in designs}) != len(designs):
        raise ValueError("comparison design identifiers must be unique")
    rows, model_rows, profiles = [], [], {}
    for d in designs:
        z = float(np.asarray(terrain([d.easting], [d.northing])).ravel()[0])
        if not math.isfinite(z):
            raise ValueError(f"terrain unavailable at comparison collar {d.design_id}")
        collar = np.array([d.easting, d.northing, z])
        vector = directions(d.azimuth_deg, -d.dip_deg)
        toe = collar + d.length_m * vector
        path = (
            Point(collar[:2])
            if np.linalg.norm(toe[:2] - collar[:2]) < 1e-8
            else LineString([collar[:2], toe[:2]])
        )
        contained = bool(boundary.covers(path))
        underground = bool(
            trajectories_below_terrain(collar, vector, d.length_m, terrain, step=settings.step_m)[0]
        )
        compatible = [r.name for r in rigs if r.accepts(settings.core_size, -d.dip_deg, d.length_m)]
        slope = float(collar_slopes(terrain, np.array([d.easting]), np.array([d.northing]))[0])
        slope_ok = math.isfinite(slope) and slope <= settings.maximum_terrain_slope_deg
        end = d.length_m if d.target_to_m is None else d.target_to_m
        edges = np.unique(
            np.r_[np.arange(0, d.length_m, settings.step_m), d.length_m, d.target_from_m, end]
        )
        lengths = np.diff(edges)
        md = (edges[:-1] + edges[1:]) / 2
        target = (md >= d.target_from_m) & (md < end)
        xyz = collar + md[:, None] * vector
        profile = pd.DataFrame(
            {
                "from_m": edges[:-1],
                "to_m": edges[1:],
                "downhole_m": md,
                "in_target_interval": target,
                "easting": xyz[:, 0],
                "northing": xyz[:, 1],
                "elevation_m": xyz[:, 2],
            }
        )
        row = {
            "design_id": d.design_id,
            "group": d.group,
            "hypothesis": d.hypothesis,
            "source": d.source,
            "easting": d.easting,
            "northing": d.northing,
            "rl_m": z,
            "azimuth_deg": d.azimuth_deg,
            "dip_deg": d.dip_deg,
            "planned_depth_m": d.length_m,
            "vertical_drop_m": z - toe[2],
            "end_easting": toe[0],
            "end_northing": toe[1],
            "end_elevation_m": toe[2],
            "target_from_m": d.target_from_m,
            "target_to_m": end,
            "within_boundary": contained,
            "below_terrain": underground,
            "terrain_slope_deg": slope,
            "within_slope_limit": slope_ok,
            "compatible_rigs": "; ".join(compatible),
            "rig_compatible": bool(compatible),
            "within_search_length_limit": d.length_m <= settings.maximum_length_m,
            "geometry_status": "FEASIBLE_DESIGN"
            if contained and underground and compatible and slope_ok
            else "CONSTRAINT_FAILURE",
            "sampling_step_m": settings.step_m,
        }
        if integrated is not None and len(integrated.collars):
            distances = np.hypot(
                integrated.collars.geometry.x - d.easting,
                integrated.collars.geometry.y - d.northing,
            )
            row["nearest_historical_collar_m"] = float(distances.min())
        for v in volumes:
            values, supported, indices = v.sample(xyz)
            supported = np.asarray(supported, bool) & np.isfinite(values)
            high = supported & (values >= v.threshold)
            profile[v.name + "_value"] = values
            profile[v.name + "_supported"] = supported
            profile[v.name + "_high"] = high
            profile[v.name + "_cell"] = indices
            failed_metres = {}
            inside = np.asarray(indices) >= 0
            safe = np.maximum(indices, 0)
            for reason, mask in (v.support_masks or {}).items():
                passes = inside & mask[safe]
                profile[v.name + "_" + reason] = passes
                failed_metres["failed_" + reason + "_m"] = float(lengths[inside & ~passes].sum())
            selected = target & supported
            model_rows.append(
                {
                    "design_id": d.design_id,
                    "model": v.name,
                    "family": v.family,
                    "quantity": v.quantity,
                    "high_threshold": v.threshold,
                    "supported_m": float(lengths[supported].sum()),
                    "unsupported_m": float(lengths[~supported].sum()),
                    "outside_mesh_m": float(lengths[np.asarray(indices) < 0].sum()),
                    "supported_high_m": float(lengths[high].sum()),
                    "target_supported_m": float(lengths[selected].sum()),
                    "target_unsupported_m": float(lengths[target & ~supported].sum()),
                    "target_supported_mean": float(
                        np.average(values[selected], weights=lengths[selected])
                    )
                    if selected.any()
                    else np.nan,
                    "target_supported_max": float(np.max(values[selected]))
                    if selected.any()
                    else np.nan,
                    "doi_available": v.doi_available,
                    **failed_metres,
                }
            )
        rows.append(row)
        profiles[d.design_id] = profile
    return pd.DataFrame(rows), pd.DataFrame(model_rows), profiles
