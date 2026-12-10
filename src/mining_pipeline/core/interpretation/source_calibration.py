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

The side against the target is measured on its own. A source counts against the target where
its reading is not anomalous, and how often mineralisation still lies there says nothing of
how often it lies under the anomaly: a target can be too deep, covered, small or of a style the
method does not see. The mineralised share of the intervals a source counts against is its
miss rate ``q``, and the reliability of its absence is ``(b - q) / b``, the measure of
increased disbelief of Shortliffe and Buchanan (1975), zero for a source whose quiet ground is
mineralised as often as anywhere. It is shrunk the same way towards the declared absence
reliability. Belief and disbelief fitted apart from drilled outcomes are the data-driven
evidential belief functions of Carranza and Hale (2003, Ore Geology Reviews 22, 117-132).

The fit is a parameter choice, so a hold-out test must make it inside each fold, from the
holes that fold keeps; otherwise the withheld holes would grade a reliability they chose.

How the intervals are counted is a calibration method (``calibration_weights``): by default
every interval once, as if the composites of a hole were independent; the other methods count
holes, or the independent intervals a hole's correlated ones are worth, and every fit records
its method, its holes and what its intervals were worth. Four things are kept apart in a fit's
record: the reliability (the point estimate), what the evidence is worth (the effective
sample), how certain the fit is (its interval) and nothing of how well the source ranks the
intervals, which only the hold-outs measure (``core.drilling.source_skill``).

Every fit also records where its value comes from: the declared prior, how much of the fit is
that prior and how much the drilling (``prior_share`` and ``data_share``), the holes its support
lies in, and in words whether the drilling measured it at all (``validation``). A fit that is
mostly its prior is largely unvalidated by the drilling: its declared value is not established,
and it is not lowered for that reason either, since too little support says nothing about it.

A specification says what kind of prior each fitted source declares (``prior.kind`` beside
``fit_prior_count``, :data:`PRIOR_KINDS`) and on what basis; a source that says nothing keeps its
declared value as an existing assumption with no recorded basis, so no basis is invented for it.
A prior estimated from the drilling a fit is made from (``fold_local``) rests on the same
intervals the fit counts, so it carries no pseudo-count of its own (``fit_prior_count`` zero):
counting it as a prior as well as in the likelihood would count those intervals twice. Every fit
records its prior's kind and basis, and how the support it was measured on was built
(:class:`Provenance`).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation.calibration_weights import (
    CalibrationDesign,
    hole_lift_components,
)
from mining_pipeline.core.interpretation.target_model import ActiveCells, SourceModel

__all__ = [
    "INTERVAL_CONFIDENCE",
    "LARGELY_PRIOR",
    "PRIOR_KINDS",
    "UNRECORDED",
    "UNRECORDED_READING",
    "VALIDATION_WORDS",
    "AbsenceFit",
    "Provenance",
    "ReliabilityFit",
    "fit_absence_reliability",
    "fit_reliability",
    "rescaled_source",
    "unit_masses",
    "unit_support",
    "fit_validation",
    "prior_provenance",
]

#: The confidence of a fit's interval: the hold-outs' own (``validation.holdout_metrics``).
INTERVAL_CONFIDENCE = 0.9


#: The prior's share of a fit above which the fit is mostly its declared value. Judgement:
#: half is where the declared prior and the drilling weigh equally in the fit.
LARGELY_PRIOR = 0.5
#: How far the drilling measured a fit (``validation`` in its record), in words.
VALIDATION_WORDS = {
    "unmeasured": "unmeasured: the drilling cannot test it, so its declared value stands",
    "largely unvalidated": (
        "largely unvalidated: mostly its declared prior, so the drilling has not established "
        "it, and it is not lowered for that reason either"
    ),
    "mostly measured": "mostly measured: the drilling weighs more in it than its declared prior",
}


def fit_validation(support: float, prior: float, measured: bool) -> str:
    """Whether the drilling measured a fit (a key of :data:`VALIDATION_WORDS`): not at all, or
    by how much its support outweighs its prior count, both in the fit's unit."""

    if not measured or support <= 0:
        return "unmeasured"
    return "largely unvalidated" if prior / (prior + support) > LARGELY_PRIOR else "mostly measured"


