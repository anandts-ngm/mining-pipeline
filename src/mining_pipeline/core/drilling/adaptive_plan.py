"""A contingent drilling plan: each next hole chosen after the grouped result of the last.

A programme chosen before any result is known (``planning.select_programme``) drills its holes
whatever the first one logs. A contingent plan drills a first hole and then, for each result it
could log, the hole that is best given that result, or none. It is a small partially observable
decision problem (Mern et al. 2024, arXiv:2410.10610, section 3): the state is the plausible
model the ground is, which drilling does not change; an action drills one of the searched
designs or stops; what a hole logs is its predicted log in that model read through the logging
channel (``information.LoggingChannel``); and the belief is a weight on each of the
calculation's realisations. A result re-weights them by Bayes' rule, ``w'_r = w_r p(y | r) /
sum_k w_k p(y | k)``, with ``p(y | r)`` the channel's probability of the logged bins given the
realisation's predicted log (:func:`result_weights`), so no geology or geophysics is rebuilt:
only the weights change. The plan is found by looking ahead over the realisations, two holes
deep by default and three where asked, not by a general solver (``adaptive_search``).

- **Scenarios.** Expectations over results are taken over sampled scenarios: a realisation
  drawn by its weight, which is the ground, and the log each hole of the plan would read there.
  The holes of one plan are read with numbers of their own, as the channel reads them
  independently; the candidates for one step of the plan share theirs (common random numbers),
  so they differ by their paths and not by their draws. The weights after a scenario's logs
  are exact over the realisations.
- **Results grouped.** A hole's possible logs are too many to choose a next hole for each. They
  are grouped by what they leave on the realisations, clustered by k-means on the square roots
  of the weights (the Euclidean distance between square roots is the Hellinger distance between
  the weights), as Mern et al. make their solver's observations discrete by k-means. Two
  groupings are tried and the one whose choices make the plan worth more is kept: by the weights
  left on the decision cells (the reward's state of a realisation and whether each hole so far
  meets its target there), which spends the groups on what the decision reads, and by the
  weights left on the holes' joint predicted logs and cells, which also keeps what tells apart
  the ground a next hole would see. Results that leave the same weights fall in one group, so a
  hole that every model predicts alike makes a single group. Only the choice of the next hole
  reads the group; the decision at the end of the plan reads every log in full.
- **Reward.** :class:`ValueReward` is the value of information in USD under the go rule, the
  payoff of the rule's decision after the plan's logs less its payoff now
  (``information_value.decision_gains``), less what the holes cost. :class:`InformationReward`
  is the planner's utility, the information about the interpretation groups (nats) plus target
  metres, less length and crossing penalties. Either way a next hole is drilled only where its
  expected gain given the result exceeds its cost, otherwise the plan stops.
- **Choice and evaluation.** The holes are chosen on one stream of scenarios and the chosen
  plan, the best plan fixed in advance and the run's own programme are valued on a second,
  independent one: choosing the best of many candidates on the scenarios that also value it
  would report the luck of the choice as value.
- **Policy.** With ``policy`` ``eced`` the outputs present the ECED policy instead
  (``adaptive_eced``): no tree, each next hole chosen after the full result of the one before,
  as deep as ``eced_holes``. It is played out on the same evaluation stream, so the record
  compares it with the lookahead plan, the best fixed plan and the programme on the same
  scenarios; its table gives its first hole and, per group of that hole's results, the next
  action most of the group takes.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.adaptive_eced import (
    STOPS,
    VALUE_OUTCOMES,
    Regions,
    run_eced,
    valued,
)
from mining_pipeline.core.drilling.adaptive_eced import STREAM as ECED_STREAM
from mining_pipeline.core.drilling.adaptive_model import (
    AdaptiveSettings,
    Candidate,
    InformationReward,
    Reads,
    Stream,
    ValueReward,
    groupings,
    kept,
    result_weights,
)
from mining_pipeline.core.drilling.adaptive_search import (
    CUT_BLOCKS,
    DEPARTURE_LEVEL,
    Node,
    Search,
    attach,
    best_fixed,
    departure_z,
    describe,
    let_go,
    rollout,
    rollout_tree,
    second_step,
    third_step,
)
from mining_pipeline.core.drilling.information import LoggingChannel

__all__ = [
    "INFORMATION_BASIS",
    "METHOD",
    "VALUE_BASIS",
    "AdaptiveSettings",
    "Candidate",
    "ContingentPlan",
    "InformationReward",
    "ValueReward",
    "first_step_values",
    "one_hole_values",
    "plan_programme",
    "result_weights",
    "searched",
]

#: The method as the records state it.
METHOD = (
    "A contingent plan (Mern et al. 2024, arXiv:2410.10610, section 3), found by looking ahead "
    "over the calculation's realisations rather than by a general solver: a first hole, then for "
    "each group of results it could log the hole that is best given that group, or stop; three "
    "holes deep where the specification asks.",
    "The belief is a weight on each realisation; the geology does not change. A result re-weights "
    "the realisations by Bayes' rule with the logging channel the designs were scored with (each "
    "bin's class misread at the logging error, its analyses mineralised at the chance on target "
    "inside a realisation's target and at the chance off it outside), over the hole's predicted "
    "log in each realisation. No geology or geophysics is rebuilt.",
    "Expectations are taken over scenarios: a realisation drawn by its weight and the log each "
    "hole of a plan would read there, the candidates for one step read with the same random "
    "numbers. The holes are chosen on one stream of scenarios; the plan, the best plan fixed in "
    "advance and the run's programme are valued on a second, independent one, so the luck of "
    "choosing among many candidates is not reported as value.",
    "A hole's results are grouped by the weights they leave, clustered by k-means on their "
    "square roots (Hellinger distance), as Mern et al. make a solver's observations discrete by "
    "k-means; results that leave the same weights fall in one group. Two groupings are tried at "
    "each step and the one whose choices make the plan worth more on the choice stream is kept: "
    "by the weights left on the decision cells (the realisations' state as the reward reads it, "
    "the worth of their deposit type where they hold the target or their interpretation group, "
    "and whether each hole so far meets its target there), or by the weights left on the holes' "
    "joint predicted logs and cells, which also keeps what tells apart the ground a next hole "
    "would see. Only the choice of the next hole reads the group; the decision after the plan "
    "reads every log in full.",
    "Every group takes the default action, the next hole or stopping worth most over all the "
    "scenarios after the hole before it (three deep, over all the branches' scenarios), unless "
    "its own best hole is worth more on the group's own scenarios by more than the one-sided "
    "bound of a test of all the actions at a family-wise 5 % (Bonferroni), on the paired "
    "differences: on a group's few scenarios the best of many holes is mostly the luckiest.",
    "Stop rule: a group stops where stopping is the default and no hole of its own beats it by "
    "that bound, or where stopping beats the hole it would drill by the one-sided 5 % bound of "
    "that one comparison; so a next hole is drilled where its expected gain exceeds its cost over "
    "the scenarios that decide it, and the first hole only where the whole plan's expected value "
    "is positive.",
    "Three holes deep, a third is chosen for each group of the second hole's results within each "
    "group of the first, the first two being those the two-hole search chose; with "
    "rollout_candidates the first two are chosen by rollout over the greedy one-step policy "
    "(Bertsekas): the first among the best two-hole plans' first holes with the greedy one, each "
    "group's second among its best with the greedy one and stopping, each valued with the greedy "
    "third hole after it, departing from the greedy choice only where the better one beats it "
    "on the same scenarios by the bound of a test of the whole pool it was drawn from, so on the "
    "choice stream the plan is worth at least the greedy plan.",
    "The cut (Ballard 1983): in the two-hole step a candidate's scenarios are scored in blocks, "
    "and where its gains so far with the reward's upper bound on each scenario still to score "
    "cannot make it the default nor a group's choice, the rest is not scored. The bound holds "
    "scenario by scenario whatever the hole logs, so the plan is the one scoring every "
    "candidate gives.",
    "Candidates are the searched designs, which passed the rig, terrain, boundary and existing-hole "
    "limits when they were searched; the holes of one plan keep the minimum separation from each "
    "other. The first_holes designs worth most alone (with the programme's first hole) are "
    "searched as first holes against the next_holes worth most alone (with the programme's "
    "holes) as next holes.",
)
#: The value-of-information reward as the records state it.
VALUE_BASIS = (
    "Value of information in USD under the go rule of the deposit-value run the deposit-type link "
    "names. A realisation is worth, where it holds the target in one of the run's target "
    "volumes, the mean value of a deposit of its type over that run's draws of the type by its "
    "mining method (each draw's after-tax net present value at the decision where positive, "
    "else nothing) times its type's chance of holding a deposit at the target at the run's base "
    "rate of record, and its type's share of paying draws counts towards P(economic); elsewhere "
    "it is worth nothing. What a hole logs depends on a realisation's ground and not on which "
    "grade-tonnage draw it holds or whether it holds one, so given any logs the type's mean "
    "times its chance is the expected worth of its deposit, and a re-weighting cannot lean on "
    "one realisation's draw. Under the weights, the "
    "target's value and lower P(economic) decide by the go rule; the plan gains the payoff of "
    "the rule's decision after its logs less the payoff of its decision now, both at the value "
    "the logs leave (information_value.decision_gains), and costs its holes, each the cost per "
    "hole plus its length at the cost per metre (the value run's drilling inputs, as "
    "drilling.hole-value costs a hole). Types the value run does not value count as worth "
    "nothing, so the values are lower bounds by their share."
)
#: The information reward as the records state it.
INFORMATION_BASIS = (
    "The plan is scored by the designs' own utility (planning.select_programme), the hole "
    "search's score, whatever deposit values the realisations carry: the information its logs "
    "give about the interpretation groups (nats) plus each hole's true width of target over the "
    "reference target length, less each hole's length over the reference length and, where "
    "crossing weights are declared, its crossing penalty, each at a weight of one. It is not "
    "money."
)


@dataclass(frozen=True)
class ContingentPlan:
    """A contingent plan: its table (one row per decision) and its record."""

    table: pd.DataFrame
    record: dict[str, Any]


def plan_programme(
    candidates: Sequence[Candidate],
    weights,
    reward,
    *,
    channel: LoggingChannel,
    class_names: Sequence[str],
    bin_m: float,
    settings: AdaptiveSettings,
    seed: Sequence[int],
    minimum_separation_m: float,
    programme: Mapping[str, str] | None = None,
) -> ContingentPlan:
    """The contingent plan over ``candidates`` for realisations of ``weights``.

    ``class_names`` are the class categories a predicted log codes (the classes and outside the
    model), ``bin_m`` the length of its bins; ``seed`` fixes both streams and the grouping;
    ``programme`` maps the run's programme holes, in order, from their design id to their hole
    id, for the comparison with the fixed programme and the hole names of the outputs.
    """

    if not candidates:
        raise ValueError("a contingent plan needs at least one candidate hole")
    programme = dict(programme or {})
    search = searched(
        candidates,
        weights,
        reward,
        channel=channel,
        class_names=class_names,
        bin_m=bin_m,
        settings=settings,
        seed=seed,
        minimum_separation_m=minimum_separation_m,
    )
    by_id = {c.design_id: c for c in candidates}
    order = {c.design_id: i for i, c in enumerate(candidates)}

    alone = {
        key: found["gain"] - found["cost"]
        for key, found in one_hole_values(search, candidates).items()
    }
    ranked = sorted(candidates, key=lambda c: (-alone[c.design_id], order[c.design_id]))
    search.rank = {hole.design_id: i for i, hole in enumerate(ranked)}
    planned = [by_id[d] for d in programme if d in by_id]
    first = _shortlist(ranked, settings.first_holes, planned[:1])
    nexts = _shortlist(ranked, settings.next_holes, planned)
    nexts.sort(key=lambda c: order[c.design_id])
    found = second_step(search, first, nexts)
    trees = {key: node["worth"] - search.cost(node["holes"][0]) for key, node in found.items()}
    greedy, rolled = None, None
    if settings.rollout_candidates:
        rolled = rollout(search, found, nexts, ranked[0].design_id, order)
        root_id = rolled["root"]
        root = rollout_tree(search, found, rolled, root_id, nexts, "chosen")
        greedy = rollout_tree(search, found, rolled, rolled["greedy"], nexts, "base")
        value_at_choice = rolled["results"][root_id]["value"]
        let_go(search, found, {root_id})
    else:
        root_id = max(trees, key=lambda key: (trees[key], -order[key]))
        let_go(search, found, {root_id})
        root = Node(step=1, path=(), hole=by_id[root_id], choice_value=0.0, stop_gain=0.0)
        attach(search, root, found[root_id], nexts)
        value_at_choice = trees[root_id]
        if settings.depth == 3:
            value_at_choice += third_step(search, root, found[root_id], nexts)
    root.choice_value = value_at_choice
    fixed, fixed_value = best_fixed(search, found, nexts, alone, by_id)
    values, table = _evaluate(search, root, fixed, planned[: settings.depth], programme, greedy)
    record = _record(search, found[root_id], root, trees, values, first, nexts)
    record["first_hole"]["one_hole_value_at_choice"] = alone[root_id]
    record["values"]["best_fixed_plan"]["holes"] = [hole.design_id for hole in fixed]
    record["values"]["best_fixed_plan"]["at_choice"] = fixed_value
    if "fixed_programme" in record["values"]:
        record["values"]["fixed_programme"]["holes"] = [
            hole.design_id for hole in planned[: settings.depth]
        ]
    if greedy is not None and rolled is not None:
        record["rollout"] = _rollout_record(rolled, greedy)
    if settings.policy == "eced":
        return _eced_plan(search, planned, values, record, programme)
    return ContingentPlan(table, record)


def searched(
    candidates: Sequence[Candidate],
    weights,
    reward,
    *,
    channel: LoggingChannel,
    class_names: Sequence[str],
    bin_m: float,
    settings: AdaptiveSettings,
    seed: Sequence[int],
    minimum_separation_m: float,
) -> Search:
    """The search's state for ``candidates``: the weights normalised, and the choice and
    evaluation streams of scenarios drawn from ``seed``."""

    w = np.asarray(weights, dtype=float)
    w = w / w.sum()
    bins = max(int(np.asarray(c.outcome).shape[1]) for c in candidates)
    seed = tuple(int(v) for v in seed)
    classes = len(class_names)
    return Search(
        candidates=list(candidates),
        weights=w,
        reward=reward,
        settings=settings,
        seed=seed,
        minimum_separation_m=float(minimum_separation_m),
        choice=Reads(
            Stream.drawn(w, settings.scenarios, bins, settings.depth, [*seed, 1]), channel, classes
        ),
        evaluation=Reads(
            Stream.drawn(w, settings.scenarios, bins, settings.evaluation_steps, [*seed, 2]),
            channel,
            classes,
        ),
        class_names=tuple(class_names),
        bin_m=float(bin_m),
        cells=np.asarray(reward.cells(), dtype=np.int64),
    )


def one_hole_values(search: Search, holes: Sequence[Candidate]) -> dict[str, dict[str, float]]:
    """Each of ``holes`` valued as a contingent plan's first step values it: drilled first and
    alone, on the choice stream's scenarios, given no result before it. ``gain`` is its mean
    gain against drilling nothing, ``se`` that mean's Monte Carlo standard error and ``cost``
    what the hole costs; the plan ranks its candidates by ``gain - cost``."""

    found = {}
    for hole in holes:
        gain = search.gains(search.choice, [hole])
        found[hole.design_id] = {
            "gain": float(gain.mean()),
            "se": _mean_se(gain)[1],
            "cost": search.cost(hole),
        }
        # A first hole's logs are read again only for the few searched to a second hole.
        search.choice.cache.pop((hole.design_id, 0), None)
    return found


def first_step_values(
    candidates: Sequence[Candidate],
    weights,
    reward,
    *,
    channel: LoggingChannel,
    class_names: Sequence[str],
    bin_m: float,
    settings: AdaptiveSettings,
    seed: Sequence[int],
) -> dict[str, dict[str, float]]:
    """Every one of ``candidates`` valued as the contingent plan of the same ``seed`` and
    ``settings`` values it at its first step (:func:`one_hole_values`), whether or not the plan
    searches it.

    The holes need not be the plan's candidates: the choice stream draws its realisations first
    and then the numbers of each step bin by bin, so a hole's first step reads the same scenarios
    and numbers whatever the other holes beside it and however many bins the longest of them has.
    A hole the plan searches is therefore valued here exactly as the plan values it."""

    search = searched(
        candidates,
        weights,
        reward,
        channel=channel,
        class_names=class_names,
        bin_m=bin_m,
        settings=settings,
        seed=seed,
        minimum_separation_m=0.0,
    )
    return one_hole_values(search, candidates)


def _shortlist(ranked: list[Candidate], count: int, kept: list[Candidate]) -> list[Candidate]:
    chosen = ranked[:count]
    return chosen + [hole for hole in kept if hole not in chosen]


def _plan_net(search: Search, root: Node):
    """Each evaluation scenario's net value under the plan ``root``, the gain of each prefix of
    the holes it drills, and its group after the first and the second hole."""

    reads = search.evaluation
    count = len(reads.stream.realisation)
    assert root.hole is not None and root.grouping is not None
    holes = [[root.hole] for _ in range(count)]
    first = root.grouping.classify([reads.get(root.hole, 0)[0]])
    second = np.full(count, -1)
    for c, child in root.children.items():
        rows = np.flatnonzero(first == c)
        if child.hole is None or not len(rows):
            continue
        for s in rows:
            holes[s].append(child.hole)
        if child.grouping is not None:
            factors = [
                reads.get(h, step)[0][:, rows] for step, h in enumerate(child.grouping.holes)
            ]
            second[rows] = child.grouping.classify(factors)
            for s, k in zip(rows, second[rows], strict=True):
                grandchild = child.children.get(int(k))
                if grandchild is not None and grandchild.hole is not None:
                    holes[s].append(grandchild.hole)
    prefix = np.zeros((search.settings.depth + 1, count))
    by_plan: dict[tuple[str, ...], list[int]] = {}
    for s, plan in enumerate(holes):
        by_plan.setdefault(tuple(h.design_id for h in plan), []).append(s)
    by_id = {c.design_id: c for c in search.candidates}
    net = np.zeros(count)
    for key, members in by_plan.items():
        rows = np.asarray(members)
        plan = [by_id[d] for d in key]
        for n in range(1, len(plan) + 1):
            prefix[n, rows] = search.gains(reads, plan[:n], rows)
        prefix[len(plan) + 1 :, rows] = prefix[len(plan), rows]
        net[rows] = prefix[len(plan), rows] - search.cost(*plan)
    return net, prefix, first, second


def _evaluate(search: Search, root: Node, fixed, programme_holes, programme, greedy):
    """The plan, the best fixed plan, the run's programme and, with a rollout, the greedy plan
    valued on the evaluation stream, with each decision's row of the table."""

    net, prefix, first, second = _plan_net(search, root)

    def fixed_value(plan):
        if not plan:
            return None
        return search.gains(search.evaluation, plan) - search.cost(*plan)

    values = {
        "adaptive": net,
        "fixed": fixed_value(fixed),
        "programme": fixed_value(programme_holes),
        "greedy": None if greedy is None else _plan_net(search, greedy)[0],
    }
    every = np.ones(len(net), dtype=bool)
    rows = [_row(search, root, every, every, prefix, net, programme)]
    for c, child in root.children.items():
        reached = first == c
        rows.append(_row(search, child, reached, every, prefix, net, programme))
        for k, grandchild in child.children.items():
            rows.append(
                _row(search, grandchild, reached & (second == k), reached, prefix, net, programme)
            )
    return values, pd.DataFrame(rows)


