"""Surface trenches as a field programme: where each is dug, across what, how, what it costs to
dig and sample, and what it would settle.

A drill hole is designed for ground deeper than the minimum target depth; the shallower ground
is tested by trenching. A trench is a straight line on the plan, dug from the surface to its
reach. It reads the cells of the calculation's grid that it reaches: the uppermost ground cell
of every column it crosses, which stands for the ground from the surface down, and on a grid
finer than the reach the cells whose top lies within it. What a trench reads is therefore a
plan layer, one value per column (:class:`TrenchLayer`), and the layer is all a trench design
needs of the realisations, so it is stored with the run and a finished run can be trenched
again from it.

Trenches are aimed at four kinds of ground (:class:`TrenchGround`): the target volumes that
reach the ground; the near misses and undecided volumes that do (a near miss too shallow for a
hole is tested here, the owner's decision of 24 November 2026); the glowing deposit-hypothesis
bodies that come within reach (``body_trenches``, the owner's request of 1 December 2026); and
the shallow ground that the declared surface evidence shares (IP sections, soil anomalies and
mapped veins by default), where at least two kinds of it argue for a target, whether or not any
realisation makes one there.

Each ground is crossed by lines over a half-turn of azimuths with the directions its own shape
names added; where its strike is known, from the declared plane, the measured and logged
attitudes near it, the mapped vein traces near it or its own tabular shape, in that order, only
lines near across strike are searched. Each line runs across the ground's footprint and on past
its edge into background at both ends. It is laid on the terrain metre by metre: dug as a trench
where the ground is no steeper than the trench limit, as a stepped trench up to the stepped
limit, as hand-dug pits at a spacing where it is steeper but no steeper than the pit limit, and
not dug where steeper still; an end in background that cannot be dug is cut short. A line is
refused only where it leaves the licence or the analysis extent, is too long, leaves the
terrain, or has nothing it can dig, where the specification declares an access
(``designs.search.access``, ``collar_sites``), where its dug stretch touches a no-go area or lies
farther than the declared distance from every track, and, where the vehicle reach applies
(``designs.search.reachability``, ``site_reach``), where no vehicle can drive to any point of its
dug stretch. The terrain is the calculation's, or a finer declared site terrain laid over it
(``designs.search.site_terrain``).

Each line's dug metres and pits are counted against the realisations: the expected target
metres, their spread, the chance it crosses target, and the information its channel samples
would give about the competing interpretations (``information.expected_information_gain``, the
measure the holes are chosen on), which is what it would settle. A ground whose best trench
would settle nothing (an information gain below ``minimum_information_nats``) is considered and
not proposed, its lines kept in the tables with the reason (the owner's decision of 25 November
2026); a deposit body's trench is not held to it, since its samples read the body its deposit
models are about, and only its lines that read the body's own columns are kept. The volume to
dig, the channel samples and, where the specification declares prices, the cost follow from the
plan. Nothing here is drawn at random except the readings the information gain samples, from the
run's fixed information stream.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.contracts import is_file_safe_hole_id
from mining_pipeline.core.drilling.information import information_words
from mining_pipeline.core.drilling.planning import _weighted_quantiles, collar_slopes
from mining_pipeline.core.drilling.trench_grounds import (
    DEPOSIT_BODY_GROUND,
    GROUND_KINDS,
    NEAR_MISS_GROUND,
    TARGET_GROUND,
    TrenchGround,
    TrenchLayer,
    axis_azimuth,
    grown_columns,
    reach_cells,
)
from mining_pipeline.strict_json import finite_or_none

__all__ = [
    "CONSIDERED",
    "GROUND_COLUMNS",
    "REFUSALS",
    "TRENCH_BASES",
    "TRENCH_COLUMNS",
    "TrenchCosts",
    "TrenchSearch",
    "design_trenches",
    "dig_plan",
    "ground_columns",
    "ground_strike",
    "reach_cells",
    "trench_columns",
]

#: Below this depth (1.52 m, 5 ft) a trench a person enters needs no protective system (US OSHA
#: 29 CFR 1926.652(a)(1)); a deeper one is costed with sloped walls.
PROTECTIVE_DEPTH_M = 1.52
#: How each metre of a line is dug, from the gentlest ground to the steepest.
TRENCH, STEPPED, PIT, NONE = 0, 1, 2, 3
#: The status of a ground, and of its lines, whose best trench would settle nothing in the
#: models: it is listed with the reason and not proposed.
CONSIDERED = "considered, not proposed"

#: The surface evidence whose agreement makes a shared anomaly, by default: each family names the
#: target sources and the mapped trace types that count for it (the owner's request of 20
#: November 2026: shallow targets the IP sections, soil anomalies and mapped veins share).
SHARED_EVIDENCE = {
    "IP sections": {"sources": ["ip"]},
    "soil anomalies": {"sources": ["surface"]},
    "mapped veins": {"sources": ["structure"], "traces": ["vein"]},
}


@dataclass(frozen=True)
class TrenchCosts:
    """The prices a specification declares for trenching (``designs.trenches.costs``); none by
    default, and a trench is costed only where a price per metre or per cubic metre is
    declared."""

    per_m_usd: float | None = None
    per_m3_usd: float | None = None
    per_sample_usd: float | None = None
    per_pit_usd: float | None = None
    basis: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        for name in ("per_m_usd", "per_m3_usd", "per_sample_usd", "per_pit_usd"):
            value = getattr(self, name)
            if value is not None and not (math.isfinite(float(value)) and float(value) >= 0):
                raise ValueError(f"designs.trenches.costs.{name} must be a nonnegative number")
        if self.declared and not self.basis:
            raise ValueError("designs.trenches.costs declares prices without their basis")

    @property
    def declared(self) -> bool:
        return any(
            getattr(self, name) is not None
            for name in ("per_m_usd", "per_m3_usd", "per_sample_usd", "per_pit_usd")
        )

    def cost(self, *, ground_m: float, volume_m3: float, samples: int, pits: int):
        """The cost of a trench and what it leaves out, or None and why where no price per
        metre or per cubic metre is declared."""

        if self.per_m_usd is None and self.per_m3_usd is None:
            return None, "no cost: designs.trenches.costs declares no price per metre or per m3"
        total = 0.0
        parts, left = [], []
        if self.per_m_usd is not None:
            total += ground_m * float(self.per_m_usd)
            parts.append(f"{ground_m:.0f} m at USD {float(self.per_m_usd):g}")
        if self.per_m3_usd is not None:
            total += volume_m3 * float(self.per_m3_usd)
            parts.append(f"{volume_m3:.0f} m3 at USD {float(self.per_m3_usd):g}")
        if self.per_pit_usd is not None and pits:
            total += pits * float(self.per_pit_usd)
            parts.append(f"{pits} pits at USD {float(self.per_pit_usd):g}")
        elif pits and self.per_m3_usd is None:
            left.append(f"{pits} pits (no price per pit or per m3)")
        if self.per_sample_usd is not None:
            total += samples * float(self.per_sample_usd)
            parts.append(f"{samples} samples at USD {float(self.per_sample_usd):g}")
        elif samples:
            left.append(f"{samples} samples (no price per sample)")
        words = "; ".join(parts) + (f"; not costed: {', '.join(left)}" if left else "")
        return total, words


@dataclass(frozen=True)
class TrenchSearch:
    """How trenches are searched, dug, sampled and costed; every default's basis is stated in
    :data:`TRENCH_BASES`. ``offset_step_m`` left out is half the grid's cell."""

    reach_m: float = 3.0
    background_margin_m: float = 10.0
    maximum_slope_deg: float = 20.0
    stepped_slope_deg: float = 30.0
    pit_slope_deg: float = 34.0
    pit_spacing_m: float = 10.0
    maximum_length_m: float = 300.0
    azimuth_step_deg: float = 10.0
    strike_tolerance_deg: float | None = 30.0
    offset_step_m: float | None = None
    step_m: float = 1.0
    options_per_region: int = 3
    screen_lines: int = 60
    minimum_information_nats: float = 0.0001
    trench_id_prefix: str = "TR"
    width_m: float = 1.0
    wall_slope_h_per_v: float = 1.0
    pit_width_m: float = 1.0
    pit_depth_m: float = 1.5
    sample_in_ground_m: float = 1.0
    sample_background_m: float = 2.0
    attitude_types: tuple[str, ...] = ("vein", "fault")
    attitude_radius_m: float = 250.0
    shared_evidence: Mapping[str, Mapping[str, Any]] = field(
        default_factory=lambda: json.loads(json.dumps(SHARED_EVIDENCE))
    )
    shared_minimum: int = 2
    shared_grounds: int = 6
    costs: TrenchCosts = field(default_factory=TrenchCosts)
    basis: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        costs: Any = self.costs
        if isinstance(costs, Mapping):
            object.__setattr__(
                self, "costs", TrenchCosts(**{str(key): item for key, item in costs.items()})
            )
        object.__setattr__(self, "attitude_types", tuple(str(t) for t in self.attitude_types))
        positive = (
            self.reach_m,
            self.maximum_length_m,
            self.azimuth_step_deg,
            self.step_m,
            self.maximum_slope_deg,
            self.pit_spacing_m,
            self.width_m,
            self.pit_width_m,
            self.pit_depth_m,
            self.sample_in_ground_m,
            self.sample_background_m,
            self.attitude_radius_m,
        )
        if any(not math.isfinite(v) or v <= 0 for v in positive):
            raise ValueError(
                "trench reach, length, azimuth step, step, slope, pit spacing and size, width, "
                "sample lengths and attitude radius must be positive"
            )
        if not math.isfinite(self.background_margin_m) or self.background_margin_m < 0:
            raise ValueError("the trench background margin must be finite and nonnegative")
        if not math.isfinite(self.wall_slope_h_per_v) or self.wall_slope_h_per_v < 0:
            raise ValueError("the trench wall slope must be finite and nonnegative")
        if self.offset_step_m is not None and not (
            math.isfinite(self.offset_step_m) and self.offset_step_m > 0
        ):
            raise ValueError("the trench offset step must be positive")
        if not self.maximum_slope_deg <= self.stepped_slope_deg <= self.pit_slope_deg < 90:
            raise ValueError(
                "the trench slope limits must rise from the trench to the stepped trench to the "
                "pits, all below 90 degrees"
            )
        if self.strike_tolerance_deg is not None and not 0 <= self.strike_tolerance_deg <= 90:
            raise ValueError("the trench strike tolerance must lie between 0 and 90 degrees")
        if self.options_per_region < 1 or self.screen_lines < 1:
            raise ValueError("at least one trench option per region and one screened line")
        if not (
            math.isfinite(self.minimum_information_nats) and self.minimum_information_nats >= 0
        ):
            raise ValueError("the trench's minimum information must be finite and nonnegative")
        if self.shared_minimum < 1 or self.shared_grounds < 0:
            raise ValueError("a shared anomaly needs at least one kind of evidence")
        for name, family in self.shared_evidence.items():
            unknown = set(family) - {"sources", "traces"}
            if unknown or not (family.get("sources") or family.get("traces")):
                raise ValueError(
                    f"designs.trenches.shared_evidence.{name} names target sources (sources) "
                    "and mapped trace types (traces), and at least one of them"
                )
        if not is_file_safe_hole_id(self.trench_id_prefix):
            raise ValueError("trench_id_prefix must be file-safe")

    @classmethod
    def declared(cls, block: dict | None) -> TrenchSearch:
        """The settings a specification's ``designs.trenches`` block declares, the defaults where
        it declares none."""

        return cls(**(block or {}))

    def offset(self, cell: float) -> float:
        return float(self.offset_step_m) if self.offset_step_m is not None else cell / 2.0

    def section_m2(self) -> float:
        """The trench's cross-section: its width over its reach, with walls sloped at
        ``wall_slope_h_per_v`` on each side where the reach needs a protective system."""

        depth = self.reach_m
        slope = self.wall_slope_h_per_v if depth > PROTECTIVE_DEPTH_M else 0.0
        return depth * (self.width_m + slope * depth)

    def pit_m3(self) -> float:
        return self.pit_width_m * self.pit_width_m * self.pit_depth_m

    def record(self, cell: float) -> dict:
        values = asdict(self)
        values.pop("basis")
        values["costs"].pop("basis")
        values["costs_basis"] = self.costs.basis
        values["offset_step_m"] = self.offset(cell)
        values["attitude_types"] = list(self.attitude_types)
        values["section_m2"] = self.section_m2()
        values["pit_m3"] = self.pit_m3()
        return values


