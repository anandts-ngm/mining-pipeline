"""The drill calculation's target model tested against a null as holes come in.

The realisations are the calculation's hypotheses about where the target lies. Once holes are
drilled, each realisation predicts whether each drilled interval is mineralised at the declared
cut (the outcome level the calibration and the blind tests count), and the realisations together
predict a hole by their weighted mixture. The test sets that prediction against a null that
knows no target: every interval mineralised at the area's base rate, the maximum-entropy forecast
given that rate alone (Jaynes 1957, Physical Review 106, 620-630) and the structure-free
hypothesis of Mern et al. (2024, arXiv:2410.10610), as the geology ensemble's structure-free
forecast and the deposit check's null are.

- **Predictions made without the hole.** Every hole is predicted by a model built without it:
  a historical hole by its hold-out fold, a blind hole by its blind model. A hole both read is
  taken from its fold, which knows every other hole as the run's own model does.
- **The reading of a target.** A realisation's target is read in a log as the designs read it
  (``information.LoggingChannel``): an interval inside it is mineralised with the chance on target
  and one outside it with the chance off target. Both chances are estimated from the other holes'
  intervals by ``information.logging_channel``, shrunk towards the declared values by the declared
  prior count, so a hole never sets the chances it is scored with. The model claims that its
  target ground is mineralised at least as often as the rest, so where the other holes read the
  target worse than chance the chance on target is raised to the chance off it, the lift floored
  at zero as ``source_calibration.fit_reliability`` floors a source's (Shortliffe and Buchanan
  1975): a target placed on barren ground can never score better for being placed there. The
  null's base rate is the estimator's chance off target where no realisation puts a target
  anywhere: the same holes, the same prior, so the two hypotheses differ only in the target.
- **Score.** The log score of a hole's whole outcome, the logarithm of the probability the
  realisations' mixture gives every interval of the hole being mineralised or barren as it was
  (Good 1952, Journal of the Royal Statistical Society B 14, 107-114; strictly proper, Gneiting
  and Raftery 2007, Journal of the American Statistical Association 102, 359-378), against the
  null's. A realisation's target along a hole is one hypothesis, so a hole is scored whole: the
  mixture of the realisations' joint probabilities, not a product of each interval's mixture.
  Summed over the holes the difference is the log of the ratio of the leave-one-out predictive
  likelihoods (Geisser and Eddy 1979, Journal of the American Statistical Association 74,
  153-160), a cross-validated log Bayes factor. Each interval's Brier score (Brier 1950, Monthly
  Weather Review 78, 1-3) is given beside it.
- **Test.** A model whose summed log Bayes factor against the null is negative explains the holes
  worse than the null and is falsified (Mern et al. 2024; the deposit check reads its catalogue
  models so). The sum's spread is a bootstrap over holes (Efron and Tibshirani 1993, An
  Introduction to the Bootstrap): a model whose resampled sum is above zero in all but at most
  :data:`SIGNIFICANCE` of resamples beats the null (judgement: the back-test's level); one between
  the two is not distinguished from it.

Where the realisations carry deposit types each type is tested the same way on its own
realisations, so that the deposit models the holes falsify can be named (:func:`score_against_null`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.information import LoggingChannel, logging_channel

__all__ = [
    "BEATS",
    "FALSIFICATION_RULES",
    "FALSIFIED",
    "INTERVAL_RULE_WORDS",
    "MINIMUM_HOLES",
    "NOT_DISTINGUISHED",
    "SIGNIFICANCE",
    "UNTESTED",
    "HeldOutHole",
    "NullTest",
    "decision",
    "outcome_log_likelihood",
    "renewed_decision",
    "summed_verdict",
    "score_against_null",
]

FALSIFIED = "falsified"
BEATS = "beats the null"
NOT_DISTINGUISHED = "not distinguished from the null"
UNTESTED = "untested"
#: Judgement, the back-test's level (``backtest.SIGNIFICANCE``): a model beats the null where its
#: summed log Bayes factor is at or below zero in at most this share of the resampled hole sets.
SIGNIFICANCE = 0.05
#: The 5th and 95th percentiles quoted for the sum, the hold-out's and the back-test's interval.
BAND = (5.0, 95.0)
#: With one hole there are no other holes to estimate the reading or the base rate from, as the
#: geology ensemble's structure-free forecast has no other hole's frequencies.
MINIMUM_HOLES = 2
#: A numerical guard, the floor ``validation.log_score`` keeps: a chance of exactly 0 or 1 would
#: make one interval's log score infinite.
FLOOR = 1e-6
#: The streams of the run's seed the test draws from: the bootstrap over holes.
STREAM = 28
#: A sum of log Bayes factors within this of zero is zero: a model reading every interval as
#: the null does scores the null's chances in another order of summation, a rounding apart.
ZERO_NATS = 1e-9

NULL_WORDS = (
    "The null knows no target: every interval is mineralised at the base rate of the other "
    "holes' intervals, the chance off target that the logging channel's estimator gives where no "
    "realisation puts a target anywhere (the same holes and prior as the model's reading), the "
    "maximum-entropy forecast given that rate (Jaynes 1957) and the structure-free hypothesis of "
    "Mern et al. (2024, arXiv:2410.10610)."
)
SCORE_WORDS = (
    "Each hole is predicted by a model built without it. Its score is the log of the probability "
    "the realisations' mixture gives its intervals being mineralised or barren as they were, each "
    "realisation's target read through the logging channel the designs use, estimated from the "
    "other holes' intervals with its lift over the chance off target floored at zero, since the "
    "model claims its target ground is mineralised at least as often as the rest (Good 1952; a "
    "strictly proper score, Gneiting and Raftery 2007). Summed "
    "over the holes, the model's score less the null's is a cross-validated log Bayes factor "
    "(Geisser and Eddy 1979). Brier scores (Brier 1950) of each interval's forecast are given beside "
    "it."
)
RULE_WORDS = (
    "Falsified where the summed log Bayes factor against the null is negative (Mern et al. 2024: "
    "a hypothesis explaining the data worse than the structure-free one); beats the null where the "
    f"sum over holes resampled with replacement is at or below zero in at most {SIGNIFICANCE:.0%} "
    "of resamples (Efron and Tibshirani 1993; the level a judgement, the back-test's); otherwise "
    "not distinguished from the null. Fewer than two holes test nothing."
)
#: How a sum below the null is judged (``holdout.falsification``; the processing standard gives
#: the choice with its reason). ``point``: falsified wherever the sum is negative, whatever its
#: spread over resampled holes. ``interval``: falsified only where the sum is below zero, by
#: more than :data:`ZERO_NATS`, in at least 1 - SIGNIFICANCE of the resamples, the beating
#: rule's level turned the other way, so a small negative sum among few dependent holes is not
#: distinguished from the null either way, and a sum that ties the null is never a loss.
FALSIFICATION_RULES = ("point", "interval")
INTERVAL_RULE_WORDS = (
    "Falsified where the sum over holes resampled with replacement is below zero in at least "
    f"{1 - SIGNIFICANCE:.0%} of resamples, a sum within a rounding of zero being a tie, not a "
    f"loss; beats the null where it is at or below zero in "
    f"at most {SIGNIFICANCE:.0%} of them (Efron and Tibshirani 1993; the level a judgement, the "
    "back-test's, the same both ways); otherwise not distinguished from the null, however the "
    "sum itself falls. A predictive shortfall on few dependent holes is evidence against the "
    "model's reading of the targets, not a falsified geological hypothesis. Fewer than two holes "
    "test nothing."
)


@dataclass(frozen=True)
class HeldOutHole:
    """One drilled hole's intervals as a model built without the hole predicted them.

    ``cover`` (realisations, intervals) is the share of each interval's position draws at which
    each realisation's target covers it; ``mineralised`` (intervals,) whether its analyses reach
    the outcome level. ``weights`` are the realisations' weights and ``types`` each one's
    deposit type, an index into ``type_names`` (``None`` where the realisations carry none).
    ``test`` says how the hole was withheld: ``left out`` alone (the historical hold-out) or
    ``blind`` (the blind tests).
    """

    hole_id: str
    test: str
    cover: np.ndarray
    mineralised: np.ndarray
    weights: np.ndarray
    types: np.ndarray | None = None
    type_names: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        cover = np.asarray(self.cover, dtype=float)
        if cover.ndim != 2 or cover.shape[1] != len(self.mineralised):
            raise ValueError(f"{self.hole_id}: one cover column per interval is needed")
        if cover.shape[0] != len(self.weights):
            raise ValueError(f"{self.hole_id}: one weight per realisation is needed")

    @property
    def target_fraction(self) -> np.ndarray:
        """Each interval's share of the weighted realisations whose target covers it."""

        weights = np.asarray(self.weights, dtype=float)
        return (weights / weights.sum()) @ np.asarray(self.cover, dtype=float)

    @classmethod
    def predicted(
        cls, model, cells, mineralised, *, hole_id: str, test: str, outside_is_barren: bool
    ) -> HeldOutHole | None:
        """The hole as the realisations of ``model`` (``target_model.RealisationSet``) predict
        it along ``cells`` (position draws, intervals; -1 outside the grid).

        Where ``outside_is_barren`` a draw outside the grid counts as no target, as the blind
        forecast counts it; otherwise it is left out of the interval's share, as the historical
        hold-out scores an interval on its draws inside the grid, and an interval with no draw
        inside is left out. Intervals whose outcome is open (``mineralised`` NaN) are left out
        too; ``None`` where no interval is left.
        """

        cells = np.asarray(cells)
        inside = cells >= 0
        flags = np.asarray(model.target[:, np.where(inside, cells, 0).ravel()])
        hits = flags.reshape(len(flags), *cells.shape) & inside[None]
        landed = inside.sum(axis=0)
        drawn = np.full(cells.shape[1], cells.shape[0]) if outside_is_barren else landed
        outcome = np.asarray(mineralised, dtype=float)
        keep = np.isfinite(outcome) & (drawn > 0)
        if not keep.any():
            return None
        cover = hits.sum(axis=1)[:, keep] / drawn[keep]
        types = getattr(model, "deposit_type", None)
        return cls(
            hole_id,
            test,
            cover.astype(np.float32),
            outcome[keep] > 0.5,
            np.asarray(model.weights, dtype=float),
            None if types is None else np.asarray(types),
            tuple(getattr(model, "deposit_types", ()) or ()),
        )


