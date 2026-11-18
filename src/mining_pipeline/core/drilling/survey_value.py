"""How much a candidate survey would change where and whether to drill: its value of information.

A drill calculation's realisations are the plausible models of the ground; its decision is where
their persistence is decided at or above the bar in a connected volume of at least the minimum
cells. A survey reads cells (``survey_design``). What it would read is drawn per realisation
through its source's own channel, as a hole's logged bin is read through ``LoggingChannel``: a
reading supports with chance ``b + r(1 - b)`` where the realisation's target lies in its cells
and ``b`` where it does not, ``r`` being the source's reliability and ``b`` the chance its
readings support off target. A realisation whose own option of the source commits nothing
anywhere cannot show its target to the survey and reads at ``b`` throughout.

Each drawn result re-weights the realisations by Bayes' rule, as the contingent plan re-weights
them by a grouped result (``adaptive_model.result_weights``), and the decision is taken again on
the re-weighted realisations: each cell's persistence is their weighted share holding target
there, decided where the lower end of its Wilson interval reaches the bar with the realisations'
effective number (Kong, Liu and Wong 1994, the ``1 / sum w^2`` of importance weights) in place of
their count, and the volumes are outlined again. The value, averaged over the results:

- the expected information gain about the target over the ground in question (nats; Lindley
  1956), the mutual information between the realisations' targets there and the readings;
- the chance that a ground in question holds a decided target volume after the survey where it
  holds none now (it crosses the bar), or holds none where it holds one now (it falls below),
  and the spread of its most persistent cell after the survey. A survey moves a cell's
  persistence by nothing on average (the re-weighting is an exact Bayes update), so the chance
  of crossing, not the mean change, is what it buys;
- with the deposit-type link's economics on, the expected value of sample information
  (Raiffa and Schlaifer 1961; Eidsvik, Mukerji and Bhattacharjya 2015; Bratvold and Begg 2010):
  the go rule's payoff after the result less its payoff now, at the value the result leaves
  (``information_value.decision_gains``), each realisation worth its type's mean value where it
  holds the target over the ground.

Every candidate is valued on one stream of scenarios (a realisation drawn by its weight, and a
uniform number per reading), so two surveys differ by what they read and not by their draws,
and each value comes with its Monte Carlo standard error. Re-weighting cannot condition the
geology on a result: ground no realisation holds as target is never made one, as in the
contingent plan.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from mining_pipeline.core.drilling.adaptive_model import Stream, scaled
from mining_pipeline.core.drilling.information import LoggingChannel, log_likelihoods, read_logs

__all__ = [
    "Economics",
    "SurveyReading",
    "SurveyResults",
    "SurveyValuation",
    "measured_base_rate",
    "prepare_valuation",
    "survey_reading",
    "survey_results",
    "value_survey",
]


@dataclass(frozen=True)
class SurveyReading:
    """How one kind of survey reads: its source's reliability ``r``, the chance ``b`` a reading
    supports off target, which realisations can show their target to it (``visible``), and
    where each value came from (``record``)."""

    kind: str
    reliability: float
    base_rate: float
    visible: np.ndarray
    record: dict[str, Any] = field(default_factory=dict)

    @property
    def channel(self) -> LoggingChannel:
        return LoggingChannel.declared(0.0, self.base_rate, self.reliability)


def measured_base_rate(source, active) -> tuple[float | None, np.ndarray]:
    """The share of the cells ``source`` sees (commits mass for or against, on the ``active``
    cells) that its options support, weighted by the options' prior, over the options that
    commit anything; and which options commit nothing anywhere. ``None`` where none sees."""

    silent = np.zeros(len(source.options), bool)
    seen = supported = 0.0
    for option, weight in enumerate(np.asarray(source.option_weights, float)):
        target, against = source.compact(option, active)
        committed = (target > 0) | (against > 0)
        if not committed.any():
            silent[option] = True
            continue
        seen += weight * float(committed.sum())
        supported += weight * float((committed & (target > against)).sum())
    return (supported / seen if seen > 0 else None), silent


def survey_reading(
    kind: str,
    model,
    source,
    *,
    reliability: float | None,
    base_rate: float | None,
    run_reliability: float | None,
    reliability_basis: str,
) -> SurveyReading:
    """The reading of one kind of survey on the run's ``model``: ``source`` is the run's own
    source of the kind (``None`` without one), ``reliability`` and ``base_rate`` the survey
    block's declared values (``None`` takes the run's: ``run_reliability``, as the run applied
    it, and the base rate measured on the source's options)."""

    from mining_pipeline.core.interpretation.target_model import ActiveCells

    count = int(model.count)
    visible = np.ones(count, bool)
    measured = None
    silent_share = 0.0
    if source is not None:
        measured, silent = measured_base_rate(source, ActiveCells.where(model.below_ground))
        drawn = np.asarray(model.draws[source.name], int)
        visible = ~silent[drawn]
        silent_share = float(np.asarray(model.weights)[~visible].sum())
    if reliability is not None:
        r, r_how = float(reliability), "declared in designs.surveys"
    elif run_reliability is not None:
        r, r_how = float(run_reliability), reliability_basis
    else:
        raise ValueError(
            f"designs.surveys.{kind}.reliability is needed: the run has no source of this kind "
            "to take it from"
        )
    if base_rate is not None:
        b, b_how = float(base_rate), "declared in designs.surveys"
    elif measured is not None:
        b, b_how = float(measured), "measured on the run's source"
    else:
        raise ValueError(
            f"designs.surveys.{kind}.base_rate is needed: the run has no source of this kind "
            "that sees any cell to measure it on"
        )
    channel = LoggingChannel.declared(0.0, b, r)
    return SurveyReading(
        kind,
        r,
        b,
        visible,
        {
            "source": None if source is None else source.name,
            "reliability": r,
            "reliability_from": r_how,
            "base_rate": b,
            "base_rate_from": b_how,
            "measured_base_rate": measured,
            "on_target": channel.on_target,
            "off_target": channel.off_target,
            "realisations_that_cannot_show_their_target": silent_share,
        },
    )