#: Why each setting has its default; a specification states its own values' basis in ``basis``.
TRENCH_BASES = {
    "reach_m": (
        "Judgement (the owner, 18 November 2026: trenches are dug 1-3 m deep, to bedrock): the "
        "deepest ground a trench samples, the top of that range, and the depth it is costed to. "
        "A cell is in reach where it is the uppermost ground cell of its column, which stands "
        "for the ground from the surface down because the surface sources enter the model "
        "there and the model holds nothing above it (target_sources.surface_source), or where "
        "its top lies within this depth of the ground. Trenching and its safety: Marjoribanks "
        "2010, Geological Methods in Mineral Exploration and Mining, 2nd ed., Springer, chapter "
        "4."
    ),
    "background_margin_m": (
        "Judgement: how far each end runs past the outer edge of the footprint's outermost cell "
        "into ground the model does not call target, so the trench exposes the contact and "
        "samples background on both sides; 10 m is several channel samples of 1-2 m past the "
        "edge. The edge is known only to a grid cell, which the footprint's growth by "
        "designs.search.region_dilation_cells already counts as possible target. An end that "
        "cannot be dug is cut short rather than refused."
    ),
    "maximum_slope_deg": (
        "Judgement: the steepest terrain an excavator digs a trench on, over the calculation's "
        "25 m slope baseline (planning.collar_slopes). Operators' manuals rate a crawler "
        "excavator's climbing at about 35 degrees but limit travel to 30 degrees or less (Case "
        "CX300C) and recommend working below 15 (XCMG XE17U); 20 degrees keeps the machine well "
        "inside the travel limit while it digs along the slope. Drill pads keep 15 "
        "(designs.search). Not measured on the licence's ground."
    ),
    "stepped_slope_deg": (
        "Judgement: steeper than the trench limit and up to the excavator's rated travel limit "
        "of 30 degrees (Case CX300C), a trench is cut as a stepped (benched) trench, the "
        "machine working from level steps cut along the line; it is costed as a trench along "
        "its ground length."
    ),
    "pit_slope_deg": (
        "Judgement: steeper than the stepped limit and up to 34 degrees, the stretch is sampled "
        "by hand-dug pits; 34 degrees is the steepest slope US OSHA allows for the walls of an "
        "excavation in the least stable soil (Type C, 1.5 horizontal to 1 vertical; 29 CFR 1926 "
        "Subpart P, Appendix B), near the angle of repose of loose ground, and steeper ground "
        "is left undug."
    ),
    "pit_spacing_m": (
        "Judgement: one pit every 10 m along a stretch too steep for a trench, at least two in "
        "every 25 m cell it crosses; a dug stretch shorter than this between steeper ground is "
        "pitted too, since a few metres of trench between steep stretches cannot be reached by "
        "the machine, and steeper ground shorter than this between two dug stretches is dug "
        "through as a stepped trench, which the machine benches across."
    ),
    "maximum_length_m": (
        "Judgement: the longest line designed, 300 m, the longest scout hole the drill "
        "specifications allow (designs.search.maximum_length_m), a comparable commitment; a "
        "footprint whose crossing needs more is crossed in another direction or not at all. No "
        "excavation rate stands behind it."
    ),
    "azimuth_step_deg": (
        "Judgement: azimuths swept every 10 degrees over half a turn (a trench line has no "
        "direction), as the hole search sweeps its azimuths; the directions the ground's own "
        "shape and its strike name are added exactly."
    ),
    "strike_tolerance_deg": (
        "Judgement, after the common practice of laying a trench across the strike of what it "
        "tests so that it exposes the full width and both contacts: where the ground has a "
        "strike only azimuths within 30 degrees of across it are searched; along strike a "
        "trench would cross more target metres and show neither contact. The strike is, in "
        "order: the plane designs.geometry.plane declares; the Fisher (1953) mean of the "
        "measured and logged attitudes of attitude_types within attitude_radius_m of the "
        "ground (geology.structures, its trench logs included); the length-weighted axial mean "
        "of the mapped vein and fault traces within that radius; the ground's own tabular plane "
        "(planning.region_geometry). A ground with none, or a horizontal plane, is searched at "
        "every azimuth; null searches every azimuth everywhere."
    ),
    "attitude_types": (
        "Judgement: veins and faults, the structures mineralisation follows (at Zuun half of "
        "the composites in logged crush and breccia zones reach follow-up grade, against a "
        "twelfth elsewhere), give the strike a trench is laid across."
    ),
    "attitude_radius_m": (
        "Judgement: attitudes and traces within 250 m of a ground's footprint, ten grid cells "
        "and the analysis extent's buffer, are taken as its structure."
    ),
    "offset_step_m": (
        "Judgement: parallel lines every half grid cell across the footprint, so each of its "
        "columns is crossed by at least two lines of every azimuth."
    ),
    "step_m": (
        "Each line is read every metre, so the cells it crosses and the ground it is dug on are "
        "counted to the metre; a grid cell is 25 m."
    ),
    "options_per_region": (
        "Judgement: the three best distinct trenches of each ground are kept as options and a "
        "programme takes the best of each; two trenches are distinct where somewhere they lie "
        "at least a grid cell apart (their Hausdorff distance), since closer ones read the "
        "same cells."
    ),
    "screen_lines": (
        "Judgement: the information gain, a sampled estimate, is computed for the 60 lines of "
        "each ground that cross the most target (then the most mean belief) in their dug "
        "metres, as the hole search screens its paths (designs.search.screen_paths) before "
        "scoring them in full."
    ),
    "ranking": (
        "The owner's decision of 24 November 2026: trenches are ranked by what they would "
        "settle. Each line's channel samples are read through the run's logging channel "
        "(information.logging_channel, the holes' own), one reading per column of each dug "
        "stretch and one per pit, and its expected information gain about the competing "
        "interpretations (information.expected_information_gain; Lindley 1956) ranks it, then "
        "its expected target metres, then the mean belief it crosses, then the shorter. The "
        "programme takes each ground's best line and is ranked the same way."
    ),
    "minimum_information_nats": (
        "The owner's decision of 25 November 2026: a trench whose channel samples would settle "
        "nothing in the models is not proposed; its ground is listed as considered, not "
        "proposed, with the reason, and its lines stay in the tables (at Nogoon Tolgoi on 24 "
        "November six shared-anomaly trenches would have told nothing of the interpretations, "
        "0.0000 nats, where no plausible model makes a target). Judgement: settling nothing is "
        "an expected gain below 0.0001 nats, the fourth decimal of a nat to which the trenches "
        "are ranked (ranking); the sampled estimates of such lines lie within their standard "
        "error of zero (1e-16 to 5e-7 nats at Nogoon Tolgoi, against 0.066-0.075 nats for its "
        "near misses). A target volume's trench is held to it too: one that settles nothing "
        "tells the models nothing they do not all predict."
    ),
    "trench_id_prefix": (
        "The programme trenches across target volumes are named <prefix>-01, -02, ... in "
        "programme order, as designs.search.hole_id_prefix names the holes; a trench across a "
        "near miss, undecided volume, deposit-hypothesis body or shared anomaly is named after "
        "its ground (<prefix>-NM01 tests NM01, <prefix>-DB01 the body of DB01, <prefix>-SA02 "
        "tests SA02), so its id says what kind of ground it tests and which."
    ),
    "width_m": (
        "Judgement: a trench 1.0 m wide at its floor, wide enough to enter and to log and "
        "channel-sample a wall, the dimensions the 3-D view draws a logged trench with where "
        "its log records none."
    ),
    "wall_slope_h_per_v": (
        "Judgement: below the 1.52 m at which a trench a person enters needs a protective "
        "system (US OSHA 29 CFR 1926.652(a)(1)), its walls are costed sloped at 1 horizontal to "
        "1 vertical (45 degrees), the slope OSHA allows in Type B soil (29 CFR 1926 Subpart P, "
        "Appendix B); a trench cut entirely in stable rock needs none, so the volume is an "
        "upper bound. At the 3 m reach the section is 3 x (1 + 3) = 12 m2."
    ),
    "pit_width_m": (
        "Judgement: a hand-dug pit 1.0 m square, room for one person to dig and sample it."
    ),
    "pit_depth_m": (
        "Judgement: pits are dug to 1.5 m, short of the 1.52 m at which a protective system "
        "is needed (US OSHA 29 CFR 1926.652(a)(1)); at a 25 m grid a pit reads the same "
        "uppermost ground cell a trench does."
    ),
    "sample_in_ground_m": (
        "Judgement: channel samples 1 m long where the trench crosses the ground it tests (its "
        "grown footprint), the shorter end of the 1-2 m channel samples of common practice "
        "(Marjoribanks 2010, chapter 4), so the mineralised interval is resolved."
    ),
    "sample_background_m": (
        "Judgement: channel samples 2 m long in the background, the longer end of the same "
        "range; a pit gives one channel sample down one wall. The geologist splits samples at "
        "logged contacts, so the count is a planning figure."
    ),
    "shared_evidence": (
        "The owner's request of 20 November 2026: trenches also aim at shallow ground that the "
        "IP sections, soil anomalies and mapped veins share, not only the drill targets' "
        "footprints. Each family names the target sources (by their names in the run) and the "
        "mapped trace types (geology.structures traces) that count for it. A source argues for "
        "a column where, in a cell a trench reads there, its mean target mass over the "
        "realisations exceeds its mean mass against the target; a trace counts where it "
        "crosses the column."
    ),
    "shared_minimum": (
        "Judgement: a shared anomaly is a connected group of columns where at least two of the "
        "families argue for a target, two independent kinds of evidence agreeing; one alone is "
        "what the target volumes and near misses already weigh."
    ),
    "shared_grounds": (
        "Judgement: at most six shared anomalies, those with the most families agreeing and "
        "then the highest summed mean belief, the number of near misses the survey design "
        "considers (designs.surveys.maximum_regions); a shared anomaly that touches a target or "
        "near-miss footprint is that ground and is not counted again."
    ),
    "costs": (
        "No price is assumed: a trench is costed only where designs.trenches.costs declares a "
        "price per metre (on its dug ground length) or per cubic metre (on its volume, pits "
        "included), with per sample and per pit prices added where declared, each with its "
        "basis. Without them a trench states its volume and samples and that it has no cost."
    ),
}

