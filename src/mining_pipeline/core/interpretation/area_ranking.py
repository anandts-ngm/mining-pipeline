"""Licences' areas ranked on one basis: the value with the chance of a deposit, after drilling
where the holes drilled in an area add evidence, with what else is known about each area beside
it.

An area's place is read from finished runs and never typed: its deposit models' relative
weights and support ratios (``interpretation.deposit-hypotheses``), its value before drilling and
go rule decision (``interpretation.deposit-value``), the drill calculation's target volumes and
test against the null, the drilled holes' readings and verdicts against the null
(``drilling.deposit-check``) and the best hole's value of information (``drilling.hole-value``).

The order is the deposit-value run's own, by mean value with the chance of a deposit at the base
rate of record, carried across licences: the mean is the expected value of a deposit of the
types ranked there, each holding one only with the chance a published deposit density gives the
area's ground, under the go rule's economics; the orders at each base rate and by the
conditional value (if a deposit is present) stand beside it. Where the holes drilled in an area
read evidence the deposit models score, the area is scored again with their readings in place
of the surface's readings of the same evidence (``drilled_update``), its weights after drilling
are valued as the run values them and the order is taken on that value, the order before
drilling beside it. A risk-neutral decision maker ranks prospects by their expected monetary value
(Allais 1957, who appraised exploration over the Algerian Sahara that way; Eidsvik, Mukerji and
Bhattacharjya 2015, chapter 3). The other quantities are shown beside the value and are never
weighed into one score with it: no published basis says how much a nat of divergence, a family
of evidence or a target volume is worth against a dollar of expected value.

How far an area's own evidence moved its deposit-model weights is the Kullback-Leibler
divergence of its relative weights from the licence's priors, KL(posterior || prior), in nats
(Kullback and Leibler 1951), the owner's choice of 23 November 2026: an area whose divergence is
near zero is ranked on its priors, the data having not yet spoken there. It is the divergence
the geological scenarios' weights report (``core.drilling.information.realised_information``);
the symmetric Jensen-Shannon divergence is for comparing two runs, not a posterior with its
prior.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import pandas as pd

from mining_pipeline.core.datasets.values import as_float
from mining_pipeline.core.drilling.information import realised_information
from mining_pipeline.core.interpretation.deposit_maps import FAMILIES, family_of

__all__ = [
    "DIVERGENCE_BASIS",
    "DRILLED",
    "DRILLED_VALUE_BASIS",
    "FAMILY_BASIS",
    "NULL_BASIS",
    "OTHER_ORDERS",
    "PRIOR_FLAG_BASIS",
    "PRIOR_FLAG_WORDS",
    "RANK_BASIS",
    "TIE_BASIS",
    "TRACE_BASIS",
    "VALUE",
    "basis_differences",
    "divergence",
    "families_observed",
    "holes_against_null",
    "holes_in_areas",
    "leading_model",
    "of_record",
    "rank_areas",
    "rests_on_prior",
]

RANK_BASIS = (
    "Areas are ranked by the mean of their value with the chance of a deposit, at the base rate "
    "the economic inputs decide by (base_rate), highest first: the expected after-tax value of a "
    "deposit of the types the deposit-hypotheses run ranks there, each type weighed by its "
    "relative weight times its chance of holding a deposit there (a published deposit density "
    "over the area's ground), as the deposit-value run ranks its own targets. Where the holes "
    "drilled in an area read evidence the deposit models score (its licence's deposit check "
    "read them), the relative weights are those after drilling, the area scored with the "
    "holes' readings in place of the surface's readings of the same evidence (the owner's "
    "decisions of 27 November 2026), and the value is taken on them; elsewhere they are the "
    "weights before drilling. The order by the value before drilling (rank_before_drilling) and how far "
    "drilling moved each area (rank_change) stand beside it. A risk-neutral decision maker "
    "ranks prospects by expected monetary value (Allais 1957, Management Science 3(4), 285-347, "
    "appraising exploration over the Algerian Sahara from deposits per km2 of explored ground; "
    "Eidsvik, Mukerji and Bhattacharjya 2015, Value of Information in the Earth Sciences, "
    "chapter 3), and the go rule's minimum value is a test on the same mean. The order at each "
    "base rate (rank_low, rank_high) and by the conditional value, what the area would be worth "
    "if it held a deposit (rank_conditional), stand beside it, after drilling where the rank "
    "is. Nothing else is weighed into the order: the divergence, the families of evidence, the "
    "drill calculation's targets, the holes' verdicts against the null and the value of a "
    "hole's information are shown beside the value, since no published basis prices them "
    "against it."
)
DRILLED_VALUE_BASIS = (
    "The value after drilling is the deposit-value run's valuation on the weights after "
    "drilling: each type's mean value and share paying at the area, and its chance of holding a "
    "deposit there given that it explains the area, as the run recorded them (target_types.csv), "
    "weighed by the type's relative weight after drilling, and judged by the run's own go rule. "
    "The mean, the lower P(economic) and the weight not valued are linear in the weights, as "
    "drilling.hole-value and the rank stability read them, so no economics is computed again; "
    "the P10, P50 and P90 and the chance of a deposit stand as the run gave them before "
    "drilling."
)
#: The value an area is ranked by.
VALUE = "value_mean_usd"
#: The prefix of an area's columns after drilling (``drilled_value_mean_usd``).
DRILLED = "drilled_"
#: The orders shown beside the ranking, by column: the value with the chance of a deposit at
#: each base rate, and the conditional value, each of record (``of_record``).
OTHER_ORDERS = {
    "rank_low": "value_mean_usd_low",
    "rank_high": "value_mean_usd_high",
    "rank_conditional": "conditional_value_mean_usd",
}
TIE_BASIS = (
    "Judgement: areas of equal mean are ordered by the lower bound of P(economic), the go "
    "rule's own first test, then by licence and area name so the order is reproducible."
)
DIVERGENCE_BASIS = (
    "KL(posterior || prior) in nats, sum w log(w / p) over the area's deposit models, w the "
    "relative weights the deposit-hypotheses run gives the area and p the licence's priors "
    "(Kullback and Leibler 1951, Annals of Mathematical Statistics 22, 79-86): how far the "
    "area's own evidence moved its weights, zero where nothing did, at most log(1 / p_min) "
    "(kl_ceiling_nats) where all the weight goes to the model of least prior. It says where "
    "the data have spoken, not whether they are right; the owner's choice of 23 November 2026, "
    "Jensen-Shannon being kept for symmetric comparisons of one run with another."
)
FAMILY_BASIS = (
    "The families of evidence the deposit maps read (magnetics, chargeability, resistivity, "
    "soils, rock chips, geology, satellite; deposit_maps.FAMILIES), counted where the "
    "deposit-hypotheses run scored at least one of the family's kinds at the area; a kind it "
    "set aside for want of a reliability (the satellite systems) is not counted."
)
TRACE_BASIS = (
    "A drilled hole lies in every area its trace passes through: the straight line, in plan, "
    "from its collar along its recorded azimuth and dip to its drilled length, as the deposit "
    "check draws it (its traces layer), crossing or touching the area's outline. A hole whose "
    "trace crosses two areas counts in both and is named in each (the owner's rule of 24 "
    "November 2026, in place of the area holding the collar); a hole whose trace reaches no "
    "area is listed with its licence."
)
NULL_BASIS = (
    "Each drilled hole in the area, set against the null that knows no deposit (Mern et al. "
    "2024, arXiv:2410.10610): the log support ratio of the area's leading deposit model against "
    "the null, summed over the area's holes, below zero where the null explains them better; "
    "and whether the check falsifies that model over every hole of the licence."
)
PRIOR_FLAG_BASIS = (
    "An area rests mostly on prior assumptions where its divergence is below the processing "
    "standard's share of its ceiling (prior_flag_share, a judgement with no published basis, "
    "the owner's decision of 24 November 2026): the data have moved its deposit-model weights "
    "little, so its place is mostly what the licence's priors give it. The flag stands beside "
    "the value and changes no rank."
)
#: What the flag says, in the words a reader of the table, map and page is given.
PRIOR_FLAG_WORDS = "rests mostly on prior assumptions; the data have moved it little"


def divergence(weights: Mapping[str, float], priors: Mapping[str, float]) -> tuple[float, float]:
    """KL(weights || priors) in nats over the same models, and its ceiling log(1 / p_min)."""

    if set(weights) != set(priors):
        raise ValueError(
            f"weights over {sorted(weights)} cannot be compared with priors over {sorted(priors)}"
        )
    keys = sorted(priors)
    least = min(float(priors[key]) for key in keys)
    if least <= 0:
        raise ValueError("every prior must be positive")
    return (
        realised_information([weights[key] for key in keys], [priors[key] for key in keys]),
        math.log(sum(float(priors[key]) for key in keys) / least),
    )


def families_observed(evidence: Iterable[str]) -> tuple[str, ...]:
    """The families (in ``FAMILIES`` order) holding at least one of the observed kinds of
    ``evidence`` (``magnetic``, ``geochemistry:<model>``, ...)."""

    found = {family_of(str(name)) for name in evidence}
    return tuple(family for family in FAMILIES if family in found)


def leading_model(weights: Mapping[str, float], barren: str) -> str | None:
    """The deposit model of greatest relative weight other than barren ground; none where only
    barren ground is ranked."""

    deposits = {key: value for key, value in weights.items() if key != barren}
    return max(deposits, key=lambda key: (deposits[key], key)) if deposits else None


def _finite(value) -> bool:
    if value is None:
        return False
    try:
        return math.isfinite(float(value))
    except TypeError, ValueError:
        return False


def of_record(row: Mapping[str, Any], column: str) -> Any:
    """An area's ``column`` as the ranking ranks it: after drilling (``drilled_<column>``) where
    the holes drilled in it add a reading, else before drilling (``column``)."""

    drilled = row.get(DRILLED + column)
    return drilled if _finite(drilled) else row.get(column)


def rank_areas(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``rows`` with ``rank`` (1 the highest mean value of record, ``of_record``) and
    ``rank_in_licence``, the place of each row with the columns of ``OTHER_ORDERS`` of record in
    each of those orders, and its place by the value before drilling (``rank_before_drilling``)
    with how far drilling moved it up (``rank_change``, the place before less the place of
    record); a row without a finite ``value_mean_usd`` (its licence lacks a deposit-value run)
    has none and follows the ranked rows, in the order given."""

    def order(found, column: str, record: bool = True):
        def value(row, name: str):
            return of_record(row, name) if record else row.get(name)

        return sorted(
            (row for row in found if _finite(value(row, column))),
            key=lambda row: (
                -float(value(row, column)),
                -float(value(row, "p_economic_low") or 0.0),
                str(row["licence"]),
                str(row["area"]),
            ),
        )

    ranked = order([dict(row) for row in rows if _finite(row.get("value_mean_usd"))], VALUE)
    within: Counter[str] = Counter()
    for place, row in enumerate(ranked, start=1):
        within[row["licence"]] += 1
        row["rank"] = place
        row["rank_in_licence"] = within[row["licence"]]
    for name, column in OTHER_ORDERS.items():
        for place, row in enumerate(order(ranked, column), start=1):
            row[name] = place
    for place, row in enumerate(order(ranked, VALUE, record=False), start=1):
        row["rank_before_drilling"] = place
        row["rank_change"] = place - row["rank"]
    rest = [
        dict(row, rank=None, rank_in_licence=None)
        for row in rows
        if not _finite(row.get("value_mean_usd"))
    ]
    return ranked + rest


