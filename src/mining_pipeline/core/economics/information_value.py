"""What a drill hole's results would be worth to the go/no-go decision on the targets it tests.

The value of information (Eidsvik, Mukerji and Bhattacharjya 2015, *Value of Information in the
Earth Sciences*, chapters 3 and 4) of a hole is how much better the decision on a target can be
made once the hole's result is known than now, averaged over the results the hole could have.

- **Targets and their value.** A target is an area or a body of a deposit-hypotheses run, valued
  by ``interpretation.deposit-value``: each deposit type has its relative weight (the run's
  posterior under the catalogue's drafted likelihoods), the mean value of a deposit of that type
  at this target, the share of its draws that pay and the chance that the target holds a deposit
  of the type given that the type explains it (``TargetEconomics``, at one base rate). A
  target's value is the weighted mean of each type's value times that chance, and the owner's go
  rule (``deposit_value.Decision``) decides it on that value and the weighted share paying
  (``deposit_value.decision_row``).
- **The hidden state.** What a hole tests is a pair: the deposit type that explains the target,
  by its relative weight, and whether the target holds a deposit of it, by the type's chance
  (none for a worthless type). A result moves both.
- **What a hole would show.** A hole that crosses a target logs the kinds of evidence a drilled
  hole shows, as ``drilling.deposit-check`` reads them (``hole_readings``): host rock, whether it
  is inside an intrusion, logged magnetite and sulphides, the alteration of each mineral system
  and each model's pathfinder suite in the core. It also logs whether the target is mineralised
  (``MineralisedLog``): an intersection of at least the minimum target length at the follow-up
  level, with one chance where the target holds a deposit and another where it holds none.
  Mineralisation without a deposit worth valuing is common, so the second chance is not small.
- **What it adds.** Of these a hole counts only what the target's relative weights do not
  already hold (``new_readings``). A kind the deposit-hypotheses run observed at the target is
  in its weights, so a hole reading it again would count it twice; the suites, and the systems,
  count together as one kind, so a hole reads none of a family the run observed any member of.
  A body is not credited again with the property it was drawn for: a hole's reading of that
  kind is taken given the body's selection, as the scorer takes it (``posterior(...,
  given=...)``), and the logged magnetite of a body drawn for its magnetism then says nothing.
- **Results.** The hole's possible results are drawn from the catalogue's own likelihood rows:
  a type by its relative weight, then a level of each kind it reads from that type's row. Each
  result updates the weights as the scorer does (``deposit_hypotheses.posterior`` with the
  family weights). Its log of mineralisation is not drawn but taken both ways, mineralised and
  not, each with its chance under the draw's type (``MineralisedLog.chance``), so a deposit too
  rare to turn up in the draws still counts. Each log updates the weights and each type's chance
  of a deposit together by Bayes' rule over the hidden state: a mineralised log raises the
  chance and an unmineralised one lowers it, and both move the weight towards the types whose
  chance of a deposit makes the log likelier. The target's value and decision are recomputed
  after each, and the result's gain is the mean of the two gains by their chances.
- **An approximation.** The results are drawn with every suite and every system independent
  given the type, and then applied with each weighted one over the members of its family (the
  scorer's rule, which keeps members read from the same samples from counting several times).
  No one probability model both draws and scores them, so the updated weights do not average
  back to the weights now, as they would under an exact Bayes update. The largest difference
  over the types is recorded with every target (``largest_weight_drift``). Both payoffs of a
  result are read at the value it leaves (``decision_gains``), so a result that changes no
  decision gains exactly nothing whatever the drift; but where a result changes the decision
  its payoff is read at the family-weighted value, not at the target's expected value given
  that result under the model that drew it, so there the drift does enter the gain (audit
  ECO-05, 14 December 2026). The value of information is therefore a score of the rule under
  the model's own scenarios (:data:`VALUE_OF_INFORMATION_MEANING`), not the expected payoff of
  following the rule even within the model. The log of mineralisation is taken and scored by
  one model, so it adds no drift of its own.
- **The gain.** The go rule's minimum value is read as what pursuing a target costs, so a go
  pays the target's value less that minimum and an undecided or no-go pays nothing. A result
  gains what the rule's decision after it pays less what the rule's decision now pays, both
  taken at the value the result leaves (``decision_gains``). The value of the hole's
  information about the target is the mean gain over the drawn results.
- **The floor.** The rule is not one of expected value alone: its floor on P(economic) can hold
  back a target whose value clears the minimum. Its decisions are taken as they are, now and
  after a result. A target the floor alone holds back now is not pursued
  (``held_back_by_probability_floor_alone``), so a result gains the payoff the target has
  after it where the result lifts it over the floor. A go target gives up its payoff where a
  result takes its P(economic) below the floor while its value stays above the minimum. That
  loss is a negative gain, recorded with the target (``payoff_lost_to_floor_usd``) and kept in
  the mean, so a target's value of information is below zero where such results outweigh the
  shortfalls the others save: following the rule after the hole is then expected to pay less
  than following it now. Without the floor deciding anything, now or after any result, the
  rule is one of expected value and no gain is negative: a target worth less than the minimum
  gains the payoff it has after a result where the rule then says go, and a target worth at
  least the minimum gains the shortfall a result saves by showing it worth less.
- **Crossing.** A hole learns about a target's evidence only where it crosses it. Where the
  drill calculation's realisations carry no deposit type, meeting the target is no likelier
  under one type than another: the gain is taken times the weighted share of its plausible
  models in which the hole meets its target (its hit fraction, over the drilling deviation
  where the run forecast one), and a miss, logging ground beside the target, leaves the weights
  and the chances of a deposit as they are. Where they carry types (``crossing_value_by_type``),
  the hole meets the target with its true type's share: a crossing reads the evidence, its log
  of mineralisation and that it crossed, a miss reads that it missed, and both update the
  weights over the types. The shares are frequencies over the stated plausible models, not
  probabilities of mineralisation.

- **What would change the decision.** A hole is worth nothing to a decision no result can
  change, and under a fixed minimum value that is every target whose value after a mineralised
  log stays below the minimum. Beside the value, each target records how much likelier a
  deposit would have to be for a mineralised log alone to turn its decision to a go
  (``_flip``): every type's chance of a deposit multiplied by one factor, each held at one at
  most, as a higher base rate moves them. Its chance of a deposit and its mean value at that
  factor are what a reader can set against the target's own and against the other base rate.

Nothing here invents a tonnage or a grade: the values are the deposit-value run's, drawn from
the published grade-tonnage models of each type.
"""

