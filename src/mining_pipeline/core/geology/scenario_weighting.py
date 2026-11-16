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

from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.core.drilling.validation import brier_score, log_score

__all__ = [
    "LoggedClasses",
    "drill_log_likelihood",
    "held_out_scores",
    "leave_one_hole_out",
    "posterior_weights",
]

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
