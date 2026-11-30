"""The outputs of ``interpretation.deposit-hypotheses``: the ranked deposit models of every area
and body, what each showed and what each model expected of it.

Written to ``package/`` beside the operation's records, the way every package writes
(``package_outputs``):

- ``<stem>.gpkg``: the areas and the bodies' plan footprints, each with its top two models, their
  Bayes factors against barren ground and their relative weights, and its leading deposit model,
  styled by the top model;
- ``tables/area_rankings.csv`` and ``tables/body_rankings.csv``: every model of every target with
  its rank, prior, Bayes factor against barren ground and relative weight;
  ``tables/evidence_observed.csv``: every kind of evidence of every target, the levels observed
  or why none was, the levels a body was drawn as, and the level each model expects;
  ``tables/contributions.csv``: each observation's likelihood under each model, raised to its
  weight (one over the observed members of its family, one elsewhere), its ratio to the mean
  over the models and to barren ground's, with the basis of the row it came from;
- ``<stem>.xlsx``: the same tables in one workbook;
- ``<stem>_Body_Cells.parquet``: each body's own cells (``target``, cell centre ``easting``,
  ``northing``, ``elevation_m`` and ``cell_m``), the body inventory's cells the run scored, which
  ``drilling.deposit-check`` reads a hole against;
- ``<stem>_Summary.md``: a short reading of each area;
- ``<stem>_Facts.json``, ``<stem>_Sources.csv``, ``<stem>.qgz`` and ``<stem>_Index.json``.

A model is presented by its Bayes factor against barren ground and its rank. The posterior is
shown only as a relative weight, because a line such as "barren rock unit 3 %" reads as a 97 %
chance of a deposit, when it is a weight under drafted likelihoods and priors. Nothing here
computes a scientific quantity: the levels, Bayes factors and weights are the workflow's.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.interpretation.deposit_bands import factor_text
from mining_pipeline.products import color_ramps, package_outputs, sheet_package

__all__ = [
    "FOLDER",
    "QUALIFICATION",
    "HypothesesRun",
    "factor_text",
    "read_results",
    "write_results",
]

FOLDER = package_outputs.FOLDER
QUALIFICATION = (
    "Each model is reported by its Bayes factor against barren ground (how many times likelier "
    "the target's evidence is under it than under a barren rock unit, by the catalogue's drafted "
    "likelihoods alone) and its rank. The rank orders the models by relative weight, the "
    "posterior under those drafted likelihoods and the licence's priors: it is conditional on "
    "both and ranks explanations; it is not the probability that a deposit exists, and one minus "
    "barren ground's weight is not the probability of one. The kinds of evidence are treated as "
    "independent given the model, which they are not quite, and every likelihood is a drafted "
    "judgement for the owner's review. No tonnage, grade or resource is derived."
)
#: How many of a model's strongest contributions against barren ground the summary names, for
#: and against.
SUMMARY_CONTRIBUTIONS = 3
#: The columns of the rankings tables holding each model's posterior, by what it is called, and
#: its Bayes factor against barren ground.
WEIGHT = "relative_weight"
BAYES_FACTOR = "bayes_factor_vs_barren"
#: The file beside the package's GeoPackage holding each body's own cells, after its stem.
BODY_CELLS = "_Body_Cells.parquet"
BODY_CELL_COLUMNS = ("target", "easting", "northing", "elevation_m", "cell_m")
#: The fields of the GeoPackage's ``areas`` and ``bodies`` layers, beside their geometry.
LAYER_FIELDS = {
    "area": (
        "target",
        "area",
        "top_model",
        "top_label",
        "top_bayes_factor",
        "top_weight",
        "second_model",
        "second_bayes_factor",
        "second_weight",
        "leading_deposit_model",
        "leading_bayes_factor",
        "summary",
        "observed",
        "not_observed",
    ),
}
LAYER_FIELDS["body"] = (
    *LAYER_FIELDS["area"],
    "method",
    "model",
    "depth_from_m",
    "depth_to_m",
    "shape",
)


def _levels(levels) -> str:
    return " or ".join(levels) if levels else ""


def _leading(compiled, scored) -> str | None:
    """The highest-ranked model other than barren ground."""

    return next((key for key in scored["ranked"] if key != compiled.barren), None)


def _rows(compiled, results) -> dict[str, list[dict[str, Any]]]:
    model = compiled.model
    tables: dict[str, list[dict[str, Any]]] = {
        "rankings": [],
        "evidence_observed": [],
        "contributions": [],
    }
    for target, observations, scored in results:
        for rank, key in enumerate(scored["ranked"], start=1):
            tables["rankings"].append(
                {
                    "target": target.name,
                    "kind": target.kind,
                    "area": target.area,
                    "rank": rank,
                    "model": key,
                    "label": model.hypotheses[key]["label"],
                    "prior": model.priors[key],
                    BAYES_FACTOR: scored["bayes_factors"][key],
                    WEIGHT: scored["probabilities"][key],
                }
            )
        for name, item in observations.items():
            expected = scored["expected_levels"].get(name, {})
            tables["evidence_observed"].append(
                {
                    "target": target.name,
                    "kind": target.kind,
                    "area": target.area,
                    "evidence": name,
                    "status": "observed" if item.observed else "not observed",
                    "levels": _levels(item.levels),
                    "drawn_as": _levels(item.given),
                    "reason": item.reason,
                    "measure": json.dumps(item.measure, default=_plain, ensure_ascii=False),
                    "expected_by_model": "; ".join(f"{k}: {v}" for k, v in expected.items()),
                }
            )
            contribution = scored["contributions"].get(name)
            if contribution is None:
                continue
            barren = contribution["likelihood"][compiled.barren]
            for key in model.keys:
                tables["contributions"].append(
                    {
                        "target": target.name,
                        "kind": target.kind,
                        "area": target.area,
                        "evidence": name,
                        "observed": _levels(item.levels),
                        "drawn_as": _levels(contribution.get("given")),
                        "model": key,
                        "weight": contribution.get("weight", 1.0),
                        "likelihood": contribution["likelihood"][key],
                        "relative": contribution["relative"][key],
                        "against_barren": contribution["likelihood"][key] / barren
                        if barren > 0
                        else math.nan,
                        "expected_level": expected.get(key),
                        "basis": compiled.bases.get(name, {}).get(key, ""),
                    }
                )
    return tables


def _plain(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if hasattr(value, "item"):
        return value.item()
    return str(value)


def _features(compiled, results, kind: str, epsg: int):
    import geopandas as gpd

    model = compiled.model
    rows, geometries = [], []
    for target, observations, scored in results:
        if target.kind != kind:
            continue
        ranked = scored["ranked"]
        weights, factors = scored["probabilities"], scored["bayes_factors"]
        second = ranked[1] if len(ranked) > 1 else None
        leading = _leading(compiled, scored)
        row = {
            "target": target.name,
            "area": target.area,
            "top_model": ranked[0],
            "top_label": model.hypotheses[ranked[0]]["label"],
            "top_bayes_factor": factors[ranked[0]],
            "top_weight": weights[ranked[0]],
            "second_model": second,
            "second_bayes_factor": factors[second] if second else None,
            "second_weight": weights[second] if second else None,
            "leading_deposit_model": leading,
            "leading_bayes_factor": factors[leading] if leading else None,
            "summary": _ranking_line(compiled, scored),
            "observed": sum(1 for item in observations.values() if item.observed),
            "not_observed": sum(1 for item in observations.values() if not item.observed),
        }
        if kind == "body":
            geometry = target.geometry
            row.update(
                method=geometry.get("method"),
                model=geometry.get("model"),
                depth_from_m=target.depth_from_m,
                depth_to_m=target.depth_to_m,
                shape=geometry.get("shape"),
            )
        rows.append(row)
        geometries.append(target.footprint)
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.DataFrame(rows, columns=list(LAYER_FIELDS[kind])),
        geometry=geometries,
        crs=f"EPSG:{epsg}",
    )


def _style(keys: Sequence[str], labels: Mapping[str, str], barren: str) -> str:
    from mining_pipeline.products.qgis_project import categorized_qml, polygon_fill

    categories = []
    for key in keys:
        colour = color_ramps.deposit_colour(key, barren=key == barren)
        red, green, blue = (int(round(255 * part)) for part in color_ramps.hex_to_rgb(colour))
        categories.append(
            (
                key,
                labels[key],
                polygon_fill(f"{red},{green},{blue},110", f"{red},{green},{blue},255", 0.4),
            )
        )
    return categorized_qml("top_model", categories, geometry_type=2)


def _contributions(compiled, scored, key: str | None) -> tuple[list[str], list[str]]:
    """What most favoured ``key`` over barren ground and what most favoured barren ground: each
    observation's factor, whose product over the observations is the model's Bayes factor."""

    if key is None:
        return [], []
    barren = compiled.barren
    found = []
    for name, item in scored["contributions"].items():
        likelihood = item["likelihood"]
        if likelihood[barren] > 0 and math.isfinite(likelihood[key] / likelihood[barren]):
            found.append((name, likelihood[key] / likelihood[barren], item["observed"]))
    favour = sorted((f for f in found if f[1] > 1.0), key=lambda f: -f[1])
    against = sorted((f for f in found if f[1] < 1.0), key=lambda f: f[1])

    def text(items):
        return [
            f"{name} {_levels(observed)} (x{factor_text(factor)})"
            for name, factor, observed in items[:SUMMARY_CONTRIBUTIONS]
        ]

    return text(favour), text(against)


def _ranking_line(compiled, scored) -> str:
    """The ranking in one line: each model's rank and Bayes factor against barren ground."""

    model = compiled.model
    return "; ".join(
        f"{rank}. {model.hypotheses[key]['label']} "
        + (
            "(reference)"
            if key == compiled.barren
            else f"BF {factor_text(scored['bayes_factors'][key])}"
        )
        for rank, key in enumerate(scored["ranked"], start=1)
    )


