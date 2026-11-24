"""Draws of a grade model's ranges and of its composites known only within an interval.

Two parts of a grade model (:mod:`~mining_pipeline.core.drilling.grade_model`) are uncertain in
ways one kriging system cannot carry, so both are sampled and its predictions mix the draws:

* Ranges. The ellipsoid's ranges are fitted from directional variograms where an axis has
  enough pairs and declared elsewhere, and either way one value stood for them, though a few
  holes barely constrain them. Their logarithms' posterior, under the Gaussian likelihood of
  the scores of the composites with a point value and a normal prior on each centred on the
  fitted-or-declared range (:class:`SamplingSettings`), is stood for by weighted nodes
  (:func:`sample_ranges`): a slice-sampling pilot (:func:`~mining_pipeline.core.mcmc.slice_sweep`)
  and one adaptive importance step shape a proposal, and scrambled Sobol nodes from it carry
  importance weights. Sixteen independent draws left the Zuun Mo model's committed target mass
  a quarter apart between seeds; 64 weighted low-discrepancy nodes bring it within about 4 %.
  The orientation stays declared and the nugget and sill as fitted.
  Composites known only within an interval do not enter that likelihood, as they do not enter
  the variogram: the factor they would add, the chance under each range node that every one
  of them falls in its interval, has no closed form.
* Composites known only within an interval: partly below detection (between the analysed value
  and that value plus the censored bound) or converted from another instrument's scale. Under
  each range draw the composites' scores have the Gaussian prior the covariance gives, each
  composite with its own share of the nugget; the composites with a point value are observed
  and the others are only known to lie in their intervals. Each draw of that posterior
  conditions the simple kriging exactly, so a prediction is a mixture over the draws.

The interval scores are drawn by elliptical slice sampling
(:func:`~mining_pipeline.core.mcmc.elliptical_slice`), with each composite's own nugget
integrated out of its interval. A composite's score is the structured part of the field at the
composite plus the composite's own error, so the structured parts at the interval composites
are sampled, each with the chance that it plus a normal error of the composite's nugget variance
falls in the interval as its likelihood, and each error is then drawn from that normal truncated
to the interval. Every draw of a score therefore lies in its interval, and the pair is an exact
draw of the posterior that samples the scores under an indicator of their intervals. That
indicator form mixed far worse on the Zuun Mo composites of 3 November 2026: three partly
censored composites with intervals under a tenth of a score wide held every move of their
holes, and the worst composites' effective sample sizes were 3 in 3,000 moves, against 13 to 17
(medians 58 to 70) in the integrated form. A composite with no nugget share keeps the indicator.

Composites with no chain of correlation between them are independent under a compactly
supported covariance (:func:`~mining_pipeline.core.geostatistics.covariance_components`), and
so are independent chains and the posteriors under different range draws. Every such group of
every chain under every range draw is a block of its own, and one vectorised elliptical slice
move advances them all, each on its own ellipse.
"""

from __future__ import annotations

import dataclasses
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, fields
from typing import Any

import numpy as np

from mining_pipeline.core.geostatistics import (
    JITTER,
    CovarianceModel,
    KrigingSystem,
    covariance_components,
)
from mining_pipeline.core.mcmc import effective_sample_size, elliptical_slice, slice_sweep

__all__ = ["ModelDraw", "SamplingSettings", "draw_models", "sample_latent", "sample_ranges"]

AXES = ("major", "semi_major", "minor")

#: Below this nugget standard deviation a composite's interval is an indicator of its score.
_NO_NUGGET_SD = 1e-9


