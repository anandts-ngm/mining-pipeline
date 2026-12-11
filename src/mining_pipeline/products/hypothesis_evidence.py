"""The evidence package of every anomaly body a deposit-hypotheses run scored.

One short PDF per body sets its leading deposit model against the others: the full ranking and
how far apart the leading models are, the body's geometry measured on its own cells, every
observation's contribution to every model's Bayes factor against barren ground (summing to the
run's recorded factor), the scoring again with each family of evidence left out and under equal
priors, the area around it kept apart from it, what would separate the leading models, and the
runs and code behind it. A workbook gathers the run's own tables and the packages' tables, its
first sheet the index of the PDFs by each body's stable reference (``scene_deposits.node_id``,
the 3-D view's node of the body).

Nothing is scored here that the run did not score. Each body's observations are read back from
the run's records (``HypothesesRun.observations``) and scored again by the one scorer
(``evidence_contract.score``) only to check they give the run's numbers to within
``evidence_account.REPRODUCED_WITHIN`` (a body that does not is refused) and to score the
sensitivities, which change what is scored and never how. Bodies are anomaly bodies of
inversion models and their rankings exploration results under the JORC Code (2012): the text
names explanations a body's evidence favours, never what a body is (:func:`check_wording`).
"""

from __future__ import annotations

import json
import math
import re
import textwrap
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.interpretation import evidence_account as account_of
from mining_pipeline.core.interpretation import evidence_contract as contract
from mining_pipeline.core.interpretation.deposit_bands import TIE, evidence_band, glow_band
from mining_pipeline.products import map_sheets
from mining_pipeline.products.sheet_package import ProvenanceRegister

__all__ = [
    "FAMILY_TITLES",
    "NOT_TESTED",
    "PACKAGE",
    "STANCES",
    "BodyAccount",
    "EvidenceSpec",
    "account",
    "check_wording",
    "write_package",
]

#: What the packages' index names their kind (``<stem>_Index.json``).
PACKAGE = "hypothesis evidence"
STEM = "Hypothesis_Evidence"
#: What a family of evidence is called on the pages, in the order the pages give them, with the
#: families no deposit-hypotheses run scores on their own (trench channels, read with the rock
#: chips, and drilling, read by ``drilling.deposit-check``).
FAMILY_TITLES = {
    "geometry": "Geometry of the body (shape, size, depth)",
    "geology": "Geology (host rock, intrusion proximity)",
    "magnetics": "Magnetics",
    "ip": "IP (chargeability)",
    "resistivity": "Resistivity",
    "soils": "Soils",
    "rock chips": "Rock chips",
    "trench channels": "Trench channels",
    "drilling": "Drilling",
    "remote sensing": "Remote sensing (satellite mineral systems)",
}
#: What an observation says of the leading model against another (barren ground or the second
#: model): it favours the leading model, favours the other, the two expect it equally, it was
#: not observed, it was set aside, or it was observed but not scored.
STANCES = ("supports", "contradicts", "inconclusive", "unobserved", "set aside", "unknown")
#: How a sensitivity the run's records cannot answer is reported, never as a result.
NOT_TESTED = "not tested"
#: The words no page may use of a body: it is an anomaly body of an inversion model and its
#: ranking an exploration result (JORC Code 2012, clauses 18 and 19), not a deposit,
#: mineralisation, an orebody, a resource, a reserve or an Exploration Target. ``deposit`` is
#: allowed only as part of the name of the method (``deposit model``, ``deposit hypotheses``,
#: ``deposit type``, ``deposit-check``) and of a body's reference (``deposit:<run>:<body>``).
FORBIDDEN = re.compile(
    r"\b(?:ore\s*bod(?:y|ies)|ores?|mineralis(?:ation|ed)|mineraliz(?:ation|ed)|resources?|"
    r"reserves?|exploration\s+targets?|deposits?(?!\s*[- ]?(?:models?|hypothes[ie]s|types?|"
    r"check|bands?)\b|:))\b",
    re.IGNORECASE,
)
#: The line every page of a package ends with.
FOOTER = (
    "Exploration results (JORC Code 2012): an anomaly body of an inversion model, its "
    "explanations ranked by the catalogue's drafted likelihoods and the licence's priors; no "
    "tonnage or grade is estimated."
)
#: The characters a line of a text page holds at the pages' type size.
LINE = 150


class EvidenceSpec(BaseModel):
    """What the packages draw beside the run; every setting is presentation or selection.

    ``hypotheses`` is the licence's priors file the run was scored with (the area ranking and
    the deposit check read a run the same way); ``boundary`` (with its ``boundary_layer``) the
    licence drawn on each body's context map and ``terrain`` the hillshade under it. The run's
    own area outlines are drawn. ``packaged_areas`` and ``packaged_bodies`` choose the bodies
    packaged, every body of the run where both are empty; ``variants`` paints each body's model
    again for its threshold and depth-of-investigation variants (``scene_deposits``), which
    needs its inversion run. ``notes`` are what is known of the runs behind the packages that
    their records do not say (a method changed between runs, say), printed with the
    limitations of every package. ``archive_root`` and ``provenance`` are the Sources' archive root
    and governance folders, as in every package."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    hypotheses: str = Field(min_length=1)
    boundary: str | None = None
    boundary_layer: str | None = None
    terrain: str | None = None
    packaged_areas: tuple[str, ...] = ()
    packaged_bodies: tuple[str, ...] = ()
    variants: bool = True
    notes: tuple[str, ...] = ()
    archive_root: str | None = None
    provenance: tuple[ProvenanceRegister, ...] = ()


@dataclass
class BodyAccount:
    """Everything a body's package shows, read from its run and scored again where marked."""

    reference: str
    target: str
    body: str
    area: str | None
    barren: str
    labels: dict[str, str]
    priors: dict[str, float]
    observations: dict[str, contract.Observation]
    scored: dict[str, Any]
    factors: dict[str, dict[str, float]]
    families: dict[str, dict[str, float]]
    recorded: dict[str, float]
    reconciled: float
    leading: str | None
    second: str | None
    separation: dict[str, Any] | None
    needed: dict[str, float]
    leave_out: list[dict[str, Any]]
    equal: dict[str, Any]
    discriminating: list[dict[str, Any]]
    evidence: pd.DataFrame
    dimension: dict[str, Any]
    source: dict[str, Any] = field(default_factory=dict)
    geometry: dict[str, Any] | None = None
    geometry_note: str = ""
    coinciding: list[dict[str, Any]] = field(default_factory=list)
    level_basis: str = ""
    cells: Any = None
    context: dict[str, Any] = field(default_factory=dict)
    sensitivity: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ranked(self) -> list[str]:
        return list(self.scored["ranked"])

    @property
    def barren_first(self) -> bool:
        return self.ranked[0] == self.barren

    @property
    def barren_rank(self) -> int:
        return self.ranked.index(self.barren) + 1

    @property
    def stem(self) -> str:
        from mining_pipeline.products.sheet_package import safe_name

        return safe_name(self.target, "body")


# ---- the account ------------------------------------------------------------------------------
def _contributions(run, target: str) -> dict[tuple[str, str], float]:
    from mining_pipeline.products.deposit_hypotheses import FOLDER

    table = pd.read_csv(run.folder / FOLDER / "tables" / "contributions.csv")
    rows = table[(table["target"] == target) & (table["kind"] == "body")]
    return {
        (str(evidence), str(model)): float(value)
        for evidence, model, value in zip(
            rows["evidence"], rows["model"], rows["against_barren"], strict=True
        )
    }


def stance(item: contract.Observation, factor: float | None) -> str:
    """What an observation says of the leading model against another (:data:`STANCES`), from
    its factor between the two (``None`` where it was not scored)."""

    if item.status == contract.SET_ASIDE:
        return "set aside"
    if not item.observed:
        return "unobserved"
    if factor is None or math.isnan(factor):
        return "unknown"
    if math.isclose(factor, 1.0, rel_tol=TIE):
        return "inconclusive"
    return "supports" if factor > 1.0 else "contradicts"


