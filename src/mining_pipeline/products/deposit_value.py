"""The outputs of ``interpretation.deposit-value``: each area and body ranked by its value before
drilling with the chance that it holds a deposit at all, with its go/no-go under a low and a high
published base rate, and its conditional value (if it held a deposit) beside them.

Written to ``package/`` beside the operation's records, the way every package writes
(``package_outputs``):

- ``<stem>.gpkg``: the areas and the bodies' plan footprints of the deposit-hypotheses run, each
  with its value, probability of being economic, decision and the condition that decided it
  (``decision_basis``: the go floor, the exploration band or the exploration floor), styled by
  the decision;
- ``tables/area_values.csv`` and ``tables/body_values.csv``: every target ranked by its mean
  value with the chance of a deposit at the base rate the go rule decides by, with its value and
  decision under each base rate (``_<rate>``) and its conditional value and decision
  (``conditional_``); ``tables/target_types.csv``: each target's types with their relative weight
  and weighted support ratio against barren ground, the mining method, the share of a type's draws that pay,
  its mean value, and its chance of holding a deposit under each base rate;
  ``tables/type_values.csv``: each deposit type's valuation by each method, or why it has none;
  ``tables/economic_inputs.csv``: every declared price, recovery, cost, rate and threshold with
  its source and review state;
- ``<stem>_Draws.parquet``: every draw of every valued type by each method it may be mined by:
  its grade-tonnage model, tonnage and grades, production rate, life, initial capital, yearly
  operating cash flow and income tax, closure cost, pre-tax and after-tax net present value at
  the decision, after-tax net present value at the start of construction, internal rate of
  return, and value;
- ``<stem>.xlsx``, ``<stem>_Summary.md``, ``<stem>_Facts.json``, ``<stem>_Sources.csv``,
  ``<stem>.qgz`` and ``<stem>_Index.json``.

The types are presented as the deposit-hypotheses package presents them: each by its relative
weight (the run's posterior) and its weighted support ratio against barren ground, never as a probability
of discovery; the probability of being economic is stated as computed over those weights.
Nothing here computes a value: the draws, the chances of a deposit and the mixtures are the
workflow's.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.renamed_keys import read_record, read_table
from mining_pipeline.core.datasets.run_folders import run_folder
from mining_pipeline.core.economics.deposit_value import P_GIVEN_DEPOSIT, P_GIVEN_DEPOSIT_MEANING
from mining_pipeline.core.economics.information_value import TargetEconomics
from mining_pipeline.core.economics.mine_economics import BASE_RATES
from mining_pipeline.products import package_outputs, sheet_package
from mining_pipeline.products.deposit_hypotheses import factor_text

__all__ = [
    "BARREN_FLOOR",
    "CAPPED_RULE",
    "CONDITIONAL_COLUMNS",
    "DECISIONS",
    "DECISION_READS",
    "DRAWS",
    "EXISTENCE_RULE",
    "FOLDER",
    "MINE_MODEL",
    "MIX_COLUMNS",
    "QUALIFICATION",
    "RATE_COLUMNS",
    "RECORD_COLUMNS",
    "ValueRun",
    "DECISION_COLOURS",
    "decision_colours",
    "decision_style",
    "economic_inputs",
    "mine_model",
    "read_results",
    "value_columns",
    "write_values",
]

FOLDER = package_outputs.FOLDER
QUALIFICATION = (
    "Value before drilling with the chance of a deposit: each type the deposit-hypotheses run "
    "ranks holds a deposit at the target only with the chance that a published deposit density "
    "of the type gives the target's ground, shown under a low and a high base rate; the "
    "conditional value beside it is what a deposit of each type would be worth if the target "
    "holds one. A deposit is drawn from the published USGS grade-tonnage models of its type, "
    "never from the target's geophysics, each draw truncated at the largest recorded "
    "deposit of its model (or a declared percentile where none is published), and valued as a "
    "simple mine: a production rate and life from the drawn tonnage by a published "
    "capacity-tonnage relation, initial capital scaled from published studies by that rate, "
    "recovered metal at a fixed real price less mining and processing cost, sustaining capital, "
    "the Mongolian royalty with its surtax and corporate income tax, discounted at a real rate "
    "to the decision to pursue the target, a declared lead time before construction starts (no "
    "smelter terms or financing). A deposit whose after-tax net present "
    "value is not positive would not be built and is worth nothing; it is economic where that "
    "value is positive. The types are mixed by the run's relative weights, its posterior under the "
    "catalogue's drafted likelihoods and the licence's priors, which rank explanations for the "
    "owner's review and are not probabilities of discovery; each type also carries its weighted support "
    "ratio against barren ground. The probability of being economic (P(economic), as bounds) is "
    "computed over those relative weights, so it holds only as far as the drafted likelihoods and "
    "the priors do. Nothing here is a resource or a reserve."
)
#: How the chance of a deposit enters the value, as the facts and the summary state it.
EXISTENCE_RULE = (
    "Each type that explains a target holds a deposit of its grade-tonnage population only with "
    "the chance that the target's ground holds one, as the USGS three-part assessment puts the "
    "number of deposits between a type and its grade-tonnage draws (Singer 1993; Singer and "
    "Menzie 2010). The chance comes from a published deposit density of the type, D deposits "
    "per km2 of ground permissive for it, counted in well-explored control areas (Singer et al. "
    "2001, USGS Professional Paper 1640-A, Table 1; Singer et al. 2005, Economic Geology 100, "
    "491-514), and from the ground the deposit's counted location may lie in, A km2: the "
    "target's plan outline (an area's outline, a body's footprint) grown by the type's reach, "
    "because a density counts each deposit as one point while the deposit occupies ground "
    "around it. The deposits fall as a Poisson process (Allais 1957), so the ground holds at "
    "least one with chance 1 - exp(-D x A), a larger chance for a larger target. That chance "
    "holds before any of the target's evidence, as the licence's prior that the target is a "
    "system of the type does, so the chance of a deposit given the type is their ratio, at most "
    "one, and the target holds a deposit of the type with its relative weight times that ratio: "
    "the base rate where the evidence says nothing, moved as the evidence moves the type's "
    "weight. A target is valued as holding at most one deposit of each type, so where D x A is "
    "not small its value is a lower bound."
)
#: What each test of the go rule reads, as the facts and the summary state it.
DECISION_READS = (
    P_GIVEN_DEPOSIT_MEANING
    + " The floors judge the mix of types that explain the target, which the chance of a "
    "deposit does not change. The rule's minimum value reads the mean value with the chance of "
    "a deposit: whether pursuing the target is worth what that costs. Every decision is shown "
    "under the low and the high base rate; the decision of record is the one at the base rate "
    "the economic inputs decide by (existence.decided_by), and the conditional decision, the "
    "same rule on the conditional value, stands beside them."
)
#: Why barren ground's floor in the licences' priors no longer sets a value.
BARREN_FLOOR = (
    "Barren ground's least prior of one half (the catalogue's priors.barren.minimum) no longer "
    "keeps a value small; the published deposit density does. With the chance of a deposit, a "
    "target holds a deposit of type t with the base rate times t's weighted support ratio against barren "
    "ground over the sum of every model's prior times its support ratio (at most t's relative "
    "weight), so barren ground's prior enters only through that sum and changes nothing where "
    "the evidence says nothing. It still sets how the relative weights rank the explanations, "
    "and with them the conditional value."
)
#: How the deposits are drawn by default, as the facts and the summary state it.
DRAWS = (
    "Draws: tonnage and each grade from the model's fitted distribution, independently, each "
    "truncated at its ceiling (the largest recorded deposit, else the declared percentile): a "
    "draw beyond it is drawn again between the highest printed percentile below the ceiling and "
    "the ceiling, so every printed percentile below the ceiling is reproduced."
)
#: The mine each draw is valued as (``core.economics.cash_flow``), as the facts and the summary
#: state it.
MINE_MODEL = (
    "Rate: the mining method's capacity-tonnage relation (production.<method>) on the drawn "
    "tonnage; life: the tonnage over the rate.",
    "Initial capital: the method's mining capital plus the process route's plant and site "
    "capital, each a published study's capital times (rate / the study's capacity) raised to "
    "that part's own exponent (capital.mining.<method>, capital.processing.<route>).",
    "Operating cash flow a year: the rate times the net value of a tonne (recovered metal at its "
    "price less royalty and surtax) less the mining and processing cost and the sustaining "
    "capital per tonne.",
    "Income tax a year: the declared brackets on the operating cash flow less the initial "
    "capital depreciated straight-line over the life; none on a loss.",
    "Schedule: construction starts the lead time (finance.lead_time_years) after the decision; "
    "the initial capital is spent evenly over the construction years, then constant production "
    "for the life, and the closure cost (a share of the initial capital) at its end; real terms, "
    "each cash flow at the end of its year, discounted at the real rate to the decision.",
    DRAWS,
    "Value of a draw: its after-tax net present value where positive, zero where the deposit "
    "would not be built; economic where the after-tax net present value is positive.",
)
DECISIONS = ("go", "undecided", "no-go")


def mine_model(settings: Mapping[str, Any]) -> list[str]:
    """:data:`MINE_MODEL` with its account of the draws as the run's ``settings`` took them:
    the default's words, or those of its own random streams and declared grade dependences
    (``deposit_value.DrawOptions``)."""

    streams = settings.get("draw_streams", "shared")
    dependence = settings.get("grade_dependence") or []
    if streams == "shared" and not dependence:
        return list(MINE_MODEL)
    paired = "; ".join(
        f"{item['model']} {item['commodity']} at a log correlation of "
        f"{item['log_correlation']:g} ({item['source']})"
        for item in dependence
    )
    words = (
        "Draws: tonnage and each grade from the model's fitted distribution, each truncated at "
        "its ceiling (the largest recorded deposit, else the declared percentile): a draw beyond "
        "it is drawn again between the highest printed percentile below the ceiling and the "
        "ceiling, so every printed percentile below the ceiling is reproduced."
    )
    if streams == "per_quantity":
        words += (
            " Each quantity takes its random numbers from a generator of its own, seeded from "
            "the seed, the model and the quantity, so they do not depend on the order or number "
            "of a model's grades."
        )
    words += (
        f" A declared grade is drawn against tonnage: its own draws, every one kept, reordered "
        f"among the deposits reporting it to the declared correlation of the logs by rank "
        f"(Iman and Conover 1982): {paired}. Every other grade is drawn on its own."
        if dependence
        else " Tonnage and the grades are drawn on their own, as the USGS simulators draw them."
    )
    return [words if line == DRAWS else line for line in MINE_MODEL]


#: The value of record: the columns of the base rate the go rule decides by, unsuffixed.
RECORD_COLUMNS = (
    "decision",
    "decision_basis",
    "value_mean_usd",
    "value_p10_usd",
    "value_p50_usd",
    "value_p90_usd",
    "p_deposit",
)
#: A target's columns under each base rate, suffixed ``_<rate>``, by the name the mixture
#: (``deposit_value.target_value``) gives them: with the chance of a deposit its P(economic) is
#: the chance of an economic deposit.
RATE_COLUMNS = {
    "decision": "decision",
    "decision_basis": "decision_basis",
    "value_mean_usd": "value_mean_usd",
    "value_p10_usd": "value_p10_usd",
    "value_p50_usd": "value_p50_usd",
    "value_p90_usd": "value_p90_usd",
    "p_deposit": "p_deposit",
    "p_economic_deposit": "p_economic_low",
    "p_economic_deposit_upper": "p_economic_high",
}
#: The conditional value and decision, prefixed ``conditional_``.
CONDITIONAL_COLUMNS = (
    "decision",
    "decision_basis",
    "value_mean_usd",
    "value_p10_usd",
    "value_p50_usd",
    "value_p90_usd",
)
#: The shares of the relative weight the go rule's floors read, which the chance of a deposit
#: does not change.
MIX_COLUMNS = (
    "p_economic_low",
    "p_economic_high",
    "weight_valued",
    "weight_worthless",
    "weight_not_valued",
)


def value_columns(item: Mapping[str, Any]) -> dict[str, Any]:
    """A valued target's columns (one of the workflow's targets): the value of record, its value
    under each base rate, its conditional value and the shares of its relative weight."""

    conditional, rates = item["conditional"], item["existence"]
    decided = rates[item["base_rate"]]
    row: dict[str, Any] = {name: decided[name] for name in RECORD_COLUMNS}
    # The chance of an economic deposit at the base rate of record, beside the decision it does
    # not decide (``deposit_value.P_GIVEN_DEPOSIT_MEANING``).
    row["p_economic_deposit"] = decided["p_economic_low"]
    row["base_rate"] = item["base_rate"]
    for rate in BASE_RATES:
        row |= {f"{name}_{rate}": rates[rate][key] for name, key in RATE_COLUMNS.items()}
        row[f"types_capped_{rate}"] = "; ".join(_capped(rates[rate]["types"]))
    row |= {f"conditional_{name}": conditional[name] for name in CONDITIONAL_COLUMNS}
    row |= {name: conditional[name] for name in MIX_COLUMNS}
    return row


def _capped(chances: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """The types whose base rate over the target's ground exceeds their prior, so their chance
    of a deposit given the type is capped at one (``deposit_value.existence_capped``)."""

    return sorted(key for key, item in chances.items() if item.get("capped"))


def _capped_count(targets: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    """At each base rate, how many of the targets' type rows are capped and on how many
    targets."""

    found = {}
    for rate in BASE_RATES:
        per_target = [len(_capped(item["existence"][rate]["types"])) for item in targets]
        found[rate] = {
            "type_rows": sum(per_target),
            "targets": sum(1 for count in per_target if count),
        }
    return found


def _millions(value: float) -> str:
    return f"{value / 1e6:,.1f}" if math.isfinite(value) else "n/a"


def _ranked(targets: Sequence[Mapping[str, Any]], kind: str, labels, areas) -> pd.DataFrame:
    rows = []
    for item in targets:
        if item["kind"] != kind:
            continue
        weights = item["weights"]
        top = max(weights, key=weights.__getitem__)
        rows.append(
            {
                "target": item["target"],
                "area": areas.get(item["target"], item["target"] if kind == "area" else None),
                **value_columns(item),
                "area_km2": item["area_km2"],
                "top_type": top,
                "top_label": labels[top],
                "top_weight": weights[top],
                "top_support_ratio": item["support_ratios"][top],
                "depth_to_top_m": item["depth_to_top_m"],
            }
        )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    conditional = frame["conditional_value_mean_usd"].rank(ascending=False, method="first")
    frame = frame.assign(conditional_rank=conditional.astype(int))
    frame = frame.sort_values("value_mean_usd", ascending=False, kind="stable")
    return frame.assign(rank=range(1, len(frame) + 1)).reset_index(drop=True)


def _target_types(targets, types, mapped, worthless, labels) -> pd.DataFrame:
    rows = []
    for item in targets:
        for key, weight in sorted(item["weights"].items(), key=lambda kv: -kv[1]):
            row: dict[str, Any] = {
                "target": item["target"],
                "kind": item["kind"],
                "type": key,
                "label": labels[key],
                "relative_weight": weight,
                "support_ratio_vs_barren": item["support_ratios"][key],
            }
            if key in types:
                method = item["methods"][key]
                summary = types[key].summary(method)
                row.update(
                    valued="valued",
                    method=method,
                    p_economic_given_type=summary["p_economic"],
                    value_mean_given_type_usd=summary["value_mean_usd"],
                    npv_after_tax_p50_given_type_usd=summary["npv_after_tax_p50_usd"],
                    contribution_usd=weight * summary["value_mean_usd"],
                )
            else:
                row.update(
                    valued="worthless" if key in worthless else "not valued",
                    reason=mapped[key][1],
                )
            if key not in worthless:
                row.update(
                    _existence_columns(item, key, weight, row.get("value_mean_given_type_usd"))
                )
            rows.append(row)
    return pd.DataFrame(rows)


def _existence_columns(item, key: str, weight: float, worth: float | None) -> dict[str, Any]:
    """A type's chance of holding a deposit at the target under each base rate: its prior, reach
    and the ground it may lie in, the density, the chance that the ground holds a deposit, that
    given the type, the chance that the target holds a deposit of the type (its relative weight
    times that) and, for a valued type, what it adds to the target's value."""

    first = item["existence"][BASE_RATES[0]]["types"][key]
    found: dict[str, Any] = {
        "prior": first["prior"],
        "reach_km": first["reach_km"],
        "reach_area_km2": first["reach_area_km2"],
    }
    for rate in BASE_RATES:
        chances = item["existence"][rate]["types"][key]
        found[f"density_per_km2_{rate}"] = chances["density_per_km2"]
        found[f"deposit_chance_{rate}"] = chances["deposit_chance"]
        found[f"existence_given_type_{rate}"] = chances["given_type"]
        found[f"deposit_chance_over_prior_{rate}"] = chances["ratio_to_prior"]
        found[f"existence_capped_{rate}"] = chances["capped"]
        found[f"p_deposit_{rate}"] = weight * chances["given_type"]
        if worth is not None:
            found[f"contribution_usd_{rate}"] = weight * chances["given_type"] * worth
    return found


