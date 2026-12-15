"""How a ``drilling.hole-value`` run values the deposit-body trenches of the drill calculation it
reads (``core.drilling.body_trenches``; the owner's request of 1 December 2026).

A deposit-body trench is valued as a deposit-body hole is, by its body alone and with the same
inputs: the deposit-value run's valuation of the body at each base rate, the licence's compiled
hypotheses whose rows a crossing's results are drawn from, the specification's draws, seed and
log of mineralisation (``information_value.information_value``, so a body's value given a
crossing is the one its hole is valued with). Its value of information is its share crossing the
body (one where its channel samples read the body's own columns, as the drill calculation keeps
only such lines) times that value, and it is set against the trench's own cost, the drill
calculation's ``designs.trenches.costs`` applied to its dug plan, not a hole's. A trench reads
the body's top within its reach, weathered where it crops out, and is credited with the readings
a crossing hole logs: judgement, an upper bound on what its channel samples tell.

It is valued here rather than in the drill calculation because the calculation does not read the
deposit-value run or the economic inputs, which the owner revises (``hole_value`` says why), and
it reuses the holes' valuation rather than a second one, so a body's hole and its trench are
valued on one footing. The calculation's own measure, the information a trench's channel samples
give its competing interpretations, is recorded beside it: the 25 November 2026 rule holds a
trench to that measure, and a body trench is exempt from it because its samples settle something
in its body's deposit models, which this value measures.

A body with a strike may have several trenches along it (the owner's decision of 8 December
2026, ``trench_design``). The valuation reads one crossing of a body and credits it, as an upper
bound, with what a crossing hole logs, so it gives the body's first trench that crossing's value;
a further trench across the same body adds nothing it measures and is classed a continuity
trench, proposed for what its samples add to the body's continuity along strike, the
information the drill calculation measures (``added_information_nats``). Valuing several
crossings of one body together is in ``BACKLOG.md``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.renamed_keys import read_table
from mining_pipeline.core.datasets.values import as_float

__all__ = [
    "TRENCH_CLASSES",
    "TRENCH_CLASS_RULES",
    "bodies_run",
    "body_trenches",
    "trench_status",
    "value_body_trenches",
]

#: The classes a deposit-body trench falls in.
TRENCH_CLASSES = ("exploration trench", "not worth digging", "not costed", "continuity trench")
TRENCH_CLASS_RULES = (
    "the value of what its channel samples would tell about its body exceeds its cost.",
    "the value of what its channel samples would tell about its body does not exceed its cost; "
    "where that value is nothing, whether or not a trench price is declared, since no trench is "
    "dug for nothing.",
    "no trench price is declared (designs.trenches.costs) and what it would tell is worth more "
    "than nothing, so it is not set against a cost: its value of information is the most it is "
    "worth paying to dig and sample it.",
    "a further trench along the strike of a body its first trench already crosses: the valuation "
    "reads one crossing of a body, credited to the body's first trench, so this one adds nothing "
    "it values; it is proposed for what its channel samples add to the body's continuity along "
    "strike, which the drill calculation measures (added_information_nats).",
)
TRENCH_RULE = (
    "A deposit-body trench (ground kind deposit body), proposed by the drill calculation across a "
    "deposit-hypothesis body that glows and comes within a trench's reach, is valued by that body "
    "alone as a deposit-body hole is: its share crossing the body (one, as the calculation keeps "
    "only lines whose channel samples read the body's own columns) times the value of a crossing's "
    "information about the body, at each base rate, against the trench's own cost where the drill "
    "calculation declares trench prices. A trench reads the body's top within its reach and is "
    "credited with the readings a crossing hole logs (judgement: an upper bound). A body trench is "
    "never a resource trench: it tests a deposit model's body, not a decided target volume. Where "
    "the calculation lays several trenches along a body's strike, the body's one crossing is its "
    "first trench's, and each further one is a continuity trench valued at nothing here."
)


def _read(path: Path) -> pd.DataFrame:
    if not path.is_file():
        return pd.DataFrame()
    try:
        return read_table(path, dtype={"trench_id": str, "design_id": str, "ground_id": str})
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def body_trenches(drill: Path) -> pd.DataFrame:
    """Each programme trench of each deposit-body ground of the drill calculation in ``drill``
    (``Trench_Grounds.csv``), with its row (``Trench_Designs.csv``), how far it reads the body
    (``body_m``, ``crossing_share``) and its place among the ground's trenches (``ground_trench``,
    1 for the first). A ground's first trench is read with the ground's best line, so a ground
    whose best line is another ground's programme trench is valued with that trench; a further
    trench along the body's strike is read with its own line."""

    folder = Path(drill) / "06_designs"
    grounds = _read(folder / "Trench_Grounds.csv")
    designs = _read(folder / "Trench_Designs.csv")
    if grounds.empty or designs.empty or "body_target" not in grounds:
        return pd.DataFrame()
    chosen = grounds[
        (grounds["ground_kind"].astype(str) == "deposit body")
        & grounds["programme_trench"].fillna("").astype(str).ne("")
    ]
    programme = designs[designs["programme"].astype(str).str.lower().eq("true")]
    rows = []
    for ground in chosen.to_dict("records"):
        first = str(ground["programme_trench"])
        named = ground.get("programme_trenches")
        named = named.split("; ") if isinstance(named, str) else []
        best = designs[
            (designs["region_id"].astype(str) == str(ground["ground_id"]))
            & (pd.to_numeric(designs["option_rank"], errors="coerce") == 1)
        ]
        ids = [first, *(name for name in named if name and name != first)]
        for number, trench_id in enumerate(ids, start=1):
            trench = programme[programme["trench_id"].astype(str) == trench_id]
            line = best if number == 1 else trench
            if trench.empty or line.empty:
                continue
            row, read = trench.iloc[0].to_dict(), line.iloc[0].to_dict()
            rows.append(
                {
                    "trench_id": trench_id,
                    "design_id": str(row["design_id"]),
                    "region_id": str(ground["ground_id"]),
                    "ground_trench": number,
                    "body_target": str(ground["body_target"]),
                    "body_id": ground.get("body_id"),
                    "body_model_label": ground.get("body_model_label"),
                    "body_support_ratio": as_float(ground.get("body_support_ratio")),
                    "body_band": ground.get("body_band"),
                    "body_flag": ground.get("body_flag")
                    if isinstance(ground.get("body_flag"), str)
                    else None,
                    "body_hole": ground.get("body_hole")
                    if isinstance(ground.get("body_hole"), str)
                    else "",
                    "length_m": as_float(row.get("length_m")),
                    "volume_m3": as_float(row.get("volume_m3")),
                    "samples": as_float(row.get("samples")),
                    "body_m": as_float(read.get("body_m")),
                    "crossing_share": as_float(read.get("body_crossing_share")),
                    "information_gain_nats": as_float(row.get("information_gain_nats")),
                    "added_information_nats": as_float(row.get("added_information_nats")),
                    "trench_cost_usd": as_float(row.get("cost_usd")),
                    "cost_basis": row.get("cost_basis"),
                }
            )
    return pd.DataFrame(rows)