from __future__ import annotations

import math
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

from mining_pipeline.core.economics.deposit_value import Decision

__all__ = [
    "CLASSES",
    "FLIP_STEPS",
    "HOLE_PARTITIONS",
    "CrossingResults",
    "MineralisedLog",
    "TargetEconomics",
    "VALUE_OF_INFORMATION_MEANING",
    "VALUE_STATUSES",
    "classify",
    "crossing_results",
    "crossing_value_by_type",
    "decision_gains",
    "hole_readings",
    "information_value",
    "judged_hole",
    "new_readings",
    "reading_likelihoods",
    "tested_targets",
    "value_status",
    "worth_drilling",
]

#: The classes a candidate hole falls in, in the order they are ranked.
CLASSES = ("resource", "exploration", "not worth drilling")
#: Why a hole or a body trench has its class (``value_status``), as the tables, facts and
#: summary say it. The classes keep the owner's strict rule, that nothing is drilled that is not
#: shown worth its cost; the status keeps apart what the class puts together (audit ECO-06,
#: 14 December 2026): a nought by design, where nothing the hole tests is valued and what it
#: would tell is outside the economic model, from a valuation of a target that came out at
#: nought or below the cost.
VALUE_STATUSES = {
    "go target": "it tests a target the deposit-value run decides as a go",
    "above cost": "the value of what it would tell about a valued target exceeds its cost",
    "opens plan": "it is the first hole of a contingent plan whose value exceeds its cost",
    "below cost": "the value of what it would tell about a valued target is above nought but "
    "not above its cost, or below nought where the probability floor would turn a go away",
    "changes no decision": "no result it could log changes the go rule's decision on the valued "
    "targets it tests, so what it would tell is worth nought to that decision",
    "no cost": "no cost is declared, so what it would tell is not set against one",
    "no valued target": "it tests no target the deposit-value run values, so what it would tell "
    "is not measured: its value of information is nought by design, not by a valuation, and "
    "says nothing of what it could find outside the economic model",
    "continuity": "a further trench along a body its first trench already crosses, credited with "
    "nothing here",
}
#: What a value of information is, as the facts and the pages state it (audit ECO-05,
#: 14 December 2026).
VALUE_OF_INFORMATION_MEANING = (
    "Every value of information here is a score of the go rule under the model's own drawn "
    "results, in scenario dollars, conditional on the catalogue's drafted likelihoods, the "
    "licence's priors, the deposit-value run's values and the two chances of a mineralised log: "
    "the mean over the drawn results of what the rule's decision after a result pays less what "
    "its decision now pays, both read at the target's value as the family-weighted update "
    "leaves it. That update counts the suites and systems of one family as a share of one "
    "reading while the results are drawn with each read whole, so where a result changes the "
    "decision its payoff is not the target's expected value given that result under the model "
    "that drew it: the score is exactly nought where no decision changes, but it is not the "
    "expected payoff of following the rule even within the model, and it is not a forecast of "
    "money the company would gain. It ranks holes against each other and against their cost "
    "under the stated scenario."
)
#: The two logs a crossing hole reads of whether its target is mineralised, in the order of
#: ``MineralisedLog.ratios``.
LOGS = ("mineralised", "unmineralised")

#: The levels a hole that logs no intrusive rock cannot tell apart: its distance along the hole
#: to intrusive core can only overstate the distance to the intrusion (``drilling.deposit-check``
#: reads such metres as proximal, distal or remote).
HOLE_PARTITIONS: dict[str, tuple[str, ...]] = {"intrusion_proximity": ("inside",)}


def hole_readings(compiled) -> dict[str, tuple[tuple[str, ...], ...]]:
    """Each kind of evidence a drilled hole shows, with the sets of levels it can tell apart:
    every kind the licence's models score except those ``drilling.deposit-check`` finds no hole
    showing (``evidence_contract.HOLE_UNSEEN``) and the rock chips, which are not core. The logged
    magnetite and sulphides show their present levels or rule them out (``HOLE_PRESENT``),
    a hole is inside intrusive rock or not, and every other kind is read level by level."""

    from mining_pipeline.core.interpretation.evidence_contract import HOLE_PRESENT, HOLE_UNSEEN

    unseen = {*HOLE_UNSEEN, "rock_geochemistry"}
    split = {**HOLE_PRESENT, **HOLE_PARTITIONS}
    found: dict[str, tuple[tuple[str, ...], ...]] = {}
    for name in compiled.model.likelihoods:
        kind = name.split(":", 1)[0]
        if kind in unseen:
            continue
        levels = tuple(compiled.model.levels[name])
        if kind in split:
            shown = tuple(split[kind])
            found[name] = (shown, tuple(level for level in levels if level not in shown))
        else:
            found[name] = tuple((level,) for level in levels)
    return found


