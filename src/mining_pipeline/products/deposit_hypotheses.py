"""The outputs of ``interpretation.deposit-hypotheses``: the ranked deposit models of every area
and body, what each showed and what each model expected of it.

Written to ``package/`` beside the operation's records, the way every package writes
(``package_outputs``):

- ``<stem>.gpkg``: the areas and the bodies' plan footprints, each with its top two models and
  their posteriors, styled by the top model;
- ``tables/area_rankings.csv`` and ``tables/body_rankings.csv``: every model of every target with
  its prior, posterior and rank; ``tables/evidence_observed.csv``: every kind of evidence of every
  target, the levels observed or why none was, and the level each model expects;
  ``tables/contributions.csv``: each observation's likelihood under each model, raised to its
  weight (one over the observed members of its family, one elsewhere), and its ratio to the mean
  over the models, with the basis of the row it came from;
- ``<stem>.xlsx``: the same tables in one workbook;
- ``<stem>_Summary.md``: a short reading of each area;
- ``<stem>_Facts.json``, ``<stem>_Sources.csv``, ``<stem>.qgz`` and ``<stem>_Index.json``.

Nothing here computes a scientific quantity: the levels and posteriors are the workflow's.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.products import color_ramps, package_outputs, sheet_package

__all__ = ["FOLDER", "QUALIFICATION", "HypothesesRun", "read_results", "write_results"]

FOLDER = package_outputs.FOLDER
QUALIFICATION = (
    "A ranking of declared deposit models under stated likelihoods, not a frequency of deposits: "
    "the kinds of evidence are treated as independent given the model, which they are not "
    "quite, and every likelihood is a drafted judgement for the owner's review. No tonnage, "
    "grade or resource is derived."
)
#: How many of a top model's strongest contributions the summary names, for and against.
SUMMARY_CONTRIBUTIONS = 3


def _levels(levels) -> str:
    return " or ".join(levels) if levels else ""


def _rows(compiled, results) -> dict[str, list[dict[str, Any]]]:
    model = compiled.model
    tables: dict[str, list[dict[str, Any]]] = {
        "rankings": [],
        "evidence_observed": [],
        "contributions": [],
    }
    for target, observations, scored in results:
        probabilities = scored["probabilities"]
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
                    "posterior": probabilities[key],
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
                    "reason": item.reason,
                    "measure": json.dumps(item.measure, default=_plain, ensure_ascii=False),
                    "expected_by_model": "; ".join(f"{k}: {v}" for k, v in expected.items()),
                }
            )
            contribution = scored["contributions"].get(name)
            if contribution is None:
                continue
            for key in model.keys:
                tables["contributions"].append(
                    {
                        "target": target.name,
                        "kind": target.kind,
                        "area": target.area,
                        "evidence": name,
                        "observed": _levels(item.levels),
                        "model": key,
                        "weight": contribution.get("weight", 1.0),
                        "likelihood": contribution["likelihood"][key],
                        "relative": contribution["relative"][key],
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
        probabilities = scored["probabilities"]
        second = ranked[1] if len(ranked) > 1 else None
        row = {
            "target": target.name,
            "area": target.area,
            "top_model": ranked[0],
            "top_label": model.hypotheses[ranked[0]]["label"],
            "top_posterior": probabilities[ranked[0]],
            "second_model": second,
            "second_posterior": probabilities[second] if second else None,
            "summary": scored["summary"],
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
    return gpd.GeoDataFrame(rows, geometry=geometries, crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]


def _style(keys: Sequence[str], labels: Mapping[str, str]) -> str:
    from mining_pipeline.products.qgis_project import categorized_qml, polygon_fill

    colours = color_ramps.categorical_colours(len(keys))
    categories = []
    for key, colour in zip(keys, colours, strict=True):
        red, green, blue = (int(round(255 * part)) for part in color_ramps.hex_to_rgb(colour))
        categories.append(
            (
                key,
                labels[key],
                polygon_fill(f"{red},{green},{blue},110", f"{red},{green},{blue},255", 0.4),
            )
        )
    return categorized_qml("top_model", categories, geometry_type=2)


def _contributions(scored, key: str) -> tuple[list[str], list[str]]:
    found = [
        (name, item["relative"][key], item["observed"])
        for name, item in scored["contributions"].items()
        if math.isfinite(item["relative"][key])
    ]
    favour = sorted((f for f in found if f[1] > 1.0), key=lambda f: -f[1])
    against = sorted((f for f in found if f[1] < 1.0), key=lambda f: f[1])

    def text(items):
        return [
            f"{name} {_levels(observed)} (x{relative:.2f})"
            for name, relative, observed in items[:SUMMARY_CONTRIBUTIONS]
        ]

    return text(favour), text(against)


def _summary(project: str, compiled, results) -> str:
    model = compiled.model
    lines = [
        f"# {project}: deposit hypotheses",
        "",
        f"Catalogue {compiled.catalogue.version}: {compiled.catalogue.status}",
        "",
        QUALIFICATION,
        "",
    ]
    bodies: dict[str | None, list[str]] = {}
    for target, _observations, scored in results:
        if target.kind == "body":
            bodies.setdefault(target.area, []).append(scored["ranked"][0])
    for target, observations, scored in results:
        if target.kind != "area":
            continue
        lines += [f"## {target.name}", ""]
        for rank, key in enumerate(scored["ranked"], start=1):
            lines.append(
                f"{rank}. {model.hypotheses[key]['label']}: "
                f"{100 * scored['probabilities'][key]:.0f} % (prior {100 * model.priors[key]:.0f} %)"
            )
        favour, against = _contributions(scored, scored["ranked"][0])
        lines += [
            "",
            f"For {scored['ranked'][0]}: {'; '.join(favour) or 'nothing above the mean'}.",
            f"Against it: {'; '.join(against) or 'nothing below the mean'}.",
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
                f"Bodies in the area: {len(held)}, by top model "
                + ", ".join(f"{key} {count}" for key, count in counts.items())
                + "."
            )
        lines.append("")
    return "\n".join(lines)


@dataclass(frozen=True)
class HypothesesRun:
    """A finished ``interpretation.deposit-hypotheses`` run as its package wrote it: every
    model's posterior per target (``rankings``, areas and bodies alike, with ``kind``), the
    ``areas`` and ``bodies`` layers, and its facts."""

    folder: Path
    run_id: str
    facts: dict[str, Any]
    rankings: pd.DataFrame
    areas: Any
    bodies: Any

    def posteriors(self, target: str) -> dict[str, float]:
        rows = self.rankings[self.rankings["target"] == target]
        return dict(
            zip(rows["model"].astype(str), rows["posterior"].to_numpy(float).tolist(), strict=True)
        )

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
    layers = {
        name: gpd.read_file(package / f"{stem}.gpkg", layer=name) for name in ("areas", "bodies")
    }
    return HypothesesRun(
        folder=folder,
        run_id=run_id,
        facts=json.loads(facts_files[0].read_text(encoding="utf-8")),
        rankings=pd.concat(frames, ignore_index=True),
        areas=layers["areas"],
        bodies=layers["bodies"],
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
    style = _style(list(model.keys), labels)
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
    atomic_bytes(
        folder / f"{stem}_Summary.md", _summary(project, compiled, results).encode("utf-8")
    )
    areas: list[dict[str, Any]] = [
        {
            "name": target.name,
            "ranking": [
                {
                    "model": key,
                    "label": model.hypotheses[key]["label"],
                    "prior": model.priors[key],
                    "posterior": scored["probabilities"][key],
                }
                for key in scored["ranked"]
            ],
            "main_contributions": dict(
                zip(("for", "against"), _contributions(scored, scored["ranked"][0]), strict=True)
            ),
            "observations": {
                name: {"levels": item.levels, "reason": item.reason}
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
                key: {"prior": item.prior, "basis": item.basis}
                for key, item in compiled.licence.models.items()
            },
        },
        "cuts": compiled.cuts,
        "areas": areas,
        "bodies": [
            {
                "name": target.name,
                "area": target.area,
                "method": target.geometry.get("method"),
                "top_model": scored["ranked"][0],
                "top_posterior": scored["probabilities"][scored["ranked"][0]],
                "summary": scored["summary"],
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
            {
                "name": target.name,
                "top": [
                    f"{key} {100 * scored['probabilities'][key]:.0f} %"
                    for key in scored["ranked"][:2]
                ],
            }
            for target, _observations, scored in results
            if target.kind == "area"
        ],
        "outputs": [name for name in outputs if "." in name.rsplit("/", 1)[-1]],
    }