def account(run, compiled, target: str, *, inventory=None) -> BodyAccount:
    """The body ``target`` of the deposit-hypotheses run ``run`` (``HypothesesRun``) as its
    package shows it, under ``compiled`` (the licence file the run was scored with, as
    ``HypothesesRun.scored_as`` gives it). Its observations are read back and scored again, and
    refused unless they give the run's factors, weights and contributions
    (``evidence_account.reproduce``). ``inventory`` is the body's model painted again (its
    painted model and inventory body, ``scene_deposits.scored_bodies``), which gives its
    variants; without it, its geometry is the run's record alone."""

    from mining_pipeline.products.scene_deposits import node_id

    barren = compiled.barren
    observations = run.observations(target, "body")
    recorded = run.bayes_factors(target, barren)
    scored = account_of.reproduce(
        compiled,
        observations,
        factors=recorded,
        weights=run.posteriors(target, "body"),
        contributions=_contributions(run, target),
        label=target,
    )
    factors = account_of.log10_factors(scored, barren)
    families = account_of.family_factors(factors)
    reconciled = max(
        (
            abs(sum(row.get(key, 0.0) for row in factors.values()) - math.log10(recorded[key]))
            for key in compiled.model.keys
            if recorded[key] > 0
        ),
        default=0.0,
    )
    leading, second = _leading_two(compiled, scored)
    evidence = run.evidence()
    evidence = evidence[(evidence["target"] == target) & (evidence["kind"] == "body")]
    bodies = run.bodies
    row = bodies[bodies["target"] == target].iloc[0]
    area = row["area"] if isinstance(row["area"], str) and row["area"] else None
    dimension = _dimension(run, target)
    run_prefix = target.split(" ", 1)[0]
    found = (
        account_of.discriminating(compiled, leading, second, observations, scored)
        if (leading and second)
        else []
    )
    result = BodyAccount(
        reference=node_id(run.run_id, target),
        target=target,
        body=target.split(" ", 1)[1] if " " in target else target,
        area=area,
        barren=barren,
        labels={key: str(compiled.model.hypotheses[key]["label"]) for key in compiled.model.keys},
        priors={key: float(value) for key, value in compiled.model.priors.items()},
        observations=observations,
        scored=scored,
        factors=factors,
        families=families,
        recorded=recorded,
        reconciled=reconciled,
        leading=leading,
        second=second,
        separation=account_of.separation(recorded, leading, second) if leading and second else None,
        needed=account_of.factors_needed(compiled),
        leave_out=account_of.leave_family_out(compiled, observations),
        equal=account_of.with_equal_priors(compiled, observations),
        discriminating=found,
        evidence=evidence,
        dimension=dimension,
        source=_source(run, run_prefix, str(row["model"])),
        cells=_cells(run, target),
    )
    if inventory is not None:
        _add_geometry(result, *inventory)
    else:
        result.geometry_note = (
            "The body's model was not painted again, so its variants and 3-D attitude are not "
            "shown; its dimensions are the run's own."
        )
    result.context = _context(run, result, compiled)
    result.sensitivity = sensitivity_rows(result, compiled)
    return result


def _leading_two(compiled, scored) -> tuple[str | None, str | None]:
    """The leading deposit model of a scoring and the one after it, each by the run's own rule
    (``products.deposit_hypotheses``): the highest-ranked model other than barren ground."""

    from mining_pipeline.products.deposit_hypotheses import _leading

    first = _leading(compiled, scored)
    rest = {"ranked": [key for key in scored["ranked"] if key != first]}
    return first, (_leading(compiled, rest) if first is not None else None)


def _dimension(run, target: str) -> dict[str, Any]:
    """The body's dimensions as the run wrote them (``tables/body_dimensions.csv``), never
    measured again."""

    from mining_pipeline.products.deposit_hypotheses import FOLDER

    table = pd.read_csv(run.folder / FOLDER / "tables" / "body_dimensions.csv")
    rows = table[table["target"] == target]
    if len(rows) != 1:
        raise ValueError(f"{run.run_id} records no dimensions of {target}")
    return {str(key): value for key, value in rows.iloc[0].items()}


def _source(run, run_id: str, model: str) -> dict[str, Any]:
    """The inversion the body was found in, as the run's facts record it: its fit, depth of
    investigation and decision use."""

    inputs = run.facts.get("inputs") or {}
    for item in [*(inputs.get("ip_models") or []), *(inputs.get("magnetic_models") or [])]:
        if item.get("run") == run_id and str(item.get("source", "")).startswith(
            f"{run_id}:{model.split(':', 1)[0]}"
        ):
            return {"run": run_id, "model": model, **item}
    return {"run": run_id, "model": model}


def _cells(run, target: str):
    from mining_pipeline.core.interpretation.target_table import BodyCells

    cells = run.body_cells
    if cells is None:
        return None
    own = cells[cells["target"] == target]
    if own.empty:
        return None
    points = own[["easting", "northing", "elevation_m"]].to_numpy(float)
    return BodyCells(target, points, float(own["cell_m"].iloc[0]))


def _add_geometry(result: BodyAccount, painted, body) -> None:
    from mining_pipeline.core.interpretation.body_characteristics import of_inventory_body

    result.geometry = of_inventory_body(body, painted.model.judged)
    record = body.record or {}
    result.level_basis = str(record.get("level_basis") or "")
    result.coinciding = [
        {"name": item["name"], "level": float(item["level"]), "with": item["coincides_with"]}
        for item in body.variants or ()
        if item.get("family") in ("cutoff", "doi") and item.get("coincides_with")
    ]
    facts = getattr(painted.result, "facts", None) or {}
    result.geometry["population_percentiles"] = facts.get("population_percentiles")


def _context(run, result: BodyAccount, compiled) -> dict[str, Any]:
    """What lies around the body, kept apart from it: its area's own ranking (the area scored
    as a target of its own), the run's other bodies within the reach the geochemistry is read
    over (``body_reach_m``), and how many records each family read."""

    from shapely.ops import unary_union

    reach = float(compiled.cut("geochemistry", "body_reach_m"))
    bodies = run.bodies
    own = bodies[bodies["target"] == result.target].geometry.iloc[0]
    near = []
    for row in bodies.itertuples():
        if row.target == result.target or row.geometry is None:
            continue
        distance = float(own.distance(row.geometry))
        if distance <= reach:
            near.append(
                {
                    "target": str(row.target),
                    "distance_m": distance,
                    "leading": str(row.leading_deposit_model),
                    "leading_bayes_factor": float(row.leading_bayes_factor),
                    "barren_first": str(row.top_model) == result.barren,
                }
            )
    area = None
    if result.area is not None:
        area = run.ranking(result.area, "area", result.barren)
        rows = run.areas[run.areas["area"] == result.area]
        area["geometry"] = unary_union(list(rows.geometry)) if len(rows) else None
    return {"reach_m": reach, "near": near, "area": area, "footprint": own}


# ---- the words --------------------------------------------------------------------------------
def check_wording(text: str, name: str) -> None:
    """Refuse a page whose text says what a body is beyond an anomaly body and its ranked
    explanations (:data:`FORBIDDEN`), naming the page and the words."""

    found = sorted({hit.group(0) for hit in FORBIDDEN.finditer(text)})
    if found:
        raise ValueError(f"{name} uses words the JORC Code reserves: {', '.join(found)}")


def _bf(value: float | None) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return map_sheets.MISSING
    if math.isinf(value):
        return "unbounded" if value > 0 else "0"
    return f"{value:.4g}"


def _log(value: float | None) -> str:
    if value is None or math.isnan(value):
        return map_sheets.MISSING
    if math.isinf(value):
        return "unbounded" if value > 0 else "ruled out"
    return f"{value:+.3f}"


def _number(value, digits: int = 1, unit: str = "") -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return map_sheets.MISSING
    text = f"{float(value):,.{digits}f}"
    return f"{text} {unit}".strip()


