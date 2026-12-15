"""Three-dimensional grade models of drilled analyses, for target evidence and hole forecasts.

Every declared element's composites (from the declared analysis sources) become one model:

* Transform. Grades are skewed - a few metres at tens of g/t Ag among many at background - so
  they are kriged as normal scores (:class:`~mining_pipeline.core.geostatistics.NormalScore`)
  of the population's distribution with cell declustering: the detected composites and those
  below detection together, each of the latter left-censored at its upper bound
  (:func:`~mining_pipeline.core.geochemistry.geochem.censored_normal_score`, as the zonation
  surfaces do). A transform of the detections alone would give the smallest of them the lowest
  scores and make the prior the distribution of the detections. One variogram then serves
  every cutoff, the probabilities at different cutoffs cannot contradict each other, and the
  estimate, its spread and each exceedance come from one conditional distribution. Indicator
  kriging would need a variogram per cutoff, which a few holes cannot give at the high cutoffs
  that matter.
* Intervals. A composite partly below detection lies between its analysed value and that value
  plus its censored bound, and one converted from another instrument's scale within its
  conversion's range. Such a composite is conditioned on exactly: its score is only known to lie
  in its interval, and the scores at all the composites have the Gaussian prior the covariance
  gives, so draws of the interval composites' scores from that posterior
  (:mod:`~mining_pipeline.core.drilling.grade_draws`) each condition the kriging, and a
  composite whose detection limit lies above a cutoff stays uncertain about it rather than
  counting as below.
* Variogram. Normal scores have unit variance, so the nugget and structured sill are fitted
  to sum to one. The orientation of the range ellipsoid is declared: the attitude of the
  structure that carries the grade. Its ranges are fitted from directional variograms of the
  composites with a point value along its three axes where an axis has enough pairs and
  otherwise stay as declared. With too few pairs along every axis, the declared ranges stand
  with a declared, nugget-heavy split, and the summary says so.
* Ranges. The fitted-or-declared ranges centre a prior, and weighted range nodes stand for
  their posterior under the Gaussian likelihood of the scores (``grade_model.sampling``), so
  ranges that a few holes barely constrain carry their uncertainty into the predictions.
* Reliability. The nugget is the variance of the data at no distance: assay error and grade
  variation shorter than the composites. The declared reliabilities are judgements of relative
  trust, not measured variances, so they share that nugget out rather than add to it: a
  composite's nugget is the fitted nugget times its unreliability (one minus its reliability)
  over the mean unreliability, and a less reliable composite weighs less.
* Kriging. Simple kriging of the scores (mean zero) under one draw gives the conditional mean
  and variance of the score of a composite drilled at a point, of the data's average quality.
  The prediction is the mixture of those normals over the draws, weighted as their range nodes
  are (:class:`ScorePrediction`),
  and the expected grade, its P10 to P90 and the probability of exceeding each declared cutoff
  follow from the mixture. With no interval composite and no range draws it is one normal.
* Reach. Far from the composites simple kriging returns the declustered distribution of the
  data themselves. Where the analysed holes were chosen because they were mineralised, that
  prior says nothing about untested ground: in the ZN-L5 corridor silver was assayed only in
  DH-3694-26, and its prior puts 41 % of any hole above 10 g/t. A point is therefore informed
  only where its relative variance, the mixture's variance over the total, is at most
  ``informed_relative_variance``. Elsewhere grades along holes carry no prediction, and the
  point gives the target neither belief nor disbelief.

A model holds only the holes it was fitted from; a hold-out fitting without a hole never sees
its composites. Predictions can leave further holes out (:meth:`ElementModel.predict`) with
the transform, the variogram and the range nodes kept, which is how each hole's own grades are
kept out of the support a reliability is calibrated on. The interval composites' draws are
redrawn without the withheld hole wherever its composites were correlated with them.
"""

from __future__ import annotations

import dataclasses
import math
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.grade_draws import (
    ModelDraw,
    SamplingSettings,
    draw_models,
    sample_latent,
)
from mining_pipeline.core.drilling.hole_analyses import composite_range
from mining_pipeline.core.drilling.hole_evidence import HoleEvidence
from mining_pipeline.core.drilling.positions import nominal_positions
from mining_pipeline.core.geochemistry.geochem import censored_normal_score
from mining_pipeline.core.geostatistics import (
    Anisotropy,
    CovarianceModel,
    KrigingSystem,
    NormalScore,
    covariance_components,
    declustering_phase_record,
    declustering_weights,
    experimental_variogram,
    fit_anisotropic_variogram,
)

__all__ = [
    "AXES",
    "ElementModel",
    "ScorePrediction",
    "fit_composites",
    "fit_grade_models",
    "grade_data",
    "grade_inputs",
    "grade_intervals",
    "interval_probability",
    "path_grades",
]

AXES = ("major", "semi_major", "minor")

#: The seed a grade model's draws take when no specification gives one, the drill
#: calculation's own default.
DEFAULT_SEED = 20261012

#: Judgement: the chance a bin must reach above a cutoff to join a predicted interval where a
#: specification's ``grade_model`` declares no ``interval_probability``: more likely than not.
INTERVAL_PROBABILITY = 0.5

#: The stream of the specification's seed that grade-model draws use, apart from every other
#: draw of a drill calculation.
DRAW_STREAM = 83

#: About how many numbers one component-by-point array of a prediction summary may hold.
_SUMMARY_BUDGET = 2_000_000

