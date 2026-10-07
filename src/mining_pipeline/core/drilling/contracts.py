"""Portable drill programme settings and rig envelopes."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass


def is_file_safe_hole_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*", value) is not None
    )


@dataclass(frozen=True)
class Rig:
    name: str
    capacities_m: dict[str, float]
    wireline_rope_m: float
    minimum_inclination_deg: float = 45.0
    maximum_inclination_deg: float = 90.0

    def limit(self, core_size: str) -> float:
        capacity = float(self.capacities_m.get(core_size, 0))
        return min(capacity, self.wireline_rope_m)

    def accepts(self, core_size: str, inclination: float, length: float) -> bool:
        return (
            math.isfinite(length)
            and 0 < length <= self.limit(core_size)
            and self.minimum_inclination_deg <= inclination <= self.maximum_inclination_deg
        )


@dataclass(frozen=True)
class Settings:
    initial_holes: int = 3
    reserve_holes: int = 3
    core_size: str = "HQ"
    minimum_length_m: float = 100.0
    maximum_length_m: float = 450.0
    minimum_target_depth_m: float = 40.0
    maximum_target_depth_m: float = 300.0
    tail_m: float = 40.0
    step_m: float = 5.0
    doi_threshold: float = 0.4
    target_percentile: float = 90.0
    seed_spacing_m: float = 175.0
    hole_spacing_m: float = 250.0
    geochemistry_radius_m: float = 200.0
    ip_line_distance_m: float = 100.0
    maximum_terrain_slope_deg: float = 15.0
    candidate_limit: int = 45
    inclinations_deg: tuple[float, ...] = (45, 50, 55, 60, 65, 70, 75, 80, 85, 90)
    azimuth_step_deg: float = 15.0
    default_inclination_deg: float = 60.0
    hole_id_prefix: str = "DDH"

    def __post_init__(self):
        if not is_file_safe_hole_id(self.hole_id_prefix) or len(self.hole_id_prefix) > 64:
            raise ValueError(
                "hole_id_prefix must be 1-64 file-safe letters, digits, hyphens or underscores"
            )
        if self.initial_holes < 1 or self.reserve_holes < 0:
            raise ValueError("positive initial hole count and nonnegative reserve count required")
        if not 0 < self.minimum_length_m <= self.maximum_length_m:
            raise ValueError("invalid downhole length limits")
        if not 0 < self.doi_threshold <= 1 or not 0 < self.target_percentile < 100:
            raise ValueError("invalid DOI or percentile threshold")
        if not self.inclinations_deg or any(not 0 < x <= 90 for x in self.inclinations_deg):
            raise ValueError("inclinations must be degrees below horizontal in (0, 90]")
        if any(
            not math.isfinite(v) or v <= 0
            for v in (
                self.step_m,
                self.seed_spacing_m,
                self.hole_spacing_m,
                self.geochemistry_radius_m,
                self.ip_line_distance_m,
                self.azimuth_step_deg,
            )
        ):
            raise ValueError("sampling distances and azimuth step must be positive and finite")