def trench_class(value: float, cost: float, *, further: bool = False) -> str:
    """A body trench's class: a continuity trench where it is a ``further`` trench along its
    body's strike, else an exploration trench where what it would tell is worth more than it
    costs, not worth digging where it is not or is worth nothing, and not costed where it is
    worth something and no price is declared."""

    if further:
        return TRENCH_CLASSES[3]
    if not math.isfinite(cost):
        return TRENCH_CLASSES[2] if value > 0 else TRENCH_CLASSES[1]
    return TRENCH_CLASSES[0] if value > cost else TRENCH_CLASSES[1]


def trench_status(value: float, cost: float, *, further: bool = False) -> str:
    """Why a body trench has its class (``information_value.VALUE_STATUSES``): every body
    trench tests a valued body, since a body the value run does not value is refused."""

    from mining_pipeline.core.economics.information_value import value_status

    return "continuity" if further else value_status(False, value, cost)


def bodies_run(drill: Path, drill_id: str) -> str | None:
    """The deposit-hypotheses run whose bodies the drill calculation in ``drill`` drilled and
    trenched (``hole_tiers.deposit_bodies.hypotheses_run`` of its ``Designs_Summary.json``, from
    its deposit-type link or ``designs.tiers.deposit_bodies``), None where it read none.

    A calculation's designs stage always writes the summary, so a folder without one is refused
    rather than passed unchecked.
    """

    path = Path(drill) / "06_designs" / "Designs_Summary.json"
    if not path.is_file():
        raise ValueError(
            f"{drill_id} holds no 06_designs/Designs_Summary.json: it is not a finished drill "
            "calculation, so the deposit-hypotheses run its bodies came from cannot be checked"
        )
    summary = json.loads(path.read_text(encoding="utf-8"))
    return ((summary.get("hole_tiers") or {}).get("deposit_bodies") or {}).get("hypotheses_run")


def _check_run(drill: Path, drill_id: str, run_id: str) -> None:
    """Refuse a deposit-hypotheses run other than the one the drill calculation's bodies were
    read from: its trenches were aimed by that run's ranking of them."""

    read = bodies_run(drill, drill_id)
    if read and read != run_id:
        raise ValueError(
            f"{drill_id} trenched the bodies of {read}, not {run_id}: value its deposit-body "
            f"trenches against {read} and the deposit-value run that valued it"
        )