def _share(value) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return map_sheets.MISSING
    return f"{100 * float(value):.0f} %"


def _wrap(text: str, indent: str = "") -> list[str]:
    return textwrap.wrap(
        str(text), LINE, initial_indent=indent, subsequent_indent=indent + "  "
    ) or [""]


def _name(result: BodyAccount, key: str | None) -> str:
    return map_sheets.MISSING if key is None else result.labels.get(key, key)


def _band_words(band: str) -> str:
    return {
        "weak": "not worth more than a bare mention",
        "positive": "positive",
        "strong": "strong",
        "very strong": "very strong",
    }[band]


def summary_lines(result: BodyAccount, project: str, run_id: str) -> list[str]:
    """The summary page: the reference, the full ranking, how far apart the leading models are,
    why barren ground is or is not first, the four things kept apart, and the next evidence
    worth reading."""

    scored, barren = result.scored, result.barren
    lines = [
        f"Reference {result.reference}",
        f"Body {result.body}, scored by {run_id}; detail area "
        f"{result.area or 'none (licence-wide)'}.",
        "",
        "Every explanation the catalogue ranks, by relative weight (the posterior under the drafted "
        "likelihoods and the licence's priors) and by Bayes factor against barren ground (the "
        "evidence alone):",
        "",
        f"  {'Rank':<5}{'Model':<58}{'Prior':>7}{'Bayes factor':>14}{'log10':>8}"
        f"{'Weight':>9}{'Needs':>8}  Band of evidence",
    ]
    for rank, key in enumerate(result.ranked, start=1):
        factor = result.recorded[key]
        lines.append(
            f"  {rank:<5}{_name(result, key)[:57]:<58}{result.priors[key]:>7.2f}"
            f"{_bf(factor):>14}{_log(math.log10(factor) if factor > 0 else -math.inf):>8}"
            f"{scored['probabilities'][key]:>9.4f}"
            f"{(_bf(result.needed[key]) if key != barren else 'ref'):>8}  "
            f"{'reference' if key == barren else glow_band(factor)}"
        )
    lines += [
        "",
        "  Needs: the factor against barren ground a model needs for its relative weight to "
        "reach barren ground's under these priors.",
        "",
    ]
    lines += _separation_lines(result)
    lines += [""] + _barren_lines(result)
    lines += [""] + _kept_apart_lines(result)
    lines += [""] + _next_lines(result)
    return [part for line in lines for part in (_wrap(line) if len(line) > LINE else [line])]


def _separation_lines(result: BodyAccount) -> list[str]:
    if result.separation is None:
        return ["Fewer than two deposit models are ranked; no separation is given."]
    item = result.separation
    first, second = item["first"], item["second"]
    ratio = item["ratio"]
    plain = (
        "the evidence barely separates them"
        if item["band"] == "weak"
        else f"the evidence separates them ({_band_words(item['band'])})"
    )
    return [
        f"Leading deposit models: {_name(result, first)} (Bayes factor {_bf(result.recorded[first])}) "
        f"and {_name(result, second)} ({_bf(result.recorded[second])}). Their Bayes factor "
        f"against each other is {_bf(ratio)} (log10 {_log(item['log10'])}), "
        f"{_band_words(item['band'])} on the scale of Kass and Raftery (1995): {plain}.",
    ]


def _barren_lines(result: BodyAccount) -> list[str]:
    barren = result.barren
    leading = result.leading
    if leading is None:
        return ["No deposit model is ranked."]
    factor = result.recorded[leading]
    need = result.needed[leading]
    prior = result.priors[barren]
    if result.barren_first:
        return [
            f"Barren ground ranks first. Its prior is {prior:.2f}, so a model with prior "
            f"{result.priors[leading]:.2f} needs a Bayes factor of {_bf(need)} against it to "
            f"match its weight; the leading model's is {_bf(factor)}, short of it. The body is "
            "packaged all the same: what it showed, and what would change its ranking, are "
            "set out below.",
        ]
    return [
        f"Barren ground ranks {result.barren_rank} of {len(result.ranked)}: its prior of "
        f"{prior:.2f} would need the leading model's Bayes factor below {_bf(need)}; the "
        f"evidence gives {_bf(factor)}.",
    ]


def _kept_apart_lines(result: BodyAccount) -> list[str]:
    source = result.source
    geometry = result.geometry or {}
    status = geometry.get("threshold_extent_status") or NOT_TESTED
    inside = geometry.get("inside_doi_share")
    variants = [item for item in geometry.get("variants") or () if item.get("jaccard") is not None]
    overlap = (
        ", ".join(f"{item['name']} {item['jaccard']:.2f}" for item in variants)
        if variants
        else NOT_TESTED
    )
    leading = result.leading
    factor = result.recorded[leading] if leading else None
    return [
        "Four things kept apart:",
        f"  Survey quality: {source.get('fit_status') or map_sheets.MISSING}; depth of "
        f"investigation {source.get('doi_state') or map_sheets.MISSING}; decision use "
        f"{source.get('decision_use') or map_sheets.MISSING}.",
        f"  Geometric confidence: {_share(inside)} of its cells inside the depth of "
        f"investigation it is judged by ({geometry.get('doi_basis') or map_sheets.MISSING}); "
        f"separable at its level: {status.replace('_', ' ')}; overlap (Jaccard) with its "
        f"variants: {overlap}.",
        "  Separation of the deposit types: "
        + (
            f"{_bf(result.separation['ratio'])} between the leading two "
            f"({result.separation['band']})."
            if result.separation
            else map_sheets.MISSING
        ),
        f"  Strength of the evidence against barren ground: leading model's factor "
        f"{_bf(factor)} ({evidence_band(factor, result.barren_first)}).",
    ]


def _next_lines(result: BodyAccount) -> list[str]:
    if not result.discriminating:
        return ["Next evidence: no two deposit models to separate."]
    unread = [
        row
        for row in result.discriminating
        if row["status"] != contract.OBSERVED and row["family"] not in ("geometry",)
    ]
    best = (unread or result.discriminating)[0]
    first, second = result.leading, result.second
    how = (
        f"it is {best['status']} at the body"
        if best["status"] != contract.OBSERVED
        else f"it was read as {', '.join(best['levels'] or [])}"
    )
    return [
        f"Recommended next step: read {best['evidence']} ({best['family']}), the kind of "
        f"evidence "
        + ("not yet observed " if unread else "")
        + f"whose rows set {_name(result, first)} and {_name(result, second)} furthest apart "
        f"(Jeffreys divergence {best['divergence']:.2f}); {how}. Its level "
        f"{best['for_first']} would favour {_name(result, first)} by {_bf(best['for_first_ratio'])}, "
        f"{best['for_second']} would favour {_name(result, second)} by "
        f"{_bf(1 / best['for_second_ratio']) if best['for_second_ratio'] else 'without bound'}. "
        "This names evidence to gather; the choice of any hole is drilling.calculate's and the "
        "owner's.",
    ]