@dataclass(frozen=True)
class MineralisedLog:
    """How a hole that crosses a target logs whether the target is mineralised: an intersection
    of at least the minimum target length at the follow-up level, logged with the chance
    ``given_deposit`` where the target holds a deposit of the type that explains it and
    ``given_no_deposit`` where it holds none. Where the two are equal the log says nothing about
    a deposit, and every value is what it is without it."""

    given_deposit: float
    given_no_deposit: float

    def __post_init__(self) -> None:
        if not 0.0 <= self.given_deposit <= 1.0:
            raise ValueError("the chance of a mineralised log given a deposit must lie in [0, 1]")
        if not 0.0 < self.given_no_deposit < 1.0:
            raise ValueError(
                "the chance of a mineralised log given no deposit must lie strictly between 0 "
                "and 1: a target without a deposit can log either way"
            )

    @property
    def ratios(self) -> tuple[float, float]:
        """How many times likelier each log, mineralised and then not, is where the target
        holds a deposit than where it holds none."""

        return (
            self.given_deposit / self.given_no_deposit,
            (1.0 - self.given_deposit) / (1.0 - self.given_no_deposit),
        )

    def chance(self, held: np.ndarray) -> np.ndarray:
        """The chance of a mineralised log under each type whose chance of a deposit is
        ``held``."""

        return held * self.given_deposit + (1.0 - held) * self.given_no_deposit


@dataclass(frozen=True)
class TargetEconomics:
    """One valued target of a deposit-value run: each type's relative weight, the mean value of a
    deposit of the type at this target (USD; zero for a type worth nothing or not valued) and the
    share of its draws that pay, which types are not valued, and the run's decision.

    ``observed`` names the evidence its deposit-hypotheses run observed at it, which its weights
    therefore hold, and ``selected`` the kind of evidence a body was drawn for with the levels
    that implies (``deposit_sources.SELECTED_BY``; empty for an area). ``existence`` is each
    type's chance of holding a deposit at the target given that it explains it
    (``deposit_value.existence_given_type``, at one base rate); a type it does not name holds a
    full deposit, as the conditional value counts it."""

    key: str
    kind: str
    weights: Mapping[str, float]
    value_given_type: Mapping[str, float]
    paying_given_type: Mapping[str, float]
    not_valued: frozenset[str]
    decision: str
    observed: frozenset[str]
    selected: Mapping[str, tuple[str, ...]]
    existence: Mapping[str, float] = field(default_factory=dict)

    def row(
        self, weights: np.ndarray, keys: Sequence[str], scale: np.ndarray | None = None
    ) -> dict[str, np.ndarray]:
        """The target's value with the chance of a deposit, its lower probability of being
        economic and the weight of the types not valued under ``weights`` (one row of relative
        weights per result, over ``keys``), as ``deposit_value.target_value`` computes them and
        ``deposit_value.decision_row`` hands them to the go rule. ``scale`` multiplies each
        type's chance of a deposit, as a result moves it (one factor per type over ``keys``, or
        one row of them per result); the lower P(economic) reads the mix of types alone."""

        value = np.array(
            [self.value_given_type.get(key, 0.0) * self.existence.get(key, 1.0) for key in keys]
        )
        paying = np.array([self.paying_given_type.get(key, 0.0) for key in keys])
        open_ = np.array([key in self.not_valued for key in keys], dtype=float)
        held = weights if scale is None else weights * scale
        return {
            "value_mean_usd": held @ value,
            "p_economic_low": weights @ paying,
            "weight_not_valued": weights @ open_,
        }

    def deposit_chances(self, keys: Sequence[str]) -> np.ndarray:
        """Each type's chance of holding a deposit at the target given that it explains it,
        over ``keys``: none for a worthless type (neither valued nor not valued: it has no
        commodities), else its ``existence``, a whole deposit for a type it does not name."""

        return np.array(
            [
                float(self.existence.get(key, 1.0))
                if key in self.value_given_type or key in self.not_valued
                else 0.0
                for key in keys
            ]
        )


def new_readings(compiled, target: TargetEconomics) -> dict[str, tuple[tuple[str, ...], ...]]:
    """The readings of a hole (``hole_readings``) that ``target``'s relative weights do not
    already hold, each with the sets of levels the hole can still tell apart.

    Left out are a kind the target's deposit-hypotheses run observed, and every member of a
    family (the suites, the systems) of which it observed one: the members of a family count
    together as one kind of evidence (``evidence_contract.weights``), which the weights
    then hold. Of the kind a body was drawn for, a hole can tell apart only the levels inside
    the body's selection; where they fall in one set, as the logged magnetite of a magnetic
    body does, the hole says nothing the selection did not, and the kind is left out. A kind
    scored given another the hole also reads (``model.conditionals``: its logged intrusive rock
    is its host rock read again, ``inside`` exactly where the host is intrusive) adds nothing to
    that reading and is left out too."""

    families = {name.split(":", 1)[0] for name in target.observed if ":" in name}
    readings = hole_readings(compiled)
    found: dict[str, tuple[tuple[str, ...], ...]] = {}
    for name, sets in readings.items():
        kind = name.split(":", 1)[0]
        if name in target.observed or (":" in name and kind in families):
            continue
        link = compiled.model.conditionals.get(name)
        if link is not None and link.given in readings and link.given not in target.observed:
            continue
        selection = target.selected.get(kind)
        if selection is not None:
            sets = tuple(
                kept for levels in sets if (kept := tuple(v for v in levels if v in selection))
            )
            if len(sets) < 2:
                continue
        found[name] = sets
    return found


