"""Metal zonation surfaces and their proximal direction, from screening and assay geochemistry.

A magmatic-hydrothermal system zones outwards from its source: molybdenum, copper and tungsten
lie nearest the intrusion, zinc beyond them, and lead with silver furthest out. Ratios of metals
that travel together (Cu/Zn, Mo/Cu, Zn/Pb, Ag/Pb) follow that zoning more closely than any single
concentration does, because dilution, the regolith and an instrument's scale move both metals of
a ratio alike. This module maps declared ratios and single elements across a sampled area with
their uncertainty, and summarises which way the declared proximal side lies.

Five judgements carry the method.

* **Censoring.** A reading below detection lies between zero and its limit. A ratio with a
  censored element is a bound (:func:`core.interpretation.fractionation.ratio_table`): a limit in
  the denominator makes the true ratio larger, one in the numerator smaller. A bound enters the
  interpolation as the interval it is; a ratio with two limits, or with an element that was not
  analysed, is absent. Nothing is computed from a zero.
* **Transform.** Concentrations and their ratios are skewed, so a quantity is kriged as normal
  scores (:class:`~mining_pipeline.core.geostatistics.NormalScore`) of its population's
  distribution: the measured values and the results below a limit together, by the reverse
  Kaplan-Meier estimate with cell-declustering weights
  (:func:`~mining_pipeline.core.geochemistry.geochem.censored_normal_score`), so that a limit
  scores as the normal quantile of the share of the population below it. A bound enters as the
  standard normal truncated to its interval, at the interval's mean with the interval's
  variance as extra error, as the drilled grade model does in three dimensions, on the same
  transform. One variogram of the scores, with its sill fixed at one, serves the median and the
  P10 and P90 alike.
* **Sparse elements.** Where too few values are measured to describe a distribution (portable
  XRF reads W, Sn and Bi below detection almost everywhere), the element is mapped instead as the
  probability of exceeding a level, by indicator kriging: a reading whose limit lies under the
  level counts as below it, one whose limit lies above it is unknown rather than zero.
* **Reach.** A cell is mapped only within ``reach_m`` of a sample of the quantity and where the
  kriging leaves at most ``informed_relative_variance`` of the spatial variance unexplained.
  Between sampled areas the surfaces stay blank rather than interpolated.
* **Populations.** Each instrument and sample medium is its own population, with its own
  transform and variogram. Soil read by one portable XRF, core read by another and a laboratory
  assay do not share a scale, and their biases on certified material differ by element, so the
  caller keeps them apart.

The proximity index averages the kriged scores of the quantities with a declared proximal side,
each signed so that positive reads proximal, over the quantities mapped at a cell. It is a
display summary of declared readings, not a probability or a measured distance to a source.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
import pandas as pd

from mining_pipeline.core.geochemistry import geochem
from mining_pipeline.core.geostatistics import (
    DECLUSTERING_PLACEMENTS,
    CovarianceModel,
    DeclusteringPlacement,
    Kind,
    NormalScore,
    censored_indicator,
    cross_validate,
    declustering_phase_record,
    declustering_weights,
    experimental_variogram,
    fit_variogram,
    krige,
)
from mining_pipeline.core.interpretation.fractionation import ratio_table

__all__ = [
    "PopulationZonation",
    "ProximityIndex",
    "Quantity",
    "Surface",
    "SurfaceSettings",
    "blocked_cross_validation",
    "grid_axes",
    "map_quantity",
    "nearest_spacing",
    "population_extent",
    "proximal_highs",
    "proximal_vector",
    "proximity_index",
    "quantity_bounds",
    "spatial_fold_validation",
    "state_counts",
    "vector_lattice",
]

#: States a quantity's value can be in at a sample, as :func:`quantity_bounds` reports them.
STATES = ("measured", "lower", "upper", "indeterminate", "absent")
#: Which skill admits a surface to the proximity index (:func:`proximity_index`).
#: ``conditional``, the gate of record: the leave-one-out skill, a diagnostic given the surface's
#: own fit (:data:`CONDITIONAL_SKILL`). ``spatial_folds``: the skill on samples held out a block
#: at a time with the transform and variogram fitted on the other blocks alone, predicted by the
#: map's own simple kriging and scored only where the training samples' map would draw
#: (:func:`spatial_fold_validation`).
SKILL_GATES = ("conditional", "spatial_folds")
SkillGate = Literal["conditional", "spatial_folds"]
#: The standard normal quantile of the P90, the half-width of the map's P10-P90 band in scores.
_P90_SCORE = 1.2815515655446004


@dataclass(frozen=True)
class _Pair:
    name: str
    numerator: str
    denominator: str


@dataclass(frozen=True)
class Quantity:
    """One declared zonation quantity: a ratio of two elements or a single element.

    ``proximal`` says which way the quantity reads towards the source in the declared model of
    the system (``high`` or ``low``), or ``None`` where no direction is claimed. ``level_ppm`` is
    the level a single element is mapped against when it is too sparse for a distribution.
    """

    name: str
    numerator: str | None = None
    denominator: str | None = None
    element: str | None = None
    proximal: Literal["high", "low"] | None = None
    level_ppm: float | None = None
    basis: str = ""

    def __post_init__(self) -> None:
        ratio = self.numerator is not None and self.denominator is not None
        single = self.element is not None
        if ratio == single or (not ratio and (self.numerator or self.denominator)):
            raise ValueError(
                f"{self.name}: declare either a numerator and denominator or one element"
            )
        if self.proximal not in (None, "high", "low"):
            raise ValueError(f"{self.name}: proximal is high, low or absent")
        if self.level_ppm is not None and not self.level_ppm > 0:
            raise ValueError(f"{self.name}: an indicator level must be positive")

    @property
    def kind(self) -> Literal["ratio", "element"]:
        return "ratio" if self.element is None else "element"

    @property
    def elements(self) -> tuple[str, ...]:
        if self.element is not None:
            return (self.element,)
        assert self.numerator is not None and self.denominator is not None
        return (self.numerator, self.denominator)

    @property
    def unit(self) -> str:
        return "ratio" if self.kind == "ratio" else "ppm"

    @property
    def label(self) -> str:
        return self.element if self.element else f"{self.numerator}/{self.denominator}"

    @property
    def sign(self) -> int:
        return {"high": 1, "low": -1}.get(self.proximal or "", 0)


@dataclass(frozen=True)
class SurfaceSettings:
    """How a population's surfaces are gridded and where they stop."""

    cell_m: float = 25.0
    reach_m: float = 150.0
    informed_relative_variance: float = 0.75
    lag_m: float = 50.0
    max_lag_m: float = 1500.0
    variogram: Kind = "spherical"
    minimum_pairs: int = 30
    minimum_measured: int = 30
    declustering_cell_m: float | None = None
    declustering_placement: DeclusteringPlacement = "origin"
    vector_step_cells: int = 4
    skill_gate: SkillGate = "conditional"
    minimum_fold_samples: int = 30

    def __post_init__(self) -> None:
        if not (self.cell_m > 0 and self.reach_m > 0 and self.lag_m > 0):
            raise ValueError("cell size, reach and lag must be positive")
        if not 0.0 < self.informed_relative_variance < 1.0:
            raise ValueError("informed_relative_variance lies in (0, 1)")
        if self.max_lag_m <= self.lag_m:
            raise ValueError("the longest variogram lag must exceed one lag")
        if self.minimum_measured < 3 or self.minimum_pairs < 1 or self.vector_step_cells < 1:
            raise ValueError("minimum counts and the vector step must be positive")
        if self.declustering_placement not in DECLUSTERING_PLACEMENTS:
            raise ValueError(f"unknown declustering placement {self.declustering_placement!r}")
        if self.skill_gate not in SKILL_GATES or self.minimum_fold_samples < 1:
            raise ValueError("the skill gate is conditional or spatial_folds, on held-out samples")


