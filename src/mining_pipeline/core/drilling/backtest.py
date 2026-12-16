"""A blind back-test of a drill calculation: the order its own model would have drilled the
holes that were drilled in, and how soon that order finds what the drilling found.

Only a drilled hole has a known result, so the back-test ranks and sequences the holes that
exist rather than scoring proposed holes nobody has drilled. The holes are hidden together: one
target model built without any of them (``drill_holdout.blind_tests`` with
``holdout.blind_together``) predicts each, as if none had been drilled. Three orders of the same
holes are then compared:

- the calculation's order: every hole ranked once by its hit probability, the weighted share of
  the realisations whose target it meets along at least the designs' minimum length
  (``designs.search.minimum_target_m``), then by its expected target metres and then by the mean
  combined belief along it, which still ranks holes no realisation's target reaches;
- the re-weighted order: after each hole the realisations are re-weighted by what that hole
  logged, by Bayes' rule through the logging channel the designs read logs through
  (``information.LoggingChannel``), as the contingent plan re-weights them
  (``adaptive_model.result_weights``), and the next hole is the best of the rest by the same
  criterion;
- the order the holes were drilled in (:func:`drilled_order`).

Each order is judged by its discovery curve, the mineralised holes and metres found against the
holes drilled, and by the holes and metres it needs to reach the first mineralised hole and
half and four fifths of the mineralised metres; how well it puts mineralised holes before
barren ones is the ROC-AUC of the order (Hanley and McNeil 1982, Radiology 143, 29-36: the
chance a mineralised hole is drilled before a barren one, 0.5 for an order with no skill).
Random orders of the same holes are the reference, and the share of them that does at least as
well as an order is its permutation p-value, counted with the observed order among them
(Phipson and Smyth 2010, Statistical Applications in Genetics and Molecular Biology 9, article
39). The holes saved against the drilled order are given with an interval from resampling the
holes (a bootstrap over holes; Efron and Tibshirani 1993, An Introduction to the Bootstrap), so
that a result resting on one lucky hole shows itself.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.datasets.values import natural_key
from mining_pipeline.core.drilling.information import LoggingChannel, realised_information

__all__ = [
    "BAND",
    "MEASURES",
    "SIGNIFICANCE",
    "BacktestResult",
    "BacktestSettings",
    "DrilledHoles",
    "HolePath",
    "OUTCOMES",
    "drilled_order",
    "hole_outcomes",
    "masked_draws",
    "masked_log_likelihood",
    "mineralised_intersections",
    "ordered_measures",
    "outcome_bounds",
    "path_forecast",
    "path_reading",
    "plain_sentences",
    "realisation_paths",
    "run_backtest",
    "sequential_order",
    "static_order",
]

#: The band drawn around the random orders and the interval quoted for the holes saved: their
#: 5th and 95th percentiles, the 90 % intervals the hold-out's bootstraps quote
#: (``validation.holdout_metrics``). Percentiles are taken at the nearest rank, so a band of
#: holes is a whole number of holes, a value some order or resample reached.
BAND = (5.0, 95.0)
#: Judgement: an order is called distinguishable from a random one where a random order does at
#: least as well in at most this share of the shuffles, the one-sided counterpart of the band.
SIGNIFICANCE = 0.05
#: The shares of the mineralised metres the measures count the holes to.
MARKS = (0.5, 0.8)
#: The measures of an order, each a number of holes or of metres drilled to a mark (fewer is
#: better), then the order's ROC-AUC and the mean share of the mineralised metres found after
#: each hole (more is better).
MEASURES = (
    "holes_to_first",
    "drilled_m_to_first",
    "holes_to_50pct",
    "drilled_m_to_50pct",
    "holes_to_80pct",
    "drilled_m_to_80pct",
    "roc_auc",
    "discovery_area",
)
FEWER_IS_BETTER = MEASURES[:6]
#: The orders compared, by the names the tables give them.
ORDERS = ("model", "sequential", "drilled")
#: The measures :func:`outcome_bounds` bounds: those that depend on which holes are mineralised
#: and not on how many metres, which an open hole does not have.
BOUNDED = ("holes_to_first", "roc_auc")
#: The most open results whose every assignment :func:`outcome_bounds` enumerates: 2**16 sets of
#: flags per order, a fraction of a second.
OPEN_ENUMERATED = 16


def _standard_backtest(key: str):
    """A back-test setting the processing standard declares wherever a back-test is."""

    from mining_pipeline.core.processing_standard import operation_standard

    return operation_standard("drilling.calculate")["holdout?"]["backtest?"][key]


class BacktestSettings(BaseModel):
    """The ``holdout.backtest`` block of a drill specification; declaring it runs the back-test.

    The bootstrap over holes draws ``holdout.bootstrap_draws`` resamples, as the hold-out's own
    intervals do, and the seed is the specification's.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Judgement on Monte Carlo precision: the random orders' band and the share of them doing
    # at least as well as another order are counted over this many shuffles. At 10,000 a share
    # near 0.05 is known to about 0.002 (its binomial standard error), and shuffling 40 holes
    # that often takes well under a second.
    shuffles: int = Field(default=10_000, ge=100)
    # Whether the back-test also designs the calculation's own plan hidden from the holes and
    # counts the holes it needs to find what they found (``backtest_plan``), and how many grid
    # cells from an intersection a plan hole may pass and still find it; the processing
    # standard gives both with their reasons.
    plan: bool = Field(default_factory=lambda: bool(_standard_backtest("plan")))
    plan_reach_cells: int = Field(
        default_factory=lambda: int(_standard_backtest("plan_reach_cells")), ge=0
    )
    # Judgement: a hole counts as mineralised where any of its intervals reaches the
    # specification's follow-up level, the level at which its basis says a drilled interval
    # would be followed up, so the back-test asks when the first hole worth following up would
    # have been drilled. Where most holes hold a short interval at that level, so that any order
    # finds one at once, a specification asks for an intersection of at least this length
    # instead (``designs.search.minimum_target_m``, say, the length the designs call a hit),
    # and only the metres of such intersections count.
    minimum_intersection_m: float = Field(default=0.0, ge=0.0)
    # Which holes without such an intersection enter the orders as barren: every hole with a
    # measured metre ("measured", the method of record), or only a supported negative of
    # :func:`hole_outcomes` ("supported"), the inconclusive ones left out and named. The
    # processing standard gives the choice with its reason.
    negatives: Literal["measured", "supported"] = Field(
        default_factory=lambda: _standard_backtest("negatives")
    )
    basis: str = ""


