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
  hole, observed or why not; ``tables/hole_rankings.csv``: each model's prior, its weighted support ratio
  against barren ground on the hole's evidence alone and its relative weight under the
  licence's priors; ``tables/models_vs_references.csv``: per hole in drilling order and model,
  the model's log-likelihood of the hole's observations, a uniform reference's and the null's,
  the log support ratios against both and their sums over the holes so far
  (``deposit_check.reference_check``); ``tables/fences.csv`` and
  ``tables/readings_by_hole.csv``: the core pXRF fences and the readings judged against them;
  with a deposit-hypotheses run, ``tables/body_crossings.csv``: every stretch of a hole inside a
  body, from and to along the hole, read through the body's own cells or, for a body that
  records none, through the prism of its footprint between its top and base; with historical
  holes, ``tables/historical_holes.csv``: every historical hole, whether it was tested and if
  not why, and where and by which specification it was placed. Every hole's rows and features
  carry its ``campaign``, ``historical`` or ``recent``. Where each body was checked on its own
  stretch (``body_stretch``, off by default), ``tables/body_stretches.csv``: the stretches of
  each hole that could lie inside each body it crosses and those that could lie inside none,
  with the allowance each was read with; the verdict tables' ``support`` and ``support_m``:
  the stretch each row was read on (``in body``, ``outside bodies`` for a body's prediction
  set against the hole's control, or ``whole hole``); ``tables/body_contrast.csv``: each body's
  prediction on its stretch against the same on the control;
- ``<stem>.xlsx``, ``<stem>_Summary.md``, ``<stem>_Facts.json``, ``<stem>_Sources.csv``,
  ``<stem>.qgz`` and ``<stem>_Index.json``.

The deposit types are presented as the deposit-hypotheses package presents them: by weighted support
ratio against barren ground and relative weight, never as a probability of discovery.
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
from mining_pipeline.core.datasets.renamed_keys import current_columns, read_record, read_table
from mining_pipeline.core.datasets.run_folders import run_folder
from mining_pipeline.core.drilling.deposit_check import REFERENCES
from mining_pipeline.products import color_ramps, package_outputs, sheet_package
from mining_pipeline.products.deposit_hypotheses import factor_text
from mining_pipeline.strict_json import finite_or_none

__all__ = ["FOLDER", "QUALIFICATION", "CheckRun", "read_results", "write_check"]

FOLDER = package_outputs.FOLDER
QUALIFICATION = (
    "A test of the deposit catalogue's drafted likelihoods against the drilled holes: each hole's "
    "logged rock, magnetite, sulphides and alteration and its core pXRF are read as the "
    "catalogue's levels and set against what the catalogue predicted. The pXRF is screening "
    "grade, and the elements it cannot measure are left out. Few drilled intervals are "
    "mineralised, so the check mostly catches gross misses; agreement does not confirm the "
    "numbers. The deposit models are reported by their weighted support ratio against barren ground and "
    "their relative weight (the posterior under the catalogue's drafted likelihoods and the "
    "licence's priors, conditional on both), for the owner's review, not probabilities of "
    "discovery."
)
REFERENCE_BASIS = (
    "Each deposit model's log-likelihood of the holes' observations (the kinds and family weights "
    "its weighted support ratios against barren ground are read from, the priors left out) is set against "
    "two references that know no deposit. Neither is ever a prior or a hypothesis, and both score "
    "an observation that allows several levels by the sum of their probabilities. The uniform "
    "reference gives each of a kind's n levels 1/n; it is weak where most holes show one level, "
    "since a model favouring that level beats it however little else it explains. The null, the "
    "structure-free hypothesis of Mern et al. (2024, 'Intelligent prospector v2.0', "
    "arXiv:2410.10610), gives each level its share among the other holes' observations of the "
    "kind (the hole itself left out; an observation allowing m levels counts 1/m to each), the "
    "levels first sharing one count (Perks' prior): (count + 1/n) / (N + 1) with N other holes, "
    "so a level no other hole showed is not impossible and a kind no other hole observed is "
    "scored as uniform. Laplace's one count per level was not used because it weighs as n holes "
    "and, beside a licence's ten or so, pulls the null back towards uniform; that the doubt is "
    "worth one hole is a judgement. A model whose log support ratio against the null, summed over "
    "the holes, is negative explains the holes worse than their histograms do and is falsified "
    "in Mern et al.'s sense."
)
VERDICTS = ("agrees", "partly", "miss")


def _campaigns(collars: pd.DataFrame) -> dict[str, str]:
    """Each hole's campaign: ``historical`` for a historical register's hole, ``recent`` for a
    database run's (every hole of a check that reads no register)."""

    campaign = collars["campaign"] if "campaign" in collars else pd.Series("recent", collars.index)
    return dict(
        zip(collars["hole_id"].astype(str), campaign.fillna("recent").astype(str), strict=True)
    )


def _tables(
    evidence, comparisons, compiled, judged, fences, campaigns, supports=None
) -> dict[str, pd.DataFrame]:
    """The package's tables. ``supports`` gives each comparison's stretch, ``(support,
    metres)`` by ``(hole, prediction kind, prediction)``, where the check read each body on its
    own stretch; the verdict tables then say which stretch each row was read on."""

    model = compiled.model
    holes, rows, observations, rankings = [], [], [], []
    for hole, kind, name, summary, items in comparisons:
        counts = {
            verdict: sum(1 for item in items if item["verdict"] == verdict) for verdict in VERDICTS
        }
        stretch = {}
        if supports is not None:
            support, metres = supports[(hole, kind, name)]
            stretch = {"support": support, "support_m": metres}
        holes.append(
            {
                "hole_id": hole,
                "campaign": campaigns.get(hole, "recent"),
                "prediction_kind": kind,
                "prediction": name,
                **stretch,
                **{key: value for key, value in summary.items() if not isinstance(value, Mapping)},
                **{f"{verdict}_kinds": count for verdict, count in counts.items()},
            }
        )
        rows += [
            {"hole_id": hole, "prediction_kind": kind, "prediction": name, **stretch, **item}
            for item in items
        ]
        if kind == "licence priors":
            rankings += [
                {
                    "hole_id": hole,
                    "model": key,
                    "label": model.hypotheses[key]["label"],
                    "prior": model.priors[key],
                    "support_ratio_vs_barren": summary["hole_support_ratios"][key],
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
                    "status": observation.status,
                    "levels": " or ".join(observation.levels or ()),
                    "reason": observation.reason,
                    "measure": json.dumps(
                        finite_or_none(observation.measure), ensure_ascii=False, allow_nan=False
                    ),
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


#: The columns of ``body_contrast``: per hole, body and kind of evidence, what the stretch that
#: could lie inside the body showed and the chance the body's prediction gave it, the same for
#: the hole's out-of-body control, and the log of the ratio of the two chances.
CONTRAST_COLUMNS = (
    "hole_id",
    "prediction",
    "evidence",
    "observed_in_body",
    "p_observed_in_body",
    "observed_outside_bodies",
    "p_observed_outside_bodies",
    "log_ratio_in_body_to_outside",
)


def _contrast(rows: pd.DataFrame) -> pd.DataFrame:
    """Each body's prediction on the stretch that could lie inside it against the same
    prediction on the hole's out-of-body control (:data:`CONTRAST_COLUMNS`). A kind one side
    did not observe is blank there, and its ratio with it. A positive ratio says the prediction
    fits what the body's stretch showed better than what the rest of the hole showed."""

    from mining_pipeline.core.drilling.deposit_check import BODY_CONTROL

    keys = ["hole_id", "prediction", "evidence"]
    columns = [*keys, "observed", "p_observed"]
    inside = rows[rows["prediction_kind"] == "body"][columns]
    outside = rows[rows["prediction_kind"] == BODY_CONTROL][columns]
    found = inside.merge(outside, on=keys, how="outer", suffixes=("_in_body", "_outside_bodies"))
    with np.errstate(divide="ignore", invalid="ignore"):
        found["log_ratio_in_body_to_outside"] = np.log(
            found["p_observed_in_body"].astype(float)
            / found["p_observed_outside_bodies"].astype(float)
        )
    return found[list(CONTRAST_COLUMNS)].reset_index(drop=True)


def _stretch_lines(record: Mapping[str, Any] | None, contrast: pd.DataFrame | None) -> list[str]:
    if record is None or contrast is None:
        return []
    allowance = record["allowance"]
    lines = [
        "",
        "## Each body on its own stretch",
        "",
        f"Each body is checked on its own stretch and against the rest of the hole: "
        f"{record['basis']} (coverage factor {allowance['coverage_factor']:g}, body position "
        f"{allowance['body_position_sd_cells']:g} cells, unsurveyed spread "
        f"{allowance['sd_azimuth_deg_per_100m']:g} degrees of azimuth and "
        f"{allowance['sd_dip_deg_per_100m']:g} of dip per 100 m). Rows marked in body read the "
        "stretch, rows marked outside bodies the hole's control; a body whose stretch shows "
        "what its prediction expects no better than the control does is not told apart from "
        "the ground around it.",
        "",
    ]

    def shown(value) -> str:
        return value if isinstance(value, str) else "not observed"

    for row in contrast.to_dict("records"):
        ratio = float(row["log_ratio_in_body_to_outside"])
        lines.append(
            f"- {row['hole_id']}, {row['evidence']} against {row['prediction']}: "
            f"{shown(row['observed_in_body'])} in the body's stretch, "
            f"{shown(row['observed_outside_bodies'])} outside every body"
            + (f"; log ratio {ratio:.2f}" if math.isfinite(ratio) else "")
            + "."
        )
    return lines


def _against_references(table: pd.DataFrame) -> dict[str, dict[str, Any]]:
    """Each model's sums over every hole of ``models_vs_references``, and per reference the
    holes it reads below it and whether it is still below after the last."""

    if table.empty:
        return {}
    below = table.groupby("model", sort=False)[[f"below_{name}" for name in REFERENCES]].sum()
    last = table[table["order"] == table["order"].max()]
    return {
        str(row["model"]): {
            "label": row["label"],
            "log_likelihood": row["cumulative_log_likelihood"],
            **{
                name: {
                    "log_likelihood": row[f"cumulative_{name}_log_likelihood"],
                    "log_support_ratio": row[f"cumulative_log_support_ratio_vs_{name}"],
                    "holes_below": int(below.loc[row["model"], f"below_{name}"]),
                    "falsified": bool(row[f"cumulative_below_{name}"]),
                }
                for name in REFERENCES
            },
        }
        for row in last.to_dict("records")
    }


def _falsified(models: Mapping[str, Mapping[str, Any]]) -> dict[str, list[str]]:
    return {
        name: [key for key, item in models.items() if item[name]["falsified"]]
        for name in REFERENCES
    }


def _reference_lines(table: pd.DataFrame, models: Mapping[str, Mapping[str, Any]], order_basis):
    lines = ["", "## The deposit models against a uniform reference and the null", ""]
    lines.append(REFERENCE_BASIS)
    if not models:
        return [*lines, "", "No hole was read."]
    order = list(dict.fromkeys(table["hole_id"].astype(str)))
    tested = table.loc[table["observed_kinds"] > 0, "hole_id"].nunique()
    lines += [
        "",
        f"Order of the holes ({order_basis}): {', '.join(order)}; {tested} of {len(order)} show "
        "a kind of evidence the models score.",
        "",
        "| Model | Uniform: log support ratio, all holes (nats) | Uniform: holes below | "
        "Uniform: falsified | Null: log support ratio, all holes (nats) | Null: holes below | "
        "Null: falsified |",
        "|---|---|---|---|---|---|---|",
    ]
    for item in sorted(
        models.values(), key=lambda item: item["null"]["log_support_ratio"], reverse=True
    ):
        cells = [
            f"{item[name]['log_support_ratio']:+.2f} | {item[name]['holes_below']} of {tested} | "
            f"{'yes' if item[name]['falsified'] else 'no'}"
            for name in REFERENCES
        ]
        lines.append(f"| {item['label']} | {' | '.join(cells)} |")
    falsified = _falsified(models)
    labels = {key: item["label"] for key, item in models.items()}
    lines += [
        "",
        f"Falsified against the null, in Mern et al.'s sense: "
        f"{', '.join(labels[key] for key in falsified['null'])}."
        if falsified["null"]
        else "No model falls below the null over the holes.",
        "",
        f"Below the uniform reference over the holes: "
        f"{', '.join(labels[key] for key in falsified['uniform'])}."
        if falsified["uniform"]
        else "No model falls below the uniform reference over the holes.",
    ]
    return lines


def _counted(frame: pd.DataFrame, keys: list[str]) -> dict[str, int]:
    if frame.empty:
        return {}
    counts = frame.groupby(keys).size().reset_index(name="count")
    return {
        " / ".join(str(row[key]) for key in keys): int(row["count"])
        for row in counts.to_dict("records")
    }


def _layers(
    collars: pd.DataFrame,
    verdicts: pd.DataFrame,
    labels: Mapping[str, str],
    barren: str,
    epsg: int,
):
    """The collars in the colour of the model each hole favours (``color_ramps.deposit_colour``)
    and the traces in their campaign's hole colour (``color_ramps.hole_colour``)."""

    import geopandas as gpd
    import shapely

    from mining_pipeline.core.drilling.trajectories import trace_points
    from mining_pipeline.products.drill_style import campaign_qml
    from mining_pipeline.products.qgis_project import (
        categorized_qml,
        line_symbol,
        point_symbol,
        qgis_rgba,
    )

    own = {
        str(row["hole_id"]): row
        for row in verdicts[verdicts["prediction_kind"] == "licence priors"].to_dict("records")
    }
    rows, points, lines = [], [], []
    columns = ["easting", "northing", "elevation_m", "azimuth_deg", "dip_deg", "length_m"]
    campaigns = _campaigns(collars)
    for hole, (east, north, elevation, azimuth, dip, length) in zip(
        collars["hole_id"].astype(str), collars[columns].to_numpy(float), strict=True
    ):
        item = own.get(hole, {})
        rows.append(
            {
                "hole_id": hole,
                "campaign": campaigns[hole],
                "hole_top": item.get("hole_top"),
                "hole_top_support_ratio": item.get("hole_top_support_ratio"),
                "type_verdict": item.get("type_verdict"),
                "observed_kinds": item.get("observed_kinds", 0),
                "miss_kinds": item.get("miss_kinds", 0),
            }
        )
        path = trace_points((east, north, elevation), azimuth, dip, [0.0, length])
        points.append(shapely.Point(east, north))
        lines.append(shapely.LineString(path[:, :2]))
    style = categorized_qml(
        "hole_top",
        [
            (
                key,
                label,
                point_symbol(qgis_rgba(color_ramps.deposit_colour(key, barren=key == barren)), 3.0),
            )
            for key, label in labels.items()
        ],
        geometry_type=0,
    )
    trace_style = campaign_qml("campaign", lambda colour: line_symbol(colour, 0.5), geometry_type=1)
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
                {
                    "hole_id": [row["hole_id"] for row in rows],
                    "campaign": [row["campaign"] for row in rows],
                },
                geometry=lines,
                crs=crs,
            ),
            title="Hole traces",
            group="Deposit check",
            style=trace_style,
        ),
    ]


