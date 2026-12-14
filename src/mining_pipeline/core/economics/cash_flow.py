"""A deposit's mine as a cash flow: production rate, life, capital, tax and net present value.

Each drawn deposit is valued as the simplest mine its tonnage allows, with every number from the
declared economic inputs (``mine_economics``):

- **Rate and life.** The mine produces at the rate the method's capacity-tonnage relation gives
  for the deposit's whole tonnage (Taylor's rule, in the form the inputs declare), until the
  tonnage is exhausted: the life is the tonnage over the rate.
- **Capital.** The initial capital is the mining capital of the method plus the processing
  capital of the deposit model's route, each scaled from a published study's capital at its own
  capacity by the declared power of the capacity ratio. Sustaining capital is a cost per tonne
  mined and the closure cost a share of the initial capital.
- **Schedule.** The decision the value serves (to pursue the target) is taken now, and
  construction starts the declared lead time later: the years a discovery takes to reach a
  decision to build, in which nothing is spent or earned here (what pursuing the target costs is
  the go rule's minimum value, not a cash flow of the mine). The initial capital is then spent
  evenly over the construction years; production runs at a constant rate for the life, its last
  year a fraction of a year; the closure cost falls at the end of the life. Every cash flow is in
  real terms (the declared prices and costs held constant) and falls at the end of its year, and
  the net present value is taken at the decision, at the declared real discount rate; the value
  at the start of construction, as studies state it, is that times ``(1 + r)^lead``. A life that
  is not a whole number of years is discounted as an annuity of that length,
  ``(1 - (1 + r)^-L) / r``, which runs smoothly between the whole years.
- **Tax.** Each production year's taxable income is its operating cash flow (recovered metal
  after royalty and surtax, less operating cost and sustaining capital, the latter deducted in the
  year it is spent) less the straight-line depreciation of the initial capital over the life,
  taxed by the declared brackets. A year with no taxable income pays none, and no loss is carried
  forward: every production year is alike, so a year that makes a loss is one of a life of them.
  The closure cost is not deducted, because it falls after the last year of income.

The internal rate of return is the discount rate at which the after-tax (or pre-tax) value is
zero; the lead time, which holds no cash flow, does not change it. It is found by bisection between 0 and 1,000 % a year. A mine whose undiscounted cash flows do
not repay its capital and closure has none (NaN); one still worth more than nothing at 1,000 %
a year is recorded as infinite. The search starts at 0 rather than at a negative rate because
rates below zero weigh late cash flows above early ones, so the closure cost at the end of a long
marginal life makes the value change sign a second time below zero.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from mining_pipeline.core.economics.mine_economics import MineEconomics

__all__ = ["Projects", "annuity", "internal_rate", "present_value", "value_projects"]

#: The range of discount rates the internal rate of return is searched in.
IRR_RANGE = (0.0, 10.0)
_BISECTIONS = 60


def annuity(rate, years, *, stable: bool = False) -> np.ndarray:
    """The value at time 0 of 1 a year paid at the end of each of ``years`` years.

    By default ``(1 - (1 + r)^-L) / r``, and ``L`` where the rate is under 1e-12. Just above that
    switch the two nearly equal terms cancel, which magnifies rounding by about ``1 / (L r)``: at
    a rate of 1e-12 a 20-year annuity comes out 9e-5 too large (audit finding NUM-01).
    ``stable`` evaluates it as ``-expm1(-L log1p(r)) / r``, accurate to rounding at every rate,
    and ``L`` at zero. It moves the value at ordinary rates in the last bits only, but it is a
    numerical-method change, so it stays off until the owner approves it.
    """

    rate = np.asarray(rate, dtype=float)
    years = np.asarray(years, dtype=float)
    if stable:
        zero = rate == 0.0
        nonzero = np.where(zero, 1.0, rate)
        return np.where(zero, years, -np.expm1(-years * np.log1p(nonzero)) / nonzero)
    flat = np.abs(rate) < 1e-12
    safe = np.where(flat, 1.0, rate)
    return np.where(flat, years, (1.0 - (1.0 + safe) ** -years) / safe)


def present_value(
    rate,
    *,
    capital,
    construction_years: int,
    annual,
    life,
    closure,
    lead_years: float,
    stable: bool = False,
) -> np.ndarray:
    """The value, ``lead_years`` before construction starts, of a mine whose ``capital`` is spent
    evenly over ``construction_years`` years, which then yields ``annual`` a year for ``life``
    years, and whose ``closure`` falls at the end of the life. With no lead it is the value at
    the start of construction. ``stable`` is :func:`annuity`'s."""

    rate = np.asarray(rate, dtype=float)
    discount = 1.0 / (1.0 + rate)
    built = construction_years
    at_construction = (
        -np.asarray(capital) / built * annuity(rate, built, stable=stable)
        + np.asarray(annual) * annuity(rate, life, stable=stable) * discount**built
        - np.asarray(closure) * discount ** (built + np.asarray(life))
    )
    return at_construction * discount**lead_years


