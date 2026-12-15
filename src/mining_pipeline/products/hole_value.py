"""The outputs of ``drilling.hole-value``: every candidate hole of a drill calculation with its
class, the value of the targets it tests, the value of what it would learn and its cost.

Written beside the operation's records, as the drill calculation writes its tables:

- ``Hole_Values.csv``: every candidate (programme holes, the other searched options and the
  declared holes), ranked by class and then by the value of its information less its cost,
  with the target that value is of and the other candidates whose value is of the same target;
- ``Target_Information.csv``: by the targets basis, every target a candidate tests, with its
  value and decision, the value of a crossing hole's information about it and the part of it
  the floor on P(economic) turns away, the evidence a hole reads that the target has not already
  shown, its chance of a deposit now and after a crossing hole's log of mineralisation alone
  (mineralised or not) with its mean value after either, whether the floor alone holds it back,
  how far the family-weighted update drifts from an exact one, and its one value at programme
  level: that of the best of the holes whose value
  is of it, which are alternatives; by the realisations basis, the linked target as the drill
  calculation's realisations hold it, with the go rule's decision now and its value at
  programme level;
- ``Hole_Value_Facts.json`` (everything above with every setting, cost and source) and
  ``Hole_Value_Summary.md``;
- where the run timed its holes on the company's rigs (``rig_time`` in its facts):
  ``Hole_Rig_Time.csv``, each hole's time on each rig, and ``Rig_Rates.csv``, each hole of the
  drillhole database whose shift reports gave the rates, with its stretch and rate.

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
from mining_pipeline.core.datasets.renamed_keys import read_record, read_table
from mining_pipeline.core.datasets.run_folders import run_folder
from mining_pipeline.core.datasets.values import as_float
from mining_pipeline.core.drilling.collar_sites import beyond_limits, flagged, marked
from mining_pipeline.core.drilling.field_ids import FIELD_ID, with_field_ids
from mining_pipeline.core.economics.information_value import (
    VALUE_OF_INFORMATION_MEANING,
    VALUE_STATUSES,
)

__all__ = [
    "FACTS",
    "HOLES",
    "HOLE_RIG_TIME",
    "NO_CHOICE_CHANGED",
    "QUALIFICATION",
    "QUALIFICATION_REALISED",
    "RIG_RATES",
    "TARGETS",
    "HoleValues",
    "at_base_rates",
    "information_usd",
    "read_hole_values",
    "rig_days_brief",
    "rig_time_statement",
    "rig_time_words",
    "write_hole_values",
]

HOLES = "Hole_Values.csv"
TARGETS = "Target_Information.csv"
FACTS = "Hole_Value_Facts.json"
SUMMARY = "Hole_Value_Summary.md"
HOLE_RIG_TIME = "Hole_Rig_Time.csv"
RIG_RATES = "Rig_Rates.csv"
#: The deposit-body trenches valued by their bodies (``hole_value_trenches``); written only where
#: the drill calculation proposed one.
TRENCHES = "Trench_Values.csv"
#: The columns of ``Hole_Rig_Time.csv``: a hole, a rig and the hole's time on it
#: (``core.drilling.rig_time.hole_time``).
RIG_TIME_COLUMNS = (
    "hole_id", "candidate", "rank", "hole_class", "planned_depth_m", "dip_deg", "rig",
    "core_size", "capacity_m", "capacity_basis", "drillable", "shifts", "shifts_low",
    "shifts_high", "days", "days_low", "days_high", "move_days", "move_days_low",
    "move_days_high", "total_days", "total_days_low", "total_days_high",
    "beyond_measured_depth", "note",
)  # fmt: skip
#: The columns of ``Hole_Values.csv`` and ``Target_Information.csv`` valued by the targets each
#: hole tests, which a run of no hole writes empty, so every reader finds its columns.
HOLE_COLUMNS = (
    "hole_id", FIELD_ID, "candidate", "tier", "site_flag", "body_flag", "design_id", "region_id",
    "region_decided",
    "easting", "northing",
    "rl_m", "azimuth_deg", "dip_deg", "planned_depth_m", "hit_fraction", "deviated_hit_fraction",
    "crossing_share", "crossing_basis", "crossing_share_by_type", "entry_m_p50", "exit_m_p50",
    "information_gain_nats", "targets_tested", "go_targets_tested", "target", "target_kind",
    "target_decision", "target_value_mean_usd", "target_value_p10_usd", "target_value_p50_usd",
    "target_value_p90_usd", "target_p_economic_low", "target_p_economic_high",
    "information_target", "information_target_kind", "information_p_deposit_now",
    "information_flip_p_deposit_now", "information_flip_value_mean_now_usd",
    "value_of_information_usd",
    "value_of_information_se_usd", "information_basis", "value_of_information_on_miss_usd",
    "types_at_overall_crossing_share", "hole_cost_usd", "net_value_of_information_usd",
    "hole_class", "value_status", "rank", "holes_sharing_information_target",
    "target_decision_low", "target_value_mean_usd_low", "value_of_information_usd_low",
    "net_value_of_information_usd_low", "hole_class_low", "value_status_low",
    "information_p_deposit_now_low",
    "information_flip_p_deposit_now_low", "information_flip_value_mean_now_usd_low",
    "target_decision_high", "target_value_mean_usd_high", "value_of_information_usd_high",
    "net_value_of_information_usd_high", "hole_class_high", "value_status_high",
    "information_p_deposit_now_high",
    "information_flip_p_deposit_now_high", "information_flip_value_mean_now_usd_high",
)  # fmt: skip
TARGET_COLUMNS = (
    "target", "kind", "decision", "value_mean_usd", "value_p10_usd", "value_p90_usd",
    "p_economic_low", "p_economic_high", "value_of_information_given_crossing_usd",
    "value_of_information_se_usd", "payoff_lost_to_floor_usd", "share_changing_decision",
    "held_back_by_probability_floor_alone", "value_mean_now_usd", "value_mean_after_p10_usd",
    "value_mean_after_p50_usd", "value_mean_after_p90_usd", "largest_weight_drift",
    "p_deposit_now", "p_mineralised_log", "p_deposit_after_mineralised_log",
    "value_mean_after_mineralised_log_usd", "p_deposit_after_unmineralised_log",
    "value_mean_after_unmineralised_log_usd", "flip_scale", "flip_p_deposit_now",
    "flip_value_mean_now_usd", "kinds_read",
    "evidence_read", "draws", "holes_valued_on_it", "best_hole",
    "programme_value_of_information_usd", "programme_value_of_information_se_usd",
    "decision_low", "value_mean_usd_low", "value_of_information_given_crossing_usd_low",
    "programme_value_of_information_usd_low", "p_deposit_now_low", "flip_p_deposit_now_low",
    "flip_value_mean_now_usd_low",
    "decision_high", "value_mean_usd_high", "value_of_information_given_crossing_usd_high",
    "programme_value_of_information_usd_high", "p_deposit_now_high", "flip_p_deposit_now_high",
    "flip_value_mean_now_usd_high",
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
    "which are not probabilities of discovery. What a hole would learn is drawn from the same "
    "drafted likelihoods for the kinds of evidence a drilled hole shows and its target has not "
    "already shown, which read which type explains the target, and from its log of whether the "
    "target is mineralised, which reads whether a deposit is there through two chances that "
    "are judgements for the owner's review (Method). The share of plausible models in which "
    "the hole meets its target is the drill "
    "calculation's hit fraction (by deposit type where its realisations carry one), a "
    "frequency over the stated models. The go rule's minimum "
    "value is read as the cost of pursuing a target, and a value of information below zero "
    "means that following the rule after the hole is expected to pay less than following it "
    "now. A hole's value of information is of one target; the values of holes whose value is "
    "of the same target are alternatives and are never added. Nothing here is a resource or a "
    "reserve, and no tonnage comes from geophysics. " + VALUE_OF_INFORMATION_MEANING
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
    "read through the logging channel the designs were scored with, which does not depend on "
    "whether the realisation holds a deposit, so no log moves the chance of one. The go rule's "
    "minimum "
    "value is read as the cost of pursuing a target, and a value of information below zero "
    "means that following the rule after the hole is expected to pay less than following it "
    "now. Every hole's value is of the one linked target; the values of holes are alternatives "
    "and are never added. Every value is a score of the go rule over the calculation's own "
    "realisations, in scenario dollars, conditional on them, the deposit-type link and the "
    "deposit-value run: not a forecast of money the company would gain. Nothing here is a "
    "resource or a reserve, and no tonnage comes from geophysics."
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
    "other learns nothing more about its deposit type; what a second log of mineralisation "
    "would add about whether a deposit is there is not valued. Each target's one value at "
    "programme level is its best hole's (Targets tested)."
)


def _millions(value: Any) -> str:
    number = as_float(value)
    return f"{number / 1e6:,.1f}" if math.isfinite(number) else "-"


def _body_flag(row: Mapping[Any, Any]) -> str:
    """A deposit-body hole's flag where its body's run ranks barren ground first
    (``body_holes.BODY_FLAG``), as the table's tier cell adds it; empty otherwise."""

    flag = row.get("body_flag")
    return f"; {flag}" if isinstance(flag, str) and flag.strip() else ""


