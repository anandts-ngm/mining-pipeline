"""The outputs of ``interpretation.deposit-hypotheses``: the ranked deposit models of every area
and body, what each showed and what each model expected of it.

Written to ``package/`` beside the operation's records, the way every package writes
(``package_outputs``):

- ``<stem>.gpkg``: the areas and the bodies' plan footprints, each with its top two models, their
  weighted support ratios against barren ground and their relative weights, and its leading deposit model,
  styled by the top model; each body also with its dimensions (:func:`dimension_table`);
- ``tables/area_rankings.csv`` and ``tables/body_rankings.csv``: every model of every target with
  its rank, prior, weighted support ratio against barren ground and relative weight;
  ``tables/evidence_observed.csv``: every kind of evidence of every target, the levels observed
  or why none was, the levels a body was drawn as, and the level each model expects;
  ``tables/contributions.csv``: each observation's likelihood under each model, raised to its
  weight (one over the observed members of its family, one elsewhere), its ratio to the mean
  over the models and to barren ground's, with the basis of the row it came from;
  ``tables/body_dimensions.csv``: every body's depth below ground and size, measured on its own
  cells (``core.interpretation.body_dimensions``), with its area, rank and leading deposit model;
- ``<stem>.xlsx``: the same tables in one workbook, with a sheet saying what each dimension is;
- ``<stem>_Body_Cells.parquet``: each body's own cells (``target``, cell centre ``easting``,
  ``northing``, ``elevation_m``, ``cell_m`` and ``depth_m`` below the model's ground), the body
  inventory's cells the run scored, which ``drilling.deposit-check`` reads a hole against;
- ``<stem>_Body_Variant_Cells.parquet``: each 3-D body's cells in each of its inventory variants
  (``body_inventory.VARIANT_CELL_COLUMNS``: the variant, its family, whether the body is present
  there and whether the variant tests anything, and the cells of the region matched to the body,
  one row with no cell where it is absent), which the drill calculation's deposit-body holes are
  measured against (audit finding GEO-04); a record that nothing scored reads. A run written
  before 15 December 2026 has none;
- ``<stem>_Summary.md``: a short reading of each area, and the dimensions of the glowing bodies;
- ``<stem>_Facts.json``, ``<stem>_Sources.csv``, ``<stem>.qgz`` and ``<stem>_Index.json``.

A model is presented by its weighted support ratio against barren ground and its rank. The posterior is
shown only as a relative weight, because a line such as "barren rock unit 3 %" reads as a 97 %
chance of a deposit, when it is a weight under drafted likelihoods and priors. Nothing here
computes a scientific quantity: the levels, support ratios and weights are the workflow's.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.renamed_keys import current_columns, read_record, read_table
from mining_pipeline.core.datasets.run_folders import run_folder
from mining_pipeline.core.interpretation import body_dimensions
from mining_pipeline.core.interpretation.deposit_bands import (
    GLOWING_BANDS,
    band_bounds,
    evidence_band,
    factor_text,
    glow_band,
    ranked_bodies,
)
from mining_pipeline.products import color_ramps, package_outputs, sheet_package

if TYPE_CHECKING:
    from mining_pipeline.core.interpretation.inventory_volumes import BodySupport
from mining_pipeline.strict_json import finite_or_none

__all__ = [
    "DIMENSION_COLUMNS",
    "DIMENSION_NOTES",
    "FOLDER",
    "QUALIFICATION",
    "HypothesesRun",
    "dimension_table",
    "factor_text",
    "model_style",
    "observation_from_row",
    "read_results",
    "write_results",
]

FOLDER = package_outputs.FOLDER
QUALIFICATION = (
    "Each model is reported by its weighted support ratio against barren ground (how many times likelier "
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
#: its weighted support ratio against barren ground.
WEIGHT = "relative_weight"
SUPPORT_RATIO = "support_ratio_vs_barren"
#: The file beside the package's GeoPackage holding each body's own cells, after its stem. A run
#: written before 2 December 2026 has no ``depth_m``, and one before 20 November 2026 no file.
BODY_CELLS = "_Body_Cells.parquet"
BODY_CELL_COLUMNS = ("target", "easting", "northing", "elevation_m", "cell_m", "depth_m")
#: The file of each body's cells in each of its variants, after the package's stem.
BODY_VARIANT_CELLS = "_Body_Variant_Cells.parquet"
#: The dimensions of a body (``body_dimensions.BodyDimensions``) its ``bodies`` layer carries.
LAYER_DIMENSIONS = (
    "measured_on",
    "cells",
    "cell_m",
    "volume_m3",
    "vertical_extent_m",
    "mean_vertical_thickness_m",
    "plan_area_m2",
    "plan_length_m",
    "plan_width_m",
    "long_axis_bearing_deg",
)
#: The columns of ``tables/body_dimensions.csv``: one row per body.
DIMENSION_COLUMNS = (
    "target",
    "body",
    "area",
    "area_rank",
    "area_ranked",
    "leading_deposit_model",
    "leading_label",
    "leading_support_ratio",
    "evidence",
    "barren_ranked_first",
    "method",
    "model",
    "level",
    "peak",
    "unit",
    "measured_on",
    "cells",
    "cell_m",
    "volume_m3",
    "depth_to_top_m",
    "depth_to_base_m",
    "vertical_extent_m",
    "mean_vertical_thickness_m",
    "plan_area_m2",
    "plan_length_m",
    "plan_width_m",
    "long_axis_bearing_deg",
    "depth_basis",
    "dimensions",
)
#: The dimensions table in the package folder, written by every run since 2 December 2026.
DIMENSIONS_TABLE = "tables/body_dimensions.csv"
#: Where :meth:`HypothesesRun.dimensions` took the bodies' dimensions from, as its frame's
#: ``attrs["basis"]`` records it: the table the run sealed, or, for a run that sealed none,
#: measured again on what the run recorded.
DIMENSIONS_SEALED = "sealed"
DIMENSIONS_MEASURED = "measured again"
#: What each column of the dimensions table is, as the workbook's notes sheet says it.
DIMENSION_NOTES = (
    ("reading", body_dimensions.ANOMALY_STATEMENT),
    (
        "area_rank",
        "the body's rank among the bodies of its area, by its leading deposit model's weighted "
        "support ratio against barren ground, as the 3-D view and the drill calculation rank it",
    ),
    (
        "evidence",
        "barren where the run ranks barren ground first, else the band of the leading "
        "model's support ratio, in the categories Kass and Raftery (1995) give for a Bayes factor, "
        "a convention here since this ratio is not one: weak below {weak_below}, positive from "
        "{positive_from}, strong from {strong_from}, very strong from {very_strong_from}; a body "
        "glows in the 3-D view from {positive_from}".format_map(band_bounds()),
    ),
    (
        "level, peak, unit",
        "the model value the body inventory cut the body at, and the highest "
        "value in its cells, in the model's unit; empty for a run written before 2 December 2026",
    ),
    (
        "measured_on",
        f"'{body_dimensions.CELLS}': the body's own cells; "
        f"'{body_dimensions.FOOTPRINT}': {body_dimensions.PRISM_BASIS}",
    ),
    (
        "cells, cell_m, volume_m3",
        "the body's cells, their size, and their count times a cell's volume",
    ),
    (
        "depth_to_top_m, depth_to_base_m",
        "the shallowest top face and the deepest base face of "
        "its cells below the model's ground over each (depth_basis says how they were read)",
    ),
    ("vertical_extent_m", "its height, from its highest top face to its lowest base face"),
    (
        "mean_vertical_thickness_m",
        "its volume over its plan area: the mean vertical distance through it over its footprint",
    ),
    (
        "plan_length_m, plan_width_m",
        "the extent of its footprint (the squares of the columns it occupies) along the "
        "principal axes of the columns' centres, each column counting once",
    ),
    (
        "long_axis_bearing_deg",
        "the bearing of the first axis, clockwise from grid north, 0 to "
        f"180; empty where the footprint is less than {body_dimensions.MIN_STRIKE_ELONGATION:g} "
        "times longer than wide, too round to have a long axis",
    ),
)
#: The fields of the GeoPackage's ``areas`` and ``bodies`` layers, beside their geometry.
LAYER_FIELDS = {
    "area": (
        "target",
        "area",
        "top_model",
        "top_label",
        "top_support_ratio",
        "top_weight",
        "second_model",
        "second_support_ratio",
        "second_weight",
        "leading_deposit_model",
        "leading_support_ratio",
        "leading_tied_with",
        "prior_only",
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
    "level",
    "peak",
    "unit",
    *LAYER_DIMENSIONS,
)


#: How the evidence tables join an observation's levels, and its sources and readings, in one
#: cell; :meth:`HypothesesRun.observations` splits them again.
OR = " or "
SEPARATOR = "; "


def _levels(levels) -> str:
    return OR.join(levels) if levels else ""


def _leading(compiled, scored) -> str | None:
    """The highest-ranked model other than barren ground."""

    return next((key for key in scored["ranked"] if key != compiled.barren), None)


def _preference(compiled, scored) -> dict[str, Any]:
    """The leading deposit model with the deposit models tied with it and whether the ranking
    is the priors' alone (``deposit_hypotheses.deposit_preference``), as the records write it."""

    from mining_pipeline.core.interpretation.deposit_hypotheses import deposit_preference

    found = deposit_preference(scored, compiled.barren)
    return {"leading_tied_with": OR.join(found["tied_with"]), "prior_only": found["prior_only"]}


