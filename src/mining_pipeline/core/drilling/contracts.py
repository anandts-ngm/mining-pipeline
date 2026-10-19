"""Rig envelopes and the trajectory search settings for drill-hole calculation."""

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
class TrajectorySearch:
    """Search space and decision weights for optimising complete hole designs.

    ``logging_error`` is the chance a 10 m bin of core is logged as the wrong class, used when
    scoring how much a hole would distinguish competing interpretations. ``information_weights``
    and ``length_weights`` are the trade-offs swept when ranking: every option is ranked under
    each pair, and how often it stays near the top is reported, because no single exchange rate
    between metres of target, information and drilling cost is defensible on its own.
    ``crossing_weights`` add the penalty for crossing a tabular target at a low angle to that
    sweep; left empty, the crossing angle is reported but does not rank.
    """

    core_size: str = "HQ"
    collar_spacing_m: float = 25.0
    azimuth_step_deg: float = 10.0
    inclinations_deg: tuple[float, ...] = (45, 50, 55, 60, 65, 70, 75, 80, 85, 90)
    step_m: float = 2.5
    bin_m: float = 10.0
    tail_m: float = 30.0
    minimum_length_m: float = 60.0
    maximum_length_m: float = 800.0
    maximum_terrain_slope_deg: float = 15.0
    minimum_separation_m: float = 50.0
    screen_paths: int = 1500
    minimum_target_m: float = 10.0
    logging_error: float = 0.1
    information_samples: int = 512
    information_weights: tuple[float, ...] = (0.0, 0.5, 1.0, 2.0)
    length_weights: tuple[float, ...] = (0.5, 1.0, 2.0)
    crossing_weights: tuple[float, ...] = ()
    reference_target_m: float = 50.0
    reference_length_m: float = 300.0
    top_k: int = 3
    initial_holes: int = 3
    reserve_holes: int = 3
    region_dilation_cells: int = 1
    deviation_draws: int = 64
    sd_azimuth_deg_per_100m: float = 2.0
    sd_dip_deg_per_100m: float = 1.0
    setout_sd_m: float = 2.0
    hole_id_prefix: str = "ZDH"

    def __post_init__(self):
        positive = (
            self.collar_spacing_m,
            self.azimuth_step_deg,
            self.step_m,
            self.bin_m,
            self.reference_target_m,
            self.reference_length_m,
        )
        if any(not math.isfinite(v) or v <= 0 for v in positive):
            raise ValueError("search spacings and reference scales must be positive and finite")
        if self.bin_m < self.step_m:
            raise ValueError("a logging bin cannot be shorter than the sampling step")
        if not 0 < self.minimum_length_m <= self.maximum_length_m:
            raise ValueError("invalid downhole length limits")
        if not self.inclinations_deg or any(not 0 < x <= 90 for x in self.inclinations_deg):
            raise ValueError("inclinations must be degrees below horizontal in (0, 90]")
        if not 0 < self.logging_error < 0.5:
            raise ValueError("logging error must lie in (0, 0.5)")
        if self.initial_holes < 1 or self.reserve_holes < 0 or self.top_k < 1:
            raise ValueError("positive initial hole and top-k counts and nonnegative reserves")
        if any(not math.isfinite(v) or v < 0 for v in self.crossing_weights):
            raise ValueError("crossing weights must be finite and nonnegative")
        if not is_file_safe_hole_id(self.hole_id_prefix):
            raise ValueError("hole_id_prefix must be file-safe")
