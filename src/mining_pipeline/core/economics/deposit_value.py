"""What a deposit of each ranked type would be worth, drawn from published grade-tonnage models.

A deposit model's size and grades come from its USGS grade-tonnage models
(``grade_tonnage.GradeTonnageModel``), never from a geophysical body: the owner's rule is that no
tonnage is derived from geophysics. Each USGS model is drawn as the lognormal it was plotted
from, so a deposit drawn from it is as large and as rich as the well-explored deposits of its
type were. Tonnage and each grade are drawn independently, as the USGS simulators draw them.

- **Tonnage, and a grade every deposit reports**: a two-piece lognormal through the printed
  10th, 50th and 90th percentiles (one log standard deviation below the median, another above
  it), so the draws reproduce every printed value that lies below the quantity's ceiling.
- **A by-product only some deposits report**: reported by the share of deposits that report it,
  else zero, as the USGS counts a grade a deposit does not report. A reported grade is drawn from
  the lognormal of the deposits that report it: Appendix B's log mean and standard deviation where
  Bulletin 1693 prints them (they are taken over those deposits), else the lognormal through the
  printed percentiles that lie above the zeros, each moved to its rank among the reporting
  deposits, two-piece where three lie above them (a copper grade nearly every deposit reports),
  so that each is met. A grade that leaves fewer than two such percentiles and no statistics is
  not drawn, and the value it would add is left out (recorded with the reason).
- **Truncation**: no draw passes its quantity's ceiling (``grade_tonnage.Ceiling``), the largest
  recorded deposit of the model where the source gives it, else the declared percentile of the
  fitted distribution. A draw beyond it is drawn again from the top of the fitted distribution
  only: between the highest printed percentile that lies below the ceiling and the ceiling. It
  is neither clipped to the ceiling, which would pile draws at the largest deposit, nor redrawn
  from the whole distribution below it, which would move every percentile under the printed
  one. So the share of deposits the source prints above a percentile stays above it, and every
  printed percentile below the ceiling is reproduced. Tonnage and grades stay independent.

A deposit model with several USGS models (Zn-Pb and Fe skarn for the Fe-Zn skarn, say) draws each
equally often: the catalogue keeps them as readings it cannot tell apart. Each draw is valued as
a mine (``cash_flow``) by the declared economic inputs (``mine_economics``): its production rate
and life from its tonnage, its initial capital from that rate, and its pre-tax and after-tax net
present value at the decision, the declared lead time before construction starts. A deposit
whose after-tax value is not positive
would not be built, so it is worth nothing: a draw's value is its after-tax net present value
where that is positive and zero otherwise, and it is economic where it is positive.

A target's value mixes the types of its deposit-hypotheses ranking by their relative weights:
the run's posterior under the catalogue's drafted likelihoods and the licence's priors, which
ranks explanations and is not a probability of discovery. A type with no commodities (a barren
rock unit) is worth nothing; a type for which no grade-tonnage model is published (the
library's ``no_model`` entry, as for intrusion-related gold) is counted as worth nothing in the
value and reported apart (``weight_not_valued``), so the value is a lower bound by that share. The
probability of being economic is given as the bounds that share leaves; it is computed over the
relative weights, so it holds only as far as the drafted likelihoods and the priors do.
"""

from __future__ import annotations

import itertools
import math
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from statistics import NormalDist
from typing import Any

import numpy as np

from mining_pipeline.core.economics.cash_flow import Projects, value_projects
from mining_pipeline.core.economics.grade_tonnage import (
    PERCENTILES,
    Ceiling,
    Distribution,
    GradeTonnageLibrary,
    GradeTonnageModel,
    hypothesis_models,
)
from mining_pipeline.core.economics.mine_economics import MineEconomics

__all__ = [
    "Decision",
    "DepositDraws",
    "TypeValue",
    "draw_deposits",
    "target_value",
    "type_models",
    "value_type",
]

_NORMAL = NormalDist()
_LEVELS = {"p10": 0.1, "p50": 0.5, "p90": 0.9}
#: The standard normal value of each printed percentile of a quantity every deposit reports.
_PRINTED_Z = {name: _NORMAL.inv_cdf(level) for name, level in _LEVELS.items()}
#: The quantiles every value is reported at.
QUANTILES = (0.1, 0.5, 0.9)