#: The columns of ``Trench_Designs.csv``, so a run with no trench still writes them.
TRENCH_COLUMNS = (
    "design_id",
    "trench_id",
    "programme",
    "programme_rank",
    "region_id",
    "ground_kind",
    "option_rank",
    "orientation",
    "azimuth_deg",
    "strike_deg",
    "strike_source",
    "angle_to_strike_deg",
    "length_m",
    "ground_length_m",
    "line_length_m",
    "start_easting",
    "start_northing",
    "start_rl_m",
    "end_easting",
    "end_northing",
    "end_rl_m",
    "slope_handling",
    "trench_m",
    "stepped_m",
    "pits",
    "undug_m",
    "shortened_m",
    "pieces",
    "pit_chainages_m",
    "volume_m3",
    "trench_volume_m3",
    "pit_volume_m3",
    "samples",
    "trench_samples",
    "pit_samples",
    "cost_usd",
    "cost_basis",
    "status",
    "information_gain_nats",
    "information_gain_se_nats",
    "expected_target_m",
    "target_m_p10",
    "target_m_p50",
    "target_m_p90",
    "crossing_fraction",
    "expected_target_m_per_m",
    "belief_m",
    "footprint_m",
    "persistence_max",
    "regions_crossed",
    "target_m_by_region",
    "slope_max_deg",
    "slope_mean_deg",
    "reach_m",
    "background_margin_m",
    "purpose",
)

