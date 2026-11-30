"""The outputs of ``drilling.hole-value``: every candidate hole of a drill calculation with its
class, the value of the targets it tests, the value of what it would learn and its cost.

Written beside the operation's records, as the drill calculation writes its tables:

- ``Hole_Values.csv``: every candidate (programme holes, the other searched options and the
  declared holes), ranked by class and then by the value of its information less its cost,
  with the target that value is of and the other candidates whose value is of the same target;
- ``Target_Information.csv``: by the targets basis, every target a candidate tests, with its
  value and decision, the value of a crossing hole's information about it and the part of it
  the floor on P(economic) turns away, the evidence a hole reads that the target has not already
  shown, whether the floor alone holds it back, how far the family-weighted update drifts from
  an exact one, and its one value at programme level: that of the best of the holes whose value
  is of it, which are alternatives; by the realisations basis, the linked target as the drill
  calculation's realisations hold it, with the go rule's decision now and its value at
  programme level;
- ``Hole_Value_Facts.json`` (everything above with every setting, cost and source) and
  ``Hole_Value_Summary.md``.

These are the owner's tables. A drill package draws only the resource and exploration holes,
from ``read_hole_values``; the holes not worth drilling are listed here alone. Nothing here
computes a value: the workflow and ``core.economics.information_value`` do.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes

__all__ = [
    "FACTS",
    "HOLES",
    "QUALIFICATION",
    "QUALIFICATION_REALISED",
    "TARGETS",
    "HoleValues",
    "read_hole_values",
    "write_hole_values",
]

HOLES = "Hole_Values.csv"
TARGETS = "Target_Information.csv"
FACTS = "Hole_Value_Facts.json"
SUMMARY = "Hole_Value_Summary.md"
#: The columns of ``Hole_Values.csv`` and ``Target_Information.csv`` valued by the targets each
#: hole tests, which a run of no hole writes empty, so every reader finds its columns.
HOLE_COLUMNS = (
    "hole_id", "candidate", "tier", "design_id", "region_id", "region_decided", "easting",
    "northing",
    "rl_m", "azimuth_deg", "dip_deg", "planned_depth_m", "hit_fraction", "deviated_hit_fraction",
    "crossing_share", "crossing_basis", "crossing_share_by_type", "entry_m_p50", "exit_m_p50",
    "information_gain_nats", "targets_tested", "go_targets_tested", "target", "target_kind",
    "target_decision", "target_value_mean_usd", "target_value_p10_usd", "target_value_p50_usd",
    "target_value_p90_usd", "target_p_economic_low", "target_p_economic_high",
    "information_target", "information_target_kind", "value_of_information_usd",
    "value_of_information_se_usd", "information_basis", "value_of_information_on_miss_usd",
    "types_at_overall_crossing_share", "hole_cost_usd", "net_value_of_information_usd",
    "hole_class", "rank", "holes_sharing_information_target",
    "target_decision_low", "target_value_mean_usd_low", "value_of_information_usd_low",
    "net_value_of_information_usd_low", "hole_class_low",
    "target_decision_high", "target_value_mean_usd_high", "value_of_information_usd_high",
    "net_value_of_information_usd_high", "hole_class_high",
)  # fmt: skip
TARGET_COLUMNS = (
    "target", "kind", "decision", "value_mean_usd", "value_p10_usd", "value_p90_usd",
    "p_economic_low", "p_economic_high", "value_of_information_given_crossing_usd",
    "value_of_information_se_usd", "payoff_lost_to_floor_usd", "share_changing_decision",
    "held_back_by_probability_floor_alone", "value_mean_now_usd", "value_mean_after_p10_usd",
    "value_mean_after_p50_usd", "value_mean_after_p90_usd", "largest_weight_drift", "kinds_read",
    "evidence_read", "draws", "holes_valued_on_it", "best_hole",
    "programme_value_of_information_usd", "programme_value_of_information_se_usd",
    "decision_low", "value_mean_usd_low", "value_of_information_given_crossing_usd_low",
    "programme_value_of_information_usd_low",
    "decision_high", "value_mean_usd_high", "value_of_information_given_crossing_usd_high",
    "programme_value_of_information_usd_high",
)  # fmt: skip
QUALIFICATION = (
    "Value of information before drilling. Each target's value is the deposit-value run's value "
    "with the chance of a deposit: each type that explains the target holds a deposit only with "
    "the chance a published deposit density gives the target's ground (at a low and a high base "
    "rate; the class and rank of record are at the base rate the value run decides by), and a "
    "deposit is what it would be worth, drawn from the published USGS grade-tonnage models and "
    "valued as a mine by its after-tax net present value at the decision to pursue the target "
    "(initial and sustaining capital, operating costs, royalty and income tax, discounted at a "
    "real rate; nothing where that value is not positive), the types mixed by the run's relative "
    "weights (its posterior under the catalogue's drafted likelihoods and the licence's priors), "
    "which are not probabilities of discovery. A hole reads which type explains its target, not "
    "whether a deposit is there. What a hole would learn is drawn from the same drafted "
    "likelihoods for the kinds of evidence a drilled hole shows and its target has not already "
    "shown, and the share of plausible models in which the hole meets its target is the drill "
    "calculation's hit fraction (by deposit type where its realisations carry one), a "
    "frequency over the stated models. The go rule's minimum "
    "value is read as the cost of pursuing a target, and a value of information below zero "
    "means that following the rule after the hole is expected to pay less than following it "
    "now. A hole's value of information is of one target; the values of holes whose value is "
    "of the same target are alternatives and are never added. Nothing here is a resource or a "
    "reserve, and no tonnage comes from geophysics."
)
#: The qualification where the values are the drill calculation's own, over its realisations.
QUALIFICATION_REALISED = (
    "Value of information before drilling, over the drill calculation's own plausible "
    "realisations, as its economic contingent plan values a first hole. Each realisation is a "
    "deposit type drawn by the deposit-hypotheses run's relative weights (its posterior under "
    "the catalogue's drafted likelihoods and the licence's priors, not a probability of "
    "discovery), worth, where it holds the target in a target volume, the mean value of a "
    "deposit of its type from the deposit-value run times the type's chance of holding a "
    "deposit at the target at the run's base rate of record (each deposit drawn from the "
    "published USGS grade-tonnage models and valued as a mine by its after-tax net present "
    "value at the decision to pursue the target, nothing where that is not positive); types "
    "the deposit-value run does not value count as worth nothing, so the values are lower "
    "bounds by their share. What a hole would log is its predicted log in each realisation "
    "read through the logging channel the designs were scored with. The go rule's minimum "
    "value is read as the cost of pursuing a target, and a value of information below zero "
    "means that following the rule after the hole is expected to pay less than following it "
    "now. Every hole's value is of the one linked target; the values of holes are alternatives "
    "and are never added. Nothing here is a resource or a reserve, and no tonnage comes from "
    "geophysics."
)
#: What the summary says above its holes where the drill calculation proposed near-miss,
#: deposit-body or best exploration holes.
NOT_TARGETS = (
    "NOT TARGET HOLES: the drill calculation found no target a hole can reach and proposed "
    "near-miss, deposit-body or best exploration holes instead (their tier). A near-miss or best "
    "exploration hole's share meeting target is its chance of meeting target; a deposit-body "
    "hole's is the share of its paths through the deposit-hypothesis body it is aimed at, and "
    "its value is of that body alone. Their class is economic only: an exploration-class hole "
    "here is not a target."
)
#: What it says where near-miss or deposit-body holes stand beside the target holes.
BESIDE_TARGETS = (
    "NOT TARGET HOLES among them: beside its target holes the drill calculation proposed "
    "near-miss holes, aimed at ground that came near a target without becoming one, or "
    "deposit-body holes, aimed through deposit-hypothesis bodies that glow in the 3-D view "
    "(their tier). A near-miss hole's share meeting target is its chance of meeting target; a "
    "deposit-body hole's is the share of its paths through its body, and its value is of that "
    "body alone. Their class is economic only: an exploration-class hole of either is not a "
    "target."
)


def _targeted(holes) -> bool:
    """Whether the drill calculation's programme holds a target hole; a declared hole or a
    design option carries no programme tier."""

    programme = holes[holes["candidate"].astype(str) == "programme"]
    return bool((programme["tier"].fillna("target") == "target").any())


#: How the values of holes into one target are read, above the summary's tables.
ALTERNATIVES = (
    "A hole's value of information is of the one target named with it. The values of holes "
    "whose value is of the same target are alternatives, not a sum: a second hole into a target "
    "reads the same kinds of evidence as the first, so once one of them meets the target the "
    "other learns nothing more about its deposit type. Each target's one value at programme "
    "level is its best hole's (Targets tested)."
)


def _number(value: Any) -> float:
    try:
        return float(value)
    except TypeError, ValueError:
        return math.nan


def _millions(value: Any) -> str:
    number = _number(value)
    return f"{number / 1e6:,.1f}" if math.isfinite(number) else "-"


def _thousands(value: Any) -> str:
    number = _number(value)
    return f"{number / 1e3:,.0f}" if math.isfinite(number) else "-"


def qualification(facts: Mapping[str, Any]) -> str:
    """The qualification of a run's values, by what they rest on (``basis``)."""

    return QUALIFICATION_REALISED if facts.get("basis") == "realisations" else QUALIFICATION