def reading_likelihoods(
    compiled, name: str, sets: Sequence[Sequence[str]], given: Sequence[str] | None = None
) -> np.ndarray:
    """The probability of each of ``sets`` (the level sets a hole tells apart of the evidence
    ``name``) under each model, one row per model in the order of ``compiled.model.keys``: the
    catalogue's row summed over the set. Where the target was drawn for the levels ``given``,
    it is the probability among those levels, as the scorer conditions an observation on its
    selection (``deposit_hypotheses.posterior``); a model that never yields a target drawn
    that way gives every set nothing."""

    from mining_pipeline.core.interpretation.deposit_hypotheses import marginal_row

    keys = compiled.model.keys
    # A conditioned kind read without its conditioning kind takes the row the link implies.
    rows = {key: marginal_row(compiled.model, name, key) for key in keys}
    table = np.array([[sum(rows[key][level] for level in s) for s in sets] for key in keys])
    if given is None:
        return table
    selected = np.array([[sum(rows[key][level] for level in given)] for key in keys])
    return np.divide(table, selected, out=np.zeros_like(table), where=selected > 0)


def decision_gains(
    rule: Decision, now: Mapping[str, Any], after: Mapping[str, np.ndarray]
) -> np.ndarray:
    """What each result of a crossing hole is worth to the decision on its target (USD): the
    payoff of ``rule``'s decision after the result less the payoff of its decision now, where a
    go pays the target's value less the rule's minimum value and anything else pays nothing.
    ``now`` and ``after`` are the target's rows (``TargetEconomics.row``) before the results and
    after each of them.

    Both payoffs are taken at the value the result leaves, so a target whose decision no result
    changes gains exactly nothing, whatever the drift of the family-weighted update. Where a
    result changes the decision, the payoff after it is that same family-weighted value, which
    is not the target's expected value given the result under the model that drew it, so the
    drift does enter those gains (:data:`VALUE_OF_INFORMATION_MEANING`). A gain is below zero
    only where the floor on P(economic) alone turns a go target away, its value after the result
    still above the minimum."""

    value = np.asarray(after["value_mean_usd"], dtype=float)
    margin = value - rule.minimum_value_usd
    go_now = rule.is_go(now["p_economic_low"], now["value_mean_usd"])
    go_after = rule.is_go(after["p_economic_low"], value)
    return np.where(go_after, margin, 0.0) - np.where(go_now, margin, 0.0)


@dataclass(frozen=True)
class CrossingResults:
    """The drawn results of a hole crossing one target: the licence's model ``keys``, the
    target's relative weights over them (``prior``), the evidence the hole reads (``readings``,
    from ``new_readings``), each draw's true type (``truth``, indexing ``keys``) and its
    log-score under every type (``score``, draws by types): the log prior plus each reading's
    family-weighted log likelihood, as the scorer adds them. ``log`` is how the hole logs
    whether the target is mineralised, and ``logged`` the log drawn with each result, which
    only the spread of the values after a result reads: every value takes both logs by their
    chances."""

    keys: tuple[str, ...]
    prior: np.ndarray
    readings: Mapping[str, tuple[tuple[str, ...], ...]]
    truth: np.ndarray
    score: np.ndarray
    log: MineralisedLog
    logged: np.ndarray

    @property
    def draws(self) -> int:
        return len(self.truth)


def crossing_results(
    compiled, target: TargetEconomics, *, draws: int, seed: int, log: MineralisedLog
) -> CrossingResults:
    """``draws`` results of a hole crossing ``target``, drawn from a generator seeded by
    ``seed`` and the target's key, so a target's results do not depend on which others are
    valued beside it: a type by the target's relative weight, then a level of each reading from
    that type's row (``reading_likelihoods``), then the log of mineralisation by its chance
    under the type (``MineralisedLog.chance``), drawn last so that the draws before it are the
    same whatever ``log`` is."""

    from mining_pipeline.core.interpretation import evidence_contract

    keys = list(compiled.model.keys)
    prior = np.array([float(target.weights.get(key, 0.0)) for key in keys])
    if prior.sum() <= 0:
        raise ValueError(f"{target.key} gives no relative weight to any of the licence's models")
    prior = prior / prior.sum()
    readings = new_readings(compiled, target)
    # A hole not yet drilled has no support to temper its readings by: each counts whole, its
    # family's members sharing one weight as the scorer shares them.
    weights = evidence_contract.weights(
        compiled,
        {name: evidence_contract.Observation(sets[0], "") for name, sets in readings.items()},
    )
    rng = np.random.default_rng([int(seed), zlib.crc32(target.key.encode("utf-8"))])
    truth = rng.choice(len(keys), size=int(draws), p=prior)
    with np.errstate(divide="ignore"):
        score = np.tile(np.log(prior), (int(draws), 1))
        for name, sets in readings.items():
            given = target.selected.get(name.split(":", 1)[0])
            table = reading_likelihoods(compiled, name, sets, given)
            cumulative = np.cumsum(table[truth], axis=1)
            pick = rng.random(int(draws))[:, None] * cumulative[:, -1:]
            shown = np.minimum((pick > cumulative).sum(axis=1), len(sets) - 1)
            score += weights.get(name, 1.0) * np.log(table[:, shown].T)
    chance = log.chance(target.deposit_chances(keys))
    logged = rng.random(int(draws)) < chance[truth]
    return CrossingResults(tuple(keys), prior, readings, truth, score, log, logged)