def _shares(support: float, prior: float, measured: bool) -> dict[str, Any]:
    """A fit's record of what its value rests on: the shares of its prior and of the drilling
    in it, and in words whether the drilling measured it. The fitted precision (or miss rate) is
    the mean of the drilling's and the prior's weighted by these shares; the reliability is that
    mean's lift, floored at zero."""

    total = support + prior
    word = fit_validation(support, prior, measured)
    return {
        "prior_share": prior / total if measured and total > 0 else 1.0,
        "data_share": support / total if measured and total > 0 else 0.0,
        "validation": word,
        "validation_reading": VALIDATION_WORDS[word],
    }


#: The kinds of prior a fitted source may declare (``prior.kind``), in words. A source that
#: declares none is ``unrecorded``, which a specification cannot declare.
PRIOR_KINDS = {
    "literature": "informed by published studies",
    "independent": "calibrated on drilling outside the data the run evaluates",
    "fold_local": (
        "estimated in each fit from the drilling that fit keeps; it rests on the intervals the "
        "fit counts, so it adds no pseudo-count"
    ),
    "judgement": "an expert judgement",
    "weakly_informative": "weakly informative",
}
UNRECORDED = "unrecorded"
UNRECORDED_READING = "an existing assumption with no recorded basis, unvalidated"


@dataclass(frozen=True)
class Provenance:
    """What a fit's declared prior is (``prior_kind`` of :data:`PRIOR_KINDS`, or
    ``unrecorded``) and its basis in words, and how the support the fit counts was measured
    (``support``, in words; ``None`` where not recorded)."""

    prior_kind: str = UNRECORDED
    prior_basis: str | None = None
    support: str | None = None

    def as_record(self) -> dict[str, Any]:
        return {
            "prior_kind": self.prior_kind,
            "prior_kind_reading": PRIOR_KINDS.get(self.prior_kind, UNRECORDED_READING),
            "prior_basis": self.prior_basis,
            "support_measured": self.support,
        }


def prior_provenance(name: str, block: dict[str, Any]) -> Provenance:
    """The prior provenance a fitted source's specification ``block`` declares (``prior``,
    with ``kind`` and ``basis``), refused where it is not one of :data:`PRIOR_KINDS`, has no
    basis, or is ``fold_local`` with a pseudo-count (``fit_prior_count`` above zero)."""

    declared = block.get("prior")
    if declared is None:
        return Provenance()
    if not isinstance(declared, dict) or set(declared) - {"kind", "basis"}:
        raise ValueError(f"targets.sources.{name}.prior holds only a kind and a basis")
    kind = declared.get("kind")
    if kind not in PRIOR_KINDS:
        raise ValueError(
            f"targets.sources.{name}.prior.kind must be one of {sorted(PRIOR_KINDS)}, not {kind!r}"
        )
    basis = declared.get("basis")
    if not isinstance(basis, str) or not basis.strip():
        raise ValueError(f"targets.sources.{name}.prior needs its basis in words")
    if kind == "fold_local" and float(block.get("fit_prior_count") or 0.0) != 0.0:
        raise ValueError(
            f"targets.sources.{name}: a fold-local prior is estimated from the intervals the fit "
            "counts, so a pseudo-count would count them twice; declare fit_prior_count 0"
        )
    return Provenance(prior_kind=str(kind), prior_basis=basis.strip())


@dataclass(frozen=True)
class Counting:
    """How a fit counted its intervals (``calibration_weights``).

    ``unit`` is what the fit's support, mass against and prior count are counted in, and
    ``effective_intervals`` what all its intervals are worth together in it (their number for
    the default method). ``supporting_holes`` are the holes where the source gives the values
    any weight, and ``mineralised_supporting_holes`` those where it does on a mineralised
    interval. ``effective_sample`` and ``effective_support`` are what the intervals, and the
    values summed over them, are worth as independent intervals under the outcome's measured
    dependence (``dependence``), whatever the method counts them as: a description of the
    evidence that changes no fit. ``intraclass_correlation`` is the correlation behind the
    weights of a method that uses one: clustering within holes, never a correlation between
    holes. ``interval`` is the fitted reliability's interval at
    :data:`INTERVAL_CONFIDENCE`, from the Beta posterior of the precision (or miss rate) the
    fit is the mean of, the base rate held as measured; it is only as wide as the method's
    count of the evidence makes it, so under the default it treats every interval as
    independent. ``lift_between_holes`` and ``lift_within_holes`` take the unshrunk lift apart
    into which holes the source favours and where within them
    (``calibration_weights.hole_lift_components``).
    """

    method: str = "composites"
    unit: str = "intervals"
    holes: int | None = None
    effective_intervals: float | None = None
    intraclass_correlation: float | None = None
    interval: tuple[float, float] | None = None
    lift_between_holes: float | None = None
    lift_within_holes: float | None = None
    supporting_holes: int | None = None
    mineralised_supporting_holes: int | None = None
    effective_sample: float | None = None
    effective_support: float | None = None
    dependence: dict[str, Any] | None = None

    def as_record(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "unit": self.unit,
            "holes": self.holes,
            "supporting_holes": self.supporting_holes,
            "mineralised_supporting_holes": self.mineralised_supporting_holes,
            "effective_intervals": self.effective_intervals,
            "effective_sample": self.effective_sample,
            "effective_support": self.effective_support,
            "outcome_dependence": self.dependence,
            "intraclass_correlation": self.intraclass_correlation,
            "reliability_interval": None if self.interval is None else list(self.interval),
            "interval_confidence": INTERVAL_CONFIDENCE,
            "lift_between_holes": self.lift_between_holes,
            "lift_within_holes": self.lift_within_holes,
        }


