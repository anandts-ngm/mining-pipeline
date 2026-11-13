"""Source reliabilities measured on drilled outcomes, shrunk towards a declared prior.

A source's reliability is the belief it commits where it fully supports the target. Measured
on drilled intervals, it is how far the source lifts the chance of mineralisation above what
the drilling finds anywhere. The share of the intervals a source fully supports that turned
out mineralised is its precision, and the mineralised share of all the intervals is the base
rate ``b``; the reliability is ``(precision - b) / (1 - b)``, the part of the way from the
base rate to certainty that the source goes, and zero for a source at or below the base rate.
This is the measure of increased belief of Shortliffe and Buchanan (1975, Mathematical
Biosciences 23, 351-379), the proportionate decrease in disbelief that evidence brings.
Intervals the source only partly supports count in proportion to that support.

The precision itself is not the reliability, because the rule that combines the sources
knows no base rate. A source with no skill supports intervals that are mineralised at the
base rate, and Dempster's rule adds two such sources' beliefs into more than either: at a
base rate of 0.30, two sources of precision 0.30 combine to 0.51 where both support, while
the mineralised share there is still 0.30. Measured as lift, a source with no skill commits
nothing. A belief built from these reliabilities is counted from the base rate up; it is not
the frequency of mineralisation.

Because a few holes cannot pin the precision down, it is shrunk towards the declared
reliability by a Beta prior of declared strength, and every fit reports how much support it
actually rested on.

The fit is a parameter choice, so a hold-out test must make it inside each fold, from the
holes that fold keeps; otherwise the withheld holes would grade a reliability they chose.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from mining_pipeline.core.interpretation.target_model import ActiveCells, SourceModel

__all__ = ["ReliabilityFit", "fit_reliability", "rescaled_source", "unit_support"]


@dataclass(frozen=True)
class ReliabilityFit:
    source: str
    declared: float
    fitted: float
    #: Support summed over the drilled intervals, and over the mineralised ones among them.
    support: float
    mineralised_support: float
    prior_count: float
    intervals: int
    #: The mineralised share of the intervals; ``None`` without an interval.
    base_rate: float | None = None
    #: The shrunk mineralised share of the supported intervals, and its lift over the base
    #: rate before the floor at zero; ``None`` where the drilling cannot measure them.
    precision: float | None = None
    lift: float | None = None

    def as_record(self) -> dict:
        return {
            "source": self.source,
            "declared_reliability": self.declared,
            "fitted_reliability": self.fitted,
            "precision": self.precision,
            "base_rate": self.base_rate,
            "lift": self.lift,
            "support_on_intervals": self.support,
            "support_on_mineralised": self.mineralised_support,
            "prior_count": self.prior_count,
            "intervals": self.intervals,
        }


def unit_support(
    source: SourceModel,
    cells: np.ndarray,
    *,
    reliability: float,
    active: ActiveCells | None = None,
) -> np.ndarray:
    """(intervals,) the source's option-weighted support at each interval, per unit reliability.

    ``cells`` is (intervals, draws) flat cell indices of each interval's position draws, -1
    outside the grid; a draw outside the grid supports nothing. ``reliability`` is the one the
    source's layers were built with, so dividing by it recovers the support before discounting.

    Each option's layer is built, read at the intervals and dropped: holding every full-grid
    option of a large source in memory just to read it at a few hundred intervals is not
    needed. With ``active``, the cells the realisations will combine, each layer's masses on
    those cells are kept in the source's compact store as it is built, so the realisations do
    not build the option a second time. The support is still read from the layer itself: the
    store holds single-precision values on the active cells only, and an interval's draw can
    fall outside them (in a cell whose centre is above ground, or outside the analysis extent).
    """

    if reliability <= 0:
        raise ValueError(f"{source.name}: a zero reliability leaves no support to measure")
    cells = np.asarray(cells)
    inside = cells >= 0
    safe = np.where(inside, cells, 0)
    support = np.zeros(cells.shape[0])
    for index, weight in enumerate(source.option_weights):
        if weight <= 0:
            continue
        layer = source.full_layer(index, keep_for=active)
        values = np.where(inside, np.asarray(layer.target, dtype=float).reshape(-1)[safe], 0.0)
        support += weight * values.mean(axis=1)
    return support * source.scale / reliability


def fit_reliability(
    name: str,
    support: np.ndarray,
    mineralised: np.ndarray,
    *,
    declared: float,
    prior_count: float,
) -> ReliabilityFit:
    """The lift of the source's Beta-shrunk precision over the base rate, floored at zero.

    ``support`` and ``mineralised`` hold every interval the fit may use, whether the source
    supports it or not. The base rate ``b`` is the mineralised share of them all, and the
    precision the support-weighted mineralised share::

        precision = (sum of support on mineralised + a) / (sum of support + prior_count)
        lift      = (precision - b) / (1 - b)

    ``a = prior_count * (b + declared * (1 - b))`` places a Beta prior of ``prior_count``
    intervals of full support at the precision whose lift is ``declared``. The lift is then the
    mean of the measured lift and the declared reliability, weighted by the support and the
    prior count, so with little support the declared value stands. The reliability is the
    lift, and zero where the source does no better than the base rate.

    Judgement: the prior is centred on the precision whose lift is ``declared``, not on
    ``declared`` itself, so that a declared reliability and a fitted one are the same kind of
    number and a source the drilling says little about keeps what it declared.

    Where the drilling cannot measure the source the declared reliability stands as it is:
    with no interval, with none the source supports, and with every interval mineralised.
    Judgement: Shortliffe and Buchanan set the measure to one where the base rate is one, but
    with no barren interval nothing tells the source from chance, so it is left unmeasured.
    """

    s = np.clip(np.asarray(support, dtype=float), 0.0, 1.0)
    y = np.asarray(mineralised, dtype=float)
    if s.shape != y.shape:
        raise ValueError(f"{name}: one support value per drilled interval")
    if not 0.0 <= declared <= 1.0 or prior_count < 0:
        raise ValueError(f"{name}: the prior needs a reliability in [0, 1] and a nonnegative count")
    total, hits = float(s.sum()), float((s * y).sum())
    base = float(y.mean()) if len(y) else None
    precision = lift = None
    fitted = declared
    if base is not None and total > 0:
        prior_precision = base + declared * (1.0 - base)
        precision = (hits + prior_count * prior_precision) / (total + prior_count)
        if base < 1.0:
            lift = (precision - base) / (1.0 - base)
            fitted = min(max(lift, 0.0), 1.0)
    return ReliabilityFit(
        name,
        declared,
        float(fitted),
        total,
        hits,
        float(prior_count),
        len(s),
        base,
        precision,
        lift,
    )


def rescaled_source(source: SourceModel, reliability: float, *, declared: float) -> SourceModel:
    """The source discounted to ``reliability`` instead of the ``declared`` one it was built at.

    Target and against masses scale together (Shafer discounting), so the source keeps its
    shape and only how much it commits changes. The copy shares the original's stored layers.
    Each builder commits at most its declared reliability in any cell, so a fitted reliability
    up to one keeps every cell's committed mass within one.
    """

    import dataclasses

    if declared <= 0 or not 0.0 <= reliability <= 1.0:
        raise ValueError(f"{source.name}: reliabilities must lie in (0, 1]")
    return dataclasses.replace(source, scale=source.scale * reliability / declared)
