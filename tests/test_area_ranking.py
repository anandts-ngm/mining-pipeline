"""interpretation.area-ranking: every area of the licences ranked by its value before drilling,
read from finished runs, with its deposit models, their divergence from the priors, the evidence
observing it, its drill calculation, its drilled holes and its next hole beside it."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.interpretation import area_ranking as ranking
from mining_pipeline.core.qaqc import Decision
from tests.helpers import deposit_runs
from tests.test_deposit_value import economics_document

ROOT = Path(__file__).resolve().parents[1]
PRIORS = {
    "porphyry_cu_mo": 0.2,
    "polymetallic_vein": 0.15,
    "intrusion_related_gold": 0.15,
    "barren_lithology": 0.5,
}
FIRST, SECOND, UNPROCESSED = "Test licence", "Second licence", "Unprocessed licence"
STEM = "Licence_ranking_Area_Ranking"


# ---- the rule ---------------------------------------------------------------------------------
def test_the_divergence_is_zero_on_the_priors_and_reaches_its_ceiling_on_the_least_likely():
    priors = {"a": 0.5, "b": 0.3, "c": 0.2}
    assert ranking.divergence(priors, priors) == (pytest.approx(0.0), pytest.approx(math.log(5)))
    kl, ceiling = ranking.divergence({"a": 0.0, "b": 0.0, "c": 1.0}, priors)
    assert kl == pytest.approx(ceiling) == pytest.approx(math.log(1 / 0.2))
    moved = {"a": 0.2, "b": 0.3, "c": 0.5}
    expected = sum(w * math.log(w / priors[key]) for key, w in moved.items())
    assert ranking.divergence(moved, priors)[0] == pytest.approx(expected)
    with pytest.raises(ValueError, match="cannot be compared"):
        ranking.divergence({"a": 1.0}, priors)


def test_the_families_are_counted_once_each_in_the_maps_order():
    evidence = [
        "mineral_system:skarn",
        "geochemistry:porphyry_cu_mo",
        "geochemistry:polymetallic_vein",
        "magnetic",
        "host_rock",
        "intrusion_proximity",
    ]
    assert ranking.families_observed(evidence) == ("magnetics", "soils", "geology", "satellite")
    assert ranking.families_observed([]) == ()


def test_areas_are_ranked_by_mean_value_with_ties_on_the_lower_p_economic():
    rows = [
        {"licence": "B", "area": "low", "value_mean_usd": 1e6, "p_economic_low": 0.9},
        {"licence": "A", "area": "unvalued", "lacks": "a deposit-value run"},
        {"licence": "A", "area": "tie, surer", "value_mean_usd": 5e6, "p_economic_low": 0.3},
        {"licence": "B", "area": "tie, less sure", "value_mean_usd": 5e6, "p_economic_low": 0.2},
        {"licence": "A", "area": "high", "value_mean_usd": 9e6, "p_economic_low": 0.1},
    ]
    ranked = ranking.rank_areas(rows)
    assert [row["area"] for row in ranked] == [
        "high",
        "tie, surer",
        "tie, less sure",
        "low",
        "unvalued",
    ]
    assert [row["rank"] for row in ranked] == [1, 2, 3, 4, None]
    assert [row["rank_in_licence"] for row in ranked] == [1, 2, 1, 2, None]


def test_an_area_with_only_barren_ground_ranked_has_no_leading_deposit_model():
    assert ranking.leading_model({"barren": 0.7, "vein": 0.2, "skarn": 0.1}, "barren") == "vein"
    assert ranking.leading_model({"barren": 1.0}, "barren") is None


def test_one_basis_needs_one_catalogue_and_one_set_of_economic_inputs():
    inputs = pd.DataFrame({"input": ["prices.Cu", "prices.Au"], "value": [1.0, 2.0]})
    assert ranking.basis_differences({"a": "1.2.2", "b": "1.2.2"}, {"x": inputs, "y": inputs}) == []
    found = ranking.basis_differences(
        {"a": "1.2.2", "b": "1.2.1"}, {"x": inputs, "y": inputs.assign(value=[1.0, 3.0])}
    )
    assert len(found) == 2
    assert "catalogue versions" in found[0] and "y was valued with other" in found[1]


def test_an_areas_holes_are_set_against_the_null_by_its_leading_model():
    verdicts = pd.DataFrame(
        {
            "hole_id": ["H1", "H1", "H2", "H2", "H3"],
            "prediction_kind": [
                "licence priors",
                "area",
                "licence priors",
                "area",
                "licence priors",
            ],
            "prediction": ["licence priors", "North", "licence priors", "North", "licence priors"],
            "hole_top": ["vein", "vein", "skarn", "skarn", "vein"],
            "hole_top_bayes_factor": [4.0, 4.0, 9.0, 9.0, 2.0],
        }
    )
    references = pd.DataFrame(
        {
            "hole_id": ["H1", "H1", "H2", "H2"],
            "model": ["vein", "skarn", "vein", "skarn"],
            "log_bayes_factor_vs_null": [0.5, -2.0, -1.5, 3.0],
        }
    )
    areas, rows = ranking.holes_against_null(
        verdicts, references, {"vein": True, "skarn": False}, {"North": "vein"}
    )
    assert set(areas) == {"North"}
    north = areas["North"]
    assert north["holes"] == ["H1", "H2"]
    assert north["leading_log_bayes_factor_vs_null"] == pytest.approx(-1.0)
    assert north["leading_below_null"] is True
    assert north["leading_falsified_over_licence"] is True
    assert north["holes_favour"] in {"vein (1 of 2)", "skarn (1 of 2)"}
    assert [row["leading_below_null"] for row in rows] == [False, True]
    # A check written before its references were tabled leaves the sum unknown, not zero.
    areas, _rows = ranking.holes_against_null(verdicts, pd.DataFrame(), {}, {"North": "vein"})
    assert areas["North"]["leading_below_null"] is None
    assert math.isnan(areas["North"]["leading_log_bayes_factor_vs_null"])


# ---- runs -------------------------------------------------------------------------------------
def _value_run(folder: Path, licence: Path, hypotheses: Path, economics: dict) -> Path:
    from mining_pipeline.engine.workflows.deposit_value import execute

    folder.mkdir(parents=True)
    (folder / "mine_economics.json").write_text(json.dumps(economics), encoding="utf-8")
    spec = folder / "deposit_value.json"
    spec.write_text(
        json.dumps(
            {
                "project": "Test licence",
                "epsg": deposit_runs.EPSG,
                "hypotheses": str(licence),
                "economics": "mine_economics.json",
                "draws": 2_000,
                "seed": 7,
            }
        ),
        encoding="utf-8",
    )
    execute(spec, folder, hypotheses_run=hypotheses)
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "interpretation.deposit-value"}), encoding="utf-8"
    )
    return folder


def _check_run(folder: Path, licence: Path, hypotheses: Path) -> Path:
    from mining_pipeline.engine.workflows.deposit_check import execute
    from tests.test_deposit_check import _specification

    folder.mkdir(parents=True)
    spec = _specification(folder)
    document = json.loads(spec.read_text(encoding="utf-8"))
    document["hypotheses"] = str(licence)
    spec.write_text(json.dumps(document), encoding="utf-8")
    database = deposit_runs.database_run(folder / "database")
    execute(spec, folder, database_run=database, hypotheses_run=hypotheses)
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.deposit-check"}), encoding="utf-8"
    )
    return folder


def _drill_run(folder: Path, hypotheses_run: str, value_run: str | None, area: str) -> Path:
    """A finished drill calculation aimed at ``area`` by its deposit-type link: one decided
    target volume, one programme hole, and a target model not yet tested against the null."""

    targets = folder / "05_targets"
    designs = folder / "06_designs"
    holdout = folder / "07_holdout"
    for place in (targets, designs, holdout):
        place.mkdir(parents=True)
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.calculate"}), encoding="utf-8"
    )
    (folder / "Operation_Native_Spec.json").write_text(
        json.dumps({"targets": {"persistence_threshold": 0.3, "minimum_cells": 8}}),
        encoding="utf-8",
    )
    link = {"hypotheses_run": hypotheses_run, "target": {"kind": "area", "name": area}}
    if value_run is not None:
        link["value_run"] = value_run
    (targets / "Target_Summary.json").write_text(
        json.dumps(
            {
                "realisations": 2_100,
                "persistence_decision": {"confidence": 0.95, "undecided_regions": []},
                "deposit_types": link,
            }
        ),
        encoding="utf-8",
    )
    np.savez(
        targets / "Target_Model.npz",
        persistence=np.array([0.1, 0.62, 0.45]),
        persistence_lower=np.array([0.05, 0.58, 0.41]),
    )
    pd.DataFrame(
        {"region_id": ["TV01"], "cells": [40], "volume_m3": [625_000.0], "persistence_max": [0.62]}
    ).to_csv(targets / "Target_Regions.csv", index=False)
    (targets / "Undecided_Regions.csv").write_text("", encoding="utf-8")
    pd.DataFrame({"hole_id": ["TH-01"], "design_id": ["TV01-0001"]}).to_csv(
        designs / "Drill_Programme.csv", index=False
    )
    test = {"verdict": "untested", "sentence": "untested"}
    (folder / "Targeting_Run.json").write_text(
        json.dumps({"target_model_test": test, "rejuvenation": {"triggered": False}}),
        encoding="utf-8",
    )
    return folder


def _hole_value_run(folder: Path, drill_run: str, value_run: str) -> Path:
    folder.mkdir(parents=True)
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.hole-value"}), encoding="utf-8"
    )
    (folder / "Hole_Value_Facts.json").write_text(
        json.dumps({"runs": {"drill_run": drill_run, "value_run": value_run}}), encoding="utf-8"
    )
    pd.DataFrame(
        {
            "hole_id": ["TH-02", "TH-01"],
            "design_id": ["TV01-0002", "TV01-0001"],
            "hole_class": ["exploration", "exploration"],
            "value_of_information_usd": [900_000.0, 1_500_000.0],
            "hole_cost_usd": [60_000.0, 75_000.0],
            "rank": [2, 1],
        }
    ).to_csv(folder / "Hole_Values.csv", index=False)
    return folder


@pytest.fixture
def runs(tmp_path):
    """Two licences: the first with areas over a three-hole database, a deposit check, a drill
    calculation of one area and its hole values; the second with a valued area of strong
    evidence and one with none, and no deposit check. A third is declared and has no run."""

    catalogue = deposit_runs.catalogue_with_library(tmp_path)
    licence = deposit_runs.licence(tmp_path, PRIORS, catalogue)
    first = deposit_runs.hypotheses_run(
        tmp_path / "first-hypotheses",
        licence,
        [
            ("area", "Skarn belt", "Skarn belt", box(684_500, 5_451_500, 685_500, 5_452_500),
             0.0, 200.0, {"magnetic": ["direct"], "host_rock": ["carbonate"]}),
            ("area", "Granite ground", "Granite ground",
             box(685_600, 5_452_000, 687_500, 5_453_500), 0.0, 200.0,
             {"intrusion_proximity": ["inside"], "host_rock": ["felsic_intrusive"]}),
        ],
        project=FIRST,
    )  # fmt: skip
    second = deposit_runs.hypotheses_run(
        tmp_path / "second-hypotheses",
        licence,
        [
            ("area", "Vein ground", "Vein ground", box(690_000, 5_451_000, 691_000, 5_452_000),
             0.0, 200.0, {"intrusion_proximity": ["distal"], "ip": ["chargeable_conductive"],
                          "geochemistry:polymetallic_vein": ["strong"]}),
            ("area", "Quiet ground", "Quiet ground", box(692_000, 5_451_000, 693_000, 5_452_000),
             0.0, 200.0, {}),
        ],
        project=SECOND,
    )  # fmt: skip
    economics = economics_document()
    values = [
        _value_run(tmp_path / "first-value", licence, first, economics),
        _value_run(tmp_path / "second-value", licence, second, economics),
    ]
    check = _check_run(tmp_path / "first-check", licence, first)
    drill = _drill_run(tmp_path / "first-drill", "first-hypotheses", "first-value", "Skarn belt")
    hole_values = _hole_value_run(tmp_path / "first-hole-value", "first-drill", "first-value")
    spec = tmp_path / "ranking.json"
    spec.write_text(
        json.dumps(
            {
                "project": "Licence ranking",
                "epsg": 32648,
                "licences": [
                    {"name": FIRST, "areas": ["Skarn belt", "Granite ground", "Lost ground"]},
                    {"name": SECOND},
                    {"name": UNPROCESSED, "areas": ["Far ground"]},
                ],
                "translations": {"mn": {FIRST: "Туршилтын тусгай зөвшөөрөл"}},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    inputs = {
        "hypotheses_runs": [first, second],
        "value_runs": values,
        "drill_runs": [drill],
        "check_runs": [check],
        "hole_value_runs": [hole_values],
    }
    return spec, inputs


def _rank(spec: Path, out: Path, inputs) -> pd.DataFrame:
    from mining_pipeline.engine.workflows.area_ranking import execute

    execute(spec, out, **inputs)
    return pd.read_csv(out / "package" / "tables" / "area_ranking.csv")


def test_every_area_is_ranked_by_its_value_with_what_else_is_known_beside_it(runs, tmp_path):
    spec, inputs = runs
    table = _rank(spec, tmp_path / "out", inputs)
    ranked = table[table["rank"].notna()]
    assert list(ranked["rank"]) == [1, 2, 3, 4]
    assert ranked["value_mean_usd"].is_monotonic_decreasing
    assert set(ranked["area"]) == {"Skarn belt", "Granite ground", "Vein ground", "Quiet ground"}
    # The value, its spread, P(economic) and the decision are the value run's own.
    package = Path(inputs["value_runs"][1]) / "package" / "tables" / "area_values.csv"
    values = pd.read_csv(package).set_index("target")
    vein = table.set_index("area").loc["Vein ground"]
    for column in ("value_mean_usd", "value_p90_usd", "p_economic_low", "decision"):
        assert vein[column] == values.loc["Vein ground", column]
    # Ground with no evidence keeps its priors: the divergence is nil and no family observes it.
    quiet = table.set_index("area").loc["Quiet ground"]
    assert quiet["kl_posterior_prior_nats"] == pytest.approx(0.0, abs=1e-12)
    assert quiet["families_observed"] == 0
    assert quiet["kl_ceiling_nats"] == pytest.approx(math.log(1 / 0.15))
    # The divergence is the sum of its terms over the area's models.
    weights = pd.read_csv(tmp_path / "out" / "package" / "tables" / "area_weights.csv")
    terms = weights[weights.area == "Vein ground"]["kl_term_nats"].sum()
    assert vein["kl_posterior_prior_nats"] == pytest.approx(terms)
    assert vein["kl_posterior_prior_nats"] > 0.05
    assert vein["families"] == "chargeability, soils, geology"
    assert vein["leading_label"] == "Polymetallic Ag-Pb-Zn(-Cu) vein or replacement"
    assert vein["barren_weight"] == pytest.approx(
        weights[(weights.area == "Vein ground") & (weights.model == "barren_lithology")][
            "relative_weight"
        ].iloc[0]
    )


def test_the_drill_calculation_and_the_holes_are_read_where_an_area_has_them(runs, tmp_path):
    spec, inputs = runs
    table = _rank(spec, tmp_path / "out", inputs).set_index("area")
    belt = table.loc["Skarn belt"]
    assert belt["drill_run"] == "first-drill"
    assert (belt["target_volumes"], belt["target_volume_m3"]) == (1, 625_000.0)
    assert belt["persistence_max"] == pytest.approx(0.62)
    assert belt["persistence_lower_max"] == pytest.approx(0.58)
    assert belt["programme_holes"] == 1
    assert belt["target_model_test"] == "untested"
    # The next hole is the hole-value run's best-ranked one, valued per dollar of its cost.
    assert belt["best_hole"] == "TH-01"
    assert belt["best_information_per_cost"] == pytest.approx(1_500_000 / 75_000)
    assert pd.isna(belt["lacks"])
    # The deposit check places the skarn hole in the belt and the other two in the granite.
    assert belt["holes"] == "SKARN"
    assert set(str(table.loc["Granite ground", "holes"]).split(", ")) == {"GRANITE", "BLIND"}
    references = pd.read_csv(
        Path(inputs["check_runs"][0]) / "package" / "tables" / "models_vs_references.csv"
    )
    leading = belt["leading_model"]
    expected = references[(references.hole_id == "SKARN") & (references.model == leading)]
    assert belt["leading_log_bayes_factor_vs_null"] == pytest.approx(
        expected["log_bayes_factor_vs_null"].sum()
    )
    assert table.loc["Granite ground", "lacks"] == "a drill calculation"
    # The second licence has no deposit check, so its holes are unknown rather than none.
    assert pd.isna(table.loc["Vein ground", "holes_drilled"])


def test_what_a_licence_or_area_lacks_is_listed_and_it_is_not_ranked(runs, tmp_path):
    spec, inputs = runs
    table = _rank(spec, tmp_path / "out", inputs).set_index("area")
    assert pd.isna(table.loc["Far ground", "rank"])
    assert "interpretation.deposit-hypotheses run" in str(table.loc["Far ground", "lacks"])
    assert pd.isna(table.loc["Lost ground", "rank"])
    assert table.loc["Lost ground", "lacks"] == "an area scored by first-hypotheses"
    licences = pd.read_csv(tmp_path / "out" / "package" / "tables" / "licences.csv")
    licences = licences.set_index("licence")
    assert str(licences.loc[SECOND, "lacks"]).startswith("a drilling.deposit-check run")
    assert pd.isna(licences.loc[FIRST, "lacks"])
    assert licences.loc[FIRST, "check_run"] == "first-check"


def test_runs_that_do_not_stand_on_one_basis_are_refused(runs, tmp_path):
    from mining_pipeline.engine.workflows.area_ranking import execute

    spec, inputs = runs
    # A drill calculation made on a deposit-hypotheses run that is not ranked.
    stale = _drill_run(tmp_path / "stale-drill", "older-hypotheses", None, "Granite ground")
    with pytest.raises(ValueError, match="older-hypotheses, which is not ranked"):
        execute(spec, tmp_path / "a", **{**inputs, "drill_runs": [*inputs["drill_runs"], stale]})
    # A deposit-value run valued with other economic inputs.
    licence = tmp_path / "test_deposit_priors.json"
    other = economics_document()
    other["prices"]["Cu"]["value"] = 12_000
    dearer = _value_run(tmp_path / "dearer-value", licence, inputs["hypotheses_runs"][1], other)
    with pytest.raises(ValueError, match="one basis"):
        execute(spec, tmp_path / "b", **{**inputs, "value_runs": [inputs["value_runs"][0], dearer]})
    # A drill calculation that names no area.
    unlinked = _drill_run(tmp_path / "unlinked-drill", "first-hypotheses", None, "Skarn belt")
    summary = unlinked / "05_targets" / "Target_Summary.json"
    summary.write_text(json.dumps({"realisations": 10}), encoding="utf-8")
    with pytest.raises(ValueError, match="no deposit-type link"):
        execute(spec, tmp_path / "c", **{**inputs, "drill_runs": [unlinked]})
    # A licence the specification does not declare.
    document = json.loads(spec.read_text(encoding="utf-8"))
    document["licences"] = [item for item in document["licences"] if item["name"] != SECOND]
    spec.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="does not declare"):
        execute(spec, tmp_path / "d", **inputs)


def test_the_package_maps_tables_and_pages_the_ranking(runs, tmp_path):
    import geopandas as gpd
    from openpyxl import load_workbook

    spec, inputs = runs
    _rank(spec, tmp_path / "out", inputs)
    folder = tmp_path / "out" / "package"
    for suffix in (".gpkg", ".qgz", ".xlsx", ".html", "_Map.png", "_Summary.md", "_Sources.csv"):
        assert (folder / f"{STEM}{suffix}").is_file(), suffix
    layer = gpd.read_file(folder / f"{STEM}.gpkg", layer="areas")
    # The outlines are drawn in the declared coordinate system, each labelled with its rank.
    assert layer.crs.to_epsg() == 32648
    assert len(layer) == 4 and set(layer["label"].str.split(". ").str[0]) == {"1", "2", "3", "4"}
    # The label names the decision too, which two of the decision colours cannot show to a
    # colour-blind reader.
    assert all(label.endswith(("(go)", "(undecided)", "(no-go)")) for label in layer["label"])
    sheets = load_workbook(folder / f"{STEM}.xlsx", read_only=True).sheetnames
    assert {"Ranking", "Licences", "Weights", "Holes", "Methods", "Sources"} <= set(sheets)
    index = json.loads((folder / f"{STEM}_Index.json").read_text(encoding="utf-8"))
    assert index["package"] == "area ranking"
    facts = json.loads((folder / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    assert "Allais 1957" in facts["rule"]["rank"]
    assert "Kullback and Leibler 1951" in facts["rule"]["divergence"]
    assert facts["rule"]["ties"].startswith("Judgement:")
    page = (folder / f"{STEM}.html").read_text(encoding="utf-8")
    # The page's own words are in English and Mongolian; names take the declared translation.
    assert 'Rank <span lang="mn">· Эрэмбэ</span>' in page
    assert "Туршилтын тусгай зөвшөөрөл" in page
    assert "өрөмдлөгийн тооцоо" in page
    assert f'src="{STEM}_Map.png"' in page and 'href="tables/area_ranking.csv"' in page


def test_every_deposit_model_on_the_page_is_named_as_the_3d_view_names_it():
    from mining_pipeline.products.area_ranking import MODEL_MONGOLIAN

    catalogue = json.loads(deposit_runs.CATALOGUE.read_text(encoding="utf-8"))
    labels = {item["label"] for item in catalogue["models"].values()}
    assert labels <= set(MODEL_MONGOLIAN)
    dictionary = (
        ROOT / "src" / "mining_pipeline" / "products" / "viewer" / "scene_i18n.ts"
    ).read_text(encoding="utf-8")
    for english, mongolian in MODEL_MONGOLIAN.items():
        assert re.search(re.escape(f"'{english}': '{mongolian}'"), dictionary), english


def test_the_operation_binds_its_runs_and_writes_its_outputs(project, runs):
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.area_ranking import AreaRankingSpec
    from mining_pipeline.engine.workflows.operations import resolve_operation

    assert operation_spec("interpretation.area-ranking").native_keys == set(
        AreaRankingSpec.model_fields
    )
    cfg, register, work = project
    spec, inputs = runs
    invocation = work / "operation.json"
    invocation.write_text(
        json.dumps(
            {
                "source_spec": str(spec),
                "inputs": {key: [str(path) for path in value] for key, value in inputs.items()},
            }
        ),
        encoding="utf-8",
    )
    operation = resolve_operation("interpretation.area-ranking", invocation)
    operation.bind_context(cfg, register)
    ctx = RunContext(cfg, register, run_id="operation-test")
    operation.run(ctx)
    report = operation.qaqc(ctx)
    # Every required output is written, and economic inputs awaiting confirmation keep the
    # ranking provisional.
    assert Decision.FAIL not in {item.decision for item in report.items}
    assert Decision.PENDING in {item.decision for item in report.items}