@dataclass(frozen=True)
class DepositDraws:
    """Draws of one USGS model: tonnage in Mt, each grade in its unit (zero where a draw does not
    report it), how each was drawn, and the grades that could not be drawn with the reason."""

    model: str
    tonnage_mt: np.ndarray
    grades: dict[str, np.ndarray]
    units: dict[str, str]
    drawn_as: dict[str, str]
    not_drawn: dict[str, str]


def _two_piece(percentiles: Mapping[str, float | None], z: np.ndarray) -> np.ndarray:
    low, middle, high = (math.log10(float(percentiles[name] or 0.0)) for name in PERCENTILES)
    spread = np.where(
        z < 0, (middle - low) / _NORMAL.inv_cdf(0.9), (high - middle) / _NORMAL.inv_cdf(0.9)
    )
    return 10 ** (middle + z * spread)


def _two_piece_z(percentiles: Mapping[str, float | None], value: float) -> float:
    """The standard normal value ``_two_piece`` maps to ``value`` (at or above the median)."""

    middle, high = (math.log10(float(percentiles[name] or 0.0)) for name in ("p50", "p90"))
    return (math.log10(value) - middle) / ((high - middle) / _NORMAL.inv_cdf(0.9))


def _ceiling_z(ceiling: Ceiling, z_of: Callable[[float], float]) -> tuple[float, str]:
    """The standard normal value a quantity's draws are truncated at, and how it was set:
    the largest recorded deposit mapped through the fitted distribution (``z_of``), else the
    declared percentile."""

    if ceiling.maximum is not None:
        return z_of(
            ceiling.maximum
        ), f"truncated at the largest recorded deposit ({ceiling.source})"
    percentile = float(ceiling.percentile or 0.0)
    return _NORMAL.inv_cdf(percentile), f"truncated at {ceiling.source}"


def _redrawn_from(printed: Mapping[str, float], ceiling: float) -> tuple[float, str]:
    """Where the redraws of a quantity truncated at ``ceiling`` start, and that in words.

    ``printed`` gives the standard normal value of each printed percentile. The redraws start at
    the highest one below the ceiling, so that percentile and every one under it stay where the
    source prints them; where none lies below the ceiling they come from the whole distribution
    below it."""

    below = {name: z for name, z in printed.items() if z < ceiling}
    if not below:
        return -math.inf, "anywhere below the ceiling"
    name = max(below, key=below.__getitem__)
    return below[name], (
        f"between the printed {name.removeprefix('p')}th percentile and the ceiling"
    )


def _truncated(
    z: np.ndarray, floor: float, ceiling: float, rng: np.random.Generator
) -> tuple[np.ndarray, int]:
    """``z`` with every value above ``ceiling`` redrawn from the standard normal between
    ``floor`` and ``ceiling``, by its inverse distribution function. The draws within the
    ceiling are kept as they are and the redraws come from a generator of their own, so
    truncating changes no other draw, and the share of draws at or below ``floor`` stays what
    the standard normal gives it."""

    beyond = z > ceiling
    count = int(beyond.sum())
    if not count:
        return z, 0
    bottom, top = _NORMAL.cdf(floor), _NORMAL.cdf(ceiling)
    # random() never returns 1, so a level never reaches ``bottom``, whose normal value is
    # minus infinity when the redraws span the whole distribution.
    levels = top - rng.random(count) * (top - bottom)
    z = z.copy()
    z[beyond] = [_NORMAL.inv_cdf(float(level)) for level in levels]
    return z, count


def _reporting_percentiles(grade: Distribution, share: float) -> dict[str, tuple[float, float]]:
    """Each printed percentile of a by-product that lies above the zeros of the deposits not
    reporting it: the standard normal value of its rank among the deposits that do report it
    (``share`` of all), and the log10 of its grade."""

    found = {}
    for name, level in _LEVELS.items():
        value = grade.percentiles.get(name)
        rank = (level - (1.0 - share)) / share
        if value is not None and value > 0 and 0.0 < rank < 1.0:
            found[name] = (_NORMAL.inv_cdf(rank), math.log10(value))
    return found