def _mean_se(values: np.ndarray) -> tuple[float, float]:
    if not len(values):
        return math.nan, math.nan
    se = float(values.std(ddof=1) / math.sqrt(len(values))) if len(values) > 1 else math.nan
    return float(values.mean()), se


def _row(search, node: Node, reached, previous, prefix, net, programme, took=None) -> dict:
    """A decision's row: the result that leads to it, its probability on the evaluation stream
    (overall and given the results before it) and what it means, the hole it drills or stop,
    the value that hole adds given the result (for the first hole, the whole plan's) and the
    plan's value given the result, each with its standard error. ``took`` marks the scenarios
    that drill the row's hole where not every scenario reaching it does (ECED)."""

    hole = node.hole
    step = node.step
    drilled = reached if took is None else took
    marginal = (
        prefix[step, drilled] - prefix[step - 1, drilled] - search.cost(hole)
        if hole is not None
        else np.array([])
    )
    value, value_se = _mean_se(marginal)
    plan_value, plan_se = _mean_se(net[reached])
    row = hole.row if hole is not None else {}
    return {
        "step": step,
        "branch": "/".join(["1", *(f"R{k + 1}" for k in node.path)]),
        "after_result": f"R{node.path[-1] + 1}" if node.path else "",
        "result_probability": float(reached.mean()),
        "result_probability_given_previous": float(reached.sum() / max(previous.sum(), 1)),
        "result_probability_at_choice": node.choice_probability,
        "result_meaning": node.words.get("meaning", ""),
        "results_grouped_by": node.words.get("grouped_by", ""),
        "logged_mineralised": node.words.get("logged_mineralised", ""),
        "logged_classes": node.words.get("logged_classes", ""),
        "target_met_after": node.words.get("target_met_after", math.nan),
        "target_met_before_drilling": node.words.get("target_met_before_drilling", math.nan),
        "value_mean_after_usd": node.words.get("value_mean_after_usd", math.nan),
        "p_economic_after": node.words.get("p_economic_after", math.nan),
        "decision_after": node.words.get("decision_after", ""),
        "hole": hole.design_id if hole is not None else "stop",
        "drill_hole_id": programme.get(hole.design_id, "") if hole is not None else "",
        "region_id": row.get("region_id", ""),
        "easting": row.get("easting", math.nan),
        "northing": row.get("northing", math.nan),
        "azimuth_deg": row.get("azimuth_deg", math.nan),
        "dip_deg": row.get("dip_deg", math.nan),
        "planned_depth_m": row.get("planned_depth_m", math.nan),
        "hole_cost": search.cost(hole) if hole is not None else 0.0,
        "hole_value": value if step > 1 else plan_value,
        "hole_value_se": value_se if step > 1 else plan_se,
        "hole_value_at_choice": node.choice_value,
        "plan_value_given_result": plan_value,
        "plan_value_given_result_se": plan_se,
        "unit": search.reward.unit,
        "scenarios": int(reached.sum()),
    }