def outcome_log_likelihood(cover, mineralised, channel: LoggingChannel) -> np.ndarray:
    """Each realisation's log chance of the hole's outcome (realisations,): every interval read
    mineralised with the chance on target where the realisation's target covers it and off target
    where not, a share of cover mixing the two, the intervals independent given the
    realisation."""

    cover = np.asarray(cover, dtype=float)
    y = np.asarray(mineralised, dtype=bool)
    on = np.clip(channel.on_target, FLOOR, 1.0 - FLOOR)
    off = np.clip(channel.off_target, FLOOR, 1.0 - FLOOR)
    mineralised_chance = cover * on + (1.0 - cover) * off
    chance = np.where(y, mineralised_chance, 1.0 - mineralised_chance)
    return np.log(chance).sum(axis=1)


def _mixture(log_likelihood: np.ndarray, weights: np.ndarray) -> float:
    """``log sum_r w_r exp(l_r)`` with the weights normalised."""

    weights = np.asarray(weights, dtype=float)
    log_weight = np.log(weights / weights.sum())
    terms = log_weight + log_likelihood
    peak = float(np.max(terms))
    return peak + float(np.log(np.sum(np.exp(terms - peak))))


def _null_log_likelihood(mineralised, rate: float) -> float:
    y = np.asarray(mineralised, dtype=bool)
    rate = float(np.clip(rate, FLOOR, 1.0 - FLOOR))
    return float(y.sum() * np.log(rate) + (~y).sum() * np.log(1.0 - rate))