@dataclass(frozen=True)
class SamplingSettings:
    """``grade_model.sampling``, read by :meth:`read`; every value is a judgement. The
    measurements quoted are on the Zuun composites of the blind-test run of 3 November 2026.

    * ``range_draws`` (64): range nodes, a power of two; 0 keeps the fitted-or-declared ranges
      alone. Each node is a kriging system of its own, so a prediction's cost grows with them.
      Mo's down-dip range is broad in the posterior (a log standard deviation near 0.6). The
      target mass its model commits (information times exceedance, summed over the cells) and
      its informed cells then differed between five seeds by a standard deviation of 4.2 % and
      4.1 % of their means with 64 nodes, 7.2 % and 5.2 % with 32, and 25 % with 16
      independent draws; nearly all of it is the nodes' own scramble, which fell from about
      9 % at 32 nodes.
    * ``range_proposal_points`` (256): Sobol points of the adaptive step that measures the
      posterior's moments for the nodes' proposal; each costs one likelihood, not a kriging
      system. With 64 the moments, and so the nodes' weights, varied more between seeds.
    * ``range_prior_log_sd`` (ln 2): the standard deviation of each log range's prior, so the
      prior puts the range within a factor of two of the fitted-or-declared range with about
      two chances in three and within a factor of four with 95 %. A fitted range from a few
      holes is uncertain by about that much (Zuun's Mo down-dip range was fitted at 588 m
      against a declared 200 m, its Ag range at 29 m from two holes); the prior is broad
      enough that pairs within the range move the draws, and narrow enough that an axis no
      pair constrains stays near its declared value rather than wandering to ranges nothing
      supports. Its centre comes from the same scores the likelihood reads, so the data count
      twice, mildly, for a prior this broad.
    * ``range_burn_in`` (10) and ``range_pilot_sweeps`` (24): sweeps of the slice sampler
      before its pilot draws and of the pilot itself, which only shapes the proposal the nodes
      are drawn from; the weights make the nodes stand for the posterior whatever the pilot.
    * ``censored_draws`` (1): independent chains of the interval composites' scores under each
      range node, each giving one draw, so 64 draws in all. With the range nodes held, the
      draws moved Mo's committed mass by about 2 % and its informed cells by 1 % between seeds.
    * ``censored_burn_in`` (300): elliptical slice moves of every chain from the conditional
      mean to its draw. Mo's chains needed a median of 12 moves per independent draw, 74 at
      the 90th percentile and about 210 at most.
    * ``censored_redraw_moves`` (100): moves of every chain from the model's own draw to a draw
      without withheld holes. It starts from a posterior that differs only near those holes.
    """

    range_draws: int = 64
    range_prior_log_sd: float = math.log(2.0)
    range_burn_in: int = 10
    range_pilot_sweeps: int = 24
    range_proposal_points: int = 256
    censored_draws: int = 1
    censored_burn_in: int = 300
    censored_redraw_moves: int = 100

    @classmethod
    def read(cls, declared: dict[str, Any] | None) -> SamplingSettings:
        values = {k: v for k, v in (declared or {}).items() if k != "basis"}
        known = {f.name for f in fields(cls)}
        unknown = sorted(set(values) - known)
        if unknown:
            raise ValueError(f"grade_model sampling has unknown settings {unknown}")
        parsed: dict[str, Any] = {}
        for name, value in values.items():
            if name == "range_prior_log_sd":
                parsed[name] = float(value)
                continue
            if isinstance(value, bool) or float(value) != int(value):
                raise ValueError(f"grade_model sampling.{name} must be a whole number")
            parsed[name] = int(value)
        settings = cls(**parsed)
        if min(settings.range_burn_in, settings.range_draws) < 0:
            raise ValueError("grade_model sampling counts cannot be negative")
        for name in ("range_draws", "range_proposal_points"):
            count = getattr(settings, name)
            if count & (count - 1) or (name == "range_proposal_points" and count < 2):
                raise ValueError(
                    f"grade_model sampling.{name} is a power of two: Sobol points keep their "
                    "balance only in such counts"
                )
        if min(settings.censored_draws, settings.range_pilot_sweeps) < 1:
            raise ValueError("grade_model sampling needs a censored chain and a pilot sweep")
        if min(settings.censored_burn_in, settings.censored_redraw_moves) < 1:
            raise ValueError("grade_model sampling needs at least one move per censored draw")
        if not (math.isfinite(settings.range_prior_log_sd) and settings.range_prior_log_sd > 0):
            raise ValueError("grade_model sampling.range_prior_log_sd must be positive")
        return settings

    def record(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass(frozen=True)
class ModelDraw:
    """One range node of an element model: its covariance and ``weight``; in each row of
    ``latent`` (draws, composites) the composites' scores, the point composites' own and a draw
    of the others'; and in ``structure`` the structured part each row's chain stood at under the
    interval composites (NaN elsewhere), from which a redraw without withheld holes starts. The
    rows share the node's weight equally."""

    model: CovarianceModel
    latent: np.ndarray
    structure: np.ndarray
    weight: float = 1.0


def _shaped(model: CovarianceModel, log_ranges) -> CovarianceModel:
    """``model`` with the major, semi-major and minor ranges ``exp(log_ranges)``."""

    major, semi, minor = (float(v) for v in np.exp(log_ranges))
    assert model.anisotropy is not None
    shape = dataclasses.replace(
        model.anisotropy, semi_major_ratio=semi / major, minor_ratio=minor / major
    )
    return CovarianceModel(model.kind, model.sill, major, model.nugget, shape)


def _weighted_quantile(values: np.ndarray, weights: np.ndarray, level: float) -> float:
    order = np.argsort(values)
    cumulative = np.cumsum(weights[order]) - 0.5 * weights[order]
    return float(np.interp(level, cumulative / weights.sum(), values[order]))


#: The degrees of freedom of the Student t the posterior's moments are measured through, and
#: how much wider than the pilot's its covariance is: heavy tails and a wide spread, so no part
#: of the posterior the short pilot missed is weighted far beyond the others.
_PROPOSAL_FREEDOM = 5.0
_PILOT_WIDENING = 2.0

#: The degrees of freedom of the Student t the range nodes are drawn from, whose covariance is
#: the posterior's: tails a little heavier than a normal's, so the nodes' weights stay even
#: where the posterior's tails are heavier than a normal's too.
_NODE_FREEDOM = 10.0

#: The least standard deviation, in log range, of the moment-measuring proposal along any axis,
#: so an axis the short pilot barely moved is still searched over a few per cent of its range;
#: and the much smaller least one of the nodes' proposal, whose moments are measured.
_PROPOSAL_FLOOR = 0.05
_NODE_FLOOR = 0.01


def sample_ranges(
    points,
    scores,
    error_variance,
    model: CovarianceModel,
    settings: SamplingSettings,
    rng: np.random.Generator,
) -> tuple[list[CovarianceModel], np.ndarray, dict[str, Any]]:
    """Weighted range nodes standing for the posterior of ``model``'s three ranges.

    The composites at ``points`` covary by the model's structured part and each has its own
    ``error_variance`` (its share of the nugget), as the kriging uses them. A short
    slice-sampling pilot chain (Neal 2003) finds where the log ranges' posterior lies; a wide
    Student t around it, weighted by the posterior over ``range_proposal_points`` Sobol points,
    measures the posterior's mean and covariance (one adaptive importance step, Cappé et al.
    2004, "Population Monte Carlo", Journal of Computational and Graphical Statistics 13,
    907-929). The nodes are a scrambled Sobol set (Owen 1997, "Scrambled net variance for
    integrals of smooth functions", Annals of Statistics 25, 1541-1562) carried through a Student
    t with those moments, each weighted by the posterior's density over the proposal's, the
    weights summing to one (self-normalised importance sampling). The weights keep the nodes a
    sample of the posterior whatever the proposal; a low-discrepancy set covers it far more
    evenly than independent draws, so the predictions' Monte Carlo error falls much faster with
    the number of nodes, and a proposal shaped on the posterior keeps the weights even, so few
    nodes are wasted. Only the nodes are kriging systems: the pilot's and the proposal's points
    cost one likelihood each. A range whose kriging system cannot be built has no likelihood
    and weighs nothing. Returns ``settings.range_draws`` models, their weights and a record of
    the sampler; ``ValueError`` where the fitted-or-declared ranges, or every proposal point or
    every node, have no likelihood, naming the step and what the kriging systems failed with.
    """

    from scipy.stats import qmc, t

    centre = np.log(np.asarray(model.ranges_m, dtype=float))
    spread = settings.range_prior_log_sd
    y = np.asarray(scores, dtype=float)
    if not np.isfinite(y).all():
        raise ValueError("grade model range sampling: a composite with a point value has no score")
    failures: Counter[str] = Counter()

    def log_density(log_ranges) -> float:
        prior = -0.5 * float(np.sum(((np.asarray(log_ranges) - centre) / spread) ** 2))
        try:
            shaped = dataclasses.replace(_shaped(model, log_ranges), nugget=0.0)
            system = KrigingSystem.build(points, shaped, error_variance)
        except (np.linalg.LinAlgError, ValueError) as error:
            failures[f"{type(error).__name__}: {error}"] += 1
            return -math.inf
        value = prior + system.log_likelihood(y)
        if not math.isfinite(value):
            failures["the likelihood is not finite"] += 1
            return -math.inf
        return value

    def refused(where: str, tried: int, before: Counter[str]) -> ValueError:
        # A range with no kriging system has no likelihood, and without one the nodes have no
        # weights: the error says which step met it and what the systems failed with.
        reasons = failures - before
        listed = "; ".join(f"{reason} ({count} times)" for reason, count in reasons.most_common(3))
        errors = np.asarray(error_variance, dtype=float)
        return ValueError(
            f"grade model range sampling, {where}: none of the {tried} ranges tried gives the "
            f"{len(y)} composites with a point value (error variances {errors.min():.3g} to "
            f"{errors.max():.3g}) a finite likelihood, so no range can be weighted "
            f"({listed or 'each likelihood was infinite'})"
        )

    x = centre.copy()
    current = log_density(x)
    if not math.isfinite(current):
        raise refused(f"at the fitted-or-declared ranges {list(model.ranges_m)} m", 1, Counter())
    sweeps = settings.range_burn_in + settings.range_pilot_sweeps
    chain = np.empty((sweeps, 3))
    evaluations = 1
    for sweep in range(sweeps):
        x, current, used = slice_sweep(x, log_density, current, np.full(3, spread), rng)
        chain[sweep] = x
        evaluations += used
    pilot = chain[settings.range_burn_in :]
    middle = pilot.mean(axis=0)
    covariance = np.atleast_2d(np.cov(pilot.T)) if len(pilot) > 1 else np.zeros((3, 3))

    def weighted_nodes(where, count, middle, covariance, freedom, widen, floor):
        """Sobol nodes through a Student t of ``covariance`` times ``widen``, and their
        normalised importance weights; a node with no likelihood weighs nothing."""

        nonlocal evaluations
        covariance = widen * covariance + floor**2 * np.eye(3)
        # A Student t of this scale has the covariance asked for.
        factor = np.linalg.cholesky(covariance * (freedom - 2.0) / freedom)
        sobol = qmc.Sobol(3, scramble=True, seed=rng)
        unit = np.clip(sobol.random_base2(int(round(math.log2(count)))), 1e-12, 1 - 1e-12)
        whitened = t.ppf(unit, freedom)
        nodes = middle + whitened @ factor.T
        log_proposal = t.logpdf(whitened, freedom).sum(axis=1)
        before = failures.copy()
        density = np.array([log_density(node) for node in nodes])
        evaluations += count
        usable = np.isfinite(density) & np.isfinite(log_proposal)
        if not usable.any():
            raise refused(where, count, before)
        log_weight = np.where(usable, density - log_proposal, -np.inf)
        weights = np.exp(log_weight - log_weight[usable].max())
        return nodes, weights / weights.sum()

    # One adaptive step (Cappe et al. 2004): a wide proposal from the pilot, weighted by the
    # posterior, gives the posterior's mean and covariance far better than the short pilot;
    # the nodes are then drawn from a proposal with those moments, so their weights are even.
    trial, trial_weights = weighted_nodes(
        "the adaptive step's proposal points",
        settings.range_proposal_points,
        middle,
        covariance,
        _PROPOSAL_FREEDOM,
        _PILOT_WIDENING,
        _PROPOSAL_FLOOR,
    )
    middle = trial_weights @ trial
    covariance = np.cov(trial.T, aweights=trial_weights, bias=True)
    nodes, weights = weighted_nodes(
        "the range nodes", settings.range_draws, middle, covariance, _NODE_FREEDOM, 1.0, _NODE_FLOOR
    )
    ranges = np.exp(nodes)
    record = {
        "draws": int(len(nodes)),
        "method": "importance-weighted scrambled Sobol nodes from a slice-sampling pilot",
        "prior_centre_m": [float(v) for v in model.ranges_m],
        "prior_log_sd": spread,
        "likelihood": "Gaussian, of the scores of the composites with a point value",
        "composites": int(len(y)),
        "pilot_sweeps": int(len(pilot)),
        "density_evaluations": evaluations,
        "ranges_without_likelihood": int(sum(failures.values())),
        "pilot_effective_sample_size": dict(
            zip(AXES, (float(v) for v in effective_sample_size(pilot[None])), strict=True)
        ),
        "proposal_points": int(len(trial)),
        "proposal_effective_sample_size": float(1.0 / np.sum(trial_weights**2)),
        "weights": {
            "effective_sample_size": float(1.0 / np.sum(weights**2)),
            "largest": float(weights.max()),
            "basis": "Kish's effective sample size of the nodes' importance weights",
        },
        "ranges_m": {
            axis: {
                "p10": _weighted_quantile(ranges[:, k], weights, 0.1),
                "median": _weighted_quantile(ranges[:, k], weights, 0.5),
                "p90": _weighted_quantile(ranges[:, k], weights, 0.9),
                "minimum": float(ranges[:, k].min()),
                "maximum": float(ranges[:, k].max()),
                "log_sd": float(
                    np.sqrt(np.sum(weights * (nodes[:, k] - weights @ nodes[:, k]) ** 2))
                ),
            }
            for k, axis in enumerate(AXES)
        },
    }
    return [_shaped(model, node) for node in nodes], weights, record


def _log_mass(low, high) -> np.ndarray:
    """log(Phi(high) - Phi(low)) for low <= high, accurate in either tail."""

    from scipy.special import log_ndtr, ndtr

    # Mirrored into the lower tail, where the normal's distribution function keeps its
    # relative precision, the difference is direct unless it underflows.
    flip = low > 0
    a = np.where(flip, -high, low)
    b = np.where(flip, -low, high)
    mass = ndtr(b) - ndtr(a)
    out = np.empty_like(mass)
    direct = mass > 1e-250
    out[direct] = np.log(mass[direct])
    if not direct.all():
        far = ~direct
        upper, lower = log_ndtr(b[far]), log_ndtr(a[far])
        gap = np.minimum(lower - upper, 0.0)
        with np.errstate(divide="ignore"):
            rest = np.where(gap > -math.log(2.0), np.log(-np.expm1(gap)), np.log1p(-np.exp(gap)))
        out[far] = upper + rest
    return out


@dataclass(frozen=True)
class _Problem:
    """The posterior of the structured part at the interval composites' places under one
    covariance: its conditional mean, and the factor of its conditional covariance per group
    of places correlated with each other (``groups`` lists each group's places). A place
    outside the problem's composites belongs to no group (``group_of_place`` -1)."""

    mean: np.ndarray
    groups: tuple[np.ndarray, ...]
    factors: tuple[np.ndarray, ...]
    group_of_place: np.ndarray


def _problem(points, scores, errors, interval, places, place_of, model, subset) -> _Problem:
    from scipy.linalg import solve_triangular

    structured = dataclasses.replace(model, nugget=0.0)
    labels = np.full(len(points), -1, dtype=np.int64)
    labels[subset] = covariance_components(points[subset], structured)
    member = np.flatnonzero(interval)
    place_label = np.full(len(places), -1, dtype=np.int64)
    place_label[place_of] = labels[member]
    names = np.unique(place_label[place_label >= 0])
    group_of_place = np.full(len(places), -1, dtype=np.int64)
    mean = np.zeros(len(places))
    groups, factors = [], []
    for label in names:
        group_of_place[place_label == label] = len(groups)
        mine = np.flatnonzero(place_label == label)
        known = np.flatnonzero((labels == label) & ~interval)
        here = np.vstack([points[known], places[mine]])
        covariance = structured.covariance(structured.lags(here, here))
        covariance[np.diag_indices_from(covariance)] += (
            np.concatenate([errors[known], np.zeros(len(mine))]) + JITTER * model.total
        )
        factor = np.linalg.cholesky(covariance)
        count = len(known)
        if count:
            white = solve_triangular(factor[:count, :count], scores[known], lower=True)
            mean[mine] = factor[count:, :count] @ white
        groups.append(mine)
        factors.append(factor[count:, count:])
    return _Problem(mean, tuple(groups), tuple(factors), group_of_place)


def sample_latent(
    points,
    scores,
    bounds,
    error_variance,
    models: Sequence[CovarianceModel],
    settings: SamplingSettings,
    rng: np.random.Generator,
    *,
    moves: int,
    start: np.ndarray | None = None,
    subsets: np.ndarray | None = None,
    trace: bool = False,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """Draws of every composite's score under each of ``models``, given the point composites
    and the others' intervals.

    ``bounds`` (composites, 2) holds each score's lower and upper bound, equal for a composite
    with a point value, whose score is ``scores``. ``error_variance`` is each composite's share
    of the nugget. Under each model ``settings.censored_draws`` chains each make ``moves``
    elliptical slice moves and give one draw, their last state. ``start`` (models, chains,
    composites) is each chain's structured part at the interval composites from an earlier
    call on the same composites; without it every chain starts at its model's conditional
    mean moved inside every interval. ``subsets`` (models, composites) limits each model's
    posterior to the composites it marks, which must hold every composite correlated with
    them under that model; the draws of the others are not drawn and mean nothing.

    Returns the draws (models, chains, composites), the chains' last structured part at every
    interval composite (NaN at the others) as ``start`` takes it, and a record of the sampler.
    With ``trace`` its ``autocorrelation_moves`` holds, for each model and interval composite's
    place, the moves its chains take per independent draw over the second half of the moves
    (:func:`~mining_pipeline.core.mcmc.effective_sample_size`, pooled over the chains).
    """

    from scipy.stats import truncnorm

    points = np.asarray(points, dtype=float)
    y = np.asarray(scores, dtype=float)
    lower, upper = np.asarray(bounds, dtype=float).T
    interval = upper > lower
    errors = np.asarray(error_variance, dtype=float)
    member = np.flatnonzero(interval)
    places, place_of = np.unique(points[member], axis=0, return_inverse=True)
    place_of = place_of.reshape(-1)
    count = len(places)
    if subsets is None:
        subsets = np.ones((len(models), len(y)), dtype=bool)
    problems = [
        _problem(points, y, errors, interval, places, place_of, model, subset)
        for model, subset in zip(models, np.asarray(subsets, dtype=bool), strict=True)
    ]
    chains = settings.censored_draws
    a, b = lower[member], upper[member]
    sd = np.sqrt(np.maximum(errors[member], 0.0))
    exact = sd < _NO_NUGGET_SD
    scale = np.where(exact, _NO_NUGGET_SD, sd)

    # A state holds every model's chains' departures from their conditional means, (models,
    # chains, places) flattened; a block is one group of places of one chain under one model.
    # Places outside a model's subset share one last block with no likelihood and no prior
    # draw, so they stay at zero.
    sizes = np.array([len(problem.groups) for problem in problems])
    first = np.concatenate([[0], np.cumsum(sizes * chains)[:-1]])
    inert = int(np.sum(sizes * chains))
    block_of_state = np.concatenate(
        [
            np.where(
                problem.group_of_place[None] >= 0,
                start_block + np.arange(chains)[:, None] * size + problem.group_of_place[None],
                inert,
            )
            for start_block, size, problem in zip(first, sizes, problems, strict=True)
        ],
        axis=None,
    )
    blocks = inert + 1
    replicas = len(problems) * chains
    term_state = (np.arange(replicas)[:, None] * count + place_of[None]).ravel()
    order = np.argsort(block_of_state[term_state], kind="stable")
    order = order[block_of_state[term_state[order]] != inert]
    term_state = term_state[order]
    block_of_term = block_of_state[term_state]
    centre = np.repeat(np.stack([problem.mean for problem in problems]), chains, axis=0)
    centre_of_term = centre.ravel()[term_state]
    low_term, high_term = np.tile(a, replicas)[order], np.tile(b, replicas)[order]
    scale_term = np.tile(scale, replicas)[order]
    # The terms are sorted by block, so a block's terms are one run of them.
    term_count = np.bincount(block_of_term, minlength=blocks)
    term_start = np.concatenate([[0], np.cumsum(term_count)[:-1]])

    def log_likelihood(state: np.ndarray, wanted: np.ndarray) -> np.ndarray:
        named = np.flatnonzero(wanted)
        lengths = term_count[named]
        offsets = np.repeat(term_start[named] - np.cumsum(lengths) + lengths, lengths)
        chosen = offsets + np.arange(int(lengths.sum()))
        at = centre_of_term[chosen] + state[term_state[chosen]]
        width = scale_term[chosen]
        terms = _log_mass((low_term[chosen] - at) / width, (high_term[chosen] - at) / width)
        return np.bincount(block_of_term[chosen], weights=terms, minlength=blocks)

    def prior_draw() -> np.ndarray:
        out = np.zeros((len(problems), chains, count))
        for index, problem in enumerate(problems):
            for group, factor in zip(problem.groups, problem.factors, strict=True):
                out[index][:, group] = (factor @ rng.standard_normal((len(group), chains))).T
        return out.reshape(-1)

    if start is None:
        begin = centre.reshape(len(problems), chains, count)
    else:
        begin = np.empty((len(problems), chains, count))
        begin[:, :, place_of] = np.asarray(start, dtype=float)[:, :, member]
    low = np.full(count, -np.inf)
    high = np.full(count, np.inf)
    np.maximum.at(low, place_of, a)
    np.minimum.at(high, place_of, b)
    margin = 1e-3 * np.maximum(high - low, 0.0)
    state = (np.clip(begin.reshape(replicas, count), low + margin, high - margin) - centre).ravel()
    state[block_of_state == inert] = 0.0
    current = log_likelihood(state, np.ones(blocks, dtype=bool))
    kept = moves - moves // 2 if trace else 0
    history = np.empty((kept, replicas, count), dtype=np.float32)
    proposals = np.zeros((moves, blocks), dtype=np.int64)
    for step in range(moves):
        state, current, proposals[step] = elliptical_slice(
            state, prior_draw(), log_likelihood, current, rng, blocks=block_of_state
        )
        if step >= moves - kept:
            history[step - moves + kept] = state.reshape(replicas, count)
    final = (centre + state.reshape(replicas, count))[:, place_of]
    noise = truncnorm.rvs(
        np.where(exact, -1.0, (a - final) / scale),
        np.where(exact, 1.0, (b - final) / scale),
        size=final.shape,
        random_state=rng,
    ) * np.where(exact, 0.0, sd)
    latent = np.repeat(y[None], replicas, axis=0)
    latent[:, member] = np.where(exact, np.clip(final, a, b), final + noise)
    structure = np.full((replicas, len(y)), np.nan)
    structure[:, member] = final
    shape = (len(problems), chains, len(y))
    record: dict[str, Any] = {
        "composites": int(len(member)),
        "places": int(count),
        "groups": [int(size) for size in sizes],
        "moves": int(moves),
        "proposals_per_move": float(proposals[:, :inert].mean()) if inert else 0.0,
        "accepted_at_first_proposal": float((proposals[:, :inert] == 1).mean()) if inert else 1.0,
    }
    if kept:
        by_model = history.reshape(kept, len(problems), chains, count).transpose(1, 2, 0, 3)
        record["autocorrelation_moves"] = np.stack(
            [chains * kept / effective_sample_size(draws) for draws in by_model]
        )
    return latent.reshape(shape), structure.reshape(shape), record


def draw_models(
    points,
    scores,
    bounds,
    error_variance,
    model: CovarianceModel,
    settings: SamplingSettings,
    rng: np.random.Generator,
) -> tuple[tuple[ModelDraw, ...], dict[str, Any]]:
    """The range nodes an element model predicts with, and their record for its summary.

    The range nodes come first (or the fitted-or-declared ranges alone, with no range draws),
    then the interval composites' scores under every node at once.
    """

    points = np.asarray(points, dtype=float)
    y = np.asarray(scores, dtype=float)
    lower, upper = np.asarray(bounds, dtype=float).T
    interval = upper > lower
    errors = np.asarray(error_variance, dtype=float)
    record: dict[str, Any] = {"settings": settings.record()}
    if settings.range_draws:
        point = ~interval
        models, weights, record["ranges"] = sample_ranges(
            points[point], y[point], errors[point], model, settings, rng
        )
    else:
        models, weights = [model], np.ones(1)
        record["ranges"] = {"draws": 0, "basis": "the fitted-or-declared ranges alone"}
    if not interval.any():
        record["censored"] = {"composites": 0}
        empty = np.full((1, len(y)), np.nan)
        pairs = zip(models, weights, strict=True)
        return tuple(ModelDraw(m, y[None].copy(), empty, float(w)) for m, w in pairs), record
    latent, structure, part = sample_latent(
        points,
        y,
        bounds,
        errors,
        models,
        settings,
        rng,
        moves=settings.censored_burn_in,
        trace=True,
    )
    lag = part.pop("autocorrelation_moves")
    # Chains started together count as independent once they have moved an autocorrelation's
    # moves apart from the same start; fewer moves count as that share of an independent draw.
    effective = settings.censored_draws * np.minimum(1.0, settings.censored_burn_in / lag)
    record["censored"] = {
        **part,
        "chains_per_range_draw": settings.censored_draws,
        "draws": int(len(models) * settings.censored_draws),
        "autocorrelation_moves": {
            "median": float(np.median(lag)),
            "p90": float(np.quantile(lag, 0.9)),
            "maximum": float(lag.max()),
            "basis": "moves per independent draw, over the second half of the moves",
        },
        "effective_sample_size": {
            "of_draws": int(len(models) * settings.censored_draws),
            "minimum": float(effective.sum(axis=0).min()),
            "median": float(np.median(effective.sum(axis=0))),
        },
    }
    draws = tuple(
        ModelDraw(m, latent[index], structure[index], float(weights[index]))
        for index, m in enumerate(models)
    )
    return draws, record
