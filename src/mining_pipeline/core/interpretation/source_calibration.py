"""Source reliabilities measured on drilled outcomes, shrunk towards a declared prior.

A source's reliability is the belief it commits where it fully supports the target. Measured
on drilled intervals, that is the share of intervals the source fully supports that turned
out mineralised: its precision. Intervals the source only partly supports count in proportion
to that support. Because a few holes cannot pin that share down, it is shrunk towards the
declared reliability by a Beta prior of declared strength, and every fit reports how much
support it actually rested on.

The fit is a parameter choice, so a hold-out test must make it inside each fold, from the
holes that fold keeps; otherwise the withheld holes would grade a reliability they chose.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from mining_pipeline.core.interpretation.target_model import SourceModel
from mining_pipeline.core.interpretation.volume_stack import BeliefLayer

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

    def as_record(self) -> dict:
        return {
            "source": self.source,
            "declared_reliability": self.declared,
            "fitted_reliability": self.fitted,
            "support_on_intervals": self.support,
            "support_on_mineralised": self.mineralised_support,
            "prior_count": self.prior_count,
            "intervals": self.intervals,
        }


def unit_support(source: SourceModel, cells: np.ndarray, *, reliability: float) -> np.ndarray:
    """(intervals,) the source's option-weighted support at each interval, per unit reliability.

    ``cells`` is (intervals, draws) flat cell indices of each interval's position draws, -1
    outside the grid; a draw outside the grid supports nothing. ``reliability`` is the one the
    source's layers were built with, so dividing by it recovers the support before discounting.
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
        # Built once here and dropped: holding every full-grid option of a large source in
        # memory just to read it at a few hundred intervals is not needed.
        option = source.options[index]
        layer = option if isinstance(option, BeliefLayer) else option()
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
    """Beta-shrunk precision: (sum of support on mineralised + a) / (sum of support + a + b).

    ``a`` and ``b`` place a Beta prior with mean ``declared`` and strength ``prior_count``
    intervals of full support, so with little support the declared value stands.
    """

    s = np.clip(np.asarray(support, dtype=float), 0.0, 1.0)
    y = np.asarray(mineralised, dtype=float)
    if s.shape != y.shape:
        raise ValueError(f"{name}: one support value per drilled interval")
    if not 0.0 <= declared <= 1.0 or prior_count < 0:
        raise ValueError(f"{name}: the prior needs a reliability in [0, 1] and a nonnegative count")
    a, b = declared * prior_count, (1.0 - declared) * prior_count
    total, hits = float(s.sum()), float((s * y).sum())
    fitted = (hits + a) / (total + a + b) if total + a + b > 0 else declared
    return ReliabilityFit(name, declared, float(fitted), total, hits, float(prior_count), len(s))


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
