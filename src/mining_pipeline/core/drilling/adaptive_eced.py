"""ECED: a policy that drills one hole after another, each chosen after the result of the last.

The contingent plan (``adaptive_search``) looks two or three holes ahead, and its tree grows as
the groups of results to the power of its depth. ECED (Equivalence Class Edge Discounting; Chen,
Hassani and Krause 2017, "Near-optimal Bayesian active learning with correlated and noisy
tests", AISTATS, PMLR 54:223-231, arXiv:1605.07334) needs no tree: given the weights the results
so far leave, it drills the hole with the largest expected score and stops once one decision is
settled. It extends EC2 (Golovin, Krause and Ray 2010) to tests that read with error; on the
paper's binary tests of one error rate it reaches a given chance of the wrong decision at a cost
within a polylogarithmic factor of the cheapest policy's (its Theorem 1).

Here the hypotheses are the calculation's realisations with their weights, a test is a candidate
hole, its outcome ``y`` is the log the hole reads (each bin read through the logging channel,
``information.LoggingChannel``; logs of different holes are independent given the realisation,
as the paper assumes) and the decision regions are the decisions the reward reads
(``Reward.regions``): under the value reward, the go rule's decision were the realisation known
to be the ground; under the planner's utility, the interpretation groups.

The score, as published (section 3 and Algorithm 1), of a hole ``h`` at weights ``b``::

    λ(r, y)  = p(y | r) / max_y' p(y' | r)
    M(y)     = max_r λ(r, y)
    δ_BS(y)  = Σ_{r, r' in different regions} b_r b_r' (1 - λ(r, y) λ(r', y))
    δ_OFF(y) = Σ_{r, r' in different regions} b_r b_r' (1 - M(y)²)
    Δ(h | b) = E_{y ~ p(y | b)} [δ_BS(y) - δ_OFF(y)]

summed over unordered pairs. A log discounts each realisation by how far it falls short of the
log most likely there (a realisation whose most likely log it is keeps its weight), and the
offset takes off the discount the log gives every realisation, so a hole whose log tells
nothing scores nothing. With ``B_k`` the weight on region ``k`` and ``L_k(y) = Σ_{r in k} b_r
λ(r, y) / M(y)``, the term in brackets is ``M(y)² [½(1 - Σ_k B_k²) - ½((Σ_k L_k)² - Σ_k
L_k²)]``, as computed here. The paper weighs pairs by the joint probability of the realisations
and the results so far, which is ``b`` times the probability of the results: a factor common to
every hole, so the weights are kept normalised.

Departures, each because the paper's setting differs from drilling:

- **Expectation sampled.** A log has ``(2 x classes)^bins`` values, so ``E_y`` is estimated: at
  the prior over ``scenarios`` logs, afterwards over ``eced_outcomes`` logs a scenario, each a
  realisation drawn by its weight (systematic sampling) read with its own random numbers, the
  same for every candidate (common random numbers). Where the channel reads every bin as
  predicted the expectation is exact over the distinct predicted logs.
- **Costs.** The paper counts tests. A hole costs what the reward says, and the policy drills
  the hole of the largest score per cost, the adaptive greedy rule with costs (Golovin and Krause
  2011, section 5.3); the paper's bound is proved for unit costs only.
- **Stopping.** The paper stops once the chance the most likely region is wrong is at most its
  ``δ`` (``eced_error``). The policy also stops after ``eced_holes`` holes, where no hole tells
  anything, and (``eced_stop_below_cost``) where the hole it would drill is expected to add less
  than its cost to the reward given the results so far, as the reward values a plan.
- **Regions.** The go rule decides on the mean value and the lower P(economic) of the weights;
  a mixture can be a go where none of its realisations is, which regions drawn per realisation
  cannot hold.
- **Candidates.** After the first hole only the ``eced_candidates`` designs scoring most per
  cost at the prior are scored (with the programme's holes), for time.
- **Score form** (``eced_score``). Each bin read differently from a realisation's most likely
  reading discounts it, so for a whole log ``M(y)`` falls with the number of bins: on 24-bin logs
  most logs are the most likely log of no realisation, and the published score weighs a log by
  ``M(y)²``, which favours short holes and logs read without error. ``relative`` divides by
  ``M(y)²`` instead of subtracting the offset, discounting each realisation against the one the
  log fits best; it is the published score wherever a log is some realisation's most likely
  one (``M(y) = 1``, as for the paper's single binary tests and always without reading error).
  It is the default because on synthetic sets of the calculation's size the published form
  was worth USD 11 to 15 M less (``AdaptiveSettings.eced_score``).

The policy is valued by simulating it on the evaluation stream: each scenario's realisation is
the ground, the policy drills what it chooses given that scenario's logs so far, and the plan is
worth the reward of every log it read less what its holes cost, as the contingent plan is.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np
from scipy import sparse

from mining_pipeline.core.drilling.adaptive_model import Candidate, scaled
from mining_pipeline.core.drilling.adaptive_search import Search
from mining_pipeline.core.drilling.information import LoggingChannel, log_likelihoods, read_logs

__all__ = [
    "METHOD",
    "STOPS",
    "EcedRun",
    "Regions",
    "Scorer",
    "mode_log_likelihoods",
    "run_eced",
    "systematic",
    "valued",
]

#: The purpose number of ECED's own draws beside the run's seed and the plan's stream (the
#: plan's choice and evaluation streams are 1 and 2, its groupings 3).
STREAM = 4
#: Why a scenario's policy stopped.
STOPS = ("settled", "below cost", "hole limit", "no informative hole")
#: How many logs a scenario's check of the next hole's value reads, against ``eced_outcomes``
#: for a score. Judgement: the check compares one hole's mean gain with its cost, and a gain
#: under the go rule comes from the few logs that change the decision.
VALUE_OUTCOMES = 64
#: Scenarios scored at a time; the work arrays hold this many times the outcomes a scenario
#: reads rows of one column per distinct predicted log.
BLOCK = 128


def mode_log_likelihoods(patterns, channel: LoggingChannel, classes: int) -> np.ndarray:
    """``log max_y p(y | x)`` of each predicted log ``x`` (rows of ``patterns``): bin by bin the
    likelier reading, the class read right (or, where the error passes a random guess, wrong)
    and the analyses mineralised or not, whichever the chance at the bin's target flag makes
    likelier. The bins are read independently, so the most likely log is the bins' most likely
    readings."""

    patterns = np.asarray(patterns)
    bins = patterns.shape[1]
    flags = (patterns % 2).sum(axis=1).astype(float)
    if classes > 1:
        best = max(1.0 - channel.class_error, channel.class_error / (classes - 1))
        log_class = bins * math.log(best)
    else:
        log_class = 0.0
    on = math.log(max(channel.on_target, 1.0 - channel.on_target))
    off = math.log(max(channel.off_target, 1.0 - channel.off_target))
    return log_class + flags * on + (bins - flags) * off


@dataclass(frozen=True)
class Regions:
    """Each realisation's decision region and the regions' names."""

    index: np.ndarray
    names: tuple[str, ...]

    def masses(self, beliefs: np.ndarray) -> np.ndarray:
        """The weight on each region under each row of ``beliefs`` (scenarios, regions)."""

        member = np.zeros((len(self.index), len(self.names)))
        member[np.arange(len(self.index)), self.index] = 1.0
        return np.atleast_2d(beliefs) @ member


@dataclass
class Scorer:
    """ECED's score of the candidates, each candidate's predicted logs read once."""

    channel: LoggingChannel
    classes: int
    regions: Regions
    weights: np.ndarray
    relative: bool
    cache: dict[str, tuple[np.ndarray, np.ndarray, sparse.csr_matrix]] = field(default_factory=dict)

    def prepared(self, hole: Candidate):
        """The hole's most likely log's log-likelihood in each of its predicted logs, which of
        them a realisation of positive weight predicts, and the map from realisations to
        (predicted log, region) pairs."""

        key = hole.design_id
        if key not in self.cache:
            patterns, index = hole.logs
            count, regions = len(patterns), len(self.regions.names)
            support = np.zeros(count, dtype=bool)
            support[index[self.weights > 0]] = True
            spread = sparse.csr_matrix(
                (
                    np.ones(len(index)),
                    (np.arange(len(index)), index * regions + self.regions.index),
                ),
                shape=(len(index), count * regions),
            )
            modes = mode_log_likelihoods(patterns, self.channel, self.classes)
            self.cache[key] = (modes, support, spread)
        return self.cache[key]

    def masses(self, hole: Candidate, beliefs: np.ndarray) -> np.ndarray:
        """Each row of ``beliefs`` summed over each (predicted log, region) of ``hole``:
        (scenarios, predicted logs, regions)."""

        spread = self.prepared(hole)[2]
        flat = np.asarray((spread.T @ beliefs.T).T)
        return flat.reshape(len(beliefs), -1, len(self.regions.names))

    def scores(self, hole: Candidate, beliefs, draws, uniform) -> np.ndarray:
        """The logarithm of ECED's score of ``hole`` under each row of ``beliefs`` (minus
        infinity where it tells nothing), its expectation over the logs read where each row's
        realisations ``draws`` (scenarios, outcomes) predict, with the numbers ``uniform``
        (bins, 2, scenarios x outcomes)."""

        masses = self.masses(hole, beliefs)
        region = masses.sum(axis=1)
        edges = 0.5 * (region.sum(axis=1) ** 2 - (region**2).sum(axis=1))
        if self.channel.exact:
            return _exact(masses, edges)
        patterns, index = hole.logs
        modes, support, _ = self.prepared(hole)
        rows, count = draws.shape
        observed = read_logs(patterns[index[draws.ravel()]], uniform, self.channel, self.classes)
        ratio = log_likelihoods(observed, patterns, self.channel, self.classes) - modes
        ratio[:, ~support] = -np.inf
        peak = ratio.max(axis=1)
        fitted = np.exp(ratio - peak[:, None]).reshape(rows, count, -1)
        left = fitted @ masses
        remaining = 0.5 * (left.sum(axis=2) ** 2 - (left**2).sum(axis=2))
        gain = np.maximum(edges[:, None] - remaining, 0.0)
        if self.relative:
            with np.errstate(divide="ignore"):
                return np.log(gain.mean(axis=1))
        # The published score weighs each log by M(y)², which on long logs is far below the
        # smallest normal number, so it is summed in logarithms.
        offset = np.where(gain > 0, 2.0 * peak.reshape(rows, count), -np.inf)
        top = offset.max(axis=1, keepdims=True)
        safe = np.where(np.isfinite(top), top, 0.0)
        total = (gain * np.exp(offset - safe)).sum(axis=1)
        with np.errstate(divide="ignore"):
            return np.log(total / count) + safe[:, 0]


def _exact(masses: np.ndarray, edges: np.ndarray) -> np.ndarray:
    """ECED's score where every bin is read as predicted, which is EC2's: a realisation's log is
    its predicted log, which cuts every pair with a realisation predicting another, so the
    expected weight cut is ``Σ_u B_u (W - ½(B_u² - Σ_k B_uk²))`` over the predicted logs ``u``."""

    each = masses.sum(axis=2)
    remaining = 0.5 * (each**2 - (masses**2).sum(axis=2))
    gain = np.maximum((each * (edges[:, None] - remaining)).sum(axis=1), 0.0)
    with np.errstate(divide="ignore"):
        return np.log(gain)


def systematic(beliefs: np.ndarray, count: int, rng) -> np.ndarray:
    """``count`` realisations drawn from each row of ``beliefs`` by systematic sampling, one
    uniform offset a row (Kitagawa 1996): each realisation is drawn its weight times ``count``
    times, rounded up or down."""

    cumulative = np.cumsum(beliefs, axis=1)
    cumulative /= cumulative[:, -1:]
    points = (rng.random((len(beliefs), 1)) + np.arange(count)) / count
    drawn = np.stack(
        [np.searchsorted(row, at, side="right") for row, at in zip(cumulative, points, strict=True)]
    )
    return np.minimum(drawn, beliefs.shape[1] - 1)


@dataclass
class EcedRun:
    """The simulated policy on the evaluation stream: each scenario's holes in order, why it
    stopped and which region it settled (-1 for none), and each drilled hole's logs: by step
    and design, the scenarios that drilled it, the likelihood of each one's log under each of
    the hole's predicted logs relative to the best (as the plan's rewards read a log), and the
    logs."""

    first: Candidate
    drills: bool
    plans: list[list[Candidate]]
    stopped: np.ndarray
    settled: np.ndarray
    reads: list[dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]]]
    prior_scores: dict[str, float]
    first_value: float
    pool: list[Candidate]
    scores_computed: int
    cost_rule: str

    def factors(self, step: int, hole: Candidate, rows: np.ndarray) -> np.ndarray:
        drilled, factor, _ = self.reads[step][hole.design_id]
        return factor[:, np.searchsorted(drilled, rows)]

    def logged(self, step: int, hole: Candidate, rows: np.ndarray) -> np.ndarray:
        drilled, _, observed = self.reads[step][hole.design_id]
        return observed[np.searchsorted(drilled, rows)]


def run_eced(search: Search, regions: Regions, programme: Sequence[Candidate]) -> EcedRun:
    """ECED over the search's candidates, simulated on its evaluation stream."""

    settings = search.settings
    weights = search.weights
    channel = search.evaluation.channel
    classes = search.evaluation.classes
    scorer = Scorer(channel, classes, regions, weights, settings.eced_score == "relative")
    costs = {hole.design_id: search.cost(hole) for hole in search.candidates}
    positive = all(cost > 0 for cost in costs.values())
    cost_rule = "gain per cost" if positive else "unit costs"

    def log_cost(hole: Candidate) -> float:
        return math.log(costs[hole.design_id]) if positive else 0.0

    bins = max(int(np.asarray(c.outcome).shape[1]) for c in search.candidates)
    rng = np.random.default_rng([*search.seed, STREAM, 0])
    prior = weights[None, :]
    draws = systematic(prior, settings.scenarios, rng)
    uniform = rng.random((bins, 2, settings.scenarios))
    prior_scores = {
        hole.design_id: float(scorer.scores(hole, prior, draws, uniform)[0]) - log_cost(hole)
        for hole in search.candidates
    }
    order = {hole.design_id: i for i, hole in enumerate(search.candidates)}
    ranked = sorted(
        search.candidates, key=lambda h: (-prior_scores[h.design_id], order[h.design_id])
    )
    first = ranked[0]
    pool = list(dict.fromkeys([*ranked[: settings.eced_candidates], *programme]))
    first_value = _myopic(search, first, weights, draws[0], uniform)
    at_prior = regions.masses(prior)[0]
    reason = ""
    if at_prior.max() >= 1.0 - settings.eced_error:
        reason = "settled"
    elif not np.isfinite(prior_scores[first.design_id]):
        reason = "no informative hole"
    elif settings.eced_stop_below_cost and first_value <= costs[first.design_id]:
        reason = "below cost"
    drills = not reason

    count = len(search.evaluation.stream.realisation)
    log_belief = np.tile(np.log(np.where(weights > 0, weights, 1.0)), (count, 1))
    log_belief[:, weights <= 0] = -np.inf
    plans: list[list[Candidate]] = [[] for _ in range(count)]
    stopped = np.full(count, "", dtype=object)
    settled = np.full(count, -1)
    reads: list[dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]]] = []
    position = {hole.design_id: p for p, hole in enumerate(pool)}
    apart = np.array([[search.apart(a, b) for b in pool] for a in pool], dtype=bool)
    feasible = np.ones((count, len(pool)), dtype=bool)
    computed = 0
    if not drills:
        stopped[:] = reason
        if reason == "settled":
            settled[:] = int(at_prior.argmax())
    for step in range(settings.eced_holes if drills else 0):
        active = np.flatnonzero(stopped == "")
        beliefs = _normalised(log_belief[active])
        masses = regions.masses(beliefs)
        done = masses.max(axis=1) >= 1.0 - settings.eced_error
        stopped[active[done]] = "settled"
        settled[active[done]] = masses[done].argmax(axis=1)
        active, beliefs = active[~done], beliefs[~done]
        if not len(active):
            break
        if step == 0:
            choice = np.full(len(active), position[first.design_id], dtype=np.int64)
        else:
            chosen, computed_now = _choose(
                search, scorer, pool, beliefs, feasible[active], log_cost, step
            )
            computed += computed_now
            none = np.array([hole is None for hole in chosen], dtype=bool)
            stopped[active[none]] = "no informative hole"
            if settings.eced_stop_below_cost:
                below = _below_cost(search, chosen, beliefs, step)
                stopped[active[below & ~none]] = "below cost"
                none |= below
            keep = ~none
            active, beliefs = active[keep], beliefs[keep]
            chosen = [hole for hole, k in zip(chosen, keep, strict=True) if k]
            choice = np.array([position[hole.design_id] for hole in chosen], dtype=np.int64)
        found = {}
        for p in np.unique(choice):
            rows = active[choice == p]
            hole = pool[int(p)]
            found[hole.design_id] = _drill(search, hole, rows, step, log_belief)
            for s in rows:
                plans[s].append(hole)
            feasible[rows] &= apart[p][None, :]
        reads.append(found)
    left = np.flatnonzero(stopped == "")
    if len(left):
        masses = regions.masses(_normalised(log_belief[left]))
        done = masses.max(axis=1) >= 1.0 - settings.eced_error
        stopped[left] = np.where(done, "settled", "hole limit")
        settled[left[done]] = masses[done].argmax(axis=1)
    return EcedRun(
        first=first,
        drills=bool(drills),
        plans=plans,
        stopped=stopped,
        settled=settled,
        reads=reads,
        prior_scores=prior_scores,
        first_value=first_value,
        pool=pool,
        scores_computed=computed + len(search.candidates),
        cost_rule=cost_rule,
    )


