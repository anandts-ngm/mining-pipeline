"""How a drill calculation's trenches are searched, dug, sampled and costed: the settings a
specification declares in ``designs.trenches`` (``TrenchSearch``, its prices ``TrenchCosts``), with
the basis of every default (``TRENCH_BASES``, and the processing standard's for the values it
declares, :func:`trench_bases`), which ``trench_design`` designs the trenches by."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from mining_pipeline.core.drilling.contracts import is_file_safe_hole_id

__all__ = [
    "PROTECTIVE_DEPTH_M",
    "SHARED_EVIDENCE",
    "STANDARD_KEYS",
    "TRENCH_BASES",
    "TrenchCosts",
    "TrenchSearch",
    "trench_bases",
]

#: The trench settings whose values the processing standard declares
#: (``designs?.trenches`` of ``drilling.calculate``), each with its published basis there.
STANDARD_KEYS = (
    "exploration_stage",
    "stage_spacing_m",
    "continuity_trenches",
    "minimum_share_of_first",
)


def _standard(key: str) -> Any:
    """A trench setting the processing standard declares for every drill calculation."""

    from mining_pipeline.core.processing_standard import operation_standard

    return operation_standard("drilling.calculate")["designs?"]["trenches"][key]


#: The depth (1.52 m, 5 ft) past which a trench is costed with sloped walls and below which the 3-D
#: view draws its walls upright. It is taken from US OSHA 29 CFR 1926.652(a)(1), under which a
#: trench shallower than this may go without a protective system only where a competent person's
#: examination of the ground shows no sign of a possible cave-in; nothing here examines the ground,
#: and whether that rule or a local one applies where a trench is dug has not been assessed. So it
#: is a convention for the volumes and the drawing, not a safety threshold.
PROTECTIVE_DEPTH_M = 1.52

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
    exploration_stage: str = field(default_factory=lambda: str(_standard("exploration_stage")))
    stage_spacing_m: Mapping[str, float] = field(
        default_factory=lambda: dict(_standard("stage_spacing_m"))
    )
    continuity_trenches: int = field(default_factory=lambda: int(_standard("continuity_trenches")))
    minimum_share_of_first: float = field(
        default_factory=lambda: float(_standard("minimum_share_of_first"))
    )
    maximum_per_ground: int | None = None
    budget_usd: float | None = None
    costs: TrenchCosts = field(default_factory=TrenchCosts)
    basis: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        costs: Any = self.costs
        if isinstance(costs, Mapping):
            object.__setattr__(
                self, "costs", TrenchCosts(**{str(key): item for key, item in costs.items()})
            )
        object.__setattr__(self, "attitude_types", tuple(str(t) for t in self.attitude_types))
        object.__setattr__(
            self,
            "stage_spacing_m",
            {str(stage): float(value) for stage, value in dict(self.stage_spacing_m).items()},
        )
        self._check_count()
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

    def _check_count(self) -> None:
        """Refuse settings that leave the number of trenches on a ground undefined."""

        spacings = self.stage_spacing_m
        if self.exploration_stage not in spacings:
            raise ValueError(
                f"designs.trenches.exploration_stage {self.exploration_stage!r} is none of the "
                f"stages stage_spacing_m gives a spacing for ({', '.join(spacings)})"
            )
        if any(not math.isfinite(value) or value <= 0 for value in spacings.values()):
            raise ValueError("every trench spacing along strike must be positive")
        if self.continuity_trenches < 2:
            raise ValueError("continuity along strike needs at least two trenches")
        if not (
            math.isfinite(self.minimum_share_of_first) and 0 <= self.minimum_share_of_first < 1
        ):
            raise ValueError(
                "designs.trenches.minimum_share_of_first is a share of the first trench's "
                "information, from 0 up to but not including 1"
            )
        if self.maximum_per_ground is not None and self.maximum_per_ground < 1:
            raise ValueError("designs.trenches.maximum_per_ground allows at least one trench")
        if self.budget_usd is not None:
            if not (math.isfinite(self.budget_usd) and self.budget_usd >= 0):
                raise ValueError("designs.trenches.budget_usd must be a nonnegative number")
            if self.costs.per_m_usd is None and self.costs.per_m3_usd is None:
                raise ValueError(
                    "designs.trenches.budget_usd needs a trench price per metre or per m3 "
                    "(designs.trenches.costs): without one no trench has a cost to count"
                )

    @property
    def strike_spacing_m(self) -> float:
        """The spacing between a ground's trenches along its strike, at the declared stage."""

        return float(self.stage_spacing_m[self.exploration_stage])

    @classmethod
    def declared(cls, block: dict | None) -> TrenchSearch:
        """The settings a specification's ``designs.trenches`` block declares, the defaults where
        it declares none."""

        return cls(**(block or {}))

    def offset(self, cell: float) -> float:
        return float(self.offset_step_m) if self.offset_step_m is not None else cell / 2.0

    def section_m2(self) -> float:
        """The cross-section a trench's volume is costed with: its width over its reach, with
        walls sloped at ``wall_slope_h_per_v`` on each side over the whole depth where the reach
        is deeper than :data:`PROTECTIVE_DEPTH_M`."""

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
        values["strike_spacing_m"] = self.strike_spacing_m
        return values