def _compare(values) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for key, name in (
        ("adaptive", "adaptive_plan"),
        ("fixed", "best_fixed_plan"),
        ("programme", "fixed_programme"),
        ("greedy", "greedy_plan"),
    ):
        if values[key] is not None:
            mean, se = _mean_se(values[key])
            found[name] = {"mean": mean, "se": se}
    for key, name in (
        ("fixed", "value_of_adapting"),
        ("programme", "adaptive_over_programme"),
        ("greedy", "rollout_over_greedy"),
    ):
        if values[key] is not None:
            mean, se = _mean_se(values["adaptive"] - values[key])
            found[name] = {"mean": mean, "se": se}
    if values.get("eced") is not None:
        mean, se = _mean_se(values["eced"])
        found["eced_policy"] = {"mean": mean, "se": se}
        for key, name in (
            ("adaptive", "eced_over_lookahead"),
            ("fixed", "eced_over_best_fixed"),
            ("programme", "eced_over_programme"),
        ):
            if values[key] is not None:
                mean, se = _mean_se(values["eced"] - values[key])
                found[name] = {"mean": mean, "se": se}
    return found


def _record(search: Search, node, root: Node, trees, values, first, nexts) -> dict[str, Any]:
    settings = search.settings
    on_joint = node["grouping"].on_joint(node["factors"])
    rule = (
        "Every group takes the default action, the next hole or stopping worth most over all the "
        "scenarios (three deep, over all the branches' scenarios), unless its own best hole is "
        f"worth more on the group's own scenarios by more than {departure_z(len(nexts) + 1):.2f} "
        "standard errors of the paired difference, the one-sided bound of a test of the "
        f"{len(nexts)} other actions at a family-wise {DEPARTURE_LEVEL:.0%} (Bonferroni); it "
        f"then stops instead where stopping beats its hole by {departure_z(2):.2f} standard "
        f"errors, the one-sided {DEPARTURE_LEVEL:.0%} bound of that one comparison."
    )
    return {
        "unit": search.reward.unit,
        "reward": search.reward.record(search.weights),
        "settings": {
            "depth": settings.depth,
            "result_classes": settings.result_classes,
            "scenarios": settings.scenarios,
            "first_holes": settings.first_holes,
            "next_holes": settings.next_holes,
            "cut": settings.cut,
            "rollout_candidates": settings.rollout_candidates,
        },
        "seed": list(search.seed),
        "streams": {"choice": [*search.seed, 1], "evaluation": [*search.seed, 2]},
        "budget": {
            "candidates": len(search.candidates),
            "first_holes_searched": len(first),
            "next_hole_candidates": len(nexts),
            "pairs_scored": search.scored[1],
            "pairs_cut": search.cut[1],
            "triples_scored": search.scored[2],
            "triples_cut": search.cut[2],
            "blocks_scored": search.blocks["scored"],
            "blocks_skipped_by_the_cut": search.blocks["skipped"],
            "blocks_per_candidate": CUT_BLOCKS,
            "bound": "pairs at most first_holes x next_holes; triples at most next_holes x the "
            "groups of the first result three deep, and with a rollout at most "
            "(rollout_candidates + 1) x (rollout_candidates + 1) x next_holes x the groups of the "
            "first result, each scored on one group's scenarios",
        },
        "first_hole": {
            "design_id": root.hole.design_id if root.hole is not None else None,
            "drill": bool(root.choice_value > 0),
            "value_at_choice": root.choice_value,
            "two_hole_values_at_choice": dict(sorted(trees.items(), key=lambda kv: -kv[1])[:10]),
        },
        "grouping": {
            "groups_after_first_hole": len(root.children),
            "groups_after_second_hole": [
                len(child.children) for child in root.children.values() if child.children
            ],
            "first_hole_results_grouped_by": node["grouping"].kind,
            "second_hole_results_grouped_by": [
                child.grouping.kind
                for child in root.children.values()
                if child.grouping is not None
            ],
            # The share of what the first hole's results tell that their groups keep, about the
            # decision cells and about the joint logs and cells.
            "information_kept_after_first_hole": {
                "about_cells": kept(on_joint @ node["grouping"].to_cells, node["labels"]),
                "about_logs_and_cells": kept(on_joint, node["labels"]),
            },
            "groups_with_a_next_hole_of_their_own": int(node["departed"]),
            "departure_rule": rule,
        },
        "values": _compare(values),
    }


