"""Variograms and kriging of point observations, in the plane or in three dimensions.

Every estimate carries its kriging variance, and every fitted model records the pairs it rests
on. A kriging variance describes the spread implied by the fitted covariance model; it is not a
measured confidence interval, and it is only as good as the stationarity assumption behind it.

In three dimensions a covariance may be geometrically anisotropic: its ranges form an ellipsoid
(:class:`Anisotropy`), and every distance is measured after rotating into the ellipsoid's axes
and stretching them to its major range, so one isotropic model serves every direction. Skewed
values such as grades are kriged as normal scores (:class:`NormalScore`); the kriged mean and
variance of a score then give the probability of exceeding a cutoff. Readings kriged many
times, or whose Gaussian likelihood is wanted, are factored once (:class:`KrigingSystem`),
block by block under a compactly supported covariance.
"""

from __future__ import annotations

import dataclasses
import itertools
import math
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np

__all__ = [
    "DECLUSTERING_PHASES",
    "DECLUSTERING_PLACEMENTS",
    "Anisotropy",
    "CovarianceModel",
    "DeclusteringPlacement",
    "KrigingResult",
    "KrigingSystem",
    "NormalScore",
    "censored_indicator",
    "covariance_components",
    "cross_validate",
    "declustering_phase_record",
    "declustering_weights",
    "experimental_variogram",
    "fit_anisotropic_variogram",
    "fit_variogram",
    "krige",
    "wendland",
]

Kind = Literal["spherical", "exponential", "gaussian", "wendland"]


#: The phases, as shares of a declustering cell along every axis at once, at which
#: :func:`declustering_phase_record` re-reads a declustered distribution and over which the
#: ``averaged`` placement averages the weights. The lattice of record has its corners at whole
#: multiples of the cell from coordinate zero, a phase no more right than another, and moving the
#: samples by part of a cell regroups them (audit finding STAT-02). Quarters are prespecified, not
#: tuned; a quarter cell's move along every axis takes each phase to the next, so their spread,
#: and their average, do not depend on where the coordinates start.
DECLUSTERING_PHASES = (0.0, 0.25, 0.5, 0.75)
#: Where a declustering lattice lies. ``origin``, the placement of record: its corners at whole
#: multiples of the cell from coordinate zero. ``averaged``: each sample's weight the mean of its
#: weights on the lattices of every phase of :data:`DECLUSTERING_PHASES`, each phase's weights
#: first scaled to a mean of one, as GSLIB's DECLUS averages over origin offsets moved along the
#: cell's diagonal (Deutsch 1989; Deutsch and Journel 1998); a part-cell move along one axis
#: alone still regroups it. ``axis_averaged``: the same mean over every combination of the
#: phases along each axis independently (16 lattices in the plane, 64 in a volume), so a quarter
#: cell's move along any axis, and a quarter turn, leave the weights as they were.
#: ``data_anchored``: one lattice with a corner at the samples' lowest coordinate along each axis,
#: so any translation leaves the weights as they were, while one sample added beyond that corner
#: moves every cell. No lattice of square cells is unchanged by an arbitrary rotation.
DECLUSTERING_PLACEMENTS = ("origin", "averaged", "axis_averaged", "data_anchored")
DeclusteringPlacement = Literal["origin", "averaged", "axis_averaged", "data_anchored"]


def declustering_weights(
    points: np.ndarray,
    cell_m: float | None,
    *,
    phase: float = 0.0,
    placement: DeclusteringPlacement = "origin",
) -> np.ndarray:
    """Each point's weight: one over the count of points sharing its cell of a lattice
    ``cell_m`` on a side (in the plane or in three dimensions, as ``points`` has columns); one
    each without a cell. The grade model weights its composites and the geochemical zonation its
    samples by it. ``phase`` moves the lattice by that share of a cell along every axis; at 0,
    the lattice of record, its corners lie at whole multiples of the cell. The ``averaged``
    placement (:data:`DECLUSTERING_PLACEMENTS`) ignores ``phase`` and averages the weights of
    every phase of :data:`DECLUSTERING_PHASES`, so a quarter cell's move of the samples along
    every axis leaves them as they were; ``axis_averaged`` and ``data_anchored`` are described
    with :data:`DECLUSTERING_PLACEMENTS`. Only the weights' proportions matter to a transform."""

    if not cell_m:
        return np.ones(len(points))
    points = np.asarray(points, dtype=float)
    if placement == "averaged":
        offsets = [np.full(points.shape[1], shift) for shift in DECLUSTERING_PHASES]
    elif placement == "axis_averaged":
        offsets = [
            np.asarray(shift)
            for shift in itertools.product(DECLUSTERING_PHASES, repeat=points.shape[1])
        ]
    elif placement == "data_anchored":
        return _lattice_weights(points - points.min(axis=0), float(cell_m), np.zeros(1))
    elif placement == "origin":
        return _lattice_weights(points, float(cell_m), np.full(1, phase))
    else:
        raise ValueError(f"unknown declustering placement {placement!r}")
    found = [_lattice_weights(points, float(cell_m), offset) for offset in offsets]
    return np.mean([weights / weights.mean() for weights in found], axis=0)


def _lattice_weights(points: np.ndarray, cell_m: float, phase: np.ndarray) -> np.ndarray:
    keys = np.floor(points / cell_m - phase).astype(np.int64)
    _, inverse, counts = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
    return 1.0 / counts[inverse.reshape(-1)]