def _type_values(types, mapped, worthless, labels) -> pd.DataFrame:
    rows = []
    for key, (models, basis) in mapped.items():
        if key not in types:
            rows.append(
                {
                    "type": key,
                    "label": labels[key],
                    "valued": "worthless" if key in worthless else "not valued",
                    "basis": basis,
                }
            )
            continue
        for method in types[key].value_usd:
            rows.append(
                {
                    "type": key,
                    "label": labels[key],
                    "valued": "valued",
                    "method": method,
                    "grade_tonnage_models": ", ".join(m.key for m in models),
                    "draws": len(types[key].tonnage_mt),
                    **types[key].summary(method),
                    "basis": basis,
                    "notes": "; ".join(types[key].notes),
                }
            )
    return pd.DataFrame(rows)


def _draws(types) -> pd.DataFrame:
    """Every draw of every valued type by each method it may be mined by, with its mine."""

    frames = []
    for key, item in types.items():
        for method in item.value_usd:
            columns = item.draws(method)
            frame = pd.DataFrame(columns)
            frame.insert(0, "draw", range(len(frame)))
            frame.insert(0, "method", method)
            frame.insert(0, "type", key)
            frames.append(frame)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def economic_inputs(economics) -> pd.DataFrame:
    """Every declared economic input with its value, unit, period, product, source and review."""

    rows = []
    for name, item in economics.values().items():
        value = getattr(item, "value", None)
        if hasattr(item, "schedule_text"):
            value = item.schedule_text()
        rows.append(
            {
                "input": name,
                "value": value,
                "unit": getattr(item, "unit", None),
                "period": getattr(item, "period", None),
                "product": getattr(item, "product", None),
                "source": item.source,
                "review": item.review,
            }
        )
    return pd.DataFrame(rows)