#: Why each setting has its default; a specification states its own values' basis in ``basis``.
TRENCH_BASES = {
    "reach_m": (
        "Judgement (the owner, 18 November 2026: trenches are dug 1-3 m deep, to bedrock): the "
        "deepest ground a trench samples, the top of that range, and the depth it is costed to. "
        "A cell is in reach where it is the uppermost ground cell of its column, which stands "
        "for the ground from the surface down because the surface sources enter the model "
        "there and the model holds nothing above it (target_sources.surface_source), or where "
        "its top lies within this depth of the ground. Trenching practice: Marjoribanks 2010, "
        "Geological Methods in Mineral Exploration and Mining, 2nd ed., Springer, chapter 4."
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
        "by hand-dug pits, and steeper ground is left undug. 34 degrees is borrowed from the "
        "steepest wall US OSHA allows an excavation in its least stable soil (Type C, 1.5 "
        "horizontal to 1 vertical; 29 CFR 1926 Subpart P, Appendix B), near the angle of repose "
        "of loose ground. That rule is about the walls of an excavation, not about whether "
        "people can travel or work on ground that steep, so the limit is a judgement, not "
        "measured on the licence's ground or assessed for working on it."
    ),
    "pit_spacing_m": (
        "Judgement: one pit every 10 m along a stretch too steep for a trench, at least two in "
        "every 25 m cell it crosses; a dug stretch shorter than this between steeper ground is "
        "pitted too, since a few metres of trench between steep stretches cannot be reached by "
        "the machine, and steeper ground shorter than this between two dug stretches is dug "
        "through as a stepped trench, which the machine benches across, where none of it is "
        "steeper than pit_slope_deg: ground steeper than that is left undug however short, and "
        "the trench is split there (audit finding TRN-01, 14 December 2026)."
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
        "programme takes the best of each as the ground's first trench; two trenches are "
        "distinct where somewhere they lie at least a grid cell apart (their Hausdorff "
        "distance), since closer ones read the same cells. The options are alternatives to "
        "that first trench; the trenches added along a ground's strike (strike_spacing_m) are "
        "not among them."
    ),
    "strike_spacing_m": (
        "The spacing along strike at the declared exploration_stage (stage_spacing_m, the "
        "processing standard's): a ground with a strike is crossed by trenches laid parallel to "
        "its first trench, the spacing apart measured square to them, for as far as a line "
        "still crosses its footprint, so its continuity along strike is tested as well as its "
        "width. A ground without a strike has one trench, as before."
    ),
    "count": (
        "The owner's decision of 8 December 2026: the number of trenches on a ground is set by "
        "what each would add. Its first trench is its best line, chosen as before; the lines at "
        "the stations along its strike are then added one at a time, the next being the one "
        "whose channel samples add most to the information of those already chosen on the "
        "ground (information.expected_information_gain of their readings together, less that "
        "of the chosen ones alone, on the run's fixed information stream so the two estimates "
        "pair; a column a chosen trench already reads is not read again, since the model holds "
        "one value per column), then by the ranking's other measures. Up to continuity_trenches "
        "(the continuity floor) a trench is added while what it adds is at least "
        "minimum_information_nats, so a ground with a second station is tested along its strike "
        "and not only across it; beyond the floor only while it adds at least "
        "minimum_share_of_first of what the ground's first trench tells alone. The declared "
        "maximum_per_ground and budget_usd bound both. A long ground whose models differ along "
        "it gets several trenches, one with a second station at least two, and a short one, or "
        "one whose every other station is refused or settles nothing, gets one. A deposit "
        "body's first trench is proposed whatever its information (body_trenches); each "
        "further trench on it is held to the same bars, as it adds nothing the body's deposit "
        "models read that the first trench does not. The information is conditioned on the "
        "trenches of the same ground only: across grounds the programme is ranked as before. "
        "Trench_Grounds.csv count_reason names the rule that ended the count: the continuity "
        "floor, the share of the first, the stations exhausted, the minimum information, the "
        "maximum per ground, the budget or another trench."
    ),
    "maximum_per_ground": (
        "Not set by default: the count is bounded by the stations along a ground's strike and "
        "by what each trench adds. A specification may cap the trenches on any one ground, "
        "below the continuity floor too (1 restores one trench per ground)."
    ),
    "budget_usd": (
        "Not set by default (no specification declares trench prices). Where declared with a "
        "price per metre or per m3, a further trench along a ground's strike, one the "
        "continuity floor takes included, is added only while the programme's cost, every "
        "ground's first trench counted, stays within it; a ground's first trench is proposed "
        "whatever the budget, as before."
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
        "programme takes each ground's best line and the trenches its strike adds (count), and "
        "is ranked the same way, a further trench by the information it adds; none is ranked "
        "before a trench of its own ground chosen before it."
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
        "tells the models nothing they do not all predict. The same minimum is the absolute "
        "floor of what a further trench along a ground's strike must add (count), even one "
        "the continuity floor would take: a trench that settles nothing is not dug to make up "
        "a number."
    ),
    "trench_id_prefix": (
        "The programme trenches across target volumes are named <prefix>-01, -02, ... in "
        "programme order, as designs.search.hole_id_prefix names the holes; a trench across a "
        "near miss, undecided volume, deposit-hypothesis body or shared anomaly is named after "
        "its ground (<prefix>-NM01 tests NM01, <prefix>-DB01 the body of DB01, <prefix>-SA02 "
        "tests SA02), so its id says what kind of ground it tests and which. A ground's further "
        "trenches along its strike take its first trench's id with -2, -3, ... in their order "
        "along the strike, from the end the strike azimuth points away from (<prefix>-DB01-2), "
        "so the first trench keeps the id it had when it was the ground's only one."
    ),
    "width_m": (
        "Judgement: a trench 1.0 m wide at its floor, wide enough to enter and to log and "
        "channel-sample a wall, the dimensions the 3-D view draws a logged trench with where "
        "its log records none."
    ),
    "wall_slope_h_per_v": (
        "Judgement, a costing convention: a trench deeper than PROTECTIVE_DEPTH_M (1.52 m) is "
        "costed with its walls sloped at 1 horizontal to 1 vertical (45 degrees) over its whole "
        "depth, the slope US OSHA allows in Type B soil (29 CFR 1926 Subpart P, Appendix B). At "
        "the 3 m reach the section is 3 x (1 + 3) = 12 m2. It is neither a bound nor a design: "
        "ground of OSHA's Type C would need walls of 1.5 to 1 and a wider section, a support "
        "system or stable rock a narrower one, and nothing here assesses the ground or the "
        "rules that apply where a trench is dug."
    ),
    "pit_width_m": (
        "Judgement: a hand-dug pit 1.0 m square, room for one person to dig and sample it."
    ),
    "pit_depth_m": (
        "Judgement: pits are dug to 1.5 m, short of PROTECTIVE_DEPTH_M (1.52 m), and costed "
        "with upright walls; that does not find that a pit may go without a protective "
        "system, which depends on a competent person's examination of the ground (US OSHA 29 "
        "CFR 1926.652(a)(1)). At a "
        "25 m grid a pit reads the same uppermost ground cell a trench does."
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


def trench_bases() -> dict[str, str]:
    """Why each trench setting has its default: :data:`TRENCH_BASES`, with the processing
    standard's published basis for each value it declares (:data:`STANDARD_KEYS`)."""

    from mining_pipeline.core.processing_standard import processing_standard

    reasons = processing_standard()["operations"]["drilling.calculate"]["basis"]
    standard = {}
    for key in STANDARD_KEYS:
        prefix = f"designs?.trenches.{key}"
        found = [reason for path, reason in reasons.items() if path == prefix]
        found += [
            f"{path[len(prefix) + 1 :]}: {reason}"
            for path, reason in reasons.items()
            if path.startswith(f"{prefix}.")
        ]
        standard[key] = " ".join(found)
    return {**TRENCH_BASES, **standard}
