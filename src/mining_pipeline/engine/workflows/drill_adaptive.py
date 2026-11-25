"""The contingent plans of a drill calculation and its economic layer (``06_designs``).

After the designs stage has searched its designs and chosen its programme, this builds the
candidates of a contingent plan from the searched designs and draws the geological plan, scored
on the hole search's own utility (``Adaptive_Programme.csv``). Where the specification links the
realisations to the deposit models with the link's economics on, it also values every design in
money (``drill_economics``, ``Design_Values.csv``) and draws the economic plan on the value of
information in USD with the same machinery and streams (``Adaptive_Programme_Economic.csv``).
The economics informs and chooses nothing: the geological plan is the same with it or without
it. The science is ``core.drilling.adaptive_plan``'s.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from mining_pipeline.engine.workflows.drill_context import Context
from mining_pipeline.engine.workflows.drill_deposit_link import deposit_type_link
from mining_pipeline.engine.workflows.drill_economics import (
    design_values,
    economic_layer,
    record_economics,
    values_record,
)
from mining_pipeline.engine.workflows.drill_targeting import _json

__all__ = ["ECONOMIC_PLAN", "GEOLOGICAL_PLAN", "adaptive_programme"]

#: The purpose number the plan's generators (its choice and evaluation streams and its grouping)
#: are seeded with beside the run's seed, which no other stream of the run uses, so the plan
#: changes no other draw.
STREAM = 91
#: The stems of the two plans' table and record in ``06_designs``.
GEOLOGICAL_PLAN = "Adaptive_Programme"
ECONOMIC_PLAN = "Adaptive_Programme_Economic"


def adaptive_programme(
    ctx: Context, targets: dict[str, Any], designs: dict[str, Any]
) -> dict[str, Any]:
    """The contingent plans over the designs ``designs`` (``drill_targeting.design_programme``'s
    result) of the realisations in ``targets``, and the economic layer, as the run records them:
    ``adaptive_programme`` (the geological plan), ``adaptive_programme_economic`` and
    ``economics``, each left out where the run has none. Nothing where the run designed no
    programme; no plan where the specification declares ``designs.adaptive`` null, though the
    designs are still valued."""

    from mining_pipeline.core.drilling.adaptive_plan import AdaptiveSettings

    if not len(designs["programme"]):
        return {}
    settings = AdaptiveSettings.declared(ctx.spec["designs"].get("adaptive", {}))
    model = targets["model"]
    layer = economic_layer(ctx, deposit_type_link(ctx), model, targets)
    holes = {
        "option": _candidates(model, designs),
        "declared": _declared(model, designs),
    }
    found: dict[str, Any] = {}
    valued = layer is not None and layer.reward is not None
    if valued:
        # The designs are valued on the economic plan's scenarios, the defaults' where the
        # specification draws no plan, so a design's value is its first step's.
        scenarios = settings or AdaptiveSettings()
        table = design_values(
            ctx,
            model,
            designs,
            holes,
            layer.reward,
            scenarios,
            seed=(ctx.seed, STREAM),
            rewards=layer.rewards,
        )
        layer.record["values"] = values_record(table, scenarios, (ctx.seed, STREAM))
    if settings is not None:
        found["adaptive_programme"] = _plan(
            ctx, model, designs, holes["option"], _planner(model, designs), settings,
            why=_geological_why(layer), stem=GEOLOGICAL_PLAN,
        )  # fmt: skip
        if valued:
            economic = _plan(
                ctx, model, designs, holes["option"], layer.reward, settings,
                why=f"the realisations carry deposit types and deposits from "
                f"{layer.record['value_run']}",
                stem=ECONOMIC_PLAN,
            )  # fmt: skip
            found["adaptive_programme_economic"] = economic
            layer.record["economic_plan"] = {
                "file": f"06_designs/{ECONOMIC_PLAN}.json",
                "first_hole": economic["first_hole"],
                "drill_first_hole": economic["drill_first_hole"],
            }
    if layer is not None:
        record_economics(ctx, _finite(layer.record))
        found["economics"] = _finite(layer.record)
    return found


def _geological_why(layer) -> str:
    """Why the geological plan is scored as it is, beside the economic layer or without one."""

    if layer is None:
        return "the specification declares no deposit-type link (targets.deposit_types)"
    record = layer.record
    if record["mode"] == "off":
        return (
            f"the deposit-type link's economics is off ({record['why']}), so the calculation is "
            "geological alone"
        )
    if layer.reward is None:
        return (
            "the geological plan, on the hole search's own score; no economic plan is drawn: "
            f"{record['why_no_values']}"
        )
    return (
        "the geological plan, on the hole search's own score whatever the economics; the "
        f"economic plan, on the value of information in USD, is {ECONOMIC_PLAN}.json"
    )


def _plan(ctx: Context, model, designs, candidates, reward, settings, *, why: str, stem: str):
    """One contingent plan over ``candidates`` scored by ``reward``, its table and record written
    as ``stem`` and a sentence in the run's notes; returns the run's record of it."""

    from mining_pipeline.core.drilling.adaptive_eced import METHOD as ECED_METHOD
    from mining_pipeline.core.drilling.adaptive_plan import (
        INFORMATION_BASIS,
        METHOD,
        VALUE_BASIS,
        plan_programme,
    )

    programme, search = designs["programme"], designs["search"]
    plan = plan_programme(
        candidates,
        model.weights,
        reward,
        channel=designs["channel"],
        class_names=[*model.class_names, "outside model"],
        bin_m=search.bin_m,
        settings=settings,
        seed=(ctx.seed, STREAM),
        minimum_separation_m=search.minimum_separation_m,
        programme=dict(
            zip(programme.design_id.astype(str), programme.drill_hole_id.astype(str), strict=True)
        ),
    )
    out = ctx.output / "06_designs"
    plan.table.to_csv(out / f"{stem}.csv", index=False)
    value = reward.unit == "USD"
    eced = settings.policy == "eced"
    record = {
        **plan.record,
        "reward": {
            "kind": "value of information" if value else "information and target metres",
            "unit": reward.unit,
            "why": why,
            "basis": VALUE_BASIS if value else INFORMATION_BASIS,
            **plan.record["reward"],
        },
        "method": list(ECED_METHOD if eced else METHOD),
        "table": f"{stem}.csv",
        "basis": "Probabilities and values are over the stated plausible realisations and the "
        "logging channel the designs were scored with; none is a probability of discovery, and "
        "nothing is a resource.",
        # What the drilled holes say of the realisations the plan is drawn over.
        "target_model_test": ctx.target_test,
    }
    if eced:
        record["lookahead"] = {**record["lookahead"], "method": list(METHOD)}
    record = _finite(record)
    _json(out / f"{stem}.json", record)
    ctx.notes.append(_note(record))
    summary = {
        "first_hole": record["first_hole"]["design_id"],
        "drill_first_hole": record["first_hole"]["drill"],
        "reward": record["reward"]["kind"],
        "unit": reward.unit,
        "values": record["values"],
        "file": f"06_designs/{stem}.json",
    }
    if eced:
        summary["policy"] = "eced"
        summary["holes_drilled_mean"] = record["eced"]["holes_drilled_mean"]
    return summary


def _candidate(model, designs: dict[str, Any], row: dict[str, Any], outcome):
    from mining_pipeline.core.drilling.adaptive_plan import Candidate
    from mining_pipeline.core.drilling.planning import design_path, realisation_widths

    search = designs["search"]
    widths = realisation_widths(model, row, designs["regions"][row["region_id"]], search)
    penalty = float(row.get("crossing_penalty", 0.0))
    return Candidate(
        design_id=str(row["design_id"]),
        outcome=outcome,
        width_m=widths,
        hit=widths >= search.minimum_target_m,
        path=design_path(row, search),
        length_m=float(row["planned_depth_m"]),
        crossing_penalty=penalty if np.isfinite(penalty) else 0.0,
        row=row,
    )


def _candidates(model, designs: dict[str, Any]) -> list:
    """Every searched design as the plan reads it."""

    outcomes = designs["outcomes"]
    return [
        _candidate(model, designs, row, outcomes[row["design_id"]])
        for row in designs["designs"].to_dict("records")
    ]


def _declared(model, designs: dict[str, Any]) -> list:
    """Every declared hole the run evaluated, read as a plan reads a searched design; no plan
    searches them, but the economic layer values them on the same scenarios."""

    table, outcomes = designs.get("declared"), designs.get("declared_outcomes", {})
    if table is None or not len(table):
        return []
    evaluated = table[table["status"].astype(str) == "evaluated"]
    return [
        _candidate(model, designs, row, outcomes[str(row["design_id"])])
        for row in evaluated.to_dict("records")
    ]


def _planner(model, designs: dict[str, Any]):
    """The hole search's own utility as a plan's reward (``planning.select_programme``)."""

    from mining_pipeline.core.drilling.adaptive_plan import InformationReward

    search = designs["search"]
    return InformationReward(
        np.asarray(model.groups),
        reference_target_m=search.reference_target_m,
        reference_length_m=search.reference_length_m,
        crossing_weight=1.0 if tuple(search.crossing_weights) else 0.0,
    )


def _finite(value):
    """``value`` with every number that is not finite written as null, as the run's records are
    written without NaN."""

    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_finite(item) for item in value]
    if isinstance(value, float | np.floating):
        return float(value) if np.isfinite(value) else None
    if isinstance(value, np.integer | np.bool_):
        return value.item()
    return value


def _note(record: dict[str, Any]) -> str:
    """The plan in one sentence for the run's notes."""

    values = record["values"]
    unit = record["reward"]["unit"]

    def amount(item: dict[str, Any]) -> str:
        scale, form = (1e6, "USD {:,.2f} M") if unit == "USD" else (1.0, "{:.3f}")
        text = form.format(item["mean"] / scale)
        if item.get("se") is not None:
            text += f" (standard error {form.format(item['se'] / scale)})"
        return text

    first = record["first_hole"]
    table = record["table"]
    if record.get("policy") == "eced":
        eced = record["eced"]
        text = (
            f"Contingent plan by ECED ({record['reward']['kind']}, {table}): first "
            f"hole {first['design_id']}"
            + ("" if first["drill"] else ", whose policy is worth no more than its cost")
            + ", then each next hole chosen after the result of the one before, "
            f"{eced['holes_drilled_mean']:.2f} holes on average (at most "
            f"{record['settings']['eced_holes']}); expected value {amount(values['eced_policy'])}"
            f", the lookahead plan {amount(values['adaptive_plan'])}"
        )
    else:
        text = (
            f"Contingent plan ({record['reward']['kind']}, {table}): first hole "
            f"{first['design_id']}"
            + ("" if first["drill"] else ", whose plan is worth no more than its cost")
            + ", then a next hole or stop for each of "
            f"{record['grouping']['groups_after_first_hole']} groups of its results; expected "
            f"value {amount(values['adaptive_plan'])}"
        )
    for key, words in (
        ("best_fixed_plan", "the best plan fixed in advance"),
        ("fixed_programme", "the programme"),
        ("greedy_plan", "the greedy plan the rollout improves on"),
    ):
        if key in values:
            text += f", {words} {amount(values[key])}"
    return text + "."
