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

A deposit model with several USGS models (Zn-Pb and Fe skarn for the Fe-Zn skarn, say) draws each
equally often: the catalogue keeps them as readings it cannot tell apart. Each draw is valued by
the declared mine model (``mine_economics``); a draw whose ore does not pay its mining and
processing is not mined and is worth nothing, so a value is never negative.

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

from mining_pipeline.core.economics.grade_tonnage import (
    PERCENTILES,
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
    key, so a model's draws do not depend on which other models are drawn beside it."""

    rng = np.random.default_rng([seed, zlib.crc32(model.key.encode("utf-8"))])
    tonnage = _two_piece(model.tonnage.percentiles, rng.standard_normal(count))
    grades, units, drawn_as, not_drawn = {}, {}, {}, {}
    for commodity, grade in model.grades.items():
        units[commodity] = grade.unit
        share = model.share_reporting(commodity)
        z = rng.standard_normal(count)
        reported = rng.random(count) < share
        percentiles = [grade.percentiles.get(name) for name in PERCENTILES]
        if share >= 1.0 and all(value is not None and value > 0 for value in percentiles):
            grades[commodity] = _two_piece(grade.percentiles, z)
            drawn_as[commodity] = "two-piece lognormal through the printed percentiles"
            continue
        mean, sd, how = _reporting_lognormal(grade, share)
        if mean is None or sd is None:
            not_drawn[commodity] = how
            continue
        grades[commodity] = np.where(reported, 10 ** (mean + sd * z), 0.0)
        drawn_as[commodity] = f"reported by {100 * share:.0f} % of deposits; {how}"
    return DepositDraws(model.key, tonnage, grades, units, drawn_as, not_drawn)


@dataclass(frozen=True)
class TypeValue:
    """A deposit type's draws valued by each mining method: the value of every draw in USD
    (zero where uneconomic), whether it pays, and the per-tonne figures behind it."""

    model: str
    sources: tuple[str, ...]
    value_usd: dict[str, np.ndarray]
    economic: dict[str, np.ndarray]
    margin_per_t: dict[str, np.ndarray]
    net_per_t: np.ndarray
    tonnage_mt: np.ndarray
    notes: list[str] = field(default_factory=list)

    def summary(self, method: str) -> dict[str, float]:
        value = self.value_usd[method]
        paying = self.economic[method]
        return {
            "p_economic": float(paying.mean()),
            **{
                f"value_p{int(100 * q)}_usd": float(v)
                for q, v in zip(QUANTILES, np.quantile(value, QUANTILES), strict=True)
            },
            "value_mean_usd": float(value.mean()),
            "net_per_t_p50_usd": float(np.median(self.net_per_t)),
            "margin_per_t_p50_usd": float(np.median(self.margin_per_t[method])),
            "tonnage_p50_mt": float(np.median(self.tonnage_mt)),
            "tonnage_p50_economic_mt": float(np.median(self.tonnage_mt[paying]))
            if paying.any()
            else math.nan,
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
    models), pooled with equal weight, by each mining method the type may be mined by."""

    if not models:
        raise ValueError(f"{key} has no grade-tonnage model to value")
    nets, tonnages, notes = [], [], []
    for model in models:
        draws = draw_deposits(model, count, seed)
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
        notes += [
            f"{model.key} {commodity} not valued: {why}"
            for commodity, why in draws.not_drawn.items()
            if economics.deposit_models[key].recoveries[commodity].value > 0
        ]
    net = np.concatenate(nets)
    tonnage = np.concatenate(tonnages)
    margins, values, paying = {}, {}, {}
    for method in economics.methods_of(key):
        margin = net - economics.cost_per_tonne(key, method)
        margins[method] = margin
        paying[method] = margin > 0
        values[method] = np.where(margin > 0, margin * tonnage * 1e6, 0.0)
    return TypeValue(
        key, tuple(m.key for m in models), values, paying, margins, net, tonnage, notes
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
    """The go/no-go rule: a target is a go where it is economic with at least
    ``minimum_probability`` (counting the types not valued as uneconomic) and its conditional
    value averages at least ``minimum_value_usd``; a no-go where it is not, unless the types not
    valued hold at least ``minimum_probability`` of its relative weight, when it is undecided."""

    minimum_probability: float
    minimum_value_usd: float

    def __call__(self, row: Mapping[str, float]) -> str:
        if (
            row["p_economic_low"] >= self.minimum_probability
            and row["value_mean_usd"] >= self.minimum_value_usd
        ):
            return "go"
        if row["weight_not_valued"] >= self.minimum_probability:
            return "undecided"
        return "no-go"