def _left_out_reading(index: int, holes: Sequence[HeldOutHole], search):
    """The channel and the null's base rate for hole ``index``, from every other hole, and
    whether the chance on target was raised to the chance off it (the lift floored at zero)."""

    others = [hole for j, hole in enumerate(holes) if j != index]
    fraction = np.concatenate([hole.target_fraction for hole in others])
    mineralised = np.concatenate([np.asarray(hole.mineralised, dtype=bool) for hole in others])
    fitted, _ = logging_channel(search, fraction, mineralised)
    blank, _ = logging_channel(search, np.zeros_like(fraction), mineralised)
    floored = fitted.on_target < fitted.off_target
    channel = LoggingChannel(
        fitted.class_error, max(fitted.on_target, fitted.off_target), fitted.off_target
    )
    return channel, blank.off_target, floored


def summed_verdict(
    factors, *, draws: int, rng: np.random.Generator, falsification: str = "point"
) -> dict[str, Any]:
    """The verdict on per-hole log Bayes factors against the null (:data:`RULE_WORDS`, or
    :data:`INTERVAL_RULE_WORDS` where ``falsification`` is ``interval``): the sum, its 5-95 %
    interval over holes resampled with replacement, the share of resamples at or below zero and
    the verdict; :data:`UNTESTED` with fewer than :data:`MINIMUM_HOLES` holes."""

    if falsification not in FALSIFICATION_RULES:
        raise ValueError(
            f"falsification must be one of {FALSIFICATION_RULES}, not {falsification!r}"
        )
    values = np.asarray(factors, dtype=float)
    if len(values) < MINIMUM_HOLES:
        return {"holes": int(len(values)), "log_bayes_factor": None, "verdict": UNTESTED}
    total = float(values.sum())
    sums = values[rng.integers(0, len(values), (int(draws), len(values)))].sum(axis=1)
    low, high = np.percentile(sums, BAND, method="nearest")
    share = float(np.mean(sums <= ZERO_NATS))
    # A resample whose sum is within ZERO_NATS of zero ties the null: it is evidence neither
    # way, so the interval rule falsifies only on resamples that fall short of the null by
    # more than that, as beating it asks for resamples above it by more than that. Counting
    # ties as losses would falsify a model that reads every hole exactly as the null does.
    lost = float(np.mean(sums < -ZERO_NATS))
    below = total < -ZERO_NATS if falsification == "point" else lost >= 1.0 - SIGNIFICANCE
    if below:
        verdict = FALSIFIED
    elif share <= SIGNIFICANCE:
        verdict = BEATS
    else:
        verdict = NOT_DISTINGUISHED
    return {
        "holes": int(len(values)),
        "log_bayes_factor": total,
        "interval": [float(low), float(high)],
        "share_of_resamples_at_or_below_null": share,
        "share_of_resamples_below_null": lost,
        "resamples": int(draws),
        "verdict": verdict,
    }


