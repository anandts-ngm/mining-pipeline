"""How a contingent plan is searched: each next hole chosen on the scenarios that reach it.

A node of the search is a decision after the holes so far, on the choice stream's scenarios whose
results reach it. Its results are grouped (``adaptive_model.groupings``), every candidate next
hole is scored on its scenarios (:func:`expand`), and each group takes a next hole or stops
(:func:`choose`).

- **The cut.** A candidate's scenarios are scored in blocks. After each block its gains so far,
  with the reward's upper bound for each scenario still to score (``Reward.bound``, which holds
  scenario by scenario whatever the hole logs), bound what it can still reach in every group and
  over all the node's scenarios; where that cannot reach what the candidates scored so far
  already reach (the best of them, or the ``keep``-th best where the rollout ranks them), the
  rest is not scored. This is Ballard's (1983) cut of a chance node's children: the node's value
  is a mean over its scenarios, so a bound on the unscored ones bounds it. A candidate cut so
  cannot be any group's choice nor the default, so the plan is the one scoring every candidate
  gives, and the cut and the uncut search score the same blocks alike. Siblings that share a
  default (three deep) are scored whole, since a candidate cut at one could be that default.
- **Choice.** Stopping is one of the actions. Every group takes the default action, the one
  worth most over all the node's scenarios (three deep, over all the sibling branches'), unless
  another is worth more on the group's own scenarios by a margin a test of all the actions would
  grant (:func:`choose`, :func:`better`).
- **Steps.** :func:`second_step` scores every next hole after every first hole searched;
  :func:`third_step` a third hole after the chosen first two; :func:`rollout` (Bertsekas, rollout
  in approximate dynamic programming) values the best few first and second holes by their plans
  with the greedy one-step third hole after them and departs from the greedy plan, the base
  policy, only where the evidence grants it, so on the choice stream it is never worth less.
"""

from __future__ import annotations

import math
import zlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from mining_pipeline.core.drilling.adaptive_model import (
    AdaptiveSettings,
    Candidate,
    Grouping,
    Reads,
    groupings,
)
from mining_pipeline.core.drilling.planning import paths_apart

__all__ = [
    "CUT_BLOCKS",
    "DEPARTURE_LEVEL",
    "STOP",
    "Node",
    "Search",
    "attach",
    "best_fixed",
    "better",
    "choose",
    "departure_z",
    "let_go",
    "rollout",
    "rollout_tree",
    "second_step",
    "third_step",
]

#: How many blocks a node's scenarios are scored in, so the cut can stop after a quarter, a half
#: or three quarters of them.
CUT_BLOCKS = 4
#: Room left on each scenario's bound, so that rounding in a gain equal to its bound never cuts
#: a candidate that could tie.
SLACK = 1e-9
#: The family-wise chance that a group departs from the default next hole although no
#: candidate is better there (:func:`departure_z`).
DEPARTURE_LEVEL = 0.05


@dataclass
class Search:
    """The search's shared state: candidates, weights, reward, the two streams' reads, the
    separation of holes, each candidate's rank by its own value (the order candidates are
    scored in, so that the cut meets strong ones first) and what was scored and cut."""

    candidates: list[Candidate]
    weights: np.ndarray
    reward: Any
    settings: AdaptiveSettings
    seed: tuple[int, ...]
    minimum_separation_m: float
    choice: Reads
    evaluation: Reads
    class_names: tuple[str, ...]
    bin_m: float
    cells: np.ndarray
    rank: dict[str, int] = field(default_factory=dict)
    apart_cache: dict[tuple[str, str], bool] = field(default_factory=dict)
    scored: dict[int, int] = field(default_factory=lambda: {1: 0, 2: 0})
    cut: dict[int, int] = field(default_factory=lambda: {1: 0, 2: 0})
    blocks: dict[str, int] = field(default_factory=lambda: {"scored": 0, "skipped": 0})

    def apart(self, *holes: Candidate) -> bool:
        for i, a in enumerate(holes):
            for b in holes[i + 1 :]:
                key = (min(a.design_id, b.design_id), max(a.design_id, b.design_id))
                if key not in self.apart_cache:
                    self.apart_cache[key] = a.design_id != b.design_id and paths_apart(
                        a.path, b.path, self.minimum_separation_m
                    )
                if not self.apart_cache[key]:
                    return False
        return True

    def gains(self, reads: Reads, holes: Sequence[Candidate], rows=None) -> np.ndarray:
        truth = reads.stream.realisation
        factors = [reads.get(hole, step)[0] for step, hole in enumerate(holes)]
        if rows is not None:
            truth = truth[rows]
            factors = [factor[:, rows] for factor in factors]
        return self.reward.gains(self.weights, list(holes), factors, truth)

    def rng(self, *key: int):
        return np.random.default_rng([*self.seed, 3, *key])

    def cost(self, *holes: Candidate) -> float:
        return float(sum(self.reward.hole_cost(hole) for hole in holes))