def rests_on_prior(kl: float, ceiling: float, share: float) -> bool:
    """Whether an area's ranking rests mostly on the priors: its divergence ``kl`` is below
    ``share`` of its ``ceiling`` (``PRIOR_FLAG_BASIS``)."""

    return kl < share * ceiling


def holes_in_areas(traces: Mapping[str, Any], areas: Mapping[str, Any]) -> dict[str, list[str]]:
    """Each area's drilled holes: every hole whose trace, in plan, passes through or touches the
    area's outline, in the order of ``traces`` (hole id -> line); an area no trace reaches has
    no entry. A hole whose trace crosses several areas lies in each (``TRACE_BASIS``)."""

    found: dict[str, list[str]] = {}
    for area, outline in areas.items():
        holes = [
            str(hole)
            for hole, line in traces.items()
            if line is not None and not line.is_empty and line.intersects(outline)
        ]
        if holes:
            found[str(area)] = holes
    return found


def holes_against_null(
    placed: Mapping[str, Sequence[str]],
    verdicts: pd.DataFrame,
    references: pd.DataFrame,
    falsified: Mapping[str, bool],
    leading: Mapping[str, str | None],
    campaigns: Mapping[str, str] | None = None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Each area's drilled holes set against the null, and one row per hole and area.

    ``placed`` gives each area's holes (:func:`holes_in_areas`); ``verdicts`` is a deposit
    check's ``hole_verdicts.csv``, read for the model each hole's own evidence favours;
    ``references`` its ``models_vs_references.csv``; ``falsified`` whether the check falsifies
    each model against the null over every hole; ``leading`` each area's leading deposit
    model; ``campaigns`` each hole's campaign (``historical`` or ``recent``, the check's), so an
    area names its historical holes (``historical_holes``) and each hole's row its campaign. A
    hole in several areas is set against each area's leading model in turn, and each of its rows
    names every area it lies in (``areas_crossed``).
    """

    campaigns = campaigns or {}

    # A hole's own evidence favours one model whatever prediction it is set against.
    first = verdicts.drop_duplicates("hole_id")
    favours = first.set_index(first["hole_id"].astype(str))
    crossed: dict[str, list[str]] = {}
    for area, holes in placed.items():
        for hole in holes:
            crossed.setdefault(hole, []).append(area)
    readable = {"hole_id", "model", "log_support_ratio_vs_null"} <= set(references.columns)
    rows: list[dict[str, Any]] = []
    areas: dict[str, dict[str, Any]] = {}
    for area, holes in placed.items():
        model = leading.get(area)
        scored: list[float] = []
        favoured: Counter[str] = Counter()
        for hole in holes:
            against = (
                references[(references["hole_id"] == hole) & (references["model"] == model)]
                if readable
                else references.iloc[0:0]
            )
            log_factor = (
                float(against["log_support_ratio_vs_null"].iloc[0]) if len(against) else math.nan
            )
            if math.isfinite(log_factor):
                scored.append(log_factor)
            top = str(favours.at[hole, "hole_top"]) if hole in favours.index else "unchecked"
            favoured[top] += 1
            rows.append(
                {
                    "area": area,
                    "hole_id": hole,
                    "campaign": campaigns.get(hole),
                    "areas_crossed": ", ".join(crossed[hole]),
                    "hole_favours": top,
                    "hole_support_ratio_vs_barren": as_float(
                        favours.at[hole, "hole_top_support_ratio"]
                        if hole in favours.index
                        else math.nan
                    ),
                    "area_leading_model": model,
                    "leading_log_support_ratio_vs_null": log_factor,
                    "leading_below_null": bool(log_factor < 0)
                    if math.isfinite(log_factor)
                    else None,
                }
            )
        top, count = favoured.most_common(1)[0]
        total = math.fsum(scored) if scored else math.nan
        areas[area] = {
            "holes": list(holes),
            "historical_holes": ", ".join(
                hole for hole in holes if campaigns.get(hole) == "historical"
            ),
            "holes_also_in": ", ".join(
                f"{hole} ({', '.join(other for other in crossed[hole] if other != area)})"
                for hole in holes
                if len(crossed[hole]) > 1
            ),
            "leading_log_support_ratio_vs_null": total,
            "leading_below_null": bool(total < 0) if scored else None,
            "leading_falsified_over_licence": bool(falsified.get(model, False)) if model else None,
            "holes_favour": f"{top} ({count} of {len(holes)})",
        }
    return areas, rows


def basis_differences(
    catalogues: Mapping[str, str], economics: Mapping[str, pd.DataFrame]
) -> list[str]:
    """Why the runs given do not stand on one basis: deposit-hypotheses runs and deposit checks
    (by id) scored with other catalogue versions, whose levels and rows would not be read
    alike, or deposit-value runs valued with other economic inputs (the prices, costs, go rule
    and drilling costs, each table's ``input`` and ``value``)."""

    found = []
    if len(set(catalogues.values())) > 1:
        found.append(
            "the deposit-hypotheses runs and deposit checks were scored with other catalogue "
            "versions: "
            + ", ".join(f"{run} {version}" for run, version in sorted(catalogues.items()))
        )
    tables = {
        run: frame[["input", "value"]].astype(str).sort_values("input").reset_index(drop=True)
        for run, frame in economics.items()
    }
    if tables:
        first, *others = sorted(tables)
        for run in others:
            if not tables[run].equals(tables[first]):
                found.append(f"{run} was valued with other economic inputs than {first}")
    return found