def declustering_phase_record(
    points: np.ndarray,
    cell_m: float | None,
    transform_of,
    values,
    *,
    placement: DeclusteringPlacement = "origin",
) -> dict[str, Any] | None:
    """How much of a declustered normal-score transform the declustering lattice's phase sets:
    the transform ``transform_of`` makes from each phase's weights (:data:`DECLUSTERING_PHASES`),
    its declustered median at each, and the largest move of the scores of ``values`` from the
    transform of record's, the one ``placement`` gives. ``None`` without a declustering cell. A
    diagnostic: at the ``origin`` placement the transform of record is the phase-0 one."""

    if not cell_m:
        return None
    found = [
        transform_of(declustering_weights(points, cell_m, phase=phase))
        for phase in DECLUSTERING_PHASES
    ]
    values = np.asarray(values, dtype=float)
    scores = [transform.forward(values) for transform in found]
    record: dict[str, Any] = {
        "basis": "the transform re-read with the declustering lattice moved by these shares of "
        "a cell along every axis; the lattice of record is phase 0, its corners at whole "
        "multiples of the cell from coordinate zero",
        "phases": list(DECLUSTERING_PHASES),
        "declustered_medians": [float(t.back(np.asarray(0.0))) for t in found],
    }
    if placement == "origin":
        record["largest_score_shift"] = float(max(np.max(np.abs(s - scores[0])) for s in scores))
        return record
    averaged = transform_of(declustering_weights(points, cell_m, placement=placement))
    of_record = averaged.forward(values)
    of_placement = {
        "averaged": "averages each sample's weights over them (DECLUS's origin offsets, "
        "Deutsch 1989)",
        "axis_averaged": "averages each sample's weights over every combination of them along "
        "each axis independently",
        "data_anchored": "puts a lattice corner at the samples' lowest coordinate along each axis",
    }
    record.update(
        basis="the transform re-read with the declustering lattice moved by these shares of a "
        f"cell along every axis; the transform of record {of_placement[placement]}",
        placement=placement,
        averaged_median=float(averaged.back(np.asarray(0.0))),
        largest_score_shift=float(max(np.max(np.abs(s - of_record)) for s in scores)),
    )
    return record


def wendland(distance, radius: float) -> np.ndarray:
    """Wendland's C2 correlation: one at zero, zero with zero slope at ``radius``.

    It is positive definite in up to three dimensions and compactly supported, so a system built
    from it is solvable and an estimate returns smoothly to the mean at the edge of every point's
    reach.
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
class Anisotropy:
    """A range ellipsoid whose major and semi-major axes lie in a plane and minor axis across it.

    The plane dips ``dip_deg`` towards ``dip_azimuth_deg``: the attitude of the structure along
    which values stay continuous. The major axis lies in that plane at ``pitch_deg`` from the
    strike direction (right-hand rule, strike = dip azimuth - 90) towards down-dip, so a pitch of
    0 runs along strike and 90 straight down dip. ``semi_major_ratio`` and ``minor_ratio`` are
    the semi-major and minor ranges as fractions of the major range.
    """

    dip_azimuth_deg: float
    dip_deg: float
    pitch_deg: float = 0.0
    semi_major_ratio: float = 1.0
    minor_ratio: float = 1.0

    def __post_init__(self) -> None:
        values = (
            self.dip_azimuth_deg,
            self.dip_deg,
            self.pitch_deg,
            self.semi_major_ratio,
            self.minor_ratio,
        )
        if not all(math.isfinite(v) for v in values):
            raise ValueError("anisotropy angles and ratios must be finite")
        if not 0.0 <= self.dip_deg <= 90.0:
            raise ValueError("an anisotropy plane dips between 0 and 90 degrees")
        if self.semi_major_ratio <= 0 or self.minor_ratio <= 0:
            raise ValueError("anisotropy ratios must be positive")

    def axes(self) -> np.ndarray:
        """(3, 3) unit vectors (east, north, up) of the major, semi-major and minor axes."""

        a, d, p = (math.radians(v) for v in (self.dip_azimuth_deg, self.dip_deg, self.pitch_deg))
        strike = np.array([-math.cos(a), math.sin(a), 0.0])
        down_dip = np.array([math.cos(d) * math.sin(a), math.cos(d) * math.cos(a), -math.sin(d)])
        normal = np.array([math.sin(d) * math.sin(a), math.sin(d) * math.cos(a), math.cos(d)])
        major = math.cos(p) * strike + math.sin(p) * down_dip
        semi_major = -math.sin(p) * strike + math.cos(p) * down_dip
        return np.stack((major, semi_major, normal))

    def major_trend_plunge(self) -> tuple[float, float]:
        """Compass trend and downward plunge of the major axis, in degrees."""

        major = self.axes()[0]
        if major[2] > 0:
            major = -major
        trend = round(math.degrees(math.atan2(float(major[0]), float(major[1]))), 9) % 360.0
        return trend, abs(math.degrees(math.asin(min(1.0, -float(major[2])))))

    def isotropic(self, xyz) -> np.ndarray:
        """Coordinates in which the ellipsoid is a sphere with the major range."""

        points = np.asarray(xyz, dtype=float)
        if points.shape[-1] != 3:
            raise ValueError("an anisotropic covariance needs three-dimensional points")
        stretch = np.array([1.0, self.semi_major_ratio, self.minor_ratio])
        return (points @ self.axes().T) / stretch


@dataclass(frozen=True)
class CovarianceModel:
    """A stationary covariance: a nugget plus one structured component.

    ``nugget`` is the variance with no spatial continuity, which includes measurement error.
    ``sill`` is the structured (partial) sill, so the total variance is ``nugget + sill``.
    ``range_m`` is the range in every direction, or with an ``anisotropy`` the major range.
    """

    kind: Kind
    sill: float
    range_m: float
    nugget: float = 0.0
    anisotropy: Anisotropy | None = None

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

    @property
    def ranges_m(self) -> tuple[float, float, float]:
        """Major, semi-major and minor ranges (all equal without an anisotropy)."""

        if self.anisotropy is None:
            return (self.range_m, self.range_m, self.range_m)
        return (
            self.range_m,
            self.range_m * self.anisotropy.semi_major_ratio,
            self.range_m * self.anisotropy.minor_ratio,
        )

    @property
    def compact(self) -> bool:
        """Whether the correlation is exactly zero beyond the range."""

        return self.kind in ("spherical", "wendland")

    def isotropic(self, points) -> np.ndarray:
        """Point coordinates in the space where this covariance depends on distance alone."""

        points = np.asarray(points, dtype=float)
        return points if self.anisotropy is None else self.anisotropy.isotropic(points)

    def lags(self, a, b) -> np.ndarray:
        """Distances between two point sets, measured in the covariance's isotropic space."""

        from scipy.spatial.distance import cdist

        return cdist(self.isotropic(a), self.isotropic(b))

    def covariance(self, distance) -> np.ndarray:
        h = np.asarray(distance, dtype=float)
        return self.sill * _correlation(self.kind, h, self.range_m) + self.nugget * (h == 0)

    def variogram(self, distance) -> np.ndarray:
        h = np.asarray(distance, dtype=float)
        return self.total - self.covariance(h)