def matrix_rows(result: BodyAccount) -> list[dict[str, Any]]:
    """The evidence contribution matrix: each observation's log10 factor against barren ground
    under each model, grouped by family with each family's sum, then the sum over every
    observation and the run's recorded log10 Bayes factor, which it must equal."""

    keys = [key for key in result.ranked if key != result.barren]
    rows = []
    table = {str(row["evidence"]): row for row in result.evidence.to_dict("records")}
    for family in [
        *contract.FAMILIES,
        *sorted({contract.family_of(n) for n in result.observations} - set(contract.FAMILIES)),
    ]:
        names = [name for name in result.observations if contract.family_of(name) == family]
        if not names:
            continue
        for name in names:
            item = result.observations[name]
            contribution = result.scored["contributions"].get(name)
            record = table.get(name, {})
            rows.append(
                {
                    "family": family,
                    "evidence": name,
                    "status": item.status,
                    "levels": " or ".join(item.levels)
                    if item.observed and item.levels
                    else map_sheets.MISSING,
                    "group": record.get("group")
                    if isinstance(record.get("group"), str)
                    else map_sheets.MISSING,
                    "support": _number(item.support.weight, 3)
                    if item.support
                    else map_sheets.MISSING,
                    "weight": _number(contribution["weight"], 3)
                    if contribution
                    else map_sheets.MISSING,
                    **{
                        key: _log(result.factors[name][key])
                        if name in result.factors
                        else "not scored"
                        for key in keys
                    },
                }
            )
        if family in result.families:
            rows.append(
                {
                    "family": family,
                    "evidence": f"{family}: sum",
                    "status": "",
                    "levels": "",
                    "group": "",
                    "support": "",
                    "weight": "",
                    **{key: _log(result.families[family].get(key)) for key in keys},
                }
            )
    totals = {key: sum(row.get(key, 0.0) for row in result.factors.values()) for key in keys}
    rows.append(
        {"family": "all", "evidence": "sum over the observations", "status": "", "levels": "",
         "group": "", "support": "", "weight": "", **{key: _log(totals[key]) for key in keys}}
    )  # fmt: skip
    rows.append(
        {"family": "run", "evidence": "recorded log10 Bayes factor", "status": "", "levels": "",
         "group": "", "support": "", "weight": "",
         **{key: _log(math.log10(result.recorded[key]) if result.recorded[key] > 0 else -math.inf)
            for key in keys}}
    )  # fmt: skip
    return rows


def stance_rows(result: BodyAccount) -> list[dict[str, Any]]:
    """Each observation, what it showed and why, and what it says of the leading model against
    barren ground and against the second model (:data:`STANCES`)."""

    leading, second, barren = result.leading, result.second, result.barren
    table = {str(row["evidence"]): row for row in result.evidence.to_dict("records")}
    rows = []
    for name, item in result.observations.items():
        contribution = result.scored["contributions"].get(name)
        likelihood = contribution["likelihood"] if contribution else None
        record = table.get(name, {})
        against_barren, against_second = (
            None
            if likelihood is None or leading is None or other is None
            else account_of.ratio(likelihood[leading], likelihood[other])
            for other in (barren, second)
        )
        rows.append(
            {
                "family": contract.family_of(name),
                "evidence": name,
                "shows": " or ".join(item.levels)
                if item.observed and item.levels
                else map_sheets.MISSING,
                "reason": _readable(str(record.get("reason") or item.reason or "")),
                "vs_barren": stance(item, against_barren),
                "factor_vs_barren": against_barren,
                "vs_second": stance(item, against_second),
                "factor_vs_second": against_second,
            }
        )
    return rows


def family_rows(result: BodyAccount, populations: Sequence[Mapping[str, Any]]) -> list[dict]:
    """Every family of evidence (:data:`FAMILY_TITLES`) with what the body showed of it: its
    observations' statuses, its log10 factor for the leading model against barren ground and
    against the second, or why it has none (trench channels pooled with rock chips; drilling
    not read by the deposit hypotheses)."""

    leading, second = result.leading, result.second
    channels = [
        str(item["population"])
        for item in populations
        if "channel" in str(item.get("population", "")).lower()
    ]
    found = []
    for family, title in FAMILY_TITLES.items():
        names = [name for name in result.observations if contract.family_of(name) == family]
        if family == "trench channels":
            found.append(
                {"family": title, "status": "read with the rock chips",
                 "detail": (
                     "channel samples are read as rock-chip populations ("
                     + (", ".join(channels) if channels else "none in this run")
                     + "), so their contribution is the rock chips'; left out alone: "
                     + NOT_TESTED
                 ), "vs_barren": map_sheets.MISSING, "vs_second": map_sheets.MISSING}
            )  # fmt: skip
            continue
        if family == "drilling":
            found.append(
                {"family": title, "status": "not read by this scoring",
                 "detail": "holes are read against the same priors and rows by "
                           "drilling.deposit-check, not by the deposit hypotheses",
                 "vs_barren": map_sheets.MISSING, "vs_second": map_sheets.MISSING}
            )  # fmt: skip
            continue
        statuses = sorted({result.observations[name].status for name in names})
        sums = result.families.get(family, {})
        found.append(
            {
                "family": title,
                "status": ", ".join(statuses) if statuses else "no record",
                "detail": f"{len(names)} observation{'s' if len(names) != 1 else ''}",
                "vs_barren": _log(sums.get(leading)) if sums and leading else map_sheets.MISSING,
                "vs_second": _log(sums[leading] - sums[second])
                if sums and leading and second
                else map_sheets.MISSING,
            }
        )
    return found


def sensitivity_rows(result: BodyAccount, compiled) -> list[dict[str, Any]]:
    """The scoring again without each family of evidence and under equal priors, each with the
    model ranked first, the leading deposit model, its factor and its separation from the next,
    and where barren ground ranks; the run's own scoring first."""

    def row(case: str, scored: Mapping[str, Any]) -> dict[str, Any]:
        first, second = _leading_two(compiled, scored)
        factors = scored["bayes_factors"]
        ratio = (
            factors[first] / factors[second] if first and second and factors[second] > 0 else None
        )
        return {
            "case": case,
            "first": _name(result, scored["ranked"][0]),
            "leading": _name(result, first),
            "factor": factors[first] if first else None,
            "second": _name(result, second),
            "ratio": ratio,
            "barren_rank": list(scored["ranked"]).index(result.barren) + 1,
            "leading_changes": first != result.leading,
        }

    rows = [row("as the run scored it", result.scored)]
    for item in result.leave_out:
        rows.append(row(f"without {item['family']}", item["scored"]))
    rows.append(row("equal priors", result.equal))
    return rows


def variant_rows(result: BodyAccount) -> list[dict[str, Any]]:
    """The body's threshold and depth-of-investigation variants: how much of it each keeps, its
    overlap with the body, its depths and volume, and its ranking, which no run scored."""

    geometry = result.geometry or {}
    rows = [
        {
            "variant": f"{item['family']}: {item['name']}",
            "level": item["level"],
            "drawn": "yes" if item["present"] else "no",
            "kept": _share(item.get("kept_share")),
            "jaccard": _number(item.get("jaccard"), 3),
            "top": _number(item.get("depth_to_top_m"), 1, "m"),
            "base": _number(item.get("depth_to_base_m"), 1, "m"),
            "volume": _number(item.get("volume_m3"), 0, "m3"),
            "ranking": NOT_TESTED,
        }
        for item in geometry.get("variants") or ()
    ]
    rows += [
        {"variant": item["name"], "level": item["level"], "drawn": "the body again",
         "kept": "", "jaccard": "", "top": "", "base": "", "volume": "",
         "ranking": f"coincides with the body's level ({item['with']}): tests nothing"}
        for item in result.coinciding
    ]  # fmt: skip
    return rows


# ---- the pages --------------------------------------------------------------------------------
def _text_figure(title: str, lines: list[str]):
    from mining_pipeline.products.package_pages import text_pages

    return text_pages(title, lines, per_page=60, size=6.8)


def _table(title: str, columns, rows, subtitle: str = ""):
    from mining_pipeline.products.package_pages import table_pages

    return table_pages(title, columns, rows, size=5.6, subtitle=subtitle)


def _geometry_page(result: BodyAccount, project: str):
    from mining_pipeline.products import body_figures
    from mining_pipeline.products.inversion_figures import body_method

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, project, "Anomaly body geometry", place=result.body)
    method = body_method(result.body) or ""
    dimension = result.dimension
    if result.cells is not None and method in body_figures.BODY_COLOURS:
        image = body_figures.body_figure(
            {
                "depth_to_top_m": dimension.get("depth_to_top_m"),
                "vertical_extent_m": dimension.get("vertical_extent_m"),
            },
            result.cells,
            method=method,
        )
        pixels = np.frombuffer(image.rgb, np.uint8).reshape(image.height, image.width, 3)
        axes = figure.add_axes((0.03, 0.47, 0.94, 0.38))
        axes.imshow(pixels)
        axes.set_axis_off()
    left, right = _geometry_lines(result)
    for x, lines in ((0.04, left), (0.52, right)):
        figure.text(x, 0.45, "\n".join(lines), fontsize=6.3, va="top", family="DejaVu Sans Mono")
    return figure


