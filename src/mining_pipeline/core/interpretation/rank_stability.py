"""How stable each area's place in the ranking is under the drafted numbers it rests on.

The deposit catalogue's likelihood rows and the licences' priors are drafted judgement, not
counts, and an area's place follows from them: its relative weights and support ratios
(``interpretation.deposit-hypotheses``), and through them its value with the chance of a deposit
(``interpretation.deposit-value``). Practice for knowledge-driven scoring is to report how the
ranking moves under the elicited numbers (O'Hagan et al. 2006, Uncertain Judgements; Kreuzer et
al. 2008, Economic Geology 103, 829-850). Each draw here takes every row the scoring reads and
every prior again from a Dirichlet distribution centred on its drafted value, scores every
ranked area again exactly as the two runs scored it, from the levels they observed, and ranks the
areas again by the ranking's own rule (``area_ranking.rank_areas``).

- **Rows.** Every likelihood row of the catalogue (each model's, the rows for unlinked suites and
  systems, and barren ground's generic rows, which its map rows mix in) and every row a licence
  replaces. A catalogue row is one judgement wherever it is read, so one draw of the catalogue
  serves every licence. Barren ground's map rows are the licence's own mapped shares, measured
  and not drafted, and are taken again from the shares its run recorded with the drawn generic
  row mixed in (``deposit_models.barren_from_shares``).
- **Priors.** Each licence's priors, drawn apart for each licence. A draw that gives barren
  ground less than the catalogue's minimum is drawn again, as the licence loader would refuse it.
- **Scoring.** Each area's observations as its deposit-hypotheses run recorded them, scored by
  ``evidence_contract.score`` under the drawn rows and priors; each type's value is the
  deposit-value run's (``TargetEconomics``), and its chance of holding a deposit given that it
  explains the area is the run's chance that the ground holds one over the drawn prior
  (``deposit_value.existence_given_type``).
- **Drilled holes.** Where an area's licence has a deposit check, each draw also scores the area
  after drilling under the same drawn rows and priors: the surface readings its holes replace
  left out and the holes' readings added (``drilled_update.after_drilling``), and the area is
  valued and ranked on the weights after drilling, as the ranking ranks it.
- **Not drawn.** The levels the evidence shows, the cut values that read them, the deposit
  densities and the economic inputs: the levels are the runs', and the rest would need the runs
  made again.

The draws are independent, so a share of draws ``p`` has a Monte Carlo standard error of
``sqrt(p (1 - p) / n)``, at most ``1 / (2 sqrt(n))``: the number of draws is the least that holds
every share within the declared standard error.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from mining_pipeline.core.economics.deposit_value import existence_given_type
from mining_pipeline.core.economics.information_value import TargetEconomics
from mining_pipeline.core.interpretation import (
    area_ranking,
    drilled_update,
    evidence_contract,
)
from mining_pipeline.core.interpretation.deposit_models import (
    Catalogue,
    CompiledHypotheses,
    LicenceHypotheses,
    Likelihoods,
    Row,
    barren_from_shares,
    compile_hypotheses,
)
from mining_pipeline.core.interpretation.drilled_update import AreaHoles
from mining_pipeline.core.interpretation.evidence_contract import (
    Observation,
)

__all__ = [
    "BASIS",
    "TOP",
    "AreaInputs",
    "LicenceInputs",
    "Settings",
    "Stability",
    "compiled_for",
    "draws_for",
    "of_record",
    "rescore",
    "stability",
]

#: The places counted as the top of a ranking.
TOP = 3
#: The percentiles each spread is given at.
SPREAD = (0.05, 0.5, 0.95)

BASIS = (
    "Every likelihood row the scoring reads (each deposit model's rows in the catalogue, the "
    "catalogue's rows for unlinked suites and systems, barren ground's generic rows, which its "
    "map rows mix in, and any row a licence replaces) and every licence's priors are drawn again "
    "from a Dirichlet distribution centred on the drafted numbers, its concentration read as "
    "the number of cases the drafted shares would have been counted over (Gelman et al. 2013, "
    "Bayesian Data Analysis, 3rd ed., section 3.4); a draw of priors that gives barren ground "
    "less than the catalogue's minimum is drawn again, as the licence loader would refuse it. One "
    "draw of the catalogue serves every licence, since a row is one judgement wherever it is "
    "read. Each ranked area is scored again from the levels its deposit-hypotheses run observed, "
    "as that run scored it (evidence_contract.score), and where its licence has a deposit check "
    "again after drilling under the same drawn rows (its holes' readings in place of the surface "
    "readings they replace), and valued as its "
    "deposit-value run valued it (each type's value from the run, its chance of holding a "
    "deposit the run's chance for the ground over the drawn prior), and the areas are ranked "
    "again by the ranking's rule, after drilling where the ranking ranks so. Each "
    "area's share of draws in the top three of its licence and of all areas, its rank's spread "
    "and the spread of its leading deposit model's support ratio and of its value at each base "
    "rate are reported; the draws are independent, so the number of draws is the least that "
    "holds every share within the declared standard error, sqrt(p (1 - p) / n) <= 1 / (2 "
    "sqrt(n)). Reporting how a knowledge-driven ranking moves under its elicited numbers is the "
    "practice of O'Hagan et al. (2006, Uncertain Judgements) and Kreuzer et al. (2008, Economic "
    "Geology 103, 829-850). Not drawn: the levels the evidence shows (the runs'), the cut values "
    "that read them, the deposit densities and the economic inputs; barren ground's map rows "
    "keep the licence's measured shares."
)


@dataclass(frozen=True)
class Settings:
    """The concentrations of the Dirichlet draws of the likelihood rows and of the priors, the
    Monte Carlo standard error every share of draws must hold, and the seed."""

    likelihood_concentration: float
    prior_concentration: float
    maximum_standard_error: float
    seed: int

    @property
    def draws(self) -> int:
        return draws_for(self.maximum_standard_error)


def draws_for(standard_error: float) -> int:
    """The least number of independent draws whose every share has at most ``standard_error``:
    a share's standard error ``sqrt(p (1 - p) / n)`` is largest at ``p = 1/2``."""

    if not 0.0 < standard_error < 0.5:
        raise ValueError("the standard error of a share must lie in (0, 0.5)")
    return math.ceil(0.25 / standard_error**2 - 1e-9)