def experimental_variogram(
    xy,
    values,
    *,
    lag_m: float,
    max_distance_m: float,
    direction=None,
    tolerance_deg: float = 22.5,
):
    """Matheron's estimator on equal lags: half the mean squared difference of point pairs.

    With a ``direction`` only pairs whose separation lies within ``tolerance_deg`` of it, either
    way along it, are counted: a directional variogram along one axis of an anisotropy.
    """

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
    if direction is None:
        distance = pdist(points)
        squared = pdist(z[:, None], metric="sqeuclidean")
    else:
        axis = np.asarray(direction, dtype=float)
        if axis.shape != (points.shape[1],) or not np.linalg.norm(axis) > 0:
            raise ValueError("a variogram direction is one nonzero vector in the points' space")
        first, second = np.triu_indices(len(z), k=1)
        separation = points[second] - points[first]
        distance = np.linalg.norm(separation, axis=1)
        alignment = np.abs(separation @ (axis / np.linalg.norm(axis)))
        # Co-located pairs have no direction, so they belong to no directional variogram.
        within = (distance > 0) & (
            alignment >= distance * math.cos(math.radians(float(tolerance_deg)))
        )
        distance = distance[within]
        squared = (z[second] - z[first])[within] ** 2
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
    total: float | None = None,
) -> CovarianceModel:
    """Cressie's weighted least squares: lags weighted by pair count over the model squared.

    ``nugget_floor`` holds the nugget at or above an independently measured variance, such as
    the repeat precision of the instrument, so the fit cannot claim the data are more precise
    than their own repeats. A known ``total`` variance (one, for normal scores) fixes the sill
    at ``total - nugget``, as :func:`fit_anisotropic_variogram` does, so only the nugget share
    and the range are fitted. The range then reaches no further than the longest lag used: with
    the sill fixed, a longer range would state where the variogram reaches that sill from
    distances at which no pair was measured. With a free sill the range may reach three times
    the longest lag, so a variogram still rising there is fitted as the start of a longer
    structure whose sill is fitted with it.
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
    if total is not None:
        known = float(total)
        if not floor < known:
            raise ValueError("the nugget floor must lie below the known total variance")
        ceiling = known * (1.0 - 1e-6)

        def fixed(parameters):
            nugget, range_m = parameters
            model = CovarianceModel(kind, max(known - nugget, 0.0), range_m, nugget)
            predicted = np.maximum(model.variogram(h), 1e-12)
            return np.sqrt(pairs) * (gamma / predicted - 1.0)

        solution = least_squares(
            fixed,
            x0=np.asarray([min(max(floor, 0.1 * known), ceiling * 0.999), float(np.median(h))]),
            bounds=(
                np.asarray([floor, float(h.min())]),
                np.asarray([ceiling, float(h.max())]),
            ),
        )
        nugget, range_m = (float(v) for v in solution.x)
        return CovarianceModel(kind, max(known - nugget, 1e-12), range_m, nugget)
    largest = max(float(np.max(gamma)), floor * 1.01, 1e-12)

    def residuals(parameters):
        nugget, sill, range_m = parameters
        model = CovarianceModel(kind, sill, range_m, nugget)
        predicted = np.maximum(model.variogram(h), 1e-12)
        return np.sqrt(pairs) * (gamma / predicted - 1.0)

    start = (max(floor, 0.1 * largest), max(0.9 * largest - floor, 1e-9), float(np.median(h)))
    solution = least_squares(
        residuals,
        x0=np.asarray(start),
        bounds=(
            np.asarray([floor, 0.0, float(h.min())]),
            np.asarray(
                [max(largest * 2.0, floor * 1.01 + 1e-12), largest * 4.0, float(h.max()) * 3.0]
            ),
        ),
    )
    nugget, sill, range_m = (float(v) for v in solution.x)
    return CovarianceModel(kind, sill, range_m, nugget)


def fit_anisotropic_variogram(
    experimentals,
    anisotropy: Anisotropy,
    ranges_m,
    *,
    kind: Kind = "spherical",
    nugget_floor: float = 0.0,
    minimum_pairs: int = 30,
    minimum_lags: int = 3,
    total: float | None = None,
) -> tuple[CovarianceModel, tuple[str, str, str]] | None:
    """One nugget and sill with a range along each axis of an anisotropy, by weighted least squares.

    ``experimentals`` are the directional variograms along the anisotropy's major, semi-major
    and minor axes (``None`` where none was computed) and ``ranges_m`` the declared ranges. An
    axis with fewer than ``minimum_lags`` lags of ``minimum_pairs`` pairs keeps its declared
    range; the others are fitted together with Cressie's weights. A known ``total`` variance
    (one, for normal scores) fixes the sill at ``total - nugget``. Returns the model and whether
    each axis's range was ``"fitted"`` or ``"declared"``, or ``None`` when no axis has enough
    pairs. The orientation itself is never fitted.
    """

    from scipy.optimize import least_squares

    declared = [float(v) for v in ranges_m]
    if len(declared) != 3 or not all(math.isfinite(v) and v > 0 for v in declared):
        raise ValueError("an anisotropic fit needs three positive declared ranges")
    chosen = []
    for k, table in enumerate(experimentals):
        if table is None:
            continue
        table = table[table["pairs"] >= minimum_pairs]
        if len(table) >= minimum_lags:
            chosen.append((k, table))
    if not chosen:
        return None
    fitted = [k for k, _ in chosen]
    lags = [table["lag_m"].to_numpy(float) for _, table in chosen]
    gammas = [table["gamma"].to_numpy(float) for _, table in chosen]
    weights = [np.sqrt(table["pairs"].to_numpy(float)) for _, table in chosen]
    floor = max(float(nugget_floor), 0.0)
    largest = max(max(float(np.max(g)) for g in gammas), floor * 1.01, 1e-12)
    low = [float(h.min()) for h in lags]
    high = [float(h.max()) * 3.0 for h in lags]
    if total is not None and not floor < float(total):
        raise ValueError("the nugget floor must lie below the known total variance")

    def split(parameters) -> tuple[float, float, list[float]]:
        if total is None:
            nugget, sill, *fitted_ranges = parameters
        else:
            nugget, *fitted_ranges = parameters
            sill = float(total) - nugget
        out = list(declared)
        for k, value in zip(fitted, fitted_ranges, strict=True):
            out[k] = float(value)
        return float(nugget), max(float(sill), 0.0), out

    def residuals(parameters):
        nugget, sill, ranges = split(parameters)
        out = []
        for k, h, gamma, weight in zip(fitted, lags, gammas, weights, strict=True):
            model = CovarianceModel(kind, sill, ranges[k], nugget)
            predicted = np.maximum(model.variogram(h), 1e-12)
            out.append(weight * (gamma / predicted - 1.0))
        return np.concatenate(out)

    first = [min(max(declared[k], lo), hi) for k, lo, hi in zip(fitted, low, high, strict=True)]
    if total is None:
        start = [max(floor, 0.1 * largest), max(0.9 * largest - floor, 1e-9), *first]
        lower = [floor, 0.0, *low]
        upper = [max(largest * 2.0, floor * 1.01 + 1e-12), largest * 4.0, *high]
    else:
        ceiling = float(total) * (1.0 - 1e-6)
        start = [min(max(floor, 0.1 * float(total)), ceiling * 0.999), *first]
        lower = [floor, *low]
        upper = [ceiling, *high]
    solution = least_squares(
        residuals, x0=np.asarray(start), bounds=(np.asarray(lower), np.asarray(upper))
    )
    nugget, sill, (major, semi, minor) = split(solution.x)
    shaped = dataclasses.replace(
        anisotropy, semi_major_ratio=semi / major, minor_ratio=minor / major
    )
    major_status, semi_status, minor_status = (
        "fitted" if k in fitted else "declared" for k in range(3)
    )
    return CovarianceModel(kind, max(sill, 1e-12), major, nugget, shaped), (
        major_status,
        semi_status,
        minor_status,
    )


@dataclass(frozen=True)
class KrigingResult:
    estimate: np.ndarray
    variance: np.ndarray
    #: Estimate variance relative to the model's total variance; near one means the data say
    #: nothing more about that location than the global distribution does.
    relative_variance: np.ndarray
    #: Each requested error term carried through the kriging weights, as a standard deviation
    #: at every target (``krige``'s ``propagate``); empty unless requested.
    propagated: dict[str, np.ndarray] = field(default_factory=dict)


def _refuse_exact_replicates(points, values, model: CovarianceModel, errors) -> None:
    """Refuse readings at one place that neither the nugget nor their own error variance tells
    apart: they are one row of the kriging system twice, which no solve can invert, and agreeing
    or not they would come back as NaN. Readings so placed with any noise are two observations
    of one place (``_system`` puts the noise on the diagonal only)."""

    if model.nugget > 0 or len(points) < 2:
        return
    _, place, count = np.unique(points, axis=0, return_inverse=True, return_counts=True)
    place = place.reshape(-1)
    exact = (count[place] > 1) & (True if errors is None else np.asarray(errors) == 0)
    shared = np.bincount(place[exact], minlength=len(count)) > 1
    if not shared.any():
        return
    first = int(np.flatnonzero(shared)[0])
    members = np.flatnonzero(exact & (place == first))
    agree = bool(np.all(values[members] == values[members[0]]))
    raise ValueError(
        f"{int(shared.sum())} places hold two or more readings with no nugget and no error "
        f"variance (readings {members.tolist()} at {points[members[0]].tolist()} "
        + ("agree" if agree else "contradict each other")
        + "): the kriging system cannot be solved at one place twice; keep one reading of an "
        "agreeing pair, or give the readings their measurement error"
    )


def _system(points, model: CovarianceModel, ordinary: bool, error_variance=None) -> np.ndarray:
    # Measurement error is independent between readings, so the nugget sits on the diagonal
    # only; two distinct readings at one location share the structured part, not the noise.
    # Putting it on every zero distance would make co-located readings identical rows.
    distance = model.lags(points, points)
    covariance = model.sill * _correlation(model.kind, distance, model.range_m) + model.nugget * (
        np.eye(len(points))
    )
    if error_variance is not None:
        covariance = covariance + np.diag(error_variance)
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
    error_variance=None,
    propagate=None,
) -> KrigingResult:
    """Ordinary (unknown constant mean) or simple (supplied mean) kriging at ``targets``.

    ``filter_nugget`` estimates the noise-free signal: the target covariance excludes the nugget,
    so an estimate at a sampled location is not forced through one noisy reading.
    ``error_variance`` gives each reading its own measurement-error variance on top of the
    nugget, so a less certain reading weighs less without changing the covariance model.

    ``propagate`` maps a name to ``(sigma, groups)`` or ``(sigma, groups, covariance)``: each
    reading's error in that term, and either None, when the readings' errors are independent,
    or each reading's group, when the readings of one group share a single error (one survey
    flight's level, say). The term at a target is the root of the sum of the squared weighted
    errors, or with groups of the sum over groups of the squared summed weighted errors, so a
    shared error is not averaged down. A ``covariance`` (a DataFrame indexed both ways by every
    group label) makes the groups' shared errors correlated: ``sigma`` is then each reading's
    coefficient on its group's error, the summed weighted coefficients ``w`` of the groups give
    the term as the root of ``w' C w``, and errors that are correlated between groups (the
    levels of flights fitted together, say) are not treated as independent.
    """

    from scipy.linalg import lu_factor, lu_solve

    points = np.asarray(xy, dtype=float)
    z = np.asarray(values, dtype=float)
    keep = np.isfinite(points).all(axis=1) & np.isfinite(z)
    errors = None
    if error_variance is not None:
        errors = np.broadcast_to(np.asarray(error_variance, dtype=float), z.shape)
        if not (np.isfinite(errors[keep]).all() and (errors[keep] >= 0).all()):
            raise ValueError("measurement-error variances must be finite and nonnegative")
        errors = errors[keep]
    carried = {}
    for name, (sigma, groups, *rest) in (propagate or {}).items():
        sigma = np.broadcast_to(np.asarray(sigma, dtype=float), z.shape)[keep]
        if groups is None:
            carried[name] = (sigma**2, None, None)
        else:
            labels, index = np.unique(np.asarray(groups)[keep], return_inverse=True)
            members = np.zeros((len(labels), len(sigma)))
            members[index, np.arange(len(sigma))] = sigma
            covariance = None
            if rest and rest[0] is not None:
                covariance = rest[0].reindex(index=labels, columns=labels).to_numpy(dtype=float)
                if not np.isfinite(covariance).all():
                    raise ValueError(f"the covariance of {name!r} lacks a group of the readings")
            carried[name] = (None, members, covariance)
    propagated = {name: np.empty(len(np.atleast_2d(targets))) for name in carried}
    points, z = points[keep], z[keep]
    query = np.atleast_2d(np.asarray(targets, dtype=float))
    if not len(z):
        raise ValueError("kriging needs at least one finite observation")
    if not ordinary and mean is None:
        raise ValueError("simple kriging needs the supplied mean")
    if filter_nugget and model.sill <= 0:
        raise ValueError(
            "the covariance model has no structured sill, so the noise-free signal kriging with "
            "the nugget filtered estimates is undefined; krige the readings (filter_nugget "
            "False) or say that the field has no spatial signal"
        )
    _refuse_exact_replicates(points, z, model, errors)
    n = len(z)
    factor = lu_factor(_system(points, model, ordinary, errors))
    estimate = np.empty(len(query))
    variance = np.empty(len(query))
    signal = model.sill if filter_nugget else model.total
    for start in range(0, len(query), batch):
        chunk = query[start : start + batch]
        distance = model.lags(points, chunk)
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
        for name, (squared, members, covariance) in carried.items():
            if members is None:
                term = squared @ lam**2
            elif covariance is None:
                term = np.sum((members @ lam) ** 2, axis=0)
            else:
                summed = members @ lam
                term = np.maximum(np.sum((covariance @ summed) * summed, axis=0), 0.0)
            propagated[name][start : start + len(chunk)] = np.sqrt(term)
    if not (np.isfinite(estimate).all() and np.isfinite(variance).all()):
        raise ValueError("the kriging system could not be solved: its estimates are not finite")
    variance = np.maximum(variance, 0.0)
    return KrigingResult(estimate, variance, variance / signal, propagated)


def covariance_components(points, model: CovarianceModel) -> np.ndarray:
    """Each point's component under ``model``, numbered from zero.

    Points linked by a chain of points, each within the range of the next, share a component.
    Under a compactly supported covariance (``model.compact``) points of different components
    are uncorrelated, so a system of them splits into one independent system per component.
    Without compact support every point is in component 0.
    """

    return _components(model.isotropic(np.asarray(points, dtype=float)), model)


def _components(isotropic: np.ndarray, model: CovarianceModel) -> np.ndarray:
    if not model.compact or len(isotropic) < 2:
        return np.zeros(len(isotropic), dtype=np.int64)
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import KDTree

    count = len(isotropic)
    pairs = KDTree(isotropic).query_pairs(model.range_m, output_type="ndarray")
    graph = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(count, count))
    return connected_components(graph, directed=False)[1].astype(np.int64)


#: The share of the total variance added to the diagonal of every :class:`KrigingSystem`. It
#: keeps the factorisation possible where two readings without error share a place, and moves
#: no estimate or variance by more than about that share.
JITTER = 1e-10


def _block_factor(isotropic: np.ndarray, model: CovarianceModel, errors: np.ndarray) -> np.ndarray:
    """The lower Cholesky factor of one block of a :class:`KrigingSystem`."""

    from scipy.spatial.distance import cdist

    covariance = model.sill * _correlation(model.kind, cdist(isotropic, isotropic), model.range_m)
    covariance[np.diag_indices_from(covariance)] += model.nugget + errors + JITTER * model.total
    return np.linalg.cholesky(covariance)


@dataclass(frozen=True)
class KrigingSystem:
    """The simple-kriging system (mean zero) of readings at fixed points, factored once.

    Two readings covary as ``model`` says, and each reading's own ``error_variance`` and the
    model's nugget sit on the diagonal only, as :func:`krige` builds its system. Under a
    compactly supported covariance the system splits into independent blocks
    (:func:`covariance_components`), each factored on its own, so the work grows with the
    largest component rather than with all the readings. One factorisation serves the readings'
    Gaussian likelihood (:meth:`log_likelihood`) and kriging of any number of value vectors at
    once (:meth:`solve`, then :meth:`predict`), as for several draws of the same readings.
    ``isotropic`` holds the points in the covariance's isotropic space and ``local`` each
    point's place in its block.
    """

    isotropic: np.ndarray
    model: CovarianceModel
    error_variance: np.ndarray
    labels: np.ndarray
    blocks: tuple[np.ndarray, ...]
    factors: tuple[np.ndarray, ...]
    local: np.ndarray

    @classmethod
    def build(cls, points, model: CovarianceModel, error_variance=None) -> KrigingSystem:
        """Factor the system; ``numpy.linalg.LinAlgError`` if it is not positive definite."""

        points = np.asarray(points, dtype=float)
        count = len(points)
        errors = np.array(
            np.broadcast_to(
                np.asarray(0.0 if error_variance is None else error_variance, dtype=float),
                (count,),
            )
        )
        if not (np.isfinite(points).all() and np.isfinite(errors).all() and (errors >= 0).all()):
            raise ValueError("a kriging system needs finite points and nonnegative error variances")
        isotropic = model.isotropic(points)
        labels = _components(isotropic, model)
        order = np.argsort(labels, kind="stable")
        blocks = tuple(np.split(order, np.flatnonzero(np.diff(labels[order])) + 1)) if count else ()
        factors = tuple(_block_factor(isotropic[b], model, errors[b]) for b in blocks)
        return cls(isotropic, model, errors, labels, blocks, factors, _local(blocks, count))

    def without(self, drop) -> KrigingSystem:
        """The system of the points ``drop`` leaves, refactoring only the blocks that lost one.

        A block that loses points may fall apart into several components; kept as one block it
        is still uncorrelated with every other, which is all the blocks must be.
        """

        keep = ~np.asarray(drop, dtype=bool)
        position = np.cumsum(keep) - 1
        labels = np.empty(int(keep.sum()), dtype=np.int64)
        blocks, factors = [], []
        for block, factor in zip(self.blocks, self.factors, strict=True):
            kept = block[keep[block]]
            if not len(kept):
                continue
            if len(kept) < len(block):
                factor = _block_factor(self.isotropic[kept], self.model, self.error_variance[kept])
            labels[position[kept]] = len(blocks)
            blocks.append(position[kept])
            factors.append(factor)
        return KrigingSystem(
            self.isotropic[keep],
            self.model,
            self.error_variance[keep],
            labels,
            tuple(blocks),
            tuple(factors),
            _local(blocks, len(labels)),
        )

    def log_likelihood(self, values) -> float:
        """The Gaussian log density of ``values`` at the points (mean zero)."""

        from scipy.linalg import solve_triangular

        y = np.asarray(values, dtype=float)
        total = -0.5 * len(y) * math.log(2.0 * math.pi)
        for block, factor in zip(self.blocks, self.factors, strict=True):
            white = solve_triangular(factor, y[block], lower=True, check_finite=False)
            total -= 0.5 * float(white @ white) + float(np.log(np.diag(factor)).sum())
        return total

    def solve(self, values) -> np.ndarray:
        """The system's inverse times ``values``, (points,) or (points, columns): the weights
        :meth:`predict` takes."""

        from scipy.linalg import cho_solve

        y = np.asarray(values, dtype=float)
        out = np.empty_like(y)
        for block, factor in zip(self.blocks, self.factors, strict=True):
            out[block] = cho_solve((factor, True), y[block], check_finite=False)
        return out

    def predict(self, targets, weights, *, batch: int = 5000) -> tuple[np.ndarray, np.ndarray]:
        """Estimates at ``targets`` from :meth:`solve`'s ``weights``, and their variance.

        The estimates are (targets,) or (targets, columns) as the weights are; the variance is
        that of the structured part the readings leave unknown, the model's sill less what they
        explain, as :func:`krige` gives it with ``filter_nugget``. A target beyond the range of
        every reading of a compactly supported covariance gets an estimate of zero and the whole
        sill, from no system at all.
        """

        from scipy.linalg import solve_triangular
        from scipy.spatial import KDTree
        from scipy.spatial.distance import cdist

        model = self.model
        query = model.isotropic(
            np.asarray(targets, dtype=float).reshape(-1, self.isotropic.shape[1])
        )
        w = np.asarray(weights, dtype=float)
        column = w.ndim == 1
        w = w.reshape(len(self.isotropic), -1)
        estimate = np.zeros((len(query), w.shape[1]))
        explained = np.zeros(len(query))
        tree = KDTree(self.isotropic) if model.compact and len(query) else None
        for start in range(0, len(query), batch):
            chunk = query[start : start + batch]
            if tree is None:
                k = model.sill * _correlation(
                    model.kind, cdist(self.isotropic, chunk), model.range_m
                )
                parts = [(0, np.arange(len(chunk)), k)]
            else:
                pairs = KDTree(chunk).sparse_distance_matrix(
                    tree, model.range_m, output_type="ndarray"
                )
                rows, cols = pairs["i"].astype(np.int64), pairs["j"].astype(np.int64)
                label = self.labels[cols]
                # A stable sort of small integers is a radix sort, linear in the pairs, so the
                # block labels are sorted as 16-bit integers where they fit.
                narrow = label.astype(np.int16) if len(self.blocks) < 2**15 else label
                order = np.argsort(narrow, kind="stable")
                rows, cols, label = rows[order], cols[order], label[order]
                values = model.sill * _correlation(model.kind, pairs["v"][order], model.range_m)
                bounds = np.flatnonzero(np.diff(label)) + 1
                touched = np.zeros(len(chunk), dtype=bool)
                position = np.zeros(len(chunk), dtype=np.int64)
                parts = []
                for first, last in zip(
                    np.concatenate([[0], bounds]), np.append(bounds, len(rows)), strict=True
                ):
                    if first == last:
                        continue
                    run = rows[first:last]
                    touched[run] = True
                    reached = np.flatnonzero(touched)
                    touched[reached] = False
                    position[reached] = np.arange(len(reached))
                    b = int(label[first])
                    k = np.zeros((len(self.blocks[b]), len(reached)))
                    k[self.local[cols[first:last]], position[run]] = values[first:last]
                    parts.append((b, reached, k))
            for b, reached, k in parts:
                white = solve_triangular(self.factors[b], k, lower=True, check_finite=False)
                explained[start + reached] += np.sum(white * white, axis=0)
                estimate[start + reached] += k.T @ w[self.blocks[b]]
        variance = np.maximum(model.sill - explained, 0.0)
        return (estimate[:, 0] if column else estimate), variance


def _local(blocks, count: int) -> np.ndarray:
    """Each point's place within its block."""

    local = np.empty(count, dtype=np.int64)
    for block in blocks:
        local[block] = np.arange(len(block))
    return local


