"""What a deposit of each ranked type would be worth, drawn from published grade-tonnage models.

A deposit model's size and grades come from its USGS grade-tonnage models
(``grade_tonnage.GradeTonnageModel``), never from a geophysical body: the owner's rule is that no
tonnage is derived from geophysics. Each USGS model is drawn as the lognormal it was plotted
from, so a deposit drawn from it is as large and as rich as the well-explored deposits of its
type were. Tonnage and each grade are drawn independently, as the USGS simulators draw them,
unless a run declares a grade's dependence on tonnage (``DrawOptions``, off by default).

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
  printed percentile below the ceiling is reproduced. Tonnage and grades stay independent
  (unless a dependence is declared, which reorders a grade's draws after truncation).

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

That mixture is the conditional value: what the target is worth if a type that explains its
evidence brings a deposit of the type's grade-tonnage population with it. Most ground that a
type's mineral system could occupy holds no such deposit, so the value with existence puts the
third part of the USGS three-part assessment (Singer 1993; Singer and Menzie 2010) between the
type and its draws: the chance that the target holds a deposit of the type at all
(``existence_chance``, ``existence_given_type``), from a published deposit density, the target's
size and the deposit's reach. Each type then weighs its relative weight times that chance, and
the rest is the chance that no deposit lies there, worth nothing as barren ground is.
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
    "DRAW_STREAMS",
    "P_GIVEN_DEPOSIT",
    "P_GIVEN_DEPOSIT_MEANING",
    "Decision",
    "DepositDraws",
    "DrawOptions",
    "GradeDependence",
    "TypeValue",
    "decision_row",
    "draw_deposits",
    "existence_capped",
    "existence_chance",
    "existence_given_type",
    "existence_ratio",
    "reach_area_km2",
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


#: How a model's quantities take their random numbers: ``shared``, the method of record, from
#: one generator of the model in the library's order of its grades; ``per_quantity`` (audit
#: ECO-04, 14 December 2026; off by default), each from a generator of its own.
DRAW_STREAMS = ("shared", "per_quantity")


@dataclass(frozen=True)
class GradeDependence:
    """A declared correlation between the logs of a grade-tonnage model's tonnage and of one of
    its grades, over the deposits reporting the grade, with the source it is read from."""

    model: str
    commodity: str
    log_correlation: float
    source: str

    def __post_init__(self) -> None:
        where = f"{self.model} {self.commodity}"
        if not -1.0 < float(self.log_correlation) < 1.0:
            raise ValueError(
                f"{where}: a log correlation must lie between -1 and 1, not {self.log_correlation}"
            )
        if not str(self.source).strip():
            raise ValueError(f"{where}: a declared dependence needs its source")


@dataclass(frozen=True)
class DrawOptions:
    """How deposits are drawn where a run departs from the method of record, each off by
    default: the random streams (:data:`DRAW_STREAMS`) and the grades drawn against tonnage
    (:class:`GradeDependence`; audit ECO-03, 14 December 2026). Both change the draws of a run
    that sets them, so neither is a default without the owner's approval."""

    streams: str = "shared"
    dependence: tuple[GradeDependence, ...] = ()

    def __post_init__(self) -> None:
        if self.streams not in DRAW_STREAMS:
            raise ValueError(f"draw streams must be one of {DRAW_STREAMS}, not {self.streams!r}")
        pairs = [(item.model, item.commodity) for item in self.dependence]
        if len(set(pairs)) != len(pairs):
            raise ValueError("a grade's dependence on tonnage is declared more than once")

    def of(self, model: str) -> dict[str, GradeDependence]:
        """The dependences declared for ``model``, by commodity."""

        return {item.commodity: item for item in self.dependence if item.model == model}


def _rearranged(
    grade: np.ndarray, tonnage: np.ndarray, correlation: float, rng: np.random.Generator
) -> np.ndarray:
    """``grade``'s own draws reordered among the draws reporting it (those above zero), so that
    their ranks follow a Gaussian copula of ``correlation`` with the ranks of ``tonnage``: a
    latent value, ``correlation`` times the normal score of a draw's tonnage rank plus the rest
    of the variance from ``rng``, and the reporting grades given out in the latent's order
    (Iman and Conover 1982, Communications in Statistics - Simulation and Computation 11(3),
    311-334). Every grade drawn is kept and the zeros stay where they were, so the grade's
    distribution, and whether a deposit reports it, are exactly as drawn."""

    reporting = np.flatnonzero(grade > 0)
    count = reporting.size
    if count < 2:
        return grade
    ranks = np.argsort(np.argsort(tonnage[reporting], kind="stable"), kind="stable")
    scores = np.array([_NORMAL.inv_cdf((rank + 1) / (count + 1)) for rank in ranks])
    latent = correlation * scores + math.sqrt(1.0 - correlation**2) * rng.standard_normal(count)
    found = grade.copy()
    found[reporting[np.argsort(latent, kind="stable")]] = np.sort(grade[reporting], kind="stable")
    return found


