"""The onboard full-spectrum analysis described as a linear operator on the stabilised spectrum.

The instrument's calibration file is encrypted, so its standard spectra cannot be read. Its
analysis is nevertheless a fixed linear map from the stabilised spectrum to activity
concentrations, and that map can be recovered from the records themselves: regress each onboard
output on the stabilised count rates of half the recordings and test it on the other half. When
it reproduces the onboard values to a small fraction of their reported uncertainty, the
recovered weights give what the onboard records lack: the counting covariance between nuclides,
and the same analysis applied to spectra summed over a spot, a line segment or a grid cell.

Learning the map from the outputs inherits whatever calibration geometry the vendor used; it
says nothing about whether that calibration is right.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from mining_pipeline.core.radiometrics.normalization import (
    STABILISED_BIN_KEV,
    STABILISED_FIRST_BIN,
)

#: The onboard outputs and their reported one-sigma columns.
ONBOARD_OUTPUTS = {
    "k40_bq_kg": "k40_sigma_bq_kg",
    "u238_bq_kg": "u238_sigma_bq_kg",
    "th232_bq_kg": "th232_sigma_bq_kg",
    "cs137_bq_kg": "cs137_sigma_bq_kg",
}


@dataclass(frozen=True)
class OperatorFit:
    """Recovered weights and how well they reproduce held-out onboard records."""

    outputs: tuple[str, ...]
    #: One row per output; one column per stabilised bin from STABILISED_FIRST_BIN, then the
    #: intercept. Applied to count rates (counts per second of live time) per bin.
    weights: np.ndarray
    status: str
    train_recordings: tuple[str, ...] = ()
    test_recordings: tuple[str, ...] = ()
    records: dict[str, int] = field(default_factory=dict)
    metrics: dict[str, dict[str, float]] = field(default_factory=dict)

    @property
    def bin_lower_kev(self) -> np.ndarray:
        bins = self.weights.shape[1] - 1
        return (np.arange(bins) + STABILISED_FIRST_BIN) * STABILISED_BIN_KEV

    def apply(self, counts: np.ndarray, livetime: np.ndarray) -> np.ndarray:
        """Onboard-equivalent outputs for stabilised counts (one row per spectrum)."""

        rates = np.atleast_2d(counts) / np.atleast_1d(livetime)[:, None]
        return rates @ self.weights[:, :-1].T + self.weights[:, -1]

    def variance_floor(self, output: str) -> float:
        """The part of ``output``'s reported variance that does not shrink with counts.

        The reported variance is fitted as ``a`` times the Poisson variance carried through the
        operator plus a constant ``b`` (``reported_variance_floor``). The constant does not
        average down over records, so it is a shared error, not counting noise. Zero when the
        operator was not reproduced, since the Poisson part is then not known.
        """

        if self.status != "reproduced":
            return 0.0
        return float(self.metrics.get(output, {}).get("reported_variance_floor", 0.0))

    def covariance(self, counts: np.ndarray, livetime: float) -> np.ndarray:
        """Counting covariance of the outputs for one spectrum, taking each bin as Poisson.

        This is the counting part only. On the 2026 Artsat survey the onboard one-sigma values
        of U-238 and Th-232 exceed it by a term that does not shrink with counts, so the onboard
        uncertainty is not reproduced by this covariance alone.
        """

        weights = self.weights[:, :-1]
        return (weights * np.asarray(counts, dtype=float)) @ weights.T / float(livetime) ** 2


def stabilised_counts(analysis: pd.DataFrame) -> np.ndarray:
    """The count bins of the stabilised spectra (values before the first bin are metadata)."""

    return np.vstack(
        [
            np.asarray(item, dtype=float)[STABILISED_FIRST_BIN:]
            for item in analysis.stabilised_spectrum
        ]
    )


def _design(analysis: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    counts = stabilised_counts(analysis)
    livetime = analysis.livetime_s.to_numpy(dtype=float)
    return np.column_stack([counts / livetime[:, None], np.ones(len(analysis))]), counts


def fit_operator(
    analyses: Sequence[tuple[str, pd.DataFrame]],
    *,
    min_records: int = 500,
    min_r2: float = 0.98,
    max_residual_sigma: float = 0.1,
) -> OperatorFit:
    """Recover the onboard operator from (recording name, analysis table) pairs of one segment.

    Recordings, not records, are split alternately into training and test halves, so a test
    record never shares a flight with the records that fitted it. The published weights are
    refitted on every record once the held-out test has been scored.
    """

    outputs = tuple(ONBOARD_OUTPUTS)
    usable = []
    for name, frame in sorted(analyses, key=lambda item: item[0]):
        valid = frame[frame.analysis_valid.astype(bool)]
        valid = valid[np.isfinite(valid[list(outputs)].to_numpy(dtype=float)).all(axis=1)]
        if len(valid):
            usable.append((name, valid))
    total = sum(len(frame) for _, frame in usable)
    if not usable:
        return OperatorFit(
            outputs, np.empty((len(outputs), 0)), "insufficient data", records={"all": 0}
        )
    everything = pd.concat([frame for _, frame in usable], ignore_index=True)
    design, _ = _design(everything)
    targets = everything[list(outputs)].to_numpy(dtype=float)
    weights = np.linalg.lstsq(design, targets, rcond=None)[0].T
    train = [item for index, item in enumerate(usable) if index % 2 == 0]
    test = [item for index, item in enumerate(usable) if index % 2 == 1]
    train_rows = sum(len(frame) for _, frame in train)
    test_rows = sum(len(frame) for _, frame in test)
    records = {"all": total, "train": train_rows, "test": test_rows}
    train_names = tuple(name for name, _ in train)
    test_names = tuple(name for name, _ in test)
    if not test or min(train_rows, test_rows) < min_records // 2 or total < min_records:
        return OperatorFit(
            outputs,
            weights,
            "insufficient data",
            train_recordings=train_names,
            test_recordings=test_names,
            records=records,
        )
    train_frame = pd.concat([frame for _, frame in train], ignore_index=True)
    test_frame = pd.concat([frame for _, frame in test], ignore_index=True)
    train_design, _ = _design(train_frame)
    test_design, test_counts = _design(test_frame)
    held_weights = np.linalg.lstsq(
        train_design, train_frame[list(outputs)].to_numpy(dtype=float), rcond=None
    )[0].T
    predicted = test_design @ held_weights.T
    livetime = test_frame.livetime_s.to_numpy(dtype=float)
    metrics = {}
    for index, output in enumerate(outputs):
        observed = test_frame[output].to_numpy(dtype=float)
        residual = observed - predicted[:, index]
        sigma = test_frame[ONBOARD_OUTPUTS[output]].to_numpy(dtype=float)
        propagated = np.sqrt((test_counts * held_weights[index, :-1] ** 2).sum(axis=1)) / livetime
        ratio = sigma / propagated
        # Reported variance = a * Poisson variance + b; b is held at zero or above.
        slope, floor = np.linalg.lstsq(
            np.column_stack((propagated**2, np.ones(len(propagated)))), sigma**2, rcond=None
        )[0]
        if floor < 0:
            slope, floor = float(np.sum(propagated**2 * sigma**2) / np.sum(propagated**4)), 0.0
        spread = observed.var()
        metrics[output] = {
            # The held-out coefficient of determination, one less the residual sum of squares
            # over the observed spread, so a test half offset from the training half loses it.
            # The explained variance leaves the residual's mean out and cannot see an offset;
            # it is reported beside it with the signed mean bias, not used to decide.
            "test_r2": float(1 - np.mean(residual**2) / spread) if spread > 0 else float("nan"),
            "test_explained_variance": float(1 - residual.var() / spread)
            if spread > 0
            else float("nan"),
            "test_mean_bias": float(np.mean(residual)),
            "residual_rms": float(np.sqrt(np.mean(residual**2))),
            "median_abs_residual_over_sigma": float(np.median(np.abs(residual) / sigma)),
            "reported_over_poisson_sigma_median": float(np.median(ratio)),
            "reported_over_poisson_sigma_p05": float(np.percentile(ratio, 5)),
            "reported_over_poisson_sigma_p95": float(np.percentile(ratio, 95)),
            "intercept": float(weights[index, -1]),
            "reported_variance_scale": float(slope),
            "reported_variance_floor": float(floor),
        }
    # Cs-137 sits near the noise floor everywhere, so its fit is reported but does not decide
    # whether the analysis is reproduced.
    decisive = [name for name in outputs if name != "cs137_bq_kg"]
    reproduced = all(
        metrics[name]["test_r2"] >= min_r2
        and metrics[name]["median_abs_residual_over_sigma"] <= max_residual_sigma
        for name in decisive
    )
    return OperatorFit(
        outputs,
        weights,
        "reproduced" if reproduced else "not reproduced",
        train_recordings=train_names,
        test_recordings=test_names,
        records=records,
        metrics=metrics,
    )
