"""Three-dimensional grade models of drilled analyses, for target evidence and hole forecasts.

Every declared element's composites (from the declared analysis sources) become one model:

* Transform. Grades are skewed - a few metres at tens of g/t Ag among many at background - so
  they are kriged as normal scores (:class:`~mining_pipeline.core.geostatistics.NormalScore`),
  fitted to the detected composites with cell declustering. One variogram then serves every
  cutoff, the probabilities at different cutoffs cannot contradict each other, and the
  estimate, its spread and each exceedance come from one conditional distribution. Indicator
  kriging would need a variogram per cutoff, which a few holes cannot give at the high cutoffs
  that matter.
* Censoring. A composite partly below detection lies between its analysed value and that value
  plus its censored bound. Its score is the standard normal truncated to that interval, entered
  at the interval's mean with the interval's variance as extra error, so a composite whose
  detection limit lies above a cutoff stays uncertain about it rather than counting as below.
* Variogram. Normal scores have unit variance, so the nugget and structured sill are fitted
  to sum to one. The orientation of the range ellipsoid is declared: the attitude of the
  structure that carries the grade. Its ranges are fitted from directional variograms along
  its three axes where an axis has enough pairs and otherwise stay as declared. With too few
  pairs along every axis, the declared ranges stand with a declared, nugget-heavy split, and
  the summary says so.
* Reliability. The nugget is the variance of the data at no distance: assay error and grade
  variation shorter than the composites. The declared reliabilities are judgements of relative
  trust, not measured variances, so they share that nugget out rather than add to it: a
  composite's nugget is the fitted nugget times its unreliability (one minus its reliability)
  over the mean unreliability, and a less reliable composite weighs less.
* Kriging. Simple kriging of the scores (mean zero) gives the conditional mean and variance of
  the score of a composite drilled at a point, of the data's average quality. The expected
  grade, its P10 to P90 and the probability of exceeding each declared cutoff follow from it.
* Reach. Far from the composites simple kriging returns the declustered distribution of the
  data themselves. Where the analysed holes were chosen because they were mineralised, that
  prior says nothing about untested ground: in the ZN-L5 corridor silver was assayed only in
  DH-3694-26, and its prior puts 41 % of any hole above 10 g/t. A point is therefore informed
  only where its relative variance is at most ``informed_relative_variance``. Elsewhere grades
  along holes carry no prediction, and the point gives the target neither belief nor
  disbelief.

A model holds only the holes it was fitted from; a hold-out fitting without a hole never sees
its composites. Predictions can leave further holes out (:meth:`ElementModel.predict`) with
the transform and variogram kept, which is how each hole's own grades are kept out of the
support a reliability is calibrated on.
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.hole_evidence import HoleEvidence
from mining_pipeline.core.drilling.positions import nominal_positions
from mining_pipeline.core.geostatistics import (
    Anisotropy,
    CovarianceModel,
    NormalScore,
    experimental_variogram,
    fit_anisotropic_variogram,
    krige,
)

__all__ = [
    "AXES",
    "ElementModel",
    "fit_grade_models",
    "grade_data",
    "grade_intervals",
    "path_grades",
]

AXES = ("major", "semi_major", "minor")

#: The largest relative variance at which the assays still inform a point. One minus the
#: relative variance is the variance of the kriged estimate itself, so at 0.75 the estimate
#: varies a third as much as what stays unknown, as it would from one nugget-free composite
#: correlated 0.5 with the point. On the ZN-L5 data, cells kept by it move P(Ag > 10 g/t) a
#: median 0.31 from the prior share, cells at 0.75-0.9 only 0.17 and cells above 0.9 only
#: 0.05, so a looser limit would sum mostly the prior along a hole. It lies above the fitted
#: Cu and Mo nuggets (0.42-0.46), so those stay informed within about 40 m of their composites.
INFORMED_RELATIVE_VARIANCE = 0.75


@dataclass
class ElementModel:
    """One element's fitted transform and covariance with the composites they were fitted to.

    ``informed_relative_variance`` is the largest relative variance at which the composites
    still inform a point (:data:`INFORMED_RELATIVE_VARIANCE`).
    """

    element: str
    unit: str
    cutoffs: tuple[float, ...]
    target_cutoff: float
    transform: NormalScore
    model: CovarianceModel
    xyz: np.ndarray
    scores: np.ndarray
    error_variance: np.ndarray
    hole: np.ndarray
    summary: dict[str, Any] = field(default_factory=dict)
    variograms: pd.DataFrame = field(default_factory=pd.DataFrame)
    informed_relative_variance: float = INFORMED_RELATIVE_VARIANCE

    @property
    def holes(self) -> tuple[str, ...]:
        return tuple(sorted({str(h) for h in self.hole}))

    def predict(
        self, points, *, exclude_holes: Iterable[str] = ()
    ) -> tuple[np.ndarray, np.ndarray]:
        """Kriged mean and variance of the score at ``points`` from composites outside the holes.

        The variance is that of a new composite: the structured part the data leave unknown
        plus the nugget, which no nearby datum can remove. Beyond the range of a compactly
        supported covariance the data carry no weight, so such points take the prior (mean zero,
        the total variance) without a solve.
        """

        from scipy.spatial import KDTree

        # Each composite's own nugget share is its error variance, so the structured model the
        # system is built from carries no nugget of its own.
        structured = dataclasses.replace(self.model, nugget=0.0)

        query = np.asarray(points, dtype=float).reshape(-1, 3)
        mean = np.zeros(len(query))
        variance = np.full(len(query), self.model.total)
        keep = ~np.isin(self.hole, list(exclude_holes))
        if not keep.any() or not len(query):
            return mean, variance
        xyz = self.xyz[keep]
        near = np.ones(len(query), dtype=bool)
        if self.model.compact:
            tree = KDTree(self.model.isotropic(xyz))
            distance, _ = tree.query(
                self.model.isotropic(query), k=1, distance_upper_bound=self.model.range_m
            )
            near = np.isfinite(distance)
        if near.any():
            result = krige(
                xyz,
                self.scores[keep],
                query[near],
                structured,
                ordinary=False,
                mean=0.0,
                error_variance=self.error_variance[keep],
            )
            mean[near] = result.estimate
            variance[near] = result.variance + self.model.nugget
        return mean, variance

    def informed(self, variance) -> np.ndarray:
        """Whether the composites inform a point: its relative variance is at most the limit."""

        relative = np.asarray(variance, dtype=float) / self.model.total
        return relative <= self.informed_relative_variance

    def information(self, variance) -> np.ndarray:
        """One minus the relative kriging variance where the composites inform a point, else 0."""

        known = np.clip(1.0 - np.asarray(variance, dtype=float) / self.model.total, 0.0, 1.0)
        return np.where(self.informed(variance), known, 0.0)

    def describe(self, mean, variance) -> dict[str, np.ndarray]:
        """Expected grade, P10/P50/P90, kriging variance, the exceedance of every cutoff and
        whether the point is informed, everywhere: a grid keeps the prior beside its mask."""

        out = {
            "mean": self.transform.expected(mean, variance),
            "p10": self.transform.quantile(0.1, mean, variance),
            "p50": self.transform.quantile(0.5, mean, variance),
            "p90": self.transform.quantile(0.9, mean, variance),
            "kriging_variance": np.asarray(variance, dtype=float),
            "relative_variance": np.asarray(variance, dtype=float) / self.model.total,
            "informed": self.informed(variance).astype(float),
        }
        for cutoff in self.cutoffs:
            out[f"p_above_{cutoff:g}"] = self.transform.exceedance(cutoff, mean, variance)
        return out


def grade_data(
    holes: HoleEvidence,
    settings: dict[str, Any],
    *,
    terrain,
    exclude_holes: Iterable[str] = (),
) -> pd.DataFrame:
    """The declared composites with their bounds, reliability and nominal position.

    ``settings`` is the specification's ``grade_model`` block. A composite sits at the middle of
    its interval on its hole's nominal path; ``lower`` and ``upper`` bound its true value
    (equal when nothing in it was below detection, ``upper`` NaN when a limit is unknown).
    """

    excluded = set(exclude_holes)
    table = holes.composites
    columns = [
        "hole_id",
        "from_m",
        "to_m",
        "element",
        "source",
        "lower",
        "upper",
        "censored",
        "reliability",
        "easting",
        "northing",
        "elevation",
    ]
    if table.empty:
        return pd.DataFrame(columns=columns)
    chosen = table[
        table.source.isin(settings["sources"])
        & table.element.isin(list(settings["elements"]))
        & ~table.hole_id.isin(excluded)
    ].copy()
    if chosen.empty:
        return pd.DataFrame(columns=columns)
    censored = chosen["censored"] if "censored" in chosen else pd.Series(0.0, index=chosen.index)
    bound = (
        chosen["censored_bound"]
        if "censored_bound" in chosen
        else pd.Series(0.0, index=chosen.index)
    )
    chosen["censored"] = censored.fillna(0.0).astype(float)
    chosen["lower"] = chosen.value.astype(float)
    chosen["upper"] = chosen.lower + bound.astype(float)
    positions = holes.positions()
    xyz = np.full((len(chosen), 3), np.nan)
    for hole, rows in chosen.groupby("hole_id").indices.items():
        position = positions.get(str(hole))
        if position is None:
            continue
        block = chosen.iloc[rows]
        depths = ((block.from_m + block.to_m) / 2.0).to_numpy(float)
        xyz[rows] = nominal_positions(position, depths, terrain=terrain)
    chosen["easting"], chosen["northing"], chosen["elevation"] = xyz.T
    chosen = chosen[np.isfinite(xyz).all(axis=1)]
    return chosen[columns].reset_index(drop=True)


def _declustering_weights(xyz: np.ndarray, cell_m: float | None) -> np.ndarray:
    """Each composite's weight is one over the count of composites sharing its cell."""

    if not cell_m:
        return np.ones(len(xyz))
    keys = np.floor(xyz / float(cell_m)).astype(np.int64)
    _, inverse, counts = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
    return 1.0 / counts[inverse.reshape(-1)]