def _geometry_lines(result: BodyAccount) -> tuple[list[str], list[str]]:
    dimension, geometry, source = result.dimension, result.geometry or {}, result.source
    unit = str(dimension.get("unit") or "")
    size = result.observations.get("size")
    scored_length = None
    if size is not None:
        record = result.evidence[result.evidence["evidence"] == "size"]
        if len(record):
            measure = json.loads(str(record["measure"].iloc[0]) or "{}")
            scored_length = measure.get("length_m")
    axes = geometry.get("axes_m") or [None, None, None]
    percentiles = geometry.get("population_percentiles") or {}

    def cut(text: str, width: int = 70) -> list[str]:
        return textwrap.wrap(text, width, subsequent_indent="  ") or [""]

    left = [
        "Measured on the body's own cells (the run's records)",
        f"  Survey and inversion  {source.get('run', map_sheets.MISSING)}",
        f"                        {source.get('model', map_sheets.MISSING)}",
        f"  Level (threshold)     {_number(dimension.get('level'), 3, unit)}",
        f"  Peak                  {_number(dimension.get('peak'), 3, unit)}",
        f"  Cells                 {int(dimension.get('cells') or 0):,} of "
        f"{_number(dimension.get('cell_m'), 0, 'm')}",
        f"  Volume                {_number(dimension.get('volume_m3'), 0, 'm3')}",
        f"  Depth to top / base   {_number(dimension.get('depth_to_top_m'), 1)} / "
        f"{_number(dimension.get('depth_to_base_m'), 1, 'm below ground')}",
        f"  Vertical extent       {_number(dimension.get('vertical_extent_m'), 1, 'm')}; "
        f"mean thickness {_number(dimension.get('mean_vertical_thickness_m'), 1, 'm')}",
        f"  Plan length x width   {_number(dimension.get('plan_length_m'), 1)} x "
        f"{_number(dimension.get('plan_width_m'), 1, 'm')} (its footprint), long axis "
        f"bearing {_number(dimension.get('long_axis_bearing_deg'), 1, 'deg')}",
        f"  3-D principal spans   {', '.join(_number(value, 1) for value in axes)} m "
        "(its cells' principal axes)",
        f"  Size evidence read    {_number(scored_length, 1, 'm')}"
        + (_length_note(scored_length, dimension.get("plan_length_m"), axes[0])),
    ]
    if percentiles:
        shown = ", ".join(
            f"P{key.removeprefix('p')} {float(value):.3g}"
            for key, value in percentiles.items()
            if value is not None
        )
        left += cut(f"  Model's interpretable cells: {shown} {unit}")
    if result.level_basis:
        left += cut(f"  Level basis: {result.level_basis}")
    right = [
        "Attitude, depth of investigation and variants",
        f"  Shape                 {geometry.get('shape') or map_sheets.MISSING}; plane "
        f"{geometry.get('plane') or map_sheets.MISSING}",
        f"  Strike / dip          {_number(geometry.get('strike_deg'), 0)} / "
        f"{_number(geometry.get('dip_deg'), 0, 'deg')}",
        f"  Plunge / trend        {_number(geometry.get('plunge_deg'), 1)} / "
        f"{_number(geometry.get('trend_deg'), 1, 'deg')}",
        f"  Open at its base      {_share(geometry.get('open_base_share'))} of its columns",
        f"  Inside DOI            {_share(geometry.get('inside_doi_share'))} "
        f"({geometry.get('doi_basis') or map_sheets.MISSING})",
        "  Other DOI measures    "
        + (
            ", ".join(
                f"{key} {_share(value)}" for key, value in geometry["other_doi_shares"].items()
            )
            if geometry.get("other_doi_shares")
            else map_sheets.MISSING
        ),
        f"  Separable at level    "
        f"{str(geometry.get('threshold_extent_status') or NOT_TESTED).replace('_', ' ')}",
        f"  Fit                   {source.get('fit_status') or map_sheets.MISSING}",
        f"  DOI / decision use    {source.get('doi_state') or map_sheets.MISSING} / "
        f"{source.get('decision_use') or map_sheets.MISSING}",
    ]
    if result.geometry_note:
        right += cut("  " + result.geometry_note)
    return left, right


def _length_note(scored, plan, principal) -> str:
    if scored is None:
        return ""
    if principal is not None and abs(float(scored) - float(principal)) <= 0.5:
        return ": the 3-D principal span, not the footprint's plan length"
    if plan is not None and abs(float(scored) - float(plan)) <= 0.5:
        return ": the footprint's plan length"
    return ""


def _context_page(result: BodyAccount, project: str, *, epsg: int, boundary, shade):
    import geopandas as gpd
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    from mining_pipeline.products import color_ramps, sheet_package

    context = result.context
    footprint = context["footprint"]
    reach = footprint.buffer(context["reach_m"])
    area = context.get("area") or {}
    shown = [reach]
    if area.get("geometry") is not None:
        shown.append(area["geometry"])
    west, south, east, north = gpd.GeoSeries(shown).total_bounds
    frame = sheet_package.padded((west, east, south, north), 0.08)
    areas = [(result.area, area["geometry"])] if area.get("geometry") is not None else []
    page = sheet_package.map_page(
        project, "Around the anomaly body", frame, epsg=epsg, place=result.body,
        relief=shade(frame) if shade else None, boundary=boundary, areas=areas,
    )  # fmt: skip
    axes = page.axes
    drawn: dict[str, str] = {}
    for item in context["bodies_in_frame"]:
        colour = color_ramps.deposit_colour(item["leading"], barren=item["barren_first"])
        label = (
            "Body whose run ranks barren ground first"
            if item["barren_first"]
            else f"Body led by {_name(result, item['leading'])}"
        )
        drawn[label] = colour
        gpd.GeoSeries([item["geometry"]]).plot(
            ax=axes, facecolor=colour, edgecolor=colour, alpha=0.45, lw=0.6, zorder=4
        )
    gpd.GeoSeries([footprint]).plot(
        ax=axes, facecolor="none", edgecolor="#111111", lw=1.8, zorder=6
    )
    gpd.GeoSeries([reach.boundary]).plot(ax=axes, color="#111111", lw=0.8, ls=":", zorder=6)
    key = [
        Line2D([], [], color="#111111", lw=1.8, label="This anomaly body (its footprint)"),
        Line2D([], [], color="#111111", lw=0.8, ls=":",
               label=f"Within {context['reach_m']:.0f} m of it (the geochemistry's reach)"),
        *[Patch(facecolor=colour, alpha=0.45, label=textwrap.fill(label, 44))
          for label, colour in drawn.items()],
    ]  # fmt: skip
    sheet_package.side_column(page, key=key, notes=_context_notes(result))
    return page.figure


def _context_notes(result: BodyAccount) -> list[str]:
    context = result.context
    notes = []
    area = context.get("area")
    if area and area.get("leading"):
        leading = area["leading"]
        top = area["top"]
        notes.append(
            f"The detail area {result.area}, scored as a target of its own from all its ground "
            f"(kept apart from this body): {top['label']} ranked first; leading deposit model "
            f"{leading['label']}, Bayes factor {_bf(leading['bayes_factor_vs_barren'])}."
        )
    near = context["near"]
    if near:
        named = "; ".join(
            f"{item['target'].split(' ', 1)[-1]} ({item['distance_m']:.0f} m, "
            f"{'barren ground first' if item['barren_first'] else _name(result, item['leading'])})"
            for item in near[:8]
        )
        more = f" and {len(near) - 8} more" if len(near) > 8 else ""
        notes.append(
            f"Other anomaly bodies of the run within {context['reach_m']:.0f} m: {named}{more}."
        )
    else:
        notes.append(f"No other anomaly body of the run lies within {context['reach_m']:.0f} m.")
    for name, item in result.observations.items():
        if (
            item.support is not None
            and item.observed
            and contract.family_of(name)
            in (
                "soils",
                "magnetics",
                "ip",
                "resistivity",
            )
        ):
            notes.append(
                f"{name}: read from {_number(item.support.count, 0)} {item.support.unit}"
                f" (support weight {item.support.weight:.2f})."
            )
    return notes