@dataclass(frozen=True)
class AreaInputs:
    """One ranked area as its runs scored and valued it: what the deposit-hypotheses run
    observed there (``observations``), its economics as the deposit-value run recorded them, with
    no chance of a deposit applied (``economics``), each type's chance that the area's ground
    holds a deposit of it at each base rate (``chances``, by rate and type), and the readings of
    the holes drilled in it (``holes``; none where its licence has no deposit check)."""

    observations: Mapping[str, Observation]
    economics: TargetEconomics
    chances: Mapping[str, Mapping[str, float]]
    holes: AreaHoles | None = None


@dataclass(frozen=True)
class LicenceInputs:
    """A licence's ranked areas and the licence's hypotheses as its deposit-hypotheses run scored
    them (``compiled``, barren ground's map rows among them)."""

    name: str
    compiled: CompiledHypotheses
    areas: Mapping[str, AreaInputs]


@dataclass(frozen=True)
class Stability:
    """Each area's summary (``areas``), the share of draws at each rank (``distribution``) and
    the record of the draws (``record``)."""

    areas: list[dict[str, Any]]
    distribution: list[dict[str, Any]]
    record: dict[str, Any]


def compiled_for(
    licence: LicenceInputs, catalogue: Catalogue, document: LicenceHypotheses
) -> CompiledHypotheses:
    """The licence's hypotheses compiled from ``catalogue`` and the licence ``document``, barren
    ground's map rows taken again from the shares its run recorded, as the run took them, and
    scored with the dependency groups the run applied."""

    compiled = replace(
        compile_hypotheses(
            catalogue, document, licence.compiled.systems, paths=licence.compiled.paths
        ),
        dependence=licence.compiled.dependence,
    )
    record = licence.compiled.barren_rows
    if not record:
        return compiled
    return barren_from_shares(compiled, record["shares"], source=str(record["source"]))