#: The columns of ``Trench_Grounds.csv``: every ground considered, trenched or not.
GROUND_COLUMNS = (
    "ground_id",
    "ground_kind",
    "ground_status",
    "holds",
    "cells_in_reach",
    "footprint_columns",
    "persistence_max_in_reach",
    "expected_target_cells_in_reach",
    "belief_max_in_reach",
    "families",
    "depth_top_m",
    "centroid_easting",
    "centroid_northing",
    "strike_deg",
    "strike_source",
    "strike_record",
    "candidates",
    "too_long",
    "outside_boundary",
    "off_terrain",
    "too_steep",
    "feasible",
    "options",
    "programme_trench",
    "status",
    "reason",
)

#: Why a candidate line is refused, as :meth:`_Scorer.score` names it.
REFUSALS = ("too_long", "outside_boundary", "off_terrain", "too_steep")
#: Why a declared access (``designs.search.access``) refuses a line, counted per ground only
#: where one is declared: its dug stretch touches a no-go area, or lies wholly farther than the
#: declared distance from every track.
ACCESS_REFUSALS = ("in_no_go", "beyond_track")
#: Why the vehicle reach (``designs.search.reachability``) refuses a line, counted per ground
#: only where it applies: no vehicle can drive to any point of its dug stretch.
REACH_REFUSALS = ("unreachable",)


# --------------------------------------------------------------------------- footprints and strike


@dataclass
class _Footprint:
    """A ground's columns on the plan: their union of squares, weighted centre, and the columns
    its trenches count it in (grown sideways by the region dilation)."""

    polygon: Any
    centroid: np.ndarray
    grown: np.ndarray


def _footprint(layer: TrenchLayer, ground: TrenchGround, dilation: int) -> _Footprint:
    from shapely.geometry import box
    from shapely.ops import unary_union

    xs, ys = layer.centres()
    half = layer.cell / 2.0
    positions = ground.columns
    squares = [box(xs[p] - half, ys[p] - half, xs[p] + half, ys[p] + half) for p in positions]
    mass = ground.weight if ground.weight.sum() > 0 else np.ones(len(positions))
    return _Footprint(
        polygon=unary_union(squares),
        centroid=np.array([xs[positions] @ mass, ys[positions] @ mass]) / mass.sum(),
        grown=grown_columns(layer, positions, dilation),
    )


def _angle_to_strike(azimuth: float, strike: float | None) -> float:
    if strike is None:
        return float("nan")
    gap = abs((azimuth - strike) % 180.0)
    return float(min(gap, 180.0 - gap))


def ground_strike(ground: TrenchGround, footprint: _Footprint, search: TrenchSearch, *,
                  measured=None, traces=None) -> tuple[float | None, str, dict[str, Any]]:  # fmt: skip
    """The strike a ground's trenches are laid across, where it came from and its record: the
    declared plane, else the measured and logged attitudes of ``search.attitude_types`` near
    the ground (their Fisher mean), else the mapped traces of those types near it (their
    length-weighted axial mean), else the ground's own tabular plane."""

    from mining_pipeline.core.geology.orientation_statistics import axial_mean

    if ground.plane_source == "declared plane":
        return ground.plane_strike, "declared plane", {}
    near = footprint.polygon.buffer(search.attitude_radius_m)
    if measured is not None and len(measured):
        from shapely import points

        chosen = measured[measured["type"].astype(str).isin(list(search.attitude_types))]
        if len(chosen):
            inside = near.contains(
                points(chosen["easting"].to_numpy(float), chosen["northing"].to_numpy(float))
            )
            chosen = chosen[np.asarray(inside, bool)]
        if len(chosen) >= 2:
            from mining_pipeline.core.drilling.measured_plane import measured_plane

            plane = measured_plane(chosen, types=search.attitude_types)
            if plane["dip_deg"] > 1e-6:
                strike = (plane["dip_azimuth_deg"] - 90.0) % 180.0
                plane.pop("measurements", None)
                # A trench log's planes are placed along its trench; a layer's own points are
                # recorded where they were read.
                logged = (
                    int((chosen["georeference"].astype(str) != "recorded").sum())
                    if "georeference" in chosen
                    else 0
                )
                return float(strike), "measured attitudes", {**plane, "logged_in_trenches": logged}
        elif len(chosen) == 1:
            row = chosen.iloc[0]
            if float(row["dip_deg"]) > 1e-6:
                strike = (float(row["dip_direction_deg"]) - 90.0) % 180.0
                return float(strike), "measured attitudes", {
                    "count": 1,
                    "dip_azimuth_deg": float(row["dip_direction_deg"]),
                    "dip_deg": float(row["dip_deg"]),
                    "types": [str(row["type"])],
                }  # fmt: skip
    if traces is not None and len(traces):
        chosen = traces[traces["type"].astype(str).isin(list(search.attitude_types))]
        azimuths, lengths = [], []
        for geometry in chosen.geometry:
            clipped = geometry.intersection(near)
            for line in getattr(clipped, "geoms", [clipped]):
                coords = np.asarray(getattr(line, "coords", []))
                if len(coords) < 2:
                    continue
                steps = np.diff(coords[:, :2], axis=0)
                length = np.hypot(steps[:, 0], steps[:, 1])
                keep = length > 0
                azimuths += list(np.degrees(np.arctan2(steps[keep, 0], steps[keep, 1])) % 180.0)
                lengths += list(length[keep])
        if azimuths:
            mean, resultant = axial_mean(azimuths, lengths)
            return float(mean), "mapped traces", {
                "segments": len(azimuths),
                "length_m": round(float(np.sum(lengths)), 1),
                "mean_resultant_length": round(float(resultant), 3),
                "types": list(search.attitude_types),
            }  # fmt: skip
    if ground.plane_strike is not None:
        return ground.plane_strike, ground.plane_source, {}
    return None, "", {}


def _azimuths(ground: TrenchGround, footprint: _Footprint, layer: TrenchLayer, strike,
              search: TrenchSearch) -> dict[float, str]:  # fmt: skip
    """The azimuths searched for a ground, each with what names it: the half-turn sweep, with
    the directions its shape names added (across and along its cells' and its footprint's long
    axes, across and along strike); where it has a strike only those within
    ``strike_tolerance_deg`` of across it are kept."""

    found: dict[float, str] = {
        round(float(a), 6): "swept" for a in np.arange(0.0, 180.0 - 1e-9, search.azimuth_step_deg)
    }
    named: dict[float, str] = {}

    def add(azimuth: float, words: str) -> None:
        named.setdefault(round(azimuth % 180.0, 6), words)

    if strike is not None:
        add(strike + 90.0, "across strike")
        add(strike, "along strike")
    for azimuth, words in ground.axes.items():
        add(azimuth, words)
    if len(ground.columns) >= 2:
        xs, ys = layer.centres()
        points = np.c_[xs[ground.columns], ys[ground.columns]] - footprint.centroid
        mass = ground.weight if ground.weight.sum() > 0 else np.ones(len(points))
        values, vectors = np.linalg.eigh((points * mass[:, None]).T @ points)
        if values[-1] > values[0] * (1 + 1e-9):
            major = vectors[:, -1]
            add(axis_azimuth(major) + 90.0, "across the footprint's long axis")
            add(axis_azimuth(major), "along the footprint's long axis")
    found.update(named)
    if strike is not None and search.strike_tolerance_deg is not None:
        found = {
            azimuth: words
            for azimuth, words in found.items()
            if _angle_to_strike(azimuth, strike) >= 90.0 - search.strike_tolerance_deg - 1e-9
        }
    return found