def internal_rate(*, capital, construction_years: int, annual, life, closure) -> np.ndarray:
    """The discount rate at which ``present_value`` is zero, where it changes sign from positive
    to negative inside ``IRR_RANGE``; infinite where it is still positive at the top of the
    range, NaN where it is not positive at the bottom."""

    shape = np.broadcast(capital, annual, life, closure).shape
    low = np.full(shape, IRR_RANGE[0])
    high = np.full(shape, IRR_RANGE[1])

    def value(rate):
        return present_value(
            rate,
            capital=capital,
            construction_years=construction_years,
            annual=annual,
            life=life,
            closure=closure,
            lead_years=0.0,
        )

    repays = value(low) > 0
    beyond = value(high) > 0
    for _ in range(_BISECTIONS):
        middle = (low + high) / 2.0
        above = value(middle) > 0
        low = np.where(above, middle, low)
        high = np.where(above, high, middle)
    return np.where(repays, np.where(beyond, np.inf, (low + high) / 2.0), np.nan)


@dataclass(frozen=True)
class Projects:
    """One mine per drawn deposit, valued by one mining method: every array has one entry per
    draw, in USD, tonnes a year and years. The net present values are at the decision, the lead
    time before construction starts; the after-tax value at the start of construction is kept
    beside them, as studies state it."""

    rate_tpy: np.ndarray
    life_years: np.ndarray
    initial_capital_usd: np.ndarray
    operating_cash_flow_usd: np.ndarray
    income_tax_usd: np.ndarray
    closure_usd: np.ndarray
    npv_pre_tax_usd: np.ndarray
    npv_after_tax_usd: np.ndarray
    npv_after_tax_at_construction_usd: np.ndarray
    irr_pre_tax: np.ndarray
    irr_after_tax: np.ndarray


def value_projects(
    economics: MineEconomics,
    model: str,
    method: str,
    tonnage_t: np.ndarray,
    net_per_t: np.ndarray,
) -> Projects:
    """Each drawn deposit of ``model`` (``tonnage_t`` tonnes, ``net_per_t`` USD of recovered
    metal after royalty and surtax per tonne) mined by ``method``, as one mine per draw."""

    tonnage_t = np.asarray(tonnage_t, dtype=float)
    rate = economics.production_rate_tpy(method, tonnage_t)
    life = tonnage_t / rate
    capital = economics.initial_capital_usd(model, method, rate)
    margin = net_per_t - economics.cost_per_tonne(model, method)
    annual = rate * (margin - economics.sustaining_usd_per_t(method))
    tax = economics.income_tax_usd(annual - capital / life)
    closure = capital * economics.capital.closure_share_of_initial_capital.value
    built = economics.construction_years()
    rate_of_discount = economics.finance.discount_rate.value

    def worth(flow, lead=economics.finance.lead_time_years.value):
        return present_value(
            rate_of_discount,
            capital=capital,
            construction_years=built,
            annual=flow,
            life=life,
            closure=closure,
            lead_years=lead,
        )

    def returns(flow):
        return internal_rate(
            capital=capital, construction_years=built, annual=flow, life=life, closure=closure
        )

    return Projects(
        rate_tpy=rate,
        life_years=life,
        initial_capital_usd=capital,
        operating_cash_flow_usd=annual,
        income_tax_usd=tax,
        closure_usd=closure,
        npv_pre_tax_usd=worth(annual),
        npv_after_tax_usd=worth(annual - tax),
        npv_after_tax_at_construction_usd=worth(annual - tax, lead=0.0),
        irr_pre_tax=returns(annual),
        irr_after_tax=returns(annual - tax),
    )
