"""Weighting alternative geological models by how well they predict the drill logs.

Each realisation of the geological model is a full set of assumptions (contact dips, unit
order, contact positions, cover). Its weight is the chance it gives to the classes actually
logged down the holes, with every hole's uncertain position averaged out:

    L_h(r) = (1/C) sum_c prod_j [ (1 - e_h) 1(u_j = g_rc(x_j)) + e_h/(K-1) 1(u_j != g_rc(x_j)) ]^(l_j / lambda)

``e_h`` is the hole's logging error rate (from verifying its transcription and the logging
itself), ``K`` the number of classes, ``c`` a draw of the hole's collar and trajectory and
``l_j / lambda`` tempers each interval by its length over a correlation length, so ten one-metre
intervals of one rock are not ten independent observations. Realisations are equally likely a
priori, which makes the posterior weights importance weights of the prior sample.

The weights are relative plausibilities within this set of models under these assumptions. They
do not make any one model true, and a set whose effective sample size collapses to one or two
models says the prior sample was too narrow, not that the geology is known.

Weights only compare the models with each other. Whether the set as a whole has learnt anything
from the map is tested against a forecast with no structure at all: each withheld hole forecast
by the class frequencies the other holes logged, with no position, contact or unit in it. A set
of models that forecasts withheld holes no better than that, however it is weighted, misses the
geology the holes went through (the falsification test of Mern et al. 2024, "Intelligent
prospector v2.0", arXiv:2410.10610, which keeps such a structure-free hypothesis beside the
drafted ones).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.core.drilling.validation import brier_score, log_score

__all__ = [
    "KISH_BASIS",
    "LogEvidence",
    "LoggedClasses",
    "drill_log_likelihood",
    "effective_size",
    "effective_size_record",
    "held_out_scores",
    "leave_one_hole_out",
    "posterior_weights",
    "tempered_update",
    "weights_without",
]

#: What the effective sample size of a set of weights measures.
KISH_BASIS = (
    "Kish's effective sample size, (sum w)^2 / sum w^2 (Kish 1965, Survey Sampling; Kong, Liu "
    "and Wong 1994, JASA 89, 278-288): the number of equally weighted scenarios the weights are "
    "worth"
)
#: What the divergence of a set of weights from the prior's measures.
DIVERGENCE_BASIS = (
    "KL(posterior || prior) in nats, sum w log(w / p) (Kullback and Leibler 1951, Annals of "
    "Mathematical Statistics 22, 79-86): how far the evidence moved the weights from the prior's, "
    "the realised counterpart of the expected information gain the designs are chosen on "
    "(core.drilling.information, Lindley 1956); zero where nothing moved them and log n where "
    "one of n scenarios takes all the weight"
)
#: The geological scenarios' prior weights.
PRIOR_BASIS = (
    "even weights, as the ensemble weighs its scenarios before any evidence: sampled jointly, as "
    "every drill specification samples them, they are a Latin-hypercube sample of the geological "
    "model's prior assumptions (geological_model.joint_scenarios), so each is equally likely and "
    "the weights are importance weights of that sample"
)
#: Why a run flags weights worth fewer than its flag fraction of the scenarios.
FLAG_BASIS = (
    "A weighted sample worth less than half its size is degenerate: sequential Monte Carlo "
    "resamples at that point (Del Moral, Doucet and Jasra 2006, JRSS B 68, 411-436; Doucet and "
    "Johansen 2011, A tutorial on particle filtering and smoothing, Oxford Handbook of Nonlinear "
    "Filtering, 656-704). Few scenarios carrying the weight say the scenario set is too narrow "
    "for the data, not that the geology is known"
)
#: Why the magnetic likelihood is tempered as the drill logs' is.
TEMPERING_BASIS = (
    "The magnetic likelihood is raised to the largest power alpha <= 1 that keeps the weights' "
    "effective sample size at least likelihood.minimum_ess_fraction of the scenarios, the rule "
    "the drill logs' likelihood follows: every geological scenario is wrong in detail, and "
    "thousands of readings would otherwise let one scenario take all the weight on differences "
    "no scenario is entitled to (a power likelihood for a misspecified model, Grunwald and van "
    "Ommen 2017, Bayesian Analysis 12, 1069-1103; Holmes and Walker 2017, Biometrika 104, "
    "497-503). Choosing the power by the effective sample size is the adaptive tempering of "
    "sequential Monte Carlo (Jasra, Stephens, Doucet and Tsagaris 2011, Scandinavian Journal of "
    "Statistics 38, 1-22); taking it as the final power is judgement"
)

#: A prediction outside the model (no unit there in that realisation) carries no information.
OUTSIDE = -1


@dataclass(frozen=True)
class LoggedClasses:
    """Logged class per depth sample: the hole it belongs to, the class and its length."""

    hole: np.ndarray
    observed: np.ndarray
    length_m: np.ndarray

    def __post_init__(self) -> None:
        n = len(self.observed)
        if len(self.hole) != n or len(self.length_m) != n:
            raise ValueError("hole, observed class and length must align")
        if (np.asarray(self.length_m, dtype=float) <= 0).any():
            raise ValueError("logged sample lengths must be positive")

    @property
    def holes(self) -> list:
        return list(dict.fromkeys(np.asarray(self.hole).tolist()))


def _point_log_probability(predicted, observed, error, categories):
    match = predicted == observed[None, None, :]
    outside = predicted == OUTSIDE
    hit = np.log1p(-error)
    miss = np.log(error / (categories - 1))
    return np.where(outside, -np.log(categories), np.where(match, hit, miss))


def drill_log_likelihood(
    predicted,
    logs: LoggedClasses,
    *,
    categories: int,
    error_by_hole: dict | float,
    correlation_length_m: float,
):
    """Per-realisation, per-hole log-likelihood (R, H) in nats.

    ``predicted`` is (R, C, J): the class each realisation ``r`` puts at sample ``j`` along
    position draw ``c``, or ``OUTSIDE``.
    """

    from scipy.special import logsumexp

    prediction = np.asarray(predicted)
    if prediction.ndim != 3 or prediction.shape[2] != len(logs.observed):
        raise ValueError("predictions are (realisations, position draws, logged samples)")
    if categories < 2 or not correlation_length_m > 0:
        raise ValueError("at least two classes and a positive correlation length are needed")
    observed = np.asarray(logs.observed)
    holes = np.asarray(logs.hole)
    tempered = np.asarray(logs.length_m, dtype=float) / correlation_length_m
    result = np.zeros((prediction.shape[0], len(logs.holes)))
    for index, hole in enumerate(logs.holes):
        mine = holes == hole
        error = float(error_by_hole[hole] if isinstance(error_by_hole, dict) else error_by_hole)
        if not 0.0 < error < (categories - 1) / categories:
            raise ValueError(f"hole {hole}: logging error must lie strictly inside (0, 1 - 1/K)")
        point = _point_log_probability(prediction[:, :, mine], observed[mine], error, categories)
        per_draw = np.sum(point * tempered[mine][None, None, :], axis=2)
        result[:, index] = logsumexp(per_draw, axis=1) - np.log(prediction.shape[1])
    return result


def _normalised(score):
    weights = np.exp(score - score.max())
    return weights / weights.sum()


def posterior_weights(log_likelihood, prior=None, *, exclude=None, minimum_ess_fraction=None):
    """Normalised weights, their effective sample size ``1 / sum w^2`` and the temperature.

    ``exclude`` is a column index (hole), or a list of them, left out of the likelihood, for
    hold-out checks.

    Every geological model here is structurally wrong in detail, and hundreds of logged samples
    then let a single realisation take all the weight on differences no model is entitled to.
    With ``minimum_ess_fraction`` the likelihood is raised to the largest power ``alpha <= 1``
    that keeps the effective sample size at least that fraction of the realisations (a power,
    or tempered, posterior). ``alpha`` is returned so the strength of the update is on record.
    """

    ll = np.asarray(log_likelihood, dtype=float)
    total = ll.sum(axis=1)
    if exclude is not None:
        total = total - ll[:, np.atleast_1d(exclude)].sum(axis=1)
    log_prior = np.zeros(len(total)) if prior is None else np.log(np.asarray(prior, dtype=float))

    def tempered(alpha):
        weights = _normalised(alpha * total + log_prior)
        return weights, float(1.0 / np.sum(weights**2))

    weights, effective = tempered(1.0)
    alpha = 1.0
    if minimum_ess_fraction is not None and len(total) > 1:
        target = float(minimum_ess_fraction) * len(total)
        if effective < target:
            low, high = 0.0, 1.0
            for _ in range(60):
                middle = (low + high) / 2
                if tempered(middle)[1] >= target:
                    low = middle
                else:
                    high = middle
            alpha = low
            weights, effective = tempered(alpha)
    return weights, effective, alpha


def effective_size(weights) -> float:
    """Kish's effective sample size of ``weights``, (sum w)^2 / sum w^2 (``KISH_BASIS``)."""

    w = np.asarray(weights, dtype=float)
    return float(w.sum() ** 2 / np.sum(w**2))


