"""How far a population's pXRF readings sit from the laboratory's results of the same samples,
and which of its elements those results support.

A handheld analyser reads an unprepared sample through its surface, where a laboratory digests a
prepared split, so the two differ by a calibration offset and by a scatter that no factor
removes. Both are measured here on the samples both measured, per element and laboratory method
(each method has its own scale, so two are never pooled): a result below detection or beyond the
method's range on either side carries no value to compare. The share of pairs within +/-20 % is
the acceptance window US EPA Method 6200 sets for pXRF calibration checks. It is shown as read
and again after one correction factor, each pair divided by the median ratio of the other pairs,
so the share is what that factor achieves on a sample it was not fitted to.

The same method judges whether the readings are screening-level data at all (section 9.7): a
least-squares line through the pairs, on logarithms where the laboratory results span more than
an order of magnitude, whose correlation coefficient r must reach 0.7. :func:`element_gate`
applies the company processing standard's rule (``pxrf_laboratory_gate`` in
``processing_standard.json``, :class:`GateRule`), and an element that fails is kept in the run's
tables but drawn into no fence, map, index or evidence. Method 6200 calls data with r of 0.9 or
more definitive-level only where an equivalence test also holds; no such test is run here, so no
element is called more than screening level.

The method decides on r as measured, and so does the gate. How well a few pairs fix r is
recorded beside it: its confidence interval by Fisher's z transform, and ``marginal`` where that
interval spans the level, so a reader sees which verdicts more pairs could change. The pairs
also say nothing of readings beyond the values they cover, so a population that takes another's
verdicts (:func:`borrowed_gate`) takes them only where its own values lie within that cover.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.geochemistry import geochem, sample_ids

__all__ = [
    "BORROW_COVERAGE",
    "CONFIDENCE",
    "WINDOW",
    "GateRule",
    "Laboratory",
    "accuracy",
    "borrowed_gate",
    "element_gate",
    "element_reliability",
    "element_weight",
    "judge_population",
    "standard_rule",
]

#: The relative window a pXRF reading must fall within of its laboratory result.
WINDOW = 0.2
#: The confidence of the interval recorded beside each correlation coefficient.
CONFIDENCE = 0.95
#: The share of a population's detected values that must lie within the range of the pXRF
#: values of another population's laboratory pairs for it to take that population's verdict.
#: Judgement: no published figure is held. The pairs show how the instrument follows the
#: laboratory only between their lowest and highest reading; nine in ten leaves room for the
#: few highest samples of an anomaly, which no set of pairs can be asked to cover, while
#: refusing a population that mostly reads where no pair was measured.
BORROW_COVERAGE = 0.9
#: The key of the rule in the processing standard.
STANDARD_KEY = "pxrf_laboratory_gate"
#: The data-quality level Method 6200 gives readings whose correlation reaches the rule's r.
SCREENING = "screening"
#: The level of readings that do not reach it, or that nothing judges.
BELOW_SCREENING = "below screening"
#: The columns of one comparison (:func:`accuracy`).
ACCURACY_COLUMNS = (
    "element", "method", "pairs", "pxrf_over_laboratory", "log_sd", "within_window",
    "within_window_after_factor", "rank_correlation", "regression_scale", "r", "r2", "r_low",
    "r_high", "marginal", "paired_low_ppm", "paired_high_ppm",
)  # fmt: skip
#: The columns of a gate (:func:`element_gate`, :func:`borrowed_gate`).
GATE_COLUMNS = (
    "element", "passes", "level", "judging_comparisons", "pairs", "r", "r2", "r_low", "r_high",
    "marginal", "reason", "borrowed_from", "paired_low_ppm", "paired_high_ppm", "own_low_ppm",
    "own_high_ppm", "share_in_range",
)  # fmt: skip


class GateRule(BaseModel):
    """When the laboratory results of the same samples support a pXRF element."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Fewer measured pairs than this describe no relation and judge nothing.
    minimum_pairs: int = Field(ge=3)
    #: The correlation coefficient of the least-squares line a judging comparison must reach.
    minimum_r: float = Field(gt=0, le=1)
    #: Above this ratio of the highest to the lowest laboratory result the line is fitted to
    #: the logarithms of both, whose scatter grows with concentration.
    log_transform_span: float = Field(gt=1)
    basis: str = Field(min_length=1)
    references: tuple[str, ...] = ()


def standard_rule() -> GateRule:
    """The rule of the company processing standard as shipped with the code."""

    from mining_pipeline.core.processing_standard import processing_standard

    return GateRule.model_validate(processing_standard()[STANDARD_KEY])