def _orientation(settings: dict[str, Any]) -> tuple[Anisotropy, list[float]]:
    anisotropy = settings["anisotropy"]
    ranges = [float(v) for v in anisotropy["ranges_m"]]
    if len(ranges) != 3 or not all(v > 0 for v in ranges):
        raise ValueError("grade_model anisotropy.ranges_m needs three positive ranges")
    return (
        Anisotropy(
            float(anisotropy["dip_azimuth_deg"]),
            float(anisotropy["dip_deg"]),
            float(anisotropy.get("pitch_deg", 0.0)),
            ranges[1] / ranges[0],
            ranges[2] / ranges[0],
        ),
        ranges,
    )


def _fit_element(
    element: str, data: pd.DataFrame, settings: dict[str, Any], *, unit: str
) -> tuple[ElementModel | None, dict[str, Any]]:
    declared = settings["elements"][element]
    cutoffs = tuple(float(c) for c in declared["cutoffs"])
    target_cutoff = float(declared.get("target_cutoff", cutoffs[0]))
    if target_cutoff not in cutoffs:
        cutoffs = tuple(sorted({*cutoffs, target_cutoff}))
    merged: dict[str, Any] = {
        **settings,
        "anisotropy": {**settings["anisotropy"], **declared.get("anisotropy", {})},
        "variogram": {**settings["variogram"], **declared.get("variogram", {})},
    }
    informed_limit = float(merged.get("informed_relative_variance", INFORMED_RELATIVE_VARIANCE))
    if not 0.0 < informed_limit < 1.0:
        raise ValueError(f"grade_model {element}: informed_relative_variance lies in (0, 1)")
    detected = data.censored.to_numpy(float) <= 0.0
    summary: dict[str, Any] = {
        "unit": unit,
        "composites": int(len(data)),
        "detected": int(detected.sum()),
        "censored": int((~detected).sum()),
        "holes": sorted({str(h) for h in data.hole_id}),
        "composites_by_source": {str(k): int(v) for k, v in data.source.value_counts().items()},
        "cutoffs": list(cutoffs),
        "target_cutoff": target_cutoff,
        "informed_relative_variance": informed_limit,
    }
    minimum = int(merged.get("minimum_data", 10))
    lower = data.lower.to_numpy(float)
    if detected.sum() < minimum or len(np.unique(lower[detected])) < 2:
        summary.update(
            status="unsupported",
            reason=f"fewer than {minimum} detected composites with at least two distinct values",
        )
        return None, summary
    xyz = data[["easting", "northing", "elevation"]].to_numpy(float)
    cell = merged.get("declustering_cell_m")
    weights = _declustering_weights(xyz[detected], cell)
    transform = NormalScore.fit(lower[detected], weights)
    scores, censor_variance = transform.interval(lower, data.upper.to_numpy(float))
    unreliability = 1.0 - np.clip(data.reliability.to_numpy(float), 0.0, 1.0)
    mean_unreliability = float(np.mean(unreliability[detected]))

    anisotropy, declared_ranges = _orientation(merged)
    variogram = merged["variogram"]
    kind = variogram.get("kind", "spherical")
    lags = variogram.get("lags_m") or [r / 5.0 for r in declared_ranges]
    reach = variogram.get("max_distances_m") or [2.0 * r for r in declared_ranges]
    tables, rows = [], []
    for axis_name, direction, lag, longest in zip(
        AXES, anisotropy.axes(), lags, reach, strict=True
    ):
        table = None
        if detected.sum() >= 3:
            table = experimental_variogram(
                xyz[detected],
                scores[detected],
                lag_m=float(lag),
                max_distance_m=float(longest),
                direction=direction,
                tolerance_deg=float(variogram.get("tolerance_deg", 22.5)),
            )
            rows.append(table.assign(axis=axis_name))
        tables.append(table)
    fit = None
    if variogram.get("fit", True):
        fit = fit_anisotropic_variogram(
            tables,
            anisotropy,
            declared_ranges,
            kind=kind,
            minimum_pairs=int(variogram.get("minimum_pairs", 30)),
            minimum_lags=int(variogram.get("minimum_lags", 3)),
            total=1.0,
        )
    if fit is None:
        nugget = float(variogram["nugget"])
        if not 0.0 <= nugget < 1.0:
            raise ValueError(f"grade_model {element}: the declared nugget share lies in [0, 1)")
        model = CovarianceModel(kind, 1.0 - nugget, declared_ranges[0], nugget, anisotropy)
        status = ("declared", "declared", "declared")
        basis = (
            "declared ranges with the declared nugget share: no axis has "
            f"{int(variogram.get('minimum_lags', 3))} lags of "
            f"{int(variogram.get('minimum_pairs', 30))} pairs"
            if variogram.get("fit", True)
            else "declared ranges with the declared nugget share; fitting not requested"
        )
    else:
        model, status = fit
        basis = (
            "every range fitted"
            if all(s == "fitted" for s in status)
            else "ranges fitted where an axis has enough pairs, declared elsewhere"
        )
    share = (
        unreliability / mean_unreliability
        if mean_unreliability > 0
        else np.ones(len(unreliability))
    )
    error = model.nugget * share + censor_variance
    experimental = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()
    if len(experimental):
        along = CovarianceModel(kind, model.sill, 1.0, model.nugget)
        for axis_name, axis_range in zip(AXES, model.ranges_m, strict=True):
            chosen = experimental.axis == axis_name
            scaled = experimental.loc[chosen, "lag_m"].to_numpy(float) / axis_range
            experimental.loc[chosen, "model_gamma"] = along.variogram(scaled)
    trend, plunge = anisotropy.major_trend_plunge()
    detected_values = lower[detected]
    summary.update(
        status="estimated",
        transform={
            "basis": "normal scores of the detected composites, cell-declustered",
            "declustering_cell_m": cell,
            "distinct_values": int(len(transform.values)),
            "minimum": float(transform.values[0]),
            "maximum": float(transform.values[-1]),
            "lower_tail_log_slope": transform.lower_slope,
            "upper_tail_log_slope": transform.upper_slope,
            "declustered_share_above": {
                f"{c:g}": float(weights[detected_values > c].sum() / weights.sum()) for c in cutoffs
            },
        },
        variogram={
            "kind": kind,
            "status": "declared fallback" if fit is None else "fitted",
            "basis": basis,
            "nugget": model.nugget,
            "sill": model.sill,
            "mean_unreliability": mean_unreliability,
            "ranges_m": list(model.ranges_m),
            "range_status": dict(zip(AXES, status, strict=True)),
            "pairs_by_axis": {
                name: int(table.pairs.sum()) if table is not None and len(table) else 0
                for name, table in zip(AXES, tables, strict=True)
            },
            "orientation": {
                "dip_azimuth_deg": anisotropy.dip_azimuth_deg,
                "dip_deg": anisotropy.dip_deg,
                "pitch_deg": anisotropy.pitch_deg,
                "major_trend_deg": trend,
                "major_plunge_deg": plunge,
                "basis": merged["anisotropy"].get("basis", ""),
            },
        },
    )
    return (
        ElementModel(
            element,
            unit,
            cutoffs,
            target_cutoff,
            transform,
            model,
            xyz,
            scores,
            error,
            data.hole_id.astype(str).to_numpy(),
            summary,
            experimental,
            informed_limit,
        ),
        summary,
    )