@dataclass(frozen=True)
class Economics:
    """Each realisation's worth over the ground (USD), its chance of paying and its weight not
    valued, and the go rule (``deposit_value.Decision``), as ``adaptive_model.ValueReward``
    holds them."""

    value_usd: np.ndarray
    paying: np.ndarray
    not_valued: np.ndarray
    rule: Any

    def row(self, weights) -> dict[str, Any]:
        return {
            "value_mean_usd": weights @ self.value_usd,
            "p_economic_low": weights @ self.paying,
            "weight_not_valued": weights @ self.not_valued,
        }


@dataclass
class SurveyValuation:
    """What every candidate is valued against: the realisations' weights and targets on the
    cells the decision is taken over again (``cells``), those cells' 26-neighbourhood, the
    grounds in question on them and whether each holds a decided volume now, the groups the
    information is about, the stream of scenarios and the economics."""

    weights: np.ndarray
    cells: np.ndarray
    targets: np.ndarray
    adjacency: Any
    bar: float
    minimum_cells: int
    rule: Any
    focus_ids: list[str]
    grounds: np.ndarray
    cores: list[np.ndarray]
    held_now: np.ndarray
    peak_now: np.ndarray
    groups: np.ndarray
    realisation: np.ndarray
    uniform: np.ndarray
    economics: Economics | None
    record: dict[str, Any]

    @property
    def scenarios(self) -> int:
        return len(self.realisation)


def _adjacency(cells: np.ndarray, shape) -> Any:
    """The 26-neighbourhood among ``cells`` (sorted flat indices) as a sparse matrix."""

    from scipy import sparse

    i, j, k = np.unravel_index(cells, shape)
    rows, cols = [], []
    for di in (-1, 0, 1):
        for dj in (-1, 0, 1):
            for dk in (-1, 0, 1):
                if di == dj == dk == 0:
                    continue
                a, b, c = i + di, j + dj, k + dk
                inside = (a >= 0) & (a < shape[0]) & (b >= 0) & (b < shape[1]) & (c >= 0)
                inside &= c < shape[2]
                flat = np.ravel_multi_index((a[inside], b[inside], c[inside]), shape)
                at = np.searchsorted(cells, flat)
                hit = (at < len(cells)) & (cells[np.minimum(at, len(cells) - 1)] == flat)
                rows.append(np.flatnonzero(inside)[hit])
                cols.append(at[hit])
    rows_all, cols_all = np.concatenate(rows), np.concatenate(cols)
    return sparse.csr_matrix(
        (np.ones(len(rows_all), bool), (rows_all, cols_all)), shape=(len(cells), len(cells))
    )