@dataclass
class Node:
    """One decision of the plan: after the results ``path`` (group indices), drill ``hole`` or
    stop (``None``); ``grouping`` groups that hole's result for the next step."""

    step: int
    path: tuple[int, ...]
    hole: Candidate | None
    choice_value: float
    stop_gain: float
    grouping: Grouping | None = None
    children: dict[int, Node] = field(default_factory=dict)
    words: dict[str, Any] = field(default_factory=dict)
    choice_probability: float = 1.0


def class_means(values: np.ndarray, labels: np.ndarray, count: int) -> np.ndarray:
    return np.bincount(labels, weights=values, minlength=count) / np.bincount(
        labels, minlength=count
    )


def _crc(*parts: str) -> tuple[int, ...]:
    return tuple(zlib.crc32(part.encode("utf-8")) for part in parts)


def open_node(
    search: Search, holes, rows, key, count: int, keep: int = 1, cut: bool = True
) -> dict[str, Any]:
    """A decision after ``holes`` on the choice stream's scenarios ``rows``: both groupings of
    its results with each group's probability and gain of stopping, and room for the gain of
    each of ``count`` next holes; ``keep`` is how many of the best candidates in each group the
    cut must leave to be ranked (one, or the rollout's candidates)."""

    every = len(rows) == len(search.choice.stream.realisation)
    factors, observed = [], np.empty((0, 0), dtype=np.int64)
    for step, hole in enumerate(holes):
        factor, observed = search.choice.get(hole, step, keep=step == 0)
        factors.append(factor if every else factor[:, rows])
    found, _ = groupings(
        holes,
        factors,
        search.weights,
        search.cells,
        search.settings.result_classes,
        search.rng(*key),
    )
    truth = search.choice.stream.realisation[rows]
    stop = search.reward.gains(search.weights, list(holes), factors, truth)
    options = []
    for grouping, labels in found:
        groups = len(grouping.centres)
        options.append(
            {
                "grouping": grouping,
                "labels": labels,
                "probability": np.bincount(labels, minlength=groups) / len(labels),
                "stop": class_means(stop, labels, groups),
                "next": np.full((groups, count), np.nan),
                "top": np.full((groups, keep), -np.inf),
            }
        )
    edges = np.linspace(0, len(rows), CUT_BLOCKS + 1).astype(int)
    return {
        "holes": list(holes),
        "rows": rows,
        "factors": factors,
        "observed": observed if every else observed[rows],
        "truth": truth,
        "options": options,
        "each": np.full((count, len(rows)), np.nan),
        "stop_each": stop,
        "cut": cut,
        "feasible": np.zeros(count, dtype=bool),
        "overall": -np.inf,
        "blocks": [slice(a, b) for a, b in zip(edges[:-1], edges[1:], strict=True) if b > a],
    }


def expand(
    search: Search, nodes: list[dict[str, Any]], nexts: list[Candidate], step: int, pooled=False
):
    """Score every candidate next hole at every node (each candidate's factors read once for all
    the nodes), cutting those that cannot be chosen, and then choose at each node. ``pooled``
    nodes are siblings whose default action is the one worth most over all their scenarios,
    unless a node's own is better with evidence; they are scored whole, since a candidate the cut
    stops at one could be the pooled default."""

    costs = np.array([search.cost(hole) for hole in nexts])
    order = sorted(range(len(nexts)), key=lambda j: (search.rank.get(nexts[j].design_id, j), j))
    for j in order:
        hole = nexts[j]
        factor = None
        for node in nodes:
            if not search.apart(*node["holes"], hole):
                continue
            node["feasible"][j] = True
            if factor is None:
                factor = search.choice.get(hole, step, keep=False)[0]
            every = len(node["rows"]) == factor.shape[1]
            search.scored[step] += 1
            sliced = factor if every else factor[:, node["rows"]]
            if not _score(search, node, j, hole, sliced, float(costs[j])):
                search.cut[step] += 1
    prior = _pooled(nodes, costs) if pooled else None
    for node in nodes:
        node.update(best_option(node.pop("options"), costs, node, prior))
        del node["each"]