def _eced_plan(search: Search, planned, values, lookahead: dict[str, Any], programme):
    """The ECED policy's table and record, valued against the lookahead plan, the best plan
    fixed in advance and the programme on the same evaluation scenarios."""

    settings = search.settings
    index, names = search.reward.regions()
    regions = Regions(np.asarray(index, dtype=np.int64), tuple(names))
    run = run_eced(search, regions, planned)
    net, prefix = valued(search, run)
    table, grouping = _eced_table(search, run, net, prefix, programme)
    drilled = np.array([len(plan) for plan in run.plans])
    compared = _compare({**values, "eced": net})
    for name in ("best_fixed_plan", "fixed_programme"):
        if name in compared:
            extra = lookahead["values"].get(name, {})
            compared[name].update({k: v for k, v in extra.items() if k not in ("mean", "se")})
    top = sorted(run.prior_scores.items(), key=lambda item: -item[1])[:10]
    prior_mass = regions.masses(search.weights[None, :])[0]
    record = {
        "policy": "eced",
        "unit": search.reward.unit,
        "reward": search.reward.record(search.weights),
        "settings": {
            **lookahead["settings"],
            "policy": settings.policy,
            "eced_holes": settings.eced_holes,
            "eced_error": settings.eced_error,
            "eced_stop_below_cost": settings.eced_stop_below_cost,
            "eced_candidates": settings.eced_candidates,
            "eced_outcomes": settings.eced_outcomes,
            "eced_score": settings.eced_score,
        },
        "seed": list(search.seed),
        "streams": {**lookahead["streams"], "eced": [*search.seed, ECED_STREAM]},
        "budget": {
            "candidates": len(search.candidates),
            "scored_at_the_prior": len(search.candidates),
            "candidates_after_the_first_hole": len(run.pool),
            "scores_computed": run.scores_computed,
            "outcomes_at_the_prior": settings.scenarios,
            "outcomes_per_score": settings.eced_outcomes,
            "outcomes_per_value_check": VALUE_OUTCOMES,
            "bound": "every candidate scored once at the prior; afterwards at most "
            "eced_candidates (with the programme's holes) a scenario at each of at most "
            "eced_holes - 1 further steps",
        },
        "first_hole": {
            "design_id": run.first.design_id,
            "drill": bool(run.drills and compared["eced_policy"]["mean"] > 0),
            "value_alone_at_choice": run.first_value,
            "cost": search.cost(run.first),
            "log_score_per_cost_at_the_prior": dict(top),
        },
        "grouping": grouping,
        "eced": {
            "score": settings.eced_score,
            "cost_rule": run.cost_rule,
            "decision_regions": dict(zip(regions.names, prior_mass.tolist(), strict=True)),
            "holes_drilled": {
                str(n): float(np.mean(drilled == n)) for n in range(int(drilled.max()) + 1)
            },
            "holes_drilled_mean": float(drilled.mean()),
            "holes_drilled_max": int(drilled.max()),
            "stopped_by": {reason: float(np.mean(run.stopped == reason)) for reason in STOPS},
            "settled": {
                name: float(np.mean(run.settled == k)) for k, name in enumerate(regions.names)
            },
            "settled_means": f"one decision region holding at least {1 - settings.eced_error:g} "
            "of the weight when the policy stops",
        },
        "lookahead": {
            key: lookahead[key] for key in ("first_hole", "grouping", "budget") if key in lookahead
        },
        "values": compared,
    }
    return ContingentPlan(table, record)