def _valued(
    item: AreaInputs,
    weights: Mapping[str, float],
    factors: Mapping[str, float],
    compiled: CompiledHypotheses,
    rates: Sequence[str],
) -> dict[str, Any]:
    """An area under ``weights`` and ``factors``: its leading deposit model and that model's
    support ratio, its conditional value, lower P(economic) and weight not valued, and its value
    with the chance of a deposit at each of ``rates``, the chance given a type being the run's
    chance for the ground over ``compiled``'s prior."""

    priors = compiled.model.priors
    keys = list(weights)
    row = np.array([[weights[key] for key in keys]])
    leading = area_ranking.leading_model(weights, compiled.barren)
    conditional = item.economics.row(row, keys)
    values = {}
    for rate in rates:
        held = {
            key: existence_given_type(chance, priors[key])
            for key, chance in item.chances[rate].items()
        }
        values[f"value_mean_usd_{rate}"] = float(
            replace(item.economics, existence=held).row(row, keys)["value_mean_usd"][0]
        )
    return {
        "weights": dict(weights),
        "support_ratios": dict(factors),
        "leading_model": leading,
        "leading_support_ratio": float(factors[leading]) if leading else math.nan,
        "conditional_value_mean_usd": float(conditional["value_mean_usd"][0]),
        "p_economic_low": float(conditional["p_economic_low"][0]),
        "weight_not_valued": float(conditional["weight_not_valued"][0]),
        **values,
    }


def rescore(
    licence: LicenceInputs, compiled: CompiledHypotheses, rates: Sequence[str]
) -> dict[str, dict[str, Any]]:
    """Each area of ``licence`` scored and valued under ``compiled`` (its rows and priors): its
    relative weights and weighted support ratios against barren ground, its leading deposit model and that
    model's support ratio, its conditional value, its value with the chance of a deposit at each
    of ``rates``, its lower P(economic) and its weight not valued; and, where holes drilled in it
    add a reading (``AreaInputs.holes``), the same after drilling (``drilled``, with the holes'
    log-likelihood of each model, ``holes_log_likelihood``), else ``drilled`` None."""

    found = {}
    for area, item in licence.areas.items():
        scored = evidence_contract.score(compiled, item.observations)
        weights, factors = scored["probabilities"], scored["support_ratios"]
        before = _valued(item, weights, factors, compiled, rates)
        drilled = None
        if item.holes is not None and item.holes.counted:
            after, moved, holes = drilled_update.after_drilling(
                compiled, item.observations, item.holes
            )
            drilled = {
                **_valued(item, after, moved, compiled, rates),
                "holes_log_likelihood": holes,
            }
        found[area] = {**before, "drilled": drilled}
    return found


def of_record(scored: Mapping[str, Any]) -> Mapping[str, Any]:
    """An area's scoring the ranking ranks it on (``rescore``): after drilling where its holes
    add a reading, else before."""

    return scored["drilled"] or scored


# ---- the draws --------------------------------------------------------------------------------
def _dirichlet(
    rng: np.random.Generator, centre: Mapping[str, float], concentration: float, count: int
) -> np.ndarray:
    """``count`` draws over ``centre``'s levels from the Dirichlet of mean ``centre`` and the
    given concentration; a level drafted at nought stays nought."""

    levels = list(centre)
    shares = np.array([float(centre[level]) for level in levels])
    found = np.zeros((count, len(levels)))
    held = shares > 0
    found[:, held] = rng.dirichlet(concentration * shares[held], size=count)
    return found


def _catalogue_rows(catalogue: Catalogue) -> dict[tuple[str, ...], Row]:
    rows: dict[tuple[str, ...], Row] = {}
    for key in sorted(catalogue.models):
        for name, row in sorted(catalogue.models[key].likelihoods.rows().items()):
            rows["model", key, name] = row
    rows["unlinked", "geochemistry"] = catalogue.unlinked.geochemistry
    rows["unlinked", "mineral_system"] = catalogue.unlinked.mineral_system
    return rows


def _with_rows(likelihoods: Likelihoods, drawn: Mapping[str, Row]) -> Likelihoods:
    systems = dict(likelihoods.mineral_system)
    update: dict[str, Any] = {}
    for name, row in drawn.items():
        if name.startswith("mineral_system:"):
            systems[name.split(":", 1)[1]] = row
        else:
            update[name] = row
    return likelihoods.model_copy(update={**update, "mineral_system": systems})


def _row_at(row: Row, values: np.ndarray) -> Row:
    return row.model_copy(
        update={"likelihood": dict(zip(row.likelihood, values.tolist(), strict=True))}
    )