#: The largest relative variance at which the assays still inform a point. One minus the
#: relative variance is the variance of the kriged estimate itself, so at 0.75 the estimate
#: varies a third as much as what stays unknown, as it would from one nugget-free composite
#: correlated 0.5 with the point. On the ZN-L5 data, cells kept by it move P(Ag > 10 g/t) a
#: median 0.31 from the prior share, cells at 0.75-0.9 only 0.17 and cells above 0.9 only
#: 0.05, so a looser limit would sum mostly the prior along a hole. It lies above the fitted
#: Cu and Mo nuggets (0.42-0.46), so those stay informed within about 40 m of their composites.
INFORMED_RELATIVE_VARIANCE = 0.75

#: What a model's ``transform`` record means, for its summary.
TRANSFORM_BASIS = (
    "Normal scores of the population's distribution, cell-declustered: the detected composites "
    "and those partly or wholly below detection together, each of the latter at or below its "
    "upper bound, by the reverse Kaplan-Meier estimate the zonation surfaces use, so a limit "
    "scores as the normal quantile of the share of the population below it. A composite below "
    "a limit nobody recorded is bounded below only, is in no distribution and enters as its "
    "interval on this transform. prior_share_above is the share of a composite drilled beyond "
    "the reach of every composite that exceeds each cutoff."
)

#: What a model's ``sampling`` record means, for its summary.
SAMPLING_BASIS = (
    "Every prediction is a weighted mixture of normals, one per draw. The ranges' posterior, "
    "under the Gaussian likelihood of the scores of the composites with a point value and a "
    "normal prior on each log range centred on the fitted-or-declared range, is stood for by "
    "scrambled Sobol nodes (Owen 1997) from a Student t shaped on it by a slice-sampling pilot "
    "(Neal 2003) and one adaptive importance step (Cappe et al. 2004), each node weighted by "
    "the posterior over the proposal; the orientation is declared and the nugget and sill are "
    "as fitted. Under each range node the scores of the composites known only within an interval "
    "are drawn from their exact posterior by elliptical slice sampling (Murray, Adams and MacKay "
    "2010) in independent chains, with each composite's own nugget integrated out of its "
    "interval. The nodes' effective sample size is Kish's, of their weights. The "
    "interval scores' autocorrelation is the moves per independent draw over the second half of "
    "the chains' moves, pooled over the chains (Gelman et al. 2013; Vehtari et al. 2021), and "
    "a chain's draw counts as independent of its start where it moved at least that many times."
)