def _provenance_lines(
    result: BodyAccount, record: Mapping[str, Any], notes: Sequence[str] = ()
) -> list[str]:
    lines = [
        f"Deposit-hypotheses run {record['run_id']}, finished {record.get('finished_at', '')[:19]}",
        f"  code version          {record.get('code_version', map_sheets.MISSING)}",
        f"  workflow code sha256  {record.get('workflow_code_sha256', map_sheets.MISSING)}",
        f"  methodology sha256    {record.get('methodology_contract_sha256', map_sheets.MISSING)}",
        f"  catalogue             version {record.get('catalogue_version')}, sha256 "
        f"{record.get('catalogue_sha256', map_sheets.MISSING)}",
        f"  licence priors        sha256 {record.get('priors_sha256', map_sheets.MISSING)}",
        f"  evidence settings     {record.get('evidence_settings')}",
    ]
    source = record.get("sources", {}).get(result.source.get("run"))
    if source:
        lines += [
            f"Inversion run {source['run_id']}, finished {source.get('finished_at', '')[:19]}",
            f"  code version          {source.get('code_version', map_sheets.MISSING)}",
            f"  workflow code sha256  {source.get('workflow_code_sha256', map_sheets.MISSING)}",
        ]
    lines += [
        "",
        "Every factor, weight and contribution is the run's own, read back from its tables and "
        f"scored again by evidence_contract.score; the largest difference between the summed "
        f"contributions and the recorded log10 Bayes factors is {result.reconciled:.1e}.",
        "",
        "Limitations:",
        "  Every likelihood is a drafted judgement of the catalogue for the owner's review, and "
        "the kinds of evidence are scored as independent given the model, which they are not "
        "quite.",
        "  A relative weight ranks explanations under those likelihoods and the licence's "
        "priors; it is not a chance of discovery.",
        "  The variants' rankings are not tested: the run scored each body at its own level only.",
        "  Trench channels are read with the rock chips and cannot be left out alone.",
        "  A family left out is scored again as if never observed, its dependency group's "
        "shares taken again over what is left; it is not the full score less its "
        "contribution.",
        *(f"  {note}" for note in notes),
    ]
    return [part for line in lines for part in (_wrap(line) if len(line) > LINE else [line])]


def _appendix_lines(result: BodyAccount) -> list[str]:
    lines = []
    for row in result.evidence.to_dict("records"):
        lines.append(f"{row['evidence']}  [{row['status']}]")
        for name in (
            "levels",
            "drawn_as",
            "reason",
            "group",
            "group_share",
            "support_count",
            "support_unit",
            "covered_share",
            "support_weight",
            "support_basis",
            "reliability",
            "reliability_basis",
            "source",
            "weight",
            "measure",
        ):
            value = row.get(name)
            if value is None or (isinstance(value, float) and math.isnan(value)) or value == "":
                continue
            if name == "measure":
                value = "; ".join(_flat(json.loads(str(value))))
            if name == "source":
                value = "; ".join(_run_named(part) for part in str(value).split("; "))
            lines += _wrap(_readable(f"{name}: {value}"), "    ")
        lines.append("")
    return lines


def _readable(text: str) -> str:
    """Text the run recorded, its unbounded ratios and missing numbers in words, as every
    sheet prints them (``sheet_package.check_readable``)."""

    text = re.sub(r"(?<![\w.-])inf(?!\w)", "unbounded", text)
    return re.sub(r"(?<![\w.-])(?:nan|NaN)(?!\w)", map_sheets.MISSING, text)


def _run_named(source: str) -> str:
    """A source the run recorded as a folder, named by the run that holds it (its file name
    where it is in no run), so no page prints a folder of the machine that drew it."""

    from mining_pipeline.core.datasets.package_lineage import run_root

    if "\\" not in source and "/" not in source:
        return source
    root = run_root(Path(source))
    return root.name if root is not None else Path(source).name


def _flat(value, prefix: str = "") -> list[str]:
    """A measure the run recorded as JSON, as ``name value`` parts for reading: nested records
    by their dotted names, numbers to four significant figures, empty and missing parts left
    out."""

    if isinstance(value, dict):
        return [part for key, item in value.items() for part in _flat(item, f"{prefix}{key}.")]
    if isinstance(value, list):
        if all(not isinstance(item, dict | list) for item in value):
            shown = [str(item) for item in value if item is not None]
            return [f"{prefix.rstrip('.')} {', '.join(shown)}"] if shown else []
        return [
            part for index, item in enumerate(value, 1) for part in _flat(item, f"{prefix}{index}.")
        ]
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return []
    if isinstance(value, float):
        value = f"{value:.4g}"
    return [f"{prefix.rstrip('.')} {value}"]


def sheets(
    result: BodyAccount, project: str, *, record, epsg, boundary, shade, populations, notes=()
):
    """The pages of one body's PDF, as ``sheet_package.Sheet``s, in order."""

    from mining_pipeline.products.sheet_package import Sheet

    keys = [key for key in result.ranked if key != result.barren]
    model_columns = [(_name(result, key)[:28], 1.0, key) for key in keys]
    found: list[Sheet] = []

    def add(name: str, figures) -> None:
        for index, figure in enumerate(figures):
            found.append(Sheet(f"{name}_{index + 1}", lambda figure=figure: figure))

    add("summary", _text_figure(f"Evidence for anomaly body {result.body}",
                                summary_lines(result, project, record["run_id"])))  # fmt: skip
    found.append(Sheet("geometry", lambda: _geometry_page(result, project)))
    add(
        "families",
        _table(
            "Evidence by family",
            [("Family", 2.2, "family"), ("At this body", 1.6, "status"), ("Detail", 4.0, "detail"),
             (f"log10 {_name(result, result.leading)[:24]} vs barren", 1.4, "vs_barren"),
             (f"log10 vs {_name(result, result.second)[:24]}", 1.4, "vs_second")],
            family_rows(result, populations),
            subtitle="Each family's summed log10 factor for the leading model, against barren "
            "ground and against the second model; positive favours the leading model.",
        ),
    )  # fmt: skip
    add(
        "matrix",
        _table(
            "Evidence contribution matrix (log10 factor against barren ground)",
            [("Family", 0.9, "family"), ("Evidence", 2.1, "evidence"), ("Status", 0.8, "status"),
             ("Level", 1.1, "levels"), ("Group", 0.8, "group"), ("Support", 0.6, "support"),
             ("Weight", 0.6, "weight"), *model_columns],
            matrix_rows(result),
            subtitle="Each observation's likelihood under each model, raised to its weight (its "
            "support weight times its dependency group's share), over barren ground's; the sums "
            "equal the run's recorded log10 Bayes factors.",
        ),
    )  # fmt: skip
    leading, second = _name(result, result.leading), _name(result, result.second)
    add(
        "stances",
        _table(
            "What each observation says",
            [("Evidence", 2.0, "evidence"), ("Shows", 1.2, "shows"), ("Why", 4.2, "reason"),
             (f"{leading[:22]} vs barren", 1.1, "vs_barren"),
             (f"{leading[:22]} vs {second[:22]}", 1.1, "vs_second")],
            [{**row, "vs_barren": f"{row['vs_barren']} ({_bf(row['factor_vs_barren'])})"
              if row["factor_vs_barren"] is not None else row["vs_barren"],
              "vs_second": f"{row['vs_second']} ({_bf(row['factor_vs_second'])})"
              if row["factor_vs_second"] is not None else row["vs_second"]}
             for row in stance_rows(result)],
        ),
    )  # fmt: skip
    add(
        "sensitivity",
        _table(
            "Sensitivity: each family left out, and equal priors",
            [("Case", 1.6, "case"), ("Ranked first", 2.0, "first"), ("Leading model", 2.0, "leading"),
             ("Its factor", 0.8, "factor"), ("Second", 2.0, "second"),
             ("Between them", 0.8, "ratio"), ("Barren rank", 0.7, "barren_rank"),
             ("Leading changes", 0.8, "leading_changes")],
            [{**row, "factor": _bf(row["factor"]), "ratio": _bf(row["ratio"]),
              "leading_changes": "yes" if row["leading_changes"] else "no"}
             for row in result.sensitivity],
            subtitle="Scored again by the run's scorer with each family's observations left "
            "out (dependency groups taken again over what is left) and with every model given "
            "the same prior. Trench channels, read with the rock chips: not tested alone.",
        )
        + _table(
            "Threshold and depth-of-investigation variants",
            [("Variant", 1.8, "variant"), ("Level", 0.8, "level"), ("Drawn", 0.8, "drawn"),
             ("Keeps", 0.7, "kept"), ("Jaccard", 0.7, "jaccard"), ("Top", 0.8, "top"),
             ("Base", 0.8, "base"), ("Volume", 1.1, "volume"), ("Ranking", 2.4, "ranking")],
            variant_rows(result) or [{"variant": "none drawn", "ranking": NOT_TESTED}],
            subtitle="A variant's ranking is tested only where its evidence was evaluated; the "
            "run scored the body at its own level only.",
        ),
    )  # fmt: skip
    found.append(
        Sheet(
            "context",
            lambda: _context_page(result, project, epsg=epsg, boundary=boundary, shade=shade),
        )
    )
    add(
        "discrimination",
        _table(
            f"What would separate {leading} from {second}",
            [("Evidence", 2.0, "evidence"), ("Now", 0.9, "status"), ("Shows", 1.0, "levels"),
             ("Divergence", 0.8, "divergence"), (f"Favours {leading[:20]}", 1.5, "for_first"),
             (f"Favours {second[:20]}", 1.5, "for_second"), ("A hole shows it", 1.6, "hole")],
            _discrimination_rows(result),
            subtitle="By the catalogue's rows (their marginal rows, before any other kind is "
            "given): the Jeffreys divergence between the two models' rows over the levels open "
            "to the body, the weight of evidence one whole observation is expected to give "
            "between them. A judgement of what to read next, not a decision rule.",
        ),
    )  # fmt: skip
    add(
        "provenance",
        _text_figure("Provenance and limitations", _provenance_lines(result, record, notes)),
    )
    add(
        "appendix",
        _text_figure("Appendix: every observation as the run recorded it", _appendix_lines(result)),
    )
    return found


