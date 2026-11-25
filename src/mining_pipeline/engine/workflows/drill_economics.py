"""The economic layer of a drill calculation (``targets.deposit_types.economics``).

Where a specification links its realisations to the deposit models and the link's economics is
on (the processing standard's default), each realisation is worth, where it holds the target in
a target volume, the mean value of a deposit of its type times the type's chance of holding a
deposit at the target, and every searched design and declared hole is valued in money: the
value of its information drilled first and alone, as the economic contingent plan's first step
values it (``adaptive_plan.first_step_values``), with its standard error and its cost
(``06_designs/Design_Values.csv``). The chance is the value run's at each base rate: the plan
and the values of record are at its base rate of record, and the designs are valued at each
base rate beside them (``value_of_information_usd_<rate>``). The layer chooses nothing: the
programme and the geological contingent plan are the hole search's whatever the values.

With the link's economics off the calculation is geological alone: no value run is read and no
hole is valued. ``Designs_Summary.json`` records under ``economics`` which mode the run used and
why, and with economics on what the values rest on: the go rule's decision now, the economic
inputs awaiting the owner's confirmation and the deposit types counted as worth nothing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.engine.workflows.drill_context import Context

__all__ = [
    "DESIGN_VALUES",
    "ONE_HOLE_BASIS",
    "EconomicLayer",
    "design_values",
    "economic_layer",
    "record_economics",
]

DESIGN_VALUES = "Design_Values.csv"
#: The exception path that turns the layer off, whose reason the run records as its why.
SWITCH = "targets.deposit_types.economics"
#: How each design's value is taken, as the records state it.
ONE_HOLE_BASIS = (
    "Each design's value of information is that of the hole drilled first and alone, given no "
    "result before it, exactly as the economic contingent plan's first step values it "
    "(adaptive_plan.first_step_values): on the plan's choice stream of scenarios, each a "
    "realisation drawn by its weight and the log the hole reads there through the logging "
    "channel, the realisations re-weighted by Bayes' rule with that log, and the go rule's "
    "decision on the target paying, after the log less now, at the value the log leaves "
    "(information_value.decision_gains). Each realisation is worth its type's mean value times "
    "the type's chance of holding a deposit at the target; the value of record is at the value "
    "run's base rate of record, and each base rate's value stands beside it "
    "(value_of_information_usd_<rate>). Its standard error is the Monte Carlo error of that "
    "mean. The cost is the hole's mobilisation plus its length at the cost per metre; a "
    "design's net value is its value less its cost. The values of holes are alternatives, not a "
    "sum: two holes are worth what the contingent plan values them at together."
)


@dataclass
class EconomicLayer:
    """The run's economic layer: its value-of-information reward where it values holes (at the
    value run's base rate of record) and the reward at each base rate (``rewards``), and its
    record (``mode``, ``why`` and what the values rest on)."""

    reward: Any
    record: dict[str, Any]
    rewards: dict[str, Any] = field(default_factory=dict)


def economic_layer(ctx: Context, link, model, targets: dict[str, Any]) -> EconomicLayer | None:
    """The layer of a run with the deposit-type ``link`` (``None`` without one): no reward with
    economics off or where the value run declares no drilling cost, with the reason."""

    if link is None:
        return None
    mode = str(link.block.economics)
    if mode == "off":
        reason = (ctx.spec.get("standard_exceptions") or {}).get(SWITCH)
        why = reason or f"the specification declares {SWITCH} off"
        return EconomicLayer(None, {"mode": "off", "why": why})
    record: dict[str, Any] = {
        "mode": "on",
        "why": "the processing standard's default where a deposit-type link is declared",
    }
    if model.deposit_type is None:
        return EconomicLayer(None, {**record, "values": None, "why_no_values": "no deposit type"})
    from mining_pipeline.products.deposit_value import read_results

    values = read_results(ctx.path(link.block.value_run))
    costs = _drilling_costs(values.economic_inputs)
    if costs is None:
        return EconomicLayer(
            None,
            {
                **record,
                "value_run": values.run_id,
                "values": None,
                "why_no_values": f"{values.run_id} declares no drilling costs "
                "(drilling.cost_per_m and drilling.mobilisation_per_hole), so no hole can be "
                "costed in money",
            },
        )
    from mining_pipeline.core.economics.mine_economics import BASE_RATES

    base_rate = values.base_rate()
    rewards = {
        rate: _value_reward(link, model, targets, values, costs, ctx, rate) for rate in BASE_RATES
    }
    weights = np.asarray(model.weights, dtype=float)
    weights = weights / weights.sum()
    record.update(
        {
            "value_run": values.run_id,
            "base_rate": base_rate,
            "now": rewards[base_rate].record(weights),
            "now_by_base_rate": {rate: reward.record(weights) for rate, reward in rewards.items()},
            "existence_given_type": {
                name: dict(link.valuations[name].existence) for name in model.deposit_types
            },
            "economic_inputs_awaiting_confirmation": sorted(
                values.facts.get("economics", {}).get("unconfirmed", [])
            ),
            "types_counted_worth_nothing": _not_valued(link, model),
        }
    )
    return EconomicLayer(rewards[base_rate], record, rewards)


def _not_valued(link, model) -> dict[str, float]:
    """The weight of the realisations of each type the value run does not value, which count as
    worth nothing, so every value is a lower bound by their share."""

    kinds = np.asarray(model.deposit_type)
    weights = np.asarray(model.weights, dtype=float) / float(np.sum(model.weights))
    return {
        name: float(weights[kinds == k].sum())
        for k, name in enumerate(model.deposit_types)
        if link.valuations[name].valued == "not valued"
    }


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


def _value_reward(link, model, targets, values, costs, ctx: Context, base_rate: str):
    """The value-of-information reward at ``base_rate``: each realisation worth, where it holds
    the target in a target volume, its type's mean value times the type's chance of holding a
    deposit at the linked target. Its share paying and weight not valued are the type's whole,
    since the go rule's floors read the mix of types and not the chance of a deposit
    (``deposit_value.decision_row``)."""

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
        worth.append(float(drawn.mean()) * valuation.held(base_rate))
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


def design_values(
    ctx: Context,
    model,
    designs: dict[str, Any],
    holes: dict[str, list],
    reward,
    settings,
    *,
    seed,
    rewards=None,
) -> pd.DataFrame:
    """Every searched design's and declared hole's (``holes``: candidates by ``option`` and
    ``declared``) value of information drilled first and alone, its standard error, its cost
    and its net value, written to ``06_designs/Design_Values.csv`` with the programme holes
    named; the scenarios are the economic contingent plan's (``settings``, ``seed``). The value
    of record is ``reward``'s; each of ``rewards`` (by base rate, the same scenarios) adds its
    own value and net value (``_<rate>``)."""

    from mining_pipeline.core.drilling.adaptive_plan import first_step_values

    every = [*holes["option"], *holes["declared"]]

    def valued(scored):
        return first_step_values(
            every,
            model.weights,
            scored,
            channel=designs["channel"],
            class_names=[*model.class_names, "outside model"],
            bin_m=designs["search"].bin_m,
            settings=settings,
            seed=seed,
        )

    found = valued(reward)
    by_rate = {
        rate: found if scored is reward else valued(scored)
        for rate, scored in (rewards or {}).items()
    }
    programme = designs["programme"]
    named = dict(
        zip(programme.design_id.astype(str), programme.drill_hole_id.astype(str), strict=True)
    )
    rows = []
    for kind, members in (("option", holes["option"]), ("declared", holes["declared"])):
        for hole in members:
            value = found[hole.design_id]
            programme_hole = kind == "option" and hole.design_id in named
            rows.append(
                {
                    "design_id": hole.design_id,
                    "candidate": "programme" if programme_hole else kind,
                    "drill_hole_id": named.get(hole.design_id, "")
                    if kind == "option"
                    else hole.design_id,
                    "region_id": hole.row.get("region_id", ""),
                    "planned_depth_m": hole.length_m,
                    "value_of_information_usd": value["gain"],
                    "value_of_information_se_usd": value["se"],
                    "hole_cost_usd": value["cost"],
                    "net_value_usd": value["gain"] - value["cost"],
                    "scenarios": settings.scenarios,
                    **{
                        name: number
                        for rate, rated in by_rate.items()
                        for name, number in (
                            (f"value_of_information_usd_{rate}", rated[hole.design_id]["gain"]),
                            (f"value_of_information_se_usd_{rate}", rated[hole.design_id]["se"]),
                            (
                                f"net_value_usd_{rate}",
                                rated[hole.design_id]["gain"] - rated[hole.design_id]["cost"],
                            ),
                        )
                    },
                }
            )
    table = pd.DataFrame(rows)
    table.to_csv(ctx.output / "06_designs" / DESIGN_VALUES, index=False)
    return table


def values_record(table: pd.DataFrame, settings, seed) -> dict[str, Any]:
    """What the run records of its designs' values."""

    rows = table.to_dict("records")
    best = max(rows, key=lambda row: row["net_value_usd"]) if rows else None
    return {
        "file": DESIGN_VALUES,
        "designs": int(len(table)),
        "worth_more_than_their_cost": int((table["net_value_usd"] > 0).sum()),
        "best": None
        if best is None
        else {"design_id": best["design_id"], "net_value_usd": float(best["net_value_usd"])},
        "scenarios": settings.scenarios,
        "stream": [*seed, 1],
        "basis": ONE_HOLE_BASIS,
    }


def record_economics(ctx: Context, record: dict[str, Any]) -> None:
    """Add the layer's record to the designs stage's summary (``Designs_Summary.json``)."""

    from mining_pipeline.engine.workflows.drill_targeting import _json

    path = ctx.output / "06_designs" / "Designs_Summary.json"
    summary = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    _json(path, {**summary, "economics": record})