def value_body_trenches(
    drill: Path, drill_id: str, *, compiled, spec, values, hypotheses_run: str, rule, log,
    targets_at: Callable[[str], Mapping[tuple[str, str], Any]],
) -> tuple[pd.DataFrame | None, dict[str, Any] | None]:  # fmt: skip
    """The deposit-body trenches of the drill calculation in ``drill`` valued by their bodies
    (``Trench_Values.csv``) with the run's record of how, or ``(None, None)`` where it proposed
    none. ``compiled`` is the licence's compiled hypotheses with barren ground's rows,
    ``spec`` the hole-value specification, ``values`` the deposit-value run, ``hypotheses_run``
    the deposit-hypotheses run it valued, ``rule`` its go rule, ``log`` how a crossing logs
    whether its target is mineralised, and ``targets_at`` gives each valued target's economics
    at a base rate as the holes take them (``hole_value._targets``), called only where there is
    a body trench to value."""

    from mining_pipeline.core.economics.information_value import (
        crossing_results,
        information_value,
    )
    from mining_pipeline.core.economics.mine_economics import BASE_RATES

    found = body_trenches(drill)
    if found.empty:
        return None, None
    _check_run(drill, drill_id, hypotheses_run)
    base_rate = values.base_rate()
    rated: dict[str, list[dict[str, Any]]] = {}
    for rate in BASE_RATES:
        targets = targets_at(rate)
        given: dict[str, dict[str, Any]] = {}
        rated[rate] = []
        for item in found.to_dict("records"):
            key = ("body", item["body_target"])
            if key not in targets:
                raise ValueError(
                    f"{values.run_id} does not value the body {item['body_target']}, which the "
                    f"deposit-body trench {item['trench_id']} tests: value the trenches against "
                    "the deposit-value run of the deposit-hypotheses run the drill calculation "
                    "read its bodies from"
                )
            target, row = targets[key]
            if item["body_target"] not in given:
                results = crossing_results(
                    compiled, target, draws=spec.draws, seed=spec.seed, log=log
                )
                given[item["body_target"]] = information_value(
                    compiled, target, rule, draws=spec.draws, seed=spec.seed, log=log,
                    results=results,
                )  # fmt: skip
            # A further trench across the body is credited with nothing: the valuation reads one
            # crossing of a body, and that crossing is its first trench's.
            further = int(item["ground_trench"]) > 1
            share = item["crossing_share"] if math.isfinite(item["crossing_share"]) else 0.0
            share = 0.0 if further else share
            information = given[item["body_target"]]
            value = share * float(information["value_of_information_given_crossing_usd"])
            cost = float(item["trench_cost_usd"])
            rated[rate].append(
                {
                    "target_decision": row.get("decision"),
                    "target_value_mean_usd": row.get("value_mean_usd"),
                    "value_of_information_usd": value,
                    "value_of_information_se_usd": share
                    * float(information["value_of_information_se_usd"]),
                    "net_value_of_information_usd": value - cost if math.isfinite(cost) else np.nan,
                    "trench_class": trench_class(value, cost, further=further),
                    "value_status": trench_status(value, cost, further=further),
                }
            )
    table = pd.concat(
        [
            found.assign(crossing_basis="channel samples through the body's own columns"),
            pd.DataFrame(rated[base_rate]),
            *(
                pd.DataFrame(rated[rate])
                .drop(columns="value_of_information_se_usd")
                .add_suffix(f"_{rate}")
                for rate in BASE_RATES
            ),
        ],
        axis=1,
    )
    costed = bool(np.isfinite(table["trench_cost_usd"]).any())
    record = {
        "trenches": table["trench_id"].tolist(),
        "rule": TRENCH_RULE,
        "classes": dict(zip(TRENCH_CLASSES, TRENCH_CLASS_RULES, strict=True)),
        "base_rate": base_rate,
        "costs_declared": costed,
        "statement": _statement(table, costed),
    }
    return table, record


def _statement(table: pd.DataFrame, costed: bool) -> str:
    """The run's sentence on its body trenches."""

    parts = [
        f"{row['trench_id']} along the strike of {row['body_id']}, a continuity trench: the "
        "body's one crossing the valuation reads is its first trench's"
        if row["trench_class"] == TRENCH_CLASSES[3]
        else f"{row['trench_id']} across {row['body_id']} ({row['body_model_label']}): "
        f"USD {row['value_of_information_usd']:,.0f} of information about the body, "
        + (
            f"cost USD {row['trench_cost_usd']:,.0f}, {row['trench_class']}"
            if math.isfinite(row["trench_cost_usd"])
            else f"no trench price declared, {row['trench_class']}"
        )
        for row in table.to_dict("records")
    ]
    tail = (
        ""
        if costed
        else " No trench price is declared: a body trench worth nothing is not worth digging at "
        "any price, and one worth something is not set against a cost."
    )
    return "Deposit-body trenches, valued by their bodies: " + "; ".join(parts) + "." + tail
