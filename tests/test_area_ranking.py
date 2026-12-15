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
from tests.helpers.colour_vision import MACHADO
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


def test_the_orders_at_each_base_rate_and_by_the_conditional_value_stand_beside_the_rank():
    # A large, rare porphyry leads if every area held a deposit; with the chance of one the
    # smaller, commoner vein leads, and the rank of record follows the value with that chance.
    rows = [
        {
            "licence": "A",
            "area": "porphyry",
            "value_mean_usd": 1e5,
            "value_mean_usd_low": 1e5,
            "value_mean_usd_high": 9e5,
            "conditional_value_mean_usd": 3e8,
        },
        {
            "licence": "A",
            "area": "vein",
            "value_mean_usd": 4e6,
            "value_mean_usd_low": 4e6,
            "value_mean_usd_high": 2e7,
            "conditional_value_mean_usd": 5e7,
        },
        {"licence": "B", "area": "unvalued"},
    ]
    ranked = {row["area"]: row for row in ranking.rank_areas(rows)}
    assert (ranked["vein"]["rank"], ranked["porphyry"]["rank"]) == (1, 2)
    assert (ranked["vein"]["rank_low"], ranked["vein"]["rank_high"]) == (1, 1)
    assert (ranked["porphyry"]["rank_conditional"], ranked["vein"]["rank_conditional"]) == (1, 2)
    assert "rank_low" not in ranked["unvalued"] and ranked["unvalued"]["rank"] is None
    assert "chance of a deposit" in ranking.RANK_BASIS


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


def test_a_hole_lies_in_every_area_its_trace_passes_through():
    from shapely.geometry import LineString

    areas = {"West": box(0, 0, 100, 100), "East": box(100, 0, 200, 100), "Far": box(500, 0, 600, 9)}
    traces = {
        # Collared in the west, drilled east into the next area: it counts in both.
        "H1": LineString([(80, 50), (130, 50)]),
        # Collared outside every area, drilled into the west one: the trace places it.
        "H2": LineString([(-40, 20), (10, 20)]),
        # A vertical hole is a point in plan, its collar's area its only one.
        "H3": LineString([(150, 50), (150, 50)]),
        "H4": LineString([(300, 300), (320, 300)]),
    }
    assert ranking.holes_in_areas(traces, areas) == {"West": ["H1", "H2"], "East": ["H1", "H3"]}


def test_an_areas_holes_are_set_against_the_null_by_its_leading_model():
    verdicts = pd.DataFrame(
        {
            "hole_id": ["H1", "H1", "H2", "H3"],
            "prediction_kind": ["licence priors", "area", "licence priors", "licence priors"],
            "prediction": ["licence priors", "North", "licence priors", "licence priors"],
            "hole_top": ["vein", "vein", "skarn", "vein"],
            "hole_top_support_ratio": [4.0, 4.0, 9.0, 2.0],
        }
    )
    references = pd.DataFrame(
        {
            "hole_id": ["H1", "H1", "H2", "H2"],
            "model": ["vein", "skarn", "vein", "skarn"],
            "log_support_ratio_vs_null": [0.5, -2.0, -1.5, 3.0],
        }
    )
    placed = {"North": ["H1", "H2"], "South": ["H2"]}
    areas, rows = ranking.holes_against_null(
        placed,
        verdicts,
        references,
        {"vein": True, "skarn": False},
        {"North": "vein", "South": "skarn"},
    )
    north = areas["North"]
    assert north["holes"] == ["H1", "H2"]
    assert north["leading_log_support_ratio_vs_null"] == pytest.approx(-1.0)
    assert north["leading_below_null"] is True
    assert north["leading_falsified_over_licence"] is True
    assert north["holes_favour"] in {"vein (1 of 2)", "skarn (1 of 2)"}
    # A hole in two areas is set against each area's own leading model and named in both.
    assert north["holes_also_in"] == "H2 (South)"
    assert areas["South"]["leading_log_support_ratio_vs_null"] == pytest.approx(3.0)
    assert areas["South"]["holes_also_in"] == "H2 (North)"
    assert [(row["area"], row["hole_id"], row["areas_crossed"]) for row in rows] == [
        ("North", "H1", "North"),
        ("North", "H2", "North, South"),
        ("South", "H2", "North, South"),
    ]
    assert [row["leading_below_null"] for row in rows] == [False, True, False]
    # A check written before its references were tabled leaves the sum unknown, not zero.
    areas, _rows = ranking.holes_against_null(
        placed, verdicts, pd.DataFrame(), {}, {"North": "vein"}
    )
    assert areas["North"]["leading_below_null"] is None
    assert math.isnan(areas["North"]["leading_log_support_ratio_vs_null"])