def _preference_words(compiled, scored) -> str:
    """What the leading deposit model does not mean where the evidence prefers none: tied with
    others, or no observation scored."""

    found = _preference(compiled, scored)
    words = []
    if found["leading_tied_with"]:
        tied = [
            compiled.model.hypotheses[key]["label"] for key in found["leading_tied_with"].split(OR)
        ]
        words.append(
            f"Tied with {', '.join(tied)}: the evidence prefers none of them, and the one named "
            "first is first only in the catalogue's order."
        )
    if found["prior_only"]:
        words.append(
            "No observation was scored here, so every support ratio is 1 and the ranking is the "
            "priors' alone: untested, not a preference."
        )
    return " ".join(words)


def evidence_columns(
    name: str, item, observations, scored, dependence: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """What an observation rests on and how it was weighed, as the evidence tables write it: its
    dependency group (``evidence_contract.dependency_group``, under the groups ``dependence``
    the scoring applied, ``CompiledHypotheses.dependence``) and its share of it
    (``group_share``), its support's count, unit, covered share and weight, its reliability and
    why, its runs, the readings the models it was read from were fitted to (``readings``, by
    which the acquisition group knows two kinds of one acquisition), which representation of
    its readings was scored and which was not (:func:`representation_columns`), and the power
    its likelihood was raised to (``weight``; empty where it was not scored)."""

    from mining_pipeline.core.interpretation.evidence_contract import (
        dependency_group,
    )

    support = item.support
    contribution = (scored.get("contributions") or {}).get(name) if item.scored else None
    return {
        "group": dependency_group(name, observations, dependence) if item.observed else None,
        "group_share": (scored.get("group_shares") or {}).get(name),
        "support_count": support.count if support is not None else None,
        "support_unit": support.unit if support is not None else None,
        "covered_share": support.covered_share if support is not None else None,
        "support_weight": support.weight if support is not None else None,
        "support_basis": support.basis if support is not None else None,
        "reliability": item.reliability.value if item.observed else None,
        "reliability_basis": item.reliability.basis if item.observed else None,
        "source": SEPARATOR.join(item.source),
        "readings": SEPARATOR.join(item.readings),
        **representation_columns(item),
        "weight": contribution.get("weight") if contribution else None,
    }


def representation_columns(item) -> dict[str, Any]:
    """Which representation of an observation's readings was scored and which was not
    (``Observation.representation``), so a change in a target's evidence can be traced to the
    model that carries it: each scored model with its kind and its weight in the pooled reading;
    each model whose cells under the target another representation of the same readings owns,
    with its owners and the key of the rule that gave each its places; what those cells alone
    would read; and whether it differs from what was scored. Empty for evidence read from no model cells."""

    found = item.representation or {}

    def models(entries, extra) -> str | None:
        text = "; ".join(
            f"{entry['model']} ({entry['kind']}, {extra(entry)})" for entry in entries or ()
        )
        return text or None

    return {
        "scored_representation": models(
            found.get("scored"), lambda entry: f"weight {entry['weight']:.2f}"
        ),
        "unscored_representation": models(
            found.get("unscored"),
            lambda entry: (
                "owned by "
                + ", ".join(
                    f"{item['model']} by {item['rule']} ({item['cells']} cells)"
                    for item in entry["owned_by"]
                )
            ),
        ),
        "unscored_level": found.get("unscored_level"),
        "representations_disagree": found.get("disagrees"),
    }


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
                    SUPPORT_RATIO: scored["support_ratios"][key],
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
                    "status": item.status,
                    "levels": _levels(item.levels),
                    "drawn_as": _levels(item.given),
                    "reason": item.reason,
                    **evidence_columns(name, item, observations, scored, compiled.dependence),
                    "measure": json.dumps(
                        finite_or_none(item.measure), ensure_ascii=False, allow_nan=False
                    ),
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
                        "group": scored["groups"].get(name),
                        "group_share": scored["group_shares"].get(name),
                        "support_weight": item.support.weight if item.support else None,
                        **representation_columns(item),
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


def _features(compiled, results, kind: str, epsg: int):
    import geopandas as gpd

    model = compiled.model
    rows, geometries = [], []
    for target, observations, scored in results:
        if target.kind != kind:
            continue
        ranked = scored["ranked"]
        weights, factors = scored["probabilities"], scored["support_ratios"]
        second = ranked[1] if len(ranked) > 1 else None
        leading = _leading(compiled, scored)
        row = {
            "target": target.name,
            "area": target.area,
            "top_model": ranked[0],
            "top_label": model.hypotheses[ranked[0]]["label"],
            "top_support_ratio": factors[ranked[0]],
            "top_weight": weights[ranked[0]],
            "second_model": second,
            "second_support_ratio": factors[second] if second else None,
            "second_weight": weights[second] if second else None,
            "leading_deposit_model": leading,
            "leading_support_ratio": factors[leading] if leading else None,
            **_preference(compiled, scored),
            "summary": _ranking_line(compiled, scored),
            "observed": sum(1 for item in observations.values() if item.scored),
            "not_observed": sum(1 for item in observations.values() if not item.scored),
        }
        if kind == "body":
            geometry = target.geometry
            row.update(
                method=geometry.get("method"),
                model=geometry.get("model"),
                depth_from_m=target.depth_from_m,
                depth_to_m=target.depth_to_m,
                shape=geometry.get("shape"),
                level=geometry.get("level"),
                peak=geometry.get("peak"),
                unit=geometry.get("unit"),
            )
        rows.append(row)
        geometries.append(target.footprint)
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.DataFrame(rows, columns=list(LAYER_FIELDS[kind])),
        geometry=geometries,
        crs=f"EPSG:{epsg}",
    )