def _weights_from(score: np.ndarray) -> np.ndarray:
    """Each row of log-scores as weights summing to one."""

    score = score - score.max(axis=1, keepdims=True)
    updated = np.exp(score)
    return updated / updated.sum(axis=1, keepdims=True)


@dataclass(frozen=True)
class _Log:
    """One log of whether a crossed target is mineralised, as it updates the target: its chance
    under each type (``chance``), the log-score it adds to each type's weight (``added``) and
    the factor by which it multiplies each type's chance of a deposit (``scale``).

    With ``h`` a type's chance of a deposit and ``r`` the log's likelihood ratio, deposit
    against none (``MineralisedLog.ratios``), the log is ``1 + h (r - 1)`` times as likely
    under the type as where no deposit lies there, and leaves the type's chance at
    ``h r / (1 + h (r - 1))``. Written relative to no deposit, a log that tells nothing
    (``r`` one) adds exactly nothing and scales by exactly one, so every value after it is
    the value without it to the last digit."""

    chance: np.ndarray
    added: np.ndarray
    scale: np.ndarray


def _logs(results: CrossingResults, target: TargetEconomics) -> tuple[_Log, _Log]:
    """The two logs a crossing hole can read of ``target``, mineralised and then not."""

    held = target.deposit_chances(results.keys)
    log = results.log
    mineralised = log.chance(held)
    found = []
    for ratio, chance in zip(log.ratios, (mineralised, 1.0 - mineralised), strict=True):
        moved = held * (ratio - 1.0)
        relative = 1.0 + moved
        with np.errstate(divide="ignore"):
            added = np.log1p(moved)
        scale = np.divide(ratio, relative, out=np.zeros_like(relative), where=relative > 0)
        found.append(_Log(chance, added, scale))
    return found[0], found[1]


def _expected(chance: np.ndarray, mineralised: np.ndarray, unmineralised: np.ndarray):
    """The mean over the two logs of what follows each, ``chance`` that of the mineralised
    one. Written as a step from the unmineralised log so that where both logs leave the same
    thing, it is that thing exactly."""

    return unmineralised + chance * (mineralised - unmineralised)


def _log_alone(results: CrossingResults, target: TargetEconomics) -> dict[str, float]:
    """What the log of mineralisation alone would do to ``target``, read without the hole's
    other evidence: the target's chance of holding a deposit now, the chance that a crossing
    hole logs it mineralised, and the chance of a deposit and the mean value after each log."""

    keys, prior = list(results.keys), results.prior
    held = target.deposit_chances(keys)
    with np.errstate(divide="ignore"):
        score = np.log(prior)[None, :]
    found = {
        "p_deposit_now": float(prior @ held),
        "p_mineralised_log": float(prior @ results.log.chance(held)),
    }
    for name, step in zip(LOGS, _logs(results, target), strict=True):
        with np.errstate(divide="ignore", invalid="ignore"):
            weights = np.nan_to_num(_weights_from(score + step.added[None, :]))
        found[f"p_deposit_after_{name}_log"] = float(((weights * step.scale) @ held)[0])
        found[f"value_mean_after_{name}_log_usd"] = float(
            target.row(weights, keys, step.scale)["value_mean_usd"][0]
        )
    return found


#: How finely :func:`_flip` looks for the factor at which a mineralised log turns a decision
#: to a go: on this many steps spaced evenly in its logarithm before the step is halved down.
FLIP_STEPS = 256


def _go_after_mineralised(results: CrossingResults, target: TargetEconomics, rule: Decision):
    """Whether the go rule decides ``target`` a go after a mineralised log alone."""

    keys, prior = list(results.keys), results.prior
    step = _logs(results, target)[0]
    with np.errstate(divide="ignore", invalid="ignore"):
        weights = np.nan_to_num(_weights_from(np.log(prior)[None, :] + step.added[None, :]))
    after = target.row(weights, keys, step.scale)
    return bool(rule.is_go(after["p_economic_low"][0], after["value_mean_usd"][0]))