def draw_deposits(
    model: GradeTonnageModel, count: int, seed: int, options: DrawOptions | None = None
) -> DepositDraws:
    """``count`` deposits of ``model``. The generator is seeded from ``seed`` and the model's
    key, so a model's draws do not depend on which other models are drawn beside it. Each
    quantity is truncated at its ceiling: a draw beyond it is drawn again between the highest
    printed percentile below the ceiling and the ceiling (``_redrawn_from``, ``_truncated``),
    by a generator of its own seeded also from the quantity's name.

    By default (``options`` none) tonnage and then each grade, in the library's order, take
    their draws in turn from the model's one generator, so reordering the library's grades or
    adding one changes the draws after it. With ``per_quantity`` streams each quantity takes
    them from a generator seeded also from its own name, and the grades are drawn in the order
    of their names, so the draws depend on the model, the seed and the quantity alone. A grade
    with a declared dependence is then reordered against tonnage (``_rearranged``), by a
    generator seeded from the model, the seed and the grade's name."""

    options = options or DrawOptions()
    key = zlib.crc32(model.key.encode("utf-8"))
    rng = np.random.default_rng([seed, key])
    own_streams = options.streams == "per_quantity"
    stream_note = "; random numbers of its own" if own_streams else ""
    dependence = options.of(model.key)
    unknown = sorted(set(dependence) - set(model.grades))
    if unknown:
        raise ValueError(
            f"a grade dependence is declared on {model.key}, which draws no grade of "
            f"{', '.join(unknown)}"
        )

    def stream(name: str) -> np.random.Generator:
        if not own_streams:
            return rng
        return np.random.default_rng([seed, key, zlib.crc32(f"draw:{name}".encode())])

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
        stream("tonnage").standard_normal(count),
        tonnage.ceiling,
        lambda value: _two_piece_z(tonnage.percentiles, value),
        _PRINTED_Z,
    )
    drawn_as = {
        "tonnage": f"two-piece lognormal through the printed percentiles, {truncated}" + stream_note
    }
    tonnage_mt = _two_piece(tonnage.percentiles, z)
    grades, units, not_drawn = {}, {}, {}
    order = sorted(model.grades) if own_streams else list(model.grades)
    for commodity in order:
        grade = model.grades[commodity]
        units[commodity] = grade.unit
        share = model.share_reporting(commodity)
        drawn = stream(commodity)
        z = drawn.standard_normal(count)
        reported = drawn.random(count) < share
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
                f"two-piece lognormal through the printed percentiles, {truncated}{stream_note}"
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
        drawn_as[commodity] = (
            f"reported by {100 * share:.0f} % of deposits; {how}, {truncated}{stream_note}"
        )
    for commodity, declared in dependence.items():
        if commodity in not_drawn:
            raise ValueError(
                f"a grade dependence is declared on {model.key} {commodity}, which is not "
                f"drawn: {not_drawn[commodity]}"
            )
        rearranging = np.random.default_rng(
            [seed, key, zlib.crc32(f"dependence:{commodity}".encode())]
        )
        grades[commodity] = _rearranged(
            grades[commodity], tonnage_mt, float(declared.log_correlation), rearranging
        )
        drawn_as[commodity] += (
            f"; reordered against tonnage by rank to a log correlation of "
            f"{declared.log_correlation:g} over the deposits reporting it ({declared.source})"
        )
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
    options: DrawOptions | None = None,
) -> TypeValue:
    """Value ``count`` draws of each of ``models`` (the deposit type ``key``'s grade-tonnage
    models), pooled with equal weight, by each mining method the type may be mined by: each draw
    as a mine (``cash_flow.value_projects``), worth its after-tax net present value where that
    is positive and nothing otherwise. ``options`` are ``draw_deposits``'."""

    if not models:
        raise ValueError(f"{key} has no grade-tonnage model to value")
    nets, tonnages, notes, drawn_from, grades = [], [], [], [], []
    drawn_as: dict[str, dict[str, str]] = {}
    for model in models:
        draws = draw_deposits(model, count, seed, options)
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


def reach_area_km2(outline, reach_km: float) -> float:
    """The area, in km2, of a target's plan ``outline`` (in metres) grown by ``reach_km``: the
    ground in which a deposit's counted location may lie with the deposit still at the target.
    A density counts each deposit as one point, while the deposit occupies ground around it, so
    a target smaller than a deposit could otherwise never be said to hold one."""

    return float(outline.buffer(1000.0 * reach_km).area) / 1e6