def valued(search: Search, run: EcedRun) -> tuple[np.ndarray, np.ndarray]:
    """Each evaluation scenario's net value under the policy, the reward of every log it read
    less what its holes cost, and the gain of its first hole and of its first two (rows 1 and 2
    of the second array; row 0, drilling nothing, is zero), each the reward's own gain of the
    holes (``Reward.gains``) as the contingent plan is valued."""

    truth = search.evaluation.stream.realisation
    net = np.zeros(len(truth))
    prefix = np.zeros((3, len(truth)))
    by_plan: dict[tuple[str, ...], list[int]] = {}
    for s, plan in enumerate(run.plans):
        by_plan.setdefault(tuple(hole.design_id for hole in plan), []).append(s)
    for key, members in by_plan.items():
        if not key:
            continue
        rows = np.asarray(members)
        plan = run.plans[members[0]]
        factors = [run.factors(step, hole, rows) for step, hole in enumerate(plan)]
        gains = {
            n: search.reward.gains(search.weights, plan[:n], factors[:n], truth[rows])
            for n in sorted({min(1, len(plan)), min(2, len(plan)), len(plan)})
        }
        for n in (1, 2):
            prefix[n, rows] = gains[min(n, len(plan))]
        net[rows] = gains[len(plan)] - search.cost(*plan)
    return net, prefix