def cross_validate(xy, values, model: CovarianceModel, *, groups=None, error_variance=None):
    """Leave-one-out ordinary kriging errors from one matrix inverse (Dubrule, 1983).

    For the augmented ordinary-kriging matrix ``A`` and data vector ``b = (z, 0)``, the error
    of predicting point ``i`` from all others is ``(A^-1 b)_i / (A^-1)_ii`` and its kriging
    variance is ``1 / (A^-1)_ii``. Predictions are of the reading, nugget included, because the
    withheld reading is itself noisy.

    With ``groups`` each group is left out at once, as a survey line is when the neighbouring
    readings along it would make leaving one reading out too easy: the errors of group ``S``
    are ``(A^-1_SS)^-1 (A^-1 b)_S`` and their kriging variances the diagonal of
    ``(A^-1_SS)^-1``. ``error_variance`` adds each reading's measurement-error variance to the
    system, as in :func:`krige`.
    """

    import pandas as pd

    points = np.asarray(xy, dtype=float)
    z = np.asarray(values, dtype=float)
    keep = np.isfinite(points).all(axis=1) & np.isfinite(z)
    errors = None
    if error_variance is not None:
        errors = np.broadcast_to(np.asarray(error_variance, dtype=float), z.shape)[keep]
    points, z = points[keep], z[keep]
    if len(z) < 3:
        raise ValueError("cross-validation needs at least three finite observations")
    _refuse_exact_replicates(points, z, model, errors)
    inverse = np.linalg.inv(_system(points, model, ordinary=True, error_variance=errors))
    n = len(z)
    if groups is None:
        diagonal = np.diag(inverse)[:n]
        error = (inverse[:n, :n] @ z) / diagonal
        variance = 1.0 / diagonal
    else:
        labels = np.asarray(groups)[keep]
        weighted = inverse[:n, :n] @ z
        error = np.empty(n)
        variance = np.empty(n)
        for label in np.unique(labels):
            members = np.flatnonzero(labels == label)
            block = np.linalg.inv(inverse[np.ix_(members, members)])
            error[members] = block @ weighted[members]
            variance[members] = np.diag(block)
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