def fit_grade_models(
    settings: dict[str, Any],
    holes: HoleEvidence,
    *,
    terrain,
    exclude_holes: Iterable[str] = (),
) -> tuple[dict[str, ElementModel], dict[str, Any]]:
    """One model per declared element from the composites of holes outside ``exclude_holes``.

    Returns the fitted models (elements with too few detected composites are absent) and a
    summary per element, including the reason an element was not modelled.
    """

    excluded = {str(h) for h in exclude_holes}
    if "nugget" not in settings["variogram"]:
        raise ValueError("grade_model variogram needs the nugget share its fallback declares")
    data = grade_data(holes, settings, terrain=terrain, exclude_holes=excluded)
    analyses = holes.analyses
    models, summary = {}, {}
    for element in settings["elements"]:
        units = (
            analyses.loc[
                (analyses.element == element) & analyses.source.isin(settings["sources"]), "unit"
            ]
            .dropna()
            .unique()
            if len(analyses)
            else []
        )
        if len(units) > 1:
            raise ValueError(f"grade_model {element}: the declared sources report {list(units)}")
        model, record = _fit_element(
            element,
            data[data.element == element].reset_index(drop=True),
            settings,
            unit=str(units[0]) if len(units) else "",
        )
        if model is not None:
            leaked = excluded.intersection(model.holes)
            if leaked:
                raise AssertionError(f"grade model {element} was fitted with withheld {leaked}")
            models[element] = model
        summary[element] = record
    return models, summary