def _pooled(nodes, costs: np.ndarray) -> int:
    """The action worth most over every scenario of sibling ``nodes``, among stopping and the
    candidates every one of them scored."""

    every = np.logical_and.reduce([np.isfinite(node["each"]).all(axis=1) for node in nodes])
    total = {STOP: sum(float(node["stop_each"].sum()) for node in nodes)}
    for j in np.flatnonzero(every):
        total[int(j)] = sum(float((node["each"][j] - costs[j]).sum()) for node in nodes)
    return max(total, key=total.__getitem__)


def _score(search: Search, node, j: int, hole: Candidate, factor, cost: float) -> bool:
    """Score candidate ``j`` on the node's scenarios block by block; ``False`` where the cut
    stopped it."""

    holes = [*node["holes"], hole]
    factors = [*node["factors"], factor]
    truth = node["truth"]
    gain = np.zeros(len(truth))
    bound = None
    if search.settings.cut and node["cut"]:
        bound = search.reward.bound(search.weights, holes, truth)
        bound = bound + SLACK * (1.0 + np.abs(bound))
    blocks = node["blocks"]
    for b, block in enumerate(blocks):
        gain[block] = search.reward.gains(
            search.weights, holes, [f[:, block] for f in factors], truth[block]
        )
        search.blocks["scored"] += 1
        if bound is not None and b + 1 < len(blocks):
            reached = block.stop
            upper = np.concatenate([gain[:reached], bound[reached:]])
            if _beaten(node, upper, cost):
                search.blocks["skipped"] += len(blocks) - b - 1
                return False
    _take(node, j, gain, cost)
    return True


def _beaten(node, upper: np.ndarray, cost: float) -> bool:
    """Whether gains no higher than ``upper`` cannot make a candidate the node's default nor
    put it among the best kept in any group of either grouping."""

    if float(upper.mean()) - cost >= node["overall"]:
        return False
    for option in node["options"]:
        reach = class_means(upper, option["labels"], len(option["stop"])) - cost
        if (reach >= option["top"][:, -1]).any():
            return False
    return True


def _take(node, j: int, gain: np.ndarray, cost: float) -> None:
    """Candidate ``j``'s gain in each scenario and each grouping's mean of it in each group."""

    node["each"][j] = gain
    node["overall"] = max(node["overall"], float(gain.mean()) - cost)
    for option in node["options"]:
        means = class_means(gain, option["labels"], len(option["stop"]))
        option["next"][:, j] = means
        ranked = np.sort(np.column_stack([option["top"], means - cost]), axis=1)[:, ::-1]
        option["top"] = ranked[:, : option["top"].shape[1]]


def best_option(options, costs: np.ndarray, node, prior=None) -> dict[str, Any]:
    """The grouping whose choices make the plan worth most here, with them; the decision cells
    where both are worth the same. The gain of stopping is a mean over the same scenarios
    whichever the grouping, so the worth compares the choices alone."""

    for option in options:
        option.update(
            choose(option, costs, node["each"], node["stop_each"], node["feasible"], prior)
        )
        option["worth"] = float(option["probability"] @ option["value"])
        del option["top"]
    return max(options, key=lambda option: option["worth"])


#: The action of drilling no further hole, beside the candidates' indices.
STOP = -1


def departure_z(actions: int) -> float:
    """How many standard errors an action must beat the default by to replace it: the one-sided
    bound of a test of all the other actions at once at ``DEPARTURE_LEVEL`` (Bonferroni)."""

    from statistics import NormalDist

    return NormalDist().inv_cdf(1.0 - DEPARTURE_LEVEL / max(actions - 1, 1))


def better(gains: np.ndarray, others: np.ndarray, z: float) -> bool:
    """Whether ``gains`` beat ``others`` on the same scenarios by more than ``z`` standard errors
    of the paired difference; never on a single scenario."""

    difference = np.asarray(gains, dtype=float) - np.asarray(others, dtype=float)
    if len(difference) < 2:
        return False
    spread = difference.std(ddof=1) / math.sqrt(len(difference))
    return bool(difference.mean() > z * spread)