def _summary(facts: Mapping[str, Any], holes: pd.DataFrame, targets: pd.DataFrame) -> str:
    drilling = facts["drilling"]
    realised = facts.get("basis") == "realisations"
    tested = facts.get("target_model_test")
    # Whether the drill calculation's sources could reach its belief cutoff at all: where they
    # cannot, no hole here can be a target hole.
    attained = facts.get("target_attainability") or {}
    reach = attained.get("statement")
    reach = [reach if attained["attainable"] else f"**{reach}**", ""] if reach else []
    lines = [
        f"# {facts['project']}: drill holes by value of information",
        "",
        *(
            [f"**{tested['decision']['sentence']}**", ""]
            if tested and tested["targets_supported"] is False
            else []
        ),
        facts["status"],
        "",
        *reach,
        *(
            [tested["decision"]["sentence"], ""]
            if tested and tested["targets_supported"] is not False
            else []
        ),
        qualification(facts),
        "",
        *_rate_lines(facts, holes),
        *(_economics_lines(facts["economics"]) if realised else []),
        *(_no_hole_lines(facts["no_hole"]) if facts.get("no_hole") else []),
        f"Runs: drill calculation {facts['runs']['drill_run']}, deposit value "
        f"{facts['runs']['value_run']}, deposit hypotheses {facts['runs']['hypotheses_run']}.",
        "",
        "## Method",
        "",
        *(f"- {item}" for item in facts["method"]),
        "",
        "## Classes",
        "",
        *(f"- **{name}**: {rule}" for name, rule in facts["classes"].items()),
        "",
        f"Cost of a hole: USD {drilling['cost_per_m']['value']:,.0f} per metre and USD "
        f"{drilling['mobilisation_per_hole']['value']:,.0f} per hole "
        f"({drilling['cost_per_m']['review']}).",
        "",
        "## Holes",
        "",
        ALTERNATIVES,
        "",
        *(
            [
                f"**{BESIDE_TARGETS if _targeted(holes) else NOT_TARGETS}**",
                "",
            ]
            if "tier" in holes and (holes["tier"].fillna("target") != "target").any()
            else []
        ),
        "| Rank | Hole | Candidate | Tier | Class | Target tested (decision) | Target value, "
        "mean (P10-P90), USD M | Share meeting target | Value of information, USD M (target it "
        "is of) | Other holes valued on that target | Cost, USD k |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in holes.itertuples():
        tier = getattr(row, "tier", "target")
        tier = "target" if not isinstance(tier, str) else tier
        tier = tier if tier == "target" else f"{tier.upper()} (NOT A TARGET)"
        target = f"{row.target} ({row.target_decision})" if isinstance(row.target, str) else "none"
        of = f" ({row.information_target})" if isinstance(row.information_target, str) else ""
        others = row.holes_sharing_information_target
        lines.append(
            f"| {row.rank} | {row.hole_id} | {row.candidate} | {tier} | {row.hole_class} | "
            f"{target} | "
            f"{_millions(row.target_value_mean_usd)} ({_millions(row.target_value_p10_usd)}-"
            f"{_millions(row.target_value_p90_usd)}) | {row.crossing_share:.2f} | "
            f"{_millions(row.value_of_information_usd)}{of} | "
            f"{others if isinstance(others, str) and others else 'none'} | "
            f"{_thousands(row.hole_cost_usd)} |"
        )
    if len(targets) and realised:
        lines += [
            "",
            "## Target",
            "",
            "| Target | Kind | Decision now | Mean value now, USD M | Lower P(economic) now | "
            "Holes whose value is of it (alternatives) | Value at programme level (best hole), "
            "USD M |",
            "|---|---|---|---|---|---|---|",
        ]
        for row in targets.itertuples():
            best = f" ({row.best_hole})" if isinstance(row.best_hole, str) else ""
            lines.append(
                f"| {row.target} | {row.kind} | {row.decision} | "
                f"{_millions(row.value_mean_usd)} | {row.p_economic_low:.3f} | "
                f"{row.holes_valued_on_it or 'none'} | "
                f"{_millions(row.programme_value_of_information_usd)}{best} |"
            )
    elif len(targets):
        lines += [
            "",
            "## Targets tested",
            "",
            "| Target | Kind | Decision | Mean value, USD M | Value of a crossing hole's "
            "information, USD M | Of it, payoff the floor turns away, USD M | Share of results "
            "changing the decision | Evidence a hole reads that the target has not shown | "
            "Holes whose value is of it (alternatives) | Value at programme level (best hole), "
            "USD M |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for row in targets.itertuples():
            best = f" ({row.best_hole})" if isinstance(row.best_hole, str) else ""
            lines.append(
                f"| {row.target} | {row.kind} | {row.decision} | "
                f"{_millions(row.value_mean_usd)} | "
                f"{_millions(row.value_of_information_given_crossing_usd)} | "
                f"{_millions(row.payoff_lost_to_floor_usd)} | "
                f"{row.share_changing_decision:.3f} | {row.evidence_read or 'none'} | "
                f"{row.holes_valued_on_it or 'none'} | "
                f"{_millions(row.programme_value_of_information_usd)}{best} |"
            )
    return "\n".join(lines) + "\n"


def _rate_lines(facts: Mapping[str, Any], holes: pd.DataFrame) -> list[str]:
    """The base rate the classes of record are taken at, and how many holes fall in each class
    at each base rate the holes were valued at."""

    from mining_pipeline.core.economics.information_value import CLASSES

    base_rate = facts.get("base_rate")
    if not base_rate:
        return []
    counted = [
        f"at the {rate} base rate "
        + ", ".join(f"{int((holes[column] == name).sum())} {name}" for name in CLASSES)
        for rate in ("low", "high")
        if (column := f"hole_class_{rate}") in holes
    ]
    return [
        f"Classes, values and ranks of record are at the {base_rate} base rate"
        + (": " + "; ".join(counted) if counted else "")
        + ".",
        "",
    ]


def _no_hole_lines(record: Mapping[str, Any]) -> list[str]:
    """Why the drill calculation designed no hole, so there is nothing to value."""

    return [
        "## No hole designed",
        "",
        str(record["statement"]),
        "",
        *(f"- {reason}" for reason in record["reasons"]),
        "",
    ]


def _economics_lines(economics: Mapping[str, Any]) -> list[str]:
    """What the drill calculation's values rest on: its economics mode and why, the deposit
    types counted as worth nothing and the economic plan's first hole."""

    worthless = economics.get("types_counted_worth_nothing") or {}
    plan = economics.get("economic_plan") or {}
    return [
        f"Basis: the drill calculation's own values (economics {economics['mode']}: "
        f"{economics['why']}).",
        "",
        *(
            [
                "Types the deposit-value run does not value, counted as worth nothing: "
                + ", ".join(
                    f"{name} ({share:.0%} of the realisations)" for name, share in worthless.items()
                )
                + ".",
                "",
            ]
            if worthless
            else []
        ),
        *(
            [
                f"The economic contingent plan's first hole is {plan['first_hole']}"
                + (
                    ""
                    if plan.get("drill_first_hole")
                    else ", whose plan is worth no more than its cost"
                )
                + ".",
                "",
            ]
            if plan.get("first_hole")
            else []
        ),
    ]


def write_hole_values(
    output: Path, *, holes: pd.DataFrame, targets: pd.DataFrame, facts: Mapping[str, Any]
) -> dict[str, Any]:
    """Write the tables, facts and summary into ``output``; return what the run records."""

    from mining_pipeline.strict_json import dump_json, finite_or_none

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    for name, frame in ((HOLES, holes), (TARGETS, targets)):
        atomic_bytes(output / name, frame.to_csv(index=False, lineterminator="\n").encode("utf-8"))
    record = {
        **facts,
        "holes": holes.to_dict("records"),
        "targets": targets.to_dict("records"),
        "alternatives": ALTERNATIVES,
        "qualification": qualification(facts),
    }
    atomic_bytes(
        output / FACTS,
        dump_json(finite_or_none(json.loads(json.dumps(record, default=_plain)))).encode("utf-8"),
    )
    atomic_bytes(output / SUMMARY, _summary(facts, holes, targets).encode("utf-8"))
    counts = holes["hole_class"].value_counts().to_dict() if len(holes) else {}
    return {
        "status": facts["status"],
        "classes": {name: int(counts.get(name, 0)) for name in facts["classes"]},
        "holes": [
            {
                "hole": row["hole_id"],
                "tier": row.get("tier", "target"),
                "class": row["hole_class"],
                "value_of_information_usd_m": round(row["value_of_information_usd"] / 1e6, 3),
                "information_target": row["information_target"],
                "cost_usd_k": round(row["hole_cost_usd"] / 1e3, 1),
            }
            for row in holes.to_dict("records")
        ],
        "programme_value_of_information_usd_m": {
            f"{row['kind']}:{row['target']}": round(
                row["programme_value_of_information_usd"] / 1e6, 3
            )
            for row in targets.to_dict("records")
            if isinstance(row["best_hole"], str)
        },
        "outputs": [HOLES, TARGETS, FACTS, SUMMARY],
        "basis": facts.get("basis"),
        "qualification": qualification(facts),
    }


def _plain(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if hasattr(value, "item"):
        return value.item()
    return str(value)


@dataclass(frozen=True)
class HoleValues:
    """A finished ``drilling.hole-value`` run: its id, the drill run it valued, every candidate
    hole's row (``Hole_Values.csv``) and its facts (``Hole_Value_Facts.json``), whose ``basis``
    says what the values rest on and whose ``status`` whether the economic inputs are
    confirmed."""

    run_id: str
    drill_run: str
    holes: pd.DataFrame
    facts: Mapping[str, Any] = field(default_factory=dict)

    def drawn(self, design_ids: Sequence[str]) -> list[str]:
        """Those of ``design_ids`` worth putting in a package: the resource and exploration
        holes."""

        keep = set(self.holes.loc[self.holes["hole_class"] != "not worth drilling", "design_id"])
        return [design for design in design_ids if design in keep]


def read_hole_values(folder: Path) -> HoleValues:
    """The run in ``folder`` (its scientific folder)."""

    from mining_pipeline.products import sheet_package

    folder, run_id = sheet_package.run_folder(Path(folder), "drilling.hole-value", FACTS)
    facts = json.loads((folder / FACTS).read_text(encoding="utf-8"))
    holes = pd.read_csv(folder / HOLES, dtype={"design_id": str, "hole_id": str})
    return HoleValues(run_id, str(facts["runs"]["drill_run"]), holes, facts)