def _barren_line(compiled) -> str:
    record = compiled.barren_rows
    if not record:
        return "Barren ground scores the logged host rock and bands by the catalogue's rows."
    return (
        "Barren ground scores the logged host rock and bands by the licence's own mapped shares, "
        f"as the deposit-hypotheses run scored them ({record['source']}, with "
        f"{100 * record['generic_share']:g} % of the catalogue's row)."
    )


def _historical_lines(historical: Mapping[str, Any] | None) -> list[str]:
    if not historical:
        return []
    lines = ["", "## Historical holes", "", historical["basis"], ""]
    counts = historical["holes"]
    lines.append("; ".join(f"{status}: {count}" for status, count in counts.items() if count) + ".")
    if historical["not_tested"]:
        lines += ["", "Not tested:", ""]
        lines += [f"- {hole}: {why}." for hole, why in historical["not_tested"].items()]
    return lines


def _summary(
    project, compiled, tables, judged, runs, reference_lines, historical=None, stretch_lines=()
) -> str:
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
        f"{'Core pXRF and historical assays' if historical else 'Core pXRF'}: {judged_count} "
        f"readings judged against their population's fence, {above} above it.",
        "",
        _barren_line(compiled),
        "",
        "## What each hole's own evidence favours",
        "",
        "The favoured model is the one the hole's own evidence is likeliest under; its support "
        "ratio is against barren ground, and its relative weight is under the licence's "
        "priors and the drafted likelihoods, not a probability of discovery.",
        "",
        "| Hole | Campaign | Observed kinds | Favoured model | Weighted support ratio against barren ground | "
        "Relative weight (licence priors) |",
        "|---|---|---|---|---|---|",
    ]
    rankings = tables["hole_rankings"]
    for hole, group in rankings.groupby("hole_id", sort=False) if len(rankings) else []:
        top = group.sort_values("support_ratio_vs_barren", ascending=False).iloc[0]
        own = verdicts[
            (verdicts["hole_id"] == hole) & (verdicts["prediction_kind"] == "licence priors")
        ].iloc[0]
        lines.append(
            f"| {hole} | {own['campaign']} | {own['observed_kinds']} | {top['label']} | "
            f"{factor_text(top['support_ratio_vs_barren'])} | {top['relative_weight']:.2f} |"
        )
    lines += _historical_lines(historical)
    lines += ["", "## Predictions against the holes", ""]
    for row in verdicts.itertuples():
        label = model.hypotheses[row.predicted_top]["label"]
        read_on = f" ({row.support}, {row.support_m:.0f} m)" if "support" in verdicts else ""
        lines.append(
            f"- {row.hole_id} against {row.prediction}{read_on}: predicted {label} "
            f"(relative weight {row.predicted_weight:.2f}); {row.type_verdict} (the best other "
            f"model, {row.best_alternative}, explains the hole {row.alternative_ratio:.2g} "
            f"times as well, its support ratio against the predicted type); "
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
    lines += list(stretch_lines)
    lines += reference_lines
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
    references: pd.DataFrame,
    order_basis: str,
    fences: pd.DataFrame,
    judged: pd.DataFrame,
    runs: Mapping[str, str | None],
    provenance: tuple[Sequence[Any], Sequence[Any]],
    crossings: pd.DataFrame | None = None,
    crossing: Mapping[str, Any] | None = None,
    historical: tuple[Mapping[str, Any], pd.DataFrame] | None = None,
    stretches: tuple[pd.DataFrame, Mapping[Any, tuple[str, float]], Mapping[str, Any]]
    | None = None,
) -> dict[str, Any]:
    """Write every output of the check to ``output/package`` and return the facts.

    ``references`` is ``deposit_check.reference_check``'s table over the holes in the order
    ``order_basis`` states. With a deposit-hypotheses run, ``crossings`` is every stretch of a
    hole inside one of its bodies (``crossings.body_crossings``), tabled as
    ``body_crossings``, and ``crossing`` how the bodies were read, in the facts. With historical
    holes, ``historical`` is their record (``HistoricalRead.record``), in the facts, and their
    table (``HistoricalRead.holes``), tabled as ``historical_holes``; every hole carries its
    ``campaign`` (``collars``' column, ``recent`` where it has none). Where each body was
    checked on its own stretch (``settings.body_stretch``), ``stretches`` is the stretches read
    (``crossings.body_windows``), tabled as ``body_stretches``, each comparison's stretch by
    hole, prediction kind and prediction, which the verdict tables carry as ``support`` and
    ``support_m``, and the record of how they were read, in the facts; ``body_contrast`` sets
    each body's prediction on its stretch against the same on the hole's control."""

    from mining_pipeline.products.workbooks import write_workbook
    from mining_pipeline.strict_json import write_json

    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{sheet_package.safe_name(project, 'Licence')}_Deposit_Check"
    labels = {key: item["label"] for key, item in compiled.model.hypotheses.items()}
    windows, supports, stretched = stretches if stretches is not None else (None, None, None)
    tables = _tables(evidence, comparisons, compiled, judged, fences, _campaigns(collars), supports)
    tables["models_vs_references"] = references
    if crossings is not None:
        tables["body_crossings"] = crossings
    contrast = None
    if windows is not None:
        tables["body_stretches"] = windows
        contrast = tables["body_contrast"] = _contrast(tables["evidence_verdicts"])
    record = historical[0] if historical is not None else None
    if historical is not None:
        tables["historical_holes"] = historical[1]
    against = _against_references(references)
    falsified = _falsified(against)
    found, files = provenance
    package_outputs.write_outputs(
        folder,
        stem,
        title=f"{project}: deposit models against the drilled holes",
        epsg=epsg,
        layers=_layers(collars, tables["hole_verdicts"], labels, compiled.barren, epsg),
        tables=[package_outputs.Table(name, frame) for name, frame in tables.items()],
        files=files,
    )
    write_workbook(folder / f"{stem}.xlsx", tables)
    atomic_bytes(
        folder / f"{stem}_Summary.md",
        _summary(
            project,
            compiled,
            tables,
            judged,
            runs,
            _reference_lines(references, against, order_basis),
            record,
            _stretch_lines(stretched, contrast),
        ).encode("utf-8"),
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
            "barren_from_map": compiled.barren_rows,
        },
        "runs": dict(runs),
        **({"historical": dict(record)} if record is not None else {}),
        "settings": settings.model_dump(mode="json"),
        "holes": {
            hole: {
                "observations": {
                    name: item.record() for name, item in hole_evidence.observations.items()
                }
            }
            for hole, hole_evidence in evidence.items()
        },
        "predictions": len(comparisons),
        "verdicts": verdicts,
        **({"body_crossings": dict(crossing)} if crossing is not None else {}),
        **({"body_stretch": dict(stretched)} if stretched is not None else {}),
        "references": {
            "basis": REFERENCE_BASIS,
            "order": list(dict.fromkeys(references["hole_id"].astype(str))),
            "order_basis": order_basis,
            "holes_tested": int(
                references.loc[references["observed_kinds"] > 0, "hole_id"].nunique()
            ),
            "models": against,
            "falsified": falsified,
        },
        "pxrf": {
            "judged_readings": int(judged["anomalous"].notna().sum()) if len(judged) else 0,
            "above_fence": int(np.nansum(judged["anomalous"].astype("float")))
            if len(judged)
            else 0,
        },
        "sources": [getattr(item, "run_id", str(item)) for item in found],
    }
    write_json(folder / f"{stem}_Facts.json", facts)
    package_outputs.write_index(folder, stem, project=project, package="deposit check")
    outputs = sorted(path.relative_to(Path(output)).as_posix() for path in folder.rglob("*"))
    return {
        "predictions": len(comparisons),
        "verdicts": verdicts,
        "falsified": falsified,
        "outputs": [name for name in outputs if "." in name.rsplit("/", 1)[-1]],
    }


