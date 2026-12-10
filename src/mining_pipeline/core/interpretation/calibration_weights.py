"""How much independent evidence the drilled intervals that calibrate a source hold.

A source's reliability is fitted on drilled composites (``source_calibration``). The composites
of one hole are not independent observations. Mineralisation runs on down a hole for some
metres, so neighbouring composites tend to share their outcome; and some holes are mineralised
along much of their length while others are barren throughout, so every composite of a hole
shares something with the rest of it. Counting each composite as one observation overstates
how much the drilling knows, lets a long hole outweigh a short one by its length alone, and
makes a prior written in composites (``fit_prior_count``) weigh little against hundreds of
correlated composites.

A calibration method (``targets.calibration.method``) says how the intervals are counted:

- ``composites``, the default: every interval counts once, as the fit always has.
- ``holes``: every hole counts once, its intervals sharing its weight equally.
- ``effective``: every hole counts as the independent intervals its correlated ones are worth.
  The correlation of two outcomes of one hole is estimated from the intervals the fit may use
  (:func:`outcome_dependence`): a share common to the whole hole, plus an exponential
  correlation that decays with their separation along the hole, from the indicator variogram
  of the outcome measured between intervals of the same hole. A hole's weighted support is
  divided by its design effect, the variance of the weighted sum under that correlation over
  its variance were the intervals independent (Kish 1965, Survey Sampling).
- ``hierarchical``: the hit rate of the ground a source supports varies from hole to hole
  about a mean for the area. Each quantity's spread between holes is estimated by maximum
  likelihood in a beta-binomial model (Williams 1975, Biometrics 31, 949-952) and every hole
  is weighted as that spread implies (Kleinman 1973, Journal of the American Statistical
  Association 68, 46-54): partial pooling over holes (Gelman and Hill 2007, Data Analysis
  Using Regression and Multilevel/Hierarchical Models, chapter 12). Where the holes' hit
  rates spread no more than chance would (the binomial, the model's boundary), the
  correlation is exactly zero and the method is the default, weights, prior and all.

Every correlation here is clustering within holes, the intraclass correlation: how much two
intervals of the same hole share their outcome, which is the same thing as the share of the
outcome's variance lying between holes' hit rates. None is a correlation between different
holes: every method takes holes as independent of one another, which holes as close as twins
are not.

Every method but the default counts the prior in its own unit, as one hole of
``fit_prior_count`` fully supported adjacent intervals is worth under it, so that the prior
keeps its meaning ("about one hole's worth") and the declared reliability weighs against the
data as much as that hole would. Fewer effective observations shrink a fit towards its declared
value and widen its interval; they do not move it up or down by themselves.

Whatever the method, the outcome's dependence is measured on the fit's intervals where they
have depths, so that every fit records what its intervals and its support are worth as
independent observations (:meth:`CalibrationDesign.effective_sample`), the default included.

What any method can learn is bounded by the holes: intervals of one hole cannot stand in for
another hole, so where few holes are drilled no weighting makes the fit more certain.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

__all__ = [
    "DEFAULT_METHOD",
    "METHODS",
    "CalibrationDesign",
    "Dependence",
    "calibration_design",
    "calibration_method",
    "hole_lift_components",
    "outcome_dependence",
]

METHODS = ("composites", "holes", "effective", "hierarchical")
#: Every interval counts once: the calibration as it has always been made, kept as the default
#: until another method is validated on evidence no method was chosen on.
DEFAULT_METHOD = "composites"
#: Each method's unit of count, in which its support and prior are recorded.
UNITS = {
    "composites": "intervals",
    "holes": "holes",
    "effective": "effective intervals",
    "hierarchical": "effective intervals",
}
#: Numerical guard keeping the beta-binomial's correlation off its bounds, where its
#: parameters are infinite or zero; not a modelled value.
_EDGE = 1e-6


def calibration_method(targets: dict[str, Any]) -> str:
    """The calibration method the ``targets`` block declares (``calibration.method``), the
    default where it declares none."""

    method = targets.get("calibration", {}).get("method", DEFAULT_METHOD)
    if method not in METHODS:
        raise ValueError(f"targets.calibration.method must be one of {METHODS}, not {method!r}")
    return str(method)


@dataclass(frozen=True)
class Dependence:
    """The correlation of two drilled outcomes of one hole as their separation along it grows.

    ``intraclass`` is the share of the outcome's variance that all of a hole's intervals have
    in common, whatever their separation: the intraclass correlation, clustering within holes
    (equally, the share of the variance lying between the holes' mineralised shares).
    ``within_share`` is the share of the rest that two neighbouring intervals still have in
    common, decaying exponentially with the practical range ``range_m`` (95 % of the way gone
    there), which is the downhole range of the mineralisation indicator, not a range of grade
    or across the ground. Intervals of different holes are taken as independent.
    ``estimator`` names how it was measured: ``variogram`` (the indicator variogram along the
    holes), ``anova`` (the intraclass correlation alone, where too few pairs make a variogram)
    or ``none`` (nothing to measure it on, so no correlation).
    """

    intraclass: float
    within_share: float
    range_m: float | None
    spacing_m: float
    estimator: str
    holes: int
    intervals: int

    def correlation(self, lag_m) -> np.ndarray:
        lag = np.abs(np.asarray(lag_m, dtype=float))
        within = (
            np.zeros_like(lag)
            if self.range_m is None
            else self.within_share * np.exp(-3.0 * lag / self.range_m)
        )
        return np.where(lag == 0, 1.0, self.intraclass + (1.0 - self.intraclass) * within)

    def effective_count(self, count: float) -> float:
        """What ``count`` adjacent intervals of one hole, ``spacing_m`` apart, are worth as
        independent ones: the count over the design effect of their mean (for an exchangeable
        correlation Kish's ``1 + (count - 1) * rho``)."""

        n = float(count)
        if n <= 1.0:
            return n
        lags = np.arange(1, math.ceil(n))
        pairs = np.maximum(n - lags, 0.0)
        spread = n + 2.0 * float(np.sum(pairs * self.correlation(lags * self.spacing_m)))
        return n * n / spread

    def as_record(self) -> dict[str, Any]:
        return {
            "estimator": self.estimator,
            "intraclass_correlation": self.intraclass,
            "within_hole_share": self.within_share,
            "within_hole_range_m": self.range_m,
            "spacing_m": self.spacing_m,
            "holes": self.holes,
            "intervals": self.intervals,
        }


def outcome_dependence(hole_ids, from_m, to_m, mineralised) -> Dependence:
    """The dependence of the drilled outcomes, measured on the intervals given (the ones a fit
    may use, never a withheld hole's).

    The indicator variogram of the outcome is measured between intervals of the same hole, on
    lags of the median interval length up to half the longest hole (the rule of thumb of
    Journel and Huijbregts 1978, Mining Geostatistics: lags up to half the field, 30 pairs or
    more each), and fitted by Cressie's weighted least squares (``geostatistics.fit_variogram``)
    with an exponential model, the covariance of an indicator that changes state down the hole
    as a Markov chain does (Carle and Fogg 1996, Mathematical Geology 28, 453-476). Its sill is
    the variance within holes, so the share of the outcome's whole variance that it leaves is
    the share common to a hole. Where too few pairs make a variogram, that share is the
    intraclass correlation of one-way analysis of variance (Donner 1986, International
    Statistical Review 54, 67-82) and no decay along the hole is measured.
    """

    from mining_pipeline.core.geostatistics import experimental_variogram, fit_variogram

    y = np.asarray(mineralised, dtype=float)
    start, end = np.asarray(from_m, dtype=float), np.asarray(to_m, dtype=float)
    names, index = np.unique(np.asarray(hole_ids), return_inverse=True)
    spacing = float(np.median(end - start)) if len(y) else 0.0
    variance = float(y.var()) if len(y) else 0.0
    counts = np.bincount(index, minlength=len(names))
    none = Dependence(0.0, 0.0, None, spacing, "none", len(names), len(y))
    if len(names) < 2 or variance == 0.0 or not (counts > 1).any():
        return none
    middle = (start + end) / 2.0
    tops = np.full(len(names), np.inf)
    bottoms = np.full(len(names), -np.inf)
    np.minimum.at(tops, index, start)
    np.maximum.at(bottoms, index, end)
    longest = float(np.max(bottoms - tops))
    reach = longest / 2.0
    # Each hole is set beside the others further apart than any lag, so the variogram counts
    # only pairs of intervals in the same hole.
    apart = 2.0 * (longest + spacing)
    points = np.column_stack([index * apart, middle])
    try:
        model = fit_variogram(
            experimental_variogram(points, y, lag_m=spacing, max_distance_m=reach),
            kind="exponential",
        )
    except ValueError:
        model = None
    if model is not None:
        common = min(max(1.0 - model.total / variance, 0.0), 1.0)
        share = model.sill / model.total if model.total > 0 else 0.0
        return Dependence(common, share, model.range_m, spacing, "variogram", len(names), len(y))
    means = np.bincount(index, weights=y) / counts
    k, n = len(names), len(y)
    between_square = float(np.sum(counts * (means - y.mean()) ** 2)) / (k - 1)
    within_square = float(np.sum((y - means[index]) ** 2)) / (n - k)
    size = (n - float(np.sum(counts**2)) / n) / (k - 1)
    denominator = between_square + (size - 1.0) * within_square
    rho = (between_square - within_square) / denominator if denominator > 0 else 0.0
    return Dependence(min(max(rho, 0.0), 1.0), 0.0, None, spacing, "anova", k, n)


def _beta_binomial_correlation(trials, successes) -> tuple[float | None, float | None]:
    """The maximum-likelihood mean and intraclass correlation of a beta-binomial over groups
    with (possibly fractional) ``trials`` and ``successes``; ``(None, None)`` where they cannot
    be told apart: fewer than two groups, no group of more than one trial, or every trial a
    success or none.

    The correlation is the one between two trials of the same group (a hole), not between
    groups. Zero, the binomial, is the boundary of the model, where its parameters are
    infinite; the likelihood there is evaluated exactly (at the pooled share, its maximum) and
    chosen whenever no correlation inside the boundary does better, so that groups whose
    shares spread no more than chance would give exactly zero, not a small number the search
    stopped at.
    """

    from scipy.optimize import minimize
    from scipy.special import betaln

    n = np.asarray(trials, dtype=float)
    y = np.asarray(successes, dtype=float)
    keep = n > 0
    n, y = n[keep], np.clip(y[keep], 0.0, n[keep])
    if len(n) < 2 or not (n > 1.0).any() or y.sum() <= 0.0 or y.sum() >= n.sum():
        return None, None

    def negative_log_likelihood(parameters):
        mean, rho = parameters
        spread = (1.0 - rho) / rho
        a, b = mean * spread, (1.0 - mean) * spread
        return -float(np.sum(betaln(y + a, n - y + b) - betaln(a, b)))

    pooled = float(y.sum() / n.sum())
    found = minimize(
        negative_log_likelihood,
        x0=np.array([min(max(pooled, _EDGE), 1.0 - _EDGE), 0.5]),
        method="L-BFGS-B",
        bounds=[(_EDGE, 1.0 - _EDGE), (_EDGE, 1.0 - _EDGE)],
    )
    # The beta-binomial's limit as the correlation falls to zero (its terms without the
    # parameters left out, as above).
    binomial = -float(np.sum(y * math.log(pooled) + (n - y) * math.log(1.0 - pooled)))
    if binomial <= float(found.fun):
        return pooled, 0.0
    return float(found.x[0]), float(found.x[1])


@dataclass(frozen=True)
class CalibrationDesign:
    """How a calibration method counts the intervals a fit may use (built from those alone by
    :func:`calibration_design`, so a withheld hole shapes no weight)."""

    method: str
    hole_index: np.ndarray
    middle_m: np.ndarray
    holes: int
    dependence: Dependence | None = None

    @property
    def unit(self) -> str:
        return UNITS[self.method]

    @property
    def intervals(self) -> int:
        return len(self.hole_index)

    def weights(self, values, mineralised) -> tuple[np.ndarray, float | None]:
        """Each interval's weight in the method's unit when ``values`` (a source's support or
        mass against, or ones for the intervals themselves) are summed over the intervals, and
        the intraclass correlation behind it, clustering within holes (``None`` where the
        method uses none).

        Under ``effective`` a hole's weights divide its values by their design effect
        (:meth:`design_effect_weights`). Under ``hierarchical`` a hole's values count as
        Kish's effective number of them over ``1 + rho (m - 1)``, with ``rho`` the source's
        beta-binomial intraclass correlation (the outcome's where the source's holes cannot
        measure one); at ``rho`` zero every weight is exactly one.
        """

        v = np.clip(np.asarray(values, dtype=float), 0.0, None)
        y = np.asarray(mineralised, dtype=float)
        if v.shape != self.hole_index.shape or y.shape != v.shape:
            raise ValueError("one value and one outcome per interval of the design")
        if self.method == "composites":
            return np.ones(len(v)), None
        counts = np.bincount(self.hole_index, minlength=self.holes).astype(float)
        if self.method == "holes":
            return 1.0 / counts[self.hole_index], None
        if self.method == "hierarchical":
            total = np.bincount(self.hole_index, weights=v, minlength=self.holes)
            squares = np.bincount(self.hole_index, weights=v * v, minlength=self.holes)
            hits = np.bincount(self.hole_index, weights=v * y, minlength=self.holes)
            # Kish's effective number of a hole's values, the trials its weighted share is
            # worth were its intervals independent; the hole's share keeps its proportion.
            size = np.divide(total**2, squares, out=np.zeros(self.holes), where=squares > 0)
            share = np.divide(hits, total, out=np.zeros(self.holes), where=total > 0)
            _, rho = _beta_binomial_correlation(size, share * size)
            if rho is None:
                _, rho = _beta_binomial_correlation(counts, np.bincount(
                    self.hole_index, weights=y, minlength=self.holes))  # fmt: skip
            rho = 0.0 if rho is None else rho
            effect = 1.0 + rho * np.maximum(size - 1.0, 0.0)
            return 1.0 / effect[self.hole_index], rho
        assert self.dependence is not None
        return self.design_effect_weights(v), self.dependence.intraclass

    def design_effect_weights(self, values) -> np.ndarray:
        """Each interval's weight under the outcome's measured dependence: a hole's values
        divided by their design effect ``v' R v / v' v``, for the hole's values ``v`` and the
        correlation ``R`` of its intervals' outcomes (Kish 1965), so that a sum of them counts
        as many independent fully weighted intervals as it is worth."""

        if self.dependence is None:
            raise ValueError("the design has no measured dependence of the outcome")
        v = np.clip(np.asarray(values, dtype=float), 0.0, None)
        weight = np.ones(len(v))
        for hole in range(self.holes):
            member = np.flatnonzero(self.hole_index == hole)
            values_here = v[member]
            spread = float(values_here @ values_here)
            if spread <= 0.0:
                continue
            depth = self.middle_m[member]
            correlation = self.dependence.correlation(depth[:, None] - depth[None, :])
            weight[member] = spread / float(values_here @ correlation @ values_here)
        return weight

    def effective_sample(self, values) -> tuple[float, float] | None:
        """What the design's intervals, and ``values`` summed over them (a source's support or
        mass against), are worth as independent fully weighted intervals under the outcome's
        measured dependence, whatever the method counts them as; ``None`` without a measured
        dependence. It describes the evidence and changes no fit."""

        if self.dependence is None:
            return None
        v = np.clip(np.asarray(values, dtype=float), 0.0, None)
        own = self.design_effect_weights(np.ones(self.intervals))
        return float(own.sum()), float(np.sum(self.design_effect_weights(v) * v))

    def prior(self, count: float, rho: float | None = None) -> float:
        """The prior of ``count`` fully supported intervals in the method's unit: what one hole
        of that many adjacent intervals is worth under it."""

        count = float(count)
        if self.method == "composites":
            return count
        if self.method == "holes":
            return count * self.holes / max(self.intervals, 1)
        if self.method == "hierarchical":
            return count / (1.0 + (rho or 0.0) * max(count - 1.0, 0.0))
        assert self.dependence is not None
        return self.dependence.effective_count(count)


def calibration_design(method: str, intervals) -> CalibrationDesign:
    """The design of ``method`` over ``intervals`` (``hole_id``, and for the ``effective``
    method ``from_m``, ``to_m`` and ``mineralised``): the intervals a fit may use, never a
    withheld hole's, since the dependence is measured on them. Whatever the method, the
    outcome's dependence is measured where the intervals have depths and outcomes, for the
    fit's record of what its evidence is worth (:meth:`CalibrationDesign.effective_sample`)."""

    if method not in METHODS:
        raise ValueError(f"calibration method must be one of {METHODS}, not {method!r}")
    holes = intervals["hole_id"].to_numpy() if len(intervals) else np.zeros(0, dtype=object)
    names, index = np.unique(holes, return_inverse=True)
    has_depths = {"from_m", "to_m"} <= set(intervals.columns)
    middle = (
        ((intervals["from_m"] + intervals["to_m"]) / 2.0).to_numpy(float)
        if has_depths
        else np.zeros(len(intervals))
    )
    if method == "effective" and not has_depths:
        raise ValueError("the effective calibration needs each interval's from_m and to_m")
    dependence = None
    if has_depths and "mineralised" in intervals.columns:
        dependence = outcome_dependence(
            holes, intervals["from_m"], intervals["to_m"], intervals["mineralised"].to_numpy(bool)
        )
    return CalibrationDesign(method, index.astype(int), middle, len(names), dependence)


def hole_lift_components(values, mineralised, hole_index) -> tuple[float | None, float | None]:
    """The lift of the share mineralised under a source over the base rate, taken apart into
    which holes it favours and where it favours them within a hole.

    Between holes each hole counts once: its mean value against its mineralised share, the
    lift of their value-weighted mean share over the mean share of the holes. Within holes
    each interval is set against its own hole's share: the summed lift of the mineralised
    share under the source over that share, as a part of the way to certainty, which is zero
    for a source that tells mineralised holes from barren ones but not where in them. Both are
    unshrunk measures of the drilling alone; ``None`` where the drilling cannot measure one.
    """

    v = np.clip(np.asarray(values, dtype=float), 0.0, None)
    y = np.asarray(mineralised, dtype=float)
    index = np.asarray(hole_index, dtype=int)
    if not len(v):
        return None, None
    holes = int(index.max()) + 1
    counts = np.bincount(index, minlength=holes).astype(float)
    present = counts > 0
    share = np.bincount(index, weights=y, minlength=holes)[present] / counts[present]
    mean_value = np.bincount(index, weights=v, minlength=holes)[present] / counts[present]
    between = None
    base = float(share.mean())
    if mean_value.sum() > 0 and base < 1.0:
        precision = float(mean_value @ share / mean_value.sum())
        between = (precision - base) / (1.0 - base)
    own = np.zeros(holes)
    own[present] = share
    room = float(np.sum(v * (1.0 - own[index])))
    within = float(np.sum(v * (y - own[index]))) / room if room > 0 else None
    return between, within