@dataclass(frozen=True)
class HolePath:
    """A blind hole as its forecast was frozen: the grid cell of each position draw at each bin
    centre (``cells``, (D, B), -1 outside the grid), the bins' edges along the hole and the
    class its log gives each bin (-1 where none)."""

    hole_id: str
    length_m: float
    cells: np.ndarray
    edges: np.ndarray
    logged_class: np.ndarray

    @property
    def bin_lengths(self) -> np.ndarray:
        """Each bin's length within the hole: the last bin may reach past its end."""

        edges = np.asarray(self.edges, float)
        return np.clip(np.minimum(edges[1:], self.length_m) - edges[:-1], 0.0, None)


@dataclass(frozen=True)
class DrilledHoles:
    """What the back-test knows of the holes it orders, row ``i`` for ``hole_ids[i]``.

    Per realisation (R): ``hits`` the share of the hole's position draws along which its target
    is met for at least the minimum length, ``target_m`` the mean target metres along it and
    ``log_likelihood`` the log chance of what the hole logged, its position draws averaged.
    ``belief`` is the mean combined belief along each hole, ``weights`` the realisations'
    weights before any hole is drilled, and ``mineralised_m`` the metres each hole's analyses
    put at the outcome level, its result.
    """

    hole_ids: tuple[str, ...]
    length_m: np.ndarray
    mineralised_m: np.ndarray
    hits: np.ndarray
    target_m: np.ndarray
    log_likelihood: np.ndarray
    belief: np.ndarray
    weights: np.ndarray

    def take(self, index) -> DrilledHoles:
        """The holes at ``index``, a hole drawn twice standing as two holes."""

        index = np.asarray(index, dtype=int)
        return DrilledHoles(
            tuple(self.hole_ids[i] for i in index),
            self.length_m[index],
            self.mineralised_m[index],
            self.hits[index],
            self.target_m[index],
            self.log_likelihood[index],
            self.belief[index],
            self.weights,
        )


#: What a hole's result is (:func:`hole_outcomes`'s ``outcome``): an intersection of the
#: required length is known; none can be where no stretch of that length is left unmeasured or
#: open beside or between the barren ones; otherwise either is possible, and the hole is
#: inconclusive. A hole with nothing measured has no result.
OUTCOMES = ("mineralised", "supported negative", "inconclusive", "no result")


def hole_outcomes(
    composites: pd.DataFrame,
    elements: dict[str, Any],
    level: float,
    *,
    minimum_intersection_m: float = 0.0,
    lengths: dict[str, float] | None = None,
) -> pd.DataFrame:
    """Each hole's result, by hole: the metres its analyses put at the outcome ``level`` in
    intersections of at least ``minimum_intersection_m`` (``mineralised_m``), its longest
    intersection and the metres whose outcome is known (``measured_m``).

    An interval takes the strongest favour of its target metals (``evidence_sources.
    downhole_favour``) and is mineralised where that reaches ``level``, the specification's
    follow-up level (``evidence_sources.outcome_level``), as the calibration and the blind
    tests count it; one whose readings below detection leave it open is neither. An
    intersection is a run of mineralised intervals with no gap between them; intervals of
    several analysis sources that overlap count once. ``lengths`` gives each hole's drilled
    length: a composite's nominal span may reach past the end of its hole, but no metre
    beyond it is measured, so every span is cut there.

    Beside the result, what it rests on: the longest stretch whose outcome is known without a
    break (``longest_measured_m``), the longest stretch that could still hold an intersection,
    its mineralised, open and unmeasured metres together, the latter counted to the hole's end
    where its length is given (``longest_possible_m``), what that makes the hole
    (``outcome``, :data:`OUTCOMES`) and the analysis sources its known intervals come from
    (``outcome_sources``). A hole with no intersection can count as barren only where no
    stretch as long as the minimum is left that an analysis did not judge barren; without a
    minimum, any such stretch leaves it inconclusive.
    """

    from mining_pipeline.core.drilling.drillholes import (
        OVERLAP_TOLERANCE_M,
        intersections,
        merged_spans,
    )

    columns = [
        "hole_id",
        "mineralised_m",
        "longest_intersection_m",
        "measured_m",
        "longest_measured_m",
        "longest_possible_m",
        "outcome",
        "outcome_sources",
    ]
    rows = []
    for hole, mineralised, measured, sources in _outcome_spans(
        composites, elements, level, lengths
    ):
        end = (lengths or {}).get(hole, max((stop for _, stop in measured), default=0.0))
        unjudged = _gaps(measured, end)
        possible = merged_spans([*mineralised, *unjudged])
        found = sum(
            stop - start for start, stop in intersections(mineralised, minimum_intersection_m)
        )
        longest_possible = max((stop - start for start, stop in possible), default=0.0)
        if not measured:
            outcome = OUTCOMES[3]
        elif found > 0:
            outcome = OUTCOMES[0]
        elif (
            longest_possible < minimum_intersection_m - OVERLAP_TOLERANCE_M
            if minimum_intersection_m > 0
            else not unjudged
        ):
            outcome = OUTCOMES[1]
        else:
            outcome = OUTCOMES[2]
        rows.append(
            {
                "hole_id": hole,
                "mineralised_m": found,
                "longest_intersection_m": max(
                    (stop - start for start, stop in mineralised), default=0.0
                ),
                "measured_m": sum(stop - start for start, stop in measured),
                "longest_measured_m": max((stop - start for start, stop in measured), default=0.0),
                "longest_possible_m": longest_possible,
                "outcome": outcome,
                "outcome_sources": "; ".join(sources),
            }
        )
    return pd.DataFrame(rows, columns=columns).set_index("hole_id")