#: Said beside a value of information that rounds to nothing. 'USD 0' alone read as a value never
#: set, where it means that no result of the hole or trench would change a choice.
NO_CHOICE_CHANGED = "no result would change a choice"


def at_base_rates(row: Mapping[str, Any], class_column: str) -> list[dict[str, Any]]:
    """A hole's or trench's class and value at each published base rate it was valued at
    (``mine_economics.BASE_RATES``), from its row of ``Hole_Values.csv`` or ``Trench_Values.csv``
    (``class_column`` ``hole_class`` or ``trench_class``): each its ``rate``, ``class``, value of
    information and net value, a value the run left empty None. Empty for a run made before the
    two rates."""

    from mining_pipeline.core.economics.mine_economics import BASE_RATES

    def given(value: Any) -> float | None:
        number = as_float(value)
        return number if math.isfinite(number) else None

    return [
        {
            "rate": rate,
            "class": str(row[f"{class_column}_{rate}"]),
            "value_of_information_usd": given(row.get(f"value_of_information_usd_{rate}")),
            "net_value_of_information_usd": given(row.get(f"net_value_of_information_usd_{rate}")),
        }
        for rate in BASE_RATES
        if isinstance(row.get(f"{class_column}_{rate}"), str)
    ]


def information_usd(value: Any, *, millions: bool = False) -> str:
    """A value of information as the packages print it: in US dollars, in millions to one
    decimal where ``millions``, followed by :data:`NO_CHOICE_CHANGED` where it rounds to
    nothing; ``not valued`` where the run gives none."""

    number = as_float(value)
    if not math.isfinite(number):
        return "not valued"
    shown = f"USD {number / 1e6:,.1f} M" if millions else f"USD {number:,.0f}"
    nothing = round(number / 1e6, 1) == 0 if millions else round(number) == 0
    return f"{shown} ({NO_CHOICE_CHANGED})" if nothing else shown