def _flip(results: CrossingResults, target: TargetEconomics, rule: Decision) -> dict[str, Any]:
    """The least factor on every type's chance of a deposit (each held at one at most) at which
    a mineralised log alone turns the decision on ``target`` to a go, with the target's chance
    of a deposit and mean value at that factor: one where the log already does; none where the
    target is a go now or no factor does (its P(economic) after the log below the go floor, or
    no type with a chance to raise). The value after the log rises with the factor, but its
    P(economic) moves with the weights the log shifts, so the factor is looked for on a ladder
    (``FLIP_STEPS``) and the step that first turns it is halved down."""

    keys, prior = list(results.keys), results.prior
    held = target.deposit_chances(keys)
    none = {"flip_scale": None, "flip_p_deposit_now": None, "flip_value_mean_now_usd": None}
    before = target.row(prior[None, :], keys)
    raised = held[held > 0]
    if bool(rule.is_go(before["p_economic_low"][0], before["value_mean_usd"][0])) or not len(
        raised
    ):
        return none
    chances = np.asarray([float(target.existence.get(key, 1.0)) for key in keys])

    def scaled(factor: float) -> TargetEconomics:
        moved = np.minimum(chances * factor, 1.0)
        return replace(target, existence=dict(zip(keys, moved.tolist(), strict=True)))

    def turns(factor: float) -> bool:
        return _go_after_mineralised(results, scaled(factor), rule)

    found = 1.0
    if not turns(1.0):
        top = float(1.0 / raised.min())
        ladder = np.geomspace(1.0, top, FLIP_STEPS) if top > 1.0 else np.ones(1)
        first = next((k for k, factor in enumerate(ladder) if turns(float(factor))), None)
        if first is None:
            return none
        low, high = float(ladder[first - 1]), float(ladder[first])
        for _ in range(40):
            middle = math.sqrt(low * high)
            low, high = (low, middle) if turns(middle) else (middle, high)
        found = high
    at = scaled(found)
    return {
        "flip_scale": found,
        "flip_p_deposit_now": float(prior @ at.deposit_chances(keys)),
        "flip_value_mean_now_usd": float(at.row(prior[None, :], keys)["value_mean_usd"][0]),
    }


@dataclass(frozen=True)
class _Outcome:
    """What one result's draws leave after one log of mineralisation: the weights, the target's
    row, the gain and whether the rule then says go."""

    weights: np.ndarray
    after: dict[str, np.ndarray]
    gain: np.ndarray
    go: np.ndarray


def _outcome(target, rule, before, keys, weights, scale) -> _Outcome:
    after = target.row(weights, keys, scale)
    return _Outcome(
        weights,
        after,
        decision_gains(rule, before, after),
        rule.is_go(after["p_economic_low"], after["value_mean_usd"]),
    )


def information_value(
    compiled,
    target: TargetEconomics,
    rule: Decision,
    *,
    draws: int,
    seed: int,
    log: MineralisedLog,
    results: CrossingResults | None = None,
) -> dict[str, Any]:
    """The value of a crossing hole's information about ``target`` (USD; below zero where the
    payoff the floor on P(economic) turns away outweighs the rest), with the part of it the
    floor turns away, how often its result would change the decision, the spread of the value
    after it, the evidence the hole reads, how far the family-weighted update drifts from an
    exact one and what its log of mineralisation alone would do (``_log_alone``).

    ``compiled`` is the licence's compiled hypotheses (the catalogue's rows and levels),
    ``rule`` the deposit-value run's go rule and ``log`` how a crossing hole logs whether the
    target is mineralised. The results are those of ``crossing_results``, drawn here unless
    they are given. Each draw's gain is the gain after a mineralised log times that log's
    chance under the draw's type plus the gain after an unmineralised one times the rest.
    """

    if results is None:
        results = crossing_results(compiled, target, draws=draws, seed=seed, log=log)
    keys, prior = list(results.keys), results.prior
    before = target.row(prior[None, :], keys)
    value_now = float(before["value_mean_usd"][0])
    go_now = bool(rule.is_go(before["p_economic_low"][0], value_now))
    steps = _logs(results, target)
    mineralised, unmineralised = (
        _outcome(
            target,
            rule,
            before,
            keys,
            _weights_from(results.score + step.added[None, :]),
            step.scale,
        )
        for step in steps
    )
    chance = steps[0].chance[results.truth]
    gain = _expected(chance, mineralised.gain, unmineralised.gain)
    lost = _expected(
        chance, np.maximum(-mineralised.gain, 0.0), np.maximum(-unmineralised.gain, 0.0)
    )
    changed = _expected(
        chance,
        (mineralised.go != go_now).astype(float),
        (unmineralised.go != go_now).astype(float),
    )
    updated = _expected(chance[:, None], mineralised.weights, unmineralised.weights)
    value = np.where(
        results.logged,
        mineralised.after["value_mean_usd"],
        unmineralised.after["value_mean_usd"],
    )
    return {
        "value_of_information_given_crossing_usd": float(gain.mean()),
        "value_of_information_se_usd": float(gain.std(ddof=1) / math.sqrt(len(gain))),
        "payoff_lost_to_floor_usd": float(lost.mean()),
        "share_changing_decision": float(changed.mean()),
        "held_back_by_probability_floor_alone": value_now >= rule.minimum_value_usd and not go_now,
        "value_mean_now_usd": value_now,
        "value_mean_after_p10_usd": float(np.quantile(value, 0.1)),
        "value_mean_after_p50_usd": float(np.quantile(value, 0.5)),
        "value_mean_after_p90_usd": float(np.quantile(value, 0.9)),
        "largest_weight_drift": float(np.abs(updated.mean(axis=0) - prior).max()),
        **_log_alone(results, target),
        **_flip(results, target, rule),
        "kinds_read": len(results.readings),
        "evidence_read": "; ".join(results.readings),
        "draws": results.draws,
    }


