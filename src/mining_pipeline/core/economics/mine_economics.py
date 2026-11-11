"""The economic inputs of the pre-drilling valuation, read and checked.

Every price, recovery, cost and royalty rate the valuation uses comes from one declared file
(``config/methodology/mine_economics.json``), each value beside its source and its review state:
``proposed`` (a public benchmark offered for the owner's review) or ``confirmed`` (the owner's
figure). Nothing here holds a number of its own, and a value without a source, a commodity a
valued deposit model reports without a price or a recovery, or a deposit model without its
mining method and processing cost is refused rather than filled in.

The mine model is the simplest the owner approved on 3 November 2026: per tonne of ore, the
recovered metal at its price, less the Mongolian royalty (a base rate of the sales value and the
commodity's surtax, which depends on the price), less the mining cost of the method (open pit,
bulk or selective underground) and the processing cost of the deposit model's process route. It
holds no capital cost, discounting, income tax or smelter terms.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import Field, field_validator, model_validator

from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import Contract

__all__ = [
    "SCHEMA",
    "TROY_OUNCE_G",
    "MineEconomics",
    "load_economics",
]

SCHEMA = "mining-pipeline.mine-economics.v1"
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


class DepositEconomics(Contract):
    """How a deposit model would be mined (``method``, and ``underground_method`` where its top
    lies too deep for an open pit) and processed, and what it recovers of each commodity its
    grade-tonnage models report (zero for one it does not recover)."""

    method: MethodChoice
    underground_method: MethodChoice
    processing_cost_usd_per_t: Cost
    recoveries: dict[str, Rate] = Field(min_length=1)

    @model_validator(mode="after")
    def _underground(self):
        if self.underground_method.value == "open_pit":
            raise ValueError("underground_method must be an underground method")
        return self


class MineEconomics(Contract):
    """The declared economic inputs, as read and checked."""

    schema_id: Literal["mining-pipeline.mine-economics.v1"] = Field(alias="schema")
    status: str = Field(min_length=1)
    currency: Literal["USD"]
    prices: dict[str, Price] = Field(min_length=1)
    royalty: Royalty
    mining: Mining
    deposit_models: dict[str, DepositEconomics] = Field(min_length=1)

    @model_validator(mode="after")
    def _surtax_for_every_price(self):
        missing = sorted(set(self.prices) - set(self.royalty.surtax))
        if missing:
            raise ValueError(f"declare the surtax of every priced commodity: {missing}")
        return self

    def values(self) -> dict[str, Sourced | Surtax | MethodChoice]:
        """Every declared number (a surtax schedule counts as one) by where it is declared."""

        found: dict[str, Sourced | Surtax | MethodChoice] = {
            f"prices.{key}": item for key, item in self.prices.items()
        }
        found["royalty.base"] = self.royalty.base
        found.update({f"royalty.surtax.{key}": item for key, item in self.royalty.surtax.items()})
        for name in (*METHODS, "open_pit_maximum_depth_m"):
            found[f"mining.{name}"] = getattr(self.mining, name)
        for key, item in self.deposit_models.items():
            found[f"deposit_models.{key}.method"] = item.method
            found[f"deposit_models.{key}.underground_method"] = item.underground_method
            found[f"deposit_models.{key}.processing_cost_usd_per_t"] = (
                item.processing_cost_usd_per_t
            )
            found.update(
                {f"deposit_models.{key}.recoveries.{c}": r for c, r in item.recoveries.items()}
            )
        return found

    def unconfirmed(self) -> list[str]:
        """The declared values the owner has not yet confirmed."""

        return [name for name, item in self.values().items() if item.review != "confirmed"]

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


def load_economics(path: Path) -> MineEconomics:
    """Read the economic inputs at ``path``; a missing file is refused, never defaulted."""

    from mining_pipeline.strict_json import load_json

    path = Path(path)
    if not path.is_file():
        raise ValueError(
            f"the valuation needs its declared economic inputs, and {path} does not exist"
        )
    return MineEconomics.model_validate(load_json(path, label="economic inputs"))