def _discrimination_rows(result: BodyAccount) -> list[dict[str, Any]]:
    from mining_pipeline.core.drilling.deposit_check import UNSEEN

    rows = []
    for row in result.discriminating:
        kind = row["evidence"].split(":", 1)[0]
        hole = UNSEEN.get(kind)
        if hole is None:
            hole = "rock chips are not core" if kind == "rock_geochemistry" else "yes"
        rows.append(
            {
                "evidence": row["evidence"],
                "status": row["status"],
                "levels": " or ".join(row["levels"]) if row["levels"] else map_sheets.MISSING,
                "divergence": "unbounded"
                if math.isinf(row["divergence"])
                else f"{row['divergence']:.3f}",
                "for_first": f"{row['for_first']} (x{_bf(row['for_first_ratio'])})",
                "for_second": f"{row['for_second']} (x{_bf(1 / row['for_second_ratio']) if row['for_second_ratio'] else 'unbounded'})",
                "hole": hole,
            }
        )
    return rows


# ---- the package ------------------------------------------------------------------------------
def run_record(run, sources: Sequence[Path]) -> dict[str, Any]:
    """The code and inputs behind the run and the inversions it read: each run's code version,
    workflow code digest and methodology digest from its manifest, the catalogue's and priors'
    digests as the run bound them, and the evidence settings it scored under."""

    from mining_pipeline.core.datasets.package_lineage import run_root

    def manifest(folder: Path) -> dict[str, Any]:
        root = run_root(folder)
        if root is None:
            return {}
        path = root / "run_manifest.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def identity(folder: Path) -> dict[str, Any]:
        found = manifest(folder)
        execution = found.get("execution_identity") or {}
        return {
            "run_id": found.get("run_id") or Path(folder).name,
            "finished_at": str(found.get("finished_at") or ""),
            "code_version": execution.get("code_version"),
            "workflow_code_sha256": execution.get("workflow_code_sha256"),
            "methodology_contract_sha256": execution.get("methodology_contract_sha256"),
        }

    own = manifest(run.folder)
    digests = {}
    for snapshot in own.get("input_snapshots") or []:
        for entry in snapshot.get("entries") or []:
            digests[Path(str(entry.get("configured_path") or "")).name.casefold()] = entry.get(
                "sha256"
            )
    catalogue = run.facts.get("catalogue") or {}
    licence = run.facts.get("licence") or {}
    record = identity(run.folder)
    record.update(
        catalogue_version=catalogue.get("version"),
        catalogue_sha256=digests.get(Path(str(catalogue.get("path") or "")).name.casefold()),
        priors_sha256=digests.get(Path(str(licence.get("path") or "")).name.casefold()),
        evidence_settings=json.dumps(
            (run.facts.get("inputs") or {}).get("evidence_settings") or {}, sort_keys=True
        ),
        sources={identity(folder)["run_id"]: identity(folder) for folder in sources},
    )
    return record


def chosen(run, spec: EvidenceSpec) -> list[str]:
    """The targets packaged: the run's bodies of ``packaged_areas`` and ``packaged_bodies``, or
    every body where both are empty. A name the run does not hold is refused."""

    bodies = run.bodies
    targets = [str(target) for target in bodies["target"]]
    unknown = set(spec.packaged_bodies) - set(targets)
    areas = {str(area) for area in bodies["area"] if isinstance(area, str)}
    unknown |= set(spec.packaged_areas) - areas
    if unknown:
        raise ValueError(f"{run.run_id} scored no body or area called {sorted(unknown)}")
    if not spec.packaged_areas and not spec.packaged_bodies:
        return targets
    return [
        target
        for target, area in zip(targets, bodies["area"], strict=True)
        if target in spec.packaged_bodies or area in spec.packaged_areas
    ]