def choose(option, costs: np.ndarray, each, stop_each, feasible, prior=None) -> dict[str, Any]:
    """Each group's action, a next hole or stopping (``STOP``), with its mean value, the action
    taken by default, how many groups depart from it, and each scenario's value under the
    choice.

    The default is the action worth most over all the node's scenarios, stopping on a tie, or
    ``prior`` (an action chosen over more scenarios) unless that action beats it on the node's
    scenarios with evidence (:func:`better`). A group takes another hole than the default only
    where its best hole beats the default on the group's scenarios by the one-sided bound of a
    test of all the actions at a family-wise ``DEPARTURE_LEVEL``: a group's scenarios are few,
    and the best of many holes on few scenarios is mostly the luckiest. Chosen on their means
    alone, a group's own holes made plans worth less on independent scenarios than plans fixed
    in advance where adapting had little to gain. A group then stops instead of drilling its
    hole where stopping beats it by the bound of that one comparison, at ``DEPARTURE_LEVEL``."""

    labels = option["labels"]
    groups = len(option["stop"])
    scored = np.flatnonzero(np.isfinite(each).all(axis=1))
    actions = [STOP, *(int(j) for j in scored)]

    def net(action: int) -> np.ndarray:
        return stop_each if action == STOP else each[action] - costs[action]

    def mean(action: int) -> np.ndarray:
        return option["stop"] if action == STOP else option["next"][:, action] - costs[action]

    z = departure_z(int(np.sum(feasible)) + 1)
    single = departure_z(2)
    overall = {action: float(net(action).mean()) for action in actions}
    default = max(actions, key=overall.__getitem__)
    if prior is not None and prior in overall and prior != default:
        default = default if better(net(default), net(prior), z) else prior
    holes = actions[1:]
    chosen = np.full(groups, default)
    departed = 0
    for group in range(groups):
        rows = labels == group
        if holes:
            own = max(holes, key=lambda action: mean(action)[group])
            if own != default and better(net(own)[rows], net(default)[rows], z):
                chosen[group] = own
                departed += 1
        held = int(chosen[group])
        if held != STOP and better(net(STOP)[rows], net(held)[rows], single):
            chosen[group] = STOP
            departed += 1
    each_value = np.empty(len(labels))
    for group in range(groups):
        rows = labels == group
        each_value[rows] = net(int(chosen[group]))[rows]
    drill = chosen != STOP
    return {
        "best": np.where(drill, chosen, 0),
        "drill": drill,
        "value": np.array([mean(int(chosen[group]))[group] for group in range(groups)]),
        "departed": departed,
        "default": default,
        "net_each": each_value,
    }


def second_step(search: Search, first: list[Candidate], nexts: list[Candidate]):
    """For each first hole, its node: both groupings of its results and the choice of next hole
    in each group of the better one, on the choice stream."""

    rows = np.arange(len(search.choice.stream.realisation))
    keep = max(1, search.settings.rollout_candidates)
    nodes = [
        open_node(search, [hole], rows, _crc(hole.design_id), len(nexts), keep) for hole in first
    ]
    expand(search, nodes, nexts, 1)
    return {node["holes"][0].design_id: node for node in nodes}


def let_go(search: Search, found, keep) -> None:
    """Free the logs of every first hole but those in ``keep``: the first holes' factors are the
    search's largest store (first_holes x distinct logs x scenarios), and only the chosen ones
    are read again."""

    for key, node in found.items():
        if key not in keep:
            node.pop("factors", None)
    for key in [key for key in search.choice.cache if key[0] not in keep]:
        del search.choice.cache[key]


def attach(search: Search, parent: Node, state, nexts, choices=None) -> None:
    """Give ``parent`` its grouping and a child for each group of its results (``state``, a
    scored node), each drilling the group's choice (or ``choices``, a design index or ``None``
    by group) and saying what the group's results mean."""

    parent.grouping = state["grouping"]
    on_joint = state["grouping"].on_joint(state["factors"])
    costs = np.array([search.cost(hole) for hole in nexts])
    for c in range(len(state["stop"])):
        j = int(state["best"][c]) if state["drill"][c] else None
        if choices is not None:
            j = choices[c]
        parent.children[c] = Node(
            step=parent.step + 1,
            path=(*parent.path, c),
            hole=nexts[j] if j is not None else None,
            choice_value=float(state["next"][c, j] - costs[j] - state["stop"][c])
            if j is not None
            else math.nan,
            stop_gain=float(state["stop"][c]),
            choice_probability=float(state["probability"][c]),
            words=describe(search, state, on_joint, c),
        )


