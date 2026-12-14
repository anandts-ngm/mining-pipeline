"""The economic inputs of the pre-drilling valuation, read and checked.

Every price, recovery, cost, rate and threshold the valuation uses comes from one declared file
(``config/methodology/mine_economics.json``), each value beside its source and its review state:
``proposed`` (a public benchmark offered for the owner's review) or ``confirmed`` (the owner's
figure). Nothing here holds a number of its own, and a value without a source, a commodity a
valued deposit model reports without a price or a recovery, or a deposit model without its
mining method, process route and processing cost is refused rather than filled in.

Per tonne of ore, a deposit yields the recovered metal at its price, less the Mongolian royalty
(a base rate of the sales value and the commodity's surtax, which depends on the price), less the
mining cost of the method (open pit, bulk or selective underground) and the processing cost of
the deposit model's process route. The same file declares what its mine is as a project
(``cash_flow``): the capacity-tonnage relation of each method that sets the production rate and
life, the initial capital of each method and process route at a published study's capacity with
the power of the capacity ratio it scales by, sustaining capital per tonne, the closure cost, the
construction years, the real discount rate and the income-tax brackets; and the go rule the
valuation decides by (``decision``). It holds no smelter terms or financing.

It also declares what a drill hole costs (``drilling``), which the value of a hole's information
is weighed against; the valuation itself does not read it.

And it declares how often a target holds a deposit of each type at all (``existence``): two
published deposit densities per type, a low and a high, in deposits per square kilometre of
ground permissive for the type, with the distance within which a deposit counts as lying at a
target, and which of the two the go rule decides by. The densities are the third part of the
USGS three-part assessment (Singer 1993; Singer and Menzie 2010), the number of deposits, which
stands between a deposit type and its grade-tonnage draws (``deposit_value.existence_chance``).
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar, Literal

import numpy as np
from pydantic import Field, field_validator, model_validator

from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import Contract

__all__ = [
    "BASE_RATES",
    "SCHEMA",
    "TROY_OUNCE_G",
    "Drilling",
    "Existence",
    "GoRule",
    "MineEconomics",
    "load_economics",
]

SCHEMA = "mining-pipeline.mine-economics.v3"
#: The two published deposit densities every value and decision is shown under.
BASE_RATES = ("low", "high")
#: Grams in a troy ounce, the unit gold and silver are priced in.
TROY_OUNCE_G = 31.1034768
METHODS = ("open_pit", "underground_bulk", "underground_selective")
#: The price unit each grade unit pairs with: a grade in percent is a share of a tonne of ore,
#: priced per tonne of the commodity; a grade in grams per tonne is priced per troy ounce.
PRICE_UNITS = {"%": "USD/t", "g/t": "USD/oz"}


class Sourced(Contract):
    """One number, where it comes from, and whether the owner has confirmed it."""

    value: float
    source: str = Field(min_length=1)
    review: Literal["proposed", "confirmed"]

    @field_validator("value")
    @classmethod
    def _finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("a value must be finite")
        return value


class Rate(Sourced):
    @field_validator("value")
    @classmethod
    def _share(cls, value: float) -> float:
        if not 0.0 <= value <= 1.0:
            raise ValueError("a rate must lie between 0 and 1")
        return value


class Cost(Sourced):
    @field_validator("value")
    @classmethod
    def _positive(cls, value: float) -> float:
        if value < 0:
            raise ValueError("a cost must not be negative")
        return value


class Positive(Sourced):
    @field_validator("value")
    @classmethod
    def _positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("this value must be positive")
        return value


class Exponent(Sourced):
    @field_validator("value")
    @classmethod
    def _power(cls, value: float) -> float:
        if not 0.0 < value <= 1.0:
            raise ValueError("an exponent of capacity or tonnage must lie above 0 and at most 1")
        return value


class Years(Sourced):
    @field_validator("value")
    @classmethod
    def _whole(cls, value: float) -> float:
        if value < 1 or value != int(value):
            raise ValueError("a number of years must be a whole number of at least 1")
        return value


class Price(Cost):
    unit: Literal["USD/t", "USD/oz"]
    period: str = Field(min_length=1)


class Bracket(Contract):
    """The surtax rate that applies from ``from_price`` up, in the unit of the price the law
    reads its brackets at."""

    from_price: float = Field(ge=0.0)
    rate: float = Field(ge=0.0, le=1.0)


class Surtax(Contract):
    """A commodity's surtax royalty: rates by price bracket for the product sold.

    The brackets are read at the commodity's declared price, unless the law states them for
    another product or unit than the one the grade is priced in (iron ore per dry tonne of ore
    against iron contained; a tungsten concentrate against WO3 contained): then
    ``benchmark_price`` is the declared price expressed as the law states it, and ``source``
    says how it was derived."""

    brackets: tuple[Bracket, ...] = Field(min_length=1)
    product: str = Field(min_length=1)
    benchmark_price: float | None = Field(default=None, ge=0.0)
    source: str = Field(min_length=1)
    review: Literal["proposed", "confirmed"]

    @model_validator(mode="after")
    def _ordered(self):
        starts = [bracket.from_price for bracket in self.brackets]
        if starts[0] != 0.0 or any(low >= high for low, high in itertools.pairwise(starts)):
            raise ValueError("surtax brackets must start at a price of 0 and rise")
        return self

    def rate(self, price: float) -> float:
        read = self.benchmark_price if self.benchmark_price is not None else price
        return next(b.rate for b in reversed(self.brackets) if read >= b.from_price)

    def schedule_text(self) -> str:
        return "; ".join(f"from {b.from_price:g}: {b.rate:g}" for b in self.brackets)


class IncomeBracket(Contract):
    """The income-tax rate on the part of a year's taxable income above ``from_income``, in the
    currency the law states its brackets in."""

    from_income: float = Field(ge=0.0)
    rate: float = Field(ge=0.0, le=1.0)


class IncomeTax(Contract):
    """Income tax by brackets of a year's taxable income, each rate charged on the part of the
    income that lies within its bracket, as the law states them in ``currency``."""

    currency: str = Field(min_length=1)
    brackets: tuple[IncomeBracket, ...] = Field(min_length=1)
    source: str = Field(min_length=1)
    review: Literal["proposed", "confirmed"]

    @model_validator(mode="after")
    def _ordered(self):
        starts = [bracket.from_income for bracket in self.brackets]
        if starts[0] != 0.0 or any(low >= high for low, high in itertools.pairwise(starts)):
            raise ValueError("income-tax brackets must start at an income of 0 and rise")
        return self

    def tax(self, income) -> np.ndarray:
        """The tax on each year's taxable ``income`` (in ``currency``); none on a loss."""

        income = np.maximum(np.asarray(income, dtype=float), 0.0)
        tax = np.zeros_like(income)
        ends = [b.from_income for b in self.brackets[1:]] + [math.inf]
        for bracket, end in zip(self.brackets, ends, strict=True):
            tax = tax + bracket.rate * (
                np.minimum(income, end) - np.minimum(income, bracket.from_income)
            )
        return tax

    def schedule_text(self) -> str:
        return "; ".join(
            f"from {b.from_income:g} {self.currency}: {b.rate:g}" for b in self.brackets
        )