def _held(valuation_parts, decided: np.ndarray) -> np.ndarray:
    """(rows, grounds): whether each row of ``decided`` cells holds, over each ground's cells
    cells, a 26-connected decided volume of at least the minimum cells."""

    from scipy.sparse.csgraph import connected_components

    adjacency, grounds, minimum = valuation_parts
    rows, index = np.unique(np.asarray(decided, bool), axis=0, return_inverse=True)
    held = np.zeros((len(rows), grounds.shape[1]), bool)
    for r, row in enumerate(rows):
        on = np.flatnonzero(row)
        if len(on) < minimum:
            continue
        _, labels = connected_components(adjacency[on][:, on], directed=False)
        big = np.bincount(labels)[labels] >= minimum
        if big.any():
            held[r] = grounds[on[big]].any(axis=0)
    return held[index.ravel()]


def _target_rows(model, cells: np.ndarray) -> np.ndarray:
    """(realisations, cells) booleans of the realisations' targets, read in blocks."""

    count = int(model.count)
    out = np.zeros((count, len(cells)), bool)
    if not len(cells):
        return out
    for start in range(0, count, 256):
        rows = np.arange(start, min(start + 256, count))
        out[rows] = np.asarray(model.target[rows[:, None], cells[None, :]], bool)
    return out


def prepare_valuation(
    model,
    focus,
    *,
    bar: float,
    minimum_cells: int,
    rule,
    evaluation_floor: float,
    maximum_cells: int,
    scenarios: int,
    readings: int,
    seed,
    economics: Economics | None = None,
) -> SurveyValuation:
    """The valuation every candidate of the run shares. The decision is taken again over the
    cells whose persistence reaches ``evaluation_floor`` and that connect at that level to a
    ground in question (``focus``, ``survey_design.FocusRegion``), at most ``maximum_cells``
    of them, the most persistent kept. ``readings`` is the most readings any candidate takes,
    for which the stream draws its numbers."""

    from mining_pipeline.core.interpretation.volume_stack import target_components

    shape = model.grid.shape
    persistence = np.asarray(model.persistence, float)
    below = np.asarray(model.below_ground, bool).reshape(-1)
    labels, _ = target_components(
        (below & (persistence >= evaluation_floor)).reshape(shape), minimum_cells=1
    )
    flat = labels.ravel()
    cores = np.concatenate([f.cells for f in focus]) if focus else np.empty(0, int)
    touching = np.setdiff1d(np.unique(flat[cores]), [0])
    cells = np.flatnonzero(np.isin(flat, touching))
    record: dict[str, Any] = {"evaluation_cells": int(len(cells)), "evaluation_cells_cut": 0}
    if len(cells) > maximum_cells:
        keep = np.argsort(-persistence[cells], kind="stable")[:maximum_cells]
        record["evaluation_cells_cut"] = int(len(cells) - maximum_cells)
        cells = np.sort(np.union1d(cells[keep], cores))
        record["evaluation_cells"] = int(len(cells))
    weights = np.asarray(model.weights, float)
    weights = weights / weights.sum()
    targets = _target_rows(model, cells)
    grounds = (
        np.column_stack([np.isin(cells, f.cells) for f in focus])
        if focus
        else np.zeros((len(cells), 0), bool)
    )
    positions = [np.searchsorted(cells, f.cells) for f in focus]
    adjacency = _adjacency(cells, shape)
    lower, _ = rule.bounds(persistence[cells], int(model.count))
    held_now = _held((adjacency, grounds, int(minimum_cells)), (lower >= bar)[None, :])[0]
    if len(positions):
        core_targets = targets[:, np.concatenate(positions)]
        _, groups = np.unique(core_targets, axis=0, return_inverse=True)
    else:
        groups = np.zeros(int(model.count), int)
    stream = Stream.drawn(weights, int(scenarios), max(int(readings), 1), 1, seed)
    return SurveyValuation(
        weights=weights,
        cells=cells,
        targets=targets.astype(np.float32),
        adjacency=adjacency,
        bar=float(bar),
        minimum_cells=int(minimum_cells),
        rule=rule,
        focus_ids=[f.focus_id for f in focus],
        grounds=grounds,
        cores=positions,
        held_now=held_now,
        peak_now=np.array([persistence[f.cells].max() for f in focus]),
        groups=np.asarray(groups).ravel(),
        realisation=stream.realisation,
        uniform=stream.uniform[0],
        economics=economics,
        record=record,
    )