def model_style(keys: Sequence[str], labels: Mapping[str, str], barren: str) -> str:
    """The QGIS style of a layer of targets by the model its run ranks first (``top_model``),
    each model in its colour (``color_ramps.deposit_colour``), barren ground in grey."""

    from mining_pipeline.products.qgis_project import categorized_qml, polygon_fill, qgis_rgba

    categories = []
    for key in keys:
        colour = color_ramps.deposit_colour(key, barren=key == barren)
        categories.append(
            (key, labels[key], polygon_fill(qgis_rgba(colour, 110 / 255), qgis_rgba(colour), 0.4))
        )
    return categorized_qml("top_model", categories, geometry_type=2)


def _contributions(compiled, scored, key: str | None) -> tuple[list[str], list[str]]:
    """What most favoured ``key`` over barren ground and what most favoured barren ground: each
    observation's factor, whose product over the observations is the model's support ratio."""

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
    """The ranking in one line: each model's rank and weighted support ratio against barren ground."""

    model = compiled.model
    return "; ".join(
        f"{rank}. {model.hypotheses[key]['label']} "
        + (
            "(reference)"
            if key == compiled.barren
            else f"SR {factor_text(scored['support_ratios'][key])}"
        )
        for rank, key in enumerate(scored["ranked"], start=1)
    )