def _ranking_table(compiled, scored) -> list[str]:
    model = compiled.model
    lines = [
        "| Rank | Model | Bayes factor against barren ground | Relative weight | Prior |",
        "| ---: | --- | ---: | ---: | ---: |",
    ]
    for rank, key in enumerate(scored["ranked"], start=1):
        factor = (
            "reference (1)" if key == compiled.barren else factor_text(scored["bayes_factors"][key])
        )
        lines.append(
            f"| {rank} | {model.hypotheses[key]['label']} | {factor} | "
            f"{scored['probabilities'][key]:.2f} | {model.priors[key]:.2f} |"
        )
    return lines


def _barren_lines(compiled) -> list[str]:
    """How barren ground scores the kinds read from the maps: the licence's own shares, or the
    catalogue's rows."""

    record = compiled.barren_rows
    if not record:
        return [
            "Barren ground scores the host rock and the intrusion bands by the catalogue's rows.",
            "",
        ]
    rows = "; ".join(
        f"{kind} "
        + ", ".join(f"{level} {value:.2f}" for level, value in row.items() if value >= 0.005)
        for kind, row in record["rows"].items()
    )
    return [
        "Barren ground scores the host rock and the intrusion bands by the licence's own mapped "
        f"shares ({record['source']}), with {100 * record['generic_share']:g} % of the "
        f"catalogue's row: {rows}.",
        "",
    ]