class Royalty(Contract):
    base: Rate
    surtax: dict[str, Surtax] = Field(min_length=1)


class MethodChoice(Contract):
    value: Literal["open_pit", "underground_bulk", "underground_selective"]
    source: str = Field(min_length=1)
    review: Literal["proposed", "confirmed"]


class Mining(Contract):
    """The mining cost per tonne of ore of each method (waste included for an open pit; a block
    or sublevel cave for bulk underground mining; cut-and-fill or stoping for selective), and
    the depth to top from which a body a model would mine in an open pit is mined underground."""

    open_pit: Cost
    underground_bulk: Cost
    underground_selective: Cost
    open_pit_maximum_depth_m: Cost


class RouteChoice(Contract):
    value: str = Field(min_length=1)
    source: str = Field(min_length=1)
    review: Literal["proposed", "confirmed"]


class Throughput(Contract):
    """A capacity-tonnage relation: a mine's ore rate, in ``unit``, is ``coefficient`` times the
    deposit's tonnage in tonnes raised to ``exponent`` (Taylor's rule and its re-estimates)."""

    coefficient: Positive
    exponent: Exponent
    unit: Literal["t/d", "t/y"]


class Production(Contract):
    """The capacity-tonnage relation of each method, and the operating days a year that turn a
    daily rate into a yearly one (required where a relation gives a daily rate)."""

    open_pit: Throughput
    underground_bulk: Throughput
    underground_selective: Throughput
    operating_days_per_year: Positive | None = None

    @model_validator(mode="after")
    def _days(self):
        daily = [m for m in METHODS if getattr(self, m).unit == "t/d"]
        days = self.operating_days_per_year
        if daily and days is None:
            raise ValueError(
                f"{daily} give daily rates, so declare production.operating_days_per_year"
            )
        if days is not None and days.value > 366:
            raise ValueError("operating_days_per_year must not exceed 366")
        return self


