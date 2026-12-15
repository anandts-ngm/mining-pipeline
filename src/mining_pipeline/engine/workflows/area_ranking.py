"""``interpretation.area-ranking``: every area of one or more licences ranked on one basis, read
only from finished runs.

The workflow only orchestrates. Each run is read back from its own package or records
(``products.deposit_hypotheses.read_results``, ``products.deposit_value.read_results``,
``products.deposit_check.read_results``, ``products.hole_value.read_hole_values``, and a drill
calculation's target volumes, programme and test against the null through
``core.drilling.no_hole.why_no_hole`` and its ``Targeting_Run.json``), matched to the licences and
areas the specification declares, and refused where the runs do not stand on one basis: one
catalogue version, one set of economic inputs, and every drill calculation, deposit check and
hole valuation made on the deposit-hypotheses and deposit-value runs ranked. The rule, the
divergence and the families of evidence are ``core.interpretation.area_ranking``'s, the weights
after drilling ``core.interpretation.drilled_update``'s, how stable each place is under the
drafted likelihoods and priors ``core.interpretation.rank_stability``'s (each ranked licence's
deposit priors read again, and refused unless they score the runs' own areas as the runs did);
the weights and values after drilling the table shows are the rank stability's own scoring at
the drafted numbers, so its draws are centred on them. The outputs are
``products.area_ranking``'s.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.datasets.renamed_keys import read_table
from mining_pipeline.core.datasets.run_folders import run_folder
from mining_pipeline.products.sheet_package import ProvenanceRegister

__all__ = ["AreaRankingSpec", "LicenceAreas", "execute", "read_drill_run", "source_paths"]

#: A drill calculation's record every finished run writes.
DRILL_MARKER = "Targeting_Run.json"


class LicenceAreas(BaseModel):
    """A licence ranked, by the name its runs record (``project``), the areas expected of it,
    and its deposit priors (``hypotheses``, the licence file its deposit-hypotheses run was
    scored with, relative to the specification), which the rank stability scores its areas
    again under and the holes drilled in them are scored by; a licence with a deposit-value run
    must name it. An area its deposit-hypotheses run did not score is listed with what it
    lacks, and the run's areas are ranked whether declared or not."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    areas: tuple[str, ...] = ()
    hypotheses: str | None = None