def existence_chance(density_per_km2: float, area_km2: float) -> float:
    """The chance that ground of ``area_km2`` holds at least one deposit of a type found at
    ``density_per_km2`` deposits per km2 of ground permissive for it: the deposits fall as a
    Poisson process, as Allais (1957, Management Science 3, 285-345) first estimated them from
    the deposits per km2 of explored ground (Singer et al. 2001, USGS Professional Paper
    1640-A, p. A2), so the count is Poisson with mean density times area and the chance of at
    least one is 1 - exp(-density x area)."""

    return float(-math.expm1(-float(density_per_km2) * float(area_km2)))


def existence_given_type(chance: float, prior: float) -> float:
    """The chance that a target holds a deposit of a type, given that the type explains its
    evidence: ``chance`` (``existence_chance`` over the target's ground) over the type's
    licence ``prior``, at most one.

    A deposit density counts deposits per km2 of ground permissive for the type, most of which
    holds none, so it already counts the barren majority of such ground. The type's relative
    weight starts at its prior, which also leaves most of the weight to barren ground; weight
    times density would count barren ground twice, and ground with no evidence (its weights its
    priors) would hold a deposit at the prior times the base rate instead of at the base rate.
    Read as two chances before any of the target's evidence, the base rate is that the ground
    holds a deposit of the type and the prior that it is a system of the type, and every
    deposit lies in a system, so the chance of a deposit given the system is their ratio. A
    target's chance of holding a deposit of the type is then its weight times this: the base
    rate with no evidence, moved as the evidence moves the type's weight from its prior. Where
    the base rate exceeds the prior, the licence holds systems of the type rarer than deposits
    of it; the chance given the type is then one."""

    if prior <= 0.0:
        return 0.0
    return min(1.0, float(chance) / float(prior))


def existence_ratio(chance: float, prior: float) -> float:
    """The base rate ``chance`` over the type's ``prior`` before :func:`existence_given_type`
    caps it at one: infinite where a type of no prior could hold a deposit, undefined (NaN) where
    neither can."""

    chance, prior = float(chance), float(prior)
    if prior > 0.0:
        return chance / prior
    return math.inf if chance > 0.0 else math.nan


def existence_capped(chance: float, prior: float) -> bool:
    """Whether the base rate ``chance`` exceeds the type's ``prior`` (audit ECO-01, 14 December
    2026). Every deposit lies in a system of its type, so on the same ground the chance of a
    deposit cannot exceed the chance of a system: where the declared density says it does, the
    two chances conflict, :func:`existence_given_type` is capped at one, and ground with no
    evidence holds a deposit of the type at the prior rather than at the base rate. The cap
    hides that conflict and the value's sensitivity to the density, so every capped row is
    flagged where it is written."""

    return float(chance) > float(prior)


def target_value(
    weights: Mapping[str, float],
    types: Mapping[str, TypeValue],
    worthless: set[str],
    method_of: Callable[[str], str],
    existence: Mapping[str, float] | None = None,
) -> dict[str, float]:
    """A target's value over its ranked types: ``weights`` its relative weight per type (the
    deposit-hypotheses run's posterior), ``types`` the valued types, ``worthless`` the types that
    hold no deposit, and ``method_of`` the mining method of each valued type at this target.

    Without ``existence`` it is the conditional value: a type that explains the target holds a
    full deposit of its grade-tonnage population. With it (each type other than ``worthless``
    by its chance of holding a deposit given that it explains the target,
    ``existence_given_type``) each type weighs its relative weight times that chance, and the
    rest of its weight, the chance that no deposit lies there (``weight_no_deposit``), is worth
    nothing as barren ground is."""

    if existence is not None:
        missing = sorted(key for key in weights if key not in worthless and key not in existence)
        if missing:
            raise ValueError(f"no chance of holding a deposit is given for the types {missing}")

    def held(key: str) -> float:
        return 1.0 if existence is None else float(existence[key])

    valued = {key: p * held(key) for key, p in weights.items() if key in types}
    zero = sum(p for key, p in weights.items() if key in worthless)
    open_ = {key: p for key, p in weights.items() if key not in types and key not in worthless}
    not_valued = sum(p * held(key) for key, p in open_.items())
    absent = sum(p * (1.0 - held(key)) for key, p in weights.items() if key not in worthless)
    economic = sum(
        p * float(types[key].economic[method_of(key)].mean()) for key, p in valued.items()
    )
    values = [np.zeros(1)]
    masses = [np.array([max(0.0, sum(weights.values()) - sum(valued.values()))])]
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
        "weight_no_deposit": float(absent),
        "p_deposit": float(sum(valued.values()) + not_valued),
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