@dataclass
class Surface:
    """A quantity mapped over one population's grid, or the reason it was not.

    ``layers`` hold ``(rows, columns)`` arrays on the grid's cell centres, south row first.
    Normal-score surfaces carry ``p10``, ``p50``, ``p90``, ``score`` and ``relative_variance``;
    indicator surfaces carry ``probability`` and ``relative_variance``. ``informed`` marks the
    cells the data reach; every layer is NaN elsewhere.
    """

    quantity: Quantity
    method: Literal["normal_score", "indicator", "none"]
    status: str
    summary: dict[str, Any] = field(default_factory=dict)
    layers: dict[str, np.ndarray] = field(default_factory=dict)
    informed: np.ndarray | None = None
    variogram: pd.DataFrame = field(default_factory=pd.DataFrame)
    cross_validation: pd.DataFrame = field(default_factory=pd.DataFrame)

    @property
    def mapped(self) -> bool:
        return self.informed is not None and bool(self.informed.any())


@dataclass
class PopulationZonation:
    """One surface population mapped: its samples, surfaces, proximity index and vectors.

    ``points`` holds one row per sample with each element's value (a censored value is its
    limit) and each quantity's ``_value``, ``_lower``, ``_upper`` and ``_state``. Grids lie on
    the cell centres ``xs`` by ``ys``, south row first. ``vectors`` is the
    :func:`vector_lattice` of the proximity index.
    """

    id: str
    label: str
    medium: str
    instrument: str
    points: pd.DataFrame
    xs: np.ndarray
    ys: np.ndarray
    surfaces: list[Surface]
    index: np.ndarray
    index_count: np.ndarray
    index_quantities: tuple[str, ...]
    vectors: pd.DataFrame
    settings: SurfaceSettings
    summary: dict[str, Any] = field(default_factory=dict)


def nearest_spacing(xy) -> float:
    """The median distance from each located sample to its nearest neighbour: the station spacing."""

    from scipy.spatial import KDTree

    points = np.asarray(xy, dtype=float)
    points = points[np.isfinite(points).all(axis=1)]
    if len(points) < 2:
        raise ValueError("a station spacing needs at least two located samples")
    distance, _ = KDTree(points).query(points, k=2)
    spacing = float(np.median(distance[:, 1]))
    if not spacing > 0:
        raise ValueError("located samples share one position; no station spacing")
    return spacing


def population_extent(xy) -> float:
    """The longest distance between two located samples: how far the population reaches.

    A variogram is read to half of it at most. At a longer lag every pair joins the opposite
    edges of the sampled ground and the samples in its middle have no partner, so the lag
    describes the edges, not the population.
    """

    from scipy.spatial.distance import pdist

    points = np.asarray(xy, dtype=float)
    points = points[np.isfinite(points).all(axis=1)]
    if len(points) < 2:
        raise ValueError("an extent needs at least two located samples")
    return float(pdist(points).max())


def quantity_bounds(wide: pd.DataFrame, quantity: Quantity) -> pd.DataFrame:
    """Per sample: the quantity's value, the interval holding its true value, and its state.

    ``wide`` is a :func:`~mining_pipeline.core.interpretation.fractionation.wide_values` table in
    which a censored value is its limit. A measured value is its own interval. A ratio bounded
    below (``lower``) lies between its value and infinity, one bounded above (``upper``) between
    zero and its value; a censored element lies between zero and its limit. Indeterminate and
    absent values carry no interval.
    """

    index = wide.index
    out = pd.DataFrame(
        {"value": np.nan, "lower": np.nan, "upper": np.nan, "state": "absent"}, index=index
    )
    if quantity.numerator is not None and quantity.denominator is not None:
        pair = _Pair(quantity.name, quantity.numerator, quantity.denominator)
        table = ratio_table(wide, [pair])
        if quantity.name not in table:
            return out
        value = table[quantity.name].astype(float)
        measured = table[f"{quantity.name}_measured"].astype(bool)
        bound = table[f"{quantity.name}_bound"]
        out["value"] = value
        out.loc[measured, "state"] = "measured"
        out.loc[measured, "lower"] = value[measured]
        out.loc[measured, "upper"] = value[measured]
        lower = bound.eq("lower").fillna(False).astype(bool) & value.notna()
        out.loc[lower, "state"] = "lower"
        out.loc[lower, "lower"] = value[lower]
        upper = bound.eq("upper").fillna(False).astype(bool) & value.notna()
        out.loc[upper, "state"] = "upper"
        out.loc[upper, "lower"] = 0.0
        out.loc[upper, "upper"] = value[upper]
        out.loc[bound.eq("indeterminate").fillna(False).astype(bool), "state"] = "indeterminate"
        return out
    element = quantity.element
    assert element is not None
    if element not in wide["value"].columns:
        return out
    value = pd.to_numeric(wide["value"][element], errors="coerce")
    censored = wide["censored"][element].astype(bool)
    over = wide["over_limit"][element].astype(bool)
    present = ~wide["missing"][element].astype(bool) & value.notna() & value.ge(0)
    out["value"] = value.where(present)
    measured = present & ~censored & ~over & value.gt(0)
    out.loc[measured, ["lower", "upper"]] = np.column_stack([value[measured]] * 2)
    out.loc[measured, "state"] = "measured"
    below = present & censored & value.gt(0)
    out.loc[below, "lower"] = 0.0
    out.loc[below, "upper"] = value[below]
    out.loc[below, "state"] = "upper"
    above = present & over & ~censored
    out.loc[above, "lower"] = value[above]
    out.loc[above, "state"] = "lower"
    return out