def _catalogue_at(catalogue: Catalogue, rows, drawn, index: int) -> Catalogue:
    by_model: dict[str, dict[str, Row]] = {}
    unlinked = {}
    for key, row in rows.items():
        new = _row_at(row, drawn[key][index])
        if key[0] == "model":
            by_model.setdefault(key[1], {})[key[2]] = new
        else:
            unlinked[key[1]] = new
    models = {
        key: model.model_copy(
            update={"likelihoods": _with_rows(model.likelihoods, by_model.get(key, {}))}
        )
        for key, model in catalogue.models.items()
    }
    return catalogue.model_copy(
        update={"models": models, "unlinked": catalogue.unlinked.model_copy(update=unlinked)}
    )


def _licence_at(licence: LicenceInputs, priors: Mapping[str, float], drawn, index: int):
    """The licence's document with the drawn priors and the drawn rows it replaces."""

    document = licence.compiled.licence
    models = {
        key: item.model_copy(update={"prior": float(priors[key])})
        for key, item in document.models.items()
    }
    replaced = {
        key: {
            name: _row_at(row, drawn["licence", licence.name, key, name][index])
            for name, row in rows.items()
        }
        for key, rows in document.overrides.items()
    }
    return document.model_copy(update={"models": models, "overrides": replaced})


def _priors(
    document: LicenceHypotheses,
    barren: str,
    minimum: float,
    rng: np.random.Generator,
    concentration: float,
    count: int,
) -> tuple[list[dict[str, float]], int]:
    """``count`` draws of the licence's priors, each giving barren ground at least ``minimum``,
    and how many draws were refused for giving it less."""

    centre = {key: float(item.prior) for key, item in document.models.items()}
    keys = list(centre)
    found: list[dict[str, float]] = []
    refused = 0
    while len(found) < count:
        for values in _dirichlet(rng, centre, concentration, count):
            draw = dict(zip(keys, values.tolist(), strict=True))
            if draw[barren] < minimum:
                refused += 1
            else:
                found.append(draw)
            if len(found) == count:
                break
    return found, refused


def _quantiles(values: np.ndarray, *, ranks: bool = False) -> list[float]:
    """The ``SPREAD`` percentiles of the finite ``values``; of ranks, each a rank some draw
    gave (the inverse of the empirical distribution function), not one between two."""

    finite = values[np.isfinite(values)]
    if not len(finite):
        return [math.nan] * len(SPREAD)
    found = np.quantile(finite, list(SPREAD), method="inverted_cdf" if ranks else "linear")
    return [float(v) for v in found]