def _ranking_table(compiled, scored) -> list[str]:
    model = compiled.model
    lines = [
        "| Rank | Model | Weighted support ratio against barren ground | Relative weight | Prior |",
        "| ---: | --- | ---: | ---: | ---: |",
    ]
    for rank, key in enumerate(scored["ranked"], start=1):
        factor = (
            "reference (1)"
            if key == compiled.barren
            else factor_text(scored["support_ratios"][key])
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
        f"How to read a ranking: a support ratio above 1 says the target's evidence is that many "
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
            f"Leading deposit model: {leading}, support ratio "
            f"{factor_text(scored['support_ratios'][leading]) if leading else 'none'} against barren "
            "ground." + (f" {words}" if (words := _preference_words(compiled, scored)) else ""),
            f"For it over barren ground: {'; '.join(favour) or 'nothing'}.",
            f"For barren ground over it: {'; '.join(against) or 'nothing'}.",
            "",
            "Observed: "
            + "; ".join(
                f"{name} {_levels(item.levels)}"
                for name, item in observations.items()
                if item.scored
            )
            + ".",
            "Set aside (no reliability): "
            + (
                "; ".join(
                    f"{name} {_levels(item.levels)}"
                    for name, item in observations.items()
                    if item.observed and not item.scored
                )
                or "nothing"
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
    with ``None``. ``body_variant_cells`` holds each body's cells in each of its variants
    (:data:`BODY_VARIANT_CELLS`), ``None`` for a run written before 15 December 2026."""

    folder: Path
    run_id: str
    facts: dict[str, Any]
    rankings: pd.DataFrame
    areas: Any
    bodies: Any
    body_cells: pd.DataFrame | None = None
    body_variant_cells: pd.DataFrame | None = None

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

    def support_ratios(self, target: str, barren: str) -> dict[str, float]:
        """Each model's support ratio against ``barren`` at ``target``: the package's own column,
        or, for a run written before it recorded one, the posterior odds over the prior odds,
        which are the same number."""

        rows = self.rankings[self.rankings["target"] == target]
        models = rows["model"].astype(str).tolist()
        if SUPPORT_RATIO in rows:
            return dict(zip(models, rows[SUPPORT_RATIO].to_numpy(float).tolist(), strict=True))
        weight = dict(zip(models, (rows["posterior"] / rows["prior"]).tolist(), strict=True))
        return {key: value / weight[barren] for key, value in weight.items()}

    def ranking(self, target: str, kind: str, barren: str) -> dict[str, Any]:
        """A target's ranking of the deposit models, as the run recorded it: every model by rank
        with its support ratio against ``barren`` and relative weight, the leading deposit model
        (the first that is not barren ground), the model ranked first and barren ground's
        weight. The 3-D view glows a body and the drill calculation drills it by this ranking."""

        rows = self.rankings[
            (self.rankings["target"] == target) & (self.rankings["kind"] == kind)
        ].sort_values("rank")
        weights = self.posteriors(target, kind)
        factors = self.support_ratios(target, barren)
        models = [
            {
                "rank": int(row["rank"]),
                "model": str(row["model"]),
                "label": str(row["label"]),
                "barren": str(row["model"]) == barren,
                "support_ratio_vs_barren": factors[str(row["model"])],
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

    def dimensions(self) -> pd.DataFrame:
        """Every body's depth below ground and size (:func:`dimension_table`) as the run sealed
        them in its package (:data:`DIMENSIONS_TABLE`), so a package citing the run gives the
        sizes the run's own package gives, whatever has changed since in how a body is measured.

        A run written before 2 December 2026 sealed no table, and its bodies are measured again
        on the cells it recorded: they recorded no depth, so its bodies take the top and base it
        recorded; one written before 20 November 2026 recorded no cells, and its bodies are read
        as the prism of their footprint. The frame's ``attrs["basis"]`` says which it is
        (:data:`DIMENSIONS_SEALED`, :data:`DIMENSIONS_MEASURED`)."""

        sealed = self.folder / FOLDER / DIMENSIONS_TABLE
        if sealed.is_file():
            table = read_table(sealed)
            # A column empty throughout (no body has a level, say) reads back as numbers, but
            # was written from None, which is how dimension_table gives it.
            for name in table.columns[table.isna().all()]:
                table[name] = pd.Series([None] * len(table), index=table.index, dtype=object)
            table.attrs["basis"] = DIMENSIONS_SEALED
            return table
        labels = (
            dict(
                zip(
                    self.rankings["model"].astype(str),
                    self.rankings["label"].astype(str),
                    strict=True,
                )
            )
            if "label" in self.rankings
            else {}
        )
        table = dimension_table(
            self.bodies,
            self.body_cells,
            barren=str(self.facts["licence"]["barren"]),
            labels=labels,
        )
        table.attrs["basis"] = DIMENSIONS_MEASURED
        return table

    def evidence(self) -> pd.DataFrame:
        """Every kind of evidence of every target, observed or why not
        (``tables/evidence_observed.csv``: ``target``, ``kind``, ``evidence``, ``status``, ...)."""

        return pd.read_csv(self.folder / FOLDER / "tables" / "evidence_observed.csv")

    def observations(self, target: str, kind: str = "area") -> dict[str, Any]:
        """What the run observed at ``target`` (of ``kind``, ``area`` or ``body``), as it scored
        it: each kind of evidence's ``evidence_contract.Observation`` (its levels, or none with
        why), so the target can be scored again by ``evidence_contract.score`` under other
        numbers. An area's are read as the facts record them; a body's from its rows of
        ``tables/evidence_observed.csv`` (:func:`observation_from_row`), the facts recording
        none.

        A run whose tables do not record the readings each observation was read from (one
        written before 11 December 2026) is refused for a body where its scoring applied the
        acquisition group, since its electrical group cannot then be told again."""

        from mining_pipeline.core.interpretation.evidence_contract import (
            ACQUISITION,
            Observation,
        )

        if kind == "area":
            found = [item for item in self.facts.get("areas", []) if item.get("name") == target]
            if len(found) != 1 or "observations" not in found[0]:
                raise ValueError(f"{self.run_id} records no observations of the area {target}")
            return {
                str(name): Observation.from_record(item)
                for name, item in found[0]["observations"].items()
            }
        table = self.evidence()
        rows = table[(table["target"] == target) & (table["kind"] == kind)]
        if rows.empty:
            raise ValueError(f"{self.run_id} records no observations of the {kind} {target}")
        if "readings" not in table and ACQUISITION in self.scored_as_dependence():
            raise ValueError(
                f"{self.run_id} applied the acquisition group but its evidence table does not "
                f"record the readings each observation of {target} was read from"
            )
        return {str(row["evidence"]): observation_from_row(row) for row in rows.to_dict("records")}

    def scored_as_dependence(self) -> frozenset[str]:
        """The dependency groups beyond the method of record the run's specification applied
        (its facts' ``evidence_settings``, ``evidence_contract.dependence``); none for a run
        recorded before the settings were."""

        from mining_pipeline.core.interpretation.evidence_contract import dependence

        settings = (self.facts.get("inputs") or {}).get("evidence_settings") or {}
        return dependence(settings)

    @property
    def body_support(self) -> BodySupport:
        """How the run's 3-D bodies stood on their models' support (its facts'
        ``evidence_settings``, ``inventory_volumes.BodySupport``), by which a reader paints its
        bodies again; the method of record for a run recorded before the setting was."""

        from mining_pipeline.core.interpretation.inventory_volumes import (
            BODY_SUPPORTS,
            SUPPORT_OF_RECORD,
        )

        settings = (self.facts.get("inputs") or {}).get("evidence_settings") or {}
        recorded = settings.get("body_support") or SUPPORT_OF_RECORD
        found = next((item for item in BODY_SUPPORTS if item == recorded), None)
        if found is None:
            raise ValueError(f"{self.run_id} records an unknown body support {recorded!r}")
        return found

    def barren_rows(self, compiled):
        """``compiled`` with barren ground scoring the map kinds as this run scored them: by the
        licence's own mapped shares where the run took them from its maps
        (``deposit_models.barren_from_shares``), else by the catalogue's rows. An operation that
        weighs a hole or a reading against this run's targets reads barren ground through it,
        so the two never score barren ground apart."""

        from mining_pipeline.core.interpretation.deposit_models import with_barren_rows

        record = (self.facts.get("licence") or {}).get("barren_from_map")
        return with_barren_rows(compiled, record) if record else compiled

    def scored_as(self, compiled):
        """``compiled`` as this run scored its targets: barren ground's rows as the run took them
        (:meth:`barren_rows`), and the dependency groups its specification applied beyond the
        method of record (its facts' ``evidence_settings``, ``evidence_contract.dependence``; a
        run recorded before the settings applied none). An operation that scores the run's
        observations again, or weighs a hole or a reading against its targets, reads the
        licence through it, so the two never weigh the evidence apart."""

        from dataclasses import replace

        return replace(self.barren_rows(compiled), dependence=self.scored_as_dependence())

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


def observation_from_row(row: Mapping[str, Any]):
    """The ``evidence_contract.Observation`` a row of ``tables/evidence_observed.csv`` records
    (:func:`evidence_columns`), with everything the scorer reads: its levels, the levels it was
    drawn as, its support, reliability, sources and readings. Which representation of its
    readings was scored is a record only, flattened in the table, and is not read back."""

    from mining_pipeline.core.interpretation.evidence_contract import Observation

    def text(name: str) -> str | None:
        value = row.get(name)
        if value is None or (isinstance(value, float) and math.isnan(value)) or value == "":
            return None
        return str(value)

    def number(name: str) -> float | None:
        value = row.get(name)
        return None if value is None or pd.isna(value) else float(value)

    def parts(name: str, separator: str) -> list[str] | None:
        value = text(name)
        return None if value is None else value.split(separator)

    weight = number("support_weight")
    support = (
        None
        if weight is None
        else {
            "count": number("support_count"),
            "unit": text("support_unit") or "",
            "covered_share": number("covered_share"),
            "weight": weight,
            "basis": text("support_basis") or "",
        }
    )
    observed = text("status") != "not observed"
    reliability = (
        {"value": number("reliability"), "basis": text("reliability_basis") or ""}
        if observed
        else None
    )
    return Observation.from_record(
        {
            "levels": parts("levels", OR) if observed else None,
            "drawn_as": parts("drawn_as", OR),
            "reason": text("reason") or "",
            "support": support,
            "source": parts("source", SEPARATOR) or [],
            "reliability": reliability,
            "readings": parts("readings", SEPARATOR) or [],
        }
    )


def read_results(folder: Path) -> HypothesesRun:
    """The run in ``folder`` (its scientific folder), read back from its package."""

    import geopandas as gpd

    from mining_pipeline.core.spatial import vector_io

    folder, run_id = run_folder(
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
        table = read_table(package / "tables" / f"{name}.csv")
        frames.append(table.assign(kind=kind))
    facts = read_record(facts_files[0])
    gpkg = package / f"{stem}.gpkg"
    held = set(vector_io.layer_names(gpkg)) if gpkg.is_file() else set()
    # The package leaves an empty layer out of its GeoPackage, and the whole GeoPackage where
    # every layer is empty, so a run that drew no area or no body is read with an empty layer.
    layers = {
        name: (
            current_columns(gpd.read_file(gpkg, layer=name))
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
    variant_cells = package / f"{stem}{BODY_VARIANT_CELLS}"
    return HypothesesRun(
        folder=folder,
        run_id=run_id,
        facts=facts,
        rankings=pd.concat(frames, ignore_index=True),
        areas=layers["areas"],
        bodies=layers["bodies"],
        body_cells=pd.read_parquet(cells) if cells.is_file() else None,
        body_variant_cells=pd.read_parquet(variant_cells) if variant_cells.is_file() else None,
    )


def _body_cells(results) -> pd.DataFrame:
    """Every body target's own cells, as the body inventory painted them, each with its depth
    below the model's ground where the target carries it (``Target.depths``); a body that carries
    no cells (``Target.points``) has no row."""

    frames = []
    for target, _observations, _scored in results:
        if target.kind != "body" or target.points is None:
            continue
        points = np.asarray(target.points, float).reshape(-1, 3)
        depths = (
            np.full(len(points), np.nan)
            if target.depths is None
            else np.asarray(target.depths, float).reshape(-1)
        )
        frames.append(
            pd.DataFrame(
                {
                    "target": target.name,
                    "easting": points[:, 0],
                    "northing": points[:, 1],
                    "elevation_m": points[:, 2],
                    "cell_m": float(target.cell_m),
                    "depth_m": depths,
                }
            )
        )
    return (
        pd.concat(frames, ignore_index=True)
        if frames
        else pd.DataFrame(columns=list(BODY_CELL_COLUMNS))
    )


def _variant_table(frames: Sequence[pd.DataFrame]) -> pd.DataFrame:
    from mining_pipeline.core.interpretation.body_inventory import VARIANT_CELL_COLUMNS

    found = [frame for frame in frames if len(frame)]
    return (
        pd.concat(found, ignore_index=True)
        if found
        else pd.DataFrame(columns=list(VARIANT_CELL_COLUMNS))
    )


def _measured(row, own: pd.DataFrame | None) -> body_dimensions.BodyDimensions:
    """One body's dimensions: on its own cells (``own``) with their depths below ground where
    they carry them, else the top and base the run recorded; as the prism of its footprint where
    the run recorded no cells."""

    if own is None or not len(own):
        return body_dimensions.of_footprint(row.geometry, row.depth_from_m, row.depth_to_m)
    depths = own["depth_m"] if "depth_m" in own and own["depth_m"].notna().all() else None
    found = body_dimensions.of_cells(
        own[["easting", "northing", "elevation_m"]].to_numpy(float),
        float(own["cell_m"].iloc[0]),
        depths=None if depths is None else depths.to_numpy(float),
    )
    if found.depth_to_top_m is None:
        found = found.with_depths(row.depth_from_m, row.depth_to_m, body_dimensions.DEPTH_RECORDED)
    return found


def _optional(row, name: str):
    value = getattr(row, name, None)
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return None
    return value


def dimension_table(
    bodies, cells: pd.DataFrame | None, *, barren: str, labels: Mapping[str, str]
) -> pd.DataFrame:
    """Every body of a run's ``bodies`` layer with its depth below ground and its size
    (:data:`DIMENSION_COLUMNS`), measured on its own ``cells`` (the run's body cells, ``None``
    for a run that recorded none), beside its area, its rank there, its leading deposit model
    (named by ``labels``) with that model's weighted support ratio against barren ground (``barren``) and
    its band of evidence, and the level and peak value of the model it was drawn from where the
    run recorded them. Lengths are given to the decimetre, areas and volumes to the metre."""

    owned = (
        {str(target): part for target, part in cells.groupby(cells["target"].astype(str))}
        if cells is not None and len(cells)
        else {}
    )
    ranks = ranked_bodies(bodies)
    rows = []
    for row in bodies.itertuples():
        target = str(row.target)
        found = _measured(row, owned.get(target))
        factor = _optional(row, "leading_support_ratio")
        barren_first = str(row.top_model) == barren
        leading = _optional(row, "leading_deposit_model")
        record = found.record()
        for name in ("volume_m3", "plan_area_m2"):
            if record[name] is not None:
                record[name] = round(record[name])
        for name in (
            "depth_to_top_m",
            "depth_to_base_m",
            "vertical_extent_m",
            "mean_vertical_thickness_m",
            "plan_length_m",
            "plan_width_m",
            "long_axis_bearing_deg",
        ):
            if record[name] is not None:
                record[name] = round(record[name], 1)
        rows.append(
            {
                "target": target,
                "body": target.rpartition(" ")[2],
                "area": _optional(row, "area"),
                "area_rank": ranks[target]["rank"],
                "area_ranked": ranks[target]["ranked"],
                "leading_deposit_model": leading,
                "leading_label": labels.get(str(leading)) if leading else None,
                "leading_support_ratio": factor,
                "evidence": evidence_band(factor, barren_first),
                "barren_ranked_first": barren_first,
                "method": _optional(row, "method"),
                "model": _optional(row, "model"),
                "level": _optional(row, "level"),
                "peak": _optional(row, "peak"),
                "unit": _optional(row, "unit"),
                **{key: value for key, value in record.items() if key in DIMENSION_COLUMNS},
                "dimensions": body_dimensions.dimension_words(found),
            }
        )
    return pd.DataFrame(rows, columns=list(DIMENSION_COLUMNS))


def _dimension_lines(table: pd.DataFrame) -> list[str]:
    """The summary's account of the bodies' dimensions: what they are, and those of the bodies
    that glow in the 3-D view, by area and rank."""

    lines = [
        "## Body dimensions",
        "",
        body_dimensions.ANOMALY_STATEMENT,
        "",
        "Each body is measured on its own cells: its top and base depth below the model's "
        "ground, its height, its mean vertical thickness (its volume over its plan area), its "
        "volume, and its plan length, width and long-axis bearing, the extents of its "
        "footprint along the principal axes of its columns. Every body is in "
        "tables/body_dimensions.csv and on the bodies layer; the bodies that glow in the 3-D "
        "view (leading deposit model's support ratio at least 3) are listed here.",
        "",
    ]
    glowing = table[[glow_band(value) in GLOWING_BANDS for value in table["leading_support_ratio"]]]
    if glowing.empty:
        return [*lines, "No body glows.", ""]
    lines += [
        "| Area | Rank | Body | Leading deposit model (support ratio, evidence) | Depth below "
        "ground (m) | Height (m) | Mean vertical thickness (m) | Plan length x width (m) | "
        "Long-axis bearing | Volume (m3) |",
        "| --- | ---: | --- | --- | --- | ---: | ---: | --- | ---: | ---: |",
    ]

    def number(value, spec: str = ",.0f") -> str:
        return "-" if value is None or pd.isna(value) else format(value, spec)

    ordered = glowing.assign(_area=glowing["area"].fillna("")).sort_values(["_area", "area_rank"])
    for row in ordered.to_dict("records"):
        bearing = row["long_axis_bearing_deg"]
        lines.append(
            f"| {row['area'] or 'none'} | {row['area_rank']} of {row['area_ranked']} | "
            f"{row['body']} | {row['leading_label']} ({factor_text(row['leading_support_ratio'])}, "
            f"{row['evidence']}) | {number(row['depth_to_top_m'], '.1f')}-"
            f"{number(row['depth_to_base_m'], '.1f')} | {number(row['vertical_extent_m'])} | "
            f"{number(row['mean_vertical_thickness_m'])} | {number(row['plan_length_m'])} x "
            f"{number(row['plan_width_m'])} | "
            f"{'round' if bearing is None or pd.isna(bearing) else format(bearing, '.0f')} | "
            f"{number(row['volume_m3'])} |"
        )
    return [*lines, ""]


def write_results(
    output: Path,
    *,
    project: str,
    epsg: int,
    compiled,
    results: Sequence[tuple[Any, Mapping[str, Any], Mapping[str, Any]]],
    provenance: tuple[Sequence[Any], Sequence[Any]],
    record: Mapping[str, Any],
    vertical_reference: tuple[str | None, str],
    levels: pd.DataFrame | None = None,
    variant_cells: Sequence[pd.DataFrame] = (),
) -> dict[str, Any]:
    """Write every output of the scored ``results`` (``(target, observations, scored)``) to
    ``output/package`` and return the facts. ``vertical_reference`` is the reference the body
    cells' elevations are heights on, None where it is not known, and its basis, which a
    comparison of two runs' bodies checks (``body_lineage.common_frame``). ``levels`` are the
    levels each surface population's elements were judged at (``deposit_sources.judged_levels``),
    written as ``geochemistry_levels``; ``variant_cells`` each body's cells in its variants
    (``body_inventory.variant_cell_frame``), written beside the bodies' own cells."""

    from mining_pipeline.products.workbooks import write_workbook
    from mining_pipeline.strict_json import write_json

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
    if levels is not None:
        tables["geochemistry_levels"] = levels
    labels = {key: model.hypotheses[key]["label"] for key in model.keys}
    style = model_style(list(model.keys), labels, compiled.barren)
    cells = _body_cells(results)
    frames = {kind: _features(compiled, results, kind, epsg) for kind in ("area", "body")}
    dimensions = dimension_table(frames["body"], cells, barren=compiled.barren, labels=labels)
    tables["body_dimensions"] = dimensions
    for name in LAYER_DIMENSIONS:
        frames["body"][name] = dimensions[name].to_numpy()
    layers = [
        package_outputs.Layer(
            name=name,
            frame=frames[kind],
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
    notes = pd.DataFrame(DIMENSION_NOTES, columns=["column", "meaning"])
    write_workbook(folder / f"{stem}.xlsx", {**tables, "dimension_notes": notes})
    cells.to_parquet(folder / f"{stem}{BODY_CELLS}", index=False)
    _variant_table(variant_cells).to_parquet(folder / f"{stem}{BODY_VARIANT_CELLS}", index=False)
    summary = "\n".join([_summary(project, compiled, results), *_dimension_lines(dimensions)])
    atomic_bytes(folder / f"{stem}_Summary.md", summary.encode("utf-8"))
    measured = {str(row["target"]): row for row in dimensions.to_dict("records")}
    areas: list[dict[str, Any]] = [
        {
            "name": target.name,
            "ranking": [
                {
                    "rank": rank,
                    "model": key,
                    "label": model.hypotheses[key]["label"],
                    "prior": model.priors[key],
                    SUPPORT_RATIO: scored["support_ratios"][key],
                    WEIGHT: scored["probabilities"][key],
                }
                for rank, key in enumerate(scored["ranked"], start=1)
            ],
            "leading_deposit_model": _leading(compiled, scored),
            **_preference(compiled, scored),
            "leading_against_barren": dict(
                zip(
                    ("for", "against"),
                    _contributions(compiled, scored, _leading(compiled, scored)),
                    strict=True,
                )
            ),
            "observations": {name: item.record() for name, item in observations.items()},
        }
        for target, observations, scored in results
        if target.kind == "area"
    ]
    facts = {
        "project": project,
        "epsg": epsg,
        "vertical_reference": vertical_reference[0],
        "vertical_reference_basis": vertical_reference[1],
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
                "leading_support_ratio": scored["support_ratios"].get(_leading(compiled, scored)),
                **_preference(compiled, scored),
                "summary": _ranking_line(compiled, scored),
                "dimensions": {
                    key: value
                    for key, value in measured[target.name].items()
                    if key not in ("target", "body", "area", "method", "model")
                },
            }
            for target, _observations, scored in results
            if target.kind == "body"
        ],
        "body_dimensions": {
            "statement": body_dimensions.ANOMALY_STATEMENT,
            "table": DIMENSIONS_TABLE,
            "measured_on": {
                body_dimensions.CELLS: body_dimensions.DEPTH_FROM_CELLS,
                body_dimensions.FOOTPRINT: body_dimensions.PRISM_BASIS,
            },
        },
        "runs": [getattr(run, "run_id", str(run)) for run in runs],
        "inputs": dict(record),
        "qualification": QUALIFICATION,
    }
    write_json(folder / f"{stem}_Facts.json", facts)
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