def _flags(model, readings: list[np.ndarray], visible: np.ndarray) -> np.ndarray:
    """(realisations, readings): whether each realisation's target lies in each reading's cells
    and the realisation can show it to the survey."""

    union = np.unique(np.concatenate(readings)) if readings else np.empty(0, int)
    union = union[np.asarray(model.persistence, float)[union] > 0]
    flags = np.zeros((int(model.count), len(readings)), bool)
    if not len(union):
        return flags
    hits = _target_rows(model, union)
    for p, cells in enumerate(readings):
        at = np.searchsorted(union, cells)
        held = (at < len(union)) & (union[np.minimum(at, len(union) - 1)] == cells)
        if held.any():
            flags[:, p] = hits[:, at[held]].any(axis=1)
    return flags & np.asarray(visible, bool)[:, None]


def _share(flags: np.ndarray) -> tuple[float, float]:
    p = float(np.mean(flags))
    return p, math.sqrt(max(p * (1.0 - p), 0.0) / len(flags))


def _quantiles(values: np.ndarray) -> list[float]:
    return [float(q) for q in np.quantile(values, (0.1, 0.5, 0.9))]


@dataclass(frozen=True)
class SurveyResults:
    """What one survey reads on the valuation's scenarios: each realisation's flag per reading
    (its target there and visible), each scenario's readings (``observed``) and which of the
    distinct results it is (``which``), and per distinct result the realisations' prior weight
    times its likelihood (``joint``) and their weights after it (``after``)."""

    flags: np.ndarray
    observed: np.ndarray
    which: np.ndarray
    joint: np.ndarray
    after: np.ndarray


def survey_results(
    valuation: SurveyValuation, model, readings: list[np.ndarray], reading: SurveyReading
) -> SurveyResults:
    """The scenarios' results of the survey whose ``readings`` are read as ``reading`` says:
    each scenario's realisation's predicted readings read through the channel with the
    stream's numbers, and the realisations re-weighted by Bayes' rule with each result."""

    v = valuation
    channel = reading.channel
    flags = _flags(model, readings, reading.visible)
    patterns, index = np.unique(flags.astype(np.int64), axis=0, return_inverse=True)
    index = index.ravel()
    observed = read_logs(patterns[index[v.realisation]], v.uniform, channel, 1)
    distinct, which = np.unique(observed, axis=0, return_inverse=True)
    likelihood = scaled(log_likelihoods(distinct, patterns, channel, 1))[:, index]
    joint = likelihood * v.weights[None, :]
    after = joint / joint.sum(axis=1)[:, None]
    return SurveyResults(flags, observed, which.ravel(), joint, after)