def crossing_value_by_type(
    results: CrossingResults,
    target: TargetEconomics,
    rule: Decision,
    shares: Mapping[str, float],
) -> dict[str, Any]:
    """The value of a hole's information about ``target`` (USD) where whether it meets its
    target depends on the deposit type: ``shares`` gives, for every type the target weighs, the
    share of the drill calculation's realisations of that type in which the hole meets it.

    In each drawn result the true type is drawn by the target's relative weight; the hole meets
    the target with that type's share, and then reads the evidence and its log of
    mineralisation as a crossing hole does, or misses it and reads only that it missed. The
    weights after a crossing are updated by the readings, the log and the share of each type
    (``share_t``), after a miss by ``1 - share_t`` alone, which leaves every chance of a deposit
    as it is: a hole beside the target does not log it. Each draw's gain is its crossing
    result's gain (both logs by their chances, as ``information_value`` takes them) times its
    true type's share plus the miss's gain times the rest, the expectation over whether it meets
    the target taken exactly rather than drawn, so where every type shares one share the value
    is that share times the value given crossing on the same draws. Gains are
    ``decision_gains``': the payoff of the rule's decision after the result less its payoff now.
    """

    keys = list(results.keys)
    unknown = sorted(
        key for key in keys if results.prior[keys.index(key)] > 0 and key not in shares
    )
    if unknown:
        raise ValueError(f"{target.key}: no crossing share is given for the types {unknown}")
    share = np.array([float(shares.get(key, 0.0)) for key in keys])
    if not np.isfinite(share).all() or (share < 0).any() or (share > 1).any():
        raise ValueError(f"{target.key}: crossing shares must lie between 0 and 1")
    before = target.row(results.prior[None, :], keys)
    value_now = float(before["value_mean_usd"][0])
    go_now = bool(rule.is_go(before["p_economic_low"][0], value_now))
    steps = _logs(results, target)
    outcomes = []
    for step in steps:
        # A draw whose every type is ruled out by a share of nothing cannot have met the target:
        # its weights after a crossing are undefined, and its crossing counts for nothing below.
        with np.errstate(divide="ignore", invalid="ignore"):
            crossed = np.nan_to_num(
                _weights_from(results.score + np.log(share)[None, :] + step.added[None, :])
            )
        outcomes.append(_outcome(target, rule, before, keys, crossed, step.scale))
    with np.errstate(divide="ignore"):
        missed_score = np.log(results.prior) + np.log1p(-share)
    crossing = float(results.prior @ share)
    met = share[results.truth]
    chance = steps[0].chance[results.truth]
    mineralised, unmineralised = outcomes
    gain_met = np.where(met > 0, _expected(chance, mineralised.gain, unmineralised.gain), 0.0)
    lost_met = np.where(
        met > 0,
        _expected(chance, np.maximum(-mineralised.gain, 0.0), np.maximum(-unmineralised.gain, 0.0)),
        0.0,
    )
    changed_met = _expected(
        chance,
        (mineralised.go != go_now).astype(float),
        (unmineralised.go != go_now).astype(float),
    )
    crossed = _expected(chance[:, None], mineralised.weights, unmineralised.weights)
    value_met = np.where(
        results.logged,
        mineralised.after["value_mean_usd"],
        unmineralised.after["value_mean_usd"],
    )
    if np.isfinite(missed_score).any():
        missed = _weights_from(missed_score[None, :])
        after_miss = target.row(missed, keys)
        gain_missed = float(decision_gains(rule, before, after_miss)[0])
        value_missed = float(after_miss["value_mean_usd"][0])
        go_missed = bool(rule.is_go(after_miss["p_economic_low"][0], value_missed))
    else:
        # Every type meets the target in every realisation: a miss cannot happen.
        missed = results.prior[None, :]
        gain_missed, go_missed, value_missed = 0.0, go_now, value_now
    gain = met * gain_met + (1.0 - met) * gain_missed
    lost = met * lost_met + (1.0 - met) * max(-gain_missed, 0.0)
    changed = met * changed_met + (1.0 - met) * (go_missed != go_now)
    drift = (met[:, None] * crossed + (1.0 - met)[:, None] * missed).mean(axis=0)
    values = np.concatenate([value_met, [value_missed]])
    masses = np.concatenate([met, [float((1.0 - met).sum())]])
    return {
        "value_of_information_usd": float(gain.mean()),
        "value_of_information_se_usd": float(gain.std(ddof=1) / math.sqrt(len(gain))),
        "payoff_lost_to_floor_usd": float(lost.mean()),
        "share_changing_decision": float(changed.mean()),
        "crossing_share_over_types": crossing,
        "value_of_information_on_miss_usd": gain_missed,
        "value_mean_after_miss_usd": value_missed,
        "value_mean_after_p10_usd": _weighted_quantile(values, masses, 0.1),
        "value_mean_after_p50_usd": _weighted_quantile(values, masses, 0.5),
        "value_mean_after_p90_usd": _weighted_quantile(values, masses, 0.9),
        "largest_weight_drift": float(np.abs(drift - results.prior).max()),
    }


def _weighted_quantile(values: np.ndarray, masses: np.ndarray, q: float) -> float:
    order = np.argsort(values, kind="stable")
    cumulative = np.cumsum(masses[order])
    if cumulative[-1] <= 0:
        return math.nan
    return float(values[order][np.searchsorted(cumulative / cumulative[-1], q)])