@dataclass(frozen=True)
class ReliabilityFit:
    source: str
    declared: float
    fitted: float
    #: Support summed over the drilled intervals, and over the mineralised ones among them,
    #: in the counting's unit.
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
    counting: Counting = Counting()
    provenance: Provenance = Provenance()

    @property
    def shares(self) -> dict[str, Any]:
        """The prior's and the drilling's shares of the fit and whether the drilling measured
        it (``prior_share`` one where it cannot)."""

        return _shares(self.support, self.prior_count, self.lift is not None)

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
            **self.shares,
            **self.provenance.as_record(),
            "intervals": self.intervals,
            **self.counting.as_record(),
        }


@dataclass(frozen=True)
class AbsenceFit:
    """The reliability of a source's absence (its non-anomalous reading), declared and fitted."""

    source: str
    declared: float
    fitted: float
    #: Mass against the target summed over the drilled intervals (per unit reliability), and
    #: over the mineralised ones among them.
    against: float
    mineralised_against: float
    prior_count: float
    intervals: int
    #: The mineralised share of the intervals; ``None`` without an interval.
    base_rate: float | None = None
    #: The shrunk mineralised share of the intervals the source counts against, and the
    #: decrease of belief it measures before the floor at zero; ``None`` where the drilling
    #: cannot measure them.
    miss_rate: float | None = None
    decrease: float | None = None
    counting: Counting = Counting()
    provenance: Provenance = Provenance()

    @property
    def shares(self) -> dict[str, Any]:
        """The prior's and the drilling's shares of the fit and whether the drilling measured
        it (``prior_share`` one where it cannot)."""

        return _shares(self.against, self.prior_count, self.decrease is not None)

    def as_record(self) -> dict:
        return {
            "source": self.source,
            "declared_absence_reliability": self.declared,
            "fitted_absence_reliability": self.fitted,
            "miss_rate": self.miss_rate,
            "base_rate": self.base_rate,
            "decrease": self.decrease,
            "against_on_intervals": self.against,
            "against_on_mineralised": self.mineralised_against,
            "prior_count": self.prior_count,
            **self.shares,
            **self.provenance.as_record(),
            "intervals": self.intervals,
            **self.counting.as_record(),
        }


@dataclass(frozen=True)
class _Counted:
    total: float
    hits: float
    base: float | None
    prior: float
    counting: Counting


def _counted(
    name: str,
    values: np.ndarray,
    y: np.ndarray,
    prior_count: float,
    design: CalibrationDesign | None,
) -> _Counted:
    """The sums a fit takes over its intervals: ``values`` and ``values`` on mineralised
    intervals, the base rate and the prior count, each in the unit ``design`` counts in (every
    interval once without one)."""

    if design is not None and design.intervals != len(y):
        raise ValueError(f"{name}: the calibration design counts other intervals")
    if design is None or design.method == "composites":
        total, hits = float(values.sum()), float((values * y).sum())
        base = float(y.mean()) if len(y) else None
        prior, effective, rho = float(prior_count), float(len(y)), None
    else:
        weights, rho = design.weights(values, y)
        total, hits = float(np.sum(weights * values)), float(np.sum(weights * values * y))
        own, _ = design.weights(np.ones(len(y)), y)
        effective = float(own.sum())
        # Summed as the default sums it, so that unit weights reproduce the default exactly.
        base = float(np.sum(own * y)) / effective if effective > 0 else None
        prior = design.prior(prior_count, rho)
    if design is None:
        return _Counted(total, hits, base, prior, Counting(effective_intervals=effective))
    between, within = hole_lift_components(values, y, design.hole_index)
    present = values > 0
    worth = design.effective_sample(values)
    counting = Counting(
        design.method,
        design.unit,
        design.holes,
        effective,
        rho,
        None,
        between,
        within,
        supporting_holes=len(np.unique(design.hole_index[present])),
        mineralised_supporting_holes=len(np.unique(design.hole_index[present & (y > 0)])),
        effective_sample=None if worth is None else worth[0],
        effective_support=None if worth is None else worth[1],
        dependence=None if design.dependence is None else design.dependence.as_record(),
    )
    return _Counted(total, hits, base, prior, counting)


