"""Variograms and kriging of point observations in the plane.

Every estimate carries its kriging variance, and every fitted model records the pairs it rests
on. A kriging variance describes the spread implied by the fitted covariance model; it is not a
measured confidence interval, and it is only as good as the stationarity assumption behind it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

import numpy as np

__all__ = [
    "CovarianceModel",
    "KrigingResult",
    "censored_indicator",
    "cross_validate",
    "experimental_variogram",
    "fit_variogram",
    "krige",
    "wendland",
]

Kind = Literal["spherical", "exponential", "gaussian", "wendland"]


def wendland(distance, radius: float) -> np.ndarray:
    """Wendland's C2 correlation: one at zero, zero with zero slope at ``radius``.

    It is positive definite in the plane and compactly supported, so a system built from it
    is solvable and an estimate returns smoothly to the mean at the edge of every point's reach.
    """

    s = np.clip(np.asarray(distance, dtype=float) / radius, 0.0, 1.0)
    return (1.0 - s) ** 4 * (4.0 * s + 1.0)


def _correlation(kind: Kind, distance, range_m: float) -> np.ndarray:
    h = np.asarray(distance, dtype=float)
    if kind == "wendland":
        return wendland(h, range_m)
    s = h / range_m
    if kind == "spherical":
        return np.where(s < 1.0, 1.0 - 1.5 * s + 0.5 * s**3, 0.0)
    # Exponential and Gaussian ranges are practical ranges: 95% of the sill is reached there.
    if kind == "exponential":
        return np.exp(-3.0 * s)
    if kind == "gaussian":
        return np.exp(-3.0 * s**2)
    raise ValueError(f"unknown covariance kind {kind!r}")


@dataclass(frozen=True)
class CovarianceModel:
    """A stationary isotropic covariance: a nugget plus one structured component.

    ``nugget`` is the variance with no spatial continuity, which includes measurement error.
    ``sill`` is the structured (partial) sill, so the total variance is ``nugget + sill``.
    """

    kind: Kind
    sill: float
    range_m: float
    nugget: float = 0.0

    def __post_init__(self) -> None:
        values = (self.sill, self.range_m, self.nugget)
        if not all(math.isfinite(v) for v in values):
            raise ValueError("covariance parameters must be finite")
        if self.sill < 0 or self.nugget < 0 or self.range_m <= 0:
            raise ValueError("sill and nugget must be nonnegative and the range positive")
        if self.sill + self.nugget <= 0:
            raise ValueError("a covariance model needs a positive total variance")

    @property
    def total(self) -> float:
        return self.sill + self.nugget

    def covariance(self, distance) -> np.ndarray:
        h = np.asarray(distance, dtype=float)
        return self.sill * _correlation(self.kind, h, self.range_m) + self.nugget * (h == 0)

    def variogram(self, distance) -> np.ndarray:
        h = np.asarray(distance, dtype=float)
        return self.total - self.covariance(h)


def experimental_variogram(xy, values, *, lag_m: float, max_distance_m: float):
    """Matheron's estimator on equal lags: half the mean squared difference of point pairs."""

    import pandas as pd
    from scipy.spatial.distance import pdist

    points = np.asarray(xy, dtype=float)
    z = np.asarray(values, dtype=float)
    keep = np.isfinite(points).all(axis=1) & np.isfinite(z)
    points, z = points[keep], z[keep]
    if len(z) < 3:
        raise ValueError("an experimental variogram needs at least three finite observations")
    if not (lag_m > 0 and max_distance_m > lag_m):
        raise ValueError("lag must be positive and smaller than the maximum distance")
    distance = pdist(points)
    squared = pdist(z[:, None], metric="sqeuclidean")
    bins = np.arange(0.0, max_distance_m + lag_m, lag_m)
    index = np.digitize(distance, bins) - 1
    rows = []
    for k in range(len(bins) - 1):
        chosen = index == k
        pairs = int(chosen.sum())
        if not pairs:
            continue
        rows.append(
            {
                "lag_m": float(distance[chosen].mean()),
                "gamma": float(squared[chosen].mean() / 2.0),
                "pairs": pairs,
            }
        )
    return pd.DataFrame(rows, columns=["lag_m", "gamma", "pairs"])


def fit_variogram(
    experimental,
    *,
    kind: Kind = "spherical",
    nugget_floor: float = 0.0,
    minimum_pairs: int = 30,
) -> CovarianceModel:
    """Cressie's weighted least squares: lags weighted by pair count over the model squared.

    ``nugget_floor`` holds the nugget at or above an independently measured variance, such as
    the repeat precision of the instrument, so the fit cannot claim the data are more precise
    than their own repeats.
    """

    from scipy.optimize import least_squares

    table = experimental[experimental["pairs"] >= minimum_pairs]
    if len(table) < 3:
        raise ValueError(
            f"a variogram fit needs at least three lags with {minimum_pairs} or more pairs"
        )
    h = table["lag_m"].to_numpy(float)
    gamma = table["gamma"].to_numpy(float)
    pairs = table["pairs"].to_numpy(float)
    floor = max(float(nugget_floor), 0.0)
    total = max(float(np.max(gamma)), floor * 1.01, 1e-12)

    def residuals(parameters):
        nugget, sill, range_m = parameters
        model = CovarianceModel(kind, sill, range_m, nugget)
        predicted = np.maximum(model.variogram(h), 1e-12)
        return np.sqrt(pairs) * (gamma / predicted - 1.0)

    start = (max(floor, 0.1 * total), max(0.9 * total - floor, 1e-9), float(np.median(h)))
    solution = least_squares(
        residuals,
        x0=np.asarray(start),
        bounds=(
            np.asarray([floor, 0.0, float(h.min())]),
            np.asarray([max(total * 2.0, floor * 1.01 + 1e-12), total * 4.0, float(h.max()) * 3.0]),
        ),
    )
    nugget, sill, range_m = (float(v) for v in solution.x)
    return CovarianceModel(kind, sill, range_m, nugget)


