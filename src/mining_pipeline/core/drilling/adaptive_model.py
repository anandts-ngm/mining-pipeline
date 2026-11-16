"""What a contingent drilling plan reads: candidates, the belief, its rewards and their bounds.

The plan (``adaptive_plan``) and its search (``adaptive_search``) work on these. The state is the
plausible model the ground is, one of the drill calculation's realisations; the belief is a
weight on each. What a hole logs is its predicted log in the realisation read through the logging
channel (``information.LoggingChannel``), and a log re-weights the realisations by Bayes' rule,
``w'_r = w_r p(y | r) / sum_k w_k p(y | k)`` (:func:`result_weights`), so nothing is rebuilt.

Expectations are taken over scenarios (:class:`Stream`): a realisation drawn by its weight and
the log each hole of a plan reads there, each step of a plan with numbers of its own and every
candidate for one step with the same ones. A hole's likelihoods of the scenarios' logs are its
factors (:class:`Reads`), and a set of holes' joint likelihood is the product of theirs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any, ClassVar, Protocol

import numpy as np

from mining_pipeline.core.drilling.information import LoggingChannel, log_likelihoods, read_logs
from mining_pipeline.core.economics.deposit_value import Decision
from mining_pipeline.core.economics.information_value import decision_gains

__all__ = [
    "GROUPINGS",
    "AdaptiveSettings",
    "Candidate",
    "Grouping",
    "InformationReward",
    "Reads",
    "Reward",
    "Stream",
    "ValueReward",
    "groupings",
    "joint",
    "kept",
    "nearest",
    "products",
    "result_weights",
]

#: A hole's likelihood of a log under each of its predicted logs is held relative to the best of
#: them and floored at exp(-80) of it, so single precision never rounds a realisation's weight to
#: nothing; a realisation that unlikely weighs at most 1e-35 of the best and changes no decision.
FLOOR = -80.0
#: Squared distance between square roots of weights below which two results count as the same.
SAME = 1e-12


@dataclass(frozen=True)
class AdaptiveSettings:
    """The size of a contingent plan's search (``designs.adaptive``).

    ``depth`` is how many holes the plan looks ahead (2, or 3, the third chosen for each group of
    the second hole's results); ``result_classes`` how many groups of results a hole's log is read
    as, at most; ``scenarios`` how many scenarios each of the two streams draws; ``first_holes``
    how many candidates for the first hole are searched to the second, those whose own value is
    largest; ``next_holes`` how many candidates are tried as a second or third hole, likewise.
    ``cut`` stops scoring a candidate of the two-hole step as soon as the gains it can still
    reach cannot make it any group's choice (``adaptive_search``), which changes no choice.
    ``rollout_candidates``, three deep, values the first hole among that many of the best
    two-hole plans' (with the greedy plan's) and each group's second hole among that many of its
    best (with the greedy one and stopping) by their plans with the greedy third hole after
    them, departing from the greedy plan only on evidence; zero keeps the two-hole search's
    first two holes.
    """

    # Judgement: more groups tell results apart more finely but choose each group's next hole on
    # fewer scenarios. On a synthetic set of the calculation's size (2,100 realisations, 120
    # candidates) twelve made a plan worth more on the evaluation stream than sixteen (USD 93.6 M
    # against 91.8 M), leaving about 85 of 1,024 scenarios in a group. The share of the first
    # hole's information the groups keep is recorded with every plan.
    result_classes: int = 12
    depth: int = 2
    # Judgement on precision: a group's next hole is chosen on its own scenarios, and with 1,024 a
    # group of the twelve averages 85 of them.
    scenarios: int = 1024
    # Judgement on cost, measured on synthetic sets of 2,100 realisations with 24-bin logs, two
    # BLAS threads beside a running inversion (16 November 2026): 24 first holes against 200
    # candidates whose realisations' logs all differ (the bound) scored 4,876 pairs in 132 s
    # with the value reward; 120 candidates sharing logs, as realisations of one geological model
    # off the target do, 2,910 pairs in 35 s (110 s with the information reward). The plan held
    # 160-360 MB besides the realisations.
    first_holes: int = 24
    next_holes: int = 200
    # Exact, so on by default; on those sets it cut no candidate (Adaptive_Programme.json
    # records what it cut), its bounds holding scenario by scenario being loose.
    cut: bool = True
    # Judgement: off by default, as on those sets a rollout of 2 or 3 first chose plans that its
    # independent scenarios valued below the greedy plan, and with the bar set by the whole pool
    # it kept the greedy plan; its triples cost 30-70 s at 120 candidates and 4 minutes at 200.
    rollout_candidates: int = 0

    def __post_init__(self) -> None:
        if self.depth not in (2, 3):
            raise ValueError("a contingent plan looks two or three holes ahead")
        if self.result_classes < 1 or self.first_holes < 1 or self.next_holes < 1:
            raise ValueError("result classes, first holes and next holes must be at least one")
        if self.scenarios < 64:
            raise ValueError("a contingent plan needs at least 64 scenarios a stream")
        if self.rollout_candidates < 0:
            raise ValueError("rollout candidates must not be negative")
        if self.rollout_candidates and self.depth != 3:
            raise ValueError("a rollout plays out a third hole: declare depth 3 with it")

    @classmethod
    def declared(cls, block: Mapping[str, Any] | None) -> AdaptiveSettings | None:
        """The settings a specification's ``designs.adaptive`` declares: ``None`` where it is
        declared null, the defaults where it is left out, and any key but these and ``basis``
        refused."""

        if block is None:
            return None
        return cls(**{key: value for key, value in block.items() if key != "basis"})


@dataclass(frozen=True, eq=False)
class Candidate:
    """A searched design as the plan reads it: its predicted log in every realisation
    (``outcome``, as ``planning.evaluate_path`` codes it), its true width of target in every
    realisation and whether that is a hit, its sampled path (for the separation of holes), its
    length and crossing penalty, and its row of the design table for the outputs."""

    design_id: str
    outcome: np.ndarray
    width_m: np.ndarray
    hit: np.ndarray
    path: np.ndarray
    length_m: float
    crossing_penalty: float = 0.0
    row: Mapping[str, Any] = field(default_factory=dict)

    @cached_property
    def logs(self) -> tuple[np.ndarray, np.ndarray]:
        """The distinct predicted logs and each realisation's index into them."""

        patterns, index = np.unique(np.asarray(self.outcome), axis=0, return_inverse=True)
        return patterns, index.ravel()