#: The colour each go rule decision is drawn in, from Okabe and Ito's colour-universal-design
#: palette (Okabe and Ito 2008, Color Universal Design; Wong 2011, Nature Methods 8, 441): go
#: blue, undecided orange, no-go vermillion. Readers with protan or deutan colour vision tell
#: every two apart (at least 13 apart in OKLab x 100 as such a reader sees them), where tab10's
#: orange and green, drawn before 24 November 2026, were 0.7 apart for a protanope.
DECISION_COLOURS = {"go": "#0072B2", "undecided": "#E69F00", "no-go": "#D55E00"}
#: The decision drawn hatched as well as coloured, so it is not read from colour alone.
HATCHED = "no-go"


def decision_colours() -> dict[str, str]:
    """The colour each go rule decision is drawn in, on every layer and sheet that draws one."""

    return dict(DECISION_COLOURS)


def decision_style(colours: Mapping[str, str] | None = None, *, width_mm: float = 0.4) -> str:
    """A QGIS style of polygons categorised by their ``decision``, each in its colour
    (``colours``, :func:`decision_colours` by default), ``HATCHED`` drawn as hatching rather
    than a fill."""

    from mining_pipeline.products.qgis_project import categorized_qml, polygon_fill, qgis_rgba

    categories = []
    for decision, colour in (colours or decision_colours()).items():
        hatched = decision == HATCHED
        fill = polygon_fill(
            qgis_rgba(colour, 1.0 if hatched else 110 / 255),
            qgis_rgba(colour),
            width_mm,
            style="b_diagonal" if hatched else "solid",
        )
        categories.append((decision, decision, fill))
    return categorized_qml("decision", categories, geometry_type=2)


