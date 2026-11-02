"""How far a population's pXRF readings sit from the laboratory's results of the same samples.

A handheld analyser reads an unprepared sample through its surface, where a laboratory digests a
prepared split, so the two differ by a calibration offset and by a scatter that no factor
removes. Both are measured here on the samples both measured, per element and laboratory method
(each method has its own scale, so two are never pooled): a result below detection or beyond the
method's range on either side carries no value to compare. The share of pairs within +/-20 % is
the acceptance window US EPA Method 6200 sets for pXRF calibration checks. It is shown as read
and again after one correction factor, each pair divided by the median ratio of the other pairs,
so the share is what that factor achieves on a sample it was not fitted to.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from mining_pipeline.core.geochemistry import geochem, sample_ids

__all__ = ["WINDOW", "accuracy"]

#: The relative window a pXRF reading must fall within of its laboratory result.
WINDOW = 0.2
#: Fewer measured pairs than this describe no relation.
MINIMUM_PAIRS = 10


def _keys(frame: pd.DataFrame) -> pd.Series:
    return frame.sample_id.astype(str).map(sample_ids.normalise)


def _measured(frame: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    """The results with a value to compare, keyed by normalised sample id; one per ``by``."""

    kept = ~frame.censored.astype(bool) & (pd.to_numeric(frame.value_ppm, errors="coerce") > 0)
    for bound in ("over_limit", "not_analysed"):
        if bound in frame:
            kept &= ~frame[bound].eq(True)
    rows = frame[kept]
    out = rows.assign(key=_keys(rows))[["key", *by, "value_ppm"]]
    repeated = out[out.duplicated(["key", *by], keep=False)]
    if len(repeated):
        raise ValueError(
            f"sample(s) {sorted(set(repeated.key))[:5]} hold more than one result of an element"
        )
    return out


def accuracy(pxrf: pd.DataFrame, laboratory: pd.DataFrame) -> pd.DataFrame:
    """One row per element the pXRF reads and laboratory method that reports it: the pairs, the
    pXRF reading over the laboratory result (median), its scatter, the shares within the window
    as read and after a factor fitted on the other pairs, and the rank correlation.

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
        if len(both) >= MINIMUM_PAIRS:
            reading = both.value_ppm_pxrf.to_numpy(float)
            reference = both.value_ppm_lab.to_numpy(float)
            conversion = geochem.median_ratio_conversion(reference, reading)
            log_ratio = np.log10(reading / reference)
            others = np.array(
                [np.median(np.delete(log_ratio, index)) for index in range(len(log_ratio))]
            )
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
            }
        rows.append(row)
    columns = [
        "element", "method", "pairs", "pxrf_over_laboratory", "log_sd", "within_window",
        "within_window_after_factor", "rank_correlation",
    ]  # fmt: skip
    return pd.DataFrame(rows).reindex(columns=columns)