@dataclass(frozen=True)
class NullTest:
    """The test's per-hole table (in drilling order), its per-hole and deposit-type table and its
    summary."""

    table: pd.DataFrame
    by_type: pd.DataFrame
    summary: dict[str, Any]


TABLE_COLUMNS = (
    "order",
    "hole_id",
    "test",
    "intervals",
    "mineralised_intervals",
    "realisations",
    "on_target",
    "off_target",
    "lift_floored",
    "null_rate",
    "log_likelihood_model",
    "log_likelihood_null",
    "log_bayes_factor",
    "below_null",
    "cumulative_log_bayes_factor",
    "cumulative_below_null",
    "brier_model",
    "brier_null",
)
TYPE_COLUMNS = (
    "order",
    "hole_id",
    "deposit_type",
    "realisations",
    "log_likelihood_type",
    "log_likelihood_null",
    "log_bayes_factor",
    "cumulative_log_bayes_factor",
)


def score_against_null(
    holes: Sequence[HeldOutHole],
    search,
    *,
    order: Sequence[str],
    order_basis: str,
    bootstrap_draws: int,
    seed: int,
    falsification: str = "point",
) -> NullTest:
    """The target model, and each deposit type its realisations carry, against the null.

    ``holes`` are the drilled holes, each predicted without itself; ``search`` holds the declared
    reading (``contracts.TrajectorySearch``) the channel is estimated towards; ``order`` the hole
    ids in the order drilled, in which the table and its running sums are given (the sum after
    the last hole does not depend on it). The bootstrap draws ``bootstrap_draws`` resamples from
    the stream ``(seed, STREAM, 0)``, and each type's from ``(seed, STREAM, 1 + k)``.
    ``falsification`` is the rule a sum below the null is judged by (:data:`FALSIFICATION_RULES`).
    """

    by_id = {hole.hole_id: hole for hole in holes}
    ranked = [by_id[name] for name in order if name in by_id]
    ranked += [hole for hole in holes if hole.hole_id not in set(order)]
    rows, type_rows = [], []
    briers = []
    if len(ranked) >= MINIMUM_HOLES:
        for index, hole in enumerate(ranked):
            channel, rate, floored = _left_out_reading(index, ranked, search)
            y = np.asarray(hole.mineralised, dtype=bool)
            each = outcome_log_likelihood(hole.cover, y, channel)
            model = _mixture(each, hole.weights)
            null = _null_log_likelihood(y, rate)
            fraction = hole.target_fraction
            forecast = fraction * channel.on_target + (1.0 - fraction) * channel.off_target
            briers.append(((forecast - y) ** 2, (rate - y) ** 2))
            rows.append(
                {
                    "order": index + 1,
                    "hole_id": hole.hole_id,
                    "test": hole.test,
                    "intervals": int(len(y)),
                    "mineralised_intervals": int(y.sum()),
                    "realisations": int(len(hole.weights)),
                    "on_target": channel.on_target,
                    "off_target": channel.off_target,
                    "lift_floored": floored,
                    "null_rate": rate,
                    "log_likelihood_model": model,
                    "log_likelihood_null": null,
                    "log_bayes_factor": model - null,
                    "brier_model": float(np.mean(briers[-1][0])),
                    "brier_null": float(np.mean(briers[-1][1])),
                }
            )
            if hole.types is None:
                continue
            kinds = np.asarray(hole.types)
            for k, name in enumerate(hole.type_names):
                chosen = kinds == k
                if not chosen.any():
                    continue
                own = _mixture(each[chosen], np.asarray(hole.weights)[chosen])
                type_rows.append(
                    {
                        "order": index + 1,
                        "hole_id": hole.hole_id,
                        "deposit_type": name,
                        "realisations": int(chosen.sum()),
                        "log_likelihood_type": own,
                        "log_likelihood_null": null,
                        "log_bayes_factor": own - null,
                    }
                )
    table = pd.DataFrame(rows, columns=[c for c in TABLE_COLUMNS if c not in _RUNNING])
    if len(table):
        table["below_null"] = table.log_bayes_factor < 0.0
        table["cumulative_log_bayes_factor"] = table.log_bayes_factor.cumsum()
        table["cumulative_below_null"] = table.cumulative_log_bayes_factor < 0.0
    table = table.reindex(columns=list(TABLE_COLUMNS))
    by_type = pd.DataFrame(type_rows, columns=[c for c in TYPE_COLUMNS if c not in _RUNNING])
    if len(by_type):
        by_type["cumulative_log_bayes_factor"] = by_type.groupby(
            "deposit_type", sort=False
        ).log_bayes_factor.cumsum()
    by_type = by_type.reindex(columns=list(TYPE_COLUMNS))
    verdict = summed_verdict(
        table.log_bayes_factor.to_numpy(float),
        draws=bootstrap_draws,
        rng=np.random.default_rng((seed, STREAM, 0)),
        falsification=falsification,
    )
    summary: dict[str, Any] = {
        **verdict,
        # Every hole predicted without itself, also where too few are to test anything.
        "holes": len(ranked),
        "tests": {kind: int((table.test == kind).sum()) for kind in sorted(set(table.test))},
        "intervals": int(table.intervals.sum()) if len(table) else 0,
        "mineralised_intervals": int(table.mineralised_intervals.sum()) if len(table) else 0,
        "holes_below_null": table.hole_id[table.below_null.astype(bool)].tolist(),
        "order": [hole.hole_id for hole in ranked],
        "order_basis": order_basis,
    }
    if briers:
        model_brier = float(np.mean(np.concatenate([b[0] for b in briers])))
        null_brier = float(np.mean(np.concatenate([b[1] for b in briers])))
        summary.update(
            brier_model=model_brier,
            brier_null=null_brier,
            brier_skill=1.0 - model_brier / null_brier if null_brier > 0 else None,
        )
    summary["by_type"] = _type_verdicts(by_type, ranked, bootstrap_draws, seed, falsification)
    summary["sentence"] = sentence(summary)
    summary.update(
        null=NULL_WORDS,
        score=SCORE_WORDS,
        rule=RULE_WORDS if falsification == "point" else INTERVAL_RULE_WORDS,
        falsification=falsification,
    )
    return NullTest(table, by_type, summary)