def third_step(search: Search, root: Node, state, nexts: list[Candidate]) -> float:
    """Group the second hole's results within each group of the first and choose a third hole
    for each, the first two kept as the two-hole search chose them; returns what the third holes
    add to the plan's value on the choice stream."""

    assert root.hole is not None
    first = root.hole
    branches = [(k, child, child.hole) for k, child in root.children.items() if child.hole]
    nodes = {
        k: open_node(
            search,
            [first, second],
            np.flatnonzero(state["labels"] == k),
            _crc(second.design_id) + (k,),
            len(nexts),
            cut=False,
        )
        for k, _, second in branches
    }
    if nodes:
        expand(search, list(nodes.values()), nexts, 2, pooled=True)
    added = 0.0
    for k, child, _ in branches:
        node = nodes[k]
        attach(search, child, node, nexts)
        staying = float(node["probability"] @ node["stop"])
        added += float(state["probability"][k]) * (node["worth"] - staying)
    return added


def rollout(search: Search, found, nexts: list[Candidate], greedy: str, order) -> dict[str, Any]:
    """The first two holes chosen by rollout over the greedy one-step policy (Bertsekas).

    The base policy is greedy: the hole worth most alone first (``greedy``), then in each group
    the next action the two-hole search chose there, then in each group of its results the third
    chosen the same way. The rollout values each of the ``rollout_candidates`` best second holes
    of a group (with the greedy one and stopping) by its plan with the greedy third hole after
    it, and each of the ``rollout_candidates`` first holes whose two-hole plans are worth most
    (with the greedy one) by its plan so chosen. It departs from the greedy choice only where the
    better one beats it on the same scenarios with evidence (:func:`better`), so on the choice
    stream it is worth at least the greedy plan. The bar is that of a test of the whole pool the
    choices were drawn from, every next hole for a second hole and every first hole searched for
    the first, since the few valued were already the best of that pool: with the bar of the few
    alone, the rollout's departures left its plans worth less on independent scenarios than the
    greedy plan."""

    count = search.settings.rollout_candidates
    pool = departure_z(len(nexts) + 1)
    costs = np.array([search.cost(hole) for hole in nexts])
    scenarios = len(search.choice.stream.realisation)
    two = {key: node["worth"] - search.cost(node["holes"][0]) for key, node in found.items()}
    roots = sorted(two, key=lambda key: (-two[key], order[key]))[:count]
    roots += [greedy] if greedy not in roots else []
    let_go(search, found, set(roots))
    results: dict[str, dict[str, Any]] = {}
    for key in roots:
        node = found[key]
        first = node["holes"][0]
        plans, branches = {}, {}
        for c in range(len(node["stop"])):
            net = node["next"][c] - costs
            top = sorted(np.flatnonzero(np.isfinite(net)), key=lambda j: (-net[j], j))[:count]
            base = int(node["best"][c]) if node["drill"][c] else None
            options = list(dict.fromkeys([*([base] if base is not None else []), *top]))
            plans[c] = (base, options)
            rows = np.flatnonzero(node["labels"] == c)
            for j in options:
                tag = _crc(first.design_id, nexts[j].design_id) + (c,)
                branches[c, j] = open_node(
                    search, [first, nexts[j]], rows, tag, len(nexts), cut=False
                )
        if branches:
            expand(search, list(branches.values()), nexts, 2, pooled=True)
        each = np.zeros(scenarios)
        base_each = np.zeros(scenarios)
        chosen, departed = {}, 0
        for c, (base, options) in plans.items():
            rows = np.flatnonzero(node["labels"] == c)
            values = {None: node["stop_each"][rows]}
            values.update({j: branches[c, j]["net_each"] - costs[j] for j in options})
            own = max([base, None, *options], key=lambda action: float(values[action].mean()))
            depart = own != base and better(values[own], values[base], pool)
            chosen[c] = own if depart else base
            departed += int(depart)
            each[rows] = values[chosen[c]]
            base_each[rows] = values[base]
        kept = {c: {chosen[c], plans[c][0]} for c in plans}
        cost = search.cost(first)
        results[key] = {
            "value": float(each.mean()) - cost,
            "base_value": float(base_each.mean()) - cost,
            "each": each - cost,
            "chosen": chosen,
            "base": {c: plans[c][0] for c in plans},
            "departed": departed,
            "branches": {pair: n for pair, n in branches.items() if pair[1] in kept[pair[0]]},
        }
    best = max(results, key=lambda key: (results[key]["value"], key == greedy, -order[key]))
    z = departure_z(len(found))
    moved = best != greedy and better(results[best]["each"], results[greedy]["each"], z)
    root = best if moved else greedy
    return {"root": root, "greedy": greedy, "results": results, "roots": roots}