@dataclass(frozen=True)
class ScorePrediction:
    """The score of a composite drilled at each point: a weighted mixture of normals.

    ``mean`` and ``variance`` are (components, points), one component for each draw of the
    model (a range node with one draw of its interval composites' scores) and, along a hole,
    for each plausible path; ``weight`` holds the components' weights, summing to one, and the
    components weigh equally without it. With nothing to mix there is one component, the
    simple-kriging normal itself.
    """

    mean: np.ndarray
    variance: np.ndarray
    weight: np.ndarray | None = None

    @property
    def weights(self) -> np.ndarray:
        if self.weight is None:
            return np.full(len(self.mean), 1.0 / len(self.mean))
        return np.asarray(self.weight, dtype=float)

    def _mixed(self) -> np.ndarray:
        """Points whose components differ; elsewhere the first component is the mixture."""

        same = (self.mean == self.mean[:1]).all(axis=0) & (self.variance == self.variance[:1]).all(
            axis=0
        )
        return ~same

    def _columns(self, width: int = 1) -> list[np.ndarray]:
        """The mixed points in groups small enough for one array of ``width`` numbers per
        component and point."""

        mixed = np.flatnonzero(self._mixed())
        step = max(1, _SUMMARY_BUDGET // (max(len(self.mean), 1) * width))
        return [mixed[start : start + step] for start in range(0, len(mixed), step)]

    @property
    def score_variance(self) -> np.ndarray:
        """The mixture's variance: its components' mean variance plus the spread of their means."""

        w = self.weights
        centre = w @ self.mean
        return w @ self.variance + w @ (self.mean - centre) ** 2

    def average(
        self, function: Callable[[np.ndarray, np.ndarray], np.ndarray], *, width: int = 1
    ) -> np.ndarray:
        """The mixture's mean of ``function(mean, variance)``, a quantity of each normal such as
        an exceedance or an expected grade, worked out once where the components agree.
        ``width`` is how many numbers ``function`` holds per component and point."""

        w = self.weights
        out = np.array(function(self.mean[0], self.variance[0]), dtype=float)
        for columns in self._columns(width):
            out[columns] = w @ function(self.mean[:, columns], self.variance[:, columns])
        return out

    def quantiles(self, probabilities) -> np.ndarray:
        """The mixture's score quantiles, (len(probabilities), points).

        Where the components differ, each is found by Newton's method on the mixture's
        distribution function from the normal with the mixture's mean and variance, kept inside
        a bracket that every step narrows and bisected wherever a step would leave it.
        """

        from scipy.special import ndtr, ndtri

        w = self.weights
        levels = np.asarray(probabilities, dtype=float)
        sd = np.sqrt(np.maximum(self.variance, 0.0))
        out = self.mean[0][None] + sd[0][None] * ndtri(levels)[:, None]
        for columns in self._columns():
            centre = self.mean[:, columns]
            spread = np.maximum(sd[:, columns], 1e-12)
            middle = w @ centre
            moment = np.sqrt(w @ spread**2 + w @ (centre - middle) ** 2)
            for row, level in enumerate(levels):
                low = (centre - 9.0 * spread).min(axis=0)
                high = (centre + 9.0 * spread).max(axis=0)
                x = np.clip(middle + moment * ndtri(level), low, high)
                for _ in range(60):
                    z = (x[None] - centre) / spread
                    error = w @ ndtr(z) - level
                    slope = w @ (np.exp(-0.5 * z * z) / spread) / math.sqrt(2.0 * math.pi)
                    low = np.where(error < 0, x, low)
                    high = np.where(error < 0, high, x)
                    with np.errstate(divide="ignore", invalid="ignore"):
                        step = x - error / slope
                    inside = np.isfinite(step) & (step >= low) & (step <= high)
                    following = np.where(inside, step, 0.5 * (low + high))
                    if np.all(np.abs(following - x) <= 1e-10 * (1.0 + np.abs(x))):
                        x = following
                        break
                    x = following
                out[row, columns] = x
        return out


@dataclass
class ElementModel:
    """One element's fitted transform and covariance with the composites they were fitted to.

    ``scores`` holds each composite's score: its own where it has a point value, and the mean
    of its draws where only ``score_bounds`` (composites, 2) bound it. ``draws`` are what the
    model predicts with (:mod:`~mining_pipeline.core.drilling.grade_draws`); ``sampling`` and
    ``seed`` made them and redraw the interval composites when a prediction leaves holes out.
    ``informed_relative_variance`` is the largest relative variance at which the composites
    still inform a point (:data:`INFORMED_RELATIVE_VARIANCE`).
    """

    element: str
    unit: str
    cutoffs: tuple[float, ...]
    target_cutoff: float
    transform: NormalScore
    model: CovarianceModel
    xyz: np.ndarray
    scores: np.ndarray
    error_variance: np.ndarray
    hole: np.ndarray
    summary: dict[str, Any] = field(default_factory=dict)
    variograms: pd.DataFrame = field(default_factory=pd.DataFrame)
    informed_relative_variance: float = INFORMED_RELATIVE_VARIANCE
    score_bounds: np.ndarray | None = None
    draws: tuple[ModelDraw, ...] = ()
    sampling: SamplingSettings = field(default_factory=SamplingSettings)
    seed: int = DEFAULT_SEED
    _cache: dict[Any, Any] = field(default_factory=dict, init=False, repr=False, compare=False)

    @property
    def holes(self) -> tuple[str, ...]:
        return tuple(sorted({str(h) for h in self.hole}))

    @property
    def components(self) -> int:
        """How many normals a prediction mixes."""

        return sum(len(draw.latent) for draw in self._draws())

    def _draws(self) -> tuple[ModelDraw, ...]:
        if self.draws:
            return self.draws
        empty = np.full((1, len(self.scores)), np.nan)
        return (ModelDraw(self.model, self.scores[None], empty),)

    def _interval(self) -> np.ndarray:
        if self.score_bounds is None:
            return np.zeros(len(self.xyz), dtype=bool)
        return self.score_bounds[:, 1] > self.score_bounds[:, 0]

    def _keep(self, exclude_holes: Iterable[str]) -> tuple[np.ndarray, tuple[str, ...]]:
        excluded = tuple(sorted({str(h) for h in exclude_holes}))
        return ~np.isin(self.hole, list(excluded)), excluded

    def _system(self, index: int, keep: np.ndarray) -> KrigingSystem:
        """Draw ``index``'s kriging system of the composites ``keep`` marks."""

        full = self._cache.get(("system", index))
        if full is None:
            # Each composite's own nugget share is its error variance, so the structured model
            # the system is built from carries no nugget of its own.
            model = dataclasses.replace(self._draws()[index].model, nugget=0.0)
            full = self._cache[("system", index)] = KrigingSystem.build(
                self.xyz, model, self.error_variance
            )
        return full if keep.all() else full.without(~keep)

    def _weights(
        self, index: int, keep: np.ndarray, latent: np.ndarray
    ) -> tuple[KrigingSystem, np.ndarray]:
        """Draw ``index``'s system of the kept composites and its weights for every row."""

        system = self._system(index, keep)
        if keep.all() and ("weights", index) in self._cache:
            return system, self._cache[("weights", index)]
        weights = system.solve(latent[:, keep].T)
        if keep.all():
            self._cache[("weights", index)] = weights
        return system, weights

    def _labels(self, index: int) -> np.ndarray:
        labels = self._cache.get(("labels", index))
        if labels is None:
            structured = dataclasses.replace(self._draws()[index].model, nugget=0.0)
            labels = self._cache[("labels", index)] = covariance_components(self.xyz, structured)
        return labels

    def _latents(self, keep: np.ndarray, excluded: tuple[str, ...]) -> list[np.ndarray]:
        """Every draw's scores of the composites, those near withheld ones redrawn.

        Under a compactly supported covariance the interval composites' draws depend only on
        the composites they are linked to by a chain of correlation, so under each range draw
        only the components holding a withheld composite are redrawn, from the composites they
        keep. Each chain restarts where it stood and moves ``censored_redraw_moves`` times
        without the withheld holes.
        """

        draws = self._draws()
        latents = [draw.latent for draw in draws]
        interval = self._interval()
        if keep.all() or not interval.any():
            return latents
        subsets, chosen = [], []
        for index in range(len(draws)):
            labels = self._labels(index)
            redo = keep & np.isin(labels, labels[~keep])
            if (redo & interval).any():
                subsets.append(redo[keep])
                chosen.append(index)
        if not chosen:
            return latents
        assert self.score_bounds is not None
        rng = np.random.default_rng(
            [
                self.seed,
                DRAW_STREAM,
                zlib.crc32(self.element.encode()),
                zlib.crc32("|".join(excluded).encode()),
            ]
        )
        redrawn, _, _ = sample_latent(
            self.xyz[keep],
            self.score_bounds[keep, 0],
            self.score_bounds[keep],
            self.error_variance[keep],
            [draws[index].model for index in chosen],
            self.sampling,
            rng,
            moves=self.sampling.censored_redraw_moves,
            start=np.stack([draws[index].structure[:, keep] for index in chosen]),
            subsets=np.stack(subsets),
        )
        kept = np.flatnonzero(keep)
        for slot, index in enumerate(chosen):
            latent = latents[index].copy()
            latent[:, kept[subsets[slot]]] = redrawn[slot][:, subsets[slot]]
            latents[index] = latent
        return latents

    def reached(self, points, *, exclude_holes: Iterable[str] = ()) -> np.ndarray:
        """Whether a point lies within some draw's range of a composite outside
        ``exclude_holes``; every point does without compact support. Elsewhere a prediction is
        the prior (:meth:`prior`). The draws share the orientation, so the ellipsoid of their
        longest ranges holds each draw's own."""

        from scipy.spatial import KDTree

        query = np.asarray(points, dtype=float).reshape(-1, 3)
        keep, _ = self._keep(exclude_holes)
        if not keep.any():
            return np.zeros(len(query), dtype=bool)
        if not self.model.compact:
            return np.ones(len(query), dtype=bool)
        envelope = self._cache.get("envelope")
        if envelope is None:
            longest = np.max([draw.model.ranges_m for draw in self._draws()], axis=0)
            shape = self.model.anisotropy
            if shape is not None:
                shape = dataclasses.replace(
                    shape,
                    semi_major_ratio=longest[1] / longest[0],
                    minor_ratio=longest[2] / longest[0],
                )
            envelope = dataclasses.replace(self.model, range_m=float(longest[0]), anisotropy=shape)
            self._cache["envelope"] = envelope
        tree = self._cache.get("tree") if keep.all() else None
        if tree is None:
            tree = KDTree(envelope.isotropic(self.xyz[keep]))
            if keep.all():
                self._cache["tree"] = tree
        distance, _ = tree.query(
            envelope.isotropic(query), k=1, distance_upper_bound=envelope.range_m
        )
        return np.isfinite(distance)

    def could_inform(self, points) -> np.ndarray:
        """Whether the composites could inform a point, judged without kriging it.

        Every draw's variance is at least the nugget, and a draw that reaches no composite
        leaves the whole total, so a point the draws of weight W reach has a relative variance
        of at least (1 - W) + W times the nugget's share of the total. Where that exceeds the
        informed limit the point is not informed whatever the kriging gives, and its exceedance
        is never committed (:meth:`information` is zero there).
        """

        from scipy.spatial import KDTree

        query = np.asarray(points, dtype=float).reshape(-1, 3)
        out = self.reached(query)
        if not self.model.compact or not out.any():
            return out
        floor = self.model.nugget / self.model.total
        if floor >= 1.0:
            return np.zeros(len(query), dtype=bool)
        needed = (1.0 - self.informed_relative_variance) / (1.0 - floor) - 1e-12
        candidates = np.flatnonzero(out)
        share = np.zeros(len(candidates))
        draws = sorted(self._draws(), key=lambda draw: -draw.weight)
        left = sum(draw.weight for draw in draws)
        for draw in draws:
            # A point already reached by enough weight, or out of reach of enough even if every
            # draw still to come reached it, needs no more queries.
            open_ = np.flatnonzero((share < needed) & (share + left >= needed))
            if not len(open_):
                break
            structured = dataclasses.replace(draw.model, nugget=0.0)
            tree = KDTree(structured.isotropic(self.xyz))
            distance, _ = tree.query(
                structured.isotropic(query[candidates[open_]]),
                k=1,
                distance_upper_bound=structured.range_m,
            )
            share[open_] += draw.weight * np.isfinite(distance)
            left -= draw.weight
        out[candidates] = share >= needed
        return out

    def prior(self) -> ScorePrediction:
        """The prediction at a point no composite reaches: mean zero and the total variance."""

        return ScorePrediction(np.zeros((1, 1)), np.full((1, 1), self.model.total))

    def predict(self, points, *, exclude_holes: Iterable[str] = ()) -> ScorePrediction:
        """The score at ``points`` kriged from the composites outside ``exclude_holes``.

        Each component's variance is that of a new composite: the structured part the data
        leave unknown plus the nugget, which no nearby datum can remove. Beyond the range of a
        compactly supported covariance the data carry no weight, so such points take the prior
        (mean zero, the total variance) in every component without a solve.
        """

        query = np.asarray(points, dtype=float).reshape(-1, 3)
        keep, excluded = self._keep(exclude_holes)
        reached = self.reached(query, exclude_holes=excluded)
        latents = self._latents(keep, excluded) if reached.any() else []
        means, variances, weights = [], [], []
        for index, draw in enumerate(self._draws()):
            rows = len(draw.latent)
            weights.append(np.full(rows, draw.weight / rows))
            mean = np.zeros((rows, len(query)))
            variance = np.full((rows, len(query)), draw.model.total)
            if reached.any():
                system, solved = self._weights(index, keep, latents[index])
                estimate, unknown = system.predict(query[reached], solved)
                mean[:, reached] = estimate.T
                variance[:, reached] = unknown + draw.model.nugget
            means.append(mean)
            variances.append(variance)
        weight = np.concatenate(weights)
        return ScorePrediction(
            np.concatenate(means), np.concatenate(variances), weight / weight.sum()
        )

    def relative_variance(self, prediction: ScorePrediction) -> np.ndarray:
        return prediction.score_variance / self.model.total

    def informed(self, prediction: ScorePrediction) -> np.ndarray:
        """Whether the composites inform a point: its relative variance is at most the limit."""

        return self.relative_variance(prediction) <= self.informed_relative_variance

    def information(self, prediction: ScorePrediction) -> np.ndarray:
        """One minus the relative variance where the composites inform a point, else 0."""

        relative = self.relative_variance(prediction)
        known = np.clip(1.0 - relative, 0.0, 1.0)
        return np.where(relative <= self.informed_relative_variance, known, 0.0)

    def exceedance(self, cutoff: float, prediction: ScorePrediction) -> np.ndarray:
        """P(grade > cutoff) under the mixture."""

        return prediction.average(lambda m, v: self.transform.exceedance(cutoff, m, v))

    def describe(self, prediction: ScorePrediction) -> dict[str, np.ndarray]:
        """Expected grade, P10/P50/P90, the score's variance, the exceedance of every cutoff and
        whether the point is informed, everywhere: a grid keeps the prior beside its mask.

        ``kriging_variance`` is the mixture's variance of the score, which with one draw is the
        kriging variance itself.
        """

        variance = prediction.score_variance
        relative = variance / self.model.total
        p10, p50, p90 = self.transform.back(prediction.quantiles((0.1, 0.5, 0.9)))
        out = {
            "mean": prediction.average(self.transform.expected, width=40),
            "p10": p10,
            "p50": p50,
            "p90": p90,
            "kriging_variance": variance,
            "relative_variance": relative,
            "informed": (relative <= self.informed_relative_variance).astype(float),
        }
        for cutoff in self.cutoffs:
            out[f"p_above_{cutoff:g}"] = self.exceedance(cutoff, prediction)
        return out


def grade_data(
    holes: HoleEvidence,
    settings: dict[str, Any],
    *,
    terrain,
    exclude_holes: Iterable[str] = (),
) -> pd.DataFrame:
    """The declared composites with their bounds, reliability and nominal position.

    ``settings`` is the specification's ``grade_model`` block. A composite sits at the middle of
    its interval on its hole's nominal path; ``lower`` and ``upper`` bound its true value
    (:func:`~mining_pipeline.core.drilling.hole_analyses.composite_range`: equal when nothing in
    it was below detection or converted, ``upper`` NaN when a limit is unknown).
    """

    excluded = set(exclude_holes)
    table = holes.composites
    columns = [
        "hole_id",
        "from_m",
        "to_m",
        "element",
        "source",
        "lower",
        "upper",
        "censored",
        "reliability",
        "easting",
        "northing",
        "elevation",
    ]
    if table.empty:
        return pd.DataFrame(columns=columns)
    chosen = table[
        table.source.isin(settings["sources"])
        & table.element.isin(list(settings["elements"]))
        & ~table.hole_id.isin(excluded)
    ].copy()
    if chosen.empty:
        return pd.DataFrame(columns=columns)
    censored = chosen["censored"] if "censored" in chosen else pd.Series(0.0, index=chosen.index)
    chosen["censored"] = censored.fillna(0.0).astype(float)
    chosen["lower"], chosen["upper"] = composite_range(chosen)
    positions = holes.positions()
    xyz = np.full((len(chosen), 3), np.nan)
    for hole, rows in chosen.groupby("hole_id").indices.items():
        position = positions.get(str(hole))
        if position is None:
            continue
        block = chosen.iloc[rows]
        depths = ((block.from_m + block.to_m) / 2.0).to_numpy(float)
        xyz[rows] = nominal_positions(position, depths, terrain=terrain)
    chosen["easting"], chosen["northing"], chosen["elevation"] = xyz.T
    chosen = chosen[np.isfinite(xyz).all(axis=1)]
    return chosen[columns].reset_index(drop=True)


def _orientation(settings: dict[str, Any]) -> tuple[Anisotropy, list[float]]:
    anisotropy = settings["anisotropy"]
    ranges = [float(v) for v in anisotropy["ranges_m"]]
    if len(ranges) != 3 or not all(v > 0 for v in ranges):
        raise ValueError("grade_model anisotropy.ranges_m needs three positive ranges")
    return (
        Anisotropy(
            float(anisotropy["dip_azimuth_deg"]),
            float(anisotropy["dip_deg"]),
            float(anisotropy.get("pitch_deg", 0.0)),
            ranges[1] / ranges[0],
            ranges[2] / ranges[0],
        ),
        ranges,
    )


def _fit_element(
    element: str, data: pd.DataFrame, settings: dict[str, Any], *, unit: str, seed: int
) -> tuple[ElementModel | None, dict[str, Any]]:
    declared = settings["elements"][element]
    cutoffs = tuple(float(c) for c in declared["cutoffs"])
    target_cutoff = float(declared.get("target_cutoff", cutoffs[0]))
    if target_cutoff not in cutoffs:
        cutoffs = tuple(sorted({*cutoffs, target_cutoff}))
    merged: dict[str, Any] = {
        **settings,
        "anisotropy": {**settings["anisotropy"], **declared.get("anisotropy", {})},
        "variogram": {**settings["variogram"], **declared.get("variogram", {})},
        "sampling": {**settings.get("sampling", {}), **declared.get("sampling", {})},
    }
    sampling = SamplingSettings.read(merged["sampling"])
    informed_limit = float(merged.get("informed_relative_variance", INFORMED_RELATIVE_VARIANCE))
    if not 0.0 < informed_limit < 1.0:
        raise ValueError(f"grade_model {element}: informed_relative_variance lies in (0, 1)")
    detected = data.censored.to_numpy(float) <= 0.0
    summary: dict[str, Any] = {
        "unit": unit,
        "composites": int(len(data)),
        "detected": int(detected.sum()),
        "censored": int((~detected).sum()),
        "interval_composites": 0,
        "holes": sorted({str(h) for h in data.hole_id}),
        "composites_by_source": {str(k): int(v) for k, v in data.source.value_counts().items()},
        "cutoffs": list(cutoffs),
        "target_cutoff": target_cutoff,
        "informed_relative_variance": informed_limit,
    }
    minimum = int(merged.get("minimum_data", 10))
    lower = data.lower.to_numpy(float)
    if detected.sum() < minimum or len(np.unique(lower[detected])) < 2:
        summary.update(
            status="unsupported",
            reason=f"fewer than {minimum} detected composites with at least two distinct values",
        )
        return None, summary
    xyz = data[["easting", "northing", "elevation"]].to_numpy(float)
    cell = merged.get("declustering_cell_m")
    placement = merged.get("declustering_placement", "origin")
    upper = data.upper.to_numpy(float)
    # A composite partly or wholly below detection, every limit of it recorded, lies at or
    # below its upper bound, and the population's distribution counts it there. One with a
    # limit nobody recorded is bounded below only, which the estimate cannot place; it enters
    # as its interval on the others' transform.
    below_limit = ~detected & np.isfinite(upper) & (upper > 0)
    counted = detected | below_limit

    def transform_of(weights):
        return censored_normal_score(
            lower[detected],
            upper[below_limit],
            measured_weights=weights[detected[counted]],
            limit_weights=weights[below_limit[counted]],
        )

    transform = transform_of(declustering_weights(xyz[counted], cell, placement=placement))
    bottom = transform.forward(lower)
    top = np.maximum(bottom, transform.forward(np.where(np.isnan(upper), np.inf, upper)))
    interval = top - bottom > 1e-12
    bounds = np.column_stack([bottom, np.where(interval, top, bottom)])
    point = ~interval
    unreliability = 1.0 - np.clip(data.reliability.to_numpy(float), 0.0, 1.0)
    mean_unreliability = float(np.mean(unreliability[detected]))

    anisotropy, declared_ranges = _orientation(merged)
    variogram = merged["variogram"]
    kind = variogram.get("kind", "spherical")
    lags = variogram.get("lags_m") or [r / 5.0 for r in declared_ranges]
    reach = variogram.get("max_distances_m") or [2.0 * r for r in declared_ranges]
    tables, rows = [], []
    for axis_name, direction, lag, longest in zip(
        AXES, anisotropy.axes(), lags, reach, strict=True
    ):
        table = None
        if point.sum() >= 3:
            table = experimental_variogram(
                xyz[point],
                bottom[point],
                lag_m=float(lag),
                max_distance_m=float(longest),
                direction=direction,
                tolerance_deg=float(variogram.get("tolerance_deg", 22.5)),
            )
            rows.append(table.assign(axis=axis_name))
        tables.append(table)
    fit = None
    if variogram.get("fit", True):
        fit = fit_anisotropic_variogram(
            tables,
            anisotropy,
            declared_ranges,
            kind=kind,
            minimum_pairs=int(variogram.get("minimum_pairs", 30)),
            minimum_lags=int(variogram.get("minimum_lags", 3)),
            total=1.0,
        )
    if fit is None:
        nugget = float(variogram["nugget"])
        if not 0.0 <= nugget < 1.0:
            raise ValueError(f"grade_model {element}: the declared nugget share lies in [0, 1)")
        model = CovarianceModel(kind, 1.0 - nugget, declared_ranges[0], nugget, anisotropy)
        status = ("declared", "declared", "declared")
        basis = (
            "declared ranges with the declared nugget share: no axis has "
            f"{int(variogram.get('minimum_lags', 3))} lags of "
            f"{int(variogram.get('minimum_pairs', 30))} pairs"
            if variogram.get("fit", True)
            else "declared ranges with the declared nugget share; fitting not requested"
        )
    else:
        model, status = fit
        basis = (
            "every range fitted"
            if all(s == "fitted" for s in status)
            else "ranges fitted where an axis has enough pairs, declared elsewhere"
        )
    share = (
        unreliability / mean_unreliability
        if mean_unreliability > 0
        else np.ones(len(unreliability))
    )
    error = model.nugget * share
    rng = np.random.default_rng([seed, DRAW_STREAM, zlib.crc32(element.encode())])
    try:
        draws, sampled = draw_models(xyz, bottom, bounds, error, model, sampling, rng)
    except ValueError as failure:
        raise ValueError(
            f"grade_model {element}, fitted from {', '.join(summary['holes'])}: {failure}"
        ) from failure
    scores = bottom.copy()
    if interval.any():
        row_weight = np.concatenate(
            [np.full(len(d.latent), d.weight / len(d.latent)) for d in draws]
        )
        latent = np.concatenate([draw.latent for draw in draws])
        scores[interval] = row_weight @ latent[:, interval] / row_weight.sum()
    experimental = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()
    if len(experimental):
        along = CovarianceModel(kind, model.sill, 1.0, model.nugget)
        for axis_name, axis_range in zip(AXES, model.ranges_m, strict=True):
            chosen = experimental.axis == axis_name
            scaled = experimental.loc[chosen, "lag_m"].to_numpy(float) / axis_range
            experimental.loc[chosen, "model_gamma"] = along.variogram(scaled)
    trend, plunge = anisotropy.major_trend_plunge()
    summary.update(
        status="estimated",
        interval_composites=int(interval.sum()),
        transform={
            "basis": TRANSFORM_BASIS,
            "declustering_cell_m": cell,
            "detected": int(detected.sum()),
            "below_a_limit": int(below_limit.sum()),
            "limit_unrecorded": int((~counted).sum()),
            "distinct_values": int(len(transform.values)),
            "minimum": float(transform.values[0]),
            "maximum": float(transform.values[-1]),
            "lower_tail_log_slope": transform.lower_slope,
            "upper_tail_log_slope": transform.upper_slope,
            "declustered_median": float(transform.back(np.asarray(0.0))),
            "declustering_phase": declustering_phase_record(
                xyz[counted], cell, transform_of, lower[detected], placement=placement
            ),
            "prior_share_above": {
                f"{c:g}": float(transform.exceedance(c, 0.0, 1.0)) for c in cutoffs
            },
        },
        variogram={
            "kind": kind,
            "status": "declared fallback" if fit is None else "fitted",
            "basis": basis,
            "nugget": model.nugget,
            "sill": model.sill,
            "mean_unreliability": mean_unreliability,
            "ranges_m": list(model.ranges_m),
            "range_status": dict(zip(AXES, status, strict=True)),
            "pairs_by_axis": {
                name: int(table.pairs.sum()) if table is not None and len(table) else 0
                for name, table in zip(AXES, tables, strict=True)
            },
            "orientation": {
                "dip_azimuth_deg": anisotropy.dip_azimuth_deg,
                "dip_deg": anisotropy.dip_deg,
                "pitch_deg": anisotropy.pitch_deg,
                "major_trend_deg": trend,
                "major_plunge_deg": plunge,
                "basis": merged["anisotropy"].get("basis", ""),
            },
        },
        sampling={**sampled, "basis": SAMPLING_BASIS},
    )
    return (
        ElementModel(
            element,
            unit,
            cutoffs,
            target_cutoff,
            transform,
            model,
            xyz,
            scores,
            error,
            data.hole_id.astype(str).to_numpy(),
            summary,
            experimental,
            informed_limit,
            bounds,
            draws,
            sampling,
            seed,
        ),
        summary,
    )


def fit_grade_models(
    settings: dict[str, Any],
    holes: HoleEvidence,
    *,
    terrain,
    exclude_holes: Iterable[str] = (),
    seed: int = DEFAULT_SEED,
) -> tuple[dict[str, ElementModel], dict[str, Any]]:
    """One model per declared element from the composites of holes outside ``exclude_holes``:
    :func:`grade_inputs` then :func:`fit_composites` in one call. A drill calculation makes the
    two calls apart through ``grade_cache``, which keeps a fit for reuse; this is the form the
    tests fit by.

    Returns the fitted models (elements with too few detected composites are absent) and a
    summary per element, including the reason an element was not modelled. Each element's
    draws come from its own stream of ``seed`` (the specification's), so a fit repeats, and a
    fit without a hole draws as a fit of the other holes alone would.
    """

    data, units = grade_inputs(settings, holes, terrain=terrain, exclude_holes=exclude_holes)
    return fit_composites(settings, data, units, exclude_holes=exclude_holes, seed=seed)


def grade_inputs(
    settings: dict[str, Any],
    holes: HoleEvidence,
    *,
    terrain,
    exclude_holes: Iterable[str] = (),
) -> tuple[pd.DataFrame, dict[str, str]]:
    """Everything a fit reads from the holes: the composites outside ``exclude_holes``
    (:func:`grade_data`) and the unit each element's declared sources report."""

    excluded = {str(h) for h in exclude_holes}
    if "nugget" not in settings["variogram"]:
        raise ValueError("grade_model variogram needs the nugget share its fallback declares")
    data = grade_data(holes, settings, terrain=terrain, exclude_holes=excluded)
    analyses = holes.analyses
    units = {}
    for element in settings["elements"]:
        found = (
            analyses.loc[
                (analyses.element == element) & analyses.source.isin(settings["sources"]), "unit"
            ]
            .dropna()
            .unique()
            if len(analyses)
            else []
        )
        if len(found) > 1:
            raise ValueError(f"grade_model {element}: the declared sources report {list(found)}")
        units[element] = str(found[0]) if len(found) else ""
    return data, units


def fit_composites(
    settings: dict[str, Any],
    data: pd.DataFrame,
    units: dict[str, str],
    *,
    exclude_holes: Iterable[str] = (),
    seed: int = DEFAULT_SEED,
) -> tuple[dict[str, ElementModel], dict[str, Any]]:
    """:func:`fit_grade_models` from what :func:`grade_inputs` read."""

    excluded = {str(h) for h in exclude_holes}
    models, summary = {}, {}
    for element in settings["elements"]:
        model, record = _fit_element(
            element,
            data[data.element == element].reset_index(drop=True),
            settings,
            unit=units[element],
            seed=seed,
        )
        if model is not None:
            leaked = excluded.intersection(model.holes)
            if leaked:
                raise AssertionError(f"grade model {element} was fitted with withheld {leaked}")
            models[element] = model
        summary[element] = record
    return models, summary


def path_grades(models: dict[str, ElementModel], paths: np.ndarray, edges) -> pd.DataFrame:
    """Predicted grades per bin along a hole, over its plausible paths.

    ``paths`` is (draws, bins, 3): the point at each bin's centre on each plausible path, and
    ``edges`` the bins' measured depths. Each bin's exceedances and expected grade are averaged
    over the paths and the model's own draws, and its P10 to P90 are quantiles of their pooled
    mixture, so the spread includes where the hole may actually run as well as what the data
    leave open.

    A bin is informed (``<element>_informed``) where its relative variance, averaged over the
    paths, is within the model's limit. An uninformed bin carries no grade, quantile or
    exceedance, only its variance: there the model would return the prior.
    """

    points = np.asarray(paths, dtype=float)
    draws, bins = points.shape[:2]
    bounds = np.asarray(edges, dtype=float)
    table: dict[str, Any] = {"from_m": bounds[:-1], "to_m": bounds[1:]}
    for element, model in models.items():
        prediction = model.predict(points.reshape(-1, 3))
        components = len(prediction.mean)
        mean = prediction.mean.reshape(components, draws, bins)
        variance = prediction.variance.reshape(components, draws, bins)
        weight = prediction.weights
        centre = np.tensordot(weight, mean, axes=1)
        along = (
            np.tensordot(weight, variance, axes=1)
            + np.tensordot(weight, (mean - centre) ** 2, axes=1)
        ).mean(axis=0)
        relative = along / model.model.total
        informed = relative <= model.informed_relative_variance
        pooled = ScorePrediction(
            mean.reshape(components * draws, bins),
            variance.reshape(components * draws, bins),
            np.repeat(weight, draws) / draws,
        )

        def known(values, informed=informed):
            return np.where(informed, values, np.nan)

        quantiles = model.transform.back(pooled.quantiles((0.1, 0.5, 0.9)))
        table[f"{element}_informed"] = informed
        table[f"{element}_mean"] = known(pooled.average(model.transform.expected, width=40))
        for name, row in zip(("p10", "p50", "p90"), quantiles, strict=True):
            table[f"{element}_{name}"] = known(row)
        table[f"{element}_kriging_variance"] = along
        table[f"{element}_relative_variance"] = relative
        for cutoff in model.cutoffs:
            table[f"{element}_p_above_{cutoff:g}"] = known(model.exceedance(cutoff, pooled))
    return pd.DataFrame(table)


def interval_probability(settings: dict[str, Any]) -> float:
    """The chance a bin must reach above a cutoff to join a predicted interval
    (:func:`grade_intervals`), as a specification's ``grade_model`` block declares it."""

    return float(settings.get("interval_probability", INTERVAL_PROBABILITY))


def grade_intervals(
    grades: pd.DataFrame,
    models: dict[str, ElementModel],
    *,
    probability: float,
    direction=None,
) -> pd.DataFrame:
    """Runs of bins where a cutoff is exceeded with at least ``probability``.

    A run is consecutive bins each at least ``probability`` likely to lie above the cutoff. It
    states two things about that event, neither the chance that the whole run lies above the
    cutoff, which needs the bins' joint distribution and lies between ``max(0, sum(p) - n + 1)``
    and the least ``p`` (audit DRL-06): ``expected_share``, the share of the run's length
    expected above the cutoff (each bin's chance weighted by its length), and
    ``probability_min``, its least likely bin, the most the whole run can be. Its
    ``expected_grade`` is the mean of the bins' expected grades weighted by their lengths, so a
    short last bin counts for its own metres. A bin the composites do not inform has no
    exceedance, so it never joins a run. The grade is taken as continuous along the plane of the
    element's range ellipsoid (the mineralised structure), so for a hole running in
    ``direction`` (east, north, up) the crossing angle is the angle to that plane, its sine the
    true-thickness factor and the run's length times that factor its true thickness, a thickness
    that holds only if the mineralisation follows that plane. A straight hole in that direction
    reaches each depth along it at that depth times the downward part of the direction below its
    collar, given as the run's vertical depths.
    """

    rows = []
    starts = grades.from_m.to_numpy(float)
    ends = grades.to_m.to_numpy(float)
    downward = abs(float(direction[2])) if direction is not None else float("nan")
    for element, model in models.items():
        factor = float("nan")
        if direction is not None and model.model.anisotropy is not None:
            normal = model.model.anisotropy.axes()[2]
            factor = min(1.0, abs(float(normal @ np.asarray(direction, dtype=float))))
        angle = math.degrees(math.asin(factor)) if math.isfinite(factor) else float("nan")
        for cutoff in model.cutoffs:
            chance = grades[f"{element}_p_above_{cutoff:g}"].to_numpy(float)
            above = chance >= probability
            index = 0
            while index < len(above):
                if not above[index]:
                    index += 1
                    continue
                stop = index
                while stop + 1 < len(above) and above[stop + 1]:
                    stop += 1
                run = slice(index, stop + 1)
                length = float(ends[stop] - starts[index])
                metres = ends[run] - starts[run]
                share = float(metres @ chance[run] / metres.sum())
                least = float(chance[run].min())
                expected = grades[f"{element}_mean"].to_numpy(float)[run]
                rows.append(
                    {
                        "element": element,
                        "unit": model.unit,
                        "cutoff": cutoff,
                        "from_m": float(starts[index]),
                        "to_m": float(ends[stop]),
                        "vertical_from_m": float(starts[index]) * downward,
                        "vertical_to_m": float(ends[stop]) * downward,
                        "length_m": length,
                        "expected_share": share,
                        "probability_min": least,
                        "expected_grade": float(metres @ expected / metres.sum()),
                        "crossing_angle_deg": angle,
                        "true_thickness_factor": factor,
                        "true_thickness_m": length * factor,
                        "statement": (
                            f"{element} above {cutoff:g} {model.unit} expected from "
                            f"{starts[index]:g} to {ends[stop]:g} m"
                            + (
                                f" ({starts[index] * downward:.0f} to "
                                f"{ends[stop] * downward:.0f} m vertical)"
                                if math.isfinite(downward)
                                else ""
                            )
                            + f": expected share {share:.2f} of its length above, its least "
                            f"likely bin {least:.2f}"
                        ),
                    }
                )
                index = stop + 1
    columns = [
        "element",
        "unit",
        "cutoff",
        "from_m",
        "to_m",
        "vertical_from_m",
        "vertical_to_m",
        "length_m",
        "expected_share",
        "probability_min",
        "expected_grade",
        "crossing_angle_deg",
        "true_thickness_factor",
        "true_thickness_m",
        "statement",
    ]
    return pd.DataFrame(rows, columns=columns)