@dataclass(frozen=True)
class _ReportingCurve:
    """The log10 grade of a deposit reporting a by-product against its standard normal value:
    straight through two knots, or bent at the middle one of three so that each printed
    percentile is met, each end carried on by its own slope."""

    z: tuple[float, ...]
    log10: tuple[float, ...]

    @staticmethod
    def _bent(x: np.ndarray, knots_x: np.ndarray, knots_y: np.ndarray) -> np.ndarray:
        low = (knots_y[1] - knots_y[0]) / (knots_x[1] - knots_x[0])
        high = (knots_y[-1] - knots_y[-2]) / (knots_x[-1] - knots_x[-2])
        inside = np.interp(x, knots_x, knots_y)
        below = knots_y[0] + (x - knots_x[0]) * low
        above = knots_y[-1] + (x - knots_x[-1]) * high
        return np.where(x < knots_x[0], below, np.where(x > knots_x[-1], above, inside))

    def grade(self, z: np.ndarray) -> np.ndarray:
        return 10 ** self._bent(z, np.array(self.z), np.array(self.log10))

    def z_of(self, value: float) -> float:
        return float(
            self._bent(np.array(math.log10(value)), np.array(self.log10), np.array(self.z))
        )


def _reporting_curve(grade: Distribution, share: float) -> tuple[_ReportingCurve | None, str]:
    """How a by-product's grade is spread among the deposits reporting it."""

    statistics = grade.statistics
    if statistics is not None and statistics["scale"] == "log10" and statistics["sd"]:
        mean, sd = float(statistics["mean"]), float(statistics["sd"])
        return _ReportingCurve((-1.0, 1.0), (mean - sd, mean + sd)), "Appendix B log statistics"
    points = sorted(_reporting_percentiles(grade, share).values())
    if len(points) < 2:
        return None, "fewer than two printed percentiles above the zeros and no statistics"
    z, log10 = zip(*points, strict=True)
    if any(high <= low for low, high in itertools.pairwise(log10)):
        return None, "the printed percentiles above the zeros do not rise"
    how = "lognormal" if len(points) == 2 else "two-piece lognormal"
    return _ReportingCurve(z, log10), f"{how} through the percentiles above the zeros"


def draw_deposits(model: GradeTonnageModel, count: int, seed: int) -> DepositDraws:
    """``count`` deposits of ``model``. The generator is seeded from ``seed`` and the model's
    key, so a model's draws do not depend on which other models are drawn beside it. Each
    quantity is truncated at its ceiling: a draw beyond it is drawn again between the highest
    printed percentile below the ceiling and the ceiling (``_redrawn_from``, ``_truncated``),
    by a generator of its own seeded also from the quantity's name."""

    key = zlib.crc32(model.key.encode("utf-8"))
    rng = np.random.default_rng([seed, key])

    def bounded(
        name: str, z: np.ndarray, ceiling: Ceiling, z_of, printed: Mapping[str, float]
    ) -> tuple[np.ndarray, str]:
        top, how = _ceiling_z(ceiling, z_of)
        floor, where = _redrawn_from(printed, top)
        redraws = np.random.default_rng([seed, key, zlib.crc32(name.encode("utf-8"))])
        z, count = _truncated(z, floor, top, redraws)
        return z, f"{how}; {count} of {len(z)} draws redrawn {where}"

    tonnage = model.tonnage
    z, truncated = bounded(
        "tonnage",
        rng.standard_normal(count),
        tonnage.ceiling,
        lambda value: _two_piece_z(tonnage.percentiles, value),
        _PRINTED_Z,
    )
    drawn_as = {"tonnage": f"two-piece lognormal through the printed percentiles, {truncated}"}
    tonnage_mt = _two_piece(tonnage.percentiles, z)
    grades, units, not_drawn = {}, {}, {}
    for commodity, grade in model.grades.items():
        units[commodity] = grade.unit
        share = model.share_reporting(commodity)
        z = rng.standard_normal(count)
        reported = rng.random(count) < share
        percentiles = [grade.percentiles.get(name) for name in PERCENTILES]
        if share >= 1.0 and all(value is not None and value > 0 for value in percentiles):
            z, truncated = bounded(
                commodity,
                z,
                grade.ceiling,
                lambda value, grade=grade: _two_piece_z(grade.percentiles, value),
                _PRINTED_Z,
            )
            grades[commodity] = _two_piece(grade.percentiles, z)
            drawn_as[commodity] = (
                f"two-piece lognormal through the printed percentiles, {truncated}"
            )
            continue
        curve, how = _reporting_curve(grade, share)
        if curve is None:
            not_drawn[commodity] = how
            continue
        z, truncated = bounded(
            commodity,
            z,
            grade.ceiling,
            curve.z_of,
            {name: rank for name, (rank, _) in _reporting_percentiles(grade, share).items()},
        )
        grades[commodity] = np.where(reported, curve.grade(z), 0.0)
        drawn_as[commodity] = f"reported by {100 * share:.0f} % of deposits; {how}, {truncated}"
    return DepositDraws(model.key, tonnage_mt, grades, units, drawn_as, not_drawn)