def tempered_update(prior, log_likelihood, *, minimum_ess_fraction: float):
    """``prior`` weights times a likelihood raised to the largest power ``alpha <= 1`` that keeps
    the effective sample size at least ``minimum_ess_fraction`` of the scenarios
    (:func:`posterior_weights`), as the normalised weights, their effective sample size,
    ``alpha`` and the effective sample size the untempered likelihood would leave."""

    p = np.asarray(prior, dtype=float)
    ll = np.asarray(log_likelihood, dtype=float)
    # A scenario the prior already gives no weight keeps none.
    with np.errstate(divide="ignore"):
        log_prior = np.log(p / p.sum())
        weights, ess, alpha = posterior_weights(
            ll[:, None], prior=p / p.sum(), minimum_ess_fraction=minimum_ess_fraction
        )
    return weights, ess, alpha, effective_size(_normalised(ll + log_prior))


def effective_size_record(
    stages: dict[str, np.ndarray],
    untempered: dict[str, tuple[float, float]],
    *,
    flag_fraction: float,
) -> dict[str, Any]:
    """How far the evidence moved the scenario weights at each stage and how many scenarios
    they are still worth, and the flag.

    ``stages`` maps each stage (``drill_logs``, then ``with_magnetics`` where the magnetic
    likelihood weighs them) to the weights the run uses after it; ``untempered`` maps a tempered
    stage to the effective sample size its likelihood would leave untempered and the power it
    was raised to. Each stage records its effective sample size under its own name and its
    divergence from the prior's even weights (``<stage>_kl_nats``, ``DIVERGENCE_BASIS``). A stage
    whose weights are worth fewer than ``flag_fraction`` of the scenarios is flagged, and
    ``finding`` says so in words; ``reading`` says how the two measures read together wherever
    the evidence moved the weights at all.
    """

    from mining_pipeline.core.drilling.information import realised_information

    scenarios = len(next(iter(stages.values())))
    sizes = {stage: effective_size(weights) for stage, weights in stages.items()}
    moved = {stage: realised_information(weights) for stage, weights in stages.items()}
    threshold = float(flag_fraction) * scenarios
    flagged = [stage for stage, value in sizes.items() if value < threshold]
    record: dict[str, Any] = {
        "measure": KISH_BASIS,
        "divergence": DIVERGENCE_BASIS,
        "prior": PRIOR_BASIS,
        "scenarios": scenarios,
        **sizes,
        **{f"{stage}_kl_nats": value for stage, value in moved.items()},
        "kl_ceiling_nats": math.log(scenarios),
        **{f"{stage}_untempered": float(value) for stage, (value, _) in untempered.items()},
        **{f"{stage}_temperature": float(alpha) for stage, (_, alpha) in untempered.items()},
        "flag_fraction": float(flag_fraction),
        "flag_below": threshold,
        "flag_basis": FLAG_BASIS,
        "flagged": flagged,
        "finding": None,
        "reading": None,
    }
    label = {"drill_logs": "the drill logs", "with_magnetics": "the drill logs and magnetics"}
    if any(value > 0 for value in moved.values()):
        record["reading"] = (
            "The evidence moved the geological scenarios' weights "
            + "; ".join(
                f"{moved[stage]:.2f} nats from the prior's even weights after "
                f"{label.get(stage, stage)}, leaving them worth {sizes[stage]:.1f} of {scenarios}"
                for stage in stages
            )
            + f" (the divergence is {math.log(scenarios):.2f} nats where one scenario takes all "
            "the weight). Read together: a large divergence with a small effective sample size "
            "warns that the prior scenario set is too narrow, the evidence having found little in "
            "it to agree with; a large divergence that leaves many scenarios in play says the "
            "evidence moved the weights broadly"
        )
    if flagged:
        stage = flagged[-1]
        text = (
            f"the geological scenarios' weights after {label.get(stage, stage)} are worth "
            f"{sizes[stage]:.1f} of {scenarios} equally weighted scenarios (Kish's effective "
            f"sample size), fewer than {flag_fraction:.0%} of them"
        )
        if stage in untempered:
            value, alpha = untempered[stage]
            text += (
                f"; untempered, the likelihood would leave {value:.1f}, and it was raised to the "
                f"power {alpha:.3g} to keep more in play"
            )
        record["finding"] = (
            text + ". So few scenarios carry the weight because the scenario set is too narrow "
            "for what the data say, not because the geology is known: more and more varied "
            "scenarios are needed before the weights can single one out"
        )
    return record