def _class_text(label: Any, status: Any) -> str:
    """A class with why it was given (``value_status``) where the run recorded it; runs made
    before 15 December 2026 record the class alone."""

    return f"{label} ({status})" if isinstance(status, str) and status else str(label)


def _thousands(value: Any) -> str:
    number = as_float(value)
    return f"{number / 1e3:,.0f}" if math.isfinite(number) else "-"


def _chances(row: Any) -> str:
    """A target's chance of a deposit now and after either log of mineralisation alone."""

    found = [
        as_float(getattr(row, name, None))
        for name in (
            "p_deposit_now",
            "p_deposit_after_mineralised_log",
            "p_deposit_after_unmineralised_log",
        )
    ]
    if not all(math.isfinite(value) for value in found):
        return "-"
    return ", ".join(f"{value:.2%}" for value in found)


def qualification(facts: Mapping[str, Any]) -> str:
    """The qualification of a run's values, by what they rest on (``basis``)."""

    return QUALIFICATION_REALISED if facts.get("basis") == "realisations" else QUALIFICATION


def _summary(
    facts: Mapping[str, Any],
    holes: pd.DataFrame,
    targets: pd.DataFrame,
    trenches: pd.DataFrame | None = None,
) -> str:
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
        f"{facts['runs']['value_run']}, deposit hypotheses {facts['runs']['hypotheses_run']}"
        + (
            f", drillhole database {facts['runs']['database_run']} (rig time)."
            if facts["runs"].get("database_run")
            else "."
        ),
        "",
        "## Method",
        "",
        *(f"- {item}" for item in facts["method"]),
        "",
        "## Classes",
        "",
        *(f"- **{name}**: {rule}" for name, rule in facts["classes"].items()),
        "",
        "Beside its class each hole says why it has it (value_status):",
        "",
        *(f"- **{name}**: {meaning}." for name, meaning in VALUE_STATUSES.items()),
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
    for row, own in zip(holes.itertuples(), holes.to_dict("records"), strict=True):
        tier = getattr(row, "tier", "target")
        tier = "target" if not isinstance(tier, str) else tier
        tier = (
            tier
            if tier == "target"
            else f"DEPOSIT BODY (tests a deposit-hypothesis body{_body_flag(own)})"
            if tier == "deposit body"
            else f"{tier.upper()} (NOT A TARGET)"
        )
        target = f"{row.target} ({row.target_decision})" if isinstance(row.target, str) else "none"
        of = f" ({row.information_target})" if isinstance(row.information_target, str) else ""
        others = row.holes_sharing_information_target
        lines.append(
            f"| {row.rank} | {marked(row.hole_id, own)} | {row.candidate} | {tier} | "
            f"{_class_text(row.hole_class, own.get('value_status'))} | "
            f"{target} | "
            f"{_millions(row.target_value_mean_usd)} ({_millions(row.target_value_p10_usd)}-"
            f"{_millions(row.target_value_p90_usd)}) | {row.crossing_share:.2f} | "
            f"{_millions(row.value_of_information_usd)}{of} | "
            f"{others if isinstance(others, str) and others else 'none'} | "
            f"{_thousands(row.hole_cost_usd)} |"
        )
    records = holes.to_dict("records")
    if facts.get("site_footnote") and any(
        flagged(row) and not beyond_limits(row) for row in records
    ):
        lines += ["", str(facts["site_footnote"])]
    if facts.get("limits_footnote") and any(beyond_limits(row) for row in records):
        lines += ["", str(facts["limits_footnote"])]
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
            "| Target | Kind | Decision | Mean value, USD M | Chance of a deposit now, after a "
            "mineralised log alone and after an unmineralised one | Mean value after a "
            "mineralised log alone, USD M | Value of a crossing hole's "
            "information, USD M | Of it, payoff the floor turns away, USD M | Share of results "
            "changing the decision | Evidence a hole reads that the target has not shown | "
            "Holes whose value is of it (alternatives) | Value at programme level (best hole), "
            "USD M |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for row in targets.itertuples():
            best = f" ({row.best_hole})" if isinstance(row.best_hole, str) else ""
            lines.append(
                f"| {row.target} | {row.kind} | {row.decision} | "
                f"{_millions(row.value_mean_usd)} | {_chances(row)} | "
                f"{_millions(getattr(row, 'value_mean_after_mineralised_log_usd', None))} | "
                f"{_millions(row.value_of_information_given_crossing_usd)} | "
                f"{_millions(row.payoff_lost_to_floor_usd)} | "
                f"{row.share_changing_decision:.3f} | {row.evidence_read or 'none'} | "
                f"{row.holes_valued_on_it or 'none'} | "
                f"{_millions(row.programme_value_of_information_usd)}{best} |"
            )
    if facts.get("rig_time"):
        lines += _rig_time_lines(facts["rig_time"], holes)
    if trenches is not None and len(trenches):
        lines += _trench_lines(facts["body_trenches"], trenches)
    return "\n".join(lines) + "\n"