@dataclass(frozen=True)
class KrigingResult:
    estimate: np.ndarray
    variance: np.ndarray
    #: Estimate variance relative to the model's total variance; near one means the data say
    #: nothing more about that location than the global distribution does.
    relative_variance: np.ndarray


def _system(points, model: CovarianceModel, ordinary: bool) -> np.ndarray:
    from scipy.spatial.distance import cdist

    # Measurement error is independent between readings, so the nugget sits on the diagonal
    # only; two distinct readings at one location share the structured part, not the noise.
    # Putting it on every zero distance would make co-located readings identical rows.
    distance = cdist(points, points)
    covariance = model.sill * _correlation(model.kind, distance, model.range_m) + model.nugget * (
        np.eye(len(points))
    )
    if not ordinary:
        return covariance
    n = len(points)
    augmented = np.ones((n + 1, n + 1))
    augmented[:n, :n] = covariance
    augmented[n, n] = 0.0
    return augmented


def krige(
    xy,
    values,
    targets,
    model: CovarianceModel,
    *,
    ordinary: bool = True,
    mean: float | None = None,
    filter_nugget: bool = True,
    batch: int = 20000,
) -> KrigingResult:
    """Ordinary (unknown constant mean) or simple (supplied mean) kriging at ``targets``.

    ``filter_nugget`` estimates the noise-free signal: the target covariance excludes the nugget,
    so an estimate at a sampled location is not forced through one noisy reading.
    """

    from scipy.linalg import lu_factor, lu_solve
    from scipy.spatial.distance import cdist

    points = np.asarray(xy, dtype=float)
    z = np.asarray(values, dtype=float)
    keep = np.isfinite(points).all(axis=1) & np.isfinite(z)
    points, z = points[keep], z[keep]
    query = np.atleast_2d(np.asarray(targets, dtype=float))
    if not len(z):
        raise ValueError("kriging needs at least one finite observation")
    if not ordinary and mean is None:
        raise ValueError("simple kriging needs the supplied mean")
    n = len(z)
    factor = lu_factor(_system(points, model, ordinary))
    estimate = np.empty(len(query))
    variance = np.empty(len(query))
    signal = model.sill if filter_nugget else model.total
    for start in range(0, len(query), batch):
        chunk = query[start : start + batch]
        distance = cdist(points, chunk)
        k = model.sill * _correlation(model.kind, distance, model.range_m)
        if not filter_nugget:
            k = k + model.nugget * (distance == 0)
        if ordinary:
            rhs = np.vstack((k, np.ones((1, len(chunk)))))
            weights = lu_solve(factor, rhs)
            lam, mu = weights[:n], weights[n]
            estimate[start : start + len(chunk)] = lam.T @ z
            variance[start : start + len(chunk)] = signal - np.sum(lam * k, axis=0) - mu
        else:
            lam = lu_solve(factor, k)
            assert mean is not None
            estimate[start : start + len(chunk)] = mean + lam.T @ (z - mean)
            variance[start : start + len(chunk)] = signal - np.sum(lam * k, axis=0)
    variance = np.maximum(variance, 0.0)
    return KrigingResult(estimate, variance, variance / signal)


def cross_validate(xy, values, model: CovarianceModel):
    """Leave-one-out ordinary kriging errors from one matrix inverse (Dubrule, 1983).

    For the augmented ordinary-kriging matrix ``A`` and data vector ``b = (z, 0)``, the error
    of predicting point ``i`` from all others is ``(A^-1 b)_i / (A^-1)_ii`` and its kriging
    variance is ``1 / (A^-1)_ii``. Predictions are of the reading, nugget included, because the
    withheld reading is itself noisy.
    """

    import pandas as pd

    points = np.asarray(xy, dtype=float)
    z = np.asarray(values, dtype=float)
    keep = np.isfinite(points).all(axis=1) & np.isfinite(z)
    points, z = points[keep], z[keep]
    if len(z) < 3:
        raise ValueError("cross-validation needs at least three finite observations")
    inverse = np.linalg.inv(_system(points, model, ordinary=True))
    n = len(z)
    diagonal = np.diag(inverse)[:n]
    error = (inverse[:n, :n] @ z) / diagonal
    variance = 1.0 / diagonal
    predicted = z - error
    standardised = error / np.sqrt(variance)
    return pd.DataFrame(
        {
            "observed": z,
            "predicted": predicted,
            "error": error,
            "kriging_variance": variance,
            "standardised_error": standardised,
        }
    )


def censored_indicator(values, threshold: float, *, detection_limits=None, censored=None):
    """One where a reading exceeds ``threshold``, zero where it cannot, NaN where unknown.

    A reading below a detection limit at or under the threshold is known not to exceed it. One
    below a detection limit above the threshold could be on either side, so it stays unknown
    rather than being forced to zero.
    """

    z = np.asarray(values, dtype=float)
    result = np.where(np.isfinite(z), (z > threshold).astype(float), np.nan)
    if censored is None:
        return result
    flags = np.asarray(censored, dtype=bool)
    limits = (
        np.full(z.shape, np.nan)
        if detection_limits is None
        else np.asarray(detection_limits, dtype=float)
    )
    known_below = flags & np.isfinite(limits) & (limits <= threshold)
    result = np.where(flags, np.nan, result)
    result[known_below] = 0.0
    return result