class Anchor(Contract):
    """A published study's initial capital (USD) at its design capacity (Mt of ore a year), and
    the power of the ratio of capacities it scales by: a mine or plant of another capacity costs
    ``capital_usd * (capacity / capacity_mtpa) ** exponent``. The capital may be zero where the
    study carries that part in its operating cost (contract mining, whose rate pays for the
    contractor's fleet)."""

    capital_usd: Cost
    capacity_mtpa: Positive
    exponent: Exponent

    def capital(self, rate_mtpa: np.ndarray) -> np.ndarray:
        return self.capital_usd.value * (rate_mtpa / self.capacity_mtpa.value) ** (
            self.exponent.value
        )


class MiningCapital(Contract):
    open_pit: Anchor
    underground_bulk: Anchor
    underground_selective: Anchor


class Sustaining(Contract):
    """Sustaining capital per tonne of ore mined, by method."""

    open_pit: Cost
    underground_bulk: Cost
    underground_selective: Cost


class Capital(Contract):
    """The initial capital of a mine: its method's mining capital plus its process route's plant
    and site capital, each scaled from a study's capital at its capacity (``Anchor``);
    sustaining capital per tonne; the closure cost as a share of the initial capital."""

    mining: MiningCapital
    processing: dict[str, Anchor] = Field(min_length=1)
    sustaining_usd_per_t: Sustaining
    closure_share_of_initial_capital: Rate


class Finance(Contract):
    """The real discount rate, the years from the decision to pursue a target to the start of
    construction (``lead_time_years``, over which the value is discounted to the decision), the
    construction years over which the initial capital is spent, the income tax, and the exchange
    rate (units of the tax's currency per USD) its brackets are converted at."""

    discount_rate: Rate
    lead_time_years: Cost
    construction_years: Years
    income_tax: IncomeTax
    exchange_rate_per_usd: Positive

    @model_validator(mode="after")
    def _discounted(self):
        if self.discount_rate.value <= 0.0:
            raise ValueError("the discount rate must be positive")
        return self


class GoRule(Contract):
    """The go/no-go thresholds (``deposit_value.Decision``), on the share of a target's relative
    weight on deposits whose after-tax value is positive (P(economic)) and on its mean value
    with the chance that it holds a deposit at all (``Existence``).

    Drilling to define a resource commits more than exploring further, so it asks for stronger
    support: a target is a go (a resource target) only where P(economic) reaches
    ``resource_floor`` plus ``margin`` and the mean reaches ``minimum_value_usd``, and below
    ``exploration_floor`` it is not worth exploring. The margin keeps a go from resting on a
    P(economic) that a small change in the inputs would take back below the resource floor."""

    resource_floor: Rate
    margin: Rate
    exploration_floor: Rate
    minimum_value_usd: Cost

    @model_validator(mode="after")
    def _ordered(self):
        if self.exploration_floor.value >= self.resource_floor.value:
            raise ValueError("the exploration floor must lie below the resource floor")
        if self.resource_floor.value + self.margin.value > 1.0:
            raise ValueError("the resource floor plus its margin must not exceed 1")
        return self

    def thresholds(self) -> dict[str, float]:
        """The four thresholds as numbers, by name."""

        return {name: getattr(self, name).value for name in type(self).model_fields}


class Density(Positive):
    """Deposits of a type per square kilometre of ground permissive for it, counted in a
    well-explored control area as the type's grade-tonnage model counts deposits."""

    unit: ClassVar[str] = "deposits/km2"


class Reach(Positive):
    """How far from a target, in km, a deposit's counted location may lie and the deposit still
    lie at the target: the deposits a density counts are points, while a deposit occupies
    ground around its point."""

    unit: ClassVar[str] = "km"


class BaseRates(Contract):
    """A deposit type's low and high published densities, and its reach."""

    low: Density
    high: Density
    reach_km: Reach

    @model_validator(mode="after")
    def _ordered(self):
        if self.low.value > self.high.value:
            raise ValueError("a type's low deposit density must not exceed its high one")
        return self


class BaseRateChoice(Contract):
    value: Literal["low", "high"]
    source: str = Field(min_length=1)
    review: Literal["proposed", "confirmed"]