def rollout_tree(search: Search, found, rolled, key: str, nexts, which: str) -> Node:
    """The plan the rollout chose (``which`` "chosen") or the greedy base plan ("base") from the
    first hole ``key``, with the greedy third hole in each group of each second hole's results."""

    node = found[key]
    result = rolled["results"][key]
    value = result["value"] if which == "chosen" else result["base_value"]
    root = Node(step=1, path=(), hole=node["holes"][0], choice_value=value, stop_gain=0.0)
    attach(search, root, node, nexts, choices=result[which])
    for c, child in root.children.items():
        j = result[which][c]
        if j is not None:
            branch = result["branches"][c, j]
            attach(search, child, branch, nexts)
            # Valued as the rollout chose it: with the greedy third hole after it.
            child.choice_value = branch["worth"] - search.cost(nexts[j]) - child.stop_gain
    return root


def best_fixed(search: Search, found, nexts, alone, by_id) -> tuple[list[Candidate], float]:
    """The best plan fixed in advance, of one to ``depth`` holes, with its value on the choice
    stream: the best hole alone, the best pair of a first hole searched and a next one, and, three
    deep, that pair with the third hole adding most to it."""

    best_one = max(alone, key=lambda key: alone[key])
    options = [([by_id[best_one]], alone[best_one])]
    pairs = []
    for node in found.values():
        means = node["probability"] @ np.where(np.isfinite(node["next"]), node["next"], -np.inf)
        first = node["holes"][0]
        for j, hole in enumerate(nexts):
            if np.isfinite(means[j]):
                pairs.append(([first, hole], float(means[j]) - search.cost(first, hole)))
    if pairs:
        best_pair = max(pairs, key=lambda option: option[1])
        options.append(best_pair)
        if search.settings.depth == 3:
            third = []
            for hole in nexts:
                if search.apart(*best_pair[0], hole):
                    gain = float(search.gains(search.choice, [*best_pair[0], hole]).mean())
                    third.append(([*best_pair[0], hole], gain - search.cost(*best_pair[0], hole)))
            if third:
                options.append(max(third, key=lambda option: option[1]))
    return max(options, key=lambda option: option[1])


def _intervals(flags: np.ndarray, bin_m: float) -> str:
    runs, start = [], None
    for b, flag in enumerate([*flags.tolist(), False]):
        if flag and start is None:
            start = b
        elif not flag and start is not None:
            runs.append(f"{start * bin_m:g}-{b * bin_m:g} m")
            start = None
    return ", ".join(runs)


def _class_runs(observed: np.ndarray, names: Sequence[str], bin_m: float) -> str:
    majority = [int(np.bincount(column).argmax()) for column in (observed // 2).T]
    runs, start = [], 0
    for b in range(1, len(majority) + 1):
        if b == len(majority) or majority[b] != majority[start]:
            runs.append(f"{names[majority[start]]} {start * bin_m:g}-{b * bin_m:g} m")
            start = b
    return ", ".join(runs)


def describe(search: Search, state, on_joint: np.ndarray, group: int) -> dict[str, Any]:
    """What the results of a group mean: where most of them log mineralised core and which
    class, where the hole just logged meets its target in the models they leave, and the
    reward's reading of those models."""

    members = state["labels"] == group
    observed = state["observed"][members]
    weights = state["grouping"].realisation_weights(search.weights, on_joint[members].mean(axis=0))
    hole = state["holes"][-1]
    met_now = float(search.weights @ hole.hit)
    met = float(weights @ hole.hit)
    mineralised = _intervals((observed % 2).mean(axis=0) >= 0.5, search.bin_m)
    classes = _class_runs(observed, search.class_names, search.bin_m)
    words = search.reward.words(search.weights, weights)
    sentence = (
        f"{hole.design_id} logs {classes}, "
        + (
            f"mineralised at {mineralised}"
            if mineralised
            else "no mineralised interval in most of these results"
        )
        + f"; it met its target in {100 * met:.0f} % of the models left "
        f"({100 * met_now:.0f} % before drilling)"
    )
    if words.get("words"):
        sentence += f"; {words['words']}"
    return {
        **{key: value for key, value in words.items() if key != "words"},
        "meaning": sentence,
        "logged_mineralised": mineralised,
        "logged_classes": classes,
        "target_met_after": met,
        "target_met_before_drilling": met_now,
        "grouped_by": state["grouping"].kind,
    }