def _trench_lines(record: Mapping[str, Any], trenches: pd.DataFrame) -> list[str]:
    """The summary's section on the deposit-body trenches."""

    lines = [
        "",
        "## Deposit-body trenches (NOT TARGETS)",
        "",
        record["rule"],
        "",
        *(f"- **{name}**: {rule}" for name, rule in record["classes"].items()),
        "",
        "| Trench | Body (leading model, support ratio) | Hole through it | Metres across the body "
        "| Value of information, USD M | Cost, USD k | Class |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in trenches.itertuples():
        hole = row.body_hole if isinstance(row.body_hole, str) and row.body_hole else "none"
        lines.append(
            f"| {row.trench_id} | {row.body_id} ({row.body_model_label}, "
            f"{as_float(row.body_support_ratio):.3g}) | {hole} | {as_float(row.body_m):.0f} | "
            f"{_millions(row.value_of_information_usd)} | {_thousands(row.trench_cost_usd)} | "
            f"{_class_text(row.trench_class, getattr(row, 'value_status', None))} |"
        )
    return lines


def _rate_lines(facts: Mapping[str, Any], holes: pd.DataFrame) -> list[str]:
    """The base rate the classes of record are taken at, and how many holes fall in each class
    at each base rate the holes were valued at."""

    from mining_pipeline.core.economics.information_value import CLASSES
    from mining_pipeline.core.economics.mine_economics import BASE_RATES

    base_rate = facts.get("base_rate")
    if not base_rate:
        return []
    counted = [
        f"at the {rate} base rate "
        + ", ".join(f"{int((holes[column] == name).sum())} {name}" for name in CLASSES)
        for rate in BASE_RATES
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


def _by_rig(value: Any) -> dict[str, dict[str, Any]]:
    """A hole's times by rig, as ``Hole_Values.csv`` writes them (JSON) or as a mapping; empty
    where the run timed no hole."""

    if isinstance(value, Mapping):
        return {str(rig): dict(found) for rig, found in value.items()}
    if isinstance(value, str) and value.strip():
        return json.loads(value)
    return {}


def _range(found: Mapping[str, Any], name: str) -> str:
    low, high = found.get(f"{name}_low"), found.get(f"{name}_high")
    return f"{found[name]:.1f} ({low:.1f}-{high:.1f})"


def rig_time_words(by_rig: Any) -> str:
    """A hole's time on each rig in words: its days of drilling at the rig's pooled rate with
    the range of the rig's slowest and fastest measured hole, its shifts, and the rig's mean move
    with its measured range; or why the rig gives it no time."""

    parts = []
    for rig, found in _by_rig(by_rig).items():
        if found.get("days") is not None:
            # Moves done within the shift they began in take no whole day; 'moving 0.0
            # (0.0-0.0) days' read as a value never measured.
            moving = (
                ", no move measured"
                if found.get("move_days") is None
                else ", moving within the shift the move began in"
                if round(as_float(found.get("move_days_high", found["move_days"])), 1) == 0
                else f", moving {_range(found, 'move_days')} days"
            )
            deeper = (
                ", deeper than any shift measured on it" if found["beyond_measured_depth"] else ""
            )
            parts.append(
                f"{rig}: {_range(found, 'days')} days drilling, {found['shifts']:.1f} shifts"
                f"{moving}{deeper}"
            )
        elif not found.get("drillable"):
            parts.append(f"{rig} cannot drill it: {found['note']}")
        else:
            parts.append(f"{rig}: {found['note']}")
    return "; ".join(parts)


def rig_days_brief(by_rig: Any) -> str:
    """A hole's central days on each rig, drilling and moving, in a few words for a table cell;
    empty where the run timed no hole."""

    parts = []
    for rig, found in _by_rig(by_rig).items():
        total = found.get("total_days")
        if total is not None:
            parts.append(f"{rig} {total:.1f}")
        else:
            parts.append(f"{rig} {'cannot drill' if not found.get('drillable') else 'not timed'}")
    return ", ".join(parts)


def rig_time_statement(record: Mapping[str, Any]) -> str:
    """How a run timed its holes on the company's rigs, in one paragraph: the database run, each
    rig's pooled rate a day with its slowest and fastest hole, its deepest measured shift and
    measured moves, and the rows not read."""

    per_day = int(record["shifts_per_day"])
    rates = []
    for rig, rate in record["rates"].items():
        measured = f"{rate['moves']} move{'s' if rate['moves'] != 1 else ''} measured, "
        # A move done within the shift it began in takes no whole shift; '0.0 whole shifts on
        # average (0-0)' read as a value never measured.
        moves = (
            "no move measured"
            if not rate["moves"]
            else measured + "each done within the shift it began in"
            if round(as_float(rate["move_shifts_max"]), 1) == 0
            else measured + f"{rate['move_shifts']:.1f} whole shifts on average "
            f"({rate['move_shifts_min']:.0f}-{rate['move_shifts_max']:.0f})"
        )
        rates.append(
            f"the {rig} advanced {rate['metres']:,.1f} m over {rate['shifts']} elapsed shifts on "
            f"{rate['holes']} holes, {rate['metres_per_day']:.1f} m a day pooled "
            f"({rate['slowest_metres_per_day']:.1f} on {rate['slowest_hole']} to "
            f"{rate['fastest_metres_per_day']:.1f} on {rate['fastest_hole']}), its deepest shift "
            f"reaching {rate['deepest_m']:,.1f} m in {rate['deepest_hole']}, {moves}"
        )
    rows = record["rows"]
    reasons = "; ".join(f"{why} ({count})" for why, count in rows["left_out_by_reason"].items())
    unmeasured = [
        f"{row['hole_id']} on the {row['rig']} ({row['not_measured_because']})"
        for row in record["holes_measured"]
        if not row["measured"]
    ]
    size = record["core_size"]
    return (
        f"Time on the company's rigs is measured from the shift reports of drillhole database run "
        f"{record['database_run']}, {per_day} shifts a day ({', '.join(record['shifts'])}): "
        + ("; ".join(rates) if rates else "no rig of the equipment file was measured")
        + f". Of its {rows['drilling_shifts']} drilling-shift rows {rows['read']} are read"
        + (f" and {rows['left_out']} left out ({reasons})" if rows["left_out"] else "")
        + "."
        + (f" Not measured: {'; '.join(unmeasured)}." if unmeasured else "")
        + (
            f" Holes are drilled {size}, each rig to its {size} capacity."
            if size
            else " The drill calculation declares no core size, so each rig's most conservative "
            "capacity stands."
        )
        + f" Which name is which rig: {record['names_basis'].rstrip('.')}."
    )


def _rig_time_lines(record: Mapping[str, Any], holes: pd.DataFrame) -> list[str]:
    """The summary's account of the holes' time on the company's rigs: the rates measured and
    the holes, rows and moves behind them, each hole's time on each rig and the programme's."""

    rigs = [str(rig) for rig in record["rig_names"]]
    lines = [
        "",
        "## Time on each rig",
        "",
        record["statement"],
        "",
        "| Rig | Names in the shift reports | Holes measured | Metres advanced | Shifts elapsed | "
        "Metres a day, pooled | Slowest hole, m a day | Fastest hole, m a day | Deepest shift, m | "
        "Moves measured, mean (range), whole shifts |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for rig in rigs:
        rate = record["rates"].get(rig)
        names = ", ".join(record["rig_names"][rig])
        if rate is None:
            lines.append(f"| {rig} | {names} | 0 | - | - | - | - | - | - | - |")
            continue
        moves = (
            f"{rate['moves']}: {rate['move_shifts']:.1f} ({rate['move_shifts_min']:.0f}-"
            f"{rate['move_shifts_max']:.0f})"
            if rate["moves"]
            else "none"
        )
        lines.append(
            f"| {rig} | {names} | {rate['holes']} | {rate['metres']:,.1f} | {rate['shifts']} | "
            f"{rate['metres_per_day']:.1f} | {rate['slowest_metres_per_day']:.1f} "
            f"({rate['slowest_hole']}) | {rate['fastest_metres_per_day']:.1f} "
            f"({rate['fastest_hole']}) | {rate['deepest_m']:,.1f} ({rate['deepest_hole']}) | "
            f"{moves} |"
        )
    left = record["left_out"]
    if left:
        lines += ["", "Rows not read:", ""]
        lines += [
            f"- {row.get('hole_id')} {row.get('date')} {row.get('shift')}, rig "
            f"{row.get('rig_written') or 'blank'}, {as_float(row.get('from_m')):g}-"
            f"{as_float(row.get('to_m')):g} m: {row['reason']}"
            for row in left
        ]
    other = record["rows"]["other_tables"]
    if other:
        lines += [
            "",
            "Rows of other tables, not drilling shifts and not read: "
            + ", ".join(f"{name} {count}" for name, count in other.items())
            + ".",
        ]
    lines += [
        "",
        "### Holes measured",
        "",
        "| Rig | Hole | First shift | Last shift | Stretch, m | Of it with no row, m | Before the "
        "first shift, m | After the last shift, m | Shifts elapsed | Metres a day | Measured |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in record["holes_measured"]:
        lines.append(
            f"| {row['rig']} | {row['hole_id']} | {row['first_date']} {row['first_shift']} | "
            f"{row['last_date']} {row['last_shift']} | {row['from_m']:g}-{row['to_m']:g} | "
            f"{row['unrecorded_in_stretch_m']:.1f} | {row['before_first_shift_m']:.1f} | "
            f"{_tenths(row['after_last_shift_m'])} | {row['elapsed_shifts']} | "
            f"{row['metres_per_day']:.1f} | "
            f"{'yes' if row['measured'] else 'no: ' + row['not_measured_because']} |"
        )
    if record["moves"]:
        lines += [
            "",
            "### Moves between holes",
            "",
            "| Rig | From | To | Last shift | Next shift | Whole shifts between | Measured |",
            "|---|---|---|---|---|---|---|",
        ]
        lines += [
            f"| {row['rig']} | {row['from_hole']} | {row['to_hole']} | {row['last_shift']} | "
            f"{row['next_shift']} | {row['gap_shifts']} | "
            f"{'yes' if row['measured'] else 'no: ' + row['not_measured_because']} |"
            for row in record["moves"]
        ]
    if len(holes):
        lines += [
            "",
            "### Each hole",
            "",
            "Days drilling at the rig's pooled rate (the range of its slowest and fastest hole) "
            "and days moving onto the hole.",
            "",
            "| Rank | Hole | Candidate | Length, m | " + " | ".join(rigs) + " |",
            "|---|---|---|---|" + "---|" * len(rigs),
        ]
        for row in holes.to_dict("records"):
            by_rig = _by_rig(row.get("rig_time_by_rig"))
            cells = [_hole_cell(by_rig.get(rig, {})) for rig in rigs]
            lines.append(
                f"| {row.get('rank')} | {marked(row['hole_id'], row)} | {row['candidate']} | "
                f"{as_float(row['planned_depth_m']):,.0f} | " + " | ".join(cells) + " |"
            )
    programme = record["programme"]
    lines += ["", "### Programme", ""]
    if programme["holes"]:
        lines += [
            f"The drill calculation's programme, {len(programme['holes'])} holes "
            f"({', '.join(programme['holes'])}), on one rig, each hole with one move. The ranges "
            "take every hole at the rate of the rig's fastest and slowest measured hole.",
            "",
            "| Rig | Holes timed | Drilling, days | Moving, days | Total, days | Cannot drill | "
            "Deeper than measured |",
            "|---|---|---|---|---|---|---|",
        ]
        for rig, total in programme["by_rig"].items():
            lines.append(
                f"| {rig} | {total['holes_timed']} of {total['holes']} | "
                f"{_total(total, 'days')} | {_total(total, 'move_days')} | "
                f"{_total(total, 'total_days')} | {', '.join(total['not_drillable']) or 'none'} | "
                f"{', '.join(total['beyond_measured_depth']) or 'none'} |"
            )
    else:
        lines.append("The drill calculation has no programme hole to total.")
    lines += ["", "Method:", "", *(f"- {item}" for item in record["method"])]
    return lines


def _tenths(value: Any) -> str:
    number = as_float(value)
    return f"{number:.1f}" if math.isfinite(number) else "-"


def _total(total: Mapping[str, Any], name: str) -> str:
    if total.get(name) is None:
        return "-"
    return f"{total[name]:,.1f} ({total[f'{name}_low']:,.1f}-{total[f'{name}_high']:,.1f})"


def _hole_cell(found: Mapping[str, Any]) -> str:
    if found.get("days") is not None:
        move = f" + {_range(found, 'move_days')}" if found.get("move_days") is not None else ""
        deeper = " (deeper than measured)" if found.get("beyond_measured_depth") else ""
        return f"{_range(found, 'days')}{move}{deeper}"
    return "cannot drill" if not found.get("drillable") else "not timed"


def _hole_rig_time(holes: pd.DataFrame) -> pd.DataFrame:
    """``Hole_Rig_Time.csv``: one row for each hole and rig."""

    rows = [
        {
            **{key: item.get(key) for key in RIG_TIME_COLUMNS[:6]},
            **{key: found.get(key) for key in RIG_TIME_COLUMNS[6:]},
        }
        for item in holes.to_dict("records")
        for found in _by_rig(item.get("rig_time_by_rig")).values()
    ]
    return pd.DataFrame(rows, columns=list(RIG_TIME_COLUMNS))


def write_hole_values(
    output: Path,
    *,
    holes: pd.DataFrame,
    targets: pd.DataFrame,
    facts: Mapping[str, Any],
    trenches: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Write the tables, facts and summary into ``output``; return what the run records.
    ``trenches`` are the deposit-body trenches valued by their bodies, None where the drill
    calculation proposed none."""

    from mining_pipeline.strict_json import write_json

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    drill_run = str(facts["runs"]["drill_run"])
    holes = with_field_ids(holes, drill_run, "hole_id")
    if trenches is not None:
        trenches = with_field_ids(trenches, drill_run, "trench_id")
    rig_time = facts.get("rig_time")
    tables = [(HOLES, holes), (TARGETS, targets)]
    if rig_time:
        tables += [
            (HOLE_RIG_TIME, with_field_ids(_hole_rig_time(holes), drill_run, "hole_id")),
            (RIG_RATES, pd.DataFrame(rig_time["holes_measured"])),
        ]
    if trenches is not None:
        tables.append((TRENCHES, trenches))
    for name, frame in tables:
        atomic_bytes(output / name, frame.to_csv(index=False, lineterminator="\n").encode("utf-8"))
    record = {
        **facts,
        "holes": holes.to_dict("records"),
        "targets": targets.to_dict("records"),
        **({"trenches": trenches.to_dict("records")} if trenches is not None else {}),
        "alternatives": ALTERNATIVES,
        "qualification": qualification(facts),
        "value_statuses": dict(VALUE_STATUSES),
    }
    write_json(output / FACTS, record)
    atomic_bytes(output / SUMMARY, _summary(facts, holes, targets, trenches).encode("utf-8"))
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
        "outputs": [
            HOLES,
            TARGETS,
            FACTS,
            SUMMARY,
            *([HOLE_RIG_TIME, RIG_RATES] if rig_time else []),
            *([TRENCHES] if trenches is not None else []),
        ],
        "basis": facts.get("basis"),
        "qualification": qualification(facts),
        **({"rig_time": _rig_time_result(rig_time)} if rig_time else {}),
        **(
            {
                "trenches": [
                    {
                        "trench": row["trench_id"],
                        "body": row["body_id"],
                        "class": row["trench_class"],
                        "value_of_information_usd_m": round(
                            row["value_of_information_usd"] / 1e6, 3
                        ),
                    }
                    for row in trenches.to_dict("records")
                ]
            }
            if trenches is not None
            else {}
        ),
    }


def _rig_time_result(record: Mapping[str, Any]) -> dict[str, Any]:
    """What the run records of its rig time: the database run, each rig's pooled metres a day
    and the programme's total days on each rig."""

    return {
        "database_run": record["database_run"],
        "metres_per_day": {
            rig: round(rate["metres_per_day"], 1) for rig, rate in record["rates"].items()
        },
        "programme_total_days": {
            rig: None if total["total_days"] is None else round(total["total_days"], 1)
            for rig, total in record["programme"]["by_rig"].items()
        },
    }


@dataclass(frozen=True)
class HoleValues:
    """A finished ``drilling.hole-value`` run: its id, the drill run it valued, every candidate
    hole's row (``Hole_Values.csv``) and its facts (``Hole_Value_Facts.json``), whose ``basis``
    says what the values rest on and whose ``status`` whether the economic inputs are
    confirmed; ``trenches`` its deposit-body trenches valued by their bodies
    (``Trench_Values.csv``), None where it valued none."""

    run_id: str
    drill_run: str
    holes: pd.DataFrame
    facts: Mapping[str, Any] = field(default_factory=dict)
    trenches: pd.DataFrame | None = None

    def drawn(self, design_ids: Sequence[str]) -> list[str]:
        """Those of ``design_ids`` worth putting in a package: the resource and exploration
        holes."""

        keep = set(self.holes.loc[self.holes["hole_class"] != "not worth drilling", "design_id"])
        return [design for design in design_ids if design in keep]


def read_hole_values(folder: Path) -> HoleValues:
    """The run in ``folder`` (its scientific folder)."""

    folder, run_id = run_folder(Path(folder), "drilling.hole-value", FACTS)
    facts = read_record(folder / FACTS)
    holes = read_table(folder / HOLES, dtype={"design_id": str, "hole_id": str})
    trenches = (
        read_table(folder / TRENCHES, dtype={"trench_id": str, "design_id": str})
        if (folder / TRENCHES).is_file()
        else None
    )
    return HoleValues(run_id, str(facts["runs"]["drill_run"]), holes, facts, trenches)