def _quantiles(name: str, values: np.ndarray) -> dict[str, float]:
    return {
        f"{name}_p{int(100 * q)}_usd": float(v)
        for q, v in zip(QUANTILES, np.quantile(values, QUANTILES), strict=True)
    }


def _median(values: np.ndarray, where: np.ndarray) -> float:
    return float(np.median(values[where])) if where.any() else math.nan


@dataclass(frozen=True)
class TypeValue:
    """A deposit type's draws valued by each mining method: the value of every draw in USD (its
    after-tax net present value where positive, zero where the deposit would not be built),
    whether it is economic, the mine behind it (``projects``) and the per-tonne figures; the
    grade-tonnage model each draw came from, its grades, and how each model's tonnage and
    grades were drawn and truncated (``drawn_as``)."""

    model: str
    sources: tuple[str, ...]
    value_usd: dict[str, np.ndarray]
    economic: dict[str, np.ndarray]
    margin_per_t: dict[str, np.ndarray]
    net_per_t: np.ndarray
    tonnage_mt: np.ndarray
    projects: dict[str, Projects]
    drawn_from: np.ndarray
    grades: dict[str, np.ndarray]
    drawn_as: dict[str, dict[str, str]]
    notes: list[str] = field(default_factory=list)

    def summary(self, method: str) -> dict[str, float]:
        value = self.value_usd[method]
        paying = self.economic[method]
        mine = self.projects[method]
        return {
            "p_economic": float(paying.mean()),
            **_quantiles("value", value),
            "value_mean_usd": float(value.mean()),
            "npv_pre_tax_mean_usd": float(mine.npv_pre_tax_usd.mean()),
            **_quantiles("npv_pre_tax", mine.npv_pre_tax_usd),
            "npv_after_tax_mean_usd": float(mine.npv_after_tax_usd.mean()),
            **_quantiles("npv_after_tax", mine.npv_after_tax_usd),
            "p_pre_tax_positive": float((mine.npv_pre_tax_usd > 0).mean()),
            "rate_p50_mtpa": float(np.median(mine.rate_tpy)) / 1e6,
            "life_p50_years": float(np.median(mine.life_years)),
            "initial_capital_p50_usd": float(np.median(mine.initial_capital_usd)),
            "irr_after_tax_p50_economic": _median(mine.irr_after_tax, paying),
            "net_per_t_p50_usd": float(np.median(self.net_per_t)),
            "margin_per_t_p50_usd": float(np.median(self.margin_per_t[method])),
            "tonnage_p50_mt": float(np.median(self.tonnage_mt)),
            "tonnage_p50_economic_mt": _median(self.tonnage_mt, paying),
        }

    def draws(self, method: str) -> dict[str, np.ndarray]:
        """Every draw of ``method`` as columns: where it came from, its tonnage and grades, and
        its mine."""

        mine = self.projects[method]
        return {
            "grade_tonnage_model": self.drawn_from,
            "tonnage_mt": self.tonnage_mt,
            **{f"grade_{commodity}": grade for commodity, grade in self.grades.items()},
            "net_per_t_usd": self.net_per_t,
            "margin_per_t_usd": self.margin_per_t[method],
            "rate_mtpa": mine.rate_tpy / 1e6,
            "life_years": mine.life_years,
            "initial_capital_usd": mine.initial_capital_usd,
            "operating_cash_flow_usd_per_year": mine.operating_cash_flow_usd,
            "income_tax_usd_per_year": mine.income_tax_usd,
            "closure_usd": mine.closure_usd,
            "npv_pre_tax_usd": mine.npv_pre_tax_usd,
            "npv_after_tax_usd": mine.npv_after_tax_usd,
            "npv_after_tax_at_construction_usd": mine.npv_after_tax_at_construction_usd,
            "irr_pre_tax": mine.irr_pre_tax,
            "irr_after_tax": mine.irr_after_tax,
            "value_usd": self.value_usd[method],
        }