def _mixture_quantiles(mean: np.ndarray, sd: np.ndarray, probabilities) -> np.ndarray:
    """Quantiles of an equal mixture of normals, one mixture per column: (len(p), columns)."""

    from scipy.stats import norm

    grid = np.linspace(-8.0, 8.0, 1601)
    spread = np.maximum(sd, 1e-9)
    cdf = norm.cdf((grid[:, None, None] - mean[None]) / spread[None]).mean(axis=1)
    out = np.empty((len(probabilities), mean.shape[1]))
    for column in range(mean.shape[1]):
        out[:, column] = np.interp(probabilities, cdf[:, column], grid)
    return out


def path_grades(models: dict[str, ElementModel], paths: np.ndarray, edges) -> pd.DataFrame:
    """Predicted grades per bin along a hole, over its plausible paths.

    ``paths`` is (draws, bins, 3): the point at each bin's centre on each plausible path, and
    ``edges`` the bins' measured depths. Each bin's exceedances and expected grade are averaged
    over the draws, and its P10 to P90 are quantiles of the draws' pooled distribution, so the
    spread includes where the hole may actually run as well as what the data leave open.

    A bin is informed (``<element>_informed``) where its relative variance, averaged over the
    draws, is within the model's limit. An uninformed bin carries no grade, quantile or
    exceedance, only its kriging variance: there the model would return the prior.
    """

    points = np.asarray(paths, dtype=float)
    draws, bins = points.shape[:2]
    bounds = np.asarray(edges, dtype=float)
    table: dict[str, Any] = {"from_m": bounds[:-1], "to_m": bounds[1:]}
    for element, model in models.items():
        mean, variance = model.predict(points.reshape(-1, 3))
        mean, variance = mean.reshape(draws, bins), variance.reshape(draws, bins)
        informed = model.informed(variance.mean(axis=0))

        def known(values, informed=informed):
            return np.where(informed, values, np.nan)

        if draws == 1:
            quantiles = [model.transform.quantile(p, mean[0], variance[0]) for p in (0.1, 0.5, 0.9)]
        else:
            quantiles = model.transform.back(
                _mixture_quantiles(mean, np.sqrt(variance), (0.1, 0.5, 0.9))
            )
        table[f"{element}_informed"] = informed
        table[f"{element}_mean"] = known(model.transform.expected(mean, variance).mean(axis=0))
        for name, row in zip(("p10", "p50", "p90"), quantiles, strict=True):
            table[f"{element}_{name}"] = known(row)
        table[f"{element}_kriging_variance"] = variance.mean(axis=0)
        table[f"{element}_relative_variance"] = variance.mean(axis=0) / model.model.total
        for cutoff in model.cutoffs:
            table[f"{element}_p_above_{cutoff:g}"] = known(
                model.transform.exceedance(cutoff, mean, variance).mean(axis=0)
            )
    return pd.DataFrame(table)


