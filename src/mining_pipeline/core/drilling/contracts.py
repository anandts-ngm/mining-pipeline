"""Rig envelopes and the trajectory search settings for drill-hole calculation."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from mining_pipeline.core.drilling.information import LoggingChannel, logging_channel

#: The blocks of ``designs.search`` that declare where a collar or trench may stand
#: (``collar_sites``): the access, the finer terrain sites stand on and the vehicle reach.
SITE_DECLARATIONS = ("access", "site_terrain", "reachability")
_NOT_SETTINGS = frozenset({"basis", *SITE_DECLARATIONS})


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
    # A rig file states what its supplier rates the rig for; the flattest hole the company drills
    # is the processing standard's (``designs.search.shallowest_inclination_deg``), which also
    # bounds every search, so a rig declared flatter still drills nothing flatter.
    minimum_inclination_deg: float = field(
        default_factory=lambda: _standard_search("shallowest_inclination_deg")
    )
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


def read_rigs(path: Path) -> tuple[list[Rig], dict[str, Any]]:
    """The rigs a company's equipment file lists, each read as :class:`Rig`, and the file as
    read. A file that lists no rigs is refused."""

    from mining_pipeline.strict_json import load_json

    loaded = load_json(Path(path))
    if not isinstance(loaded, dict) or not isinstance(loaded.get("rigs"), list):
        raise ValueError(f"{path} is not a rig file: it lists no rigs")
    document = cast(dict[str, Any], loaded)
    return [Rig(**item) for item in document["rigs"]], document


def _standard_switch(key: str) -> bool:
    """A search switch the processing standard declares for every drill calculation."""

    from mining_pipeline.core.processing_standard import operation_standard

    value = operation_standard("drilling.calculate")["designs?"]["search"][key]
    if not isinstance(value, bool):
        raise ValueError(f"the processing standard's designs.search.{key} must be true or false")
    return value


def _standard_search(key: str) -> float:
    """A search setting the processing standard declares for every drill calculation."""

    from mining_pipeline.core.processing_standard import operation_standard

    return float(operation_standard("drilling.calculate")["designs?"]["search"][key])


@dataclass(frozen=True)
class TrajectorySearch:
    """Search space and decision weights for optimising complete hole designs.

    How much a hole would distinguish the competing interpretations is scored on what its log
    would read (``information.LoggingChannel``). ``logging_error`` is the chance a 10 m bin of
    core is logged as the wrong class. A realisation's target is not logged; a bin's analyses
    are logged mineralised with a chance declared as ``b = mineralised_base_rate`` where the
    target is not there and ``b + target_reliability * (1 - b)`` where it is. Where a run
    withholds drilled intervals both chances are estimated from them, each shrunk towards its
    declared value by ``target_prior_count`` intervals (``information.logging_channel``); the
    processing standard declares them for ground no hole has tested. ``information_samples``
    is the number of sampled readings each score is estimated from.
    ``information_weights`` and ``length_weights`` are the trade-offs swept when ranking: every
    option is ranked under each pair, and how often it stays near the top is reported, because
    no single exchange rate between metres of target, information and drilling cost is
    defensible on its own. ``crossing_weights`` add the penalty for crossing a tabular target
    at a low angle to that sweep; left empty, the crossing angle is reported but does not rank.
    """

    core_size: str = "HQ"
    collar_spacing_m: float = 25.0
    azimuth_step_deg: float = 10.0
    inclinations_deg: tuple[float, ...] = field(
        default_factory=lambda: tuple(
            float(x) for x in range(int(_standard_search("shallowest_inclination_deg")), 91, 5)
        )
    )
    shallowest_inclination_deg: float = field(
        default_factory=lambda: _standard_search("shallowest_inclination_deg")
    )
    step_m: float = 2.5
    bin_m: float = 10.0
    tail_m: float = 30.0
    minimum_length_m: float = 60.0
    maximum_length_m: float = 800.0
    maximum_terrain_slope_deg: float = 15.0
    minimum_separation_m: float = 50.0
    screen_paths: int = 1500
    minimum_target_m: float = 10.0
    # The audit of 13 December 2026 (DRL-01), a numerical-method alternative off by default: a
    # design's metres through a body's cells, which the minimum above is compared with, are
    # counted by 2 m samples whose centres lie in a cell, so a 9.4 m graze reads 10 m. On, they
    # are measured exactly along the planned straight path (crossings.path_in_cells).
    exact_crossings: bool = False
    # The audit of 13 December 2026 (TRN-02), on by the owner's decision of 17 December 2026 and
    # given by the processing standard with its reason: off, the surface collars and trenches
    # stand on is read from the raster cell holding each point, so a steady slope reads as flat
    # steps and risers a cell wide; on, it is read bilinearly between the cell centres
    # (collar_sites.collar_surface).
    bilinear_terrain: bool = field(default_factory=lambda: _standard_switch("bilinear_terrain"))
    # Judgement: a default no measurement stands behind. How often a log names the wrong class
    # in a bin has not been measured (it would take core logged twice, independently). One bin
    # in ten keeps a single bin from settling between two interpretations on its own while the
    # log as a whole is still believed. The value scales every information gain, so gains are
    # comparable only between designs scored with the same value.
    logging_error: float = 0.1
    # The processing standard gives these three with their reasons, so a specification that
    # leaves them out and one built in code read the same values.
    mineralised_base_rate: float = field(
        default_factory=lambda: _standard_search("mineralised_base_rate")
    )
    target_reliability: float = field(
        default_factory=lambda: _standard_search("target_reliability")
    )
    target_prior_count: float = field(
        default_factory=lambda: _standard_search("target_prior_count")
    )
    # Judgement on precision: an information gain is a sampled estimate whose standard error
    # falls with the square root of the samples. At 4,096 samples it is about 0.01 nats for a
    # gain of about a third of a nat (tests/test_information_gain.py); at 512 it was nearly
    # three times that. Designs are scored on one stream of draws, so this error bears on a
    # gain's own value more than on the difference between two designs' gains. The time of an
    # estimate grows with the samples times the distinct predicted logs: over 2,100
    # realisations, 6 class categories and 28 bins, 4,096 samples took 19-300 ms against
    # 6-24 ms at 256, for 100 to 2,100 distinct logs (16 November 2026).
    information_samples: int = 4096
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
    # Judgement: defaults for holes without a downhole survey; no survey of the rigs and no
    # published rate stands behind them. Read together they are one assumption, a path that
    # turns by 1 degree per 100 m equally in every direction, stated for a hole inclined 60
    # degrees: a turn within the hole's vertical plane changes the dip by that angle, and the
    # same turn sideways changes the azimuth by the angle over the cosine of the inclination,
    # which is 2 degrees at 60. Replace both from downhole surveys once holes have them.
    sd_azimuth_deg_per_100m: float = 2.0
    sd_dip_deg_per_100m: float = 1.0
    # Judgement: how far a rig stands from its planned collar has not been measured (it would
    # take planned collars compared with their surveyed positions). 2 m on each axis allows
    # for the error of the set-out and a pad shifted off its peg, and is small beside a 25 m
    # grid cell, so a forecast should depend little on its exact value.
    setout_sd_m: float = 2.0
    hole_id_prefix: str = "ZDH"

    @classmethod
    def declared(cls, block: dict | None) -> TrajectorySearch:
        """The search a specification's ``designs.search`` declares, its defaults where it is
        absent. Its ``basis`` and the site declarations (:data:`SITE_DECLARATIONS`, read by
        ``collar_sites``) are not search settings."""

        return cls(**{k: v for k, v in (block or {}).items() if k not in _NOT_SETTINGS})

    def declared_channel(self) -> LoggingChannel:
        """How a log is read under these settings before any drilled interval measures it."""

        return logging_channel(self)[0]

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
        if not 0 < self.shallowest_inclination_deg <= 90:
            raise ValueError(
                "the shallowest inclination must be degrees below horizontal in (0, 90]"
            )
        if min(self.inclinations_deg) < self.shallowest_inclination_deg:
            raise ValueError(
                f"inclination {min(self.inclinations_deg):g} is flatter than the "
                f"{self.shallowest_inclination_deg:g} degrees below horizontal the drillers accept "
                "(designs.search.shallowest_inclination_deg)"
            )
        if not isinstance(self.bilinear_terrain, bool):
            raise ValueError("designs.search.bilinear_terrain must be true or false")
        if not 0 < self.logging_error < 0.5:
            raise ValueError("logging error must lie in (0, 0.5)")
        if not 0 <= self.mineralised_base_rate < 1 or not 0 <= self.target_reliability <= 1:
            raise ValueError(
                "the mineralised base rate must lie in [0, 1) and the target reliability in [0, 1]"
            )
        if not math.isfinite(self.target_prior_count) or self.target_prior_count < 0:
            raise ValueError("the target prior count must be finite and nonnegative")
        if self.initial_holes < 1 or self.reserve_holes < 0 or self.top_k < 1:
            raise ValueError("positive initial hole and top-k counts and nonnegative reserves")
        if any(not math.isfinite(v) or v < 0 for v in self.crossing_weights):
            raise ValueError("crossing weights must be finite and nonnegative")
        if not is_file_safe_hole_id(self.hole_id_prefix):
            raise ValueError("hole_id_prefix must be file-safe")
