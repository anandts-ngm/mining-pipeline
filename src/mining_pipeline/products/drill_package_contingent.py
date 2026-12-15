"""How the drill design package presents a run's contingent plans (``06_designs``'s
Contingent_Plan tables): each drawn design's stage and its place in the plans, the plans' tables
as the package writes them, and the lines its design pages give them.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.field_ids import with_field_ids
from mining_pipeline.core.drilling.package_models import num
from mining_pipeline.core.drilling.package_scene import PackageScene

__all__ = [
    "CONDITIONAL",
    "conditional_lines",
    "contingent_plan_lines",
    "contingent_role",
    "design_stage",
    "plan_methods",
    "plan_tables",
]


#: What a package says of a run's plans where its realisations are drawn from deposit types
#: without barren ground (audit DRL-08), the types filled in from the run's record.
CONDITIONAL = (
    "Every realisation these holes and plans were designed on holds a deposit of one of the "
    "linked deposit types ({types}); barren ground is not one of them (the deposit-type link's "
    "include_barren is false). The holes, their predicted intervals, chances and values are "
    "therefore conditional on a deposit being present: they are what they would be if one of "
    "those deposits is there, and they do not weigh the chance that none is."
)


def conditional_lines(S: PackageScene, wrap) -> list[str]:
    """The summary's statement that the run's plans are conditional on a deposit being present
    (:data:`CONDITIONAL`), where its deposit-type link leaves barren ground out; nothing for a
    run without a link or one whose types include barren ground."""

    link = S.deposit_link
    if not link or link.get("include_barren", True):
        return []
    types = ", ".join(str(name) for name in link.get("prior") or {}) or "none recorded"
    return ["", "CONDITIONAL ON A DEPOSIT", *wrap(CONDITIONAL.format(types=types))]


def design_stage(d: dict) -> str:
    """A programme hole's stage in the run (INITIAL or RESERVE for a target hole, NEAR MISS for
    a near-miss hole, DEPOSIT BODY for a deposit-body hole, BEST or ALTERNATIVE for a best
    exploration hole), 'option' for a Pareto-optimal design option."""

    return str(d["row"].get("stage", "INITIAL")) if d["programme"] else "option"


def _plan_amount(value, unit: str, se=None) -> str:
    """An expected value of the plan, with its Monte Carlo standard error where one is given,
    so a small or negative amount reads as what it is: not clearly different from zero."""

    if not np.isfinite(num(value)):
        return "-"
    spread = num(se) if se is not None else float("nan")
    if unit == "USD":
        error = f" ± {spread / 1e6:,.2f}" if np.isfinite(spread) else ""
        return f"USD {num(value) / 1e6:,.2f}{error} M"
    return f"{num(value):.2f}" + (f" ± {spread:.2f}" if np.isfinite(spread) else "")


def _plan_hole(S: PackageScene, design_id: str) -> str:
    """A design of a contingent plan by the name the package draws it under, if drawn."""

    drawn = {d["design_id"]: d["name"] for d in S.designs}
    name = drawn.get(design_id)
    return f"{name} (design {design_id})" if name and name != design_id else str(design_id)


def _plan_result(S: PackageScene, plan: pd.DataFrame, row) -> str:
    """The result that leads to a decision of the plan, in words: what the hole before it logs,
    how likely that is, and what it leaves (where the hole meets its target and, valued, the
    target's P(economic) and mean value)."""

    parent = plan[plan["branch"].astype(str) == str(row["branch"]).rsplit("/", 1)[0]].iloc[0]
    mineralised = row["logged_mineralised"]
    words = f"{_plan_hole(S, str(parent['hole']))} logs {row['logged_classes']}, " + (
        f"mineralised at {mineralised}"
        if isinstance(mineralised, str) and mineralised
        else "no mineralised interval"
    )
    left = (
        f"probability {num(row['result_probability']):.2f}; its target met in "
        f"{100 * num(row['target_met_after']):.0f} % of the models left"
    )
    if np.isfinite(num(row.get("value_mean_after_usd"))):
        left += (
            f", P(economic) {num(row['p_economic_after']):.2f}, mean USD "
            f"{num(row['value_mean_after_usd']) / 1e6:,.1f} M"
        )
    return f"{words} ({left})"


def _drawn_plans(S: PackageScene) -> list[tuple[str, pd.DataFrame, dict[str, Any]]]:
    """The run's plans as the package names them: each with its kind (``geological``,
    ``economic``) where the run drew two, else no kind, its table and its values."""

    plans = getattr(S, "plans", None)
    drawn = plans.drawn() if plans is not None else []
    return drawn if len(drawn) > 1 else [("", table, values) for _, table, values in drawn]


def plan_tables(S: PackageScene) -> dict[str, tuple[pd.DataFrame, str]]:
    """The tables of the run's contingent plans the package writes, by name."""

    # A plan names each hole by its design id; its field id is the one the package gives it,
    # by the run's own name of the hole.
    drawn = {d["design_id"]: d["run_hole_id"] or d["name"] for d in S.designs}
    return {
        f"{S.stem}_Contingent_Plan{'_Economic' if kind == 'economic' else ''}": (
            with_field_ids(table, S.run_id, "hole", names=drawn),
            "utf-8-sig",
        )
        for kind, table, _ in _drawn_plans(S)
    }


def contingent_plan_lines(S: PackageScene) -> list[str]:
    """The run's contingent plans in words for the summary page, the geological first: each
    one's first hole and, for each group of its results, the next hole or stop, with their
    probabilities and expected values (``Adaptive_Programme.csv``,
    ``Adaptive_Programme_Economic.csv``); nothing where the run made no plan."""

    out = []
    for kind, plan, values in _drawn_plans(S):
        out += _plan_lines(S, plan, values, kind)
    return out


def _plan_lines(S: PackageScene, plan: pd.DataFrame, values, kind: str) -> list[str]:
    import textwrap

    unit = str(plan["unit"].iloc[0])
    reward = (
        "value of information, USD"
        if unit == "USD"
        else "in the units of the hole search's score: information about the interpretations "
        "and target metres, less metres drilled"
    )
    first = plan[plan["step"] == 1].iloc[0]
    eced = "policy" in plan and str(first["policy"]) == "eced"
    table = f"{S.stem}_Contingent_Plan{'_Economic' if kind == 'economic' else ''}"
    out = [
        "",
        f"CONTINGENT PLAN{', ' + kind.upper() if kind else ''} ({'ECED policy; ' if eced else ''}"
        f"{reward}; the {table} table)",
    ]
    opening = (
        f"First hole {_plan_hole(S, str(first['hole']))}; "
        + (
            "then each next hole is chosen after the result of the one before (ECED, Chen, "
            f"Hassani and Krause 2017), {num(first['holes_drilled_mean']):.1f} holes on average; "
            "expected value of the policy "
            if eced
            else "expected value of the plan "
        )
        + _plan_amount(
            first["plan_value_given_result"], unit, first.get("plan_value_given_result_se")
        )
    )
    programme = values.get("fixed_programme")
    adapting = values.get("eced_over_programme" if eced else "adaptive_over_programme")
    if programme and adapting:
        opening += (
            f", against {_plan_amount(programme.get('mean'), unit, programme.get('se'))} for the "
            f"programme's first {len(programme.get('holes') or [])} holes drilled whatever they "
            f"log (choosing {'each' if eced else 'the'} next hole after the result adds "
            f"{_plan_amount(adapting.get('mean'), unit, adapting.get('se'))})"
        )
    lookahead, over = values.get("adaptive_plan"), values.get("eced_over_lookahead")
    if eced and lookahead and over:
        opening += (
            f"; the plan looking two or three holes ahead is worth "
            f"{_plan_amount(lookahead.get('mean'), unit, lookahead.get('se'))}, and the policy "
            f"adds {_plan_amount(over.get('mean'), unit, over.get('se'))} to it"
        )
    lines = [opening + "."]
    for _, row in plan[plan["step"] > 1].iterrows():
        share = (
            f" ({100 * num(row['share_taking_this_action']):.0f} % of these results)"
            if eced
            else ""
        )
        next_hole = (
            f"drill {_plan_hole(S, str(row['hole']))} next{share}, adding "
            f"{_plan_amount(row['hole_value'], unit, row.get('hole_value_se'))}"
            if row["hole"] != "stop"
            else f"stop{share}"
        )
        lines.append(
            "  " * (int(row["step"]) - 2) + f"If {_plan_result(S, plan, row)}: {next_hole}."
        )
    for line in lines:
        indent = "  " + " " * (len(line) - len(line.lstrip()))
        out += textwrap.wrap(
            line.strip(), 150, initial_indent=indent, subsequent_indent=indent + "  "
        )
    return out


def contingent_role(S: PackageScene, d: dict) -> str:
    """Where a drawn design stands in the run's contingent plans, in words, or nothing."""

    found = []
    for kind, plan, _ in _drawn_plans(S):
        rows = plan[plan["hole"].astype(str) == d["design_id"]]
        name = f"{kind} contingent plan" if kind else "contingent plan"
        if (rows["step"] == 1).any():
            found.append(f"The first hole of the run's {name}.")
            continue
        found += [
            f"Hole {int(row['step'])} of the {name} where {_plan_result(S, plan, row)}."
            for _, row in rows.iterrows()
        ]
    return " ".join(found)


def plan_methods(S: PackageScene) -> list[str]:
    """The statements of how the run's contingent plans were drawn."""

    drawn = _drawn_plans(S)
    if not drawn:
        return []
    plans = [table for _, table, _ in drawn]
    eced = any("policy" in plan and (plan["policy"] == "eced").any() for plan in plans)
    files = (
        "Adaptive_Programme.csv and Adaptive_Programme_Economic.csv"
        if len(drawn) > 1
        else "Adaptive_Programme.csv"
    )
    found = []
    if len(drawn) > 1:
        found.append(
            "Contingent plans: the run draws two with one machinery on the same scenarios, the "
            "geological plan on the hole search's own score (information about the "
            "interpretations and target metres, less metres drilled) and the economic plan on "
            "the value of information in USD under the go rule; the geological plan is given "
            "first, and the economics chooses neither the programme nor it."
        )
    if eced:
        found.append(
            f"Contingent plan: the run's own ({files}), by ECED (Chen, Hassani and Krause 2017): "
            "after each result the hole that best settles the decision per unit of cost, given "
            "the run's realisations re-weighted by Bayes' rule with the logging channel the "
            "designs were scored with, until the decision is settled, no hole is worth its cost "
            "or the hole limit is reached. It is valued by playing it out on scenarios its "
            "choices did not read, beside the lookahead plan; the table gives its first hole "
            "and, for each group of that hole's results, the next action most of the group "
            "takes."
        )
    else:
        found.append(
            f"Contingent plan: the run's own ({files}). A first hole and, for each group of its "
            "possible results, the next hole or none, chosen by looking ahead over the run's "
            "realisations re-weighted by Bayes' rule with the logging channel the designs were "
            "scored with (Mern et al. 2024, arXiv:2410.10610); results are grouped by the "
            "weights they leave. Probabilities and values are taken on scenarios apart from "
            "those the holes were chosen on."
        )
    return found