#: The running columns, added once the rows are in drilling order.
_RUNNING = {"below_null", "cumulative_log_bayes_factor", "cumulative_below_null"}


def _type_verdicts(
    by_type: pd.DataFrame, ranked, draws: int, seed: int, falsification: str
) -> dict[str, Any]:
    """Each deposit type's verdict over the holes whose model drew a realisation of it."""

    names = list(dict.fromkeys(name for hole in ranked for name in hole.type_names))
    found = {}
    for k, name in enumerate(names):
        rows = by_type[by_type.deposit_type == name]
        found[name] = {
            **summed_verdict(
                rows.log_bayes_factor.to_numpy(float),
                draws=draws,
                rng=np.random.default_rng((seed, STREAM, 1 + k)),
                falsification=falsification,
            ),
            "realisations": int(rows.realisations.sum()),
        }
    return found


def sentence(summary: dict[str, Any]) -> str:
    """The verdict in plain words, as the run's note and the package's summary open with it."""

    verdict = summary["verdict"]
    if verdict == UNTESTED:
        holes = summary["holes"]
        return (
            "The target model is not tested against the null: "
            + (
                "no drilled hole was predicted without itself"
                if not holes
                else "only one drilled hole was predicted without itself, and the reading of a "
                "target and the base rate are estimated from the other holes"
            )
            + "."
        )
    low, high = summary["interval"]
    figures = (
        f"summed log Bayes factor {summary['log_bayes_factor']:+.1f}, 5-95 % {low:+.1f} to "
        f"{high:+.1f} over resampled holes, at or below zero in "
        f"{summary['share_of_resamples_at_or_below_null']:.0%} of resamples"
    )
    holes = (
        f"{summary['holes']} drilled holes, each predicted by a model built without it "
        f"({summary['mineralised_intervals']} of {summary['intervals']} intervals mineralised)"
    )
    if verdict == FALSIFIED:
        return (
            "TARGETS NOT SUPPORTED: the drilled holes falsify the calculation's target model. "
            f"Over {holes}, the realisations explain which intervals are mineralised worse than "
            f"a null that knows no target and puts every interval at the base rate ({figures}). "
            "Its target volumes, and the holes designed on them, are not supported by the "
            "drilling."
        )
    if verdict == BEATS:
        return (
            f"The drilled holes support the calculation's target model: over {holes}, the "
            "realisations explain which intervals are mineralised better than a null that knows "
            f"no target ({figures})."
        )
    return (
        f"The drilled holes do not yet tell the calculation's target model from a null that knows "
        f"no target: over {holes}, the realisations explain the intervals at least as well as "
        f"the null, but not in enough of the resampled holes ({figures}); the drilling neither "
        "supports nor falsifies the targets."
    )