def _lines(footprint: _Footprint, azimuths: dict[float, str], search: TrenchSearch, cell: float):
    """Every candidate line: (azimuth, orientation, start, end, metres across the footprint,
    distance from the footprint's centre)."""

    from shapely.geometry import LineString

    polygon = footprint.polygon
    reach = math.hypot(*np.subtract(polygon.bounds[2:], polygon.bounds[:2])) + 2 * cell
    step = search.offset(cell)
    parts = [polygon] if polygon.geom_type == "Polygon" else list(polygon.geoms)
    corners = np.asarray([point for part in parts for point in part.exterior.coords])[:, :2]
    for azimuth, words in sorted(azimuths.items()):
        a = math.radians(azimuth)
        along = np.array([math.sin(a), math.cos(a)])
        across = np.array([along[1], -along[0]])
        spread = (corners - footprint.centroid) @ across
        for k in range(math.floor(spread.min() / step), math.ceil(spread.max() / step) + 1):
            centre = footprint.centroid + k * step * across
            probe = LineString([centre - reach * along, centre + reach * along])
            crossed = probe.intersection(polygon)
            if crossed.is_empty or crossed.length <= 0:
                continue
            points = np.asarray(
                [p for piece in getattr(crossed, "geoms", [crossed]) for p in piece.coords]
            )[:, :2]
            t = (points - centre) @ along
            t0 = float(t.min()) - search.background_margin_m
            t1 = float(t.max()) + search.background_margin_m
            yield (
                azimuth, words, centre + t0 * along, centre + t1 * along, float(crossed.length),
                abs(k) * step,
            )  # fmt: skip


# --------------------------------------------------------------------------- digging a line


