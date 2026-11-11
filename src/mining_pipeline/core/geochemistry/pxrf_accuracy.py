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
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.geochemistry import geochem, sample_ids

__all__ = [
    "WINDOW",
    "GateRule",
    "Laboratory",
    "accuracy",
    "borrowed_gate",
    "element_gate",
    "judge_population",
    "standard_rule",
]

#: The relative window a pXRF reading must fall within of its laboratory result.
WINDOW = 0.2
#: The key of the rule in the processing standard.
STANDARD_KEY = "pxrf_laboratory_gate"
#: The data-quality level Method 6200 gives readings whose correlation reaches the rule's r.
SCREENING = "screening"
#: The level of readings that do not reach it, or that nothing judges.
BELOW_SCREENING = "below screening"
#: The columns of one comparison (:func:`accuracy`).
ACCURACY_COLUMNS = (
    "element", "method", "pairs", "pxrf_over_laboratory", "log_sd", "within_window",
    "within_window_after_factor", "rank_correlation", "regression_scale", "r", "r2",
)  # fmt: skip
#: The columns of a gate (:func:`element_gate`).
GATE_COLUMNS = (
    "element", "passes", "level", "judging_comparisons", "pairs", "r", "r2", "reason",
    "borrowed_from",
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


def accuracy(pxrf: pd.DataFrame, laboratory: pd.DataFrame, *, rule: GateRule) -> pd.DataFrame:
    """One row per element the pXRF reads and laboratory method that reports it: the pairs, the
    pXRF reading over the laboratory result (median), its scatter, the shares within the window
    as read and after a factor fitted on the other pairs, the rank correlation, and the
    regression's scale, correlation coefficient r and r2 that :func:`element_gate` judges;
    fewer pairs than the rule's minimum give the count alone.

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
            }
        rows.append(row)
    return pd.DataFrame(rows).reindex(columns=list(ACCURACY_COLUMNS))


def _number(value) -> str:
    number = pd.to_numeric(value, errors="coerce")
    return "undefined" if pd.isna(number) else f"{float(number):.2f}"


def element_gate(
    compared: pd.DataFrame, elements: Sequence[str], *, rule: GateRule
) -> pd.DataFrame:
    """Per element, whether the laboratory comparisons ``compared`` (rows of :func:`accuracy`
    with a ``laboratory_population`` column) support it, at what level and why.

    A comparison with at least the rule's minimum pairs judges the element; the element passes,
    as screening-level data, only where at least one judges it and every one that judges it
    reaches the rule's r. One with fewer pairs judges nothing; an element no comparison reports,
    or that only such comparisons report, does not pass, for nothing then shows that the
    readings follow the element. ``r`` and ``r2`` are the weakest judging comparison's.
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
            reason = "; ".join(
                f"r {_number(row['r'])} (r2 {_number(row['r2'])}) on {int(row['pairs'])} pairs "
                f"({row['laboratory_population']} {row['method']}, {row['regression_scale']})"
                for row in shown.to_dict("records")
            ) + (
                f", reaching {rule.minimum_r:g}: screening-level data"
                if passes
                else f", below {rule.minimum_r:g}: not screening-level data"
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
                "reason": reason,
                "borrowed_from": None,
            }
        )
    return pd.DataFrame(rows, columns=list(GATE_COLUMNS))


def _finite(value) -> float | None:
    number = pd.to_numeric(value, errors="coerce")
    return None if pd.isna(number) else float(number)


def borrowed_gate(source: pd.DataFrame, *, source_population: str, basis: str) -> pd.DataFrame:
    """The verdicts of ``source``, another population's gate, taken by a population without
    laboratory pairs of its own whose specification declares the borrowing (same instrument,
    same medium; ``pxrf_campaign.contracts.LaboratoryGateFrom``). Each keeps its level, r and
    pairs, and says where it came from."""

    return source.assign(
        reason=f"taken from {source_population} ({basis}): " + source.reason.astype(str),
        borrowed_from=source_population,
    ).reindex(columns=list(GATE_COLUMNS))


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