def _posterior_interval(successes: float, failures: float) -> tuple[float, float] | None:
    """The central :data:`INTERVAL_CONFIDENCE` interval of a Beta posterior with these
    (fractional) counts, prior included; ``None`` where it is improper."""

    from scipy.stats import beta

    if successes <= 0 or failures <= 0:
        return None
    tail = (1.0 - INTERVAL_CONFIDENCE) / 2.0
    low, high = beta.ppf([tail, 1.0 - tail], successes, failures)
    return float(low), float(high)


def unit_support(
    source: SourceModel,
    cells: np.ndarray,
    *,
    reliability: float,
    active: ActiveCells | None = None,
) -> np.ndarray:
    """(intervals,) the source's option-weighted support at each interval, per unit reliability
    (:func:`unit_masses`' first part)."""

    return unit_masses(source, cells, reliability=reliability, active=active)[0]


def unit_masses(
    source: SourceModel,
    cells: np.ndarray,
    *,
    reliability: float,
    active: ActiveCells | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """(intervals,) twice: the source's option-weighted support for the target at each interval,
    per unit reliability, and its mass against the target the same way. The support is
    discounted as the source discounts its target mass (``scale``); the mass against is read
    as the layers hold it, before the discounting of an absence, whose reliability it fits.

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
    against = np.zeros(cells.shape[0])
    for index, weight in enumerate(source.option_weights):
        if weight <= 0:
            continue
        layer = source.full_layer(index, keep_for=active)
        values = np.where(inside, np.asarray(layer.target, dtype=float).reshape(-1)[safe], 0.0)
        support += weight * values.mean(axis=1)
        values = np.where(inside, np.asarray(layer.against, dtype=float).reshape(-1)[safe], 0.0)
        against += weight * values.mean(axis=1)
    return support * source.scale / reliability, against / reliability


def fit_reliability(
    name: str,
    support: np.ndarray,
    mineralised: np.ndarray,
    *,
    declared: float,
    prior_count: float,
    design: CalibrationDesign | None = None,
) -> ReliabilityFit:
    """The lift of the source's Beta-shrunk precision over the base rate, floored at zero.

    ``support`` and ``mineralised`` hold every interval the fit may use, whether the source
    supports it or not. ``design`` counts them (``calibration_weights.calibration_design``
    over the same intervals); without one, or under the default method, every interval counts
    once. The base rate ``b`` is the mineralised share of them all, and the precision the
    support-weighted mineralised share, each sum taken in the design's unit, as the prior
    count is::

        precision = (sum of support on mineralised + a) / (sum of support + prior_count)
        lift      = (precision - b) / (1 - b)

    ``a = prior_count * (b + declared * (1 - b))`` places a Beta prior of ``prior_count``
    intervals of full support at the precision whose lift is ``declared``. The lift is then the
    mean of the measured lift and the declared reliability, weighted by the support and the
    prior count, so with little support the declared value stands. The reliability is the
    lift, and zero where the source does no better than the base rate. Under a method other
    than the default the prior count is what one hole of ``prior_count`` adjacent fully
    supported intervals is worth in its unit (``CalibrationDesign.prior``), so a method that
    counts the drilling as fewer independent observations shrinks the fit further towards the
    declared value and widens its interval, without moving it either way by itself.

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
    counted = _counted(name, s, y, prior_count, design)
    total, hits, base, prior = counted.total, counted.hits, counted.base, counted.prior
    precision = lift = None
    fitted = declared
    counting = counted.counting
    if base is not None and total > 0:
        prior_precision = base + declared * (1.0 - base)
        precision = (hits + prior * prior_precision) / (total + prior)
        if base < 1.0:
            lift = (precision - base) / (1.0 - base)
            fitted = min(max(lift, 0.0), 1.0)
            found = _posterior_interval(
                hits + prior * prior_precision, total - hits + prior * (1.0 - prior_precision)
            )
            if found is not None:
                low, high = (min(max((q - base) / (1.0 - base), 0.0), 1.0) for q in found)
                counting = dataclasses.replace(counting, interval=(low, high))
    return ReliabilityFit(
        name,
        declared,
        float(fitted),
        total,
        hits,
        float(prior),
        len(s),
        base,
        precision,
        lift,
        counting,
    )


def fit_absence_reliability(
    name: str,
    against: np.ndarray,
    mineralised: np.ndarray,
    *,
    declared: float,
    prior_count: float,
    design: CalibrationDesign | None = None,
) -> AbsenceFit:
    """The decrease of the Beta-shrunk miss rate below the base rate, floored at zero.

    ``against`` is each interval's mass against the target per unit reliability and
    ``mineralised`` its outcome, over every interval the fit may use, counted by ``design`` as
    :func:`fit_reliability` counts them. The base rate ``b`` is the
    mineralised share of them all and the miss rate the share of the mass against that lies on
    mineralised intervals::

        miss_rate = (sum of against on mineralised + a) / (sum of against + prior_count)
        decrease  = (b - miss_rate) / b

    ``a = prior_count * b * (1 - declared)`` places a Beta prior of ``prior_count`` intervals at
    the miss rate whose decrease is ``declared``, so with little mass against the declared
    absence reliability stands, as :func:`fit_reliability` shrinks the presence side. The
    absence reliability is the decrease, zero where the source's quiet ground is mineralised as
    often as anywhere.

    Where the drilling cannot measure it the declared value stands: with no interval, with none
    the source counts against, and with no mineralised interval (judgement, the mirror of
    :func:`fit_reliability`'s every interval mineralised: with no mineralisation found nothing
    tells the source's quiet ground from the rest).
    """

    a_i = np.clip(np.asarray(against, dtype=float), 0.0, 1.0)
    y = np.asarray(mineralised, dtype=float)
    if a_i.shape != y.shape:
        raise ValueError(f"{name}: one mass against the target per drilled interval")
    if not 0.0 <= declared <= 1.0 or prior_count < 0:
        raise ValueError(f"{name}: the prior needs a reliability in [0, 1] and a nonnegative count")
    counted = _counted(name, a_i, y, prior_count, design)
    total, misses, base, prior = counted.total, counted.hits, counted.base, counted.prior
    miss = decrease = None
    fitted = declared
    counting = counted.counting
    if base is not None and total > 0:
        prior_miss = base * (1.0 - declared)
        miss = (misses + prior * base * (1.0 - declared)) / (total + prior)
        if base > 0.0:
            decrease = (base - miss) / base
            fitted = min(max(decrease, 0.0), 1.0)
            found = _posterior_interval(
                misses + prior * prior_miss, total - misses + prior * (1.0 - prior_miss)
            )
            if found is not None:
                # A higher miss rate is a smaller decrease, so the bounds change places.
                high, low = (min(max((base - q) / base, 0.0), 1.0) for q in found)
                counting = dataclasses.replace(counting, interval=(low, high))
    return AbsenceFit(
        name, declared, float(fitted), total, misses, float(prior), len(a_i), base, miss,
        decrease, counting,
    )  # fmt: skip


def rescaled_source(
    source: SourceModel, reliability: float, *, declared: float, absence: float | None = None
) -> SourceModel:
    """The source discounted to ``reliability`` instead of the ``declared`` one it was built at.

    Without ``absence`` the target and against masses scale together (Shafer discounting), so
    the source keeps its shape and only how much it commits changes. With it, the mass against
    the target is discounted to ``absence``, the reliability of the source's absence, from the
    ``declared`` reliability its layers commit against the target. The copy shares the
    original's stored layers. Each builder commits at most its declared reliability on each
    side of any cell, so fitted reliabilities up to one keep every cell's committed mass within
    one.
    """

    if declared <= 0 or not 0.0 <= reliability <= 1.0:
        raise ValueError(f"{source.name}: reliabilities must lie in (0, 1]")
    if absence is not None and not 0.0 <= absence <= 1.0:
        raise ValueError(f"{source.name}: an absence reliability must lie in [0, 1]")
    factor = reliability / declared
    against = source.against_scale * factor if absence is None else absence / declared
    return dataclasses.replace(source, scale=source.scale * factor, against_scale=against)
