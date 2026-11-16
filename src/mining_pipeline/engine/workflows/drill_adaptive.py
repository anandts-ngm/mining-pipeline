"""The contingent plan of a drill calculation (``06_designs/Adaptive_Programme.csv``).

After the designs stage has searched its designs and chosen its programme, this builds the
candidates of a contingent plan from the searched designs and its reward from the deposit-type
link where the specification declares one, and writes the plan's table and record. The science
is ``core.drilling.adaptive_plan``'s.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.engine.workflows.drill_context import Context
from mining_pipeline.engine.workflows.drill_deposit_link import deposit_type_link
from mining_pipeline.engine.workflows.drill_targeting import _json

__all__ = ["adaptive_programme"]

#: The purpose number the plan's generators (its choice and evaluation streams and its grouping)
#: are seeded with beside the run's seed, which no other stream of the run uses, so the plan
#: changes no other draw.
STREAM = 91


def adaptive_programme(ctx: Context, targets: dict[str, Any], designs: dict[str, Any]):
    """The contingent plan over the designs ``designs`` (``drill_targeting.design_programme``'s
    result) of the realisations in ``targets``; ``None`` where the specification declares
    ``designs.adaptive`` null or the run designed no programme. Returns the run's record of it."""

    from mining_pipeline.core.drilling.adaptive_eced import METHOD as ECED_METHOD
    from mining_pipeline.core.drilling.adaptive_plan import (
        INFORMATION_BASIS,
        METHOD,
        VALUE_BASIS,
        AdaptiveSettings,
        plan_programme,
    )

    programme = designs["programme"]
    if not len(programme):
        return None
    settings = AdaptiveSettings.declared(ctx.spec["designs"].get("adaptive", {}))
    if settings is None:
        return None
    model = targets["model"]
    search = designs["search"]
    reward, reason = _reward(ctx, model, targets, search)
    plan = plan_programme(
        _candidates(model, designs),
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
    plan.table.to_csv(out / "Adaptive_Programme.csv", index=False)
    value = reward.unit == "USD"
    eced = settings.policy == "eced"
    record = {
        **plan.record,
        "reward": {
            "kind": "value of information" if value else "information and target metres",
            "unit": reward.unit,
            "why": reason,
            "basis": VALUE_BASIS if value else INFORMATION_BASIS,
            **plan.record["reward"],
        },
        "method": list(ECED_METHOD if eced else METHOD),
        "table": "Adaptive_Programme.csv",
        "basis": "Probabilities and values are over the stated plausible realisations and the "
        "logging channel the designs were scored with; none is a probability of discovery, and "
        "nothing is a resource.",
    }
    if eced:
        record["lookahead"] = {**record["lookahead"], "method": list(METHOD)}
    record = _finite(record)
    _json(out / "Adaptive_Programme.json", record)
    ctx.notes.append(_note(record))
    summary = {
        "first_hole": record["first_hole"]["design_id"],
        "drill_first_hole": record["first_hole"]["drill"],
        "reward": record["reward"]["kind"],
        "unit": reward.unit,
        "values": record["values"],
        "file": "06_designs/Adaptive_Programme.json",
    }
    if eced:
        summary["policy"] = "eced"
        summary["holes_drilled_mean"] = record["eced"]["holes_drilled_mean"]
    return summary


def _candidates(model, designs: dict[str, Any]) -> list:
    """Every searched design as the plan reads it."""

    from mining_pipeline.core.drilling.adaptive_plan import Candidate
    from mining_pipeline.core.drilling.planning import design_path, realisation_widths

    search, regions, outcomes = designs["search"], designs["regions"], designs["outcomes"]
    found = []
    for row in designs["designs"].to_dict("records"):
        widths = realisation_widths(model, row, regions[row["region_id"]], search)
        penalty = float(row.get("crossing_penalty", 0.0))
        found.append(
            Candidate(
                design_id=str(row["design_id"]),
                outcome=outcomes[row["design_id"]],
                width_m=widths,
                hit=widths >= search.minimum_target_m,
                path=design_path(row, search),
                length_m=float(row["planned_depth_m"]),
                crossing_penalty=penalty if np.isfinite(penalty) else 0.0,
                row=row,
            )
        )
    return found


def _reward(ctx: Context, model, targets: dict[str, Any], search):
    """The plan's reward and why it is that one: the value of information where the realisations
    carry deposits and the value run declares what a hole costs, else the planner's utility."""

    from mining_pipeline.core.drilling.adaptive_plan import InformationReward

    planner = InformationReward(
        np.asarray(model.groups),
        reference_target_m=search.reference_target_m,
        reference_length_m=search.reference_length_m,
        crossing_weight=1.0 if tuple(search.crossing_weights) else 0.0,
    )
    link = deposit_type_link(ctx)
    if link is None or model.deposit_type is None:
        return planner, "the specification declares no deposit-type link (targets.deposit_types)"
    from mining_pipeline.products.deposit_value import read_results

    values = read_results(ctx.path(link.block.value_run))
    costs = _drilling_costs(values.economic_inputs)
    if costs is None:
        return planner, (
            f"{values.run_id} declares no drilling costs (drilling.cost_per_m and "
            "drilling.mobilisation_per_hole), so no hole can be costed in money"
        )
    return _value_reward(link, model, targets, values, costs, ctx), (
        f"the realisations carry deposit types and deposits from {values.run_id}"
    )


def _drilling_costs(inputs: pd.DataFrame) -> tuple[float, float] | None:
    """The cost per metre and per hole among the value run's economic inputs, or ``None``
    where it declares them not, as ``drilling.hole-value`` refuses to cost a hole by default."""

    from mining_pipeline.core.datasets.values import as_float

    if inputs.empty or "input" not in inputs:
        return None
    table = dict(zip(inputs["input"].astype(str), inputs["value"], strict=True))
    found = [
        as_float(table.get(name))
        for name in ("drilling.cost_per_m", "drilling.mobilisation_per_hole")
    ]
    if not all(np.isfinite(value) for value in found):
        return None
    return found[0], found[1]


def _value_reward(link, model, targets, values, costs, ctx: Context):
    from mining_pipeline.core.drilling.adaptive_plan import ValueReward
    from mining_pipeline.core.economics.deposit_value import Decision
    from mining_pipeline.core.interpretation.deposit_type_link import held_in_regions

    held = np.zeros(model.count, dtype=bool)
    minimum = int(ctx.spec["targets"]["minimum_cells"])
    for flags in held_in_regions(model.target, targets["regions"], minimum).values():
        held |= flags
    worth, paying, open_ = [], [], []
    for name in model.deposit_types:
        valuation = link.valuations[name]
        drawn = (
            np.zeros(1)
            if valuation.draws is None
            else valuation.draws["value_usd"].to_numpy(dtype=float)
        )
        worth.append(float(drawn.mean()))
        paying.append(float((drawn > 0).mean()))
        open_.append(float(valuation.valued == "not valued"))
    kinds = np.asarray(model.deposit_type)
    return ValueReward(
        value_usd=held * np.asarray(worth)[kinds],
        paying=held * np.asarray(paying)[kinds],
        not_valued=held * np.asarray(open_)[kinds],
        rule=Decision(**values.decision_rule()),
        cost_per_m=costs[0],
        cost_per_hole=costs[1],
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
    if record.get("policy") == "eced":
        eced = record["eced"]
        text = (
            f"Contingent plan by ECED ({record['reward']['kind']}, Adaptive_Programme.csv): first "
            f"hole {first['design_id']}"
            + ("" if first["drill"] else ", whose policy is worth no more than its cost")
            + ", then each next hole chosen after the result of the one before, "
            f"{eced['holes_drilled_mean']:.2f} holes on average (at most "
            f"{record['settings']['eced_holes']}); expected value {amount(values['eced_policy'])}"
            f", the lookahead plan {amount(values['adaptive_plan'])}"
        )
    else:
        text = (
            f"Contingent plan ({record['reward']['kind']}, Adaptive_Programme.csv): first hole "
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