def grid_axes(xy, settings: SurfaceSettings) -> tuple[np.ndarray, np.ndarray]:
    """Cell-centre eastings and northings covering the samples and their reach.

    The edges are snapped to whole cells so that grids of one cell size line up.
    """

    points = np.asarray(xy, dtype=float)
    points = points[np.isfinite(points).all(axis=1)]
    if not len(points):
        raise ValueError("a grid needs at least one located sample")
    cell = settings.cell_m
    low = np.floor((points.min(axis=0) - settings.reach_m) / cell) * cell
    high = np.ceil((points.max(axis=0) + settings.reach_m) / cell) * cell
    xs = np.arange(low[0] + cell / 2, high[0], cell)
    ys = np.arange(low[1] + cell / 2, high[1], cell)
    return xs, ys


def _reach(xy: np.ndarray, targets: np.ndarray, reach_m: float) -> np.ndarray:
    from scipy.spatial import KDTree

    distance, _ = KDTree(xy).query(targets, k=1, distance_upper_bound=reach_m)
    return np.isfinite(distance)


def _counts(bounds: pd.DataFrame) -> dict[str, int]:
    return {state: int(bounds["state"].eq(state).sum()) for state in STATES}


def map_quantity(
    xy,
    bounds: pd.DataFrame,
    quantity: Quantity,
    settings: SurfaceSettings,
    xs: np.ndarray,
    ys: np.ndarray,
) -> Surface:
    """Krige one quantity of one population onto the grid ``xs`` by ``ys``, with its uncertainty.

    ``bounds`` is :func:`quantity_bounds` for the samples at ``xy``. A quantity with at least
    ``minimum_measured`` measured values and two distinct ones is kriged as normal scores; a
    single element short of that, with a declared ``level_ppm``, is kriged as the probability of
    exceeding it. Anything else, or a variogram the data cannot support, is reported unmapped.
    """

    points = np.asarray(xy, dtype=float)
    located = np.isfinite(points).all(axis=1)
    counts = _counts(bounds[located])
    summary: dict[str, Any] = {
        "quantity": quantity.name,
        "label": quantity.label,
        "unit": quantity.unit,
        "proximal": quantity.proximal,
        "basis": quantity.basis,
        "samples_by_state": counts,
        "unlocated_samples": int((~located).sum()),
    }
    lower = bounds["lower"].to_numpy(float)
    upper = bounds["upper"].to_numpy(float)
    measured = located & bounds["state"].eq("measured").to_numpy()
    if measured.sum() >= settings.minimum_measured and len(np.unique(lower[measured])) >= 2:
        return _normal_score_surface(
            points, located, lower, upper, measured, quantity, settings, xs, ys, summary
        )
    if quantity.kind == "element" and quantity.level_ppm is not None:
        return _indicator_surface(points, located, bounds, quantity, settings, xs, ys, summary)
    reason = (
        f"{int(measured.sum())} measured values; at least {settings.minimum_measured} "
        "with two distinct values are needed for a distribution"
    )
    if quantity.kind == "element":
        reason += ", and no indicator level is declared"
    summary.update(status="unmapped", reason=reason)
    return Surface(quantity, "none", "unmapped", summary)