def renewed_decision(drawn: dict[str, Any], record: dict[str, Any], *, file: str) -> dict[str, Any]:
    """What the decision outputs say once the deposit types are renewed: the verdict on the
    renewed types' realisations in the hold-out (``drawn``, a :func:`summed_verdict`), since the
    targets are now theirs, with the renewal (``record``, ``deposit_type_link.rejuvenation``'s)
    named in the sentence."""

    verdict = drawn["verdict"]
    head = (
        f"The holes falsified the leading deposit types ({', '.join(record['leading'])}), so the "
        f"realisations were drawn again from {', '.join(record['brought_in'])}; in the hold-out "
        "the realisations of those types "
    )
    words = {
        FALSIFIED: "explain the holes worse than the null too, so the renewed targets are not "
        "supported by the drilling either",
        BEATS: "explain the holes better than the null",
        NOT_DISTINGUISHED: "are not told from the null by the holes",
        UNTESTED: "were too few to be tested against the null",
    }[verdict]
    figures = (
        ""
        if drawn.get("log_bayes_factor") is None
        else f" (summed log Bayes factor {drawn['log_bayes_factor']:+.1f} over "
        f"{drawn['holes']} holes)"
    )
    sentence = f"{head}{words}{figures}; the renewed realisations are not held out again."
    if verdict == FALSIFIED:
        sentence = f"TARGETS NOT SUPPORTED: {sentence}"
    return {**decision({"verdict": verdict, "sentence": sentence}, file=file), "renewed": True}


def decision(summary: dict[str, Any], *, file: str) -> dict[str, Any]:
    """What every decision output of the run says of the target model: the verdict, whether the
    drilling supports the targets (``None`` where it neither supports nor falsifies them) and the
    sentence, with the file that holds the test."""

    verdict = summary["verdict"]
    supported = {FALSIFIED: False, BEATS: True}.get(verdict)
    return {
        "verdict": verdict,
        "targets_supported": supported,
        "sentence": summary["sentence"],
        "file": file,
    }