class StabilitySpec(BaseModel):
    """How the rank stability draws the drafted numbers again (``rank_stability.Settings``): the
    Dirichlet concentrations of the likelihood rows and of the priors, the Monte Carlo standard
    error every share of draws must hold, which sets the number of draws, and the seed."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    likelihood_concentration: float = Field(gt=0)
    prior_concentration: float = Field(gt=0)
    maximum_standard_error: float = Field(gt=0, lt=0.5)
    seed: int


class AreaRankingSpec(BaseModel):
    """The native specification, laid over the processing standard's section: the ranking's
    title (``project``), the coordinate system of its GeoPackage and QGIS project (``epsg``:
    licences in different UTM zones are drawn together in one), the licences ranked with the
    areas expected of each, the names its page shows in other languages (``translations``,
    ``{"mn": {English: Mongolian}}``, as a scene's are), the ``archive_root`` and ``provenance``
    of the Sources, and from the standard the share of its ceiling below which an area's
    divergence flags it as resting mostly on the priors (``prior_flag_share``), the weight the
    holes drilled in one area carry together for one kind of evidence (``drilled_kind_weight``,
    ``drilled_update``) and how the rank stability draws (``stability``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    licences: tuple[LicenceAreas, ...] = Field(min_length=1)
    translations: dict[str, dict[str, str]] = Field(default_factory=dict)
    archive_root: str | None = None
    provenance: tuple[ProvenanceRegister, ...] = ()
    prior_flag_share: float = Field(gt=0, lt=1)
    drilled_kind_weight: float = Field(gt=0, le=1)
    stability: StabilitySpec
    standard_exceptions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _each_licence_once(self):
        names = Counter(item.name for item in self.licences)
        twice = sorted(name for name, count in names.items() if count > 1)
        if twice:
            raise ValueError(f"licences declared more than once: {twice}")
        return self


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The governance records the Sources read, and each licence's deposit priors with the
    catalogue and mineral-systems library they compile against, which the rank stability
    reads."""

    from mining_pipeline.engine.workflows import package_layers

    found = package_layers.source_paths(spec, base)
    for entry in spec.get("licences", []):
        if entry.get("hypotheses"):
            found += _hypotheses_files(beside(entry["hypotheses"], base))
    return [path for path in dict.fromkeys(found) if path.exists()]


def _hypotheses_files(path: Path) -> list[Path]:
    """A licence's deposit priors, the catalogue they name and the catalogue's mineral-systems
    library, as far as each is there to name the next."""

    found = [path]
    if path.is_file():
        catalogue = beside(json.loads(path.read_text("utf-8"))["catalogue"], path.parent)
        found.append(catalogue)
        if catalogue.is_file():
            library = json.loads(catalogue.read_text("utf-8")).get("mineral_systems")
            if library:
                found.append(beside(library, catalogue.parent))
    return found


@dataclass(frozen=True)
class DrillRun:
    """What the ranking reads of one drill calculation: the target its deposit-type link names
    and the runs that link read, and the calculation's target volumes, programme and test."""

    run_id: str
    folder: Path
    hypotheses_run: str
    value_run: str | None
    target_kind: str
    target_name: str
    record: dict[str, Any] = field(default_factory=dict)


def read_drill_run(folder: Path) -> DrillRun:
    """A finished ``drilling.calculate`` run (its scientific folder): the area or body its
    deposit-type link (``targets.deposit_types``) aims at, and what it decided there.

    Refused: a run whose calculation declares no such link, since the link alone says which
    area of which deposit-hypotheses run the calculation is about.
    """

    from mining_pipeline.core.drilling.no_hole import why_no_hole
    from mining_pipeline.core.drilling.target_test import FALSIFIED

    folder, run_id = run_folder(Path(folder), "drilling.calculate", DRILL_MARKER)
    summary = json.loads((folder / "05_targets" / "Target_Summary.json").read_text("utf-8"))
    link = summary.get("deposit_types") or {}
    target = link.get("target") or {}
    if not link.get("hypotheses_run") or not target.get("name"):
        raise ValueError(
            f"{run_id} declares no deposit-type link (targets.deposit_types): the ranking reads "
            "the area a drill calculation is about from its link"
        )
    why = why_no_hole(folder)
    regions = _table(folder / "05_targets" / "Target_Regions.csv")
    programme = _table(folder / "06_designs" / "Drill_Programme.csv")
    run = json.loads((folder / DRILL_MARKER).read_text("utf-8"))
    test = run.get("target_model_test") or {}
    renewal = run.get("rejuvenation") or {}
    # Whether the calculation's declared sources could reach its belief cutoff at all; a run
    # made before it was recorded leaves the columns empty.
    attained = why.get("attainability") or {}
    return DrillRun(
        run_id=run_id,
        folder=folder,
        hypotheses_run=str(link["hypotheses_run"]),
        value_run=link.get("value_run"),
        target_kind=str(target.get("kind") or "area"),
        target_name=str(target["name"]),
        record={
            "drill_run": run_id,
            "persistence_bar": why["persistence_threshold"],
            "persistence_max": why["persistence_max"],
            "persistence_lower_max": why["persistence_lower_max"],
            "belief_cutoff": attained.get("belief_cutoff"),
            "attainable_belief": attained.get("attainable_belief"),
            "target_attainable": attained.get("attainable"),
            "target_volumes": len(regions),
            "target_volume_m3": float(regions["volume_m3"].sum()) if len(regions) else 0.0,
            "undecided_volumes": len(why["undecided"]),
            # Target holes only: the near-miss holes a run proposes beside its target holes or
            # in their place, and its best exploration holes (hole_tiers), are not counted as
            # the area's programme.
            "programme_holes": len(programme) - len(why["proposed"]),
            "target_model_test": test.get("verdict"),
            "targets_falsified": test.get("verdict") == FALSIFIED,
            "deposit_types_renewed": bool(renewal.get("triggered")),
            "drill_statement": why["statement"],
        },
    )


def _table(path: Path) -> pd.DataFrame:
    try:
        return read_table(path) if path.is_file() else pd.DataFrame()
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _hole_values(run) -> dict[str, Any]:
    """The best-ranked hole of a hole-value run, its class and the value of its information per
    dollar of its cost; none where the run valued no hole."""

    record: dict[str, Any] = {"hole_value_run": run.run_id, "holes_valued": len(run.holes)}
    if not len(run.holes):
        return record
    best = run.holes.sort_values("rank", kind="stable").iloc[0]
    value = float(best["value_of_information_usd"])
    cost = float(best["hole_cost_usd"])
    return record | {
        "best_hole": str(best["hole_id"]),
        "best_hole_class": str(best["hole_class"]),
        "best_value_of_information_usd": value,
        "best_hole_cost_usd": cost,
        "best_information_per_cost": value / cost if cost > 0 else math.nan,
    }


@dataclass
class _Licence:
    """What one licence adds to the ranking: its record (its runs and what it lacks), its areas'
    rows, their deposit models' weights, its holes placed in an area, each hole's reading that
    moved an area's weights (``drilled``) and its areas' outlines (``(licence, area, geometry,
    epsg)``)."""

    record: dict[str, Any]
    rows: list[dict[str, Any]] = field(default_factory=list)
    weights: list[dict[str, Any]] = field(default_factory=list)
    holes: list[dict[str, Any]] = field(default_factory=list)
    drilled: list[dict[str, Any]] = field(default_factory=list)
    outlines: list[tuple[str, str, Any, int]] = field(default_factory=list)


#: The value run's columns an area's row repeats: the value and decision of record (with the
#: chance of a deposit at the base rate the run decides by), those at each base rate, the
#: conditional value and decision, and the shares of the relative weight the go rule's floors
#: read.
VALUE_COLUMNS = (
    "decision",
    "decision_basis",
    "base_rate",
    "value_mean_usd",
    "value_p10_usd",
    "value_p50_usd",
    "value_p90_usd",
    "p_deposit",
    "decision_low",
    "value_mean_usd_low",
    "p_deposit_low",
    "decision_high",
    "value_mean_usd_high",
    "p_deposit_high",
    "conditional_decision",
    "conditional_value_mean_usd",
    "p_economic_low",
    "p_economic_high",
    "weight_not_valued",
)


def _licence_rows(
    entry: LicenceAreas,
    *,
    run,
    value,
    check,
    placed_holes: dict[str, list[str]],
    drafted: _Drafted | None,
    drills,
    hole_values,
    prior_flag_share: float,
) -> _Licence:
    """One licence's areas, each read from its runs: ``run`` its deposit-hypotheses run,
    ``value`` its deposit-value run and ``check`` its deposit check (each None where it has
    none), ``placed_holes`` the check's holes by the areas their traces cross, ``drafted`` its
    areas as the rank stability scores them at the drafted numbers (with the weights after
    drilling where holes add a reading; None without a value run), ``drills`` its drill
    calculations and ``hole_values`` its best holes, by area; ``prior_flag_share`` the share of
    its ceiling below which an area's divergence flags it."""

    from mining_pipeline.core.interpretation import area_ranking as ranking
    from mining_pipeline.products.area_ranking_words import LACKS, NOT_SCORED

    name = entry.name
    missing = (("hypotheses", run), ("value", value), ("check", check))
    lacks = [LACKS[key][0] for key, held in missing if held is None]
    found = _Licence(
        {
            "licence": name,
            "hypotheses_run": run.run_id if run else None,
            "value_run": value.run_id if value else None,
            "check_run": check.run_id if check else None,
            "drill_runs": "; ".join(drill.run_id for drill in drills.values()),
            "hole_value_runs": "; ".join(item["hole_value_run"] for item in hole_values.values()),
            "lacks": "; ".join(lacks),
            "status": value.facts.get("status") if value else None,
        }
    )
    if run is None:
        found.rows = [
            {"licence": name, "area": area, "lacks": "; ".join(lacks)} for area in entry.areas
        ]
        return found
    rankings = run.rankings[run.rankings["kind"] == "area"]
    scored = list(dict.fromkeys(rankings["target"].astype(str)))
    barren = str(run.facts["licence"]["barren"])
    labels = dict(zip(rankings["model"].astype(str), rankings["label"].astype(str), strict=True))
    evidence = run.evidence()
    observed = evidence[(evidence["kind"] == "area") & (evidence["status"] == "observed")]
    leading = {area: ranking.leading_model(run.posteriors(area, "area"), barren) for area in scored}
    geometry = _outlines(run)
    placed: dict[str, dict[str, Any]] = {}
    if check is not None:
        placed, hole_rows = ranking.holes_against_null(
            placed_holes,
            check.verdicts,
            check.references,
            check.falsified(),
            leading,
            check.campaigns(),
        )
        found.holes = [{"licence": name, **row} for row in hole_rows]
        inside = {hole for held in placed.values() for hole in held["holes"]}
        found.record["holes_outside_areas"] = ", ".join(
            hole
            for hole in dict.fromkeys(check.verdicts["hole_id"].astype(str))
            if hole not in inside
        )
        found.record["historical_holes_not_tested"] = "; ".join(
            f"{hole} ({why})" for hole, why in check.historical_not_tested.items()
        )
    found.rows = [
        {"licence": name, "area": area, "lacks": NOT_SCORED[0] + run.run_id}
        for area in entry.areas
        if area not in scored
    ]
    for area in scored:
        own = rankings[rankings["target"].astype(str) == area]
        priors = dict(zip(own["model"].astype(str), own["prior"].astype(float), strict=True))
        row, weights = _area_row(
            name,
            area,
            run.posteriors(area, "area"),
            priors,
            run.support_ratios(area, barren),
            labels,
            barren=barren,
            top=leading[area],
            observed=observed.loc[observed["target"].astype(str) == area, "evidence"],
            prior_flag_share=prior_flag_share,
        )
        lacks_here = [] if value is not None else [LACKS["value"][0]]
        if value is not None:
            # A run valued before the chance of a deposit holds conditional values alone, which
            # would rank on another basis than the rest.
            value.base_rate()
            target = value.targets[
                (value.targets["kind"] == "area") & (value.targets["target"] == area)
            ]
            if len(target) != 1:
                raise ValueError(f"{value.run_id} holds {len(target)} rows of area {area}")
            row |= {column: target.iloc[0][column] for column in VALUE_COLUMNS}
        drill = drills.get(area)
        if drill is None:
            lacks_here.append(LACKS["drill"][0])
        else:
            row |= drill.record
            if area in hole_values:
                row |= hole_values[area]
            else:
                lacks_here.append(LACKS["hole_value"][0])
        held = placed.get(area)
        # Without a deposit check the area's drilled holes are unknown, not none.
        row["holes_drilled"] = None if check is None else len(held["holes"]) if held else 0
        if held:
            row |= {key: item for key, item in held.items() if key != "holes"}
            row["holes"] = ", ".join(held["holes"])
        if value is not None and drafted is not None:
            update = _drilled(
                name, area, drafted, value, labels, barren, check.campaigns() if check else {}
            )
            row |= update.row
            if "drilled_value_mean_usd" in row:
                row["value_change_usd"] = row["drilled_value_mean_usd"] - float(
                    row["value_mean_usd"]
                )
            weights = [item | update.weights.get(item["model"], {}) for item in weights]
            found.drilled += update.readings
            row |= _drilled_divergence(update.weights, priors, prior_flag_share)
        row["lacks"] = "; ".join(lacks_here)
        found.rows.append(row)
        found.weights += weights
        if area in geometry:
            found.outlines.append((name, area, geometry[area], int(run.facts["epsg"])))
    return found


def _drilled_divergence(weights, priors, prior_flag_share: float) -> dict[str, Any]:
    """The divergence of an area's weights after drilling from its priors and the flag it
    raises, beside those of its surface weights (audit RNK-01): the ranking ranks the area on
    the weights after drilling where its holes add a reading, so whether that ranking rests on
    the priors is read from those weights, not from the surface's they replaced. Empty where
    the holes add no reading."""

    from mining_pipeline.core.interpretation import area_ranking as ranking
    from mining_pipeline.core.interpretation.area_ranking import DRILLED

    after = {
        model: item["drilled_relative_weight"]
        for model, item in weights.items()
        if "drilled_relative_weight" in item
    }
    if not after:
        return {}
    kl, ceiling = ranking.divergence(after, priors)
    return {
        f"{DRILLED}kl_posterior_prior_nats": kl,
        f"{DRILLED}kl_share_of_ceiling": kl / ceiling,
        f"{DRILLED}rests_on_prior": ranking.rests_on_prior(kl, ceiling, prior_flag_share),
    }


@dataclass
class _Update:
    """An area's update by its drilled holes as the ranking shows it: its row's columns after
    drilling, each model's weight after drilling (by model) and each hole's readings."""

    row: dict[str, Any]
    weights: dict[str, dict[str, Any]] = field(default_factory=dict)
    readings: list[dict[str, Any]] = field(default_factory=list)


def _drilled(name, area, drafted, value, labels, barren, campaigns) -> _Update:
    """The area ``area`` after drilling, from its scoring at the drafted numbers (``drafted``,
    the rank stability's): the value and go rule decision of the value run on the weights after
    drilling, its leading model then, how far each model's weight moved and which hole moved it
    most, and each hole's reading with each model's log-likelihood of it."""

    from mining_pipeline.core.economics.deposit_value import Decision, decision_row
    from mining_pipeline.core.economics.mine_economics import BASE_RATES
    from mining_pipeline.core.interpretation import drilled_update
    from mining_pipeline.core.interpretation.area_ranking import DRILLED
    from mining_pipeline.products.area_ranking_words import RANKED_ON

    holes = drafted.licence.areas[area].holes
    scored = drafted.scored[area]
    if holes is None:
        return _Update({"ranked_on": RANKED_ON["no check"][0]})
    after = scored["drilled"]
    counted = list(dict.fromkeys(reading.hole for reading in holes.readings))
    readers = Counter(reading.unit for reading in holes.readings)
    row: dict[str, Any] = {
        "drilled_holes": len(counted),
        "drilled_holes_read": ", ".join(counted),
        "drilled_kinds_added": dict(holes.added),
        # Each surface reading the holes replace, by unit: the surface's kinds with the levels
        # they showed, and how many holes read the unit in their place.
        "drilled_replaced_by_unit": {
            unit: {"surface": dict(kinds), "holes": readers[unit]}
            for unit, kinds in holes.replaced.items()
        },
        "ranked_on": RANKED_ON["after" if after else "nothing read" if holes.holes else "no hole"][
            0
        ],
    }
    if after is None:
        return _Update(row)
    rule = Decision(**value.decision_rule())
    rate = value.base_rate()
    conditional = {key: after[key] for key in ("p_economic_low", "weight_not_valued")}
    for each in BASE_RATES:
        decision, basis = rule.judge(
            decision_row(conditional, {"value_mean_usd": after[f"value_mean_usd_{each}"]})
        )
        row |= {
            f"{DRILLED}value_mean_usd_{each}": after[f"value_mean_usd_{each}"],
            f"{DRILLED}decision_{each}": decision,
            f"{DRILLED}decision_basis_{each}": basis,
        }
    top = after["leading_model"]
    row |= {
        f"{DRILLED}value_mean_usd": row[f"{DRILLED}value_mean_usd_{rate}"],
        f"{DRILLED}decision": row[f"{DRILLED}decision_{rate}"],
        f"{DRILLED}decision_basis": row[f"{DRILLED}decision_basis_{rate}"],
        f"{DRILLED}conditional_value_mean_usd": after["conditional_value_mean_usd"],
        f"{DRILLED}conditional_decision": rule.judge(
            {**conditional, "value_mean_usd": after["conditional_value_mean_usd"]}
        )[0],
        f"{DRILLED}p_economic_low": after["p_economic_low"],
        f"{DRILLED}p_economic_high": after["p_economic_low"] + after["weight_not_valued"],
        f"{DRILLED}weight_not_valued": after["weight_not_valued"],
        f"{DRILLED}leading_model": top,
        f"{DRILLED}leading_label": labels.get(top) if top else None,
        f"{DRILLED}leading_weight": after["weights"].get(top) if top else None,
        f"{DRILLED}leading_support_ratio": after["leading_support_ratio"],
        f"{DRILLED}barren_weight": after["weights"][barren],
    }
    readings = drilled_update.reading_log_likelihoods(drafted.compiled, holes)
    shares = drilled_update.hole_factors(readings, barren)
    pooled = after["holes_log_likelihood"]
    weights = {}
    for key, weight in after["weights"].items():
        # Barren ground's factor against itself is one, and a model whose rows read the holes
        # as barren ground's do was moved by no hole.
        moving = max(shares, key=lambda hole: (abs(shares[hole][key]), hole), default=None)
        if key == barren or moving is None or shares[moving][key] == 0:
            moving = None
        weights[key] = {
            "drilled_relative_weight": weight,
            "drilled_support_ratio_vs_barren": after["support_ratios"][key],
            "holes_support_ratio_vs_barren": math.exp(pooled[key] - pooled[barren]),
            "weight_change": weight - scored["weights"][key],
            "hole_moving_most": moving,
            "hole_moving_most_support_ratio": math.exp(shares[moving][key]) if moving else None,
        }
    found = []
    for reading, logs in readings:
        common = {
            "licence": name,
            "area": area,
            "hole_id": reading.hole,
            "campaign": campaigns.get(reading.hole),
            "evidence": "; ".join(
                f"{kind}: {' or '.join(item.levels or ())}"
                for kind, item in reading.observations.items()
            ),
            "replaces_surface": "; ".join(
                f"{kind}: {' or '.join(levels)}"
                for kind, levels in holes.replaced.get(reading.unit, {}).items()
            ),
            "share": reading.share,
        }
        found += [
            common
            | {
                "model": key,
                "label": labels.get(key, key),
                "log_likelihood": logs[key],
                "log_support_ratio_vs_barren": logs[key] - logs[barren],
            }
            for key in logs
        ]
    return _Update(row, weights, found)


def _outlines(run) -> dict[str, Any]:
    """Each area's outline in the deposit-hypotheses run, by name."""

    return {str(feature.target): feature.geometry for feature in run.areas.itertuples()}


def _holes_by_trace(check, run) -> dict[str, list[str]]:
    """Each area's holes by their traces (``area_ranking.holes_in_areas``), the check's traces
    moved into the deposit-hypotheses run's coordinate system where they are in another.

    Refused: a check that judged holes but drew no trace, since its holes could not be placed.
    """

    from mining_pipeline.core.interpretation import area_ranking as ranking

    rankings = run.rankings[run.rankings["kind"] == "area"]
    geometry = _outlines(run)
    outlines = {
        area: geometry[area]
        for area in dict.fromkeys(rankings["target"].astype(str))
        if area in geometry
    }
    traces = check.traces
    if len(check.verdicts) and not len(traces):
        raise ValueError(
            f"{check.run_id} records no hole traces, so its holes cannot be placed in the areas "
            "they pass through; run the deposit check again"
        )
    epsg = int(run.facts["epsg"])
    if len(traces) and traces.crs is not None and traces.crs.to_epsg() != epsg:
        traces = traces.to_crs(epsg=epsg)
    lines = dict(zip(traces["hole_id"].astype(str), traces.geometry, strict=True))
    return ranking.holes_in_areas(lines, outlines)


def _area_row(
    name, area, posterior, priors, factors, labels, *, barren, top, observed, prior_flag_share
):
    """An area's deposit models as the ranking shows them, and one row per model with its prior,
    relative weight, weighted support ratio against barren ground and its term of the divergence, barren
    ground's row marked (``barren``)."""

    from mining_pipeline.core.interpretation import area_ranking as ranking

    kl, ceiling = ranking.divergence(posterior, priors)
    families = ranking.families_observed(observed)
    first = max(posterior, key=lambda key: (posterior[key], key))
    row: dict[str, Any] = {
        "licence": name,
        "area": area,
        "ranked_first": labels[first],
        "leading_model": top,
        "leading_label": labels.get(top) if top else None,
        "leading_weight": posterior.get(top) if top else None,
        "leading_support_ratio": factors.get(top) if top else None,
        "barren_weight": posterior[barren],
        "kl_posterior_prior_nats": kl,
        "kl_ceiling_nats": ceiling,
        "kl_share_of_ceiling": kl / ceiling,
        "rests_on_prior": ranking.rests_on_prior(kl, ceiling, prior_flag_share),
        "families_observed": len(families),
        "families": ", ".join(families),
    }
    weights = [
        {
            "licence": name,
            "area": area,
            "model": key,
            "label": labels[key],
            "prior": priors[key],
            "relative_weight": posterior[key],
            "support_ratio_vs_barren": factors[key],
            "kl_term_nats": posterior[key] * math.log(posterior[key] / priors[key])
            if posterior[key] > 0
            else 0.0,
            "barren": key == barren,
        }
        for key in sorted(posterior, key=lambda key: -posterior[key])
    ]
    return row, weights


@dataclass(frozen=True)
class _Drafted:
    """A ranked licence as the rank stability scores it again (``licence``), the hypotheses it
    compiles to at the drafted numbers (``compiled``) and each area scored under them
    (``scored``, ``rank_stability.rescore``)."""

    licence: Any
    compiled: Any
    scored: dict[str, dict[str, Any]]


def _stability_inputs(
    entry: LicenceAreas,
    base: Path,
    run,
    value,
    check=None,
    placed: dict[str, list[str]] | None = None,
    kind_weight: float = 1.0,
) -> _Drafted:
    """A ranked licence's areas as the rank stability scores them again: the licence's deposit
    priors compiled with the run's barren rows, each area's observations as the run recorded
    them, its economics and deposit chances as the value run recorded them, and, with a deposit
    check, the readings of the holes ``placed`` in it (by area) and the surface readings they
    replace, each unit counting ``kind_weight`` of one observation
    (``drilled_update.area_holes``).

    Refused: a licence that names no deposit priors, priors or a catalogue version other than
    the run's, and priors and a catalogue under which the run's own areas do not score again to
    the run's weights, support ratios and values, since the draws would then not be centred on
    what the ranking shows."""

    from mining_pipeline.core.economics.mine_economics import BASE_RATES
    from mining_pipeline.core.interpretation import drilled_update, rank_stability
    from mining_pipeline.core.interpretation.deposit_models import load_licence

    # A run valued before the chance of a deposit holds conditional values alone, which would
    # rank on another basis than the rest.
    value.base_rate()
    if not entry.hypotheses:
        raise ValueError(
            f"{entry.name} names no deposit priors (hypotheses): the rank stability scores its "
            "areas again under the licence file its deposit-hypotheses run was scored with"
        )
    path = beside(entry.hypotheses, base)
    compiled = load_licence(path)
    run.check_licence(compiled)
    version = str(run.facts["catalogue"]["version"])
    if compiled.catalogue.version != version:
        raise ValueError(
            f"{path} compiles against catalogue {compiled.catalogue.version}, while "
            f"{run.run_id} was scored with {version}"
        )
    compiled = run.scored_as(compiled)
    rankings = run.rankings[run.rankings["kind"] == "area"]
    areas = {}
    for area in dict.fromkeys(rankings["target"].astype(str)):
        observations = run.observations(area)
        holes = None
        if check is not None:
            holes = drilled_update.area_holes(
                compiled,
                observations,
                {hole: check.observations(hole) for hole in (placed or {}).get(area, [])},
                kind_weight,
            )
        areas[area] = rank_stability.AreaInputs(
            observations=observations,
            economics=value.target_economics("area", area, None),
            chances={rate: value.deposit_chances("area", area, rate) for rate in BASE_RATES},
            holes=holes,
        )
    licence = rank_stability.LicenceInputs(entry.name, compiled, areas)
    drafted = rank_stability.compiled_for(
        licence, licence.compiled.catalogue, licence.compiled.licence
    )
    scored = rank_stability.rescore(licence, drafted, BASE_RATES)
    for area, item in scored.items():
        differs = _rescoring_differs(item, run, value, area, compiled.barren)
        if differs:
            raise ValueError(
                f"{area} scored again under {path} gives other {', '.join(differs)} than "
                f"{run.run_id} and {value.run_id}: name the deposit priors and catalogue the runs "
                "were made with"
            )
    return _Drafted(licence, drafted, scored)


def _rescoring_differs(scored, run, value, area: str, barren: str) -> list[str]:
    """What of an area scored again at the drafted numbers differs from its runs' records."""

    from mining_pipeline.core.economics.mine_economics import BASE_RATES

    def close(a, b, relative: float, absolute: float) -> bool:
        a, b = float(a), float(b)
        if math.isnan(a) or math.isnan(b):
            return math.isnan(a) and math.isnan(b)
        return math.isclose(a, b, rel_tol=relative, abs_tol=absolute)

    weights = run.posteriors(area, "area")
    factors = run.support_ratios(area, barren)
    target = value.targets[(value.targets["kind"] == "area") & (value.targets["target"] == area)]
    found = []
    if set(weights) != set(scored["weights"]) or not all(
        close(scored["weights"][key], weights[key], 0.0, 1e-9) for key in weights
    ):
        found.append("relative weights")
    if not all(close(scored["support_ratios"][key], factors[key], 1e-6, 0.0) for key in factors):
        found.append("support ratios")
    row = target.iloc[0]
    columns = [f"value_mean_usd_{rate}" for rate in BASE_RATES] + ["conditional_value_mean_usd"]
    if not all(close(scored[column], row[column], 1e-6, 1.0) for column in columns):
        found.append("values")
    if not close(scored["p_economic_low"], row["p_economic_low"], 0.0, 1e-9):
        found.append("P(economic)")
    return found


def _by_licence(items, licence_of, kind: str) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for item in items:
        name = licence_of(item)
        if name in found:
            raise ValueError(f"two {kind} runs of {name}: {found[name].run_id} and {item.run_id}")
        found[name] = item
    return found


def execute(
    spec_path: Path,
    output: Path,
    *,
    hypotheses_runs=(),
    value_runs=(),
    drill_runs=(),
    check_runs=(),
    hole_value_runs=(),
) -> dict[str, Any]:
    """Rank every area of the declared licences from the runs given and write the outputs into
    ``output``."""

    from mining_pipeline.core.economics.mine_economics import BASE_RATES
    from mining_pipeline.core.interpretation import area_ranking as ranking
    from mining_pipeline.core.interpretation import rank_stability
    from mining_pipeline.core.processing_standard import read_specification
    from mining_pipeline.engine.workflows.package_layers import package_lineage
    from mining_pipeline.products import area_ranking as product
    from mining_pipeline.products import deposit_check, deposit_hypotheses, deposit_value
    from mining_pipeline.products.hole_value import read_hole_values

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = AreaRankingSpec.model_validate(
        read_specification(spec_path, "interpretation.area-ranking")
    )
    declared = {item.name: item for item in spec.licences}

    hypotheses = _by_licence(
        [deposit_hypotheses.read_results(Path(item)) for item in hypotheses_runs],
        lambda run: str(run.facts["project"]),
        "deposit-hypotheses",
    )
    undeclared = sorted(set(hypotheses) - set(declared))
    if undeclared:
        raise ValueError(f"runs of licences the specification does not declare: {undeclared}")
    licence_of_run = {run.run_id: name for name, run in hypotheses.items()}

    def licence_of(run_id, reader: str) -> str:
        if run_id not in licence_of_run:
            raise ValueError(
                f"{reader} was made on deposit-hypotheses run {run_id}, which is not ranked: "
                f"give the runs made on {sorted(licence_of_run)}"
            )
        return licence_of_run[run_id]

    values = _by_licence(
        [deposit_value.read_results(Path(item)) for item in value_runs],
        lambda run: licence_of(run.facts["hypotheses_run"], run.run_id),
        "deposit-value",
    )
    checks = _by_licence(
        [deposit_check.read_results(Path(item)) for item in check_runs],
        lambda run: licence_of(run.hypotheses_run, run.run_id),
        "deposit-check",
    )
    differences = ranking.basis_differences(
        {
            run.run_id: str(run.facts["catalogue"]["version"])
            for run in (*hypotheses.values(), *checks.values())
        },
        {run.run_id: run.economic_inputs for run in values.values()},
    )
    if differences:
        raise ValueError("the runs do not stand on one basis: " + "; ".join(differences))

    drills: dict[tuple[str, str], DrillRun] = {}
    for item in drill_runs:
        drill = read_drill_run(Path(item))
        licence = licence_of(drill.hypotheses_run, drill.run_id)
        value = values.get(licence)
        if value is not None and drill.value_run not in (None, value.run_id):
            raise ValueError(
                f"{drill.run_id} valued its realisations with {drill.value_run}, not the ranked "
                f"{value.run_id}"
            )
        area = drill.target_name
        if drill.target_kind != "area":
            bodies = hypotheses[licence].bodies
            owner = bodies.loc[bodies["target"].astype(str) == area, "area"]
            if not len(owner) or pd.isna(owner.iloc[0]):
                raise ValueError(f"{drill.run_id} aims at {area}, which lies in no area")
            area = str(owner.iloc[0])
        if (licence, area) in drills:
            raise ValueError(
                f"two drill calculations of {licence}, {area}: "
                f"{drills[licence, area].run_id} and {drill.run_id}"
            )
        drills[licence, area] = drill
    by_drill_run = {drill.run_id: key for key, drill in drills.items()}
    hole_values: dict[tuple[str, str], dict[str, Any]] = {}
    for item in hole_value_runs:
        run = read_hole_values(Path(item))
        if run.drill_run not in by_drill_run:
            raise ValueError(f"{run.run_id} values {run.drill_run}, which is not ranked")
        key = by_drill_run[run.drill_run]
        valued_with = (run.facts.get("runs") or {}).get("value_run")
        if key[0] in values and valued_with not in (None, values[key[0]].run_id):
            raise ValueError(f"{run.run_id} valued its holes with {valued_with}")
        if key in hole_values:
            raise ValueError(f"two hole-value runs of {run.drill_run}")
        hole_values[key] = _hole_values(run)

    found, drafted = [], []
    for entry in spec.licences:
        run, value, check = (
            hypotheses.get(entry.name),
            values.get(entry.name),
            checks.get(entry.name),
        )
        placed = _holes_by_trace(check, run) if check is not None and run is not None else {}
        # The table's weights and values after drilling are the rank stability's own scoring at
        # the drafted numbers, so the draws are centred on what the table shows.
        own = (
            _stability_inputs(entry, base, run, value, check, placed, spec.drilled_kind_weight)
            if value is not None
            else None
        )
        if own is not None:
            drafted.append(own)
        found.append(
            _licence_rows(
                entry,
                run=run,
                value=value,
                check=check,
                placed_holes=placed,
                drafted=own,
                drills={area: d for (lic, area), d in drills.items() if lic == entry.name},
                hole_values={
                    area: h for (lic, area), h in hole_values.items() if lic == entry.name
                },
                prior_flag_share=spec.prior_flag_share,
            )
        )
    ranked = ranking.rank_areas([row for item in found for row in item.rows])
    stability = rank_stability.stability(
        [item.licence for item in drafted],
        rank_stability.Settings(**spec.stability.model_dump()),
        rates=BASE_RATES,
        base_rate=next(iter(values.values())).base_rate() if values else BASE_RATES[0],
    )
    held = {(item["licence"], item["area"]): item for item in stability.areas}
    for row in ranked:
        summary = held.get((row["licence"], row["area"]))
        if summary is not None:
            rate = stability.record["base_rate"]
            row["top_three_in_licence"] = summary[f"top_three_in_licence_{rate}"]
            row["top_three_overall"] = summary[f"top_three_overall_{rate}"]
            row["leading_model_kept"] = summary["leading_model_kept"]
    provisional = [
        name
        for name, run in values.items()
        if str(run.facts.get("status", "")).upper().startswith("PROVISIONAL")
    ]
    status = (
        "PROVISIONAL: ranked on deposit-value runs whose economic inputs await the owner's "
        f"confirmation ({', '.join(provisional)})"
        if provisional
        else "Ranked on deposit-value runs whose economic inputs the owner has confirmed"
    )
    runs = [
        Path(item)
        for item in (*hypotheses_runs, *value_runs, *drill_runs, *check_runs, *hole_value_runs)
    ]
    facts = product.write_ranking(
        Path(output),
        project=spec.project,
        epsg=spec.epsg,
        rows=ranked,
        licences=[item.record for item in found],
        weights=[row for item in found for row in item.weights],
        holes=[row for item in found for row in item.holes],
        drilled=[row for item in found for row in item.drilled],
        outlines=[outline for item in found for outline in item.outlines],
        translations=spec.translations,
        status=status,
        prior_flag_share=spec.prior_flag_share,
        drilled_kind_weight=spec.drilled_kind_weight,
        stability=stability,
        provenance=package_lineage(
            spec,
            base,
            runs,
            [
                spec_path,
                *(
                    path
                    for entry in spec.licences
                    if entry.hypotheses
                    for path in _hypotheses_files(beside(entry.hypotheses, base))
                ),
            ],
        ),
    )
    return {
        "status": status,
        "areas": facts["areas"],
        "licences": facts["licences"],
        "outputs": facts["outputs"],
        "qualification": product.QUALIFICATION,
    }