def _summary(project: str, compiled, results) -> str:
    model = compiled.model
    barren = model.hypotheses[compiled.barren]["label"]
    lines = [
        f"# {project}: deposit hypotheses",
        "",
        f"Catalogue {compiled.catalogue.version}: {compiled.catalogue.status}",
        "",
        QUALIFICATION,
        "",
        f"How to read a ranking: a Bayes factor above 1 says the target's evidence is that many "
        f"times likelier under the model than under the {barren.lower()}, below 1 that it is "
        f"likelier under the {barren.lower()}. The relative weights sum to 1 over the models "
        "ranked and are conditional on the drafted likelihoods and the priors; they are not "
        "probabilities that a deposit exists.",
        "",
        *_barren_lines(compiled),
    ]
    bodies: dict[str | None, list[str]] = {}
    for target, _observations, scored in results:
        if target.kind == "body":
            bodies.setdefault(target.area, []).append(scored["ranked"][0])
    for target, observations, scored in results:
        if target.kind != "area":
            continue
        lines += [f"## {target.name}", "", *_ranking_table(compiled, scored)]
        leading = _leading(compiled, scored)
        favour, against = _contributions(compiled, scored, leading)
        lines += [
            "",
            f"Leading deposit model: {leading}, Bayes factor "
            f"{factor_text(scored['bayes_factors'][leading]) if leading else 'none'} against barren "
            "ground.",
            f"For it over barren ground: {'; '.join(favour) or 'nothing'}.",
            f"For barren ground over it: {'; '.join(against) or 'nothing'}.",
            "",
            "Observed: "
            + "; ".join(
                f"{name} {_levels(item.levels)}"
                for name, item in observations.items()
                if item.observed
            )
            + ".",
            "Not observed: "
            + "; ".join(
                f"{name} ({item.reason})"
                for name, item in observations.items()
                if not item.observed
            )
            + ".",
        ]
        held = bodies.get(target.name, [])
        if held:
            counts = pd.Series(held).value_counts()
            lines.append(
                f"Bodies in the area: {len(held)}, by the model ranked first "
                + ", ".join(f"{key} {count}" for key, count in counts.items())
                + "."
            )
        lines.append("")
    return "\n".join(lines)


