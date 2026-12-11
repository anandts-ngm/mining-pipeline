"""The evidence package of every anomaly body a deposit-hypotheses run scored.

One short PDF per body sets its leading deposit model against the others: the full ranking and
how far apart the leading models are, the body's geometry measured on its own cells, every
observation's contribution to every model's Bayes factor against barren ground (summing to the
run's recorded factor), the scoring again with each family of evidence left out and under equal
priors, the area around it kept apart from it, what would separate the leading models, and the
runs and code behind it. A workbook gathers the run's own tables and the packages' tables, its
first sheet the index of the PDFs by each body's stable reference (``scene_deposits.node_id``,
the 3-D view's node of the body). The pages are drawn by ``products.hypothesis_evidence_pages``.

Nothing is scored here that the run did not score. Each body's observations are read back from
the run's records (``HypothesesRun.observations``) and scored again by the one scorer
(``evidence_contract.score``) only to check they give the run's numbers to within
``evidence_account.REPRODUCED_WITHIN`` (a body that does not is refused) and to score the
sensitivities, which change what is scored and never how. Bodies are anomaly bodies of
inversion models and their rankings exploration results under the JORC Code (2012): the text
names explanations a body's evidence favours, never what a body is
(``hypothesis_evidence_pages.check_wording``).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.interpretation import evidence_account as account_of
from mining_pipeline.core.interpretation import evidence_contract as contract
from mining_pipeline.core.interpretation.deposit_bands import evidence_band
from mining_pipeline.products import hypothesis_evidence_pages as pages
from mining_pipeline.products.hypothesis_evidence_pages import model_name
from mining_pipeline.products.sheet_package import ProvenanceRegister

__all__ = [
    "PACKAGE",
    "BodyAccount",
    "EvidenceSpec",
    "account",
    "sensitivity_rows",
    "write_package",
]

#: What the packages' index names their kind (``<stem>_Index.json``).
PACKAGE = "hypothesis evidence"
STEM = "Hypothesis_Evidence"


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
            "first": model_name(result, scored["ranked"][0]),
            "leading": model_name(result, first),
            "factor": factors[first] if first else None,
            "second": model_name(result, second),
            "ratio": ratio,
            "barren_rank": list(scored["ranked"]).index(result.barren) + 1,
            "leading_changes": first != result.leading,
        }

    rows = [row("as the run scored it", result.scored)]
    for item in result.leave_out:
        rows.append(row(f"without {item['family']}", item["scored"]))
    rows.append(row("equal priors", result.equal))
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
        drawn = pages.sheets(
            result, spec.project, record=record, epsg=spec.epsg, boundary=list(boundary),
            shade=shade, populations=populations, notes=spec.notes,
        )  # fmt: skip
        path = folder / f"{stem}_{result.stem}.pdf"
        write_document(
            [pages.checked(sheet) for sheet in drawn],
            path,
            title=f"{spec.project}: evidence for anomaly body {result.body}",
            footer=lambda sheet: pages.FOOTER,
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
        for row in pages.variant_rows(result):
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