def tested_targets(
    holes, areas, bodies, cells=None, *, step_m: float = 2.0
) -> tuple[dict[str, list[tuple[str, str]]], Any]:
    """The targets each hole tests, as ``(kind, name)``: the area holding the middle of its
    predicted target interval, and every body that interval passes through, read as
    ``drilling.deposit-check`` reads a drilled hole against bodies
    (``crossings.body_crossings``): through the body's own ``cells`` (the deposit-hypotheses
    run's body cells), and only for a body that records none through the prism of its plan
    footprint between its top and base below the collar. Returns the targets and the stretches
    of each interval inside a body, with how each was read.

    ``holes`` gives each hole's ``hole_id``, collar ``easting``, ``northing`` and ``rl_m``,
    ``azimuth_deg``, ``dip_deg`` (negative down) and the interval's ``entry_m`` and ``exit_m``
    along the planned path; a hole without a finite interval tests nothing.
    """

    import pandas as pd
    import shapely

    from mining_pipeline.core.drilling.crossings import (
        CROSSING_COLUMNS,
        bodies_crossed,
        body_crossings,
        design_collars,
        hole_samples,
    )
    from mining_pipeline.core.drilling.trajectories import trace_points

    found: dict[str, list[tuple[str, str]]] = {str(hole): [] for hole in holes["hole_id"]}
    entry = pd.to_numeric(holes["entry_m"], errors="coerce").to_numpy(float)
    exit_ = pd.to_numeric(holes["exit_m"], errors="coerce").to_numpy(float)
    known = np.isfinite(entry) & np.isfinite(exit_) & (exit_ > entry)
    if not known.any():
        return found, pd.DataFrame(columns=list(CROSSING_COLUMNS))
    collars = design_collars(holes[known], ids="hole_id", lengths=exit_[known])
    ids = [str(hole) for hole in collars["hole_id"]]
    start = dict(zip(ids, entry[known], strict=True))
    middles = (entry[known] + exit_[known]) / 2.0
    columns = ("easting", "northing", "elevation_m", "azimuth_deg", "dip_deg")
    for hole, (e, n, z, azimuth, dip), middle in zip(
        ids, collars[list(columns)].to_numpy(float), middles, strict=True
    ):
        x, y, _ = trace_points((e, n, z), azimuth, dip, [middle])[0]
        point = shapely.Point(x, y)
        found[hole] += [
            ("area", name)
            for name, shape in zip(areas["target"].astype(str), areas.geometry, strict=True)
            if shape.contains(point)
        ]
    samples = hole_samples(collars, step_m)
    samples = samples[samples["to_m"] > samples["hole_id"].map(start)]
    ground = dict(zip(ids, collars["elevation_m"].to_numpy(float), strict=True))
    crossings = body_crossings(samples, ground, bodies, cells)
    for hole, names in bodies_crossed(crossings).items():
        found[hole] += [("body", name) for name in names]
    return found, crossings


def classify(
    tests_go: bool, value_of_information_usd: float, cost_usd: float, *, opens_plan: bool = False
) -> str:
    """A hole testing a target that is a go is a resource hole; otherwise an exploration hole
    where what it would learn is worth more than it costs, or where it is the first hole of a
    contingent plan that drills it (``opens_plan``: the plan's value, which counts what its
    result lets the next hole be chosen for, exceeds its cost), and not worth drilling where
    neither."""

    if tests_go:
        return CLASSES[0]
    return CLASSES[1] if value_of_information_usd > cost_usd or opens_plan else CLASSES[2]


def value_status(
    tests_go: bool,
    value_of_information_usd: float,
    cost_usd: float,
    *,
    valued: bool = True,
    opens_plan: bool = False,
) -> str:
    """Why a hole or a body trench has its class (:data:`VALUE_STATUSES`). ``valued`` is
    whether it tests a target the deposit-value run values: where it tests none its value of
    information is nought because nothing was measured, which the class alone does not tell
    from a valuation that came out below the cost."""

    if tests_go:
        return "go target"
    if not valued:
        return "no valued target"
    if math.isfinite(cost_usd) and value_of_information_usd > cost_usd:
        return "above cost"
    if opens_plan:
        return "opens plan"
    if not math.isfinite(cost_usd):
        return "no cost" if value_of_information_usd > 0 else "changes no decision"
    return "changes no decision" if value_of_information_usd == 0 else "below cost"


def judged_hole(
    tests_go: bool,
    value_of_information_usd: float,
    cost_usd: float,
    *,
    valued: bool = True,
    opens_plan: bool = False,
) -> dict[str, str]:
    """A hole's class (:func:`classify`) and why it has it (:func:`value_status`)."""

    return {
        "hole_class": classify(tests_go, value_of_information_usd, cost_usd, opens_plan=opens_plan),
        "value_status": value_status(
            tests_go, value_of_information_usd, cost_usd, valued=valued, opens_plan=opens_plan
        ),
    }


def worth_drilling(values, run_id: str, holes, options):
    """The drill package's programme ``holes`` and Pareto-optimal ``options`` (each with its
    ``design_id``) less those the hole-value table ``values`` classes as not worth drilling, each
    with its row of that table under ``value``; refused where no hole of the programme is left,
    since a package's design pages are its programme's."""

    rows = {
        str(row["design_id"]): row
        for row in values.to_dict("records")
        if row["hole_class"] != CLASSES[2]
    }

    def kept(frame):
        if not len(frame):
            return frame
        frame = frame[frame["design_id"].astype(str).isin(rows)]
        return frame.assign(value=[rows[str(d)] for d in frame["design_id"]])

    holes, options = kept(holes), kept(options)
    if not len(holes):
        raise ValueError(
            f"no programme hole of {run_id} is a resource or exploration hole by its hole values"
            + (f"; the designs worth drilling are {sorted(rows)}" if rows else "")
        )
    return holes, options