def type_models(
    hypotheses: Mapping[str, Mapping[str, Any]], library: GradeTonnageLibrary
) -> dict[str, tuple[tuple[GradeTonnageModel, ...], str]]:
    """Each deposit type's grade-tonnage models with the basis of that mapping, or no models with
    the reason the library's ``no_model`` entry gives for none, each type checked as
    ``grade_tonnage.hypothesis_models`` checks it."""

    found: dict[str, tuple[tuple[GradeTonnageModel, ...], str]] = {}
    for key, models in hypothesis_models(hypotheses, library).items():
        block = hypotheses[key]["grade_tonnage"]
        reason = block["basis"] if models else library.no_model[block["no_model"]]["reason"]
        found[key] = (models, str(reason))
    return found


def value_type(
    key: str,
    models: Sequence[GradeTonnageModel],
    economics: MineEconomics,
    *,
    count: int,
    seed: int,
) -> TypeValue:
    """Value ``count`` draws of each of ``models`` (the deposit type ``key``'s grade-tonnage
    models), pooled with equal weight, by each mining method the type may be mined by: each draw
    as a mine (``cash_flow.value_projects``), worth its after-tax net present value where that
    is positive and nothing otherwise."""

    if not models:
        raise ValueError(f"{key} has no grade-tonnage model to value")
    nets, tonnages, notes, drawn_from, grades = [], [], [], [], []
    drawn_as: dict[str, dict[str, str]] = {}
    for model in models:
        draws = draw_deposits(model, count, seed)
        drawn_as[model.key] = dict(draws.drawn_as)
        economics.require(key, draws.units)
        recovered = {
            c: grade
            for c, grade in draws.grades.items()
            if economics.deposit_models[key].recoveries[c].value > 0
        }
        if not recovered:
            notes.append(
                f"{model.key}: {key} recovers none of its commodities, so its draws are worth "
                "nothing"
            )
        net = economics.net_per_tonne(key, recovered, draws.units)
        nets.append(net if len(net) else np.zeros(count))
        tonnages.append(draws.tonnage_mt)
        drawn_from.append(np.full(count, model.key, dtype=object))
        grades.append(draws.grades)
        notes += [
            f"{model.key} {commodity} not valued: {why}"
            for commodity, why in draws.not_drawn.items()
            if economics.deposit_models[key].recoveries[commodity].value > 0
        ]
    net = np.concatenate(nets)
    tonnage = np.concatenate(tonnages)
    commodities = list(dict.fromkeys(c for drawn in grades for c in drawn))
    pooled = {
        c: np.concatenate([drawn.get(c, np.full(count, np.nan)) for drawn in grades])
        for c in commodities
    }
    margins, values, paying, projects = {}, {}, {}, {}
    for method in economics.methods_of(key):
        margins[method] = net - economics.cost_per_tonne(key, method)
        mine = value_projects(economics, key, method, tonnage * 1e6, net)
        projects[method] = mine
        paying[method] = mine.npv_after_tax_usd > 0
        values[method] = np.where(paying[method], mine.npv_after_tax_usd, 0.0)
    return TypeValue(
        model=key,
        sources=tuple(m.key for m in models),
        value_usd=values,
        economic=paying,
        margin_per_t=margins,
        net_per_t=net,
        tonnage_mt=tonnage,
        projects=projects,
        drawn_from=np.concatenate(drawn_from),
        grades=pooled,
        drawn_as=drawn_as,
        notes=notes,
    )


def _weighted_quantiles(
    values: np.ndarray, weights: np.ndarray, quantiles: Sequence[float]
) -> list[float]:
    order = np.argsort(values, kind="stable")
    cumulative = np.cumsum(weights[order])
    cumulative /= cumulative[-1]
    return [float(values[order][np.searchsorted(cumulative, q)]) for q in quantiles]