class Existence(Contract):
    """How often a target holds a deposit of each type at all: each type's low and high
    published deposit densities with its reach (``densities``, by deposit model), and which of
    the two base rates the go rule decides by (``decided_by``); every value and decision is
    shown under both."""

    decided_by: BaseRateChoice
    densities: dict[str, BaseRates] = Field(min_length=1)

    def density(self, model: str, base_rate: str) -> float:
        return getattr(self.densities[model], base_rate).value

    def reach_km(self, model: str) -> float:
        return self.densities[model].reach_km.value


class Drilling(Contract):
    """What a drill hole costs: a cost per metre drilled and a cost per hole (moving the rig to
    its collar and preparing the pad), both in USD. A metre rate quoted all-in already holds the
    moves it was averaged over; its source says so, and the cost per hole is then declared 0."""

    cost_per_m: Cost
    mobilisation_per_hole: Cost

    def hole_cost(self, length_m: float) -> float:
        return self.mobilisation_per_hole.value + self.cost_per_m.value * float(length_m)


class DepositEconomics(Contract):
    """How a deposit model would be mined (``method``, and ``underground_method`` where its top
    lies too deep for an open pit) and processed (its route, whose capital ``capital.processing``
    declares, and its cost per tonne), and what it recovers of each commodity its grade-tonnage
    models report (zero for one it does not recover)."""

    method: MethodChoice
    underground_method: MethodChoice
    processing_route: RouteChoice
    processing_cost_usd_per_t: Cost
    recoveries: dict[str, Rate] = Field(min_length=1)

    @model_validator(mode="after")
    def _underground(self):
        if self.underground_method.value == "open_pit":
            raise ValueError("underground_method must be an underground method")
        return self


#: One declared input as ``values`` lists it: a number, a schedule or a choice, each with its
#: source and review state.
type Declared = Sourced | Surtax | IncomeTax | MethodChoice | RouteChoice | BaseRateChoice


