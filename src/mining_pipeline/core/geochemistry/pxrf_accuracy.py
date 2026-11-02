"""How far a population's pXRF readings sit from the laboratory's results of the same samples.

A handheld analyser reads an unprepared sample through its surface, where a laboratory digests a
prepared split, so the two differ by a calibration offset and by a scatter that no factor
removes. Both are measured here on the samples both read, element by element, from detected
results only: a reading below detection on either side carries no value to compare. The share of
pairs within +/-20 % is the acceptance window US EPA Method 6200 sets for pXRF calibration
checks; it is shown as read and again after the population's median ratio is divided out, which
is what a single correction factor could achieve.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from mining_pipeline.core.geochemistry import geochem, sample_ids

__all__ = ["WINDOW", "accuracy"]

#: The relative window a pXRF reading must fall within of its laboratory result.
WINDOW = 0.2
#: Fewer detected pairs than this describe no relation.
MINIMUM_PAIRS = 10


def accuracy(pxrf: pd.DataFrame, laboratory: pd.DataFrame) -> pd.DataFrame:
    """One row per element both read: the pairs, the pXRF reading over the laboratory result
    (median), its scatter, the shares within the window as read and after that factor, and the
    rank correlation.

    Both frames hold ``sample_id``, ``element``, ``value_ppm`` and ``censored``, one row per
    sample and element; samples pair by their normalised id
    (:func:`~mining_pipeline.core.geochemistry.sample_ids.normalise`).
    """

    def detected(frame: pd.DataFrame) -> pd.DataFrame:
        kept = frame[~frame.censored.astype(bool) & (frame.value_ppm.astype(float) > 0)]
        return kept.assign(key=kept.sample_id.astype(str).map(sample_ids.normalise))[
            ["key", "element", "value_ppm"]
        ]

    pairs = detected(pxrf).merge(
        detected(laboratory), on=["key", "element"], suffixes=("_pxrf", "_lab")
    )
    rows = []
    for element in sorted(set(pxrf.element) & set(laboratory.element)):
        both = pairs[pairs.element == element]
        row: dict = {"element": element, "pairs": len(both)}
        if len(both) >= MINIMUM_PAIRS:
            reading = both.value_ppm_pxrf.to_numpy(float)
            reference = both.value_ppm_lab.to_numpy(float)
            conversion = geochem.median_ratio_conversion(reference, reading)
            ratio = reading / reference
            corrected = ratio * 10**conversion.log10_factor
            row |= {
                "pxrf_over_laboratory": float(10**-conversion.log10_factor),
                "log_sd": conversion.log_sd,
                "within_window": float(np.mean(np.abs(ratio - 1) <= WINDOW)),
                "within_window_after_factor": float(np.mean(np.abs(corrected - 1) <= WINDOW)),
                "rank_correlation": float(
                    pd.Series(reading).rank().corr(pd.Series(reference).rank())
                ),
            }
        rows.append(row)
    columns = [
        "element", "pairs", "pxrf_over_laboratory", "log_sd", "within_window",
        "within_window_after_factor", "rank_correlation",
    ]  # fmt: skip
    return pd.DataFrame(rows).reindex(columns=columns)