#: The policy as the records state it.
METHOD = (
    "ECED (Chen, Hassani and Krause 2017, AISTATS, PMLR 54:223-231): after each result the hole "
    "of the largest score per cost is drilled, the score being the expected weight of pairs of "
    "realisations in different decision regions that its log discounts, each realisation "
    "discounted by the likelihood of the log there over that of the log most likely there, less "
    "the discount the log gives every realisation (the noise offset). It extends EC2 (Golovin, "
    "Krause and Ray 2010) to logs read with error and needs no tree of results, so it can drill "
    "more holes than a lookahead plan.",
    "Decision regions: under the value reward, the go rule's decision were the realisation known "
    "to be the ground (a go, or not); under the planner's utility, the interpretation groups.",
    "The weights after each log are Bayes' rule with the logging channel the designs were scored "
    "with, as in the contingent plan. Each score is an expectation over logs drawn from the "
    "weights (systematic sampling, the same draws for every candidate), exact where every bin is "
    "read as predicted.",
    "It stops once one decision region holds all but eced_error of the weight (the paper's "
    "rule), after eced_holes holes, where no hole tells anything, and, where "
    "eced_stop_below_cost, where the hole it would drill next is expected to add less than its "
    "cost to the reward given the results so far.",
    "The policy is valued on the contingent plan's evaluation stream: each scenario's "
    "realisation is the ground, the policy drills what it chooses after that scenario's own logs, "
    "and the plan is worth the reward of all its logs less its holes' costs. The lookahead plan, "
    "the best plan fixed in advance and the run's programme are valued on the same scenarios, so "
    "the differences are paired.",
    "Its first hole and, for each group of that hole's results, the next action most of the "
    "group's scenarios take are tabulated as the contingent plan is; the groups are for the "
    "table only, since the policy reads every log in full.",
)