def _eced_table(search: Search, run, net, prefix, programme) -> tuple[pd.DataFrame, dict]:
    """The policy's first hole and, for each group of that hole's results on the evaluation
    stream, the next action most of the group's scenarios take, in the contingent plan's table
    shape with the share taking it and how many holes the scenarios drilled. Of the two
    groupings the one whose groups' actions cover more scenarios is kept."""

    from collections import Counter

    count = len(net)
    every = np.ones(count, dtype=bool)
    drilled = np.array([len(plan) for plan in run.plans])

    def extra(took, members) -> dict[str, Any]:
        return {
            "policy": "eced",
            "share_taking_this_action": float(took.sum() / max(members.sum(), 1)),
            "holes_drilled_mean": float(drilled[members].mean()),
        }

    root = Node(step=1, path=(), hole=run.first, choice_value=math.nan, stop_gain=0.0)
    rows = [
        {**_row(search, root, every, every, prefix, net, programme), **extra(drilled > 0, every)}
    ]
    if not run.drills:
        return pd.DataFrame(rows), {"groups_after_first_hole": 0}
    _, factor, observed = run.reads[0][run.first.design_id]
    weights, cells = search.weights, search.cells
    found, on_joint = groupings(
        [run.first], [factor], weights, cells, search.settings.result_classes, search.rng(4)
    )
    nexts = np.array([plan[1].design_id if len(plan) > 1 else "stop" for plan in run.plans])

    def covered(labels) -> int:
        return sum(Counter(nexts[labels == c]).most_common(1)[0][1] for c in np.unique(labels))

    grouping, labels = max(found, key=lambda option: covered(option[1]))
    state = {"labels": labels, "observed": observed, "grouping": grouping, "holes": [run.first]}
    by_id = {hole.design_id: hole for hole in search.candidates}
    for c in range(len(grouping.centres)):
        members = labels == c
        action = Counter(nexts[members]).most_common(1)[0][0]
        took = members & (nexts == action)
        node = Node(
            step=2,
            path=(c,),
            hole=by_id.get(str(action)),
            choice_value=math.nan,
            stop_gain=math.nan,
            words=describe(search, state, on_joint, c),
            choice_probability=math.nan,
        )
        row = _row(search, node, members, every, prefix, net, programme, took=took)
        rows.append({**row, **extra(took, members)})
    return pd.DataFrame(rows), {
        "groups_after_first_hole": len(grouping.centres),
        "first_hole_results_grouped_by": grouping.kind,
        "share_taking_their_group_s_action": covered(labels) / count,
        "basis": "The first hole's results on the evaluation stream are grouped for the table "
        "only; each scenario's policy reads its logs in full, so a group's scenarios may take "
        "different next holes, and the table gives the action most of them take with the share "
        "taking it.",
    }


def _rollout_record(rolled, greedy: Node) -> dict[str, Any]:
    """The rollout's choice against the greedy plan it improves on, on the choice stream."""

    chosen = rolled["results"][rolled["root"]]
    base = rolled["results"][rolled["greedy"]]
    return {
        "base_policy": "greedy one-step: the hole worth most alone, then in each group the next "
        "action the two-hole search chose there, then the same for the third hole",
        "first_holes_tried": list(rolled["roots"]),
        "greedy_first_hole": greedy.hole.design_id if greedy.hole is not None else None,
        "first_hole_departs_from_greedy": rolled["root"] != rolled["greedy"],
        "groups_departing_from_greedy": int(chosen["departed"]),
        "value_at_choice": chosen["value"],
        "greedy_value_at_choice": base["base_value"],
        "rule": "The rollout departs from the greedy choice, of a group's second hole or of the "
        "first hole, only where the better choice beats it on the same scenarios by more than the "
        "one-sided bound of a test of the whole pool it was drawn from (every next hole, or every "
        f"first hole searched) at a family-wise {DEPARTURE_LEVEL:.0%} (Bonferroni).",
    }
