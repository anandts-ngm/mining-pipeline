"""The outputs of ``drilling.deposit-check``: what each hole showed of every kind of evidence, and
where the drafted deposit models' predictions agree or disagree with it.

Written to ``package/`` beside the operation's records, the way every package writes
(``package_outputs``):

- ``<stem>.gpkg``: the collars, labelled and styled by the deposit model the hole's own evidence
  favours, and the straight traces;
- ``tables/hole_verdicts.csv``: per hole and prediction (the licence's priors, the area holding
  the collar, each body the trace crosses) the predicted type, the model the hole favours, the
  ratio by which the best other model explains the hole better, and the verdicts;
  ``tables/evidence_verdicts.csv``: per hole, prediction and kind of evidence the level shown,
  the level predicted, the probability the prediction's weights and the drafted likelihoods
  give each, and the verdict; ``tables/observations.csv``: every kind of evidence of every
  hole, observed or why not; ``tables/hole_rankings.csv``: each model's prior, its Bayes factor
  against barren ground on the hole's evidence alone and its relative weight under the
  licence's priors; ``tables/fences.csv`` and
  ``tables/readings_by_hole.csv``: the core pXRF fences and the readings judged against them;
- ``<stem>.xlsx``, ``<stem>_Summary.md``, ``<stem>_Facts.json``, ``<stem>_Sources.csv``,
  ``<stem>.qgz`` and ``<stem>_Index.json``.

The deposit types are presented as the deposit-hypotheses package presents them: by Bayes
factor against barren ground and relative weight, never as a probability of discovery.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.products import color_ramps, package_outputs, sheet_package
from mining_pipeline.products.deposit_hypotheses import factor_text

__all__ = ["FOLDER", "QUALIFICATION", "write_check"]

FOLDER = package_outputs.FOLDER
QUALIFICATION = (
    "A test of the deposit catalogue's drafted likelihoods against the drilled holes: each hole's "
    "logged rock, magnetite, sulphides and alteration and its core pXRF are read as the "
    "catalogue's levels and set against what the catalogue predicted. The pXRF is screening "
    "grade, and the elements it cannot measure are left out. Few drilled intervals are "
    "mineralised, so the check mostly catches gross misses; agreement does not confirm the "
    "numbers. The deposit models are reported by their Bayes factor against barren ground and "
    "their relative weight (the posterior under the catalogue's drafted likelihoods and the "
    "licence's priors, conditional on both), for the owner's review, not probabilities of "
    "discovery."
)
VERDICTS = ("agrees", "partly", "miss")


def _plain(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if hasattr(value, "item"):
        return value.item()
    if isinstance(value, set | tuple):
        return sorted(value) if isinstance(value, set) else list(value)
    return str(value)


def _tables(evidence, comparisons, compiled, judged, fences) -> dict[str, pd.DataFrame]:
    model = compiled.model
    holes, rows, observations, rankings = [], [], [], []
    for hole, kind, name, summary, items in comparisons:
        counts = {
            verdict: sum(1 for item in items if item["verdict"] == verdict) for verdict in VERDICTS
        }
        holes.append(
            {
                "hole_id": hole,
                "prediction_kind": kind,
                "prediction": name,
                **{key: value for key, value in summary.items() if not isinstance(value, Mapping)},
                **{f"{verdict}_kinds": count for verdict, count in counts.items()},
            }
        )
        rows += [
            {"hole_id": hole, "prediction_kind": kind, "prediction": name, **item} for item in items
        ]
        if kind == "licence priors":
            rankings += [
                {
                    "hole_id": hole,
                    "model": key,
                    "label": model.hypotheses[key]["label"],
                    "prior": model.priors[key],
                    "bayes_factor_vs_barren": summary["hole_bayes_factors"][key],
                    "relative_weight": summary["hole_weights"][key],
                }
                for key in model.keys
            ]
    for hole, item in evidence.items():
        for name, observation in item.observations.items():
            observations.append(
                {
                    "hole_id": hole,
                    "evidence": name,
                    "status": "observed" if observation.observed else "not observed",
                    "levels": " or ".join(observation.levels or ()),
                    "reason": observation.reason,
                    "measure": json.dumps(observation.measure, default=_plain, ensure_ascii=False),
                }
            )
    by_hole = (
        judged[judged["anomalous"].notna()]
        .assign(anomalous=lambda frame: frame["anomalous"].astype(bool))
        .groupby(["hole_id", "element"])["anomalous"]
        .agg(judged="size", above_fence="sum")
        .reset_index()
        if len(judged)
        else pd.DataFrame(columns=["hole_id", "element", "judged", "above_fence"])
    )
    return {
        "hole_verdicts": pd.DataFrame(holes),
        "evidence_verdicts": pd.DataFrame(rows),
        "observations": pd.DataFrame(observations),
        "hole_rankings": pd.DataFrame(rankings),
        "fences": fences,
        "readings_by_hole": by_hole,
    }


def _counted(frame: pd.DataFrame, keys: list[str]) -> dict[str, int]:
    if frame.empty:
        return {}
    counts = frame.groupby(keys).size().reset_index(name="count")
    return {
        " / ".join(str(row[key]) for key in keys): int(row["count"])
        for row in counts.to_dict("records")
    }


def _layers(collars: pd.DataFrame, verdicts: pd.DataFrame, labels: Mapping[str, str], epsg: int):
    import geopandas as gpd
    import shapely

    from mining_pipeline.core.drilling.hole_database import trace_points
    from mining_pipeline.products.qgis_project import categorized_qml, point_symbol

    own = {
        str(row["hole_id"]): row
        for row in verdicts[verdicts["prediction_kind"] == "licence priors"].to_dict("records")
    }
    rows, points, lines = [], [], []
    columns = ["easting", "northing", "elevation_m", "azimuth_deg", "dip_deg", "length_m"]
    for hole, (east, north, elevation, azimuth, dip, length) in zip(
        collars["hole_id"].astype(str), collars[columns].to_numpy(float), strict=True
    ):
        item = own.get(hole, {})
        rows.append(
            {
                "hole_id": hole,
                "hole_top": item.get("hole_top"),
                "hole_top_bayes_factor": item.get("hole_top_bayes_factor"),
                "type_verdict": item.get("type_verdict"),
                "observed_kinds": item.get("observed_kinds", 0),
                "miss_kinds": item.get("miss_kinds", 0),
            }
        )
        path = trace_points((east, north, elevation), azimuth, dip, [0.0, length])
        points.append(shapely.Point(east, north))
        lines.append(shapely.LineString(path[:, :2]))
    keys = list(labels)
    categories = []
    for key, colour in zip(keys, color_ramps.categorical_colours(len(keys)), strict=True):
        red, green, blue = (int(round(255 * part)) for part in color_ramps.hex_to_rgb(colour))
        categories.append((key, labels[key], point_symbol(f"{red},{green},{blue},255", 3.0)))
    style = categorized_qml("hole_top", categories, geometry_type=0)
    crs = f"EPSG:{epsg}"
    return [
        package_outputs.Layer(
            name="collars",
            frame=gpd.GeoDataFrame(rows, geometry=points, crs=crs),  # ty: ignore[no-matching-overload]
            title="Collars by the model the hole favours",
            group="Deposit check",
            style=style,
            label="hole_id",
        ),
        package_outputs.Layer(
            name="traces",
            frame=gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                {"hole_id": [row["hole_id"] for row in rows]}, geometry=lines, crs=crs
            ),
            title="Hole traces",
            group="Deposit check",
        ),
    ]


def _summary(project, compiled, tables, judged, runs) -> str:
    model = compiled.model
    verdicts = tables["hole_verdicts"]
    rows = tables["evidence_verdicts"]
    judged_count = int(judged["anomalous"].notna().sum()) if len(judged) else 0
    above = int(judged["anomalous"].fillna(False).astype(bool).sum()) if len(judged) else 0
    lines = [
        f"# {project}: deposit models against the drilled holes",
        "",
        QUALIFICATION,
        "",
        f"Catalogue {compiled.catalogue.version}: {compiled.catalogue.status}",
        "",
        f"Database run {runs['database_run']}; deposit-hypotheses run "
        f"{runs['hypotheses_run'] or 'none (each hole is checked against the licence priors only)'}.",
        "",
        f"Core pXRF: {judged_count} readings judged against their element's fence, {above} above "
        "it.",
        "",
        "## What each hole's own evidence favours",
        "",
        "The favoured model is the one the hole's own evidence is likeliest under; its Bayes "
        "factor is against barren ground, and its relative weight is under the licence's "
        "priors and the drafted likelihoods, not a probability of discovery.",
        "",
        "| Hole | Observed kinds | Favoured model | Bayes factor against barren ground | "
        "Relative weight (licence priors) |",
        "|---|---|---|---|---|",
    ]
    rankings = tables["hole_rankings"]
    for hole, group in rankings.groupby("hole_id", sort=False) if len(rankings) else []:
        top = group.sort_values("bayes_factor_vs_barren", ascending=False).iloc[0]
        observed = verdicts[
            (verdicts["hole_id"] == hole) & (verdicts["prediction_kind"] == "licence priors")
        ]["observed_kinds"].iloc[0]
        lines.append(
            f"| {hole} | {observed} | {top['label']} | "
            f"{factor_text(top['bayes_factor_vs_barren'])} | {top['relative_weight']:.2f} |"
        )
    lines += ["", "## Predictions against the holes", ""]
    for row in verdicts.itertuples():
        label = model.hypotheses[row.predicted_top]["label"]
        lines.append(
            f"- {row.hole_id} against {row.prediction}: predicted {label} "
            f"(relative weight {row.predicted_weight:.2f}); {row.type_verdict} (the best other "
            f"model, {row.best_alternative}, explains the hole {row.alternative_ratio:.2g} "
            f"times as well, its Bayes factor against the predicted type); "
            f"{row.agrees_kinds} kinds agree, {row.partly_kinds} partly, "
            f"{row.miss_kinds} miss."
        )
    misses = rows[rows["verdict"] == "miss"] if len(rows) else rows
    lines += ["", "## Misses", ""]
    if misses.empty:
        lines.append("No kind of evidence is a miss under any prediction.")
    for row in misses.itertuples():
        lines.append(
            f"- {row.hole_id}, {row.evidence} against {row.prediction}: showed {row.observed}, "
            f"predicted {row.predicted_mode}; the prediction's weights and the drafted "
            f"likelihoods gave the levels shown {row.p_observed:.2f}, and "
            f"{row.p_observed_held_out:.2f} after the hole's other evidence ({row.reason})."
        )
    own = rows[rows["predicted_top_verdict"] == "miss"] if len(rows) else rows
    lines += ["", "## Levels the predicted type itself rates unlikely", ""]
    if own.empty:
        lines.append("None: every predicted type's own rows allow what the holes showed.")
    for row in own.itertuples():
        top = verdicts[
            (verdicts["hole_id"] == row.hole_id) & (verdicts["prediction"] == row.prediction)
        ]["predicted_top"].iloc[0]
        lines.append(
            f"- {row.hole_id}, {row.evidence}: {top} gives {row.observed} probability "
            f"{row.p_observed_by_predicted_top:.2f} (prediction {row.prediction})."
        )
    if len(rows):
        priors = rows[rows["prediction_kind"] == "licence priors"]
        counts = priors.groupby(["evidence", "verdict"]).size().unstack(fill_value=0)
        lines += ["", "## Each kind of evidence over the holes (licence priors)", ""]
        for evidence, row in counts.iterrows():
            lines.append(
                f"- {evidence}: " + ", ".join(f"{row.get(v, 0)} {v}" for v in VERDICTS) + "."
            )
    return "\n".join(lines) + "\n"


def write_check(
    output: Path,
    *,
    project: str,
    epsg: int,
    collars: pd.DataFrame,
    compiled,
    settings,
    evidence: Mapping[str, Any],
    comparisons: Sequence[tuple[str, str, str, Mapping[str, Any], Sequence[Mapping[str, Any]]]],
    fences: pd.DataFrame,
    judged: pd.DataFrame,
    runs: Mapping[str, str | None],
    provenance: tuple[Sequence[Any], Sequence[Any]],
) -> dict[str, Any]:
    """Write every output of the check to ``output/package`` and return the facts."""

    from mining_pipeline.products.workbooks import write_workbook
    from mining_pipeline.strict_json import dump_json, finite_or_none

    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{sheet_package.safe_name(project, 'Licence')}_Deposit_Check"
    labels = {key: item["label"] for key, item in compiled.model.hypotheses.items()}
    tables = _tables(evidence, comparisons, compiled, judged, fences)
    found, files = provenance
    package_outputs.write_outputs(
        folder,
        stem,
        title=f"{project}: deposit models against the drilled holes",
        epsg=epsg,
        layers=_layers(collars, tables["hole_verdicts"], labels, epsg),
        tables=[package_outputs.Table(name, frame) for name, frame in tables.items()],
        files=files,
    )
    write_workbook(folder / f"{stem}.xlsx", tables)
    atomic_bytes(
        folder / f"{stem}_Summary.md",
        _summary(project, compiled, tables, judged, runs).encode("utf-8"),
    )
    verdicts = {
        "types": _counted(tables["hole_verdicts"], ["prediction_kind", "type_verdict"]),
        "evidence": _counted(tables["evidence_verdicts"], ["prediction_kind", "verdict"]),
    }
    facts = {
        "project": project,
        "qualification": QUALIFICATION,
        "catalogue": {"version": compiled.catalogue.version, "status": compiled.catalogue.status},
        "licence": {
            "path": compiled.paths.get("licence"),
            "priors": dict(compiled.model.priors),
            "barren": compiled.barren,
        },
        "runs": dict(runs),
        "settings": settings.model_dump(mode="json"),
        "holes": {
            hole: {
                "observed": {
                    name: list(item.levels)
                    for name, item in hole_evidence.observations.items()
                    if item.observed
                },
                "not_observed": {
                    name: item.reason
                    for name, item in hole_evidence.observations.items()
                    if not item.observed
                },
            }
            for hole, hole_evidence in evidence.items()
        },
        "predictions": len(comparisons),
        "verdicts": verdicts,
        "pxrf": {
            "judged_readings": int(judged["anomalous"].notna().sum()) if len(judged) else 0,
            "above_fence": int(np.nansum(judged["anomalous"].astype("float")))
            if len(judged)
            else 0,
        },
        "sources": [getattr(item, "run_id", str(item)) for item in found],
    }
    atomic_bytes(
        folder / f"{stem}_Facts.json",
        dump_json(finite_or_none(json.loads(json.dumps(facts, default=_plain)))).encode("utf-8"),
    )
    package_outputs.write_index(folder, stem, project=project, package="deposit check")
    outputs = sorted(path.relative_to(Path(output)).as_posix() for path in folder.rglob("*"))
    return {
        "predictions": len(comparisons),
        "verdicts": verdicts,
        "outputs": [name for name in outputs if "." in name.rsplit("/", 1)[-1]],
    }