def _drill(search: Search, hole: Candidate, rows, step: int, log_belief: np.ndarray):
    """Drill ``hole`` at ``step`` in the evaluation scenarios ``rows``: read each one's log with
    the stream's numbers for that step, re-weight its realisations by Bayes' rule (adding the
    log-likelihoods to ``log_belief``), and return the rows, the likelihoods as the rewards read
    them (``Reads``) and the logs."""

    stream = search.evaluation.stream
    channel, classes = search.evaluation.channel, search.evaluation.classes
    patterns, index = hole.logs
    observed = read_logs(
        patterns[index[stream.realisation[rows]]],
        stream.uniform[step][:, :, rows],
        channel,
        classes,
    )
    likelihood = log_likelihoods(observed, patterns, channel, classes)
    log_belief[rows] += likelihood[:, index]
    factor = np.ascontiguousarray(scaled(likelihood).T, dtype=np.float32)
    return rows, factor, observed


def _normalised(log_belief: np.ndarray) -> np.ndarray:
    peak = log_belief.max(axis=1, keepdims=True)
    belief = np.exp(log_belief - peak)
    return belief / belief.sum(axis=1, keepdims=True)


def _choose(search: Search, scorer: Scorer, pool, beliefs, feasible, log_cost, step: int):
    """Each scenario's next hole, the one of the largest score per cost among those it may still
    drill (``None`` where none tells anything), and how many scores were computed."""

    settings = search.settings
    count = settings.eced_outcomes
    rng = np.random.default_rng([*search.seed, STREAM, step])
    draws = systematic(beliefs, count, rng)
    bins = max(int(np.asarray(hole.outcome).shape[1]) for hole in pool)
    uniform = rng.random((bins, 2, len(beliefs) * count))
    best = np.full(len(beliefs), -np.inf)
    chosen: list[Candidate | None] = [None] * len(beliefs)
    computed = 0
    for start in range(0, len(beliefs), BLOCK):
        block = slice(start, min(start + BLOCK, len(beliefs)))
        numbers = uniform[:, :, block.start * count : block.stop * count]
        for p, hole in enumerate(pool):
            allowed = feasible[block, p]
            if not allowed.any():
                continue
            score = scorer.scores(hole, beliefs[block], draws[block], numbers)
            computed += int(allowed.sum())
            score = np.where(allowed, score - log_cost(hole), -np.inf)
            better = score > best[block]
            best[block] = np.where(better, score, best[block])
            for i in np.flatnonzero(better):
                chosen[block.start + int(i)] = hole
    return chosen, computed