def target_value(
    weights: Mapping[str, float],
    types: Mapping[str, TypeValue],
    worthless: set[str],
    method_of: Callable[[str], str],
) -> dict[str, float]:
    """A target's value over its ranked types: ``weights`` its relative weight per type (the
    deposit-hypotheses run's posterior), ``types`` the valued types, ``worthless`` the types that
    hold no deposit, and ``method_of`` the mining method of each valued type at this target."""

    valued = {key: p for key, p in weights.items() if key in types}
    zero = sum(p for key, p in weights.items() if key in worthless)
    not_valued = sum(p for key, p in weights.items() if key not in types and key not in worthless)
    economic = sum(
        p * float(types[key].economic[method_of(key)].mean()) for key, p in valued.items()
    )
    values, masses = [np.zeros(1)], [np.array([zero + not_valued])]
    for key, p in valued.items():
        drawn = types[key].value_usd[method_of(key)]
        values.append(drawn)
        masses.append(np.full(len(drawn), p / len(drawn)))
    pooled, pooled_weights = np.concatenate(values), np.concatenate(masses)
    quantiles = (
        _weighted_quantiles(pooled, pooled_weights, QUANTILES)
        if pooled_weights.sum() > 0
        else [0.0] * len(QUANTILES)
    )
    return {
        "weight_valued": float(sum(valued.values())),
        "weight_worthless": float(zero),
        "weight_not_valued": float(not_valued),
        "p_economic_low": float(economic),
        "p_economic_high": float(economic + not_valued),
        "value_mean_usd": float(
            sum(p * float(types[key].value_usd[method_of(key)].mean()) for key, p in valued.items())
        ),
        **{
            f"value_p{int(100 * q)}_usd": value
            for q, value in zip(QUANTILES, quantiles, strict=True)
        },
    }


@dataclass(frozen=True)
class Decision:
    """The go/no-go rule (``mine_economics.GoRule``) on a target's lower P(economic) (the types
    not valued counted as uneconomic) and its mean conditional value, in three states:

    - **go** (a target for drilling a resource): P(economic) at least the go floor, the resource
      floor plus its margin, and a mean of at least ``minimum_value_usd``;
    - **undecided** (explored further, not drilled for a resource): P(economic) in the
      exploration band, from ``exploration_floor`` up to the go floor; or at least the go floor
      with a mean below the minimum; or below the exploration floor while the types not valued
      hold at least that share of the relative weight, so valuing them could lift it;
    - **no-go**: anything else."""

    resource_floor: float
    margin: float
    exploration_floor: float
    minimum_value_usd: float

    @property
    def go_floor(self) -> float:
        return self.resource_floor + self.margin

    def is_go(self, p_economic_low, value_mean_usd):
        """Whether the rule says go, for one target or for arrays of them."""

        return (np.asarray(p_economic_low) >= self.go_floor) & (
            np.asarray(value_mean_usd) >= self.minimum_value_usd
        )

    def judge(self, row: Mapping[str, float]) -> tuple[str, str]:
        """The decision on one target and the condition that decided it."""

        low = row["p_economic_low"]
        go, explore = f"{self.go_floor:g}", f"{self.exploration_floor:g}"
        if low >= self.go_floor:
            if row["value_mean_usd"] >= self.minimum_value_usd:
                return "go", f"P(economic) at or above the go floor {go}, mean at least the minimum"
            return "undecided", f"P(economic) at or above the go floor {go}, mean below the minimum"
        if low >= self.exploration_floor:
            return "undecided", f"P(economic) in the exploration band, {explore} to below {go}"
        if row["weight_not_valued"] >= self.exploration_floor:
            return "undecided", (
                f"P(economic) below the exploration floor {explore}, but the types not valued "
                "hold at least that share of the relative weight"
            )
        return "no-go", f"P(economic) below the exploration floor {explore}"

    def __call__(self, row: Mapping[str, float]) -> str:
        return self.judge(row)[0]

    def describe(self) -> dict[str, Any]:
        """The go floor, the exploration band (from its lower end up to, not including, the go
        floor) and each decision with the condition it is given on, in words."""

        go, explore = f"{self.go_floor:g}", f"{self.exploration_floor:g}"
        minimum = f"USD {self.minimum_value_usd / 1e6:,.0f} M"
        return {
            "go_floor": self.go_floor,
            "exploration_band": [self.exploration_floor, self.go_floor],
            "states": {
                "go": f"P(economic) at least {go} (the resource floor {self.resource_floor:g} "
                f"plus a margin of {self.margin:g}) and a mean conditional value of at least "
                f"{minimum}: a target for drilling a resource",
                "undecided": f"P(economic) in the exploration band, at least {explore} and "
                f"below {go}; or at least {go} with a mean below {minimum}; or below {explore} "
                f"while the types not valued hold at least {explore} of the relative weight: "
                "explored further, not drilled for a resource",
                "no-go": f"P(economic) below {explore}, the types not valued holding less than "
                f"{explore} of the relative weight",
            },
        }