@dataclass(frozen=True)
class HypothesesRun:
    """A finished ``interpretation.deposit-hypotheses`` run as its package wrote it: every
    model's relative weight per target (``rankings``, areas and bodies alike, with ``kind``), the
    ``areas`` and ``bodies`` layers (empty, with their fields, where the run drew none), and its
    facts. ``body_cells`` holds each body's own cells
    (:data:`BODY_CELL_COLUMNS`); a run written before 20 November 2026 wrote none, and is read
    with ``None``."""

    folder: Path
    run_id: str
    facts: dict[str, Any]
    rankings: pd.DataFrame
    areas: Any
    bodies: Any
    body_cells: pd.DataFrame | None = None

    def posteriors(self, target: str, kind: str | None = None) -> dict[str, float]:
        """Each model's posterior at ``target`` (of ``kind``, ``area`` or ``body``, where one is
        given), which the package calls its relative weight (a run written before 11 November
        2026 calls it its posterior)."""

        rows = self.rankings[self.rankings["target"] == target]
        if kind is not None:
            rows = rows[rows["kind"] == kind]
        column = WEIGHT if WEIGHT in rows else "posterior"
        return dict(
            zip(rows["model"].astype(str), rows[column].to_numpy(float).tolist(), strict=True)
        )

    def bayes_factors(self, target: str, barren: str) -> dict[str, float]:
        """Each model's Bayes factor against ``barren`` at ``target``: the package's own column,
        or, for a run written before it recorded one, the posterior odds over the prior odds,
        which are the same number."""

        rows = self.rankings[self.rankings["target"] == target]
        models = rows["model"].astype(str).tolist()
        if BAYES_FACTOR in rows:
            return dict(zip(models, rows[BAYES_FACTOR].to_numpy(float).tolist(), strict=True))
        weight = dict(zip(models, (rows["posterior"] / rows["prior"]).tolist(), strict=True))
        return {key: value / weight[barren] for key, value in weight.items()}

    def ranking(self, target: str, kind: str, barren: str) -> dict[str, Any]:
        """A target's ranking of the deposit models, as the run recorded it: every model by rank
        with its Bayes factor against ``barren`` and relative weight, the leading deposit model
        (the first that is not barren ground), the model ranked first and barren ground's
        weight. The 3-D view glows a body and the drill calculation drills it by this ranking."""

        rows = self.rankings[
            (self.rankings["target"] == target) & (self.rankings["kind"] == kind)
        ].sort_values("rank")
        weights = self.posteriors(target, kind)
        factors = self.bayes_factors(target, barren)
        models = [
            {
                "rank": int(row["rank"]),
                "model": str(row["model"]),
                "label": str(row["label"]),
                "barren": str(row["model"]) == barren,
                "bayes_factor_vs_barren": factors[str(row["model"])],
                "factor_text": factor_text(factors[str(row["model"])]),
                "relative_weight": weights[str(row["model"])],
            }
            for row in rows.to_dict("records")
        ]
        leading = next((item for item in models if not item["barren"]), None)
        return {
            "leading": leading,
            "top": models[0] if models else None,
            "barren_weight": weights.get(barren),
            "models": models,
        }

    def evidence(self) -> pd.DataFrame:
        """Every kind of evidence of every target, observed or why not
        (``tables/evidence_observed.csv``: ``target``, ``kind``, ``evidence``, ``status``, ...)."""

        return pd.read_csv(self.folder / FOLDER / "tables" / "evidence_observed.csv")

    def observations(self, area: str) -> dict[str, Any]:
        """What the run observed at the area ``area``, as it scored it: each kind of evidence's
        ``deposit_evidence.Observation`` (its levels, or none with why), as the facts record them,
        so the area can be scored again by ``deposit_evidence.score`` under other numbers."""

        from mining_pipeline.core.interpretation.deposit_evidence import Observation

        found = [item for item in self.facts.get("areas", []) if item.get("name") == area]
        if len(found) != 1 or "observations" not in found[0]:
            raise ValueError(f"{self.run_id} records no observations of the area {area}")

        def levels(value) -> tuple[str, ...] | None:
            return None if value is None else tuple(str(level) for level in value)

        return {
            str(name): Observation(
                levels(item.get("levels")),
                str(item.get("reason") or ""),
                given=levels(item.get("drawn_as")),
            )
            for name, item in found[0]["observations"].items()
        }

    def barren_rows(self, compiled):
        """``compiled`` with barren ground scoring the map kinds as this run scored them: by the
        licence's own mapped shares where the run took them from its maps
        (``deposit_models.barren_from_shares``), else by the catalogue's rows. An operation that
        weighs a hole or a reading against this run's targets reads barren ground through it,
        so the two never score barren ground apart."""

        from mining_pipeline.core.interpretation.deposit_models import with_barren_rows

        record = (self.facts.get("licence") or {}).get("barren_from_map")
        return with_barren_rows(compiled, record) if record else compiled

    def check_licence(self, compiled) -> None:
        """Refuse a run that ranked other models or priors than the licence file ``compiled``
        was compiled from: its posteriors would not be the ones that file implies."""

        ranked = {
            key: float(item["prior"]) for key, item in self.facts["licence"]["priors"].items()
        }
        declared = {key: float(item.prior) for key, item in compiled.licence.models.items()}
        if set(ranked) != set(declared) or any(
            not math.isclose(ranked[key], declared[key], abs_tol=1e-9) for key in declared
        ):
            raise ValueError(
                f"{self.run_id} ranked other models or priors than "
                f"{compiled.paths.get('licence')}: read the run with the licence file it was "
                "scored with"
            )