def write_package(
    run,
    output: Path,
    spec: EvidenceSpec,
    *,
    compiled,
    boundary=(),
    shade=None,
    inventory=None,
    sources: Sequence[Path] = (),
    provenance=((), ()),
) -> dict[str, Any]:
    """Write every chosen body's package (:func:`chosen`) of the deposit-hypotheses run ``run``
    into ``output/package``: a PDF per body, a workbook whose first sheet indexes them, a
    GeoPackage and QGIS project of the bodies and outlines, the Sources, the facts and the
    index. ``compiled`` is the licence file as the run scored it (``HypothesesRun.scored_as``);
    ``inventory`` the painted models (``scene_deposits.scored_bodies``) or ``None``;
    ``sources`` the inversion runs' scientific folders, for their code identity."""

    import geopandas as gpd
    import matplotlib

    from mining_pipeline.core.datasets.atomic import atomic_bytes
    from mining_pipeline.products import package_outputs
    from mining_pipeline.products.deposit_hypotheses import FOLDER, model_style
    from mining_pipeline.products.sheet_package import write_document

    # The text and table pages are drawn through pyplot (``package_pages``) and only saved,
    # never shown; an interactive backend would fail in a worker or a process without a display.
    matplotlib.use("Agg")
    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{spec.project.replace(' ', '_')}_{STEM}"
    record = run_record(run, sources)
    populations = (run.facts.get("inputs") or {}).get("populations") or []
    targets = chosen(run, spec)
    found, missing, painted = ({}, {}, {}) if inventory is None else inventory[:3]
    accounts = []
    for target in targets:
        entry = None
        if target in found:
            key, body = found[target]
            entry = (painted[key], body)
        result = account(run, compiled, target, inventory=entry)
        if target in missing:
            result.geometry_note = (
                f"The body's model was not painted again ({missing[target]}); its variants and "
                "3-D attitude are not shown."
            )
        frame = run.bodies
        reach = result.context["footprint"].buffer(4 * result.context["reach_m"])
        if result.context.get("area") and result.context["area"].get("geometry") is not None:
            reach = reach.union(result.context["area"]["geometry"])
        result.context["bodies_in_frame"] = [
            {
                "geometry": row.geometry,
                "leading": str(row.leading_deposit_model),
                "barren_first": str(row.top_model) == compiled.barren,
            }
            for row in frame.itertuples()
            if row.geometry is not None and row.geometry.intersects(reach)
        ]
        accounts.append(result)
    pdfs = {}
    for result in accounts:
        pages = sheets(
            result, spec.project, record=record, epsg=spec.epsg, boundary=list(boundary),
            shade=shade, populations=populations, notes=spec.notes,
        )  # fmt: skip
        path = folder / f"{stem}_{result.stem}.pdf"
        write_document(
            [_checked(sheet) for sheet in pages],
            path,
            title=f"{spec.project}: evidence for anomaly body {result.body}",
            footer=lambda sheet: FOOTER,
        )
        pdfs[result.target] = path.name
    tables = _tables(accounts, pdfs, record)
    labels = {key: str(compiled.model.hypotheses[key]["label"]) for key in compiled.model.keys}
    bodies = run.bodies[run.bodies["target"].isin(targets)].copy()
    bodies["reference"] = [accounts[targets.index(t)].reference for t in bodies["target"]]
    bodies["package"] = [pdfs[t] for t in bodies["target"]]
    layers = [
        package_outputs.Layer(
            name="bodies",
            frame=gpd.GeoDataFrame(bodies, geometry="geometry", crs=run.bodies.crs),  # ty: ignore[no-matching-overload]
            title="Anomaly bodies packaged, by the model ranked first", group="Evidence packages",
            style=model_style(list(compiled.model.keys), labels, compiled.barren), label="target",
            label_scale=package_outputs.AREA_LABEL_SCALE,
        ),
        *package_outputs.outline_layers(
            list(boundary), [(str(row.area), row.geometry) for row in run.areas.itertuples()],
            epsg=spec.epsg,
        ),
    ]  # fmt: skip
    runs, files = provenance
    package_outputs.write_outputs(
        folder, stem, title=f"{spec.project}: deposit-hypothesis evidence packages",
        epsg=spec.epsg, layers=layers,
        tables=[package_outputs.Table(name, frame) for name, frame in tables.items()],
        files=files,
    )  # fmt: skip
    package_outputs.write_workbook(
        folder, stem, [package_outputs.Table(name, frame) for name, frame in
                       {**tables, **_run_sheets(run)}.items()],
        statements=STATEMENTS, runs=runs, files=files,
    )  # fmt: skip
    facts = {
        "project": spec.project,
        "package": PACKAGE,
        "run": record,
        "bodies": [
            {
                "reference": result.reference,
                "target": result.target,
                "area": result.area,
                "pdf": pdfs[result.target],
                "ranked_first": result.ranked[0],
                "leading": result.leading,
                "second": result.second,
                "separation": result.separation,
                "reconciled_within": result.reconciled,
                "variants": "painted" if result.geometry is not None else "not painted",
            }
            for result in accounts
        ],
        "not_painted": missing,
        "unread": inventory[3] if inventory is not None else {},
        "statements": list(STATEMENTS),
    }
    atomic_bytes(
        folder / f"{stem}_Facts.json",
        (json.dumps(facts, indent=2, ensure_ascii=False, default=_plain) + "\n").encode("utf-8"),
    )
    package_outputs.write_index(folder, stem, project=spec.project, package=PACKAGE)
    return facts


def _plain(value):
    if isinstance(value, float | np.floating):
        return float(value)
    if isinstance(value, np.integer):
        return int(value)
    return str(value)


def _checked(sheet):
    """``sheet`` drawn, its text refused where it uses the words :data:`FORBIDDEN` holds."""

    from matplotlib.text import Text

    from mining_pipeline.products.sheet_package import Sheet

    def draw():
        figure = sheet.draw()
        text = "\n".join(
            artist.get_text() for artist in figure.findobj(Text) if artist.get_visible()
        )
        check_wording(text, sheet.name)
        return figure

    return Sheet(sheet.name, draw)


STATEMENTS = (
    "One PDF per anomaly body a deposit-hypotheses run scored, barren-first bodies included, "
    "each setting its leading deposit model against every other explanation the catalogue "
    "ranks. Every factor, weight and contribution is the run's own, read back from its tables "
    "and scored again by its scorer only to check them and to score the sensitivities.",
    "A sensitivity leaves a family of evidence out as never observed and scores the rest "
    "again, so its dependency groups are taken again over what is left; equal priors give "
    "every model the same prior. A geometry variant's ranking is reported as not tested, since "
    "no run scored the variants.",
    "Bodies are anomaly bodies of inversion models and their rankings exploration results "
    "(JORC Code 2012); no tonnage or grade is estimated.",
)


def _tables(accounts: Sequence[BodyAccount], pdfs, record) -> dict[str, pd.DataFrame]:
    index, matrix, families, sensitivity, discrimination, variants = [], [], [], [], [], []
    for result in accounts:
        leading = result.leading
        index.append(
            {
                "reference": result.reference,
                "target": result.target,
                "area": result.area,
                "pdf": pdfs[result.target],
                "ranked_first": result.ranked[0],
                "barren_rank": result.barren_rank,
                "leading_model": leading,
                "leading_bayes_factor": result.recorded[leading] if leading else None,
                "second_model": result.second,
                "second_bayes_factor": result.recorded[result.second] if result.second else None,
                "between_leading_two": result.separation["ratio"] if result.separation else None,
                "separation_band": result.separation["band"] if result.separation else None,
                "evidence_band": evidence_band(
                    result.recorded[leading] if leading else None, result.barren_first
                ),
                "reconciled_within_log10": result.reconciled,
                "variants": "painted" if result.geometry is not None else "not painted",
            }
        )
        for name, row in result.factors.items():
            for key, value in row.items():
                matrix.append(
                    {"reference": result.reference, "evidence": name,
                     "family": contract.family_of(name), "model": key, "log10_vs_barren": value,
                     "weight": result.scored["contributions"][name]["weight"]}
                )  # fmt: skip
        for family, row in result.families.items():
            for key, value in row.items():
                families.append(
                    {"reference": result.reference, "family": family, "model": key,
                     "log10_vs_barren": value}
                )  # fmt: skip
        for row in result.sensitivity:
            sensitivity.append({"reference": result.reference, **row})
        for row in result.discriminating:
            discrimination.append(
                {"reference": result.reference, **{k: (" or ".join(v) if isinstance(v, list) else v)
                                                    for k, v in row.items()}}
            )  # fmt: skip
        for row in variant_rows(result):
            variants.append({"reference": result.reference, **row})
    return {
        "evidence_packages": pd.DataFrame(index),
        "evidence_matrix": pd.DataFrame(matrix),
        "evidence_families": pd.DataFrame(families),
        "sensitivity": pd.DataFrame(sensitivity),
        "discrimination": pd.DataFrame(discrimination),
        "geometry_variants": pd.DataFrame(variants),
    }


def _run_sheets(run) -> dict[str, pd.DataFrame]:
    """The run's own workbook, every sheet as it wrote it, which the packages' index extends."""

    from mining_pipeline.products.deposit_hypotheses import FOLDER

    found = sorted((run.folder / FOLDER).glob("*_Deposit_Hypotheses.xlsx"))
    if len(found) != 1:
        return {}
    workbook = pd.ExcelFile(found[0])
    return {
        str(name): pd.read_excel(workbook, name)
        for name in workbook.sheet_names
        if name not in ("Methods", "Sources")
    }