def _forecast(predicted, weights, categories):
    """Class probabilities per logged sample (J, K), averaging draws within each realisation."""

    prediction = np.asarray(predicted)
    probabilities = np.zeros((prediction.shape[2], categories))
    for k in range(categories):
        share = (prediction == k).mean(axis=1)
        probabilities[:, k] = weights @ share
    outside = 1.0 - probabilities.sum(axis=1)
    return probabilities + outside[:, None] / categories


def _class_frequencies(observed, length_m, categories):
    """Each class's share of the logged length (K,), or None where nothing was logged."""

    total = float(np.sum(length_m))
    if total <= 0:
        return None
    return np.bincount(observed, weights=length_m, minlength=categories) / total


def leave_one_hole_out(
    predicted,
    logs: LoggedClasses,
    log_likelihood,
    *,
    categories: int,
    minimum_ess_fraction=None,
):
    """Forecast each hole from the weights fitted to every other hole, against the prior and a
    forecast with no structure.

    The prior forecast weights every realisation equally. Skill is ``1 - Brier_posterior /
    Brier_prior``: positive when learning from the other holes improves the forecast of the
    withheld one, negative when it makes it worse.

    The structure-free forecast (``brier_null``, ``log_score_null``) gives every sample of the
    withheld hole the same class probabilities: each class's share of the length the other holes
    logged, the same holes the posterior learns from, weighted by sample length as the
    likelihood weights them. It knows the classes' proportions and nothing of where they lie.
    A class no other hole logged has probability zero there and is scored so: the Brier score is
    bounded, so it costs that hole at most what a model ruling the class out would, and no floor
    is added that would claim a chance the other holes never showed. The log score keeps its own
    numerical floor (``validation.log_score``), as it does for the models' forecasts. Where no
    other hole was logged (a single logged hole) there are no frequencies to forecast from, and
    the hole has no structure-free score.
    """

    import pandas as pd

    prediction = np.asarray(predicted)
    observed = np.asarray(logs.observed)
    holes = np.asarray(logs.hole)
    lengths = np.asarray(logs.length_m, dtype=float)
    count = prediction.shape[0]
    prior = np.full(count, 1.0 / count)
    rows = []
    for index, hole in enumerate(logs.holes):
        mine = holes == hole
        weights, ess, alpha = posterior_weights(
            log_likelihood, exclude=index, minimum_ess_fraction=minimum_ess_fraction
        )
        held = prediction[:, :, mine]
        posterior_forecast = _forecast(held, weights, categories)
        prior_forecast = _forecast(held, prior, categories)
        brier_posterior = brier_score(posterior_forecast, observed[mine])
        brier_prior = brier_score(prior_forecast, observed[mine])
        frequencies = _class_frequencies(observed[~mine], lengths[~mine], categories)
        null_forecast = None if frequencies is None else np.tile(frequencies, (int(mine.sum()), 1))
        rows.append(
            {
                "hole_id": hole,
                "samples": int(mine.sum()),
                "effective_sample_size_without_hole": ess,
                "temperature_without_hole": alpha,
                "brier_posterior": brier_posterior,
                "brier_prior": brier_prior,
                "brier_null": None
                if null_forecast is None
                else brier_score(null_forecast, observed[mine]),
                "brier_skill": 1.0 - brier_posterior / brier_prior if brier_prior > 0 else None,
                "log_score_posterior": log_score(posterior_forecast, observed[mine]),
                "log_score_prior": log_score(prior_forecast, observed[mine]),
                "log_score_null": None
                if null_forecast is None
                else log_score(null_forecast, observed[mine]),
            }
        )
    return pd.DataFrame(rows)