def read_results(folder: Path) -> HypothesesRun:
    """The run in ``folder`` (its scientific folder), read back from its package."""

    import geopandas as gpd

    from mining_pipeline.core.spatial import vector_io

    folder, run_id = sheet_package.run_folder(
        Path(folder), "interpretation.deposit-hypotheses", "Operation_Facts.json"
    )
    package = folder / FOLDER
    facts_files = sorted(package.glob("*_Deposit_Hypotheses_Facts.json"))
    if len(facts_files) != 1:
        raise ValueError(
            f"{package} holds {len(facts_files)} deposit-hypotheses facts files, not 1"
        )
    stem = facts_files[0].name.removesuffix("_Facts.json")
    frames = []
    for kind, name in (("area", "area_rankings"), ("body", "body_rankings")):
        table = pd.read_csv(package / "tables" / f"{name}.csv")
        frames.append(table.assign(kind=kind))
    facts = json.loads(facts_files[0].read_text(encoding="utf-8"))
    gpkg = package / f"{stem}.gpkg"
    held = set(vector_io.layer_names(gpkg)) if gpkg.is_file() else set()
    # The package leaves an empty layer out of its GeoPackage, and the whole GeoPackage where
    # every layer is empty, so a run that drew no area or no body is read with an empty layer.
    layers = {
        name: (
            gpd.read_file(gpkg, layer=name)
            if name in held
            else gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                pd.DataFrame(columns=list(LAYER_FIELDS[kind])),
                geometry=[],
                crs=f"EPSG:{facts['epsg']}",
            )
        )
        for name, kind in (("areas", "area"), ("bodies", "body"))
    }
    cells = package / f"{stem}{BODY_CELLS}"
    return HypothesesRun(
        folder=folder,
        run_id=run_id,
        facts=facts,
        rankings=pd.concat(frames, ignore_index=True),
        areas=layers["areas"],
        bodies=layers["bodies"],
        body_cells=pd.read_parquet(cells) if cells.is_file() else None,
    )