def _gaps(spans: list[tuple[float, float]], end: float) -> list[tuple[float, float]]:
    """The stretches from the collar to ``end`` that ``spans`` (merged, in order) leave."""

    from mining_pipeline.core.drilling.drillholes import OVERLAP_TOLERANCE_M

    found, reached = [], 0.0
    for start, stop in spans:
        if start - reached > OVERLAP_TOLERANCE_M:
            found.append((reached, start))
        reached = max(reached, stop)
    if end - reached > OVERLAP_TOLERANCE_M:
        found.append((reached, end))
    return found


def _outcome_spans(
    composites: pd.DataFrame,
    elements: dict[str, Any],
    level: float,
    lengths: dict[str, float] | None = None,
):
    """Per hole: its mineralised intersections and the stretches whose outcome is known, each a
    list of merged (from, to) spans cut at the hole's drilled length where ``lengths`` gives it,
    and the analysis sources of its known intervals, as :func:`hole_outcomes` counts them."""

    from mining_pipeline.core.drilling.drillholes import merged_spans
    from mining_pipeline.core.interpretation.evidence_sources import downhole_favour, outcome_known

    intervals = downhole_favour(composites, elements)
    if not len(intervals):
        return
    intervals = intervals.assign(known=outcome_known(intervals, level))
    read = composites[composites["element"].isin(list(elements))] if len(composites) else composites
    for hole, block in intervals.groupby("hole_id"):
        spans = block[["from_m", "to_m"]].to_numpy(float)
        if lengths is not None and str(hole) in lengths:
            spans = np.minimum(spans, float(lengths[str(hole)]))
        known = block.known.to_numpy(float)
        decided = np.isfinite(known)
        # An interval's favour is read from the composites of its hole and span
        # (``downhole_favour``), so those of the decided spans are what decided the hole.
        own = read[read["hole_id"] == hole]
        keys = set(map(tuple, block[["from_m", "to_m"]].to_numpy(float)[decided].tolist()))
        sources = sorted(
            {
                str(source)
                for source, start, stop in own[["source", "from_m", "to_m"]].itertuples(index=False)
                if (float(start), float(stop)) in keys
            }
            if "source" in own
            else ()
        )
        yield (
            str(hole),
            merged_spans(spans[known == 1.0]),
            merged_spans(spans[decided]),
            sources,
        )


def mineralised_intersections(
    composites: pd.DataFrame,
    elements: dict[str, Any],
    level: float,
    *,
    minimum_intersection_m: float = 0.0,
    lengths: dict[str, float] | None = None,
) -> pd.DataFrame:
    """Every mineralised intersection of the holes, as :func:`hole_outcomes` counts their metres:
    each run of intervals at the outcome ``level`` at least ``minimum_intersection_m`` long, cut
    at the hole's drilled length where ``lengths`` gives it, with its ``hole_id``, ``from_m``,
    ``to_m`` and ``length_m``."""

    from mining_pipeline.core.drilling.drillholes import intersections

    rows = [
        {"hole_id": hole, "from_m": start, "to_m": stop, "length_m": stop - start}
        for hole, mineralised, _, _ in _outcome_spans(composites, elements, level, lengths)
        for start, stop in intersections(mineralised, minimum_intersection_m)
    ]
    return pd.DataFrame(rows, columns=["hole_id", "from_m", "to_m", "length_m"])


def masked_draws(model, cells) -> tuple[np.ndarray, np.ndarray]:
    """Every realisation's target flag and class category at each of ``cells`` (grid cells,
    -1 outside the grid), (R, *cells.shape) each.

    A draw outside the grid reads no cell: it is no target and the category outside the model
    (``len(model.class_names)``), as is a cell the geological model gives no class, as the
    designs code it (``planning.evaluate_path``). The draw is never read at a stand-in cell, so
    what lies at any one cell of the grid cannot reach a draw outside it.
    """

    cells = np.asarray(cells)
    inside = cells >= 0
    safe = np.where(inside, cells, 0).ravel()
    count = int(model.count)
    flags = np.asarray(model.target[:, safe]).reshape(count, *cells.shape) & inside[None]
    unit = np.asarray(model.classes[:, safe])[model.geology_index].reshape(count, *cells.shape)
    categories = np.where(inside[None] & (unit >= 0), unit, len(model.class_names))
    return flags, categories.astype(np.int16)


def path_forecast(model, cells) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """A hole's forecast per bin from its position draws ``cells`` (D, B): the weighted share of
    the realisations' targets over all the draws (a draw outside the grid counting as no
    target, as the back-test and ``target_test.HeldOutHole.predicted`` count it), each class's
    weighted share of the draws (B, classes; a draw outside the model carrying no class, so a
    bin's class shares sum to the part of it inside the model) and the share of the draws
    inside the grid. Both forecasts come from :func:`masked_draws`."""

    flags, categories = masked_draws(model, cells)
    weights = np.asarray(model.weights, dtype=float)
    bins = flags.shape[2]

    def weighted(shares: np.ndarray) -> np.ndarray:
        # One dot product per bin, over the realisations, so a bin wholly inside the grid sums
        # in the order it always has.
        return np.array([weights @ np.ascontiguousarray(shares[:, b]) for b in range(bins)])

    target = weighted(flags.mean(axis=1))
    classes = np.stack(
        [weighted((categories == c).mean(axis=1)) for c in range(len(model.class_names))],
        axis=1,
    ).reshape(bins, len(model.class_names))
    return target, classes, (np.asarray(cells) >= 0).mean(axis=0)