def dig_plan(slopes: np.ndarray, in_ground: np.ndarray, spacing: float, search: TrenchSearch):
    """How a line read in samples ``spacing`` metres long is dug: ``dug`` (the samples dug as
    trench), ``kind`` of each (:data:`TRENCH`, :data:`STEPPED`, :data:`PIT`, :data:`NONE` by its
    ``slopes``) and the samples a pit is dug at, or None where nothing can be dug.

    The stretch from the first to the last sample in the ground (``in_ground``) is dug as trench
    where the ground is no steeper than the stepped limit; the background beyond it at each end
    is dug outward from the ground's edge until the first sample too steep for that, where the
    line is cut short. Steeper ground shorter than the pit spacing between two dug stretches is
    dug through as a stepped trench, and a dug stretch shorter than the pit spacing is then not
    dug as trench. Within
    the ground's stretch, ground not dug as trench but no steeper than the pit limit is sampled
    by pits at the pit spacing."""

    slopes = np.asarray(slopes, float)
    kind = np.select(
        [slopes <= search.maximum_slope_deg, slopes <= search.stepped_slope_deg,
         slopes <= search.pit_slope_deg],
        [TRENCH, STEPPED, PIT],
        NONE,
    )  # fmt: skip
    inside = np.flatnonzero(in_ground)
    if not len(inside):
        return None
    first, last = int(inside[0]), int(inside[-1])
    diggable = kind <= STEPPED
    dug = np.zeros(len(kind), bool)
    dug[first : last + 1] = diggable[first : last + 1]
    k = first - 1
    while k >= 0 and diggable[k] and dug[k + 1]:
        dug[k] = True
        k -= 1
    k = last + 1
    while k < len(kind) and diggable[k] and dug[k - 1]:
        dug[k] = True
        k += 1
    shortest = max(1, int(math.ceil(search.pit_spacing_m / spacing - 1e-9)))
    runs = _runs(dug)
    for (_, stop), (start, _) in zip(runs, runs[1:], strict=False):
        if start - stop < shortest:
            dug[stop:start] = True
            kind[stop:start] = STEPPED
    for start, stop in _runs(dug):
        if stop - start < shortest:
            dug[start:stop] = False
    pits: list[int] = []
    gap = max(1, int(round(search.pit_spacing_m / spacing)))
    open_ground = np.zeros(len(kind), bool)
    open_ground[first : last + 1] = (~dug[first : last + 1]) & (kind[first : last + 1] <= PIT)
    for start, stop in _runs(open_ground):
        # Pits stand at the spacing, centred in their stretch so a short stretch is sampled in
        # its middle.
        length = stop - start
        count = max(1, int(length // gap) + (1 if length % gap else 0))
        offset = (length - (count - 1) * gap) / 2.0
        for n in range(count):
            at = int(min(stop - 1, max(start, round(start + offset + n * gap - 0.5))))
            pits.append(at)
    if not dug.any() and not pits:
        return None
    return {"dug": dug, "kind": kind, "pits": sorted(set(pits)), "first": first, "last": last}


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """The contiguous runs of true samples, as (start, stop) index pairs."""

    mask = np.asarray(mask, bool)
    if not mask.any():
        return []
    padded = np.concatenate([[False], mask, [False]])
    edges = np.flatnonzero(np.diff(padded.astype(int)))
    return list(zip(edges[::2].tolist(), edges[1::2].tolist(), strict=True))


class _Scorer:
    """Reads a line against the layer: the columns its dug samples and pits cross, the terrain
    under it, and what it would cost to dig and sample."""

    def __init__(self, layer: TrenchLayer, footprints, terrain, boundary, search: TrenchSearch,
                 channel, seed, samples: int, access=None, reach=None):  # fmt: skip
        self.layer, self.terrain, self.boundary, self.search = layer, terrain, boundary, search
        self.channel, self.seed, self.samples = channel, seed, int(samples)
        self.access, self.reach = access, reach
        self.lookup = layer.lookup()
        self.columns_target = layer.targets(np.arange(len(layer.columns))).astype(float)
        self.member = {name: np.isin(np.arange(len(layer.columns)), f.grown)
                       for name, f in footprints.items()}  # fmt: skip
        #: Each deposit body's own columns, ungrown: a line tests a body only where it reads one.
        self.own: dict[str, np.ndarray] = {}

    def _positions(self, xy: np.ndarray) -> np.ndarray:
        layer = self.layer
        nx, ny = layer.plan_shape
        i = np.floor((xy[:, 0] - layer.origin[0]) / layer.cell).astype(int)
        j = np.floor((xy[:, 1] - layer.origin[1]) / layer.cell).astype(int)
        on = (i >= 0) & (i < nx) & (j >= 0) & (j < ny)
        return np.where(on, self.lookup[np.where(on, i * ny + j, 0)], -1)

    def score(self, start, end, ground_id: str) -> dict | str:
        """The line's row, or the reason it is refused (one of :data:`REFUSALS`, of
        :data:`ACCESS_REFUSALS` where an access is declared, or of :data:`REACH_REFUSALS` where
        the vehicle reach applies)."""

        from shapely.geometry import LineString

        search, layer, weights = self.search, self.layer, self.layer.weights
        length = float(np.hypot(*(end - start)))
        if length > search.maximum_length_m + 1e-9:
            return "too_long"
        if not self.boundary.covers(LineString([start, end])):
            return "outside_boundary"
        count = max(1, int(math.ceil(length / search.step_m)))
        spacing = length / count
        along = (end - start) / length
        t = (np.arange(count) + 0.5) * spacing
        xy = start[None, :] + t[:, None] * along[None, :]
        edges = start[None, :] + (np.arange(count + 1) * spacing)[:, None] * along[None, :]
        ground = np.asarray(self.terrain(edges[:, 0], edges[:, 1]), float)
        slopes = collar_slopes(self.terrain, xy[:, 0], xy[:, 1])
        if not (np.isfinite(ground).all() and np.isfinite(slopes).all()):
            return "off_terrain"
        positions = self._positions(xy)
        mine = self.member[ground_id]
        in_ground = (positions >= 0) & mine[np.maximum(positions, 0)]
        plan = dig_plan(slopes, in_ground, spacing, search)
        if plan is None:
            return "too_steep"
        dug, kind, pits = plan["dug"], plan["kind"], plan["pits"]
        rise = np.diff(ground)
        ground_len = np.hypot(spacing, rise)
        # The metres a trench or pit exposes, by sample: a dug sample its length, a pit its
        # width; the columns read where they lie inside the layer.
        exposed = np.where(dug, spacing, 0.0)
        exposed[pits] += search.pit_width_m
        read = (exposed > 0) & (positions >= 0)
        counts = np.bincount(positions[read], weights=exposed[read], minlength=len(layer.columns))
        metres = self.columns_target @ counts
        by_region = {
            name: round(float(weights @ (self.columns_target[:, mask] @ counts[mask])), 3)
            for name, mask in self.member.items()
        }
        by_region = {name: value for name, value in by_region.items() if value > 0}
        q10, q50, q90 = _weighted_quantiles(metres, weights, (0.1, 0.5, 0.9))
        expected = float(weights @ metres)
        sampled = np.flatnonzero(dug | np.isin(np.arange(count), pits))
        lo, hi = int(sampled[0]), int(sampled[-1])
        dug_start = start + (lo * spacing) * along
        dug_end = start + ((hi + 1) * spacing) * along
        dug_line = LineString([dug_start, dug_end])
        access = {}
        if self.access is not None:
            refused = self.access.line_refusal(dug_line)
            if refused:
                return refused
            access = self.access.line_fields(dug_line)
        if self.reach is not None:
            refused = self.reach.line_refusal(dug_line)
            if refused:
                return refused
            access.update(self.reach.line_fields(dug_line))
        dug_length = (hi + 1 - lo) * spacing
        stepped = dug & (kind == STEPPED)
        core = np.zeros(count, bool)
        core[plan["first"] : plan["last"] + 1] = True
        undug_core = core & ~dug & ~np.isin(np.arange(count), pits)
        trench_ground_m = float(ground_len[dug].sum())
        section = search.section_m2()
        trench_volume = trench_ground_m * section
        pit_volume = len(pits) * search.pit_m3()
        trench_samples = 0
        for a, b in _runs(dug):
            inside = float(in_ground[a:b].sum() * spacing)
            outside = float((b - a) * spacing) - inside
            trench_samples += int(math.ceil(inside / search.sample_in_ground_m - 1e-9))
            trench_samples += int(math.ceil(outside / search.sample_background_m - 1e-9))
        samples = trench_samples + len(pits)
        cost, cost_words = search.costs.cost(
            ground_m=trench_ground_m,
            volume_m3=trench_volume + pit_volume,
            samples=samples,
            pits=len(pits),
        )
        margin = (~core) & ~dug
        shortened = float(margin.sum() * spacing)
        pieces = [
            [round((a - lo) * spacing, 1), round((b - lo) * spacing, 1),
             "stepped trench" if stepped[a:b].any() else "trench"]
            for a, b in _runs(dug)
        ]  # fmt: skip
        pit_at = [round((p + 0.5 - lo) * spacing, 1) for p in pits]
        handling = _handling(
            dug=float(dug.sum() * spacing),
            stepped=float(stepped.sum() * spacing),
            pits=len(pits),
            undug=float(undug_core.sum() * spacing),
            shortened=shortened,
        )
        crossed = positions[read]
        return {
            "length_m": float(dug_length),
            "ground_length_m": float(ground_len[lo : hi + 1].sum()),
            "line_length_m": length,
            "start_easting": float(dug_start[0]),
            "start_northing": float(dug_start[1]),
            "start_rl_m": float(ground[lo]),
            "end_easting": float(dug_end[0]),
            "end_northing": float(dug_end[1]),
            "end_rl_m": float(ground[hi + 1]),
            "slope_handling": handling,
            "trench_m": float(dug.sum() * spacing),
            "stepped_m": float(stepped.sum() * spacing),
            "pits": len(pits),
            "undug_m": float(undug_core.sum() * spacing),
            "shortened_m": shortened,
            "pieces": json.dumps(pieces),
            "pit_chainages_m": json.dumps(pit_at),
            "volume_m3": float(trench_volume + pit_volume),
            "trench_volume_m3": float(trench_volume),
            "pit_volume_m3": float(pit_volume),
            "samples": int(samples),
            "trench_samples": int(trench_samples),
            "pit_samples": len(pits),
            "cost_usd": cost,
            "cost_basis": cost_words,
            "expected_target_m": expected,
            "target_m_p10": q10,
            "target_m_p50": q50,
            "target_m_p90": q90,
            "crossing_fraction": float(weights @ (metres > 0)),
            "expected_target_m_per_m": expected / max(dug_length, 1e-9),
            "belief_m": float(layer.belief @ counts),
            "persistence_max": float(layer.persistence[crossed].max()) if len(crossed) else 0.0,
            "regions_crossed": "; ".join(by_region),
            "target_m_by_region": json.dumps(by_region),
            "slope_max_deg": float(slopes[lo : hi + 1].max()),
            "slope_mean_deg": float(slopes[lo : hi + 1].mean()),
            "reach_m": search.reach_m,
            "background_margin_m": search.background_margin_m,
            **access,
            "_line": dug_line,
            "_bins": _bins(positions, dug, pits),
            "_dug_in_ground": float((exposed * in_ground).sum()),
            **(
                {"body_m": float(counts[self.own[ground_id]].sum())}
                if ground_id in self.own
                else {}
            ),
        }

    def information(self, bins: list[int]):
        """The expected information gain of a line's channel samples about the competing
        interpretations: one reading per column of each dug stretch and one per pit."""

        from mining_pipeline.core.drilling.information import (
            InformationGain,
            expected_information_gain,
        )

        layer = self.layer
        if not bins:
            return InformationGain(0.0)
        positions = np.asarray(bins, int)
        outcome = layer.units(positions) * 2 + layer.targets(positions)
        return expected_information_gain(
            outcome,
            layer.weights,
            layer.groups,
            classes=len(layer.class_names) + 1,
            channel=self.channel,
            samples=self.samples,
            seed=self.seed,
        )


def _bins(positions: np.ndarray, dug: np.ndarray, pits: list[int]) -> list[int]:
    """The columns a line's channel samples are read in: one per column of each dug stretch,
    in order along it, and one per pit."""

    bins: list[int] = []
    pit_set = set(pits)
    previous = None
    for k, position in enumerate(positions.tolist()):
        if position < 0:
            previous = None
            continue
        if k in pit_set:
            bins.append(position)
            previous = None
            continue
        if dug[k]:
            if position != previous:
                bins.append(position)
            previous = position
        else:
            previous = None
    return bins


def _handling(*, dug: float, stepped: float, pits: int, undug: float, shortened: float) -> str:
    """How a line is dug, in words."""

    parts = []
    if dug > 0:
        parts.append("stepped trench" if stepped > 0 else "trench")
    if stepped > 0:
        parts.append(f"{stepped:.0f} m stepped")
    if pits:
        parts.append(f"{pits} pit{'s' if pits != 1 else ''} where too steep for a trench")
    if undug > 0:
        parts.append(f"{undug:.0f} m too steep to dig")
    if shortened > 0:
        parts.append(f"shortened {shortened:.0f} m at its ends")
    if dug <= 0 and pits:
        parts[0] = f"pits only ({parts[0]})"
    return "; ".join(parts)


# --------------------------------------------------------------------------- the search


def _record(ground: TrenchGround, footprint: _Footprint | None, depth_top, *,
            access: bool = False, reach: bool = False) -> dict:  # fmt: skip
    columns = ground_columns([ground], access=access, reach=reach)
    record = dict.fromkeys(columns)
    record.update(
        {
            "ground_id": ground.ground_id,
            "ground_kind": ground.kind,
            "footprint_columns": int(len(ground.columns)),
            "candidates": 0,
            **dict.fromkeys(_refusals(access, reach), 0),
            "feasible": 0,
            "options": 0,
            "programme_trench": "",
            "status": "",
            "reason": "",
            "depth_top_m": depth_top,
        }
    )
    record.update({k: v for k, v in ground.record.items() if k in columns})
    if footprint is not None and record.get("centroid_easting") is None:
        record["centroid_easting"] = float(footprint.centroid[0])
        record["centroid_northing"] = float(footprint.centroid[1])
    return record


def design_trenches(
    layer: TrenchLayer,
    grounds: list[TrenchGround],
    *,
    terrain,
    boundary,
    search: TrenchSearch,
    dilation_cells: int,
    channel=None,
    information_seed=0,
    information_samples: int = 1024,
    measured=None,
    traces=None,
    access=None,
    reach=None,
) -> tuple[pd.DataFrame, list[dict]]:
    """Ranked trench options of every ground that reaches the trench's reach, the best of each
    numbered as the programme in the order of what it would settle, and a record per ground of
    what was searched (``Trench_Grounds.csv``).

    ``terrain`` samples the ground the trenches are dug on (the calculation's terrain, or a finer
    declared site terrain laid over it); ``boundary`` is the ground a trench must stay inside (the
    licence within the analysis extent, as for holes); ``access`` (``collar_sites.SiteAccess``),
    where declared, refuses a line whose dug stretch touches a no-go area or lies farther than
    its distance from every track, and gives each trench its distance to a track; ``reach``
    (``site_reach.Reach``), where it applies, refuses a line no point of whose dug stretch a
    vehicle can drive to, and gives each trench the shortest route to it; a ground's footprint
    counts its columns grown by ``dilation_cells`` (``designs.search.region_dilation_cells``), and target
    is counted wherever a trench reads it, each ground's share reported. ``channel`` is the run's
    logging channel (every bin read as predicted where None), ``information_seed`` and
    ``information_samples`` the run's information stream; ``measured`` (attitudes) and
    ``traces`` (mapped lines) are the specification's ``geology.structures``, which give a
    ground the strike its trenches are laid across."""

    from mining_pipeline.core.drilling.information import LoggingChannel

    cell = float(layer.cell)
    footprints = {
        g.ground_id: _footprint(layer, g, int(dilation_cells)) for g in grounds if len(g.columns)
    }
    scorer = _Scorer(
        layer,
        footprints,
        terrain,
        boundary,
        search,
        LoggingChannel() if channel is None else channel,
        information_seed,
        information_samples,
        access,
        reach,
    )
    every = np.arange(len(layer.columns))
    scorer.own = {
        g.ground_id: np.isin(every, g.columns)
        for g in grounds
        if g.kind == DEPOSIT_BODY_GROUND and len(g.columns)
    }
    rows, records = [], []
    for ground in grounds:
        footprint = footprints.get(ground.ground_id)
        depth_top = float(layer.top_depth_m[ground.columns].min()) if len(ground.columns) else None
        record = _record(
            ground, footprint, depth_top, access=access is not None, reach=reach is not None
        )
        records.append(record)
        if footprint is None:
            record["status"] = "not reached"
            record["reason"] = (
                f"no cell of it lies within the trench's reach of the ground ({search.reach_m:g} m"
                ", or the uppermost ground cell of its column)"
            )
            continue
        strike, source, strike_record = ground_strike(
            ground, footprint, search, measured=measured, traces=traces
        )
        record["strike_deg"] = strike
        record["strike_source"] = source
        record["strike_record"] = (
            json.dumps(finite_or_none(strike_record), allow_nan=False) if strike_record else ""
        )
        azimuths = _azimuths(ground, footprint, layer, strike, search)
        found: list[dict[str, Any]] = []
        for azimuth, words, start, end, inside, offset in _lines(footprint, azimuths, search, cell):
            record["candidates"] += 1
            scored = scorer.score(start, end, ground.ground_id)
            if isinstance(scored, str):
                record[scored] += 1
                continue
            if scored["_dug_in_ground"] <= 0:
                record["too_steep"] += 1
                continue
            found.append(
                {
                    "region_id": ground.ground_id,
                    "ground_kind": ground.kind,
                    "orientation": words,
                    "azimuth_deg": round(azimuth, 3),
                    "strike_deg": strike,
                    "strike_source": source,
                    "angle_to_strike_deg": _angle_to_strike(azimuth, strike),
                    "footprint_m": inside,
                    "_offset": offset,
                    **scored,
                    **_body_fields(ground, scored),
                }
            )
        body = ground.kind == DEPOSIT_BODY_GROUND
        reads = [row for row in found if row["body_m"] > 0] if body else found
        record["feasible"] = len(reads)
        kept = _options(reads, search, cell, scorer, body=body)
        for rank, row in enumerate(kept, start=1):
            row["option_rank"] = rank
            row["design_id"] = f"{ground.ground_id}-TR{rank:02d}"
        record["options"] = len(kept)
        if kept:
            record["status"] = "trenched"
        elif found:
            record["status"] = "no feasible trench"
            record["reason"] = (
                "no feasible line reads the body's own columns"
                if body
                else "no feasible line exposes the ground"
            )
        else:
            record["status"] = "no feasible trench"
            record["reason"] = _infeasible_reason(record, search, access, reach)
        rows += kept
    return _programme(rows, records, grounds, search, cell), records


def _screen_key(row: dict):
    # Expected target metres are compared to a tenth of a metre, so a trench crossing a trace of
    # target in a few realisations does not outrank one crossing far more mean belief.
    return (
        -round(row["expected_target_m"], 1), -row["belief_m"], -row["expected_target_m_per_m"],
        row["length_m"], row["_offset"], row["azimuth_deg"], row["start_easting"],
        row["start_northing"],
    )  # fmt: skip


def _rank_key(row: dict):
    return (-round(row["information_gain_nats"], 4), *_screen_key(row))


def _body_screen_key(row: dict):
    return (-round(row["body_m"], 1), *_screen_key(row))


def _body_rank_key(row: dict):
    return (-round(row["information_gain_nats"], 4), *_body_screen_key(row))


def _body_fields(ground: TrenchGround, scored: dict) -> dict:
    """A deposit-body line's body columns: the body its ground is, and whether it reads it."""

    if ground.kind != DEPOSIT_BODY_GROUND:
        return {}
    from mining_pipeline.core.drilling.body_trenches import BODY_TRENCH_FIELDS

    fields = {key: ground.record.get(key) for key in BODY_TRENCH_FIELDS}
    return fields | {
        "body_m": scored["body_m"],
        "body_crossing_share": 1.0 if scored["body_m"] > 0 else 0.0,
    }


def trench_columns(rows) -> list[str]:
    """The columns of ``Trench_Designs.csv``: every trench's, the access and reach fields where
    the rows carry them (an access is declared, the vehicle reach applies) and the body columns
    where a deposit-body trench is among ``rows``."""

    from mining_pipeline.core.drilling.body_trenches import BODY_TRENCH_FIELDS
    from mining_pipeline.core.drilling.collar_sites import ACCESS_FIELDS
    from mining_pipeline.core.drilling.site_reach import REACH_FIELDS

    body = any(row.get("ground_kind") == DEPOSIT_BODY_GROUND for row in rows)
    sited = [key for key in (*ACCESS_FIELDS, *REACH_FIELDS) if any(key in row for row in rows)]
    return [*TRENCH_COLUMNS, *sited, *(BODY_TRENCH_FIELDS if body else ())]


def _refusals(access: bool, reach: bool = False) -> tuple[str, ...]:
    return (*REFUSALS, *(ACCESS_REFUSALS if access else ()), *(REACH_REFUSALS if reach else ()))


def ground_columns(grounds, *, access: bool = False, reach: bool = False) -> list[str]:
    """The columns of ``Trench_Grounds.csv``: every ground's, the counts of the lines a declared
    access refused (``access``) and the vehicle reach refused (``reach``) after the other
    refusals, and the body columns where a deposit-body ground is among ``grounds``."""

    from mining_pipeline.core.drilling.body_trenches import BODY_GROUND_FIELDS

    body = any(g.kind == DEPOSIT_BODY_GROUND for g in grounds)
    columns = list(GROUND_COLUMNS)
    at = columns.index(REFUSALS[-1]) + 1
    columns[at:at] = _refusals(access, reach)[len(REFUSALS) :]
    return [*columns, *(BODY_GROUND_FIELDS if body else ())]


def _options(found: list[dict], search: TrenchSearch, cell: float, scorer: _Scorer, *,
             body: bool = False) -> list[dict]:  # fmt: skip
    """The best distinct lines of a ground: the ``screen_lines`` that cross the most target and
    then the most mean belief scored for the information their samples would give, ranked by
    it, then by expected target metres, mean belief crossed, metres per metre dug and the
    shorter; two lines are one option where they lie within a grid cell of each other
    everywhere (their Hausdorff distance), since they read the same cells. A deposit body's
    lines (``body``) are screened first by the metres they expose across its own columns, and
    ranked by them after the information."""

    screen, rank = (_body_screen_key, _body_rank_key) if body else (_screen_key, _rank_key)
    screened = sorted(found, key=screen)[: search.screen_lines]
    for row in screened:
        gain = scorer.information(row["_bins"])
        row["information_gain_nats"] = float(gain.nats)
        row["information_gain_se_nats"] = float(gain.standard_error)
    kept: list[dict] = []
    for row in sorted(screened, key=rank):
        if len(kept) >= search.options_per_region:
            break
        if all(row["_line"].hausdorff_distance(k["_line"]) >= cell for k in kept):
            kept.append(row)
    return kept


def _infeasible_reason(record: dict, search: TrenchSearch, access=None, reach=None) -> str:
    words = {
        "too_long": f"longer than {search.maximum_length_m:g} m",
        "outside_boundary": "leaving the licence or the analysis extent",
        "off_terrain": "reaching ground the terrain has no elevation for",
        "too_steep": f"on ground steeper than {search.pit_slope_deg:g} degrees wherever it "
        "crosses the ground, too steep even for pits",
        "in_no_go": "crossing a declared no-go area",
        "beyond_track": "farther than "
        f"{getattr(access, 'max_distance_m', None) or 0:g} m from every declared track",
        "unreachable": "where no vehicle can drive to any point of its dug stretch from the "
        "open plain",
    }
    refusals = _refusals(access is not None, reach is not None)
    parts = [f"{record[key]} {words[key]}" for key in refusals if record[key]]
    return f"none of the {record['candidates']} candidate trenches is feasible: " + ", ".join(parts)


def _programme(rows: list[dict], records: list[dict], grounds, search: TrenchSearch, cell: float):
    """The options with the programme marked: the best option of each ground, a ground whose
    best trench is one already chosen sharing it, ranked by the information it would give, then
    expected target metres, and named by the kind of ground it tests. A ground whose best trench
    would settle nothing (``minimum_information_nats``) is considered and not proposed, except a
    deposit body's, whose samples read the body its deposit models are about
    (``body_trenches.BODY_TRENCH_BASES``)."""

    kind_order = {kind: k for k, kind in enumerate(GROUND_KINDS)}
    kinds = {g.ground_id: g.kind for g in grounds}
    order = sorted(
        (r for r in records if r["options"]),
        key=lambda r: (kind_order[r["ground_kind"]], -(r["expected_target_cells_in_reach"] or 0.0),
                       r["ground_id"]),
    )  # fmt: skip
    best = {row["region_id"]: row for row in rows if row["option_rank"] == 1}
    chosen: list[dict] = []
    shared: dict[str, dict] = {}
    for record in order:
        row = best[record["ground_id"]]
        same = next((c for c in chosen if row["_line"].hausdorff_distance(c["_line"]) < cell), None)
        if same is not None:
            shared[record["ground_id"]] = same
            continue
        body = record["ground_kind"] == DEPOSIT_BODY_GROUND
        if not body and row["information_gain_nats"] < search.minimum_information_nats:
            record["status"] = CONSIDERED
            record["reason"] = _settles_nothing(row, search)
            continue
        chosen.append(row)
    chosen.sort(key=lambda r: (*_rank_key(r)[:1], kind_order[kinds[r["region_id"]]],
                               *_rank_key(r)[1:]))  # fmt: skip
    numbered = 0
    for rank, row in enumerate(chosen, start=1):
        row["programme"] = True
        row["programme_rank"] = rank
        # A near miss, deposit body or shared anomaly's id already carries its kind's code (NM01,
        # DB01, SA01).
        if kinds[row["region_id"]] == TARGET_GROUND:
            numbered += 1
            row["trench_id"] = f"{search.trench_id_prefix}-{numbered:02d}"
        else:
            row["trench_id"] = f"{search.trench_id_prefix}-{row['region_id']}"
    by_ground = {r["ground_id"]: r for r in records}
    for row in chosen:
        by_ground[row["region_id"]]["programme_trench"] = row["trench_id"]
    for ground_id, row in shared.items():
        by_ground[ground_id]["programme_trench"] = row["trench_id"]
    for row in rows:
        row.setdefault("programme", False)
        row.setdefault("programme_rank", None)
        row.setdefault("trench_id", "")
        row.setdefault("information_gain_nats", math.nan)
        row.setdefault("information_gain_se_nats", math.nan)
        record = by_ground[row["region_id"]]
        considered = record["status"] == CONSIDERED
        row["status"] = CONSIDERED if considered else "proposed" if row["programme"] else "option"
        row["purpose"] = (
            f"Considered, not proposed: {record['reason']}."
            if considered
            else _purpose(row, record)
        )
    columns = trench_columns(rows)
    table = pd.DataFrame([{key: row.get(key) for key in columns} for row in rows], columns=columns)
    if not len(table):
        return table
    rank = pd.to_numeric(table.programme_rank, errors="coerce").fillna(np.inf)
    return (
        table.assign(_rank=rank)
        .sort_values(["_rank", "region_id", "option_rank"], kind="stable")
        .drop(columns="_rank")
        .reset_index(drop=True)
    )


def _settles_nothing(row: dict, search: TrenchSearch) -> str:
    """Why a ground's best trench is not proposed, in plain words."""

    return (
        f"its best trench ({row['design_id']}, {row['length_m']:.0f} m at azimuth "
        f"{row['azimuth_deg']:.0f}) would settle nothing in the models: its channel samples are "
        + information_words(
            row["information_gain_nats"], ".4f", error=row["information_gain_se_nats"]
        )
        + f", below the {search.minimum_information_nats:g} nats a proposed trench must tell, "
        f"and it crosses target in {row['crossing_fraction']:.2f} of the plausible models"
    )


def _purpose(row: dict, record: dict) -> str:
    """Why a trench is proposed and what it would settle, in plain words."""

    kind, ground = record["ground_kind"], record["ground_id"]
    top = record.get("persistence_max_in_reach") or 0.0
    if kind == TARGET_GROUND:
        what = (
            f"target volume {ground}, which reaches the ground (persistence up to {top:.2f} there)"
        )
    elif kind == NEAR_MISS_GROUND:
        named = (
            f"undecided volume {record['holds']} ({ground})"
            if record.get("ground_status") == "undecided" and record.get("holds")
            else f"near miss {ground}"
        )
        what = (
            f"{named}, ground whose persistence came near the bar without clearing it (up to "
            f"{top:.2f} within the trench's reach); NOT A TARGET"
        )
    else:
        what = (
            f"shared anomaly {ground}, shallow ground where "
            f"{str(record.get('families') or '').replace('; ', ' and ')} argue for a "
            f"target (mean belief up to {(record.get('belief_max_in_reach') or 0.0):.2f}); NOT A "
            "TARGET"
        )
    strike = row.get("strike_deg")
    across = (
        f"laid at azimuth {row['azimuth_deg']:.0f}, {row['angle_to_strike_deg']:.0f} degrees from "
        f"the strike {strike:.0f} of the {row['strike_source']}"
        if strike is not None and np.isfinite(float(strike))
        else f"laid at azimuth {row['azimuth_deg']:.0f} ({row['orientation']}; no strike is known)"
    )
    if kind == DEPOSIT_BODY_GROUND:
        from mining_pipeline.core.drilling.body_trenches import body_purpose

        return body_purpose(row, record, across)
    settle = (
        f"it crosses target in {row['crossing_fraction']:.2f} of the plausible models (expected "
        f"{row['expected_target_m']:.1f} m of target) and its channel samples are "
        + information_words(row["information_gain_nats"])
    )
    return f"Tests {what}; {across}; {settle}."