def _body_cells(results) -> pd.DataFrame:
    """Every body target's own cells, as the body inventory painted them; a body that carries
    none (``Target.points``) has no row."""

    frames = []
    for target, _observations, _scored in results:
        if target.kind != "body" or target.points is None:
            continue
        points = np.asarray(target.points, float).reshape(-1, 3)
        frames.append(
            pd.DataFrame(
                {
                    "target": target.name,
                    "easting": points[:, 0],
                    "northing": points[:, 1],
                    "elevation_m": points[:, 2],
                    "cell_m": float(target.cell_m),
                }
            )
        )
    return (
        pd.concat(frames, ignore_index=True)
        if frames
        else pd.DataFrame(columns=list(BODY_CELL_COLUMNS))
    )


def write_results(
    output: Path,
    *,
    project: str,
    epsg: int,
    compiled,
    results: Sequence[tuple[Any, Mapping[str, Any], Mapping[str, Any]]],
    provenance: tuple[Sequence[Any], Sequence[Any]],
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """Write every output of the scored ``results`` (``(target, observations, scored)``) to
    ``output/package`` and return the facts."""

    from mining_pipeline.products.workbooks import write_workbook
    from mining_pipeline.strict_json import dump_json, finite_or_none

    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{sheet_package.safe_name(project, 'Licence')}_Deposit_Hypotheses"
    model = compiled.model
    rows = _rows(compiled, results)
    rankings = pd.DataFrame(rows["rankings"])
    tables = {
        "area_rankings": rankings[rankings["kind"] == "area"].drop(columns="kind"),
        "body_rankings": rankings[rankings["kind"] == "body"].drop(columns="kind"),
        "evidence_observed": pd.DataFrame(rows["evidence_observed"]),
        "contributions": pd.DataFrame(rows["contributions"]),
    }
    labels = {key: model.hypotheses[key]["label"] for key in model.keys}
    style = _style(list(model.keys), labels, compiled.barren)
    layers = [
        package_outputs.Layer(
            name=name,
            frame=_features(compiled, results, kind, epsg),
            title=title,
            group="Deposit hypotheses",
            style=style,
            label="target",
            label_scale=package_outputs.AREA_LABEL_SCALE,
        )
        for name, kind, title in (
            ("areas", "area", "Areas by top deposit model"),
            ("bodies", "body", "Bodies by top deposit model"),
        )
    ]
    runs, files = provenance
    package_outputs.write_outputs(
        folder,
        stem,
        title=f"{project}: deposit hypotheses",
        epsg=epsg,
        layers=layers,
        tables=[package_outputs.Table(name, frame) for name, frame in tables.items()],
        files=files,
    )
    write_workbook(folder / f"{stem}.xlsx", tables)
    _body_cells(results).to_parquet(folder / f"{stem}{BODY_CELLS}", index=False)
    atomic_bytes(
        folder / f"{stem}_Summary.md", _summary(project, compiled, results).encode("utf-8")
    )
    areas: list[dict[str, Any]] = [
        {
            "name": target.name,
            "ranking": [
                {
                    "rank": rank,
                    "model": key,
                    "label": model.hypotheses[key]["label"],
                    "prior": model.priors[key],
                    BAYES_FACTOR: scored["bayes_factors"][key],
                    WEIGHT: scored["probabilities"][key],
                }
                for rank, key in enumerate(scored["ranked"], start=1)
            ],
            "leading_deposit_model": _leading(compiled, scored),
            "leading_against_barren": dict(
                zip(
                    ("for", "against"),
                    _contributions(compiled, scored, _leading(compiled, scored)),
                    strict=True,
                )
            ),
            "observations": {
                name: {"levels": item.levels, "drawn_as": item.given, "reason": item.reason}
                for name, item in observations.items()
            },
        }
        for target, observations, scored in results
        if target.kind == "area"
    ]
    facts = {
        "project": project,
        "epsg": epsg,
        "catalogue": {
            "path": compiled.paths.get("catalogue"),
            "version": compiled.catalogue.version,
            "status": compiled.catalogue.status,
        },
        "licence": {
            "path": compiled.paths.get("licence"),
            "status": compiled.licence.status,
            "priors": {
                key: {"prior": item.prior, "basis": item.basis, "basis_kind": item.basis_kind}
                for key, item in compiled.licence.models.items()
            },
            "barren": compiled.barren,
            "prior_rule": compiled.catalogue.priors.rule,
            "barren_from_map": compiled.barren_rows,
        },
        "cuts": compiled.cuts,
        "areas": areas,
        "bodies": [
            {
                "name": target.name,
                "area": target.area,
                "method": target.geometry.get("method"),
                "drawn_as": {kind: list(levels) for kind, levels in target.selected.items()},
                "top_model": scored["ranked"][0],
                "top_weight": scored["probabilities"][scored["ranked"][0]],
                "leading_deposit_model": _leading(compiled, scored),
                "leading_bayes_factor": scored["bayes_factors"].get(_leading(compiled, scored)),
                "summary": _ranking_line(compiled, scored),
            }
            for target, _observations, scored in results
            if target.kind == "body"
        ],
        "runs": [getattr(run, "run_id", str(run)) for run in runs],
        "inputs": dict(record),
        "qualification": QUALIFICATION,
    }
    atomic_bytes(
        folder / f"{stem}_Facts.json",
        dump_json(finite_or_none(json.loads(json.dumps(facts, default=_plain)))).encode("utf-8"),
    )
    package_outputs.write_index(folder, stem, project=project, package="deposit hypotheses")
    outputs = sorted(path.relative_to(Path(output)).as_posix() for path in folder.rglob("*"))
    return {
        "areas": [
            {"name": target.name, "ranking": _ranking_line(compiled, scored)}
            for target, _observations, scored in results
            if target.kind == "area"
        ],
        "outputs": [name for name in outputs if "." in name.rsplit("/", 1)[-1]],
    }