def realisation_paths(model, path: HolePath) -> tuple[np.ndarray, np.ndarray, float]:
    """Every realisation's target flag and class category along a hole's position draws, (R, D,
    B) each (:func:`masked_draws`), and the mean combined belief along the hole: the
    length-weighted mean over the draws inside the grid; a hole wholly outside it has none.
    """

    cells = np.asarray(path.cells)
    inside = cells >= 0
    flags, categories = masked_draws(model, cells)
    weight = inside * path.bin_lengths[None, :]
    belief = np.asarray(model.belief_mean)[np.where(inside, cells, 0)]
    mean_belief = float((belief * weight).sum() / weight.sum()) if weight.sum() > 0 else 0.0
    return flags, categories, mean_belief


def masked_log_likelihood(
    categories, flags, logged_class, logged_mineralised, channel: LoggingChannel, classes: int
) -> np.ndarray:
    """``log p(log | predicted)`` of one hole's log under each predicted path (..., B).

    A bin's class counts where the log gives it one (``logged_class`` >= 0) and its
    mineralisation where its analyses decide it (``logged_mineralised`` 1 or 0, NaN open or not
    analysed), each read through ``channel`` as ``information.LoggingChannel`` reads it: the
    class right with ``1 - class_error`` and as each other category with an equal share of the
    error, the bin mineralised with ``on_target`` where the path's target is and ``off_target``
    where it is not. A bin logged but not analysed, or analysed but not logged, counts for what
    it shows; where both are known the sum is ``information.log_likelihoods``'.
    """

    categories = np.asarray(categories)
    flags = np.asarray(flags, dtype=bool)
    logged_class = np.asarray(logged_class)
    logged_mineralised = np.asarray(logged_mineralised, dtype=float)
    total = np.zeros(categories.shape[:-1])
    with np.errstate(divide="ignore"):
        classed = logged_class >= 0
        # With one category no class can be misread, so the class term is nothing.
        if classed.any() and classes > 1:
            right = np.log(1.0 - channel.class_error)
            wrong = np.log(channel.class_error / (classes - 1))
            same = categories[..., classed] == logged_class[classed]
            total = total + np.where(same, right, wrong).sum(axis=-1)
        analysed = np.isfinite(logged_mineralised)
        if analysed.any():
            mineralised = logged_mineralised[analysed] > 0.5
            chance = np.where(flags[..., analysed], channel.on_target, channel.off_target)
            total = total + np.log(np.where(mineralised, chance, 1.0 - chance)).sum(axis=-1)
    return total