@dataclass(frozen=True)
class Laboratory:
    """The laboratory results a pXRF campaign is judged against: ``observations`` holds one row
    per kept routine result (``population``, ``sample_id``, ``element``, ``method``,
    ``value_ppm``, ``censored`` and, where recorded, ``over_limit`` and ``not_analysed``), as an
    ``assays.process`` run writes them; ``run_id`` names that run."""

    run_id: str
    observations: pd.DataFrame

    @property
    def populations(self) -> set[str]:
        return set(self.observations.population.astype(str))


def _keys(frame: pd.DataFrame) -> pd.Series:
    return frame.sample_id.astype(str).map(sample_ids.normalise)


def _true(series: pd.Series) -> pd.Series:
    """A flag column read from a table, where it may be text."""

    if series.dtype == bool:
        return series
    return series.astype("string").str.strip().str.casefold().eq("true").fillna(False)


def _measured(frame: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    """The results with a value to compare, keyed by normalised sample id; one per ``by``."""

    kept = ~_true(frame.censored) & (pd.to_numeric(frame.value_ppm, errors="coerce") > 0)
    for bound in ("over_limit", "not_analysed"):
        if bound in frame:
            kept &= ~_true(frame[bound])
    rows = frame[kept]
    out = rows.assign(key=_keys(rows), value_ppm=pd.to_numeric(rows.value_ppm))[
        ["key", *by, "value_ppm"]
    ]
    repeated = out[out.duplicated(["key", *by], keep=False)]
    if len(repeated):
        raise ValueError(
            f"sample(s) {sorted(set(repeated.key))[:5]} hold more than one result of an element"
        )
    return out


def _fit(reading: np.ndarray, reference: np.ndarray, rule: GateRule) -> tuple[str, float]:
    """The scale the line is fitted on and its correlation coefficient; NaN where either side
    does not vary."""

    scale = "log10" if reference.max() / reference.min() > rule.log_transform_span else "linear"
    x, y = (np.log10(reference), np.log10(reading)) if scale == "log10" else (reference, reading)
    if np.ptp(x) == 0 or np.ptp(y) == 0:
        return scale, float("nan")
    return scale, float(np.corrcoef(x, y)[0, 1])


def _interval(r: float, pairs: int) -> tuple[float, float]:
    """The confidence interval of a correlation coefficient ``r`` of ``pairs`` pairs, by
    Fisher's z transform: artanh(r) is close to normal with standard error 1 / sqrt(pairs - 3),
    so the interval is taken about it and transformed back. Three pairs leave no degree of
    freedom, and the interval is the whole range."""

    from scipy.stats import norm

    if not math.isfinite(r):
        return float("nan"), float("nan")
    if pairs <= 3:
        return -1.0, 1.0
    with np.errstate(divide="ignore"):
        z = float(np.arctanh(np.clip(r, -1.0, 1.0)))
    half = float(norm.ppf(0.5 + CONFIDENCE / 2.0)) / math.sqrt(pairs - 3)
    return math.tanh(z - half), math.tanh(z + half)


def element_reliability(r: float, r_low: float, rule: GateRule) -> float | None:
    """How far a pXRF element that passes the gate is trusted as evidence: the probability that
    the correlation of the population it was measured in reaches the rule's r, given the ``r``
    of its weakest judging comparison and the lower end of that r's interval (``r_low``).

    By Fisher's z transform artanh(r) is near normal with standard error 1 / sqrt(pairs - 3)
    (Fisher 1921), which the recorded interval gives back: the standard error is the distance
    from z(r) to z(r_low) over the interval's normal quantile. The probability is then
    Phi((z(r) - z(minimum_r)) / se). A pass the pairs settle has at least the interval's
    one-sided confidence (0.975); a marginal pass, whose interval reaches below the rule's r,
    has less, so a deposit-evidence reader counts each of its results as that fraction of a
    laboratory result. ``None`` where r or its interval is not recorded (an interval of the
    whole range: three pairs or fewer). A pass has r at or above the rule's, so at least one
    half."""

    from scipy.stats import norm

    if not (math.isfinite(r) and math.isfinite(r_low)) or r_low <= -1.0:
        return None
    if r >= 1.0:
        return 1.0
    z, low = float(np.arctanh(r)), float(np.arctanh(r_low))
    if z <= low:
        return None
    se = (z - low) / float(norm.ppf(0.5 + CONFIDENCE / 2.0))
    return float(norm.cdf((z - float(np.arctanh(rule.minimum_r))) / se))


def element_weight(r: float, r_low: float, rule: GateRule, *, explained: bool) -> float | None:
    """The fraction of a laboratory result a result of a pXRF element that passes the gate
    counts as in deposit evidence.

    Without ``explained``, the method before 15 December 2026, it is
    :func:`element_reliability`, the chance the element's correlation reaches the gate's r,
    which grows with the number of pairs at a fixed r: the precision of r, which the gate has
    already used to admit the element, is used again as a weight. ``explained`` (the audit's
    CHEM-04, ``EvidenceSettings.pxrf_explained_weight``, whose default is the processing
    standard's, on since 15 December 2026; the caller always says which) takes r2 instead, the share of the variance of the laboratory results the readings follow on
    the scale the gate fitted, the reliability of a measure against a reference in classical
    test theory (Lord and Novick 1968, ch. 3), whatever the number of pairs. That one result
    counts as that share of a laboratory result is a judgement. A bias between the instrument
    and the laboratory does not lower it, and need not: each pXRF population is judged against
    its own fence, drawn from its own readings. ``None`` where r is not recorded."""

    if not explained:
        return element_reliability(r, r_low, rule)
    if not math.isfinite(r):
        return None
    return float(min(max(r, 0.0), 1.0) ** 2)


def accuracy(pxrf: pd.DataFrame, laboratory: pd.DataFrame, *, rule: GateRule) -> pd.DataFrame:
    """One row per element the pXRF reads and laboratory method that reports it: the pairs, the
    pXRF reading over the laboratory result (median), its scatter, the shares within the window
    as read and after a factor fitted on the other pairs, the rank correlation, and the
    regression's scale, correlation coefficient r and r2 that :func:`element_gate` judges, with
    r's confidence interval (``r_low``, ``r_high``), whether it spans the rule's level
    (``marginal``) and the lowest and highest pXRF value among the pairs; fewer pairs than the
    rule's minimum give the count alone.

    ``pxrf`` holds ``sample_id``, ``element``, ``value_ppm`` and ``censored``, one row per sample
    and element. ``laboratory`` holds the same with ``method`` and, where the run records them,
    ``over_limit`` and ``not_analysed``, one row per sample, element and method. Samples pair by
    their normalised id (:func:`~mining_pipeline.core.geochemistry.sample_ids.normalise`); a
    sample with two results for one element on either side is refused, and so is a pair of
    frames that share no sample at all.
    """

    if not set(_keys(pxrf)) & set(_keys(laboratory)):
        raise ValueError("no sample of the pXRF readings is among the laboratory's results")
    pairs = _measured(pxrf, ["element"]).merge(
        _measured(laboratory, ["element", "method"]),
        on=["key", "element"],
        suffixes=("_pxrf", "_lab"),
    )
    reported = laboratory[laboratory.element.isin(set(pxrf.element))]
    rows = []
    for element, method in sorted(
        set(zip(reported.element.astype(str), reported.method.astype(str), strict=True))
    ):
        both = pairs[(pairs.element == element) & (pairs.method.astype(str) == method)]
        row: dict = {"element": element, "method": method, "pairs": len(both)}
        if len(both) >= rule.minimum_pairs:
            reading = both.value_ppm_pxrf.to_numpy(float)
            reference = both.value_ppm_lab.to_numpy(float)
            conversion = geochem.median_ratio_conversion(reference, reading)
            log_ratio = np.log10(reading / reference)
            others = np.array(
                [np.median(np.delete(log_ratio, index)) for index in range(len(log_ratio))]
            )
            scale, r = _fit(reading, reference, rule)
            r_low, r_high = _interval(r, len(both))
            row |= {
                "pxrf_over_laboratory": float(10**-conversion.log10_factor),
                "log_sd": conversion.log_sd,
                "within_window": float(np.mean(np.abs(10**log_ratio - 1) <= WINDOW)),
                "within_window_after_factor": float(
                    np.mean(np.abs(10 ** (log_ratio - others) - 1) <= WINDOW)
                ),
                "rank_correlation": float(
                    pd.Series(reading).rank().corr(pd.Series(reference).rank())
                ),
                "regression_scale": scale,
                "r": r,
                "r2": r * r,
                "r_low": r_low,
                "r_high": r_high,
                "marginal": bool(r_low < rule.minimum_r <= r_high),
                "paired_low_ppm": float(reading.min()),
                "paired_high_ppm": float(reading.max()),
            }
        rows.append(row)
    return pd.DataFrame(rows).reindex(columns=list(ACCURACY_COLUMNS))


def _number(value) -> str:
    number = pd.to_numeric(value, errors="coerce")
    return "undefined" if pd.isna(number) else f"{float(number):.2f}"


def _fit_text(row) -> str:
    """One comparison's r with its interval, as a gate's reason states it."""

    interval = ""
    if _finite(row.get("r_low")) is not None and _finite(row.get("r_high")) is not None:
        interval = (
            f", {100 * CONFIDENCE:g} % interval {_number(row['r_low'])} to {_number(row['r_high'])}"
        )
    return (
        f"r {_number(row['r'])} (r2 {_number(row['r2'])}{interval}) on {int(row['pairs'])} pairs "
        f"({row['laboratory_population']} {row['method']}, {row['regression_scale']})"
    )


def element_gate(
    compared: pd.DataFrame, elements: Sequence[str], *, rule: GateRule
) -> pd.DataFrame:
    """Per element, whether the laboratory comparisons ``compared`` (rows of :func:`accuracy`
    with a ``laboratory_population`` column) support it, at what level and why.

    A comparison with at least the rule's minimum pairs judges the element; the element passes,
    as screening-level data, only where at least one judges it and every one that judges it
    reaches the rule's r. One with fewer pairs judges nothing; an element no comparison reports,
    or that only such comparisons report, does not pass, for nothing then shows that the
    readings follow the element. ``r``, ``r2`` and the interval ``r_low`` to ``r_high`` are the
    weakest judging comparison's.

    ``marginal`` says the pairs do not settle the verdict: it could change within the
    comparisons' confidence intervals. A passing element is marginal where a judging
    comparison's interval reaches below the rule's r; a failing one where every comparison
    that fails it has an interval reaching that r. The verdict itself is not changed by it.
    ``paired_low_ppm`` and ``paired_high_ppm`` are the lowest and highest pXRF value among the
    judging comparisons' pairs, the range over which the verdict was measured.
    """

    rows = []
    for element in elements:
        mine = (
            compared[compared.element == element]
            if len(compared)
            else pd.DataFrame(columns=[*ACCURACY_COLUMNS, "laboratory_population"])
        )
        judging = mine[pd.to_numeric(mine.pairs, errors="coerce") >= rule.minimum_pairs]
        weakest = None
        marginal = False
        if mine.empty:
            passes, reason = False, "no laboratory result of the same samples"
        elif judging.empty:
            most = int(pd.to_numeric(mine.pairs, errors="coerce").fillna(0).max())
            passes = False
            reason = (
                f"{most} laboratory pair{'s' if most != 1 else ''}, fewer than the "
                f"{rule.minimum_pairs} that judge an element"
            )
        else:
            r = pd.to_numeric(judging.r, errors="coerce")
            weakest = judging.iloc[int(np.argmin(r.fillna(-np.inf).to_numpy()))]
            failing = judging[~(r >= rule.minimum_r)]
            passes = failing.empty
            shown = judging if passes else failing
            marginal = bool(
                (_column(judging, "r_low") < rule.minimum_r).any()
                if passes
                else (_column(failing, "r_high") >= rule.minimum_r).all()
            )
            reason = (
                "; ".join(_fit_text(row) for row in shown.to_dict("records"))
                + (
                    f", reaching {rule.minimum_r:g}: screening-level data"
                    if passes
                    else f", below {rule.minimum_r:g}: not screening-level data"
                )
                + (
                    f"; marginal: the interval spans {rule.minimum_r:g}, so these pairs do not "
                    "settle it"
                    if marginal
                    else ""
                )
            )
        rows.append(
            {
                "element": element,
                "passes": passes,
                "level": SCREENING if passes else BELOW_SCREENING,
                "judging_comparisons": len(judging),
                "pairs": int(pd.to_numeric(mine.pairs, errors="coerce").fillna(0).max())
                if len(mine)
                else 0,
                "r": None if weakest is None else _finite(weakest["r"]),
                "r2": None if weakest is None else _finite(weakest["r2"]),
                "r_low": None if weakest is None else _finite(weakest.get("r_low")),
                "r_high": None if weakest is None else _finite(weakest.get("r_high")),
                "marginal": marginal,
                "reason": reason,
                "borrowed_from": None,
                "paired_low_ppm": _finite(_column(judging, "paired_low_ppm").min()),
                "paired_high_ppm": _finite(_column(judging, "paired_high_ppm").max()),
                "own_low_ppm": None,
                "own_high_ppm": None,
                "share_in_range": None,
            }
        )
    return pd.DataFrame(rows, columns=list(GATE_COLUMNS))


def _finite(value) -> float | None:
    number = pd.to_numeric(value, errors="coerce")
    return None if pd.isna(number) else float(number)


def _column(frame: pd.DataFrame, name: str) -> pd.Series:
    """A numeric column of a comparison table, empty of values where the table has none."""

    return pd.to_numeric(frame.get(name, pd.Series(np.nan, frame.index)), errors="coerce")


def borrowed_gate(
    source: pd.DataFrame, values: pd.DataFrame, *, source_population: str, basis: str
) -> pd.DataFrame:
    """The verdicts of ``source``, another population's gate, taken by a population without
    laboratory pairs of its own whose specification declares the borrowing (same instrument,
    same medium; ``pxrf_campaign.contracts.LaboratoryGateFrom``). Each keeps its level, r and
    pairs, and says where it came from.

    ``values`` are the borrowing population's own sample values (one row per sample and
    element). The source's pairs show how the instrument follows the laboratory only between
    the lowest and highest pXRF value among them, so a passing verdict is taken only where at
    least :data:`BORROW_COVERAGE` of the borrower's detected values of the element lie in that
    range; otherwise the element does not pass, with the reason. Both ranges and the share are
    recorded (``paired_low_ppm``, ``paired_high_ppm``, ``own_low_ppm``, ``own_high_ppm``,
    ``share_in_range``). A verdict that already holds the element out is taken as it is.
    """

    detected = _measured(values, ["element"])
    rows = []
    for row in source.to_dict("records"):
        own = detected.value_ppm[detected.element == row["element"]].to_numpy(float)
        low, high = _finite(row.get("paired_low_ppm")), _finite(row.get("paired_high_ppm"))
        share = None
        if len(own) and low is not None and high is not None:
            share = float(np.mean((own >= low) & (own <= high)))
        taken = row | {
            "reason": f"taken from {source_population} ({basis}): {row['reason']}",
            "borrowed_from": source_population,
            "own_low_ppm": float(own.min()) if len(own) else None,
            "own_high_ppm": float(own.max()) if len(own) else None,
            "share_in_range": share,
        }
        if bool(row["passes"]) and share is not None and share < BORROW_COVERAGE:
            taken |= {
                "passes": False,
                "level": BELOW_SCREENING,
                "reason": (
                    f"not taken from {source_population}: {100 * share:.0f} % of its {len(own)} "
                    f"detected values lie within the {low:g} to {high:g} ppm that the pXRF "
                    f"values of {source_population}'s laboratory pairs span, fewer than the "
                    f"{100 * BORROW_COVERAGE:g} % a borrowed verdict needs; no pair shows how "
                    "the instrument reads beyond them"
                ),
            }
        rows.append(taken)
    return pd.DataFrame(rows, columns=list(GATE_COLUMNS))


def judge_population(
    values: pd.DataFrame,
    laboratory: Laboratory | None,
    populations: Sequence[str],
    elements: Sequence[str],
    *,
    rule: GateRule,
    pxrf_population: str,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The comparison of one pXRF population's ``values`` (one row per sample and element) with
    each of the laboratory ``populations`` that analysed its samples, and the gate of each of
    its ``elements``.

    A population naming laboratory populations needs the laboratory run that holds them; one
    naming none, or given no laboratory, is compared with nothing, so none of its elements
    passes.
    """

    if populations and laboratory is None:
        raise ValueError(
            f"pXRF population {pxrf_population} names laboratory populations "
            f"{list(populations)}; bind the assays.process run that holds them (assay_run)"
        )
    parts = []
    for population in populations:
        if laboratory is None or population not in laboratory.populations:
            run = laboratory.run_id if laboratory is not None else "none"
            raise ValueError(
                f"pXRF population {pxrf_population}: the laboratory run {run} holds no "
                f"population {population!r}"
            )
        observed = laboratory.observations[
            laboratory.observations.population.astype(str) == population
        ]
        try:
            compared = accuracy(values, observed, rule=rule)
        except ValueError as exc:
            raise ValueError(f"pXRF {pxrf_population!r} against {population}: {exc}") from exc
        parts.append(compared.assign(laboratory_population=population))
    compared = (
        pd.concat(parts, ignore_index=True)
        if parts
        else pd.DataFrame(columns=[*ACCURACY_COLUMNS, "laboratory_population"])
    )
    gate = element_gate(compared, elements, rule=rule)
    return compared.assign(pxrf_population=pxrf_population), gate.assign(
        pxrf_population=pxrf_population
    )