def _myopic(search: Search, hole: Candidate, belief, draws, uniform) -> float:
    """The reward a scenario at weights ``belief`` expects from drilling ``hole`` next, over the
    logs read where the realisations ``draws`` predict: the reward's own gain of one hole under
    those weights (``Reward.gains``)."""

    patterns, index = hole.logs
    channel, classes = search.evaluation.channel, search.evaluation.classes
    observed = read_logs(patterns[index[draws]], uniform, channel, classes)
    factor = np.ascontiguousarray(
        scaled(log_likelihoods(observed, patterns, channel, classes)).T, dtype=np.float32
    )
    return float(search.reward.gains(belief, [hole], [factor], draws).mean())


def _below_cost(search: Search, chosen, beliefs, step: int) -> np.ndarray:
    """Whether the hole each scenario would drill next is expected to add no more than its cost
    to the reward, given the scenario's weights (``VALUE_OUTCOMES`` logs each)."""

    rng = np.random.default_rng([*search.seed, STREAM, step, 1])
    draws = systematic(beliefs, VALUE_OUTCOMES, rng)
    bins = max(int(np.asarray(c.outcome).shape[1]) for c in search.candidates)
    below = np.zeros(len(beliefs), dtype=bool)
    for s, hole in enumerate(chosen):
        if hole is None:
            continue
        uniform = rng.random((bins, 2, VALUE_OUTCOMES))
        value = _myopic(search, hole, beliefs[s], draws[s], uniform)
        below[s] = value <= search.cost(hole)
    return below