def held_out_scores(scored) -> dict[str, Any]:
    """The mean held-out Brier score of the weighted, equal-weight and structure-free forecasts
    over ``scored`` (rows of :func:`leave_one_hole_out`), and whether the models beat the
    structure-free forecast under either weighting.

    The three means are taken over the same holes, so they compare. The structure-free mean is
    ``None`` where a scored hole has no structure-free score (no other hole was logged), and the
    comparison is then not made; with no scored hole nothing is. Where the models beat it under
    neither weighting, ``finding`` says so in words; otherwise it is ``None``.
    """

    found: dict[str, Any] = dict.fromkeys(
        ("weighted", "equal", "structure_free", "beats", "finding")
    )
    if not len(scored):
        return found
    weighted = float(scored["brier_posterior"].mean())
    equal = float(scored["brier_prior"].mean())
    null = scored["brier_null"].astype(float)
    structure_free = float(null.mean()) if null.notna().all() else None
    beats = None if structure_free is None else min(weighted, equal) < structure_free
    found.update(weighted=weighted, equal=equal, structure_free=structure_free, beats=beats)
    if beats is False:
        found["finding"] = (
            f"the geological scenario set does not beat a structure-free forecast: over "
            f"{len(scored)} held-out holes the drill-log weights score a mean Brier of "
            f"{weighted:.2f} and equal weights {equal:.2f}, where the class frequencies the other "
            f"holes logged score {structure_free:.2f}; the models forecast the holes no better "
            "than the logged proportions without any geology, so the scenarios miss what the "
            "holes went through"
        )
    return found