def _layer(frame: pd.DataFrame, features, epsg: int):
    import geopandas as gpd

    if frame.empty:
        return gpd.GeoDataFrame(frame, geometry=[], crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
    shapes = dict(zip(features["target"].astype(str), features.geometry, strict=True))
    # The label names the decision as well as the target, so it is never read from colour alone.
    labelled = frame.assign(
        label=frame["target"].astype(str) + " (" + frame["decision"].astype(str) + ")"
    )
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        labelled, geometry=[shapes[str(name)] for name in frame["target"]], crs=f"EPSG:{epsg}"
    )


def _chance(value: float) -> str:
    """A chance as a reader takes it in: two significant figures, small ones in scientific
    notation, since the chance of a deposit at a small target can be a few in a million."""

    if not math.isfinite(value):
        return "n/a"
    return f"{value:.2f}" if value >= 0.01 or value == 0 else f"{value:.1e}"


#: What a capped chance of a deposit means, as the facts and the summary state it.
CAPPED_RULE = (
    "Where a type's base rate over a target's ground exceeds the type's prior, the chance of a "
    "deposit given the type is capped at one (existence_capped_<rate> in target_types.csv, "
    "types_capped_<rate> in the value tables). Every deposit lies in a system of its type, so on "
    "the same ground the chance of a deposit cannot exceed the chance of a system: there the "
    "declared density and the licence's prior conflict, ground with no evidence holds a deposit "
    "of the type at the prior rather than at the base rate, and the value no longer moves with "
    "the density. Such a value is a scenario, not a probability; the conflict is between the "
    "event, the ground and the counting unit the density was published for and those it is read "
    "over here, which the cap does not resolve."
)