def _targets(xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
    grid_x, grid_y = np.meshgrid(xs, ys)
    return np.column_stack([grid_x.ravel(), grid_y.ravel()])


def _fit(points, values, settings: SurfaceSettings, *, total: float | None):
    experimental = experimental_variogram(
        points, values, lag_m=settings.lag_m, max_distance_m=settings.max_lag_m
    )
    # The bins end at a whole number of lags, and rounding can open one more beyond the longest
    # lag, which the population's extent may not support.
    experimental = experimental[experimental.lag_m <= settings.max_lag_m].reset_index(drop=True)
    try:
        model = fit_variogram(
            experimental,
            kind=settings.variogram,
            minimum_pairs=settings.minimum_pairs,
            total=total,
        )
    except ValueError as exc:
        return experimental, None, str(exc)
    if model.sill <= 1e-6 * model.total:
        return experimental, None, "the fitted variogram is pure nugget: no spatial structure"
    return experimental, model, ""


def _variogram_record(
    model: CovarianceModel, experimental: pd.DataFrame, settings: SurfaceSettings
) -> dict[str, Any]:
    """The fitted model with the longest lag its fit used, and whether its range lies there.

    A range at the longest lag (or, for an indicator's free sill, beyond it) says the structure
    was still rising where the lags stop, so the range is a lower limit, not a measurement.
    """

    used = experimental.lag_m[experimental.pairs >= settings.minimum_pairs]
    longest = float(used.max())
    return {
        "kind": model.kind,
        "nugget": model.nugget,
        "sill": model.sill,
        "range_m": model.range_m,
        "nugget_share": model.nugget / model.total,
        "longest_lag_m": longest,
        "range_reaches_longest_lag": bool(model.range_m >= longest * (1.0 - 1e-6)),
    }


#: What a surface's leave-one-out and blocked skills measure. The transform, its declustering and
#: the variogram are fitted on every sample, the withheld ones included, and the test kriges by
#: ordinary kriging where a normal-score map is simple kriging of zero mean: a skill is the fitted
#: model's interpolation of its own samples given that fit, not a validation of the mapping, and
#: how far it overstates the map's skill on new ground is not known (audit finding STAT-01).
CONDITIONAL_SKILL = (
    "a diagnostic of interpolation given the fit: the transform and variogram were fitted on "
    "every sample, the withheld ones included, and the test kriges by ordinary kriging, so it "
    "is no validation of the map on new ground"
)


def _blocked_record(xy, values, model: CovarianceModel, variogram: dict) -> dict[str, Any]:
    """The surface's blocked cross-validation (:func:`blocked_cross_validation`) as its run
    records it, in blocks as wide as the fitted range; a range at the longest lag read is a lower
    limit, so the autocorrelation may reach past its blocks, and the record says so. Holds the
    prediction under ``cross_validation`` for the caller to score."""

    side = float(variogram["range_m"])
    found = blocked_cross_validation(xy, values, model, block_m=side)
    record: dict[str, Any] = {
        "basis": "ordinary kriging of each sample with its whole block left out, blocks as wide "
        "as the variogram's range (Roberts et al. 2017); "
        + CONDITIONAL_SKILL
        + (
            "; the range reaches the longest lag read and is a lower limit, so the "
            "autocorrelation may reach past a block and the blocked skill is an upper bound"
            if variogram.get("range_reaches_longest_lag")
            else ""
        ),
        "block_m": side,
    }
    if found is None:
        record["reason"] = "the samples lie within one block of the range"
        return record
    cv = found.pop("cross_validation")
    record.update(found)
    record["cross_validation"] = cv
    return record


@dataclass(frozen=True)
class _ScoreFit:
    """A population's normal-score transform and its samples' scores, as the map fits them:
    ``usable`` marks the samples that enter the kriging, ``scores`` and ``censor_variance`` are
    theirs, in that order."""

    transform: NormalScore
    below_limit: np.ndarray
    counted: np.ndarray
    usable: np.ndarray
    scores: np.ndarray
    censor_variance: np.ndarray
    transform_of: Callable[[np.ndarray], NormalScore]


def _score_fit(points, located, lower, upper, measured, settings: SurfaceSettings) -> _ScoreFit:
    """The transform of the samples ``located`` marks, the ones ``measured`` marks being their
    measured values, and every usable sample's score on it: one fit for the map and for each
    training fold of :func:`spatial_fold_validation`, so a fold is fitted as the map is."""

    # A result bounded above alone lies below a limit (an element below detection, or a ratio
    # whose numerator is). One bounded below alone is open upwards, which the reverse
    # Kaplan-Meier estimate cannot place, so it enters as its interval on the others' transform.
    below_limit = located & ~measured & np.isfinite(upper) & (upper > 0)
    counted = measured | below_limit

    def transform_of(weights):
        return geochem.censored_normal_score(
            lower[measured],
            upper[below_limit],
            measured_weights=weights[measured[counted]],
            limit_weights=weights[below_limit[counted]],
        )

    transform = transform_of(
        declustering_weights(
            points[counted],
            settings.declustering_cell_m,
            placement=settings.declustering_placement,
        )
    )
    usable = located & (np.isfinite(lower) | np.isfinite(upper))
    low = np.where(np.isfinite(lower), lower, 0.0)
    scores, censor_variance = transform.interval(low[usable], upper[usable])
    return _ScoreFit(transform, below_limit, counted, usable, scores, censor_variance, transform_of)


def _normal_score_surface(
    points, located, lower, upper, measured, quantity, settings, xs, ys, summary
) -> Surface:
    fit = _score_fit(points, located, lower, upper, measured, settings)
    transform, below_limit, usable = fit.transform, fit.below_limit, fit.usable
    scores, censor_variance = fit.scores, fit.censor_variance
    xy = points[usable]
    is_measured = measured[usable]
    experimental, model, failure = _fit(xy[is_measured], scores[is_measured], settings, total=1.0)
    summary["transform"] = {
        "basis": "normal scores of the population's distribution, cell-declustered: its "
        "measured values and its results below a limit, by the reverse Kaplan-Meier estimate",
        "declustering_cell_m": settings.declustering_cell_m,
        "measured": int(is_measured.sum()),
        "bounded": int((~is_measured).sum()),
        "below_a_limit": int(below_limit.sum()),
        "minimum": float(lower[measured].min()),
        "maximum": float(lower[measured].max()),
        "declustered_median": float(transform.back(np.asarray(0.0))),
        "declustering_phase": declustering_phase_record(
            points[fit.counted],
            settings.declustering_cell_m,
            fit.transform_of,
            lower[measured],
            placement=settings.declustering_placement,
        ),
    }
    if model is None:
        summary.update(status="unmapped", reason=f"variogram: {failure}")
        return Surface(quantity, "none", "unmapped", summary, variogram=experimental)
    targets = _targets(xs, ys)
    result = krige(
        xy,
        scores,
        targets,
        model,
        ordinary=False,
        mean=0.0,
        error_variance=censor_variance,
        batch=4000,
    )
    # The signal's relative variance decides where the data reach; a new sample there would
    # also carry the nugget, so the quantiles use the signal and nugget variance together.
    sample_variance = result.variance + model.nugget
    reached = _reach(xy, targets, settings.reach_m)
    informed = reached & (result.relative_variance <= settings.informed_relative_variance)
    shape = (len(ys), len(xs))
    layers = {
        "score": result.estimate,
        "p10": transform.quantile(0.1, result.estimate, sample_variance),
        "p50": transform.quantile(0.5, result.estimate, sample_variance),
        "p90": transform.quantile(0.9, result.estimate, sample_variance),
        "relative_variance": result.relative_variance,
    }
    layers = {
        name: np.where(informed, value, np.nan).reshape(shape) for name, value in layers.items()
    }
    cv = cross_validate(xy[is_measured], scores[is_measured], model)
    mse = float(np.mean(cv.error**2))
    variance = max(float(np.var(scores[is_measured])), 1e-12)
    variogram = _variogram_record(model, experimental, settings)
    blocked = _blocked_record(xy[is_measured], scores[is_measured], model, variogram)
    blocked.pop("cross_validation", None)
    if "mean_squared_error" in blocked:
        blocked["skill"] = 1.0 - blocked["mean_squared_error"] / variance
    if settings.skill_gate == "spatial_folds":
        folds, _ = spatial_fold_validation(
            points, located, lower, upper, measured, settings, block_m=variogram["range_m"]
        )
        if variogram.get("range_reaches_longest_lag"):
            folds["basis"] += (
                "; the range reaches the longest lag read and is a lower limit, so the "
                "autocorrelation may reach past a block"
            )
        summary["spatial_fold_validation"] = folds
    summary.update(
        status="mapped",
        method="normal-score simple kriging",
        variogram=variogram,
        cross_validation={
            "basis": "leave-one-out ordinary kriging of the measured scores (Dubrule 1983); "
            + CONDITIONAL_SKILL,
            "mean_squared_error": mse,
            "score_variance": float(np.var(scores[is_measured])),
            "skill": 1.0 - mse / variance,
            "standardised_error_variance": float(np.var(cv.standardised_error)),
        },
        blocked_cross_validation=blocked,
        informed_cells=int(informed.sum()),
        grid_cells=int(informed.size),
        reach_m=settings.reach_m,
        informed_relative_variance=settings.informed_relative_variance,
    )
    return Surface(
        quantity,
        "normal_score",
        "mapped",
        summary,
        layers,
        informed.reshape(shape),
        experimental.assign(model_gamma=model.variogram(experimental.lag_m.to_numpy(float))),
        cv,
    )


def _indicator_surface(points, located, bounds, quantity, settings, xs, ys, summary) -> Surface:
    level = float(quantity.level_ppm or 0.0)
    state = bounds["state"]
    # An over-range reading ("lower") is known to exceed its ceiling, its lower bound.
    over = state.eq("lower").to_numpy()
    values = np.where(state.eq("measured") | over, bounds["lower"], np.nan)
    censored = state.eq("upper").to_numpy()
    limits = np.where(censored, bounds["upper"], np.nan)
    indicator = censored_indicator(
        values, level, detection_limits=limits, censored=censored, over_range=over
    )
    keep = located & np.isfinite(indicator)
    xy, z = points[keep], indicator[keep]
    summary["indicator"] = {
        "level_ppm": level,
        "known": int(keep.sum()),
        "above_level": int(z.sum()),
        "unknown_limits_above_level": int((located & censored & ~np.isfinite(indicator)).sum()),
    }
    if len(z) < 3 or not 0 < z.sum() < len(z):
        summary.update(
            status="unmapped",
            reason="every known reading lies on one side of the level"
            if len(z) >= 3
            else "fewer than three readings are known to lie above or below the level",
        )
        return Surface(quantity, "none", "unmapped", summary)
    experimental, model, failure = _fit(xy, z, settings, total=None)
    if model is None:
        summary.update(status="unmapped", reason=f"variogram: {failure}")
        return Surface(quantity, "none", "unmapped", summary, variogram=experimental)
    targets = _targets(xs, ys)
    result = krige(xy, z, targets, model, batch=4000)
    reached = _reach(xy, targets, settings.reach_m)
    informed = reached & (result.relative_variance <= settings.informed_relative_variance)
    shape = (len(ys), len(xs))
    layers = {
        "probability": np.clip(result.estimate, 0.0, 1.0),
        "relative_variance": result.relative_variance,
    }
    layers = {
        name: np.where(informed, value, np.nan).reshape(shape) for name, value in layers.items()
    }
    cv = cross_validate(xy, z, model)
    variogram = _variogram_record(model, experimental, settings)
    blocked = _blocked_record(xy, z, model, variogram)
    if "cross_validation" in blocked:
        held = blocked.pop("cross_validation")
        blocked["brier"] = float(np.mean((np.clip(held.predicted, 0, 1) - held.observed) ** 2))
    summary.update(
        status="mapped",
        method=f"indicator kriging of P({quantity.label} > {level:g} ppm)",
        variogram=variogram,
        cross_validation={
            "basis": "leave-one-out ordinary kriging of the indicators (Dubrule 1983); "
            + CONDITIONAL_SKILL,
            "brier": float(np.mean((np.clip(cv.predicted, 0, 1) - cv.observed) ** 2)),
            "brier_climatology": float(np.mean((z.mean() - z) ** 2)),
        },
        blocked_cross_validation=blocked,
        informed_cells=int(informed.sum()),
        grid_cells=int(informed.size),
        reach_m=settings.reach_m,
        informed_relative_variance=settings.informed_relative_variance,
    )
    return Surface(
        quantity,
        "indicator",
        "mapped",
        summary,
        layers,
        informed.reshape(shape),
        experimental.assign(model_gamma=model.variogram(experimental.lag_m.to_numpy(float))),
        cv,
    )


@dataclass(frozen=True)
class ProximityIndex:
    """A population's proximity index (:func:`proximity_index`): its value and the count of
    contributing quantities per cell, their names, each signed quantity left out with why, and
    each signed quantity's eligibility: the gate that judged it, the evidence that gate reads,
    the skill, the simpler baseline's skill where the gate reads one, and the outcome
    (:data:`ELIGIBILITY_OUTCOMES`). The evidence keeps a fit diagnostic apart from a held-out
    validation, so an admission is never read as a validation it was not."""

    index: np.ndarray
    count: np.ndarray
    quantities: tuple[str, ...]
    left_out: dict[str, str]
    eligibility: dict[str, dict[str, Any]] = field(default_factory=dict)


#: What decided each signed surface's place in the proximity index.
ELIGIBILITY_OUTCOMES = (
    "admitted",
    "below the minimum",
    "no better than the simpler baseline",
    "untested",
    "shares an element",
)


def proximity_index(
    surfaces: Sequence[Surface],
    *,
    minimum_quantities: int = 2,
    minimum_skill: float = 0.0,
    gate: SkillGate = "conditional",
) -> ProximityIndex:
    """Mean signed score of independent mapped quantities that declare a proximal side, per cell.

    Each normal-score surface's kriged score is multiplied by its quantity's sign, so positive
    reads proximal by every declared reading alike, and averaged over the quantities mapped at a
    cell. A surface whose skill is below ``minimum_skill`` is left out: it is mostly nugget, and
    its highs and lows would steer the index with noise. The ``gate`` (:data:`SKILL_GATES`) says
    which skill: the leave-one-out skill (the share of a withheld sample's score variance the
    kriging explains, a diagnostic given the surface's own fit, :data:`CONDITIONAL_SKILL`), or
    the skill on held-out blocks of :func:`spatial_fold_validation`, which leaves out, untested,
    a surface with too few held-out samples where its training maps draw or no simpler baseline
    recorded, and leaves out one whose held-out skill is no better than the baseline's, each
    held-out sample predicted by its nearest training sample. Of the rest, the best
    mapped is taken first and each further one only where it shares no element with those
    taken: two ratios with an element in common (Cu/Zn and Zn/Pb) are correlated through it
    whatever the ground holds, Pearson's spurious correlation of ratios (1897; Chayes 1971;
    Aitchison 1986), so their mean counts that element twice and follows the ratio of the
    other two (Nudengiin Khar's index of Cu/Zn and Zn/Pb followed log(Cu/Pb) at a Spearman
    correlation of 0.96). Cells where fewer than ``minimum_quantities`` contribute are blank.
    """

    if gate not in SKILL_GATES:
        raise ValueError(f"unknown skill gate {gate!r}")
    left_out: dict[str, str] = {}
    eligibility: dict[str, dict[str, Any]] = {}
    skills: dict[str, float] = {}
    candidates = []
    for surface in surfaces:
        if not (surface.method == "normal_score" and surface.mapped and surface.quantity.sign):
            continue
        name = surface.quantity.name
        judged: dict[str, Any] = {"gate": gate, "minimum_skill": minimum_skill}
        eligibility[name] = judged
        if gate == "spatial_folds":
            folds = surface.summary.get("spatial_fold_validation") or {}
            skill = folds.get("skill")
            baseline = (folds.get("baseline") or {}).get("skill")
            judged.update(evidence=FOLD_SKILL, skill=skill, baseline_skill=baseline)
            if skill is None or baseline is None:
                reason = folds.get("reason") or (
                    "no simpler baseline recorded" if skill is not None else None
                )
                left_out[name] = f"held-out skill untested: {reason or 'no spatial folds recorded'}"
                judged["outcome"] = "untested"
                continue
            words = f"held-out skill {skill:.2f} (training-only fits, held-out blocks)"
            if skill <= baseline:
                left_out[name] = (
                    f"{words}, no better than the nearest training sample {baseline:.2f}"
                )
                judged["outcome"] = "no better than the simpler baseline"
                continue
        else:
            skill = surface.summary.get("cross_validation", {}).get("skill", 0.0)
            judged.update(evidence=CONDITIONAL_SKILL, skill=skill)
            words = f"leave-one-out skill {skill:.2f} (given its own fit)"
        skills[name] = float(skill)
        if skill >= minimum_skill:
            candidates.append(surface)
        else:
            left_out[name] = f"{words}, below the index's {minimum_skill:g}"
            judged["outcome"] = "below the minimum"
    chosen: list[Surface] = []
    for surface in sorted(candidates, key=lambda s: -skills[s.quantity.name]):
        shared = [
            taken.quantity
            for taken in chosen
            if set(taken.quantity.elements) & set(surface.quantity.elements)
        ]
        if shared:
            common = sorted(set(shared[0].elements) & set(surface.quantity.elements))
            left_out[surface.quantity.name] = (
                f"shares {', '.join(common)} with {shared[0].label}, which maps better"
            )
            eligibility[surface.quantity.name]["outcome"] = "shares an element"
        else:
            chosen.append(surface)
            eligibility[surface.quantity.name]["outcome"] = "admitted"
    if not chosen:
        return ProximityIndex(
            np.empty((0, 0)), np.empty((0, 0), dtype=int), (), left_out, eligibility
        )
    stack = np.stack([s.quantity.sign * s.layers["score"] for s in chosen])
    finite = np.isfinite(stack)
    count = finite.sum(axis=0)
    total = np.where(finite, stack, 0.0).sum(axis=0)
    index = np.where(count >= minimum_quantities, total / np.maximum(count, 1), np.nan)
    return ProximityIndex(
        index, count, tuple(s.quantity.name for s in chosen), left_out, eligibility
    )


def blocked_cross_validation(
    xy, values, model: CovarianceModel, *, block_m: float
) -> dict[str, Any] | None:
    """Each sample predicted with every sample of its square block of side ``block_m`` left
    out; ``None`` where the samples fill fewer than two blocks.

    Leaving one sample out keeps its neighbours, which lie closer than the range of the
    variogram and so share its value, and makes the prediction look better than one of ground
    away from the samples: Roberts et al. (2017, Ecography 40, 913-929) leave out blocks at
    least the range of the autocorrelation wide. Returns the errors' mean square, the number
    of blocks and their side, and the prediction itself (``cross_validation`` of
    :func:`~mining_pipeline.core.geostatistics.cross_validate`)."""

    points = np.asarray(xy, dtype=float)
    groups = _blocks(points, block_m)
    blocks = int(groups.max()) + 1 if len(groups) else 0
    if blocks < 2:
        return None
    cv = cross_validate(points, np.asarray(values, dtype=float), model, groups=groups)
    return {
        "block_m": float(block_m),
        "blocks": blocks,
        "mean_squared_error": float(np.mean(cv.error**2)),
        "cross_validation": cv,
    }


def _blocks(points: np.ndarray, block_m: float) -> np.ndarray:
    """Each point's square block of side ``block_m``, the blocks anchored at the points' least
    easting and northing."""

    cells = np.floor((points - points.min(axis=0)) / block_m).astype(int)
    _, groups = np.unique(cells, axis=0, return_inverse=True)
    return groups.ravel()


#: What :func:`spatial_fold_validation` measures, as its record says it.
FOLD_SKILL = (
    "each block of samples, as wide as the variogram's range fitted on every sample (Roberts "
    "et al. 2017), held out in turn; the transform, its declustering and the variogram fitted "
    "on the other blocks alone, and each held-out measured sample predicted by the map's simple "
    "kriging of zero mean and scored only where that training map would draw it (within the "
    "reach of a training sample and at most the informed relative variance); skill is one less "
    "the squared errors over the squared held-out scores, the share the map explains beyond the "
    "training distribution's centre it returns where it knows nothing. A simpler baseline is "
    "scored on the same covered samples: each predicted by the training score of its nearest "
    "measured training sample (the mean of equidistant ones), which the map must beat. Only the "
    "fold geometry reads every sample. The skill that admits a surface is not then an unbiased "
    "measure of the admitted index: data that chose a surface cannot validate it"
)


def _nearest_scores(source: np.ndarray, scores: np.ndarray, targets: np.ndarray) -> np.ndarray:
    """Each target's nearest source score, the mean of the scores of every source equally near,
    so the order of the samples never breaks a tie."""

    from scipy.spatial import KDTree

    count = min(8, len(source))
    distance, index = KDTree(source).query(targets, k=count)
    distance, index = distance.reshape(len(targets), count), index.reshape(len(targets), count)
    tied = distance <= distance[:, :1] * (1 + 1e-9) + 1e-9
    return np.sum(np.where(tied, scores[index], 0.0), axis=1) / tied.sum(axis=1)


def spatial_fold_validation(
    points, located, lower, upper, measured, settings: SurfaceSettings, *, block_m: float
) -> tuple[dict[str, Any], pd.DataFrame]:
    """The map's skill on ground its samples did not fit (audit finding STAT-01), and each
    held-out sample's prediction.

    The located samples are cut into square blocks of side ``block_m`` (:func:`_blocks`), and
    each block is held out in turn: the transform, its declustering and the variogram are
    fitted on the samples of the other blocks alone (:func:`_score_fit`, as the map fits them),
    and every measured sample of the block is predicted by the map's estimator, simple kriging
    of zero mean with each bound's interval variance. A held-out sample counts only where the
    training map would draw it, within ``reach_m`` of a training sample and at most the
    ``informed_relative_variance``; the rest are uncovered, as are those of a block whose
    training samples support no transform or variogram. With fewer than
    ``minimum_fold_samples`` covered the skill is not tested. Calibration: the standardised
    errors (the error over the predicted spread of a new sample, kriging and nugget variance
    together) and the share of covered samples inside the map's P10-P90 band, 0.8 where the
    spread is right. A simpler baseline, the nearest measured training sample's score, is
    scored on the same covered samples (``baseline``), which the held-out gate requires the map
    to beat. Returns the record and the per-sample table (``sample``, ``block``, ``covered``,
    ``observed``, ``predicted``, ``spread``, ``nearest``), observed and predicted in each
    fold's own scores."""

    points = np.asarray(points, dtype=float)
    groups = np.full(len(points), -1)
    groups[located] = _blocks(points[located], block_m)
    blocks = int(groups.max()) + 1
    rows: list[dict[str, Any]] = []
    fitted = 0
    for block in range(blocks):
        held = measured & (groups == block)
        train = located & (groups != block)
        trained = measured & train
        if not held.any():
            continue
        prediction = None
        if trained.sum() >= settings.minimum_measured and len(np.unique(lower[trained])) >= 2:
            fit = _score_fit(points, train, lower, upper, trained, settings)
            xy = points[fit.usable]
            is_measured = trained[fit.usable]
            _, model, _ = _fit(xy[is_measured], fit.scores[is_measured], settings, total=1.0)
            if model is not None:
                fitted += 1
                targets = points[held]
                result = krige(
                    xy,
                    fit.scores,
                    targets,
                    model,
                    ordinary=False,
                    mean=0.0,
                    error_variance=fit.censor_variance,
                    batch=4000,
                )
                covered = _reach(xy, targets, settings.reach_m) & (
                    result.relative_variance <= settings.informed_relative_variance
                )
                prediction = (
                    covered,
                    fit.transform.forward(lower[held]),
                    result.estimate,
                    np.sqrt(result.variance + model.nugget),
                    _nearest_scores(xy[is_measured], fit.scores[is_measured], targets),
                )
        for position, sample in enumerate(np.flatnonzero(held)):
            row = {"sample": int(sample), "block": block, "covered": False}
            if prediction is not None:
                covered, observed, predicted, spread, nearest = prediction
                row.update(
                    covered=bool(covered[position]),
                    observed=float(observed[position]),
                    predicted=float(predicted[position]),
                    spread=float(spread[position]),
                    nearest=float(nearest[position]),
                )
            rows.append(row)
    table = pd.DataFrame(
        rows, columns=["sample", "block", "covered", "observed", "predicted", "spread", "nearest"]
    )
    scored = table[table.covered]
    record: dict[str, Any] = {
        "basis": FOLD_SKILL,
        "block_m": float(block_m),
        "blocks": blocks,
        "folds_fitted": fitted,
        "held_out": len(table),
        "covered": len(scored),
        "coverage": len(scored) / len(table) if len(table) else None,
        "blocks_scored": int(scored.block.nunique()),
        "minimum_held_out": settings.minimum_fold_samples,
    }
    if len(scored) < settings.minimum_fold_samples:
        record.update(
            status="untested",
            skill=None,
            reason=f"{len(scored)} held-out samples lie where their training map draws, fewer "
            f"than {settings.minimum_fold_samples}",
        )
        return record, table
    observed = scored.observed.to_numpy(float)
    error = observed - scored.predicted.to_numpy(float)
    standardised = error / scored.spread.to_numpy(float)
    square = float(np.sum(observed**2))
    nearest_error = observed - scored.nearest.to_numpy(float)
    record.update(
        status="tested",
        skill=1.0 - float(np.sum(error**2)) / square if square > 0 else None,
        baseline={
            "method": "nearest_training_sample",
            "skill": 1.0 - float(np.sum(nearest_error**2)) / square if square > 0 else None,
        },
        mean_squared_error=float(np.mean(error**2)),
        standardised_error_mean=float(np.mean(standardised)),
        standardised_error_mean_square=float(np.mean(standardised**2)),
        p10_p90_coverage=float(np.mean(np.abs(standardised) <= _P90_SCORE)),
    )
    return record, table


def _gradients(field_values: np.ndarray, xs: np.ndarray, ys: np.ndarray):
    # A difference across a blank neighbour is NaN, so only cells whose neighbours are mapped
    # carry a gradient and no direction is inferred across unsampled ground.
    gy, gx = np.gradient(field_values, ys, xs)
    return gx, gy


def proximal_highs(
    field_values: np.ndarray,
    xs: np.ndarray,
    ys: np.ndarray,
    *,
    top_share: float = 0.1,
    minimum_cells: int = 4,
) -> list[dict[str, Any]]:
    """The separate areas where a signed surface is in its highest ``top_share``, highest first.

    A zoned field can have several proximal centres, and one centroid of all its highest cells
    would fall between them, on ground that is not high at all. Each connected group of at least
    ``minimum_cells`` highest cells is therefore reported on its own: its centroid, its area, and
    where and how high its peak is.
    """

    from scipy import ndimage

    mapped = np.isfinite(field_values)
    if not mapped.any():
        return []
    level = float(np.quantile(field_values[mapped], 1.0 - top_share))
    # Where the top share's level is the lowest mapped value, every mapped cell would be "high":
    # the surface has no contrast there, and a peak or centroid drawn from it would be arbitrary.
    if level <= float(field_values[mapped].min()):
        return []
    labels, count = ndimage.label(mapped & (field_values >= level))
    grid_x, grid_y = np.meshgrid(xs, ys)
    cell_area = (
        float(abs((xs[1] - xs[0]) * (ys[1] - ys[0]))) if len(xs) > 1 and len(ys) > 1 else 0.0
    )
    highs: list[dict[str, Any]] = []
    for label in range(1, count + 1):
        member = labels == label
        cells = int(member.sum())
        if cells < minimum_cells:
            continue
        values = np.where(member, field_values, -np.inf)
        peak = np.unravel_index(int(np.argmax(values)), values.shape)
        highs.append(
            {
                "centroid": [float(grid_x[member].mean()), float(grid_y[member].mean())],
                "peak": [float(grid_x[peak]), float(grid_y[peak])],
                "peak_value": float(field_values[peak]),
                "cells": cells,
                "area_ha": cells * cell_area / 10_000.0,
            }
        )
    highs.sort(key=lambda item: -float(item["peak_value"]))
    for rank, item in enumerate(highs, start=1):
        item["rank"] = rank
    return highs


def proximal_vector(
    field_values: np.ndarray, xs: np.ndarray, ys: np.ndarray, *, top_share: float = 0.1
) -> dict[str, Any]:
    """Which way a signed surface rises on average, and its separate proximal highs.

    ``field_values`` is positive towards the proximal side (a signed score or the proximity
    index). The mean gradient over the mapped cells gives a compass azimuth; its consistency is
    the length of the mean gradient over the mean gradient length (one when every cell points
    the same way, near zero when directions cancel, as they do around several separate highs).
    A flat surface has neither, and a mean gradient that cancels exactly has no azimuth. The
    highs are :func:`proximal_highs`.
    """

    gx, gy = _gradients(field_values, xs, ys)
    ok = np.isfinite(gx) & np.isfinite(gy)
    mapped = np.isfinite(field_values)
    record: dict[str, Any] = {
        "mapped_cells": int(mapped.sum()),
        "gradient_cells": int(ok.sum()),
        "top_share": top_share,
        "highs": proximal_highs(field_values, xs, ys, top_share=top_share),
    }
    mean_x, mean_y = (float(gx[ok].mean()), float(gy[ok].mean())) if ok.any() else (0.0, 0.0)
    length = float(np.hypot(gx[ok], gy[ok]).mean()) if ok.any() else 0.0
    # No gradient anywhere (a flat surface) has no direction and no consistency to state. A
    # mean gradient that cancels to nothing (slopes facing each other) has no direction either:
    # atan2(0, 0) would report north. The tolerance is the arithmetic's, not a contrast level.
    if length <= 0.0:
        record.update(azimuth_deg=None, consistency=None)
        return record
    resultant = float(np.hypot(mean_x, mean_y))
    cancelled = resultant <= 1e-12 * length
    record.update(
        azimuth_deg=None
        if cancelled
        else round(math.degrees(math.atan2(mean_x, mean_y)) % 360.0, 1),
        consistency=0.0 if cancelled else resultant / length,
    )
    return record


def vector_lattice(
    field_values: np.ndarray, xs: np.ndarray, ys: np.ndarray, *, step: int
) -> pd.DataFrame:
    """Unit gradient directions of a signed surface on every ``step``-th mapped cell.

    The arrows point up the surface, towards the proximal side; ``strength`` is the gradient's
    length in surface units per metre, so faint arrows can be told from steep ones.
    """

    gx, gy = _gradients(field_values, xs, ys)
    rows = []
    for row in range(0, len(ys), step):
        for column in range(0, len(xs), step):
            dx, dy = gx[row, column], gy[row, column]
            strength = math.hypot(dx, dy) if np.isfinite(dx) and np.isfinite(dy) else math.nan
            if not strength > 0:
                continue
            rows.append(
                {
                    "easting": float(xs[column]),
                    "northing": float(ys[row]),
                    "dx": float(dx / strength),
                    "dy": float(dy / strength),
                    "strength": strength,
                    "azimuth_deg": round(math.degrees(math.atan2(dx, dy)) % 360.0, 1),
                }
            )
    return pd.DataFrame(
        rows, columns=["easting", "northing", "dx", "dy", "strength", "azimuth_deg"]
    )


def state_counts(bounds: Mapping[str, pd.DataFrame]) -> pd.DataFrame:
    """Per quantity: how many samples are measured, bounded, indeterminate or absent."""

    return pd.DataFrame(
        [{"quantity": name, **_counts(frame)} for name, frame in bounds.items()],
        columns=["quantity", *STATES],
    )