def path_reading(
    flags,
    categories,
    bin_lengths,
    *,
    logged_class,
    logged_mineralised,
    channel: LoggingChannel,
    classes: int,
    minimum_target_m: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per realisation, from its paths along a hole's position draws (R, D, B): the share of the
    draws whose target metres reach ``minimum_target_m``, the mean target metres, and the log
    chance of the hole's log, the draws averaged (``log mean_d p(log | r, d)``).

    The metres are counted along the hole, since a drilled hole was aimed at no target volume
    whose plane could turn them into a true width.
    """

    flags = np.asarray(flags, dtype=bool)
    metres = (flags * np.asarray(bin_lengths, float)).sum(axis=-1)
    hits = (metres >= float(minimum_target_m) - 1e-9).mean(axis=-1)
    log_like = masked_log_likelihood(
        categories, flags, logged_class, logged_mineralised, channel, classes
    )
    peak = log_like.max(axis=-1)
    finite = np.isfinite(peak)
    safe = np.where(finite, peak, 0.0)
    with np.errstate(divide="ignore"):
        averaged = safe + np.log(np.mean(np.exp(log_like - safe[:, None]), axis=-1))
    return hits, metres.mean(axis=-1), np.where(finite, averaged, -np.inf)


def _ranked(hit_probability, target_m, belief, tiebreak) -> np.ndarray:
    """Indices best first: by hit probability, then expected target metres, then mean belief;
    holes equal in all three by ``tiebreak``, drawn at random, so that a tie is not settled by
    the order the holes happen to be listed in."""

    return np.lexsort((tiebreak, -np.asarray(belief), -np.asarray(target_m), -hit_probability))


def _normalised(log_weight: np.ndarray) -> np.ndarray:
    weight = np.exp(log_weight - np.max(log_weight))
    return weight / weight.sum()


def static_order(holes: DrilledHoles, tiebreak) -> np.ndarray:
    """The calculation's order: each hole ranked once under the realisations' own weights."""

    weights = holes.weights / holes.weights.sum()
    return _ranked(holes.hits @ weights, holes.target_m @ weights, holes.belief, tiebreak)


def sequential_order(
    holes: DrilledHoles, tiebreak, *, record: bool = False
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """The re-weighted order: each next hole the best of the rest after the logs of those before.

    The weights after a hole are Bayes' rule with the hole's log-likelihood, ``w'_r ∝ w_r
    p(log | r)`` (``adaptive_model.result_weights``). A log no realisation could have read
    leaves the weights as they were, and the record says so. With ``record`` each step's hole,
    its hit probability and expected target metres when it was chosen, the effective number
    of realisations then, ``1 / sum w^2`` (Kish's effective sample size; Kish 1965, Survey
    Sampling), and how far the logs before it had moved the weights from the realisations' own,
    KL(weights || starting weights) in nats (``information.realised_information``), are returned
    beside the order. Read together, a large divergence with few effective realisations warns
    that the realisations were too narrow for what the holes logged.
    """

    count = len(holes.hole_ids)
    with np.errstate(divide="ignore"):
        log_weight = np.log(np.asarray(holes.weights, dtype=float))
    remaining = np.ones(count, dtype=bool)
    order: list[int] = []
    steps: list[dict[str, Any]] = []
    tiebreak = np.asarray(tiebreak)
    for _ in range(count):
        weights = _normalised(log_weight)
        candidates = np.flatnonzero(remaining)
        probability = holes.hits[candidates] @ weights
        metres = holes.target_m[candidates] @ weights
        best = int(_ranked(probability, metres, holes.belief[candidates], tiebreak[candidates])[0])
        chosen = int(candidates[best])
        updated = log_weight + holes.log_likelihood[chosen]
        possible = bool(np.isfinite(updated).any())
        if record:
            steps.append(
                {
                    "hole_id": holes.hole_ids[chosen],
                    "hit_probability": float(probability[best]),
                    "expected_target_m": float(metres[best]),
                    "effective_realisations": float(1.0 / np.sum(weights**2)),
                    "kl_nats": realised_information(weights, holes.weights),
                    "log_possible": possible,
                }
            )
        order.append(chosen)
        remaining[chosen] = False
        if possible:
            log_weight = updated
    return np.asarray(order, dtype=int), steps


def drilled_order(
    hole_ids: Sequence[str], roles: Sequence[str], dates: Sequence[Any]
) -> tuple[np.ndarray, str]:
    """The order the holes were drilled in, and that order's basis in words.

    A hole's date is the one its collar sheet records (``dates``, NaT or None where none). The
    historical register records none, and holds the holes drilled before any campaign whose
    collar sheets the specification reads, so the register's holes (role ``historical``) come
    first, in hole-id order; the other holes follow by date, holes of one day and holes without
    a date (after the dated ones) in hole-id order. Hole ids are compared with their numbers
    read as numbers.
    """

    stamps = pd.to_datetime(pd.Series(list(dates), dtype=object), errors="coerce")
    keys = []
    for index, (hole, role) in enumerate(zip(hole_ids, roles, strict=True)):
        stamp = stamps.iloc[index]
        historical = role == "historical"
        dated = not historical and not pd.isna(stamp)
        keys.append(
            (
                0 if historical else 1,
                0 if dated else 1,
                stamp.value if dated else 0,
                natural_key(hole),
            )  # fmt: skip
        )
    order = np.asarray(sorted(range(len(keys)), key=keys.__getitem__), dtype=int)
    register = sum(role == "historical" for role in roles)
    dated = sum(1 for key in keys if key[0] == 1 and key[1] == 0)
    undated = len(keys) - register - dated
    if not dated:
        basis = "hole-id order, since no back-tested hole has a drilling date on a collar sheet"
        if register and undated:
            basis += "; the historical register's holes first"
        return order, basis
    parts = []
    if register:
        parts.append(
            "the historical register's holes first, in hole-id order, since the register "
            "records no drilling date and holds the holes drilled before the campaigns whose "
            "collar sheets are read"
        )
    parts.append(
        "the other holes by the date their collar sheets record them started (finished where "
        "no start is recorded), holes of one day in hole-id order"
    )
    if undated:
        parts.append(f"{undated} without a recorded date after them, in hole-id order")
    return order, "; ".join(parts)


def ordered_measures(mineralised_m, length_m) -> dict[str, np.ndarray]:
    """The measures (:data:`MEASURES`) of orders whose holes' mineralised metres and lengths are
    given in drilling order, one order per row (K, N), one value per order.

    A mark no order reaches (no hole mineralised) is NaN, and so is the ROC-AUC of a set of
    holes all mineralised or all barren. ``discovery_area`` is the mean over the holes drilled
    of the share of the mineralised metres found by then, (N + 1) / 2N on average for a random
    order.
    """

    found_m = np.atleast_2d(np.asarray(mineralised_m, dtype=float))
    lengths = np.atleast_2d(np.asarray(length_m, dtype=float))
    rows = np.arange(len(found_m))
    drilled = np.cumsum(lengths, axis=1)
    found = np.cumsum(found_m, axis=1)
    total = found[:, -1:]
    share = np.divide(found, total, out=np.full_like(found, np.nan), where=total > 0)

    def reached(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        index = np.argmax(mask, axis=1)
        hit = mask.any(axis=1)
        return np.where(hit, index + 1.0, np.nan), np.where(hit, drilled[rows, index], np.nan)

    out: dict[str, np.ndarray] = {}
    out["holes_to_first"], out["drilled_m_to_first"] = reached(found_m > 0)
    for mark in MARKS:
        # A share that is the mark up to rounding counts as reaching it.
        holes, metres = reached(share >= mark - 1e-9)
        out[f"holes_to_{round(100 * mark)}pct"], out[f"drilled_m_to_{round(100 * mark)}pct"] = (
            holes,
            metres,
        )
    positive = found_m > 0
    positives = positive.sum(axis=1)
    negatives = (~positive).sum(axis=1)
    # A mineralised hole is ahead of every barren hole not drilled before it.
    barren_before = np.cumsum(~positive, axis=1) - ~positive
    ahead = np.where(positive, negatives[:, None] - barren_before, 0).sum(axis=1)
    pairs = positives * negatives
    out["roc_auc"] = np.where(pairs > 0, ahead / np.maximum(pairs, 1), np.nan)
    out["discovery_area"] = share.mean(axis=1)
    return out


def outcome_bounds(
    orders: Mapping[str, np.ndarray], mineralised: np.ndarray, open_results: np.ndarray
) -> dict[str, Any]:
    """How far each order's holes to the first mineralised hole and ROC-AUC (:data:`BOUNDED`)
    can move with the holes whose result is open, which the method of record counts barren.

    ``mineralised`` and ``open_results`` flag the holes in their own order, and ``orders`` gives
    each order as indices into them. For each order and measure: the value as counted (every
    open hole barren), with the open holes left out, and the lowest and highest over every
    assignment of the open holes to mineralised or barren (``None`` where no assignment gives a
    value, or where more than :data:`OPEN_ENUMERATED` holes are open and the assignments are
    not enumerated). A hole with an intersection is never open."""

    mineralised = np.asarray(mineralised, dtype=bool)
    open_results = np.asarray(open_results, dtype=bool)
    if mineralised.shape != open_results.shape:
        raise ValueError("every hole needs both a result and whether it is open")
    if (mineralised & open_results).any():
        raise ValueError("a hole with an intersection has a result and is not open")
    count = int(open_results.sum())
    enumerated = count <= OPEN_ENUMERATED
    flags = None
    if enumerated:
        assignments = (np.arange(2**count)[:, None] >> np.arange(count)) & 1
        flags = np.tile(mineralised, (len(assignments), 1))
        flags[:, open_results] = assignments.astype(bool)

    def measured(rows: np.ndarray) -> dict[str, np.ndarray]:
        rows = np.atleast_2d(rows).astype(float)
        return ordered_measures(rows, np.ones_like(rows))

    found: dict[str, Any] = {}
    for name, order in orders.items():
        order = np.asarray(order, dtype=int)
        counted = measured(mineralised[order])
        kept = order[~open_results[order]]
        left_out = measured(mineralised[kept]) if len(kept) else None
        every = measured(flags[:, order]) if flags is not None else None
        found[name] = {
            measure: {
                "counted": _value(counted[measure][0]),
                "open_left_out": _value(left_out[measure][0]) if left_out else None,
                "lowest": _extreme(every[measure], np.nanmin) if every else None,
                "highest": _extreme(every[measure], np.nanmax) if every else None,
            }
            for measure in BOUNDED
        }
    return {
        "holes": int(len(mineralised)),
        "open": count,
        "enumerated": enumerated,
        "orders": found,
        "basis": "Each open hole (inconclusive: no intersection found, but judged core too short "
        "to rule one out) is counted barren, left out, and set each way in turn; the lowest and "
        "highest bound the order's measure over every assignment. A bound is not an interval of "
        "chance: it says how much the open results could move the measure.",
    }


def _extreme(values: np.ndarray, pick) -> float | None:
    finite = values[np.isfinite(values)]
    return float(pick(finite)) if len(finite) else None


def _curve(order, holes: DrilledHoles) -> dict[str, np.ndarray]:
    found = holes.mineralised_m[order]
    total = holes.mineralised_m.sum()
    return {
        "drilled_m": np.concatenate([[0.0], np.cumsum(holes.length_m[order])]),
        "mineralised_holes": np.concatenate([[0], np.cumsum(found > 0)]).astype(float),
        "mineralised_m": np.concatenate([[0.0], np.cumsum(found)]),
        "mineralised_share": np.concatenate([[0.0], np.cumsum(found)]) / total
        if total > 0
        else np.full(len(order) + 1, np.nan),
    }


def _p_value(observed: float, shuffled: np.ndarray, *, fewer_is_better: bool) -> float | None:
    """The share of random orders doing at least as well as ``observed``, the observed order
    counted among them (Phipson and Smyth 2010), so it is never zero."""

    if not np.isfinite(observed):
        return None
    finite = shuffled[np.isfinite(shuffled)]
    as_good = finite <= observed + 1e-9 if fewer_is_better else finite >= observed - 1e-9
    return float((1 + as_good.sum()) / (1 + len(finite)))


def _band(values: np.ndarray) -> dict[str, float | None]:
    finite = values[np.isfinite(values)]
    if not len(finite):
        return {"p05": None, "median": None, "p95": None}
    low, middle, high = np.percentile(finite, [BAND[0], 50.0, BAND[1]], method="nearest")
    return {"p05": float(low), "median": float(middle), "p95": float(high)}


def _value(value) -> float | None:
    value = float(value)
    return value if np.isfinite(value) else None


@dataclass(frozen=True)
class BacktestResult:
    """The back-test's tables and summary: each hole's place in every order (``order``), the
    discovery curves (``curves``) and the measures, the random reference and the holes saved
    (``summary``)."""

    order: pd.DataFrame
    curves: pd.DataFrame
    summary: dict[str, Any]


def _bootstrap(
    holes: DrilledHoles, drilled_rank: np.ndarray, *, draws: int, rng: np.random.Generator
) -> tuple[dict[str, dict[str, np.ndarray]], int]:
    """The holes and metres each model order saves against the drilled order over resamples of
    the holes: per order (``model``, ``sequential``) and measure, one value per usable resample,
    and how many resamples held no mineralised hole and were left out."""

    count = len(holes.hole_ids)
    saved: dict[str, dict[str, list[float]]] = {
        name: {measure: [] for measure in FEWER_IS_BETTER} for name in ORDERS[:2]
    }
    empty = 0
    for _ in range(int(draws)):
        index = rng.integers(0, count, count)
        drawn = holes.take(index)
        if not (drawn.mineralised_m > 0).any():
            empty += 1
            continue
        tiebreak = rng.random(count)
        drilled = np.argsort(drilled_rank[index], kind="stable")
        measured = {
            "model": static_order(drawn, tiebreak),
            "sequential": sequential_order(drawn, tiebreak)[0],
            "drilled": drilled,
        }
        values = {
            name: ordered_measures(drawn.mineralised_m[order], drawn.length_m[order])
            for name, order in measured.items()
        }
        for name in ORDERS[:2]:
            for measure in FEWER_IS_BETTER:
                saved[name][measure].append(
                    float(values["drilled"][measure][0] - values[name][measure][0])
                )
    return (
        {name: {m: np.asarray(v) for m, v in found.items()} for name, found in saved.items()},
        empty,
    )


def run_backtest(
    holes: DrilledHoles,
    drilled_rank: np.ndarray,
    *,
    drilled_basis: str,
    shuffles: int,
    bootstrap_draws: int,
    seed: int,
    open_results: Sequence[bool] | None = None,
) -> BacktestResult:
    """Order the holes three ways, measure each order against random ones, and resample the
    holes for the holes saved against the drilled order.

    ``drilled_rank`` is each hole's place in the order drilled (0 first). Every random draw is
    from a stream of ``seed`` of its own: the tie-breaks ``(seed, 24, 0)``, the shuffles
    ``(seed, 24, 1)`` and the bootstrap ``(seed, 24, 2)``. ``open_results`` flags the holes
    counted barren whose result is open, which the summary bounds (:func:`outcome_bounds`); it
    changes no order or measure.
    """

    count = len(holes.hole_ids)
    drilled_rank = np.asarray(drilled_rank, dtype=int)
    tiebreak = np.random.default_rng((seed, 24, 0)).random(count)
    weights = holes.weights / holes.weights.sum()
    probability = holes.hits @ weights
    expected = holes.target_m @ weights
    model = static_order(holes, tiebreak)
    sequential, steps = sequential_order(holes, tiebreak, record=True)
    orders = {
        "model": model,
        "sequential": sequential,
        "drilled": np.argsort(drilled_rank, kind="stable"),
    }
    measures = {
        name: ordered_measures(holes.mineralised_m[order], holes.length_m[order])
        for name, order in orders.items()
    }
    shuffled = np.random.default_rng((seed, 24, 1)).permuted(
        np.tile(np.arange(count), (int(shuffles), 1)), axis=1
    )
    random = ordered_measures(holes.mineralised_m[shuffled], holes.length_m[shuffled])
    saved, empty = _bootstrap(
        holes, drilled_rank, draws=bootstrap_draws, rng=np.random.default_rng((seed, 24, 2))
    )

    keys = np.column_stack([probability, expected, holes.belief])
    tied = np.array([(keys == row).all(axis=1).sum() > 1 for row in keys])
    position = {name: np.argsort(order) for name, order in orders.items()}
    step_of = {step["hole_id"]: step for step in steps}
    table = pd.DataFrame(
        {
            "hole_id": holes.hole_ids,
            "length_m": holes.length_m,
            "mineralised_m": holes.mineralised_m,
            "mineralised": holes.mineralised_m > 0,
            **{f"{name}_rank": position[name] + 1 for name in ORDERS},
            "hit_probability": probability,
            "expected_target_m": expected,
            "mean_belief": holes.belief,
            "tied": tied,
        }
    )
    for column in ("hit_probability", "expected_target_m", "effective_realisations", "kl_nats"):
        table[f"sequential_{column}"] = [step_of[hole][column] for hole in holes.hole_ids]
    table = table.sort_values("drilled_rank", kind="stable").reset_index(drop=True)

    curve_rows = []
    for name, order in orders.items():
        curve = _curve(order, holes)
        for k in range(count + 1):
            curve_rows.append(
                {
                    "order": name,
                    "holes_drilled": k,
                    "hole_id": holes.hole_ids[order[k - 1]] if k else "",
                    **{column: float(values[k]) for column, values in curve.items()},
                }
            )
    total = holes.mineralised_m.sum()
    found = np.concatenate(
        [np.zeros((len(shuffled), 1)), np.cumsum(holes.mineralised_m[shuffled], axis=1)], axis=1
    )
    random_curves = {
        "drilled_m": np.concatenate(
            [np.zeros((len(shuffled), 1)), np.cumsum(holes.length_m[shuffled], axis=1)], axis=1
        ),
        "mineralised_holes": np.concatenate(
            [np.zeros((len(shuffled), 1)), np.cumsum(holes.mineralised_m[shuffled] > 0, axis=1)],
            axis=1,
        ),
        "mineralised_m": found,
        "mineralised_share": found / total if total > 0 else np.full_like(found, np.nan),
    }
    bands = {
        column: np.percentile(values, [BAND[0], 50.0, BAND[1]], axis=0, method="nearest")
        for column, values in random_curves.items()
    }
    for row, label in enumerate(("random_p05", "random_median", "random_p95")):
        for k in range(count + 1):
            curve_rows.append(
                {
                    "order": label,
                    "holes_drilled": k,
                    "hole_id": "",
                    **{column: float(band[row, k]) for column, band in bands.items()},
                }
            )

    versus_random = {
        name: {measure: _versus(float(values[measure][0]), random, measure) for measure in MEASURES}
        for name, values in measures.items()
    }
    saving = {
        name: {
            measure: _saving(
                float(measures["drilled"][measure][0] - measures[name][measure][0]), values
            )
            for measure, values in by_measure.items()
        }
        for name, by_measure in saved.items()
    }
    summary: dict[str, Any] = {
        "holes": int(count),
        "mineralised_holes": int((holes.mineralised_m > 0).sum()),
        "mineralised_m": float(total),
        "drilled_m": float(holes.length_m.sum()),
        "orders": {
            name: {measure: _value(values[measure][0]) for measure in MEASURES}
            for name, values in measures.items()
        },
        "order_holes": {name: [holes.hole_ids[i] for i in order] for name, order in orders.items()},
        "random": {"shuffles": int(shuffles), **{m: _band(random[m]) for m in MEASURES}},
        "versus_random": versus_random,
        "saved_against_drilled": saving,
        "bootstrap": {
            "draws": int(bootstrap_draws),
            "without_mineralised_hole": int(empty),
            "interval_percentiles": list(BAND),
            "basis": "Holes resampled with replacement, a hole drawn twice standing as two "
            "holes; each resample ordered by the calculation, re-weighted and as drilled "
            "(Efron and Tibshirani 1993). Resamples holding no mineralised hole reach no mark "
            "and are left out.",
        },
        "tied_holes": int(tied.sum()),
        "logs_no_realisation_could_read": [s["hole_id"] for s in steps if not s["log_possible"]],
        "drilled_order_basis": drilled_basis,
        "significance": SIGNIFICANCE,
        "outcome_bounds": outcome_bounds(
            orders,
            holes.mineralised_m > 0,
            np.zeros(count, bool) if open_results is None else np.asarray(open_results, bool),
        ),
    }
    summary["sentences"] = plain_sentences(summary)
    return BacktestResult(table, pd.DataFrame(curve_rows), summary)


def _versus(observed: float, random: dict[str, np.ndarray], measure: str) -> dict[str, Any]:
    p_value = _p_value(observed, random[measure], fewer_is_better=measure in FEWER_IS_BETTER)
    return {
        "p_value": p_value,
        "distinguishable": None if p_value is None else bool(p_value <= SIGNIFICANCE),
    }


def _saving(observed: float, resampled: np.ndarray) -> dict[str, Any]:
    finite = resampled[np.isfinite(resampled)]
    record: dict[str, Any] = {"value": _value(observed), "resamples": int(len(finite))}
    if len(finite):
        low, middle, high = np.percentile(finite, [BAND[0], 50.0, BAND[1]], method="nearest")
        record.update(
            {
                "interval": [float(low), float(high)],
                "median": float(middle),
                "share_saving": float(np.mean(finite > 0)),
                "share_costing": float(np.mean(finite < 0)),
            }
        )
    return record


def _count(value: float | None) -> str:
    return "-" if value is None else f"{value:g}"


def plain_sentences(summary: dict[str, Any]) -> list[str]:
    """The back-test in plain sentences, for the run note and the package page."""

    holes, mineralised = summary["holes"], summary["mineralised_holes"]
    if not mineralised:
        return [
            f"None of the {holes} back-tested holes is mineralised at the follow-up level, so "
            "no order finds anything sooner than another."
        ]
    orders, band = summary["orders"], summary["random"]["holes_to_first"]
    model, drilled = orders["model"]["holes_to_first"], orders["drilled"]["holes_to_first"]
    sentences = [
        f"Blind, the calculation's order would have found the first mineralised hole after "
        f"{_count(model)} hole{'' if model == 1 else 's'} against {_count(drilled)} in the "
        "order they were drilled "
        f"(random orders: median {_count(band['median'])}, 5-95 % {_count(band['p05'])}-"
        f"{_count(band['p95'])}); re-weighted after each hole's log it would have needed "
        f"{_count(orders['sequential']['holes_to_first'])}.",
    ]
    saved = summary["saved_against_drilled"]["model"]["holes_to_first"]
    metres = summary["saved_against_drilled"]["model"]["drilled_m_to_first"]
    if saved["value"] is not None:
        value = saved["value"]
        words = (
            "the same number of holes as"
            if value == 0
            else f"{abs(value):g} {'fewer' if value > 0 else 'more'} holes than"
        )
        sentence = f"That is {words} the order drilled"
        if metres["value"] is not None and metres["value"] != 0:
            sentence += (
                f", {abs(metres['value']):,.0f} m {'less' if metres['value'] > 0 else 'more'} "
                "drilling"
            )
        if "interval" in saved:
            low, high = saved["interval"]
            sentence += (
                f"; resampling the holes puts it between {low:g} and {high:g} holes "
                f"(5-95 %), saving in {saved['share_saving']:.0%} of resamples and costing in "
                f"{saved['share_costing']:.0%}"
            )
        sentences.append(sentence + ".")
    test = summary["versus_random"]["model"]["holes_to_first"]
    if test["p_value"] is not None:
        verdict = "is" if test["distinguishable"] else "is not"
        sentences.append(
            f"A random order finds it as soon in {test['p_value']:.0%} of shuffles, so the "
            f"calculation's order {verdict} distinguishable from random at the "
            f"{summary['significance']:.0%} level; {mineralised} of the {holes} back-tested "
            "holes are mineralised."
        )
    # Where most holes are mineralised any order finds one at once, so the metres found and how
    # well the order puts mineralised holes before barren ones say more.
    half, band = orders["model"]["holes_to_50pct"], summary["random"]["holes_to_50pct"]
    sentence = (
        f"It would have found half the mineralised metres after {_count(half)} holes against "
        f"{_count(orders['drilled']['holes_to_50pct'])} as drilled (random median "
        f"{_count(band['median'])})"
    )
    auc, test = orders["model"]["roc_auc"], summary["versus_random"]["model"]["roc_auc"]
    if auc is not None and test["p_value"] is not None:
        sentence += (
            f", and drills a mineralised hole before a barren one with a ROC-AUC of {auc:.2f} "
            f"against {_auc(orders['drilled']['roc_auc'])} as drilled and 0.5 for a random "
            f"order, which does as well in {test['p_value']:.0%} of shuffles"
        )
    sentences.append(sentence + ".")
    bounds = summary.get("outcome_bounds") or {}
    if bounds.get("open"):
        model, drilled = (bounds["orders"][name]["roc_auc"] for name in ("model", "drilled"))
        sentences.append(
            f"{bounds['open']} of the {holes} holes are counted barren without enough judged "
            "core to rule out an intersection; set either way, they put the calculation's "
            f"ROC-AUC between {_auc(model['lowest'])} and {_auc(model['highest'])} and the "
            f"drilled order's between {_auc(drilled['lowest'])} and {_auc(drilled['highest'])}."
        )
    return sentences


def _auc(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"