def test_an_area_names_its_historical_holes_and_each_hole_its_campaign():
    verdicts = pd.DataFrame(
        {
            "hole_id": ["H1", "DH-1"],
            "campaign": ["recent", "historical"],
            "prediction_kind": ["licence priors", "licence priors"],
            "prediction": ["licence priors", "licence priors"],
            "hole_top": ["vein", "vein"],
            "hole_top_support_ratio": [4.0, 3.0],
        }
    )
    campaigns = dict(zip(verdicts.hole_id, verdicts.campaign, strict=True))
    areas, rows = ranking.holes_against_null(
        {"North": ["H1", "DH-1"]}, verdicts, pd.DataFrame(), {}, {"North": "vein"}, campaigns
    )
    assert areas["North"]["historical_holes"] == "DH-1"
    assert [(row["hole_id"], row["campaign"]) for row in rows] == [
        ("H1", "recent"),
        ("DH-1", "historical"),
    ]
    # A check that read no historical register names none.
    areas, _rows = ranking.holes_against_null(
        {"North": ["H1"]}, verdicts, pd.DataFrame(), {}, {"North": "vein"}
    )
    assert areas["North"]["historical_holes"] == ""


def test_an_area_rests_on_its_priors_below_the_standards_share_of_its_ceiling():
    from mining_pipeline.core.processing_standard import processing_standard

    section = processing_standard()["operations"]["interpretation.area-ranking"]
    share = section["specification"]["prior_flag_share"]
    basis = section["basis"]["prior_flag_share"]
    assert share == 0.1 and basis.startswith("Judgement")
    ceiling = math.log(1 / 0.07)
    assert ranking.rests_on_prior(0.0, ceiling, share)
    assert ranking.rests_on_prior(0.099 * ceiling, ceiling, share)
    assert not ranking.rests_on_prior(0.1 * ceiling, ceiling, share)


_COLOUR_BLIND = {kind: MACHADO[kind] for kind in ("protan", "deutan")}


def _seen(colour: str, kind: str) -> np.ndarray:
    """``colour`` as a reader of ``kind`` sees it, in OKLab (Ottosson 2020)."""

    rgb = np.array([int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)])
    rgb = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    rgb = np.clip(np.array(_COLOUR_BLIND[kind]) @ rgb, 0, 1)
    lms = (
        np.array(
            [
                [0.4122214708, 0.5363325363, 0.0514459929],
                [0.2119034982, 0.6806995451, 0.1073969566],
                [0.0883024619, 0.2817188376, 0.6299787005],
            ]
        )
        @ rgb
    )
    return np.array(
        [
            [0.2104542553, 0.7936177850, -0.0040720468],
            [1.9779984951, -2.4285922050, 0.4505937099],
            [0.0259040371, 0.7827717662, -0.8086757660],
        ]
    ) @ np.cbrt(lms)