class Reward(Protocol):
    """What a plan is worth: each scenario's gain from the logs of ``holes`` (their ``factors``,
    its realisation ``truth``) against drilling nothing, an upper bound on that gain which holds
    scenario by scenario whatever the holes log (``bound``), what a hole costs, each
    realisation's state as the reward reads it (``cells``), and the reward's record and words."""

    unit: ClassVar[str]

    def hole_cost(self, hole: Candidate) -> float: ...

    def gains(self, weights, holes, factors, truth) -> np.ndarray: ...

    def bound(self, weights, holes, truth) -> np.ndarray: ...

    def cells(self) -> np.ndarray: ...

    def record(self, weights) -> dict[str, Any]: ...

    def words(self, weights, after) -> dict[str, Any]: ...


def joint(keys: Sequence[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """Each realisation's group of equal ``keys`` (one array per key, the first leading the
    order of the groups) and the first realisation of each group."""

    combined = np.zeros(len(keys[0]), dtype=np.int64)
    for key in keys:
        key = np.asarray(key, dtype=np.int64)
        combined = combined * (int(key.max()) + 1) + key
    _, first, inverse = np.unique(combined, return_index=True, return_inverse=True)
    return inverse.ravel(), first


def products(holes: Sequence[Candidate], factors: Sequence[np.ndarray], first) -> np.ndarray:
    """Each joint group's likelihood of each scenario's logs (groups, scenarios), relative to each
    hole's best predicted log: the product of the holes' factors. A factor holds one row per
    predicted log and one column per scenario, so a joint group takes whole rows, which numpy
    copies three times as fast as columns."""

    product = factors[0][holes[0].logs[1][first]].astype(np.float64)
    for hole, factor in zip(holes[1:], factors[1:], strict=True):
        product *= factor[hole.logs[1][first]]
    return product


@dataclass(frozen=True)
class ValueReward:
    """The value of information in USD under the go rule.

    ``value_usd`` is each realisation's worth (zero where it holds the target in none of the
    run's target volumes), ``paying`` the chance its deposit is economic and ``not_valued`` the
    weight of types the value run does not value, which the rule reads only to tell undecided
    from no-go. Under weights ``b`` the target's value is ``b @ value_usd`` and its lower
    P(economic) ``b @ paying``, as ``deposit_value.target_value`` computes them over the types.
    A result gains ``decision_gains``: the payoff of the rule's decision after it less the
    payoff of its decision now, both at the value it leaves. A hole costs its mobilisation plus
    its length at the cost per metre."""

    value_usd: np.ndarray
    paying: np.ndarray
    not_valued: np.ndarray
    rule: Decision
    cost_per_m: float
    cost_per_hole: float
    unit: ClassVar[str] = "USD"

    def hole_cost(self, hole: Candidate) -> float:
        return self.cost_per_hole + self.cost_per_m * hole.length_m

    def _row(self, weights) -> dict[str, Any]:
        return {
            "value_mean_usd": weights @ self.value_usd,
            "p_economic_low": weights @ self.paying,
            "weight_not_valued": weights @ self.not_valued,
        }

    def gains(self, weights, holes, factors, truth) -> np.ndarray:
        if not holes:
            return np.zeros(len(truth))
        inverse, first = joint([hole.logs[1] for hole in holes])
        masses = np.vstack(
            [
                np.bincount(inverse, weights=weights * column, minlength=len(first))
                for column in (np.ones(len(weights)), self.value_usd, self.paying)
            ]
        )
        sums = masses @ products(holes, factors, first)
        after = {"value_mean_usd": sums[1] / sums[0], "p_economic_low": sums[2] / sums[0]}
        return decision_gains(self.rule, self._row(weights), after)

    def bound(self, weights, holes, truth) -> np.ndarray:
        """Where the rule says go now, a result gains nothing where it says go after and the
        minimum value less the value it leaves where it does not, at most the minimum less the
        least any realisation is worth; where it does not say go now, at most the most any
        realisation is worth less the minimum, and nothing below zero. The value a result leaves
        is a mean of the realisations' worths under weights all above zero."""

        now = self._row(weights)
        go = bool(self.rule.is_go(now["p_economic_low"], now["value_mean_usd"]))
        minimum = self.rule.minimum_value_usd
        top = (
            minimum - float(self.value_usd.min())
            if go
            else max(0.0, float(self.value_usd.max()) - minimum)
        )
        return np.full(len(truth), top)

    def cells(self) -> np.ndarray:
        """Each realisation's state as the reward reads it: its worth, chance of paying and
        weight not valued, which are its deposit type's where it holds the target."""

        table = np.column_stack([self.value_usd, self.paying, self.not_valued])
        return np.unique(table, axis=0, return_inverse=True)[1].ravel()

    def record(self, weights) -> dict[str, Any]:
        now = {key: float(value) for key, value in self._row(weights).items()}
        return {
            **now,
            "decision_now": self.rule(now),
            "go_rule": {
                "resource_floor": self.rule.resource_floor,
                "margin": self.rule.margin,
                "exploration_floor": self.rule.exploration_floor,
                "minimum_value_usd": self.rule.minimum_value_usd,
            },
            "cost_per_m_usd": self.cost_per_m,
            "cost_per_hole_usd": self.cost_per_hole,
        }

    def words(self, weights, after) -> dict[str, Any]:
        row = {key: float(value) for key, value in self._row(after).items()}
        decision = self.rule(row)
        return {
            "value_mean_after_usd": row["value_mean_usd"],
            "p_economic_after": row["p_economic_low"],
            "decision_after": decision,
            "words": f"P(economic) {row['p_economic_low']:.2f}, mean USD "
            f"{row['value_mean_usd'] / 1e6:,.1f} M: {decision}",
        }


@dataclass(frozen=True)
class InformationReward:
    """The planner's utility (``planning.select_programme``): ``information_weight`` times the
    information about the interpretation groups (nats) plus each hole's true width of target
    over ``reference_target_m``, less ``length_weight`` times its length over
    ``reference_length_m`` and ``crossing_weight`` times its crossing penalty. Per scenario the
    information is ``log p(y | k) - log p(y)`` of its logs ``y`` and its realisation's group
    ``k``, whose mean is the mutual information; the target metres are those of the scenario's
    realisation, whose mean given a result is the expected metres given it."""

    groups: np.ndarray
    reference_target_m: float
    reference_length_m: float
    information_weight: float = 1.0
    length_weight: float = 1.0
    crossing_weight: float = 0.0
    unit: ClassVar[str] = "utility"

    def hole_cost(self, hole: Candidate) -> float:
        return (
            self.length_weight * hole.length_m / self.reference_length_m
            + self.crossing_weight * hole.crossing_penalty
        )

    def _metres(self, holes, truth) -> np.ndarray:
        found = np.zeros(len(truth))
        for hole in holes:
            found += np.asarray(hole.width_m, dtype=float)[truth]
        return found / self.reference_target_m

    def gains(self, weights, holes, factors, truth) -> np.ndarray:
        if not holes:
            return np.zeros(len(truth))
        groups = np.asarray(self.groups)
        # The group leads the joint key, so the joint groups come sorted by it and each
        # interpretation group's rows are one run of rows.
        inverse, first = joint([groups, *(hole.logs[1] for hole in holes)])
        mass = np.bincount(inverse, weights=weights, minlength=len(first))
        product = products(holes, factors, first) * mass[:, None]
        group_of = groups[first]
        starts = np.flatnonzero(np.r_[True, group_of[1:] != group_of[:-1]])
        own = groups[truth]
        within = np.add.reduceat(product, starts, axis=0)[
            np.searchsorted(group_of[starts], own), np.arange(len(truth))
        ]
        group_mass = np.bincount(groups, weights=weights)[own]
        information = np.log(within / group_mass) - np.log(product.sum(axis=0))
        return self.information_weight * information + self._metres(holes, truth)

    def bound(self, weights, holes, truth) -> np.ndarray:
        """A scenario's information is ``log p(k | y) - log p(k)``, at most ``-log p(k)`` of its
        own group ``k`` whatever the logs, and its target metres are its realisation's own."""

        groups = np.asarray(self.groups)
        share = np.bincount(groups, weights=weights) / float(np.sum(weights))
        surprise = -np.log(share[groups[truth]])
        return self.information_weight * surprise + self._metres(holes, truth)

    def cells(self) -> np.ndarray:
        """Each realisation's interpretation group, which the information is about."""

        return np.asarray(self.groups)

    def record(self, weights) -> dict[str, Any]:
        return {
            "information_weight": self.information_weight,
            "length_weight": self.length_weight,
            "crossing_weight": self.crossing_weight,
            "reference_target_m": self.reference_target_m,
            "reference_length_m": self.reference_length_m,
            "interpretation_groups": int(len(np.unique(self.groups))),
        }

    def words(self, weights, after) -> dict[str, Any]:
        return {"words": ""}


def scaled(log_likelihood: np.ndarray) -> np.ndarray:
    """Likelihoods relative to each row's best, floored (``FLOOR``)."""

    relative = log_likelihood - log_likelihood.max(axis=1, keepdims=True)
    return np.exp(np.maximum(relative, FLOOR))


def result_weights(
    weights, outcome, readings, *, channel: LoggingChannel, classes: int
) -> np.ndarray:
    """The realisations' weights after each logged row of ``readings`` (N, B) of a hole whose
    predicted logs are ``outcome`` (R, B): Bayes' rule with the channel's likelihood of the
    log, as the plan re-weights them. One row of weights summing to one per reading."""

    patterns, index = np.unique(np.asarray(outcome), axis=0, return_inverse=True)
    likelihood = scaled(log_likelihoods(readings, patterns, channel, classes))[:, index.ravel()]
    posterior = np.asarray(weights, dtype=float)[None, :] * likelihood
    return posterior / posterior.sum(axis=1, keepdims=True)


@dataclass(frozen=True)
class Stream:
    """Scenarios: each one's realisation, and the numbers each step of a plan reads its hole's
    bins with ((bins, 2, scenarios) per step)."""

    realisation: np.ndarray
    uniform: tuple[np.ndarray, ...]

    @classmethod
    def drawn(cls, weights, count: int, bins: int, depth: int, seed) -> Stream:
        generator = np.random.default_rng(seed)
        realisation = generator.choice(len(weights), size=count, p=weights)
        return cls(realisation, tuple(generator.random((bins, 2, count)) for _ in range(depth)))


@dataclass
class Reads:
    """Each candidate's logs on one stream at one step, read once: the logs (scenarios, bins)
    and their factors, the likelihood of each scenario's log under each of the hole's predicted
    logs relative to the best (predicted logs, scenarios), in single precision."""

    stream: Stream
    channel: LoggingChannel
    classes: int
    cache: dict[tuple[str, int], tuple[np.ndarray, np.ndarray]] = field(default_factory=dict)

    def get(self, hole: Candidate, step: int, keep: bool | None = None):
        """The factors and logs of ``hole`` at ``step``, kept for later calls where ``keep``
        (by default the first two steps', which are read again; a third step's are read once
        per candidate)."""

        key = (hole.design_id, step)
        keep = step < 2 if keep is None else keep
        if key in self.cache:
            return self.cache[key]
        patterns, index = hole.logs
        observed = read_logs(
            patterns[index[self.stream.realisation]],
            self.stream.uniform[step],
            self.channel,
            self.classes,
        )
        likelihood = scaled(log_likelihoods(observed, patterns, self.channel, self.classes))
        found = (np.ascontiguousarray(likelihood.T, dtype=np.float32), observed)
        if keep:
            self.cache[key] = found
        return found


def kmeans(points: np.ndarray, count: int, rng, iterations: int = 100):
    """k-means++ then Lloyd's iterations; groups ordered by size, largest first. Fewer groups
    than asked where the points hold fewer distinct ones."""

    n = len(points)
    first = int(rng.integers(n))
    centres = [points[first]]
    closest = ((points - points[first]) ** 2).sum(axis=1)
    while len(centres) < count:
        total = float(closest.sum())
        if total <= SAME * n:
            break
        pick = int(rng.choice(n, p=closest / total))
        centres.append(points[pick])
        closest = np.minimum(closest, ((points - points[pick]) ** 2).sum(axis=1))
    centre = np.array(centres)
    labels = nearest(points, centre)
    for _ in range(iterations):
        for k in range(len(centre)):
            members = labels == k
            if members.any():
                centre[k] = points[members].mean(axis=0)
        moved = nearest(points, centre)
        if (moved == labels).all():
            break
        labels = moved
    sizes = np.bincount(labels, minlength=len(centre))
    order = sorted((k for k in range(len(centre)) if sizes[k]), key=lambda k: (-sizes[k], k))
    rename = np.full(len(centre), -1)
    rename[order] = np.arange(len(order))
    return rename[labels], centre[order]


def nearest(points: np.ndarray, centres: np.ndarray) -> np.ndarray:
    distance = (
        (points**2).sum(axis=1)[:, None] - 2.0 * points @ centres.T + (centres**2).sum(axis=1)
    )
    return np.argmin(distance, axis=1)


#: The two ways a hole's results are grouped (``Grouping.by_cells``).
GROUPINGS = ("decision cells", "logs and decision cells")


@dataclass(frozen=True)
class Grouping:
    """How the results of the holes so far are grouped.

    The realisations fall in joint groups of equal predicted logs of those holes and equal
    decision cell: the reward's state of the realisation (``Reward.cells``) and whether each of
    the holes meets its target there. What a result leaves on them is what is clustered
    (``centres``, square roots of weights): on the cells alone (``by_cells``), which spends the
    groups on what the reward reads, or on the joint groups, which also keeps what the logs tell
    apart that the reward does not read but the next hole's choice may, such as which ground a
    next hole would see. What a result leaves on the joint groups gives the weight of every
    realisation."""

    holes: tuple[Candidate, ...]
    first: np.ndarray
    inverse: np.ndarray
    mass: np.ndarray
    to_cells: np.ndarray
    by_cells: bool
    centres: np.ndarray

    @property
    def kind(self) -> str:
        return GROUPINGS[0] if self.by_cells else GROUPINGS[1]

    def on_joint(self, factors) -> np.ndarray:
        """Each scenario's weights on the joint groups, given its logs' ``factors``."""

        product = products(self.holes, factors, self.first) * self.mass[:, None]
        return (product / product.sum(axis=0, keepdims=True)).T

    def features(self, on_joint: np.ndarray) -> np.ndarray:
        return np.sqrt(on_joint @ self.to_cells if self.by_cells else on_joint)

    def classify(self, factors) -> np.ndarray:
        return nearest(self.features(self.on_joint(factors)), self.centres)

    def realisation_weights(self, weights, on_joint: np.ndarray) -> np.ndarray:
        """The realisations' weights given weights on the joint groups."""

        return weights * on_joint[self.inverse] / self.mass[self.inverse]


def groupings(holes, factors, weights, cells, count, rng):
    """Both groupings of the scenarios' results of ``holes`` (their ``factors``), the
    realisations' reward state being ``cells``, each with each scenario's group, and the weights
    each scenario leaves on the joint groups."""

    cell = joint([cells, *(np.asarray(hole.hit, dtype=np.int64) for hole in holes)])[0]
    inverse, first = joint([*(hole.logs[1] for hole in holes), cell])
    mass = np.bincount(inverse, weights=weights, minlength=len(first))
    to_cells = np.zeros((len(first), int(cell.max()) + 1))
    to_cells[np.arange(len(first)), cell[first]] = 1.0
    base = Grouping(tuple(holes), first, inverse, mass, to_cells, True, np.empty((0, 0)))
    on_joint = base.on_joint(factors)
    found = []
    for by_cells in (True, False):
        grouping = replace(base, by_cells=by_cells)
        labels, centres = kmeans(grouping.features(on_joint), count, rng)
        found.append((replace(grouping, centres=centres), labels))
    return found, on_joint


def kept(on_joint: np.ndarray, labels: np.ndarray) -> float:
    """The share of what the results tell about the realisations' groups their weights are
    over (one row of weights per result) that the results' groups (``labels``) keep: the mutual
    information of the groups with them over that of the results, both against the mean
    weights."""

    prior = on_joint.mean(axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        each = np.where(on_joint > 0, on_joint * np.log(on_joint / prior), 0.0).sum(axis=1)
        total = float(each.mean())
        share = 0.0
        for k in np.unique(labels):
            mean = on_joint[labels == k].mean(axis=0)
            term = np.where(mean > 0, mean * np.log(mean / prior), 0.0).sum()
            share += float((labels == k).mean() * term)
    return share / total if total > 1e-12 else 1.0