@dataclass(frozen=True)
class CheckRun:
    """A finished ``drilling.deposit-check`` run as its package wrote it: each hole's verdicts
    against each prediction (``verdicts``, ``hole_verdicts.csv``), each hole and model against
    the uniform reference and the null (``references``, ``models_vs_references.csv``; empty for
    a run written before it), each hole's straight trace in plan from its collar to its drilled
    length (``traces``, the GeoPackage's layer; empty where the run checked no hole), and its
    facts."""

    folder: Path
    run_id: str
    facts: dict[str, Any]
    verdicts: pd.DataFrame
    references: pd.DataFrame
    traces: Any = None

    @property
    def hypotheses_run(self) -> str | None:
        """The deposit-hypotheses run whose predictions the holes were checked against, if any."""

        return (self.facts.get("runs") or {}).get("hypotheses_run")

    @property
    def database_run(self) -> str | None:
        """The drillhole database run whose holes were checked."""

        return (self.facts.get("runs") or {}).get("database_run")

    def table(self, name: str) -> pd.DataFrame:
        """One of the package's tables (``tables/<name>.csv``), empty where the run wrote none."""

        path = self.folder / FOLDER / "tables" / f"{name}.csv"
        return pd.read_csv(path) if path.is_file() else pd.DataFrame()

    def check_licence(self, compiled) -> None:
        """Refuse a licence file ``compiled`` that is not the one the check scored with: another
        catalogue version, or other models or priors."""

        recorded = {
            str(key): float(value)
            for key, value in ((self.facts.get("licence") or {}).get("priors") or {}).items()
        }
        declared = {str(key): float(value) for key, value in compiled.model.priors.items()}
        version = (self.facts.get("catalogue") or {}).get("version")
        if (
            version != compiled.catalogue.version
            or set(recorded) != set(declared)
            or any(not math.isclose(recorded[key], declared[key], abs_tol=1e-9) for key in declared)
        ):
            raise ValueError(
                f"{self.run_id} was scored with catalogue {version} and other priors than "
                f"{compiled.paths.get('licence')} (catalogue {compiled.catalogue.version}): read "
                "the check with the licence file it was scored with"
            )

    @property
    def historical_not_tested(self) -> dict[str, str]:
        """Each historical hole the check could not test, with why (none for a check that read
        no historical register)."""

        return dict((self.facts.get("historical") or {}).get("not_tested") or {})

    def campaigns(self) -> dict[str, str]:
        """Each checked hole's campaign, ``historical`` or ``recent`` (``recent`` for every hole
        of a run written before it recorded one)."""

        verdicts = self.verdicts
        if not len(verdicts):
            return {}
        campaign = (
            verdicts["campaign"].fillna("recent").astype(str)
            if "campaign" in verdicts
            else pd.Series("recent", index=verdicts.index)
        )
        return dict(zip(verdicts["hole_id"].astype(str), campaign, strict=True))

    def observations(self, hole: str) -> dict[str, Any]:
        """What the check scored in ``hole``: each kind of evidence the hole showed, read back
        exactly as the check recorded it (``evidence_contract.Observation.from_record``: its
        levels, support, source and reliability), so the hole can be scored again by the
        catalogue under other numbers. A kind it did not show, or set aside, is left out. A run
        written before 9 December 2026 recorded only the levels of each kind it showed, each read
        as a declared observation."""

        from mining_pipeline.core.interpretation.evidence_contract import (
            Observation,
        )

        held = (self.facts.get("holes") or {}).get(hole)
        if held is None:
            raise ValueError(f"{self.run_id} records no observations of the hole {hole}")
        if "observations" not in held:
            return {
                str(name): Observation(
                    tuple(str(level) for level in levels), f"read in {hole} by {self.run_id}"
                )
                for name, levels in (held.get("observed") or {}).items()
            }
        found = {
            str(name): Observation.from_record(item) for name, item in held["observations"].items()
        }
        return {name: item for name, item in found.items() if item.scored}

    def falsified(self, reference: str = "null") -> dict[str, bool]:
        """Whether the holes falsify each model against ``reference`` over every hole."""

        models = (self.facts.get("references") or {}).get("models") or {}
        return {
            key: bool((item.get(reference) or {}).get("falsified")) for key, item in models.items()
        }


def read_results(folder: Path) -> CheckRun:
    """The run in ``folder`` (its scientific folder), read back from its package."""

    folder, run_id = run_folder(Path(folder), "drilling.deposit-check", "Operation_Facts.json")
    package = folder / FOLDER
    facts_files = sorted(package.glob("*_Deposit_Check_Facts.json"))
    if len(facts_files) != 1:
        raise ValueError(f"{package} holds {len(facts_files)} deposit-check facts files, not 1")
    import geopandas as gpd

    from mining_pipeline.core.spatial import vector_io

    references = package / "tables" / "models_vs_references.csv"
    gpkg = package / facts_files[0].name.replace("_Facts.json", ".gpkg")
    traces = (
        current_columns(gpd.read_file(gpkg, layer="traces"))
        if gpkg.is_file() and "traces" in vector_io.layer_names(gpkg)
        else gpd.GeoDataFrame({"hole_id": []}, geometry=[])  # ty: ignore[no-matching-overload]
    )
    return CheckRun(
        folder=folder,
        run_id=run_id,
        facts=read_record(facts_files[0]),
        verdicts=read_table(package / "tables" / "hole_verdicts.csv"),
        references=read_table(references) if references.is_file() else pd.DataFrame(),
        traces=traces,
    )