def test_the_go_rule_decisions_are_told_apart_by_colour_blind_readers():
    from itertools import combinations

    from mining_pipeline.products.deposit_value import DECISIONS, decision_colours

    def separations(palette):
        return [
            100 * float(np.linalg.norm(_seen(a, kind) - _seen(b, kind)))
            for kind in _COLOUR_BLIND
            for a, b in combinations(palette, 2)
        ]

    colours = decision_colours()
    assert list(colours) == list(DECISIONS)
    # At least 8 apart in OKLab x 100, a colour-blind reader's working floor, for every pair.
    assert min(separations(colours.values())) > 8
    # tab10's orange and green, drawn before, were 0.7 apart for a protanope.
    assert min(separations(["#1f77b4", "#ff7f0e", "#2ca02c"])) < 1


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
    evidence and one with none, and no deposit check. A third is declared and has no run.

    The first licence's holes: SKARN, vertical, in the skarn belt; GRANITE, drilled 50 m east in
    plan, in the granite; BLIND, collared in the granite 20 m from the contact zone and drilled
    50 m east into it, so its trace lies in both."""

    catalogue = deposit_runs.catalogue_with_library(tmp_path)
    licence = deposit_runs.licence(tmp_path, PRIORS, catalogue)
    first = deposit_runs.hypotheses_run(
        tmp_path / "first-hypotheses",
        licence,
        [
            ("area", "Skarn belt", "Skarn belt", box(684_500, 5_451_500, 685_500, 5_452_500),
             0.0, 200.0, {"magnetic": ["direct"], "host_rock": ["carbonate"]}),
            ("area", "Granite ground", "Granite ground",
             box(685_600, 5_452_000, 687_020, 5_453_500), 0.0, 200.0,
             {"intrusion_proximity": ["inside"], "host_rock": ["felsic_intrusive"]}),
            ("area", "Contact zone", "Contact zone", box(687_020, 5_452_900, 687_600, 5_453_200),
             0.0, 200.0, {"intrusion_proximity": ["proximal"], "host_rock": ["carbonate"]}),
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
                    {
                        "name": FIRST,
                        "areas": ["Skarn belt", "Granite ground", "Lost ground"],
                        "hypotheses": str(licence),
                    },
                    {"name": SECOND, "hypotheses": str(licence)},
                    {"name": UNPROCESSED, "areas": ["Far ground"]},
                ],
                "translations": {"mn": {FIRST: "Туршилтын тусгай зөвшөөрөл"}},
                "stability": {"maximum_standard_error": 0.1},
                "standard_exceptions": {
                    "stability.maximum_standard_error": "25 draws keep the tests quick"
                },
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
    assert list(ranked["rank"]) == [1, 2, 3, 4, 5]
    # The order is by the value of record: after drilling where an area's holes add evidence,
    # else before; the order before drilling stands beside it.
    record = ranked["drilled_value_mean_usd"].fillna(ranked["value_mean_usd"])
    assert record.is_monotonic_decreasing
    before = ranked.sort_values("value_mean_usd", ascending=False)
    assert list(before["rank_before_drilling"]) == [1, 2, 3, 4, 5]
    assert (ranked["rank_change"] == ranked["rank_before_drilling"] - ranked["rank"]).all()
    assert set(ranked["area"]) == {
        "Skarn belt",
        "Granite ground",
        "Contact zone",
        "Vein ground",
        "Quiet ground",
    }
    # The value, its spread, P(economic) and the decision are the value run's own: of record
    # with the chance of a deposit at the low base rate, with the high base rate's and the
    # conditional ones beside them, each with its own order.
    package = Path(inputs["value_runs"][1]) / "package" / "tables" / "area_values.csv"
    values = pd.read_csv(package).set_index("target")
    vein = table.set_index("area").loc["Vein ground"]
    for column in (
        "value_mean_usd",
        "value_p90_usd",
        "p_economic_low",
        "decision",
        "value_mean_usd_high",
        "decision_high",
        "p_deposit_low",
        "conditional_value_mean_usd",
        "conditional_decision",
    ):
        assert vein[column] == values.loc["Vein ground", column]
    assert set(ranked["base_rate"]) == {"low"}
    assert (ranked["value_mean_usd"] == ranked["value_mean_usd_low"]).all()
    assert (ranked["rank"] == ranked["rank_low"]).all()
    assert sorted(ranked["rank_conditional"]) == [1, 2, 3, 4, 5]
    assert (ranked["value_mean_usd_high"] <= ranked["conditional_value_mean_usd"]).all()
    # Ground with no evidence keeps its priors: the divergence is nil and no family observes it.
    quiet = table.set_index("area").loc["Quiet ground"]
    assert quiet["kl_posterior_prior_nats"] == pytest.approx(0.0, abs=1e-12)
    assert quiet["families_observed"] == 0
    assert quiet["kl_ceiling_nats"] == pytest.approx(math.log(1 / 0.15))
    # Its place rests on its priors alone, which the table says in words; the flag follows the
    # standard's share of each area's ceiling and moves no rank.
    assert quiet["rests_on_prior"] and quiet["prior_flag"] == ranking.PRIOR_FLAG_WORDS
    assert list(ranked["rests_on_prior"]) == list(ranked["kl_share_of_ceiling"] < 0.1)
    assert ranked["kl_share_of_ceiling"].between(0, 1).all()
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
    # BLIND's trace runs from the granite into the contact zone, so it counts in both, named so.
    assert table.loc["Contact zone", "holes"] == "BLIND"
    assert table.loc["Granite ground", "holes_also_in"] == "BLIND (Contact zone)"
    assert table.loc["Contact zone", "holes_also_in"] == "BLIND (Granite ground)"
    holes = pd.read_csv(tmp_path / "out" / "package" / "tables" / "holes.csv")
    assert set(holes.loc[holes.hole_id == "BLIND", "areas_crossed"]) == {
        "Granite ground, Contact zone"
    }
    references = pd.read_csv(
        Path(inputs["check_runs"][0]) / "package" / "tables" / "models_vs_references.csv"
    )
    leading = belt["leading_model"]
    expected = references[(references.hole_id == "SKARN") & (references.model == leading)]
    assert belt["leading_log_support_ratio_vs_null"] == pytest.approx(
        expected["log_support_ratio_vs_null"].sum()
    )
    assert table.loc["Granite ground", "lacks"] == "a drill calculation"
    # The second licence has no deposit check, so its holes are unknown rather than none.
    assert pd.isna(table.loc["Vein ground", "holes_drilled"])


def _scored_with_hole(spec: Path, inputs, area: str, hole: str, compiled=None):
    """The area's observations with the hole's in place of the surface's readings of the units
    the hole reads (a family, and the host rock with its band, whole), and the licence's
    hypotheses (``compiled`` where given): what the scorer would weigh the area on."""

    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.core.interpretation.drilled_update import unit_of
    from mining_pipeline.products import deposit_check, deposit_hypotheses

    run = deposit_hypotheses.read_results(inputs["hypotheses_runs"][0])
    check = deposit_check.read_results(inputs["check_runs"][0])
    licence = json.loads(spec.read_text(encoding="utf-8"))["licences"][0]["hypotheses"]
    compiled = compiled or run.barren_rows(load_licence(Path(licence)))
    read = {
        name: item
        for name, item in check.observations(hole).items()
        if name in compiled.model.likelihoods
    }
    units = {unit_of(name) for name in read}
    surface = {
        name: item for name, item in run.observations(area).items() if unit_of(name) not in units
    }
    return compiled, {**surface, **read}


def test_the_holes_drilled_in_an_area_move_its_weights_its_value_and_its_rank(runs, tmp_path):
    import geopandas as gpd
    from openpyxl import load_workbook

    from mining_pipeline.core.economics.deposit_value import Decision
    from mining_pipeline.core.interpretation import evidence_contract
    from mining_pipeline.products import deposit_value
    from mining_pipeline.products.area_ranking_words import RANKED_ON

    spec, inputs = runs
    table = _rank(spec, tmp_path / "out", inputs).set_index("area")
    folder = tmp_path / "out" / "package"
    weights = pd.read_csv(folder / "tables" / "area_weights.csv")
    belt = table.loc["Skarn belt"]
    assert belt["ranked_on"] == RANKED_ON["after"][0]
    assert belt["drilled_holes_read"] == "SKARN"
    # The belt's surface read its magnetics and its host rock; the hole's logged magnetite and
    # rock replace them, the host with its band.
    assert belt["drilled_replaced"] == (
        "magnetic models' level (direct) → logged magnetite (1 hole); "
        "mapped host rock and intrusion proximity (carbonate) → logged host rock and intrusion "
        "proximity (1 hole)"
    )
    assert "logged sulphides (1 hole)" in belt["drilled_kinds"]
    # With one hole, its weights after drilling are the scorer's on its surface observations
    # with the hole's readings in place of the surface's readings of the same units.
    compiled, merged = _scored_with_hole(spec, inputs, "Skarn belt", "SKARN")
    expected = evidence_contract.score(compiled, merged)["probabilities"]
    own = weights[weights.area == "Skarn belt"].set_index("model")
    for key, value in expected.items():
        assert own.loc[key, "drilled_relative_weight"] == pytest.approx(value, rel=1e-9)
    assert belt["drilled_leading_weight"] == pytest.approx(
        expected[belt["drilled_leading_model"]], rel=1e-9
    )
    # Its value after drilling is the value run's own per-type values and chance of a deposit
    # on those weights, judged by the run's own go rule.
    value = deposit_value.read_results(inputs["value_runs"][0])
    keys = list(expected)
    after = value.target_economics("area", "Skarn belt", "low").row(
        np.array([[expected[key] for key in keys]]), keys
    )
    assert belt["drilled_value_mean_usd"] == pytest.approx(after["value_mean_usd"][0], rel=1e-9)
    assert belt["drilled_p_economic_low"] == pytest.approx(after["p_economic_low"][0], rel=1e-9)
    assert belt["value_change_usd"] == pytest.approx(
        belt["drilled_value_mean_usd"] - belt["value_mean_usd"]
    )
    rule = Decision(**value.decision_rule())
    record = next(
        row for row in table.reset_index().to_dict("records") if row["area"] == "Skarn belt"
    )
    assert belt["drilled_decision"] == rule(
        {
            name: float(record[f"drilled_{name}"])
            for name in ("p_economic_low", "weight_not_valued", "value_mean_usd")
        }
    )
    # The weight the holes moved most is named, with the hole that moved it.
    assert "SKARN moved its support ratio most" in belt["drilled_moves"]
    # Each hole's readings, summed over an area's holes, give the holes' support ratio.
    readings = pd.read_csv(folder / "tables" / "drilled_update.csv")
    for (area, key), group in readings.groupby(["area", "model"]):
        held = weights[(weights.area == area) & (weights.model == key)].iloc[0]
        total = math.exp(group["log_support_ratio_vs_barren"].sum())
        assert held["holes_support_ratio_vs_barren"] == pytest.approx(total, rel=1e-9)
    # BLIND's trace crosses two areas, and its core is read in both.
    assert set(readings.loc[readings.hole_id == "BLIND", "area"]) == {
        "Granite ground",
        "Contact zone",
    }
    # The second licence has no deposit check, so its areas are ranked before drilling.
    vein = table.loc["Vein ground"]
    assert vein["ranked_on"] == RANKED_ON["no check"][0]
    assert pd.isna(vein["drilled_value_mean_usd"]) and pd.isna(vein["drilled_leading_model"])
    # The layer is coloured by the decision of record, the decision before drilling beside it.
    layer = gpd.read_file(folder / f"{STEM}.gpkg", layer="areas").set_index("area")
    assert layer.loc["Skarn belt", "decision"] == belt["drilled_decision"]
    assert layer.loc["Skarn belt", "decision_before_drilling"] == belt["decision"]
    assert layer.loc["Vein ground", "decision"] == vein["decision"]
    workbook = load_workbook(folder / f"{STEM}.xlsx", read_only=True)
    assert "Drilled" in workbook.sheetnames
    methods = {row[0]: row[1] for row in workbook["Methods"].iter_rows(min_row=2, values_only=True)}
    assert "Varin, Reid and Firth 2011" in methods["Weights after drilling"]
    # The page shows both orders and what the holes changed, in English and Mongolian.
    page = (folder / f"{STEM}.html").read_text(encoding="utf-8")
    for english, mongolian in (
        ("Rank before drilling", "Өрөмдлөгийн өмнөх эрэмбэ"),
        ("What the drilled holes changed", "Өрөмдсөн цооногуудын өөрчилсөн зүйл"),
        ("Mean value after drilling", "Өрөмдлөгийн дараах дундаж үнэ цэнэ"),
        RANKED_ON["no check"],
        ("logged sulphides", "бүртгэсэн сульфид"),
        ("Replaced magnetic models", "Орлуулсан: соронзон загваруудын түвшин"),
    ):
        assert english in page and mongolian in page, english
    summary = (folder / f"{STEM}_Summary.md").read_text(encoding="utf-8")
    assert "## Weights and value after drilling" in summary
    assert "Skarn belt: after drilling; rank" in summary
    facts = json.loads((folder / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    assert facts["rule"]["drilled_kind_weight"] == 1.0
    assert "Skarn belt" in " ".join(facts["stability"]["updated_by_holes"])


def test_each_draw_updates_an_area_by_its_holes_under_the_rows_it_draws(runs):
    from mining_pipeline.core.economics.mine_economics import BASE_RATES
    from mining_pipeline.core.interpretation import (
        evidence_contract,
        rank_stability,
    )

    spec, inputs = runs
    licence = _stability_licences(spec, inputs)[0]
    catalogue = licence.compiled.catalogue
    rows = rank_stability._catalogue_rows(catalogue)
    rng = np.random.default_rng(4)
    drawn = {
        key: rank_stability._dirichlet(rng, row.likelihood, 20.0, 1) for key, row in rows.items()
    }
    compiled = rank_stability.compiled_for(
        licence, rank_stability._catalogue_at(catalogue, rows, drawn, 0), licence.compiled.licence
    )
    scored = rank_stability.rescore(licence, compiled, BASE_RATES)["Skarn belt"]
    _compiled, merged = _scored_with_hole(spec, inputs, "Skarn belt", "SKARN", compiled)
    expected = evidence_contract.score(compiled, merged)["probabilities"]
    drafted = rank_stability.rescore(licence, licence.compiled, BASE_RATES)["Skarn belt"]
    # The drawn rows move the weights after drilling, and they are what the scorer gives the
    # area with its hole's kinds under the same drawn rows.
    assert scored["drilled"]["weights"] != pytest.approx(drafted["drilled"]["weights"])
    for key, value in expected.items():
        assert scored["drilled"]["weights"][key] == pytest.approx(value, rel=1e-9)
    # An area whose licence has no deposit check carries no update in any draw.
    second = _stability_licences(spec, inputs)[1]
    assert all(item["drilled"] is None for item in rank_stability.rescore(
        second, second.compiled, BASE_RATES
    ).values())  # fmt: skip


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
    # Or with other deposit densities, which are among its economic inputs.
    other = economics_document()
    other["existence"]["densities"]["polymetallic_vein"]["high"]["value"] = 0.08
    denser = _value_run(tmp_path / "denser-value", licence, inputs["hypotheses_runs"][1], other)
    with pytest.raises(ValueError, match="one basis"):
        execute(spec, tmp_path / "e", **{**inputs, "value_runs": [inputs["value_runs"][0], denser]})
    # A value run made before the chance of a deposit holds conditional values alone.
    facts_file = next((Path(inputs["value_runs"][0]) / "package").glob("*_Facts.json"))
    original = facts_file.read_text(encoding="utf-8")
    facts = json.loads(original)
    del facts["settings"]["existence"]
    facts_file.write_text(json.dumps(facts), encoding="utf-8")
    with pytest.raises(ValueError, match="value its targets again"):
        execute(spec, tmp_path / "f", **inputs)
    facts_file.write_text(original, encoding="utf-8")
    # A deposit check scored with another catalogue version, whose levels the licence's rows
    # would not read alike.
    facts_file = next((Path(inputs["check_runs"][0]) / "package").glob("*_Facts.json"))
    original = facts_file.read_text(encoding="utf-8")
    facts = json.loads(original)
    facts["catalogue"]["version"] = "0.0.1"
    facts_file.write_text(json.dumps(facts), encoding="utf-8")
    with pytest.raises(ValueError, match="deposit checks were scored with other catalogue"):
        execute(spec, tmp_path / "g", **inputs)
    facts_file.write_text(original, encoding="utf-8")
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

    from mining_pipeline.products.area_ranking import STABILITY_COLUMNS, STABILITY_HEADING
    from mining_pipeline.products.area_ranking_words import PRIOR_FLAG_MONGOLIAN
    from mining_pipeline.products.site_page import page_marks

    spec, inputs = runs
    _rank(spec, tmp_path / "out", inputs)
    folder = tmp_path / "out" / "package"
    for suffix in (".gpkg", ".qgz", ".xlsx", ".html", "_Map.png", "_Summary.md", "_Sources.csv"):
        assert (folder / f"{STEM}{suffix}").is_file(), suffix
    layer = gpd.read_file(folder / f"{STEM}.gpkg", layer="areas")
    # The outlines are drawn in the declared coordinate system, each labelled with its rank.
    assert layer.crs.to_epsg() == 32648
    assert len(layer) == 5
    assert set(layer["label"].str.split(". ").str[0]) == {"1", "2", "3", "4", "5"}
    # The label names the decision too, which two of the decision colours cannot show to a
    # colour-blind reader.
    assert all(label.endswith(("(go)", "(undecided)", "(no-go)")) for label in layer["label"])
    workbook = load_workbook(folder / f"{STEM}.xlsx", read_only=True)
    sheets = workbook.sheetnames
    assert {"Ranking", "Licences", "Weights", "Holes", "Methods", "Sources"} <= set(sheets)
    # How stable each place is stands in its own sheets and tables, with its method and basis.
    assert {"Stability", "Ranks"} <= set(sheets)
    methods = {row[0]: row[1] for row in workbook["Methods"].iter_rows(min_row=2, values_only=True)}
    assert "Dirichlet" in methods["Rank stability"] and "25 draws" in methods["Rank stability"]
    stability = pd.read_csv(folder / "tables" / "rank_stability.csv")
    assert list(stability.columns) == list(STABILITY_COLUMNS)
    assert len(stability) == 5 and list(stability["rank"]) == [1, 2, 3, 4, 5]
    assert stability["in_words"].str.contains("of draws").all()
    ranking_table = pd.read_csv(folder / "tables" / "area_ranking.csv")
    shown = ranking_table.dropna(subset=["rank"]).set_index("area")["top_three_overall"]
    assert (shown == stability.set_index("area")["top_three_overall_low"].loc[shown.index]).all()
    assert (folder / "tables" / "rank_distribution.csv").is_file()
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
    # The flag is said in words a manager reads, in both languages.
    assert "Data or prior assumptions?" in page and PRIOR_FLAG_MONGOLIAN in page
    # The value with the chance of a deposit at both densities and the conditional value stand
    # in both languages.
    assert "low / high deposit density" in page and "ордын бага / өндөр нягтшил" in page
    assert "Mean value if the area held a deposit" in page
    assert "Талбайд орд байгаа нөхцөлд" in page
    assert facts["areas"][0]["decision_high"] in {"go", "undecided", "no-go"}
    assert "conditional_value_mean_usd_m" in facts["areas"][0]
    # The stability's heading, method and words are on the page in both languages.
    assert all(words in page for words in STABILITY_HEADING)
    assert "of draws" in page and "түүврийн" in page and "Дирихлегийн" in page
    assert 'href="tables/rank_stability.csv"' in page
    assert facts["stability"]["draws"] == 25 and len(facts["stability"]["areas"]) == 5
    # The page tells the site which shelf it belongs on and its names.
    assert page_marks(page) == (
        "ranking",
        {"en": "Licence ranking", "mn": "Тусгай зөвшөөрөл ба талбайн эрэмбэ"},
    )
    assert f'src="{STEM}_Map.png"' in page and 'href="tables/area_ranking.csv"' in page


def test_every_deposit_model_on_the_page_is_named_as_the_3d_view_names_it():
    from mining_pipeline.products.model_names import MODEL_MONGOLIAN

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


# ---- rank stability ---------------------------------------------------------------------------
def _stability_licences(spec: Path, inputs):
    """Each ranked licence of the fixture as the rank stability scores it again."""

    from mining_pipeline.engine.workflows.area_ranking import (
        LicenceAreas,
        _holes_by_trace,
        _stability_inputs,
    )
    from mining_pipeline.products import deposit_check, deposit_hypotheses, deposit_value

    document = json.loads(spec.read_text(encoding="utf-8"))
    entries = {item["name"]: LicenceAreas(**item) for item in document["licences"]}
    checks = {
        check.hypotheses_run: check
        for check in (deposit_check.read_results(item) for item in inputs["check_runs"])
    }
    found = []
    for hypotheses, value in zip(inputs["hypotheses_runs"], inputs["value_runs"], strict=True):
        run = deposit_hypotheses.read_results(hypotheses)
        entry = entries[run.facts["project"]]
        check = checks.get(run.run_id)
        placed = _holes_by_trace(check, run) if check is not None else {}
        found.append(
            _stability_inputs(
                entry, spec.parent, run, deposit_value.read_results(value), check, placed
            ).licence
        )
    return found


def test_the_draws_hold_every_share_within_the_declared_standard_error():
    from mining_pipeline.core.interpretation.rank_stability import draws_for

    assert draws_for(0.01) == 2_500
    assert draws_for(0.1) == 25
    # A share of n independent draws has a standard error of at most 1 / (2 sqrt(n)), and the
    # number of draws is the least that holds it within the declared error.
    for error in (0.01, 0.03, 0.1):
        count = draws_for(error)
        assert math.sqrt(0.25 / count) <= error < math.sqrt(0.25 / (count - 1))
    with pytest.raises(ValueError, match="standard error"):
        draws_for(0.5)


def test_a_drafted_row_is_the_centre_of_its_draws():
    from mining_pipeline.core.interpretation.rank_stability import _dirichlet

    row = {"strong": 0.1, "moderate": 0.2, "weak": 0.7, "absent": 0.0}
    drawn = _dirichlet(np.random.default_rng(3), row, 20.0, 40_000)
    assert np.allclose(drawn.sum(axis=1), 1.0)
    assert np.allclose(drawn.mean(axis=0), [0.1, 0.2, 0.7, 0.0], atol=0.003)
    # A concentration c gives a drafted share p the variance p (1 - p) / (c + 1), as if it had
    # been counted over c cases; a level drafted at nought stays nought.
    assert drawn[:, 0].var() == pytest.approx(0.1 * 0.9 / 21, rel=0.05)
    assert (drawn[:, 3] == 0).all()


def test_drawn_priors_keep_barren_grounds_least_prior(tmp_path):
    from mining_pipeline.core.interpretation.deposit_models import LicenceHypotheses
    from mining_pipeline.core.interpretation.rank_stability import _priors

    path = deposit_runs.licence(tmp_path, PRIORS)
    document = LicenceHypotheses.model_validate(json.loads(path.read_text(encoding="utf-8")))
    drawn, refused = _priors(
        document, "barren_lithology", 0.5, np.random.default_rng(5), 20.0, 4_000
    )
    assert len(drawn) == 4_000 and refused > 0
    assert all(item["barren_lithology"] >= 0.5 for item in drawn)
    assert all(sum(item.values()) == pytest.approx(1.0) for item in drawn)
    # Barren ground's share conditions the draw, not the deposit models' shares of the rest,
    # which keep their drafted proportions (a Dirichlet's shares renormalised over a subset are
    # again Dirichlet, with the same centre).
    porphyry = np.mean([item["porphyry_cu_mo"] / (1 - item["barren_lithology"]) for item in drawn])
    assert porphyry == pytest.approx(0.2 / 0.5, abs=0.01)


def test_under_an_overwhelming_concentration_every_draw_ranks_as_the_runs_do(runs, tmp_path):
    from mining_pipeline.core.economics.mine_economics import BASE_RATES
    from mining_pipeline.core.interpretation import rank_stability

    spec, inputs = runs
    table = _rank(spec, tmp_path / "out", inputs)
    result = rank_stability.stability(
        _stability_licences(spec, inputs),
        rank_stability.Settings(1e9, 1e9, 0.1, 5),
        rates=BASE_RATES,
        base_rate="low",
    )
    found = {(item["licence"], item["area"]): item for item in result.areas}
    ranked = table[table["rank"].notna()]
    assert len(found) == len(ranked) == 5
    # The draws are scored and valued as the runs scored and valued the areas, and updated by
    # their drilled holes where the ranking is, so where the drafted numbers can hardly move
    # every draw ranks every area where the ranking does.
    assert (ranked["ranked_on"] == "after drilling").sum() == 3
    for row in ranked.to_dict("records"):
        item = found[row["licence"], row["area"]]
        assert item["rank_p05_low"] == item["rank_p95_low"] == row["rank"]
        assert item["rank_p50_high"] == row["rank_high"]
        assert item["top_three_overall_low"] == float(row["rank"] <= 3)
        assert item["top_three_in_licence_low"] == float(row["rank_in_licence"] <= 3)
        drilled = row["ranked_on"] == "after drilling"
        prefix = "drilled_" if drilled else ""
        assert item["leading_model"] == row[f"{prefix}leading_model"]
        assert item["leading_model_kept"] == 1.0
        for name, column in (
            ("leading_support_ratio_p50", "leading_support_ratio"),
            ("value_mean_usd_p50_low", "value_mean_usd_low"),
            ("value_mean_usd_p50_high", "value_mean_usd_high"),
        ):
            assert item[name] == pytest.approx(row[prefix + column], rel=1e-3)


def test_the_shares_of_draws_add_up_and_a_drafted_number_moves_a_place(runs):
    from mining_pipeline.core.economics.mine_economics import BASE_RATES
    from mining_pipeline.core.interpretation import rank_stability

    spec, inputs = runs
    licences = _stability_licences(spec, inputs)
    settings = rank_stability.Settings(20.0, 20.0, 0.1, 11)
    result = rank_stability.stability(licences, settings, rates=BASE_RATES, base_rate="low")
    again = rank_stability.stability(licences, settings, rates=BASE_RATES, base_rate="low")
    # The seed fixes the draws.
    assert result.areas == again.areas
    assert result.record["draws"] == 25
    assert result.record["largest_standard_error"] <= 0.1
    distribution = pd.DataFrame(result.distribution)
    for rate in BASE_RATES:
        # Three areas are in the top three of every draw, and each licence's areas fill its
        # own top three where it has no more than three.
        assert sum(item[f"top_three_overall_{rate}"] for item in result.areas) == pytest.approx(3)
        assert all(item[f"top_three_in_licence_{rate}"] == 1.0 for item in result.areas)
        shares = distribution[distribution["base_rate"] == rate].groupby("area")["share_of_draws"]
        assert np.allclose(shares.sum(), 1.0)
        for item in result.areas:
            assert item[f"rank_p05_{rate}"] <= item[f"rank_p50_{rate}"] <= item[f"rank_p95_{rate}"]
            low, middle, high = (item[f"value_mean_usd_{q}_{rate}"] for q in ("p05", "p50", "p95"))
            assert low <= middle <= high
    # Ground with no evidence leads with the deposit model of greatest prior, which a drawn prior
    # can overturn: the drafted numbers alone decide it.
    quiet = next(item for item in result.areas if item["area"] == "Quiet ground")
    assert 0 < quiet["leading_model_kept"] < 1
    assert quiet["leading_support_ratio_p05"] == quiet["leading_support_ratio_p95"] == 1.0


def test_the_stability_refuses_priors_the_runs_were_not_made_with(runs, tmp_path):
    from mining_pipeline.engine.workflows.area_ranking import execute

    spec, inputs = runs
    document = json.loads(spec.read_text(encoding="utf-8"))
    licence = json.loads(Path(document["licences"][0]["hypotheses"]).read_text(encoding="utf-8"))
    # A ranked licence that names no deposit priors.
    missing = json.loads(json.dumps(document))
    del missing["licences"][1]["hypotheses"]
    spec.write_text(json.dumps(missing), encoding="utf-8")
    with pytest.raises(ValueError, match="names no deposit priors"):
        execute(spec, tmp_path / "a", **inputs)
    # Other priors than the runs were scored with.
    other = json.loads(json.dumps(licence))
    other["models"]["barren_lithology"]["prior"] = 0.6
    other["models"]["porphyry_cu_mo"]["prior"] = 0.1
    # A row the licence replaces, which the runs did not score with.
    replaced = json.loads(json.dumps(licence))
    replaced["overrides"] = {
        "porphyry_cu_mo": {
            "host_rock": {
                "likelihood": dict(
                    zip(
                        ("felsic_intrusive", "intermediate_mafic_intrusive", "volcanic",
                         "carbonate", "clastic", "chemical", "metamorphic"),
                        (0.1, 0.1, 0.2, 0.2, 0.2, 0.1, 0.1),
                        strict=True,
                    )
                ),
                "basis": "test",
            }
        }
    }  # fmt: skip
    for name, changed, words in (
        ("other", other, "other models or priors"),
        ("replaced", replaced, "gives other relative weights"),
    ):
        path = tmp_path / f"{name}_priors.json"
        path.write_text(json.dumps(changed), encoding="utf-8")
        moved = json.loads(json.dumps(document))
        for entry in moved["licences"][:2]:
            entry["hypotheses"] = str(path)
        spec.write_text(json.dumps(moved), encoding="utf-8")
        with pytest.raises(ValueError, match=words):
            execute(spec, tmp_path / name, **inputs)


def test_a_run_s_near_miss_or_exploration_holes_are_not_counted_as_its_programme(tmp_path):
    from mining_pipeline.engine.workflows.area_ranking import read_drill_run

    drill = _drill_run(tmp_path / "drill", "hypotheses", "value", "Skarn belt")
    pd.DataFrame(
        {
            "drill_hole_id": ["TH-EX01", "TH-EX02"],
            "design_id": ["EX01-0001", "EX01-0002"],
            "tier": ["best exploration", "best exploration"],
        }
    ).to_csv(drill / "06_designs" / "Drill_Programme.csv", index=False)
    record = read_drill_run(drill).record
    assert record["programme_holes"] == 0
    assert record["drill_statement"].startswith("No target hole was designed")


def test_the_prior_flag_is_read_from_the_weights_the_area_is_ranked_on():
    """Audit RNK-01: a hole replacing an informative surface reading with an uninformative one
    leaves weights near the priors, and the reverse moves them. The flag of the ranking follows
    the weights it ranks on, its own divergence beside the surface's, each named."""

    from mining_pipeline.core.interpretation import area_ranking as ranking
    from mining_pipeline.engine.workflows.area_ranking import _drilled_divergence
    from mining_pipeline.products.area_ranking_words import _on_prior, _prior_words

    priors = {"porphyry": 0.25, "skarn": 0.25, "barren": 0.5}
    informative = {"porphyry": 0.7, "skarn": 0.1, "barren": 0.2}
    quiet = {"porphyry": 0.26, "skarn": 0.25, "barren": 0.49}
    for surface, after in ((informative, quiet), (quiet, informative)):
        kl, ceiling = ranking.divergence(surface, priors)
        row = {
            "kl_share_of_ceiling": kl / ceiling,
            "rests_on_prior": ranking.rests_on_prior(kl, ceiling, 0.1),
        }
        drilled = _drilled_divergence(
            {key: {"drilled_relative_weight": value} for key, value in after.items()}, priors, 0.1
        )
        expected, ceiling = ranking.divergence(after, priors)
        assert drilled["drilled_kl_posterior_prior_nats"] == pytest.approx(expected)
        assert drilled["drilled_rests_on_prior"] == (after is quiet)
        assert row["rests_on_prior"] == (surface is quiet)
        # Before drilling the area is ranked on the surface's weights and flagged by them.
        assert _on_prior(row) == (surface is quiet)
        assert _on_prior({**row, **drilled}) == (after is quiet)
        english, _ = _prior_words({**row, **drilled})
        assert english.startswith("after drilling, as ranked: ")
        assert ("the surface's weights before it: rests mostly on the priors" in english) == (
            surface is quiet
        )
    # Holes adding no reading leave the surface's divergence the only one.
    assert _drilled_divergence({"porphyry": {"weight_change": 0.0}}, priors, 0.1) == {}