def decision_row(
    conditional: Mapping[str, float], with_existence: Mapping[str, float]
) -> dict[str, float]:
    """What the go rule (``Decision``) judges a target on: its probability floors on the
    conditional ``p_economic_low`` and ``weight_not_valued``, the shares of the relative weight
    on types whose deposits would pay and on types not valued, which judge the mix of types
    that explain the target; and its minimum value on the mean ``with_existence``, the value
    with the chance that the target holds a deposit at all, which judges whether pursuing the
    target is worth what that costs. Whether a deposit is there at all changes the expected
    value, not which types explain the evidence, so it enters the rule through the value."""

    return {
        "p_economic_low": float(conditional["p_economic_low"]),
        "weight_not_valued": float(conditional["weight_not_valued"]),
        "value_mean_usd": float(with_existence["value_mean_usd"]),
    }


#: The share the go rule's probability floors read, as its decisions name it (audit ECO-02,
#: 14 December 2026): the lower P(economic) of the conditional value.
P_GIVEN_DEPOSIT = "P(economic) given a deposit"
#: What that share is and is not, with both events and both denominators.
P_GIVEN_DEPOSIT_MEANING = (
    "The go rule's probability floors read P(economic) given a deposit: the share of the "
    "target's relative weight on deposit types whose deposit would pay, counting the types not "
    "valued as not paying, as if each type that explains the target brought a deposit of its "
    "grade-tonnage population with it. Its event is that a deposit of the explaining type "
    "would pay, and its denominator is the whole relative weight. It is not the chance of an "
    "economic discovery: that is the chance of an economic deposit (p_economic_deposit), the "
    "same share with each type's weight multiplied by its chance of holding a deposit at the "
    "target, whose denominator is the same weight but whose event also needs a deposit to be "
    "there. The chance of an economic deposit is written beside every decision at each base "
    "rate and is read by no rule; the rule reads the chance of a deposit only through the mean "
    "value it compares with its minimum."
)


@dataclass(frozen=True)
class Decision:
    """The go/no-go rule (``mine_economics.GoRule``) on a target's lower P(economic) (the share of
    its relative weight on types whose deposits would pay, the types not valued counted as
    uneconomic) and its mean value (``decision_row``: with the chance that it holds a deposit at
    all), in three states:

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
        """The decision on one target and the condition that decided it, naming the share it
        reads as :data:`P_GIVEN_DEPOSIT`."""

        low = row["p_economic_low"]
        go, explore = f"{self.go_floor:g}", f"{self.exploration_floor:g}"
        share = P_GIVEN_DEPOSIT
        if low >= self.go_floor:
            if row["value_mean_usd"] >= self.minimum_value_usd:
                return "go", f"{share} at or above the go floor {go}, mean at least the minimum"
            return "undecided", f"{share} at or above the go floor {go}, mean below the minimum"
        if low >= self.exploration_floor:
            return "undecided", f"{share} in the exploration band, {explore} to below {go}"
        if row["weight_not_valued"] >= self.exploration_floor:
            return "undecided", (
                f"{share} below the exploration floor {explore}, but the types not valued "
                "hold at least that share of the relative weight"
            )
        return "no-go", f"{share} below the exploration floor {explore}"

    def __call__(self, row: Mapping[str, float]) -> str:
        return self.judge(row)[0]

    def describe(self) -> dict[str, Any]:
        """The go floor, the exploration band (from its lower end up to, not including, the go
        floor) and each decision with the condition it is given on, in words."""

        go, explore = f"{self.go_floor:g}", f"{self.exploration_floor:g}"
        minimum = f"USD {self.minimum_value_usd / 1e6:,.0f} M"
        share = P_GIVEN_DEPOSIT
        return {
            "go_floor": self.go_floor,
            "exploration_band": [self.exploration_floor, self.go_floor],
            "probability": P_GIVEN_DEPOSIT_MEANING,
            "states": {
                "go": f"{share} at least {go} (the resource floor {self.resource_floor:g} "
                f"plus a margin of {self.margin:g}) and a mean value of at least {minimum}: a "
                "target for drilling a resource",
                "undecided": f"{share} in the exploration band, at least {explore} and "
                f"below {go}; or at least {go} with a mean below {minimum}; or below {explore} "
                f"while the types not valued hold at least {explore} of the relative weight: "
                "explored further, not drilled for a resource",
                "no-go": f"{share} below {explore}, the types not valued holding less than "
                f"{explore} of the relative weight",
            },
        }
