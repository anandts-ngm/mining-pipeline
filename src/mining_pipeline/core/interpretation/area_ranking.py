"""Licences' areas ranked on one basis: the value before drilling, with what else is known
about each area beside it.

An area's place is read from finished runs and never typed: its deposit models' relative
weights and Bayes factors (``interpretation.deposit-hypotheses``), its conditional value before
drilling and go rule decision (``interpretation.deposit-value``), the drill calculation's target
volumes and test against the null, the drilled holes' verdicts against the null
(``drilling.deposit-check``) and the best hole's value of information (``drilling.hole-value``).

The order is the deposit-value run's own, by mean conditional value, carried across licences:
the mean is the expected value of a deposit of the types ranked there under the go rule's
economics, and a risk-neutral decision maker ranks prospects by their expected monetary value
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
    "FAMILY_BASIS",
    "NULL_BASIS",
    "RANK_BASIS",
    "TIE_BASIS",
    "basis_differences",
    "divergence",
    "families_observed",
    "holes_against_null",
    "leading_model",
    "rank_areas",
]

RANK_BASIS = (
    "Areas are ranked by the mean of their conditional value before drilling, highest first: "
    "the expected after-tax value of a deposit of the types the deposit-hypotheses run ranks "
    "there, mixed by their relative weights, as the deposit-value run ranks its own targets. A "
    "risk-neutral decision maker ranks prospects by expected monetary value (Allais 1957, "
    "Management Science 3(4), 285-347, appraising exploration over the Algerian Sahara; "
    "Eidsvik, Mukerji and Bhattacharjya 2015, Value of Information in the Earth Sciences, "
    "chapter 3), and the go rule's minimum value is a test on the same mean. Nothing else is "
    "weighed into the order: the divergence, the families of evidence, the drill calculation's "
    "targets, the holes' verdicts and the value of a hole's information are shown beside the "
    "value, since no published basis prices them against it."
)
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
    "deposit-hypotheses run observed at least one of the family's kinds at the area."
)
NULL_BASIS = (
    "Each drilled hole whose collar the deposit check places in the area, set against the null "
    "that knows no deposit (Mern et al. 2024, arXiv:2410.10610): the log Bayes factor of the "
    "area's leading deposit model against the null, summed over the area's holes, below zero "
    "where the null explains them better; and whether the check falsifies that model over "
    "every hole of the licence."
)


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


def rank_areas(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``rows`` with ``rank`` (1 the highest mean value) and ``rank_in_licence``; a row without
    a finite ``value_mean_usd`` (its licence lacks a deposit-value run) has neither and follows
    the ranked rows, in the order given."""

    def valued(row) -> bool:
        number = row.get("value_mean_usd")
        return number is not None and math.isfinite(float(number))

    ranked = sorted(
        (dict(row) for row in rows if valued(row)),
        key=lambda row: (
            -float(row["value_mean_usd"]),
            -float(row.get("p_economic_low") or 0.0),
            str(row["licence"]),
            str(row["area"]),
        ),
    )
    within: Counter[str] = Counter()
    for place, row in enumerate(ranked, start=1):
        within[row["licence"]] += 1
        row["rank"] = place
        row["rank_in_licence"] = within[row["licence"]]
    rest = [dict(row, rank=None, rank_in_licence=None) for row in rows if not valued(row)]
    return ranked + rest


def holes_against_null(
    verdicts: pd.DataFrame,
    references: pd.DataFrame,
    falsified: Mapping[str, bool],
    leading: Mapping[str, str | None],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Each area's drilled holes set against the null, and one row per hole.

    ``verdicts`` is a deposit check's ``hole_verdicts.csv``, whose ``area`` predictions name the
    area holding each hole's collar; ``references`` its ``models_vs_references.csv``;
    ``falsified`` whether the check falsifies each model against the null over every hole;
    ``leading`` each area's leading deposit model. An area no hole lies in has no entry.
    """

    placed = verdicts[verdicts["prediction_kind"] == "area"]
    rows: list[dict[str, Any]] = []
    areas: dict[str, dict[str, Any]] = {}
    for area, holes in placed.groupby("prediction", sort=False):
        model = leading.get(str(area))
        scored: list[float] = []
        favoured: Counter[str] = Counter()
        for hole in holes.itertuples():
            against = (
                references[(references["hole_id"] == hole.hole_id) & (references["model"] == model)]
                if {"hole_id", "model"} <= set(references.columns)
                else references
            )
            log_factor = (
                float(against["log_bayes_factor_vs_null"].iloc[0])
                if len(against) and "log_bayes_factor_vs_null" in against
                else math.nan
            )
            if math.isfinite(log_factor):
                scored.append(log_factor)
            favoured[str(hole.hole_top)] += 1
            rows.append(
                {
                    "area": str(area),
                    "hole_id": str(hole.hole_id),
                    "hole_favours": str(hole.hole_top),
                    "hole_bayes_factor_vs_barren": as_float(hole.hole_top_bayes_factor),
                    "area_leading_model": model,
                    "leading_log_bayes_factor_vs_null": log_factor,
                    "leading_below_null": bool(log_factor < 0)
                    if math.isfinite(log_factor)
                    else None,
                }
            )
        top, count = favoured.most_common(1)[0]
        total = math.fsum(scored) if scored else math.nan
        areas[str(area)] = {
            "holes": [str(hole) for hole in holes["hole_id"]],
            "leading_log_bayes_factor_vs_null": total,
            "leading_below_null": bool(total < 0) if scored else None,
            "leading_falsified_over_licence": bool(falsified.get(model, False)) if model else None,
            "holes_favour": f"{top} ({count} of {len(holes)})",
        }
    return areas, rows


def basis_differences(
    catalogues: Mapping[str, str], economics: Mapping[str, pd.DataFrame]
) -> list[str]:
    """Why the runs given do not stand on one basis: deposit-hypotheses runs (by id) scored
    with other catalogue versions, or deposit-value runs valued with other economic inputs (the
    prices, costs, go rule and drilling costs, each table's ``input`` and ``value``)."""

    found = []
    if len(set(catalogues.values())) > 1:
        found.append(
            "the deposit-hypotheses runs were scored with other catalogue versions: "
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