class MineEconomics(Contract):
    """The declared economic inputs, as read and checked."""

    schema_id: Literal["mining-pipeline.mine-economics.v3"] = Field(alias="schema")
    status: str = Field(min_length=1)
    currency: Literal["USD"]
    prices: dict[str, Price] = Field(min_length=1)
    royalty: Royalty
    mining: Mining
    production: Production
    capital: Capital
    finance: Finance
    decision: GoRule
    existence: Existence
    deposit_models: dict[str, DepositEconomics] = Field(min_length=1)
    #: Only the value of a drill hole's information reads the drilling costs
    #: (``require_drilling``), so a valuation runs without them.
    drilling: Drilling | None = None

    @model_validator(mode="after")
    def _surtax_for_every_price(self):
        missing = sorted(set(self.prices) - set(self.royalty.surtax))
        if missing:
            raise ValueError(f"declare the surtax of every priced commodity: {missing}")
        return self

    @model_validator(mode="after")
    def _capital_for_every_route(self):
        missing = {
            key: item.processing_route.value
            for key, item in self.deposit_models.items()
            if item.processing_route.value not in self.capital.processing
        }
        if missing:
            raise ValueError(f"declare the capital of every processing route: {missing}")
        return self

    def require_existence(self, models) -> None:
        """Refuse deposit types (``models``, each holding a deposit when it holds the target)
        without their deposit densities: no target is valued without the chance that it holds
        a deposit at all."""

        missing = sorted(set(models) - set(self.existence.densities))
        if missing:
            raise ValueError(
                f"the economics declare no deposit densities (existence.densities) of {missing}, "
                "so the chance that a target holds such a deposit at all is unknown"
            )

    def require_drilling(self) -> Drilling:
        """The declared drilling costs; a hole is never costed by a default."""

        if self.drilling is None:
            raise ValueError(
                "the economics declare no drilling costs (drilling.cost_per_m and "
                "drilling.mobilisation_per_hole, each with its source), so no hole can be costed"
            )
        return self.drilling

    def values(self) -> dict[str, Declared]:
        """Every declared number (a surtax or income-tax schedule counts as one) by where it is
        declared."""

        found: dict[str, Declared] = {f"prices.{key}": item for key, item in self.prices.items()}
        found["royalty.base"] = self.royalty.base
        found.update({f"royalty.surtax.{key}": item for key, item in self.royalty.surtax.items()})
        for name in (*METHODS, "open_pit_maximum_depth_m"):
            found[f"mining.{name}"] = getattr(self.mining, name)
        found.update(self._project_values())
        for key, item in self.deposit_models.items():
            found[f"deposit_models.{key}.method"] = item.method
            found[f"deposit_models.{key}.underground_method"] = item.underground_method
            found[f"deposit_models.{key}.processing_route"] = item.processing_route
            found[f"deposit_models.{key}.processing_cost_usd_per_t"] = (
                item.processing_cost_usd_per_t
            )
            found.update(
                {f"deposit_models.{key}.recoveries.{c}": r for c, r in item.recoveries.items()}
            )
        if self.drilling is not None:
            found["drilling.cost_per_m"] = self.drilling.cost_per_m
            found["drilling.mobilisation_per_hole"] = self.drilling.mobilisation_per_hole
        return found

    def _project_values(self) -> dict[str, Declared]:
        found: dict[str, Declared] = {}
        for method in METHODS:
            relation = getattr(self.production, method)
            found[f"production.{method}.coefficient"] = relation.coefficient
            found[f"production.{method}.exponent"] = relation.exponent
        if self.production.operating_days_per_year is not None:
            found["production.operating_days_per_year"] = self.production.operating_days_per_year
        anchors = {
            **{f"mining.{m}": getattr(self.capital.mining, m) for m in METHODS},
            **{f"processing.{route}": item for route, item in self.capital.processing.items()},
        }
        for name, anchor in anchors.items():
            for part in ("capital_usd", "capacity_mtpa", "exponent"):
                found[f"capital.{name}.{part}"] = getattr(anchor, part)
        for method in METHODS:
            found[f"capital.sustaining_usd_per_t.{method}"] = getattr(
                self.capital.sustaining_usd_per_t, method
            )
        found["capital.closure_share_of_initial_capital"] = (
            self.capital.closure_share_of_initial_capital
        )
        for name in (
            "discount_rate",
            "lead_time_years",
            "construction_years",
            "income_tax",
            "exchange_rate_per_usd",
        ):
            found[f"finance.{name}"] = getattr(self.finance, name)
        for name in GoRule.model_fields:
            found[f"decision.{name}"] = getattr(self.decision, name)
        found["existence.decided_by"] = self.existence.decided_by
        for model, rates in self.existence.densities.items():
            for name in ("low", "high", "reach_km"):
                found[f"existence.densities.{model}.{name}"] = getattr(rates, name)
        return found

    def unconfirmed(self) -> list[str]:
        """The declared values the owner has not yet confirmed."""

        return [name for name, item in self.values().items() if item.review != "confirmed"]

    def review(self) -> dict[str, Any]:
        """The review state of the declared inputs as a valuation records it: counted from each
        input's own ``review`` flag, its status from those counts (:func:`review_status`), and
        the configuration's ``status`` narrative kept apart as what it declared
        (``declared_note``), since that prose is written by hand and can fall behind the flags
        (REL-06: it said none was confirmed while all 171 inputs were)."""

        unconfirmed = self.unconfirmed()
        total = len(self.values())
        return {
            "status": review_status(unconfirmed),
            "inputs": total,
            "confirmed": total - len(unconfirmed),
            "unconfirmed": unconfirmed,
            "means": CONFIRMATION_MEANS,
            "declared_note": self.status,
        }

    def require(self, model: str, commodities: Mapping[str, str]) -> None:
        """Refuse a deposit model the valuation cannot price: no economics declared for it, a
        commodity its grade-tonnage models report without a recovery, or a recovered commodity
        without a price in the unit its grade needs. ``commodities`` maps each commodity to its
        grade unit."""

        item = self.deposit_models.get(model)
        if item is None:
            raise ValueError(f"the economics declare no mining method or costs for {model}")
        missing = sorted(set(commodities) - set(item.recoveries))
        if missing:
            raise ValueError(f"the economics of {model} declare no recovery of {missing}")
        for commodity, unit in commodities.items():
            if item.recoveries[commodity].value == 0.0:
                continue
            price = self.prices.get(commodity)
            if price is None:
                raise ValueError(f"{model} recovers {commodity}, which the economics do not price")
            if price.unit != PRICE_UNITS[unit]:
                raise ValueError(
                    f"{commodity} is graded in {unit}, so its price must be in "
                    f"{PRICE_UNITS[unit]}, not {price.unit}"
                )

    def method(self, model: str, depth_to_top_m: float | None) -> str:
        """The mining method of a deposit of ``model`` whose top lies ``depth_to_top_m`` below
        ground (unknown for an area): its declared method, and its underground method where an
        open pit would have to reach deeper than the declared depth."""

        item = self.deposit_models[model]
        deep = (
            depth_to_top_m is not None
            and math.isfinite(depth_to_top_m)
            and depth_to_top_m >= self.mining.open_pit_maximum_depth_m.value
        )
        if item.method.value == "open_pit" and deep:
            return item.underground_method.value
        return item.method.value

    def net_per_tonne(
        self, model: str, grades: Mapping[str, np.ndarray], units: Mapping[str, str]
    ) -> np.ndarray:
        """The value of each tonne of ore after recovery and royalty, before mining and
        processing, for every draw: per commodity its grade (in ``units``) times its recovery
        times its price, less the base royalty and its surtax at the declared price."""

        recoveries = self.deposit_models[model].recoveries
        total = np.zeros(len(next(iter(grades.values())))) if grades else np.zeros(0)
        for commodity, grade in grades.items():
            recovery = recoveries[commodity].value
            if recovery == 0.0:
                continue
            price = self.prices[commodity]
            amount = grade / 100.0 if units[commodity] == "%" else grade / TROY_OUNCE_G
            royalty = self.royalty.base.value + self.royalty.surtax[commodity].rate(price.value)
            total = total + amount * recovery * price.value * (1.0 - royalty)
        return total

    def methods_of(self, model: str) -> tuple[str, ...]:
        """The methods a deposit of ``model`` may be mined by: its own, and its underground one
        where its own is an open pit."""

        item = self.deposit_models[model]
        return tuple(dict.fromkeys((item.method.value, item.underground_method.value)))

    def cost_per_tonne(self, model: str, method: str) -> float:
        mining = getattr(self.mining, method).value
        return mining + self.deposit_models[model].processing_cost_usd_per_t.value

    def production_rate_tpy(self, method: str, tonnage_t) -> np.ndarray:
        """The ore rate, in tonnes a year, of a mine of ``method`` on deposits of ``tonnage_t``
        tonnes, by the method's capacity-tonnage relation."""

        relation = getattr(self.production, method)
        tonnage = np.asarray(tonnage_t, dtype=float)
        rate = relation.coefficient.value * tonnage**relation.exponent.value
        if relation.unit == "t/d":
            days = self.production.operating_days_per_year
            if days is None:
                raise ValueError(f"production.{method} gives a daily rate and no days a year")
            rate = rate * days.value
        return rate

    def initial_capital_usd(self, model: str, method: str, rate_tpy) -> np.ndarray:
        """The initial capital of a mine of ``method`` and of ``model``'s process route producing
        ``rate_tpy`` tonnes of ore a year: the method's mining capital and the route's plant and
        site capital, each scaled from its study (``Anchor.capital``)."""

        megatonnes = np.asarray(rate_tpy, dtype=float) / 1e6
        route = self.deposit_models[model].processing_route.value
        mining = getattr(self.capital.mining, method).capital(megatonnes)
        return mining + self.capital.processing[route].capital(megatonnes)

    def sustaining_usd_per_t(self, method: str) -> float:
        return getattr(self.capital.sustaining_usd_per_t, method).value

    def income_tax_usd(self, income_usd) -> np.ndarray:
        """The income tax on each year's taxable income in USD, the law's brackets converted
        from its currency at the declared exchange rate."""

        exchange = self.finance.exchange_rate_per_usd.value
        income = np.asarray(income_usd, dtype=float) * exchange
        return self.finance.income_tax.tax(income) / exchange

    def construction_years(self) -> int:
        return int(self.finance.construction_years.value)


#: What an input's ``confirmed`` review says, and what it does not.
CONFIRMATION_MEANS = (
    "an input the owner confirmed is one the owner accepted as the valuation's basis; it is not "
    "a calibration or validation against the licence's own data"
)


def review_status(unconfirmed: Sequence[str]) -> str:
    """A valuation's leading status from the inputs not yet confirmed (``unconfirmed``)."""

    if unconfirmed:
        return f"PROVISIONAL: {len(unconfirmed)} economic inputs await the owner's confirmation"
    return "Every economic input is confirmed by the owner"


def load_economics(path: Path) -> MineEconomics:
    """Read the economic inputs at ``path``; a missing file is refused, never defaulted."""

    from mining_pipeline.strict_json import load_json

    path = Path(path)
    if not path.is_file():
        raise ValueError(
            f"the valuation needs its declared economic inputs, and {path} does not exist"
        )
    return MineEconomics.model_validate(load_json(path, label="economic inputs"))