def censored_indicator(
    values, threshold: float, *, detection_limits=None, censored=None, over_range=None
):
    """One where a reading exceeds ``threshold``, zero where it cannot, NaN where unknown, by
    the one rule every verdict against a fence follows (``verdicts.screen``).

    A reading below a detection limit at or under the threshold is known not to exceed it. One
    below a detection limit above the threshold could be on either side, so it stays unknown
    rather than being forced to zero. An over-range reading (``over_range``, its value its
    ceiling) exceeds the threshold where its ceiling does, and is unknown otherwise.
    """

    from mining_pipeline.core.geochemistry.verdicts import screen

    z = np.asarray(values, dtype=float)
    finite = np.where(np.isfinite(z), z, np.nan)
    verdict = screen(
        finite, threshold, censored=censored, limits=detection_limits, over_range=over_range
    )
    return verdict.to_numpy(dtype=float, na_value=np.nan)


def _tail_slope(values: np.ndarray, scores: np.ndarray) -> float:
    """Least-squares slope of ln(value) against score, zero where it cannot be taken."""

    if len(values) < 2 or (values <= 0).any() or np.ptp(scores) <= 0:
        return 0.0
    return max(float(np.polyfit(scores, np.log(values), 1)[0]), 0.0)


@dataclass(frozen=True)
class NormalScore:
    """A monotone map between values and standard normal scores, fitted to a sample
    (:meth:`fit`) or taken from a distribution's shares (:meth:`from_distribution`).

    Each distinct value takes the score of the middle of its share of the weighted cumulative
    distribution, so tied values (a detection limit, a rounded reading) share one score. Between
    the data the map is linear. Beyond the smallest and largest datum it continues the trend of
    the outer tenth of the data in the logarithm of the value, so a cutoff above every datum
    still has a small exceedance rather than none and values stay positive below the smallest.
    """

    values: np.ndarray
    scores: np.ndarray
    lower_slope: float
    upper_slope: float

    @classmethod
    def fit(cls, values, weights=None) -> NormalScore:
        v = np.asarray(values, dtype=float).reshape(-1)
        w = np.ones(len(v)) if weights is None else np.asarray(weights, dtype=float).reshape(-1)
        if w.shape != v.shape:
            raise ValueError("one weight per value")
        keep = np.isfinite(v) & np.isfinite(w) & (w > 0)
        v, w = v[keep], w[keep]
        order = np.argsort(v, kind="stable")
        v, w = v[order], w[order]
        distinct, first = np.unique(v, return_index=True)
        if len(distinct) < 2:
            raise ValueError("a normal-score transform needs at least two distinct values")
        cumulative = np.cumsum(w) / w.sum()
        end = cumulative[np.append(first[1:], len(v)) - 1]
        return cls.from_distribution(distinct, np.append(0.0, end[:-1]), end)

    @classmethod
    def from_distribution(cls, values, below, at_or_below) -> NormalScore:
        """The map of a distribution given by its increasing ``values`` and the shares of the
        population ``below`` each and ``at_or_below`` each.

        A sample is one such distribution (:meth:`fit`), and a population with results below
        detection another, whose shares come from a censored-data estimate. A value with no
        share of its own (the same share below it as at or below it, as at a detection limit
        under every detection) takes the normal quantile of that share.
        """

        from scipy.stats import norm

        v = np.asarray(values, dtype=float).reshape(-1)
        start = np.asarray(below, dtype=float).reshape(-1)
        end = np.asarray(at_or_below, dtype=float).reshape(-1)
        if len(v) < 2 or not (v.shape == start.shape == end.shape):
            raise ValueError("a normal-score transform needs at least two distinct values")
        scores = norm.ppf((start + end) / 2.0)
        rising = (np.diff(v) > 0).all() and (np.diff(scores) >= 0).all()
        if not (rising and np.isfinite(scores).all()):
            raise ValueError("a distribution's values and shares must rise together, within (0, 1)")
        tail = max(2, math.ceil(len(v) / 10))
        return cls(
            v,
            scores,
            _tail_slope(v[:tail], scores[:tail]),
            _tail_slope(v[-tail:], scores[-tail:]),
        )

    def forward(self, values) -> np.ndarray:
        """Scores of values, held within eight standard deviations of zero.

        Eight standard deviations leave about 1e-15 of probability beyond them, so the limit
        changes no probability while keeping a zero grade or an open upper bound finite.
        """

        v = np.asarray(values, dtype=float)
        y = np.interp(v, self.values, self.scores)
        low, high = self.values[0], self.values[-1]
        with np.errstate(divide="ignore", invalid="ignore"):
            if self.upper_slope > 0:
                y = np.where(v > high, self.scores[-1] + np.log(v / high) / self.upper_slope, y)
            if self.lower_slope > 0:
                below = self.scores[0] + np.log(np.maximum(v, 0.0) / low) / self.lower_slope
                y = np.where(v < low, below, y)
        return np.where(np.isnan(v), np.nan, np.clip(y, -8.0, 8.0))

    def back(self, scores) -> np.ndarray:
        """Values of scores: the inverse of :meth:`forward`."""

        y = np.asarray(scores, dtype=float)
        v = np.asarray(np.interp(y, self.scores, self.values))
        above, below = y > self.scores[-1], y < self.scores[0]
        with np.errstate(over="ignore"):
            if above.any():
                v[above] = self.values[-1] * np.exp(self.upper_slope * (y[above] - self.scores[-1]))
            if below.any():
                v[below] = self.values[0] * np.exp(self.lower_slope * (y[below] - self.scores[0]))
        return v

    def interval(self, lower, upper) -> tuple[np.ndarray, np.ndarray]:
        """Mean and variance of a standard normal score known only to lie between two values.

        A reading below its detection limit lies between zero (or the analysed part of a
        composite) and the limit. Its score is the standard normal truncated to that interval,
        so it enters a kriging system at the interval's mean with the interval's variance as
        extra measurement error. A reading with equal bounds is a point with no extra variance;
        an unknown upper bound is open-ended.
        """

        from scipy.stats import norm

        upper = np.asarray(upper, dtype=float)
        a = self.forward(np.asarray(lower, dtype=float))
        b = np.maximum(a, self.forward(np.where(np.isnan(upper), np.inf, upper)))
        mass = norm.cdf(b) - norm.cdf(a)
        pa, pb = norm.pdf(a), norm.pdf(b)
        # Equal bounds, or bounds so far into one tail that no probability lies between them,
        # make the interval a point for every practical purpose.
        point = ~(mass > 1e-12) | ((b - a) <= 1e-12)
        safe = np.where(point, 1.0, mass)
        mean = np.where(point, (a + b) / 2.0, (pa - pb) / safe)
        variance = np.where(point, 0.0, 1.0 + (a * pa - b * pb) / safe - mean**2)
        return mean, np.clip(variance, 0.0, 1.0)

    def exceedance(self, cutoff: float, mean, variance) -> np.ndarray:
        """P(value > cutoff) for scores distributed N(mean, variance)."""

        from scipy.stats import norm

        level = float(self.forward(np.asarray(float(cutoff))))
        m = np.asarray(mean, dtype=float)
        sd = np.sqrt(np.maximum(np.asarray(variance, dtype=float), 0.0))
        with np.errstate(divide="ignore", invalid="ignore"):
            z = (level - m) / sd
        return np.where(sd > 0, norm.sf(z), (m > level).astype(float))

    def quantile(self, probability: float, mean, variance) -> np.ndarray:
        """The value at ``probability`` of N(mean, variance) scores."""

        from scipy.stats import norm

        sd = np.sqrt(np.maximum(np.asarray(variance, dtype=float), 0.0))
        return self.back(np.asarray(mean, dtype=float) + sd * norm.ppf(probability))

    def expected(self, mean, variance, *, nodes: int = 40) -> np.ndarray:
        """E[value] for scores distributed N(mean, variance), by Gauss-Hermite quadrature."""

        x, w = np.polynomial.hermite_e.hermegauss(nodes)
        w = w / w.sum()
        m = np.asarray(mean, dtype=float)[..., None]
        sd = np.sqrt(np.maximum(np.asarray(variance, dtype=float), 0.0))[..., None]
        return self.back(m + sd * x) @ w