@dataclass(frozen=True)
class LogEvidence:
    """What a run's weighting of the geological scenarios by the drill logs rests on, kept so
    that a model built without some holes weighs the scenarios as the run would have without
    their logs (:func:`weights_without`).

    ``predicted`` is the class each realisation gives each logged sample at each position draw
    (realisations, draws, samples), ``logged`` the samples, ``log_likelihood`` each
    realisation's log-likelihood per logged hole in ``logged.holes`` order, ``unscored`` the
    holes the run's decision to apply the log weights does not score (those whose logs shaped
    the models, and the blind tests), and ``magnetic_log_likelihood`` the magnetic readings'
    log-likelihood that weighs the scenarios after the logs, where one does.
    """

    predicted: np.ndarray
    logged: LoggedClasses
    log_likelihood: np.ndarray
    categories: int
    minimum_ess_fraction: float
    unscored: frozenset[str]
    magnetic_log_likelihood: np.ndarray | None = None


def weights_without(evidence: LogEvidence, exclude) -> tuple[np.ndarray, bool]:
    """The scenario weights, and whether the log weights are applied, of a run whose drill logs
    lacked the holes in ``exclude``.

    The decision to apply the log weights is the run's (``drill_ensemble``): they are applied
    only where they forecast the scored holes better than equal weights, each scored hole
    forecast by the weights of every other hole (:func:`leave_one_hole_out`). Here it is taken
    again over the remaining holes alone, so a withheld hole neither weighs the scenarios nor
    chooses whether they are weighed. The magnetic readings then weigh them as in the run. With
    nothing excluded it gives the run's own weights.
    """

    excluded = {str(hole) for hole in exclude}
    holes = [str(hole) for hole in evidence.logged.holes]
    ll = np.asarray(evidence.log_likelihood, dtype=float)
    count = ll.shape[0]
    kept = [index for index, hole in enumerate(holes) if hole not in excluded]
    mask = ~np.isin(np.asarray(evidence.logged.hole).astype(str), sorted(excluded))
    remaining = LoggedClasses(
        hole=np.asarray(evidence.logged.hole)[mask],
        observed=np.asarray(evidence.logged.observed)[mask],
        length_m=np.asarray(evidence.logged.length_m)[mask],
    )
    loo = leave_one_hole_out(
        np.asarray(evidence.predicted)[:, :, mask],
        remaining,
        ll[:, kept],
        categories=evidence.categories,
        minimum_ess_fraction=evidence.minimum_ess_fraction,
    )
    scored = loo[~loo.hole_id.astype(str).isin(evidence.unscored)] if len(loo) else loo
    held = held_out_scores(scored)
    applied = (
        held["weighted"] is not None
        and held["equal"] is not None
        and held["weighted"] < held["equal"]
    )
    if applied:
        # Summed over the kept holes alone: subtracting a withheld hole's column from the total
        # would leave its values in the last bits of the weights.
        weights = posterior_weights(
            ll[:, kept], minimum_ess_fraction=evidence.minimum_ess_fraction
        )[0]
    else:
        weights = np.full(count, 1.0 / count)
    if evidence.magnetic_log_likelihood is not None:
        weights = tempered_update(
            weights,
            evidence.magnetic_log_likelihood,
            minimum_ess_fraction=evidence.minimum_ess_fraction,
        )[0]
    return weights, bool(applied)