def stability(
    licences: Sequence[LicenceInputs],
    settings: Settings,
    *,
    rates: Sequence[str],
    base_rate: str,
) -> Stability:
    """Each area of ``licences`` ranked again under ``settings.draws`` draws of the drafted rows
    and priors, at each base rate of ``rates`` (``base_rate`` the one the ranking is of record
    at), and how often it stays where it is."""

    if base_rate not in rates:
        raise ValueError(f"the base rate of record {base_rate} is not among {list(rates)}")
    if not licences or not any(item.areas for item in licences):
        return Stability([], [], {"draws": 0, "basis": BASIS})
    catalogue = licences[0].compiled.catalogue
    if any(item.compiled.catalogue != catalogue for item in licences[1:]):
        raise ValueError(
            "the licences' hypotheses name different catalogues, so one draw of the catalogue "
            "cannot serve them all"
        )
    count = settings.draws
    rng = np.random.default_rng(settings.seed)
    rows = _catalogue_rows(catalogue)
    drawn = {
        key: _dirichlet(rng, row.likelihood, settings.likelihood_concentration, count)
        for key, row in rows.items()
    }
    barren = catalogue.priors.barren
    priors, refused = {}, {}
    for licence in licences:
        document = licence.compiled.licence
        for key, replaced in sorted(document.overrides.items()):
            for name, row in sorted(replaced.items()):
                drawn["licence", licence.name, key, name] = _dirichlet(
                    rng, row.likelihood, settings.likelihood_concentration, count
                )
        priors[licence.name], refused[licence.name] = _priors(
            document,
            barren.model,
            barren.minimum.value,
            rng,
            settings.prior_concentration,
            count,
        )

    places = [(licence.name, area) for licence in licences for area in licence.areas]
    first = {
        (licence.name, area): of_record(scored)["leading_model"]
        for licence in licences
        for area, scored in rescore(licence, licence.compiled, rates).items()
    }
    rank = {rate: np.zeros((count, len(places)), dtype=int) for rate in rates}
    within = {rate: np.zeros((count, len(places)), dtype=int) for rate in rates}
    value = {rate: np.zeros((count, len(places))) for rate in rates}
    leading = np.empty((count, len(places)), dtype=object)
    factor = np.zeros((count, len(places)))
    column = {place: index for index, place in enumerate(places)}
    for index in range(count):
        catalogue_now = _catalogue_at(catalogue, rows, drawn, index)
        scored_rows = []
        for licence in licences:
            compiled = compiled_for(
                licence,
                catalogue_now,
                _licence_at(licence, priors[licence.name][index], drawn, index),
            )
            for area, scored in rescore(licence, compiled, rates).items():
                place = column[licence.name, area]
                record = of_record(scored)
                leading[index, place] = record["leading_model"]
                factor[index, place] = record["leading_support_ratio"]
                scored_rows.append({"licence": licence.name, "area": area, **record})
        for rate in rates:
            ranked = area_ranking.rank_areas(
                [
                    {
                        "licence": row["licence"],
                        "area": row["area"],
                        "value_mean_usd": row[f"value_mean_usd_{rate}"],
                        "p_economic_low": row["p_economic_low"],
                    }
                    for row in scored_rows
                ]
            )
            for row in ranked:
                place = column[row["licence"], row["area"]]
                rank[rate][index, place] = row["rank"]
                within[rate][index, place] = row["rank_in_licence"]
                value[rate][index, place] = row["value_mean_usd"]

    areas, distribution = [], []
    for (name, area), place in column.items():
        summary: dict[str, Any] = {"licence": name, "area": area, "draws": count}
        for rate in rates:
            ranks = rank[rate][:, place]
            low, middle, high = _quantiles(ranks.astype(float), ranks=True)
            summary |= {
                f"rank_p05_{rate}": int(low),
                f"rank_p50_{rate}": int(middle),
                f"rank_p95_{rate}": int(high),
                f"top_three_in_licence_{rate}": float(np.mean(within[rate][:, place] <= TOP)),
                f"top_three_overall_{rate}": float(np.mean(ranks <= TOP)),
            }
            for label, number in zip(
                ("p05", "p50", "p95"), _quantiles(value[rate][:, place]), strict=True
            ):
                summary[f"value_mean_usd_{label}_{rate}"] = number
            for place_number in range(1, len(places) + 1):
                share = float(np.mean(ranks == place_number))
                if share > 0:
                    distribution.append(
                        {
                            "licence": name,
                            "area": area,
                            "base_rate": rate,
                            "rank": place_number,
                            "share_of_draws": share,
                        }
                    )
        kept = first[name, area]
        summary["leading_model"] = kept
        summary["leading_model_kept"] = (
            float(np.mean(leading[:, place] == kept)) if kept else math.nan
        )
        for label, number in zip(("p05", "p50", "p95"), _quantiles(factor[:, place]), strict=True):
            summary[f"leading_support_ratio_{label}"] = number
        areas.append(summary)

    shares = [
        item[f"{name}_{rate}"]
        for item in areas
        for rate in rates
        for name in ("top_three_in_licence", "top_three_overall")
    ]
    record = {
        "basis": BASIS,
        "draws": count,
        "seed": settings.seed,
        "likelihood_concentration": settings.likelihood_concentration,
        "prior_concentration": settings.prior_concentration,
        "maximum_standard_error": settings.maximum_standard_error,
        "largest_standard_error": max(
            (math.sqrt(share * (1.0 - share) / count) for share in shares), default=0.0
        ),
        "base_rate": base_rate,
        "rates": list(rates),
        "top": TOP,
        "rows_drawn": len(drawn),
        "updated_by_holes": [
            f"{licence.name}: {area}"
            for licence in licences
            for area, item in licence.areas.items()
            if item.holes is not None and item.holes.counted
        ],
        "priors": {
            licence.name: {
                "drafted": dict(licence.compiled.model.priors),
                "mean_drawn": {
                    key: float(np.mean([draw[key] for draw in priors[licence.name]]))
                    for key in licence.compiled.model.priors
                },
                "draws_refused_below_barren_minimum": refused[licence.name],
            }
            for licence in licences
        },
    }
    return Stability(areas, distribution, record)
