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
divergence and the families of evidence are ``core.interpretation.area_ranking``'s, the outputs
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

from mining_pipeline.products.sheet_package import ProvenanceRegister

__all__ = ["AreaRankingSpec", "LicenceAreas", "execute", "read_drill_run", "source_paths"]

#: A drill calculation's record every finished run writes.
DRILL_MARKER = "Targeting_Run.json"


class LicenceAreas(BaseModel):
    """A licence ranked, by the name its runs record (``project``), and the areas expected of
    it; an area its deposit-hypotheses run did not score is listed with what it lacks, and the
    run's areas are ranked whether declared or not."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    areas: tuple[str, ...] = ()


class AreaRankingSpec(BaseModel):
    """The native specification, laid over the processing standard's section: the ranking's
    title (``project``), the coordinate system of its GeoPackage and QGIS project (``epsg``:
    licences in different UTM zones are drawn together in one), the licences ranked with the
    areas expected of each, the names its page shows in other languages (``translations``,
    ``{"mn": {English: Mongolian}}``, as a scene's are), the ``archive_root`` and ``provenance``
    of the Sources, and from the standard the share of its ceiling below which an area's
    divergence flags it as resting mostly on the priors (``prior_flag_share``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    licences: tuple[LicenceAreas, ...] = Field(min_length=1)
    translations: dict[str, dict[str, str]] = Field(default_factory=dict)
    archive_root: str | None = None
    provenance: tuple[ProvenanceRegister, ...] = ()
    prior_flag_share: float = Field(gt=0, lt=1)
    standard_exceptions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _each_licence_once(self):
        names = Counter(item.name for item in self.licences)
        twice = sorted(name for name, count in names.items() if count > 1)
        if twice:
            raise ValueError(f"licences declared more than once: {twice}")
        return self


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The governance records the Sources read; the ranking reads no other file of its own."""

    from mining_pipeline.engine.workflows import package_layers

    return package_layers.source_paths(spec, base)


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
    from mining_pipeline.products import sheet_package

    folder, run_id = sheet_package.run_folder(Path(folder), "drilling.calculate", DRILL_MARKER)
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
        return pd.read_csv(path) if path.is_file() else pd.DataFrame()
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
    rows, their deposit models' weights, its holes placed in an area and its areas' outlines
    (``(licence, area, geometry, epsg)``)."""

    record: dict[str, Any]
    rows: list[dict[str, Any]] = field(default_factory=list)
    weights: list[dict[str, Any]] = field(default_factory=list)
    holes: list[dict[str, Any]] = field(default_factory=list)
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
    entry: LicenceAreas, *, run, value, check, drills, hole_values, prior_flag_share: float
) -> _Licence:
    """One licence's areas, each read from its runs: ``run`` its deposit-hypotheses run,
    ``value`` its deposit-value run and ``check`` its deposit check (each None where it has
    none), ``drills`` its drill calculations and ``hole_values`` its best holes, by area;
    ``prior_flag_share`` the share of its ceiling below which an area's divergence flags it."""

    from mining_pipeline.core.interpretation import area_ranking as ranking
    from mining_pipeline.products.area_ranking import LACKS, NOT_SCORED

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
    geometry = {str(feature.target): feature.geometry for feature in run.areas.itertuples()}
    placed: dict[str, dict[str, Any]] = {}
    if check is not None:
        placed, hole_rows = ranking.holes_against_null(
            _holes_by_trace(
                check, run, {area: geometry[area] for area in scored if area in geometry}
            ),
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
            run.bayes_factors(area, barren),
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
        row["lacks"] = "; ".join(lacks_here)
        found.rows.append(row)
        found.weights += weights
        if area in geometry:
            found.outlines.append((name, area, geometry[area], int(run.facts["epsg"])))
    return found


def _holes_by_trace(check, run, outlines: dict[str, Any]) -> dict[str, list[str]]:
    """Each area's holes by their traces (``area_ranking.holes_in_areas``), the check's traces
    moved into the deposit-hypotheses run's coordinate system where they are in another.

    Refused: a check that judged holes but drew no trace, since its holes could not be placed.
    """

    from mining_pipeline.core.interpretation import area_ranking as ranking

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
    relative weight, Bayes factor against barren ground and its term of the divergence."""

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
        "leading_bayes_factor": factors.get(top) if top else None,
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
            "bayes_factor_vs_barren": factors[key],
            "kl_term_nats": posterior[key] * math.log(posterior[key] / priors[key])
            if posterior[key] > 0
            else 0.0,
        }
        for key in sorted(posterior, key=lambda key: -posterior[key])
    ]
    return row, weights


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

    from mining_pipeline.core.interpretation import area_ranking as ranking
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
        {run.run_id: str(run.facts["catalogue"]["version"]) for run in hypotheses.values()},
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

    found = [
        _licence_rows(
            entry,
            run=hypotheses.get(entry.name),
            value=values.get(entry.name),
            check=checks.get(entry.name),
            drills={area: d for (lic, area), d in drills.items() if lic == entry.name},
            hole_values={area: h for (lic, area), h in hole_values.items() if lic == entry.name},
            prior_flag_share=spec.prior_flag_share,
        )
        for entry in spec.licences
    ]
    ranked = ranking.rank_areas([row for item in found for row in item.rows])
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
        outlines=[outline for item in found for outline in item.outlines],
        translations=spec.translations,
        status=status,
        prior_flag_share=spec.prior_flag_share,
        provenance=package_lineage(spec, base, runs, [spec_path]),
    )
    return {
        "status": status,
        "areas": facts["areas"],
        "licences": facts["licences"],
        "outputs": facts["outputs"],
        "qualification": product.QUALIFICATION,
    }