def _capped_words(capped: Mapping[str, Mapping[str, int]]) -> str:
    counts = "; ".join(
        f"at the {rate} base rate {item['type_rows']} type rows of {item['targets']} targets"
        for rate, item in capped.items()
    )
    return f"{CAPPED_RULE} Capped: {counts}."


def _summary(project, status, rule, areas, bodies, type_values, existence, capped, mine) -> str:
    decided = existence["decided_by"]["value"]
    lines = [f"# {project}: value before drilling", "", status, "", QUALIFICATION, ""]
    lines += [
        "## The chance of a deposit",
        "",
        EXISTENCE_RULE,
        "",
        BARREN_FLOOR,
        "",
        "| Deposit type | Low base rate (deposits/km2) | High base rate (deposits/km2) | "
        "Reach (km) |",
        "|---|---|---|---|",
        *(
            f"| {key} | {item['low']['value']:g} | {item['high']['value']:g} | "
            f"{item['reach_km']['value']:g} |"
            for key, item in existence["densities"].items()
        ),
        "",
        _capped_words(capped),
        "",
        "## The go rule",
        "",
        DECISION_READS,
        "",
        *(f"- **{name}**: {text}." for name, text in rule["states"].items()),
        "",
        "Resource definition asks for stronger support than further exploration, and the margin "
        "keeps a go from resting on a P(economic) that a small change in the inputs would take "
        "back below the resource floor. A deposit's value is its after-tax net present value "
        "where positive and zero where it would not be built. P(economic) is computed over the "
        "relative weights of the deposit-hypotheses run (its posterior under drafted likelihoods "
        "and the priors), not over probabilities of discovery.",
        "",
        f"## Areas, by mean value with the chance of a deposit at the {decided} base rate",
        "",
        "| Rank | Area | Decision, low | Decision, high | Decision, conditional | Mean, low "
        "(USD M) | Mean, high (USD M) | Mean, conditional (USD M) | P(deposit), low-high | "
        f"{P_GIVEN_DEPOSIT} (the rule's floors), over the weights | chance of an economic "
        "deposit, low-high (read by no rule) | Area (km2) | Top type (relative weight, weighted support "
        "ratio against barren ground) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in areas.itertuples():
        lines.append(
            f"| {row.rank} | {row.target} | {row.decision_low} | {row.decision_high} | "
            f"{row.conditional_decision} | {_millions(row.value_mean_usd_low)} | "
            f"{_millions(row.value_mean_usd_high)} | {_millions(row.conditional_value_mean_usd)} "
            f"| {_chance(row.p_deposit_low)}-{_chance(row.p_deposit_high)} | "
            f"{row.p_economic_low:.2f}-{row.p_economic_high:.2f} | "
            f"{_chance(row.p_economic_deposit_low)}-{_chance(row.p_economic_deposit_high)} | "
            f"{row.area_km2:.2f} | "
            f"{row.top_label} ({row.top_weight:.2f}, {factor_text(row.top_support_ratio)}) |"
        )
    lines += [
        "",
        f"Why each area is decided as it is at the {decided} base rate:",
        "",
        *(f"- {row.target}: {row.decision} ({row.decision_basis})." for row in areas.itertuples()),
    ]
    lines += ["", "## Mine model", "", *(f"- {line}" for line in mine)]
    lines += ["", "## Deposit types", ""]
    valued = type_values[type_values["valued"] == "valued"]
    for row in valued.itertuples():
        irr = row.irr_after_tax_p50_economic
        lines.append(
            f"- {row.label}, {row.method.replace('_', ' ')}: after-tax NPV positive in "
            f"{row.p_economic:.0%} of draws (pre-tax {row.p_pre_tax_positive:.0%}); after-tax NPV "
            f"P10-P50-P90 USD {_millions(row.npv_after_tax_p10_usd)} to "
            f"{_millions(row.npv_after_tax_p50_usd)} to {_millions(row.npv_after_tax_p90_usd)} M "
            f"(pre-tax median {_millions(row.npv_pre_tax_p50_usd)} M), mean value USD "
            f"{_millions(row.value_mean_usd)} M. Median draw: {row.tonnage_p50_mt:,.1f} Mt mined "
            f"at {row.rate_p50_mtpa:,.2f} Mt a year for {row.life_p50_years:,.1f} years on USD "
            f"{_millions(row.initial_capital_p50_usd)} M of initial capital, net USD "
            f"{row.net_per_t_p50_usd:,.0f}/t against a cost leaving USD "
            f"{row.margin_per_t_p50_usd:,.0f}/t"
            + (f"; after-tax IRR of the economic draws {irr:.0%}" if math.isfinite(irr) else "")
            + f" ({row.grade_tonnage_models})."
        )
    for row in type_values[type_values["valued"] != "valued"].itertuples():
        lines.append(f"- {row.label}: {row.valued}. {row.basis}")
    if not bodies.empty:
        counts = {
            column: bodies[column].value_counts()
            for column in ("decision_low", "decision_high", "conditional_decision")
        }
        lines += [
            "",
            "## Bodies",
            "",
            f"{len(bodies)} bodies, "
            + "; ".join(
                f"{label}: " + ", ".join(f"{counts[column].get(d, 0)} {d}" for d in DECISIONS)
                for column, label in (
                    ("decision_low", "at the low base rate"),
                    ("decision_high", "at the high base rate"),
                    ("conditional_decision", "conditional"),
                )
            )
            + f". The ten of highest mean value at the {decided} base rate:",
            "",
        ]
        for row in bodies.head(10).itertuples():
            area = row.area if isinstance(row.area, str) else "no detail area"
            lines.append(
                f"- {row.target} ({area}): {row.decision_low} at the low base rate, "
                f"{row.decision_high} at the high, {row.conditional_decision} conditional; mean "
                f"USD {_millions(row.value_mean_usd_low)} M, "
                f"{_millions(row.value_mean_usd_high)} M and "
                f"{_millions(row.conditional_value_mean_usd)} M; P(deposit) "
                f"{_chance(row.p_deposit_low)}-{_chance(row.p_deposit_high)}; top {row.top_label}."
            )
    return "\n".join(lines) + "\n"


def write_values(
    output: Path,
    *,
    project: str,
    epsg: int,
    run,
    compiled,
    library,
    economics,
    mapped: Mapping[str, tuple[Sequence[Any], str]],
    worthless: set[str],
    types: Mapping[str, Any],
    targets: Sequence[Mapping[str, Any]],
    settings: Mapping[str, Any],
    provenance: tuple[Sequence[Any], Sequence[Any]],
) -> dict[str, Any]:
    """Write every output of the valued ``targets`` to ``output/package`` and return the
    facts."""

    from mining_pipeline.products.workbooks import write_workbook
    from mining_pipeline.strict_json import write_json

    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{sheet_package.safe_name(project, 'Licence')}_Deposit_Value"
    labels = {key: item["label"] for key, item in compiled.model.hypotheses.items()}
    review = economics.review()
    status = review["status"]
    decided = settings["existence"]["decided_by"]["value"]
    body_areas = {str(row.target): row.area for row in run.bodies.itertuples()}
    areas = _ranked(targets, "area", labels, {})
    bodies = _ranked(targets, "body", labels, body_areas)
    type_values = _type_values(types, mapped, worthless, labels)
    capped = _capped_count(targets)
    tables = {
        "area_values": areas,
        "body_values": bodies,
        "target_types": _target_types(targets, types, mapped, worthless, labels),
        "type_values": type_values,
        "economic_inputs": economic_inputs(economics),
    }
    style = decision_style()
    layers = [
        package_outputs.Layer(
            name=name,
            frame=_layer(frame, features, epsg),
            title=title,
            group="Value before drilling",
            style=style,
            label="label",
            label_scale=package_outputs.AREA_LABEL_SCALE,
        )
        for name, frame, features, title in (
            ("areas", areas, run.areas, f"Areas by go/no-go at the {decided} base rate"),
            ("bodies", bodies, run.bodies, f"Bodies by go/no-go at the {decided} base rate"),
        )
    ]
    runs, files = provenance
    package_outputs.write_outputs(
        folder,
        stem,
        title=f"{project}: value before drilling",
        epsg=epsg,
        layers=layers,
        tables=[package_outputs.Table(name, frame) for name, frame in tables.items()],
        files=files,
    )
    write_workbook(folder / f"{stem}.xlsx", tables)
    _draws(types).to_parquet(folder / f"{stem}_Draws.parquet", index=False)
    atomic_bytes(
        folder / f"{stem}_Summary.md",
        _summary(
            project,
            status,
            settings["decision_rule"],
            areas,
            bodies,
            type_values,
            settings["existence"],
            capped,
            mine_model(settings),
        ).encode("utf-8"),
    )
    summary_columns = (
        "rank",
        "conditional_rank",
        "base_rate",
        *RECORD_COLUMNS,
        "p_economic_deposit",
        *(f"{name}_{rate}" for rate in BASE_RATES for name in RATE_COLUMNS),
        *(f"conditional_{name}" for name in CONDITIONAL_COLUMNS),
        *MIX_COLUMNS,
        "area_km2",
    )
    facts = {
        "project": project,
        "epsg": epsg,
        "status": status,
        "qualification": QUALIFICATION,
        "hypotheses_run": run.run_id,
        "licence": {
            "path": compiled.paths.get("licence"),
            "status": compiled.licence.status,
            "priors": {key: item.prior for key, item in compiled.licence.models.items()},
            "barren": compiled.barren,
        },
        "weights": "Each type's relative weight is the deposit-hypotheses run's posterior under "
        "the catalogue's drafted likelihoods and the licence's priors, and its support ratio is "
        "taken against barren ground; P(economic) is computed over the relative weights.",
        "existence": {
            "rule": EXISTENCE_RULE,
            "decision": DECISION_READS,
            "barren_floor": BARREN_FLOOR,
            "decided_by": decided,
            "capped_rule": CAPPED_RULE,
            "capped": capped,
        },
        "catalogue": {"version": compiled.catalogue.version, "status": compiled.catalogue.status},
        "grade_tonnage": {
            "path": str(library.path),
            "status": library.document.get("status"),
            "truncation": library.document.get("truncation"),
        },
        "economics": review,
        "mine_model": mine_model(settings),
        "settings": dict(settings),
        "types": {
            key: {
                "valued": key in types,
                "worthless": key in worthless,
                "models": [m.key for m in models],
                "basis": basis,
                **(
                    {method: types[key].summary(method) for method in types[key].value_usd}
                    if key in types
                    else {}
                ),
                "drawn_as": types[key].drawn_as if key in types else {},
                "notes": types[key].notes if key in types else [],
            }
            for key, (models, basis) in mapped.items()
        },
        "areas": [
            {"name": row["target"], **{column: row[column] for column in summary_columns}}
            for row in areas.to_dict("records")
        ],
        "bodies": {
            "count": len(bodies),
            "decisions": {
                column: {d: int((bodies[column] == d).sum()) for d in DECISIONS}
                for column in (
                    "decision",
                    *(f"decision_{rate}" for rate in BASE_RATES),
                    "conditional_decision",
                )
            }
            if len(bodies)
            else {},
        },
        "runs": [getattr(item, "run_id", str(item)) for item in runs],
    }
    write_json(folder / f"{stem}_Facts.json", facts)
    package_outputs.write_index(folder, stem, project=project, package="deposit value")
    outputs = sorted(path.relative_to(Path(output)).as_posix() for path in folder.rglob("*"))
    return {
        "status": status,
        "areas": [
            {
                "name": row["target"],
                "decision": row["decision"],
                "decision_basis": row["decision_basis"],
                "base_rate": row["base_rate"],
                "value_mean_usd_m": round(row["value_mean_usd"] / 1e6, 2),
                **{
                    f"{field}_{rate}": row[f"decision_{rate}"]
                    if field == "decision"
                    else round(row[f"value_mean_usd_{rate}"] / 1e6, 2)
                    for rate in BASE_RATES
                    for field in ("decision", "value_mean_usd_m")
                },
                "conditional_decision": row["conditional_decision"],
                "conditional_value_mean_usd_m": round(row["conditional_value_mean_usd"] / 1e6, 1),
                "p_economic": [round(row["p_economic_low"], 3), round(row["p_economic_high"], 3)],
            }
            for row in areas.to_dict("records")
        ],
        "outputs": [name for name in outputs if "." in name.rsplit("/", 1)[-1]],
    }


@dataclass(frozen=True)
class ValueRun:
    """A finished ``interpretation.deposit-value`` run as its package wrote it: every area and
    body with its value and decision (``targets``, with ``kind``), each target's types with their
    relative weight, mean value and share paying (``target_types``), the economic inputs it
    valued with, and its facts."""

    folder: Path
    run_id: str
    facts: dict[str, Any]
    targets: pd.DataFrame
    target_types: pd.DataFrame
    economic_inputs: pd.DataFrame

    def decision_rule(self) -> dict[str, float]:
        """The go rule the run decided by: its thresholds (``DECISION_SETTINGS``) by name."""

        rule = self.facts["settings"]["decision"]
        return {name: float(rule[name]["value"]) for name in DECISION_SETTINGS}

    def base_rate(self) -> str:
        """The base rate the run's decisions of record are taken at; a run valued before the
        chance of a deposit was (25 November 2026) is refused, its values being conditional
        alone."""

        existence = self.facts.get("settings", {}).get("existence")
        if not existence:
            raise ValueError(
                f"{self.run_id} was valued before the chance that a target holds a deposit at all "
                "entered the value (economic inputs mining-pipeline.mine-economics.v3): its "
                "values are conditional alone, so value its targets again"
            )
        return str(existence["decided_by"]["value"])

    def _types_of(self, kind: str, target: str) -> pd.DataFrame:
        types = self.target_types
        found = types[(types["kind"] == kind) & (types["target"].astype(str) == target)]
        if found.empty:
            raise ValueError(f"{self.run_id} lists no deposit types for {target}")
        return found

    def target_economics(
        self,
        kind: str,
        target: str,
        rate: str | None,
        *,
        decision: str = "",
        observed: frozenset[str] = frozenset(),
        selected: Mapping[str, tuple[str, ...]] | None = None,
    ) -> TargetEconomics:
        """The target's economics as its ``target_types.csv`` records them: each type's relative
        weight, the mean value and share paying of a deposit of the type at the target, the types
        not valued, and each type's chance of holding a deposit there given that it explains the
        target at the base rate ``rate`` (none, the conditional value, where ``rate`` is None).
        ``decision``, ``observed`` and ``selected`` are what ``drilling.hole-value`` carries with
        it: the run's decision and what the deposit-hypotheses run observed at the target."""

        mine = self._types_of(kind, target)
        valued = mine["valued"] == "valued"
        existence = {}
        if rate is not None:
            chances = mine[f"existence_given_type_{rate}"]
            existence = dict(
                zip(
                    mine["type"][chances.notna()],
                    chances[chances.notna()].astype(float),
                    strict=True,
                )
            )
        return TargetEconomics(
            key=f"{kind}:{target}",
            kind=kind,
            weights=dict(zip(mine["type"], mine["relative_weight"].astype(float), strict=True)),
            value_given_type=dict(
                zip(mine["type"][valued], mine["value_mean_given_type_usd"][valued], strict=True)
            ),
            paying_given_type=dict(
                zip(mine["type"][valued], mine["p_economic_given_type"][valued], strict=True)
            ),
            not_valued=frozenset(mine["type"][mine["valued"] == "not valued"]),
            decision=decision,
            observed=observed,
            selected=dict(selected or {}),
            existence=existence,
        )

    def deposit_chances(self, kind: str, target: str, rate: str) -> dict[str, float]:
        """Each type's chance that the target's ground holds a deposit of it at the base rate
        ``rate`` (``deposit_value.existence_chance``, before the type's prior divides it), for
        every type that could hold one."""

        mine = self._types_of(kind, target)
        chances = mine[f"deposit_chance_{rate}"]
        return dict(
            zip(mine["type"][chances.notna()], chances[chances.notna()].astype(float), strict=True)
        )

    def draws_file(self) -> Path:
        """The run's ``<stem>_Draws.parquet``."""

        found = sorted((self.folder / FOLDER).glob("*_Deposit_Value_Draws.parquet"))
        if len(found) != 1:
            raise ValueError(f"{self.run_id} holds {len(found)} draws files, not 1")
        return found[0]

    def draws(self, columns=None) -> pd.DataFrame:
        """Every draw the run valued, by type and method, with the ``columns`` asked for."""

        return pd.read_parquet(
            self.draws_file(), columns=None if columns is None else list(columns)
        )


#: The go rule's settings, as the facts record them.
DECISION_SETTINGS = ("resource_floor", "margin", "exploration_floor", "minimum_value_usd")


def read_results(folder: Path) -> ValueRun:
    """The run in ``folder`` (its scientific folder), read back from its package."""

    folder, run_id = run_folder(
        Path(folder), "interpretation.deposit-value", "Operation_Facts.json"
    )
    package = folder / FOLDER
    facts_files = sorted(package.glob("*_Deposit_Value_Facts.json"))
    if len(facts_files) != 1:
        raise ValueError(f"{package} holds {len(facts_files)} deposit-value facts files, not 1")

    def table(name: str) -> pd.DataFrame:
        # A run with no body writes its body table without columns.
        try:
            return read_table(package / "tables" / f"{name}.csv")
        except pd.errors.EmptyDataError:
            return pd.DataFrame()

    targets = [
        frame.assign(kind=kind)
        for kind, name in (("area", "area_values"), ("body", "body_values"))
        if not (frame := table(name)).empty
    ]
    return ValueRun(
        folder=folder,
        run_id=run_id,
        facts=read_record(facts_files[0]),
        targets=pd.concat(targets, ignore_index=True) if targets else pd.DataFrame(),
        target_types=table("target_types"),
        economic_inputs=table("economic_inputs"),
    )