def value_survey(
    valuation: SurveyValuation, model, readings: list[np.ndarray], reading: SurveyReading, focus_id
) -> dict[str, Any]:
    """The value of the survey whose ``readings`` (cells read as one) are read as ``reading``
    says, laid over the ground ``focus_id``: the columns of ``Survey_Options.csv`` it fills."""

    v = valuation
    channel = reading.channel
    results = survey_results(v, model, readings, reading)
    truth, which, joint, after = v.realisation, results.which, results.joint, results.after
    total = joint.sum(axis=1)
    effective = 1.0 / np.square(after).sum(axis=1)
    persistence = after.astype(np.float32) @ v.targets
    lower, _ = v.rule.bounds(persistence, effective[:, None])
    held = _held((v.adjacency, v.grounds, v.minimum_cells), lower >= v.bar)[which]
    # Each result's joint mass within each interpretation group, summed by a sparse one-hot of
    # the realisations' groups: log p(y | k) - log p(y) for the scenario's own group k.
    from scipy import sparse

    groups = v.groups
    own = groups[truth]
    member = sparse.csr_matrix(
        (np.ones(len(groups)), (np.arange(len(groups)), groups)),
        shape=(len(groups), int(groups.max()) + 1),
    )
    within = np.asarray(member.T @ joint.T).T[which, own]
    group_mass = np.bincount(groups, weights=v.weights)
    terms = np.log(within) - np.log(group_mass[own]) - np.log(total[which])
    appear = held & ~v.held_now[None, :]
    lost = ~held & v.held_now[None, :]
    changed = appear | lost
    f = v.focus_ids.index(focus_id)
    peaks = np.column_stack([persistence[:, core].max(axis=1) for core in v.cores])[which]
    changes, changes_se = _share(changed[:, f])
    regions_change, regions_change_se = _share(changed.any(axis=1))
    information = float(max(terms.mean(), 0.0))
    found: dict[str, Any] = {
        "readings": len(readings),
        "reliability": reading.reliability,
        "base_rate": reading.base_rate,
        "on_target": channel.on_target,
        "off_target": channel.off_target,
        "information_gain_nats": information,
        "information_gain_se_nats": float(np.std(terms, ddof=1) / math.sqrt(len(terms))),
        "p_focus_changes": changes,
        "p_focus_changes_se": changes_se,
        "focus_target_now": bool(v.held_now[f]),
        "p_focus_target_after": float(held[:, f].mean()),
        "focus_peak_now": float(v.peak_now[f]),
        **dict(
            zip(
                ("focus_peak_after_p10", "focus_peak_after_p50", "focus_peak_after_p90"),
                _quantiles(peaks[:, f]),
                strict=True,
            )
        ),
        "focus_peak_change_mean_abs": float(np.abs(peaks[:, f] - v.peak_now[f]).mean()),
        "p_new_region": float(appear.any(axis=1).mean()),
        "p_region_lost": float(lost.any(axis=1).mean()),
        "p_regions_change": regions_change,
        "p_regions_change_se": regions_change_se,
        "by_region": json.dumps(
            {
                name: {
                    "target_now": bool(v.held_now[k]),
                    "p_target_after": round(float(held[:, k].mean()), 4),
                    "peak_now": round(float(v.peak_now[k]), 4),
                    "peak_after_p50": round(float(np.median(peaks[:, k])), 4),
                }
                for k, name in enumerate(v.focus_ids)
            }
        ),
        "scenarios": v.scenarios,
    }
    if v.economics is not None:
        found.update(_economic_value(v, after, which))
    return found


def _economic_value(v: SurveyValuation, after: np.ndarray, which: np.ndarray) -> dict[str, Any]:
    """The expected value of sample information over the scenarios, with its standard error,
    the decision now and the share of scenarios after which the go rule decides otherwise."""

    from mining_pipeline.core.economics.information_value import decision_gains

    economics = v.economics
    assert economics is not None
    now = {key: float(value) for key, value in economics.row(v.weights).items()}
    rows = {
        "value_mean_usd": after @ economics.value_usd,
        "p_economic_low": after @ economics.paying,
        "weight_not_valued": after @ economics.not_valued,
    }
    gains = decision_gains(
        economics.rule, now, {key: values[which] for key, values in rows.items()}
    )
    decision_now = economics.rule(now)
    decisions = np.array(
        [
            economics.rule({key: float(values[d]) for key, values in rows.items()})
            for d in range(len(after))
        ]
    )
    return {
        "value_of_information_usd": float(gains.mean()),
        "value_of_information_se_usd": float(np.std(gains, ddof=1) / math.sqrt(len(gains))),
        "p_decision_changes": float(np.mean(decisions[which] != decision_now)),
        "decision_now": decision_now,
    }
