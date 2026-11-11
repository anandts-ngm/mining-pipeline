"""What a deposit of each ranked type would be worth, drawn from published grade-tonnage models.

A deposit model's size and grades come from its USGS grade-tonnage models
(``grade_tonnage.GradeTonnageModel``), never from a geophysical body: the owner's rule is that no
tonnage is derived from geophysics. Each USGS model is drawn as the lognormal it was plotted
from, so a deposit drawn from it is as large and as rich as the well-explored deposits of its
type were. Tonnage and each grade are drawn independently, as the USGS simulators draw them.

- **Tonnage, and a grade every deposit reports**: a two-piece lognormal through the printed
  10th, 50th and 90th percentiles (one log standard deviation below the median, another above
  it), so the draws reproduce the three printed values exactly.
- **A by-product only some deposits report**: reported by the share of deposits that report it,
  else zero, as the USGS counts a grade a deposit does not report. A reported grade is drawn from
  the lognormal of the deposits that report it: Appendix B's log mean and standard deviation where
  Bulletin 1693 prints them (they are taken over those deposits), else the lognormal through the
  printed percentiles that lie above the zeros, each moved to its rank among the reporting
  deposits. A grade that leaves fewer than two such percentiles and no statistics is not drawn,
  and the value it would add is left out (recorded with the reason).
- **Truncation**: no draw passes its quantity's ceiling (``grade_tonnage.Ceiling``), the largest
  recorded deposit of the model where the source gives it, else the declared percentile of the
  fitted distribution. A draw beyond it is redrawn from the fitted distribution below it, not
  clipped to it, so the draws follow the fitted distribution truncated at the ceiling and none
  piles up at the largest deposit. Tonnage and grades stay independent.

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
rock unit) is worth nothing; a type whose grade and tonnage the library does not model
(intrusion-related gold, or a model not yet transcribed) is counted as worth nothing in the value
and reported apart (``weight_not_valued``), so the value is a lower bound by that share. The
probability of being economic is given as the bounds that share leaves; it is computed over the
relative weights, so it holds only as far as the drafted likelihoods and the priors do.
"""

from __future__ import annotations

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


def _truncated(z: np.ndarray, ceiling: float, rng: np.random.Generator) -> tuple[np.ndarray, int]:
    """``z`` with every value above ``ceiling`` redrawn from the standard normal below it, by
    its inverse distribution function. The draws within the ceiling are kept as they are and the
    redraws come from a generator of their own, so truncating changes no other draw; together
    they are the standard normal truncated at the ceiling."""

    beyond = z > ceiling
    count = int(beyond.sum())
    if not count:
        return z, 0
    top = _NORMAL.cdf(ceiling)
    levels = (1.0 - rng.random(count)) * top
    z = z.copy()
    z[beyond] = [_NORMAL.inv_cdf(float(level)) for level in levels]
    return z, count


def _reporting_lognormal(
    grade: Distribution, share: float
) -> tuple[float, float, str] | tuple[None, None, str]:
    """The log10 mean and standard deviation of a by-product among the deposits reporting it."""

    statistics = grade.statistics
    if statistics is not None and statistics["scale"] == "log10" and statistics["sd"]:
        return float(statistics["mean"]), float(statistics["sd"]), "Appendix B log statistics"
    points = []
    for name, level in _LEVELS.items():
        value = grade.percentiles.get(name)
        rank = (level - (1.0 - share)) / share
        if value is not None and value > 0 and 0.0 < rank < 1.0:
            points.append((_NORMAL.inv_cdf(rank), math.log10(value)))
    if len(points) < 2:
        return None, None, "fewer than two printed percentiles above the zeros and no statistics"
    z = np.array([p[0] for p in points])
    y = np.array([p[1] for p in points])
    sd, mean = np.polyfit(z, y, 1)
    if sd <= 0:
        return None, None, "the printed percentiles above the zeros do not rise"
    return float(mean), float(sd), "lognormal through the percentiles above the zeros"


def draw_deposits(model: GradeTonnageModel, count: int, seed: int) -> DepositDraws:
    """``count`` deposits of ``model``. The generator is seeded from ``seed`` and the model's
    key, so a model's draws do not depend on which other models are drawn beside it. Each
    quantity is truncated at its ceiling (``_truncated``), whose redraws have a generator of
    their own seeded also from the quantity's name."""

    key = zlib.crc32(model.key.encode("utf-8"))
    rng = np.random.default_rng([seed, key])

    def bounded(name: str, z: np.ndarray, ceiling: Ceiling, z_of) -> tuple[np.ndarray, str]:
        top, how = _ceiling_z(ceiling, z_of)
        redraws = np.random.default_rng([seed, key, zlib.crc32(name.encode("utf-8"))])
        z, count = _truncated(z, top, redraws)
        return z, f"{how}; {count} of {len(z)} draws redrawn below it"

    tonnage = model.tonnage
    z, truncated = bounded(
        "tonnage",
        rng.standard_normal(count),
        tonnage.ceiling,
        lambda value: _two_piece_z(tonnage.percentiles, value),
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
            )
            grades[commodity] = _two_piece(grade.percentiles, z)
            drawn_as[commodity] = (
                f"two-piece lognormal through the printed percentiles, {truncated}"
            )
            continue
        mean, sd, how = _reporting_lognormal(grade, share)
        if mean is None or sd is None:
            not_drawn[commodity] = how
            continue
        z, truncated = bounded(
            commodity,
            z,
            grade.ceiling,
            lambda value, mean=mean, sd=sd: (math.log10(value) - mean) / sd,
        )
        grades[commodity] = np.where(reported, 10 ** (mean + sd * z), 0.0)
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
    the reason none values it: the library's ``no_model`` entry, or, for a type whose published
    model the library has not transcribed (it names neither), the type's own basis.

    A type naming models is checked as ``grade_tonnage.hypothesis_models`` checks it."""

    found: dict[str, tuple[tuple[GradeTonnageModel, ...], str]] = {}
    for key, item in hypotheses.items():
        block = item.get("grade_tonnage")
        if not isinstance(block, Mapping):
            raise ValueError(f"hypothesis {key} maps to no grade-tonnage model")
        if block.get("models"):
            models = hypothesis_models({key: item}, library)[key]
            found[key] = (models, str(block["basis"]))
            continue
        reason = block.get("no_model")
        if reason is not None:
            if reason not in library.no_model:
                raise ValueError(f"hypothesis {key} names no_model {reason!r}, which is not held")
            found[key] = ((), str(library.no_model[reason]["reason"]))
        else:
            found[key] = ((), str(block.get("basis") or "no grade-tonnage model is named"))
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
    """The go/no-go rule (``mine_economics.GoRule``): a target is a go where its after-tax net
    present value is positive with at least ``minimum_probability`` (counting the types not valued
    as uneconomic) and its conditional value averages at least ``minimum_value_usd``; a no-go
    where it is not, unless the types not valued hold at least ``minimum_probability`` of its
    relative weight, when it is undecided."""

    minimum_probability: float
    minimum_value_usd: float

    def is_go(self, p_economic_low, value_mean_usd):
        """Whether the rule says go, for one target or for arrays of them."""

        return (np.asarray(p_economic_low) >= self.minimum_probability) & (
            np.asarray(value_mean_usd) >= self.minimum_value_usd
        )

    def __call__(self, row: Mapping[str, float]) -> str:
        if self.is_go(row["p_economic_low"], row["value_mean_usd"]):
            return "go"
        if row["weight_not_valued"] >= self.minimum_probability:
            return "undecided"
        return "no-go"