def grade_intervals(
    grades: pd.DataFrame,
    models: dict[str, ElementModel],
    *,
    probability: float,
    direction=None,
) -> pd.DataFrame:
    """Runs of bins where a cutoff is exceeded with at least ``probability``.

    Each row reads "element above the cutoff from A to B m with probability p", with p the mean
    exceedance over the run and its weakest bin beside it. A bin the composites do not inform
    has no exceedance, so it never joins a run. The grade is continuous along the
    plane of the element's range ellipsoid (the mineralised structure), so for a hole running in
    ``direction`` (east, north, up) the crossing angle is the angle to that plane, its sine the
    true-thickness factor and the run's length times that factor its true thickness. A straight
    hole in that direction reaches each depth along it at that depth times the downward part of
    the direction below its collar, given as the run's vertical depths.
    """

    rows = []
    starts = grades.from_m.to_numpy(float)
    ends = grades.to_m.to_numpy(float)
    downward = abs(float(direction[2])) if direction is not None else float("nan")
    for element, model in models.items():
        factor = float("nan")
        if direction is not None and model.model.anisotropy is not None:
            normal = model.model.anisotropy.axes()[2]
            factor = min(1.0, abs(float(normal @ np.asarray(direction, dtype=float))))
        angle = math.degrees(math.asin(factor)) if math.isfinite(factor) else float("nan")
        for cutoff in model.cutoffs:
            chance = grades[f"{element}_p_above_{cutoff:g}"].to_numpy(float)
            above = chance >= probability
            index = 0
            while index < len(above):
                if not above[index]:
                    index += 1
                    continue
                stop = index
                while stop + 1 < len(above) and above[stop + 1]:
                    stop += 1
                run = slice(index, stop + 1)
                length = float(ends[stop] - starts[index])
                mean_chance = float(chance[run].mean())
                rows.append(
                    {
                        "element": element,
                        "unit": model.unit,
                        "cutoff": cutoff,
                        "from_m": float(starts[index]),
                        "to_m": float(ends[stop]),
                        "vertical_from_m": float(starts[index]) * downward,
                        "vertical_to_m": float(ends[stop]) * downward,
                        "length_m": length,
                        "probability_mean": mean_chance,
                        "probability_min": float(chance[run].min()),
                        "expected_grade": float(
                            grades[f"{element}_mean"].to_numpy(float)[run].mean()
                        ),
                        "crossing_angle_deg": angle,
                        "true_thickness_factor": factor,
                        "true_thickness_m": length * factor,
                        "statement": (
                            f"{element} above {cutoff:g} {model.unit} expected from "
                            f"{starts[index]:g} to {ends[stop]:g} m"
                            + (
                                f" ({starts[index] * downward:.0f} to "
                                f"{ends[stop] * downward:.0f} m vertical)"
                                if math.isfinite(downward)
                                else ""
                            )
                            + f" with probability {mean_chance:.2f}"
                        ),
                    }
                )
                index = stop + 1
    columns = [
        "element",
        "unit",
        "cutoff",
        "from_m",
        "to_m",
        "vertical_from_m",
        "vertical_to_m",
        "length_m",
        "probability_mean",
        "probability_min",
        "expected_grade",
        "crossing_angle_deg",
        "true_thickness_factor",
        "true_thickness_m",
        "statement",
    ]
    return pd.DataFrame(rows, columns=columns)
