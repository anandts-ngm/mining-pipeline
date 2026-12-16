"""drilling.deposit-check: a drillhole database run read as the deposit catalogue's levels, and
the catalogue's predictions set against what the holes went through."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.qaqc import Decision
from tests.helpers import deposit_runs

PRIORS = {
    "fe_zn_skarn": 0.2,
    "porphyry_cu_mo": 0.15,
    "polymetallic_vein": 0.15,
    "barren_lithology": 0.5,
}
STEM = "Test_licence_Deposit_Check"


def _specification(tmp_path: Path) -> Path:
    licence = deposit_runs.licence(tmp_path, PRIORS)
    spec = {
        "project": "Test licence",
        "epsg": deposit_runs.EPSG,
        "hypotheses": licence.name,
        "rock_units": {
            "units": [
                {
                    "name": "granite",
                    "tokens": ["GD", "granitoid"],
                    "host": "felsic_intrusive",
                    "intrusive": True,
                },
                {"name": "skarn", "tokens": ["SK", "skarn"], "host": "carbonate"},
            ],
            "basis": "test legend",
        },  # fmt: skip
        "magnetite": {"features": ["magnetite"], "level": 2, "minimum_share": 0.1, "basis": "t"},
        "sulphides": {"features": ["pyrite"], "level": 2, "minimum_share": 0.05, "basis": "t"},
        "alteration": {
            "groups": {
                "chlorite_epidote": ["chlorite", "epidote"],
                "carbonate": ["carbonate"],
                "ferric_oxide": ["hematite"],
                "silica": ["silica"],
                "sericite": ["sericite"],
                "kaolinite": ["clay"],
            },
            "level": 2,
            "minimum_intervals": 5,
            "basis": "test",
        },
        "geochemistry": {
            "unusable": {"Mo": "test: unusable on pXRF"},
            "minimum_judged_share": 0.5,
            "basis": "test",
        },
        "verdicts": {
            "miss_below": {"value": 0.1, "basis": "test"},
            "against_from_ratio": {"value": 20.0, "basis": "test"},
        },
    }
    path = tmp_path / "deposit_check.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


@pytest.fixture
def checked(tmp_path):
    from mining_pipeline.engine.workflows.deposit_check import execute

    database = deposit_runs.database_run(tmp_path / "database")
    result = execute(_specification(tmp_path), tmp_path / "out", database_run=database)
    return result, tmp_path / "out" / "package"


def _table(folder: Path, name: str) -> pd.DataFrame:
    return pd.read_csv(folder / "tables" / f"{name}.csv")


def test_each_hole_is_read_as_the_catalogues_levels(checked):
    _result, folder = checked
    seen = _table(folder, "observations").set_index(["hole_id", "evidence"])
    # The skarn hole: skarn on granodiorite, magnetite and pyrite over half of it, skarn
    # alteration where no other hole shows it, and Zn, Pb and Fe above their fences.
    assert seen.loc[("SKARN", "host_rock"), "levels"] == "carbonate or felsic_intrusive"
    assert seen.loc[("SKARN", "intrusion_proximity"), "levels"] == "inside or proximal"
    assert seen.loc[("SKARN", "magnetic"), "levels"] == "direct"
    assert seen.loc[("SKARN", "ip"), "levels"] == "chargeable_conductive or chargeable_resistive"
    assert seen.loc[("SKARN", "mineral_system:skarn"), "levels"] == "expressed"
    assert seen.loc[("SKARN", "geochemistry:fe_zn_skarn"), "levels"] == "strong"
    # The granite hole rules out direct magnetics and chargeability and leaves the rest open.
    assert seen.loc[("GRANITE", "magnetic"), "levels"] == "halo or adjacent or absent"
    assert seen.loc[("GRANITE", "ip"), "levels"] == "adjacent_chargeable or not_chargeable"
    assert seen.loc[("GRANITE", "geochemistry:fe_zn_skarn"), "levels"] == "absent"
    # The unlogged hole takes its rock from its chemistry and shows nothing a log records.
    assert seen.loc[("BLIND", "host_rock"), "levels"] == "felsic_intrusive"
    assert "pXRF rock class" in str(seen.loc[("BLIND", "host_rock"), "measure"])
    assert seen.loc[("BLIND", "magnetic"), "status"] == "not observed"
    for kind in ("shape", "size", "depth", "resistivity"):
        assert seen.loc[("SKARN", kind), "status"] == "not observed"
    assert seen.loc[("SKARN", "rock_geochemistry:fe_zn_skarn"), "status"] == "not observed"


def test_a_holes_observations_are_read_back_and_score_as_the_check_scored_them(checked, tmp_path):
    """The area ranking's drilled update reads a hole's evidence back through the contract: the
    levels, support and reliability the check scored, so the scorer gives back its numbers."""

    from mining_pipeline.core.interpretation import evidence_contract
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.products.deposit_check import read_results

    _result, folder = checked
    (tmp_path / "out" / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.deposit-check"}), encoding="utf-8"
    )
    check = read_results(tmp_path / "out")
    compiled = load_licence(tmp_path / "test_deposit_priors.json")
    seen = _table(folder, "observations")
    rankings = _table(folder, "hole_rankings")
    for hole in ("SKARN", "GRANITE"):
        back = check.observations(hole)
        shown = seen[(seen.hole_id == hole) & (seen.status == "observed")]
        assert set(back) == set(shown.evidence)
        suite = back["geochemistry:fe_zn_skarn"]
        assert suite.support is not None and 0 < suite.support.weight < 1
        weights = evidence_contract.score(compiled, back)["probabilities"]
        own = rankings[rankings.hole_id == hole].set_index("model")["relative_weight"]
        assert weights == pytest.approx(own.to_dict(), rel=1e-9)


def test_unusable_and_mostly_unjudged_elements_are_left_out_of_the_suites(checked):
    _result, folder = checked
    fences = _table(folder, "fences")
    assert "Mo" not in set(fences.element)
    readings = _table(folder, "readings_by_hole")
    assert "Mo" not in set(readings.element)
    seen = _table(folder, "observations").set_index(["hole_id", "evidence"])
    # W is detected in three readings a hole under a 1,000 ppm limit: too few judged to read.
    measure = json.loads(str(seen.loc[("GRANITE", "geochemistry:porphyry_cu_mo"), "measure"]))
    assert measure["too_few_judged"] == ["W"]
    assert seen.loc[("GRANITE", "geochemistry:porphyry_cu_mo"), "status"] == "not observed"


def test_the_skarn_hole_counts_against_a_barren_prediction_and_for_the_skarn(checked):
    result, folder = checked
    verdicts = _table(folder, "hole_verdicts").to_dict("records")
    skarn = next(
        row
        for row in verdicts
        if (row["hole_id"], row["prediction"]) == ("SKARN", "licence priors")
    )
    assert skarn["predicted_top"] == "barren_lithology"
    assert skarn["best_alternative"] == "fe_zn_skarn" and skarn["hole_top"] == "fe_zn_skarn"
    assert skarn["type_verdict"] == "against" and skarn["alternative_ratio"] >= 20
    rankings = _table(folder, "hole_rankings")
    hole = rankings[rankings.hole_id == "SKARN"].set_index("model")
    top = hole.sort_values("support_ratio_vs_barren").index[-1]
    assert top == "fe_zn_skarn" == skarn["hole_top"]
    # The hole's support ratio of a model against barren ground is its weight's odds over the
    # priors' odds, and the best other model's ratio is the quotient of two of them.
    barren = hole.loc["barren_lithology"]
    assert barren["support_ratio_vs_barren"] == 1.0
    skarn_row = hole.loc["fe_zn_skarn"]
    odds = (skarn_row["relative_weight"] / skarn_row["prior"]) / (
        barren["relative_weight"] / barren["prior"]
    )
    assert skarn_row["support_ratio_vs_barren"] == pytest.approx(odds)
    assert skarn["alternative_ratio"] == pytest.approx(skarn_row["support_ratio_vs_barren"])
    assert skarn["hole_top_support_ratio"] == pytest.approx(skarn_row["support_ratio_vs_barren"])
    assert result["predictions"] == 3


def test_a_level_the_prediction_gave_little_chance_is_a_miss(tmp_path):
    from mining_pipeline.core.drilling.deposit_check import HoleEvidence, Verdicts, compare
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.core.interpretation.evidence_contract import (
        Observation,
    )

    compiled = load_licence(deposit_runs.licence(tmp_path, PRIORS))
    evidence = HoleEvidence(
        "H",
        {
            "host_rock": Observation(("carbonate",), "test"),
            "magnetic": Observation(("direct",), "test"),
        },
        pd.DataFrame(),
    )
    verdicts = Verdicts.model_validate(
        {
            "miss_below": {"value": 0.1, "basis": "t"},
            "against_from_ratio": {"value": 20, "basis": "t"},
        }
    )
    summary, rows = compare(evidence, {"porphyry_cu_mo": 1.0}, compiled, verdicts)
    host = next(row for row in rows if row["evidence"] == "host_rock")
    # A porphyry gives carbonate host rock 0.03, whatever else the hole shows.
    assert host["p_observed"] == pytest.approx(0.03) and host["verdict"] == "miss"
    assert host["predicted_top_verdict"] == "miss"
    assert summary["predicted_top"] == "porphyry_cu_mo"
    assert summary["type_verdict"] in {"against", "weakly against"}
    untested, rows = compare(HoleEvidence("H", {}, pd.DataFrame()), PRIORS, compiled, verdicts)
    assert untested["type_verdict"] == "not tested" and rows == []


def test_a_hypotheses_run_adds_the_area_and_the_bodies_each_hole_tests(tmp_path):
    from mining_pipeline.engine.workflows.deposit_check import execute

    spec = _specification(tmp_path)
    licence = tmp_path / "test_deposit_priors.json"
    targets = [
        ("area", "Skarn belt", "Skarn belt", box(684_500, 5_451_500, 685_500, 5_452_500), 0.0,
         200.0, {"magnetic": ["direct"]}),
        ("body", "shallow lens", "Skarn belt", box(684_900, 5_451_900, 685_100, 5_452_100),
         10.0, 40.0, {"magnetic": ["direct"], "ip": ["chargeable_conductive"]}),
        ("body", "deep lens", "Skarn belt", box(684_900, 5_451_900, 685_100, 5_452_100),
         300.0, 400.0, {"magnetic": ["direct"]}),
    ]  # fmt: skip
    run = deposit_runs.hypotheses_run(tmp_path / "hypotheses", licence, targets)
    database = deposit_runs.database_run(tmp_path / "database")
    execute(spec, tmp_path / "out", database_run=database, hypotheses_run=run)
    verdicts = _table(tmp_path / "out" / "package", "hole_verdicts")
    skarn = verdicts[verdicts.hole_id == "SKARN"]
    # The vertical hole lies in the belt and passes through the shallow lens, not the deep one.
    assert list(skarn.prediction) == ["licence priors", "Skarn belt", "shallow lens"]
    assert set(verdicts[verdicts.hole_id == "GRANITE"].prediction) == {"licence priors"}
    rows = _table(tmp_path / "out" / "package", "evidence_verdicts")
    assert {"agrees", "partly", "miss"} >= set(rows.verdict)
    # These bodies record no cells, so each is read as the prism around it, and the run says so.
    crossed = _table(tmp_path / "out" / "package", "body_crossings")
    assert crossed.to_dict("records") == [
        {
            "hole_id": "SKARN",
            "target": "shallow lens",
            "from_m": 10.0,
            "to_m": 40.0,
            "read_by": "footprint, top and base",
        }
    ]
    facts = json.loads((tmp_path / "out" / "package" / f"{STEM}_Facts.json").read_text("utf-8"))
    assert facts["body_crossings"]["bodies_without_cells"] == ["deep lens", "shallow lens"]
    assert facts["body_crossings"]["read_by_prism"] == 1
    assert facts["body_crossings"]["read_by_cells"] == 0


def _historical(tmp_path: Path) -> Path:
    """The check's specification with a historical register beside the database run: DH-3694-1
    (granodiorite under cover, its fire-assayed Ag at 25-34 g/t) stands at its field fix and
    DH-3694-7 (rhyodacite, Ag at 0.2 g/t, two Cu and Mo outliers) at its corrected map position,
    both placed by a drill specification; DH-3694-5 is listed but no map or field fix places it,
    and DH-3694-9 is in the register but listed by no placement."""

    from tests.helpers.historical import write_drill_specification, write_register

    spec = _specification(tmp_path)
    write_drill_specification(
        tmp_path / "drill", epsg=deposit_runs.EPSG, origin=(684_900, 5_451_900)
    )
    samples = []
    for index in range(10):
        samples.append(
            {
                "hole_id": "DH-3694-1",
                "from_m": 20.0 + 2 * index,
                "to_m": 22.0 + 2 * index,
                "cu_pct": 0.0030 + 0.0001 * index,
                "mo_chem_pct": 0.0010 + 0.0001 * index,
                "ag_gpt": 25.0 + index,
                "column_order": "Mo|Cu(спектр); Mo(хими); Ag(пробирный)",
                "checked": "checked",
            }
        )
        samples.append(
            {
                "hole_id": "DH-3694-7",
                "from_m": 2.0 * index,
                "to_m": 2.0 * index + 2,
                "cu_pct": 0.5 if index >= 8 else 0.0030 + 0.0001 * index,
                "mo_chem_pct": 0.2 if index >= 8 else 0.0010 + 0.0001 * index,
                "ag_gpt": 0.2,
                "column_order": "Cu; Mo(хими); Ag(пробирный)",
                "checked": "checked",
            }
        )
    write_register(
        tmp_path / "register.xlsx",
        [("DH-3694-1", 60.0), ("DH-3694-5", 40.0), ("DH-3694-7", 57.6), ("DH-3694-9", 100.0)],
        [
            ("DH-3694-1", 0.0, 2.0, "Песчано-дресвянистые отложения"),
            ("DH-3694-1", 2.0, 60.0, "Выветрелые гранодиориты"),
            ("DH-3694-7", 0.0, 57.6, "Риодацит"),
        ],
        samples,
    )
    weight = {"method_weight": 0.5}
    document = json.loads(spec.read_text(encoding="utf-8"))
    document["historical"] = {
        "register_workbook": "register.xlsx",
        "placements": [
            {
                "drill_spec": "drill/spec/drill_spec.json",
                "holes": ["DH-3694-1", "DH-3694-5", "DH-3694-7"],
                "basis": "test sheet",
            }
        ],
        "analyses": {
            "composite_length_m": 2.0,
            "minimum_coverage": 0.5,
            "elements": {
                "Cu": {
                    "unit": "%",
                    "columns": [{"column": "cu_pct", "method": "historical spectral", **weight}],
                },
                "Mo": {
                    "unit": "%",
                    "columns": [
                        {"column": "mo_chem_pct", "method": "historical chemical", **weight}
                    ],
                },
                "Ag": {
                    "unit": "g/t",
                    "requires_order_token": ["Ag(пробирный)"],
                    "columns": [{"column": "ag_gpt", "method": "historical fire assay", **weight}],
                },
            },
            "verification_tiers": {
                "default": 0.85,
                "checked_tokens": ["checked"],
                "withheld_tokens": ["unreadable"],
                "notes": [],
            },
        },
        "rock_units": {
            "units": [
                {"name": "cover", "tokens": ["отложени"], "host": None},
                {
                    "name": "granodiorite",
                    "tokens": ["гранодиорит"],
                    "host": "felsic_intrusive",
                    "intrusive": True,
                },
                {"name": "rhyodacite", "tokens": ["риодацит"], "host": "volcanic"},
            ],
            "basis": "test",
        },
        "fences": {"historical fire assay": {"Ag": {"value": 1.0, "basis": "test fence"}}},
        "basis": "test register",
    }
    spec.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return spec


def test_historical_holes_are_tested_beside_the_database_runs_and_the_rest_reported(tmp_path):
    from mining_pipeline.engine.workflows.deposit_check import execute

    spec = _historical(tmp_path)
    targets = [
        ("area", "Skarn belt", "Skarn belt", box(684_500, 5_451_500, 685_500, 5_452_500), 0.0,
         200.0, {"magnetic": ["direct"]}),
    ]  # fmt: skip
    run = deposit_runs.hypotheses_run(
        tmp_path / "hypotheses", tmp_path / "test_deposit_priors.json", targets
    )
    database = deposit_runs.database_run(tmp_path / "database")
    result = execute(spec, tmp_path / "out", database_run=database, hypotheses_run=run)
    folder = tmp_path / "out" / "package"
    assert result["historical"] == {
        "tested": 2,
        "no collar": 1,
        "no log or assay": 0,
        "no placement lists it": 1,
    }
    holes = _table(folder, "historical_holes").set_index("hole_id")
    assert holes.loc["DH-3694-1", "status"] == "tested"
    assert holes.loc["DH-3694-1", "position_source"] == "controls.gpkg:placemarks"
    assert holes.loc["DH-3694-7", "position_source"] == "corrected map position"
    assert holes.loc["DH-3694-5", "status"] == "no collar"
    assert holes.loc["DH-3694-9", "status"] == "no placement lists it"
    seen = _table(folder, "observations").set_index(["hole_id", "evidence"])
    assert seen.loc[("DH-3694-1", "host_rock"), "levels"] == "felsic_intrusive"
    assert seen.loc[("DH-3694-1", "intrusion_proximity"), "levels"] == "inside"
    assert seen.loc[("DH-3694-7", "host_rock"), "levels"] == "volcanic"
    # The register's log is free text with no rated intensity.
    assert seen.loc[("DH-3694-1", "magnetic"), "status"] == "not observed"
    # The fire-assayed Ag is judged against its declared fence, each method its own population;
    # the pXRF's unusable Mo is read in the laboratory's chemical assays.
    assert seen.loc[("DH-3694-1", "geochemistry:polymetallic_vein"), "levels"] == "strong"
    assert "Ag" in str(seen.loc[("DH-3694-1", "geochemistry:polymetallic_vein"), "reason"])
    assert seen.loc[("DH-3694-1", "geochemistry:porphyry_cu_mo"), "levels"] == "absent"
    assert "(Cu)" in str(seen.loc[("DH-3694-7", "geochemistry:polymetallic_vein"), "reason"])
    fences = _table(folder, "fences").set_index(["population", "element"])
    assert fences.loc[("historical fire assay", "Ag"), "fence_ppm"] == 1.0
    assert str(fences.loc[("historical fire assay", "Ag"), "reason"]).startswith("declared:")
    assert ("historical chemical", "Mo") in fences.index
    verdicts = _table(folder, "hole_verdicts")
    campaigns = dict(zip(verdicts.hole_id, verdicts.campaign, strict=True))
    assert campaigns["DH-3694-1"] == "historical" and campaigns["SKARN"] == "recent"
    # The traces take their campaign's hole colour, and the collars the colour of the deposit
    # model each hole favours, as every view and sheet draws them.
    import sqlite3

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.qgis_project import qgis_rgba

    with sqlite3.connect(folder / f"{STEM}.gpkg") as connection:
        styles = dict(connection.execute("SELECT f_table_name, styleQML FROM layer_styles"))
    assert qgis_rgba(color_ramps.HISTORICAL_HOLE_COLOUR) in styles["traces"]
    assert qgis_rgba(color_ramps.DRILL_TRACE_COLOUR) in styles["traces"]
    favoured = set(verdicts.hole_top.dropna()) - {"barren_lithology"}
    assert favoured
    for model in favoured:
        assert qgis_rgba(color_ramps.deposit_colour(model)) in styles["collars"], model
    assert qgis_rgba(color_ramps.DEPOSIT_BARREN_COLOUR) in styles["collars"]
    historical = verdicts[verdicts.hole_id == "DH-3694-1"]
    assert list(historical.prediction) == ["licence priors", "Skarn belt"]
    # The register records no finish date and its holes predate the database run's.
    order = list(dict.fromkeys(_table(folder, "models_vs_references").hole_id))
    assert order[:2] == ["DH-3694-1", "DH-3694-7"] and set(order[2:]) == {
        "SKARN",
        "GRANITE",
        "BLIND",
    }
    facts = json.loads((folder / f"{STEM}_Facts.json").read_text("utf-8"))
    assert set(facts["historical"]["not_tested"]) == {"DH-3694-5", "DH-3694-9"}
    assert facts["references"]["order_basis"].startswith("the historical register's holes first")
    summary = (folder / f"{STEM}_Summary.md").read_text("utf-8")
    assert "## Historical holes" in summary and "- DH-3694-5: no collar" in summary
    from mining_pipeline.products.deposit_check import read_results

    (tmp_path / "out" / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.deposit-check"}), encoding="utf-8"
    )
    check = read_results(tmp_path / "out")
    assert check.campaigns()["DH-3694-7"] == "historical"
    assert set(check.historical_not_tested) == {"DH-3694-5", "DH-3694-9"}
    assert set(check.traces[check.traces.campaign == "historical"].hole_id) == {
        "DH-3694-1",
        "DH-3694-7",
    }


def test_a_historical_hole_is_placed_by_one_specification_only(tmp_path):
    from mining_pipeline.core.drilling.historical_check import HistoricalHoles

    document = json.loads(_historical(tmp_path).read_text(encoding="utf-8"))["historical"]
    twice = {**document, "placements": document["placements"] * 2}
    with pytest.raises(ValueError, match="one specification only"):
        HistoricalHoles.model_validate(twice)
    unread = {**document, "fences": {"historical spectral": {"Ag": {"value": 1.0, "basis": "t"}}}}
    with pytest.raises(ValueError, match="never read"):
        HistoricalHoles.model_validate(unread)


def test_holes_score_barren_ground_as_the_hypotheses_run_scored_it(tmp_path):
    from mining_pipeline.core.interpretation.deposit_models import barren_from_shares, load_licence
    from mining_pipeline.engine.workflows.deposit_check import execute

    spec = _specification(tmp_path)
    licence = tmp_path / "test_deposit_priors.json"
    targets = [
        ("area", "Skarn belt", "Skarn belt", box(684_500, 5_451_500, 685_500, 5_452_500), 0.0,
         200.0, {"magnetic": ["direct"]}),
    ]  # fmt: skip
    run = deposit_runs.hypotheses_run(tmp_path / "hypotheses", licence, targets)
    database = deposit_runs.database_run(tmp_path / "database")
    execute(spec, tmp_path / "generic", database_run=database, hypotheses_run=run)
    compiled = load_licence(licence)
    local = barren_from_shares(
        compiled, {"host_rock": {"felsic_intrusive": 0.7, "volcanic": 0.3}}, source="a test map"
    )
    facts_path = run / "package" / "Test_licence_Deposit_Hypotheses_Facts.json"
    facts = json.loads(facts_path.read_text(encoding="utf-8"))
    facts["licence"]["barren_from_map"] = local.barren_rows
    facts_path.write_text(json.dumps(facts), encoding="utf-8")
    execute(spec, tmp_path / "local", database_run=database, hypotheses_run=run)

    def factor(folder: str) -> float:
        rankings = _table(tmp_path / folder / "package", "hole_rankings")
        own = rankings[(rankings.hole_id == "GRANITE") & (rankings.model == "porphyry_cu_mo")]
        return float(own["support_ratio_vs_barren"].iloc[0])

    # GRANITE logs granodiorite throughout: only barren ground's chance of a felsic intrusive
    # host moves, from the catalogue's row to the licence's own shares.
    generic = compiled.model.likelihoods["host_rock"]["barren_lithology"]["felsic_intrusive"]
    mapped = local.model.likelihoods["host_rock"]["barren_lithology"]["felsic_intrusive"]
    assert factor("local") / factor("generic") == pytest.approx(generic / mapped)
    checked = json.loads(
        (tmp_path / "local" / "package" / f"{STEM}_Facts.json").read_text(encoding="utf-8")
    )
    assert checked["licence"]["barren_from_map"]["source"] == "a test map"
    summary = (tmp_path / "local" / "package" / f"{STEM}_Summary.md").read_text("utf-8")
    assert "as the deposit-hypotheses run scored them" in summary


#: An L-shaped body in the vertical plane through northing 5,452,000, 10 m cells two deep across
#: it: a flat leg 20-30 m below a 900 m collar from easting 684,900 to 685,000 and an upright leg
#: at easting 684,990-685,000 down to 120 m. Its prism, the footprint of its columns between its
#: top (20 m) and base (120 m), also holds the ground under the flat leg, where it has no cell.
L_FOOTPRINT = box(684_900, 5_451_990, 685_000, 5_452_010)


def _l_cells():
    import numpy as np

    flat = [(east, 875.0) for east in np.arange(684_905.0, 685_000.0, 10.0)]
    upright = [(684_995.0, 900.0 - depth) for depth in np.arange(35.0, 120.0, 10.0)]
    return np.array(
        [(east, north, z) for east, z in flat + upright for north in (5_451_995.0, 5_452_005.0)]
    )


def _traces(holes: dict[str, tuple[float, float, float, float]]) -> pd.DataFrame:
    from mining_pipeline.core.drilling.crossings import hole_samples

    collars = pd.DataFrame(
        [
            {"hole_id": hole, "easting": east, "northing": 5_452_000.0, "elevation_m": 900.0,
             "azimuth_deg": azimuth, "dip_deg": dip, "length_m": length}
            for hole, (east, azimuth, dip, length) in holes.items()
        ]
    )  # fmt: skip
    return hole_samples(collars, 2.0)


def test_a_hole_crosses_a_body_only_through_its_own_cells():
    """A hole inside the L's prism that runs under its flat leg and stops short of its upright
    one does not cross it; one down the upright leg crosses it where the leg is; one through the
    flat leg crosses it there alone, where the prism had it reach the body's base."""

    import geopandas as gpd

    from mining_pipeline.core.drilling.crossings import bodies_crossed, body_crossings

    bodies = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"target": ["L body"], "depth_from_m": [20.0], "depth_to_m": [120.0]},
        geometry=[L_FOOTPRINT],
        crs=32649,
    )
    cells = pd.DataFrame(_l_cells(), columns=["easting", "northing", "elevation_m"]).assign(
        target="L body", cell_m=10.0
    )
    # BESIDE is collared 50 m west of the body and dips 45 degrees east, entering the prism
    # 50 m down, under the flat leg, and ending 100 m down at easting 684,950, 40 m short of
    # the upright leg; DOWN runs down the upright leg; FLAT goes through the flat leg 50 m west
    # of the upright one.
    samples = _traces(
        {
            "BESIDE": (684_850.0, 90.0, 45.0, 100.0 * 2**0.5),
            "DOWN": (684_995.0, 0.0, 90.0, 150.0),
            "FLAT": (684_945.0, 0.0, 90.0, 150.0),
        }
    )
    ground = dict.fromkeys(("BESIDE", "DOWN", "FLAT"), 900.0)

    def stretches(read):
        return {
            hole: list(zip(part.from_m, part.to_m, strict=True))
            for hole, part in read.groupby("hole_id")
        }

    read = body_crossings(samples, ground, bodies, cells)
    assert set(read.read_by) == {"cells"}
    assert stretches(read) == {"DOWN": [(20.0, 120.0)], "FLAT": [(20.0, 30.0)]}
    crossed = bodies_crossed(read)
    assert crossed == {"DOWN": ["L body"], "FLAT": ["L body"]}
    # Without cells the body is its prism: BESIDE crosses it and FLAT reaches its base.
    prism = body_crossings(samples, ground, bodies)
    assert set(prism.read_by) == {"footprint, top and base"}
    assert stretches(prism)["FLAT"] == [(20.0, 120.0)] and "BESIDE" in stretches(prism)


def test_a_hypotheses_run_s_body_cells_decide_which_bodies_a_hole_tests(tmp_path):
    """The run writes each body's own cells and the check reads the hole against them: SKARN,
    vertical at easting 685,000, runs inside the prisms of both L bodies but through the cells
    of the one whose upright leg it follows, 20-100 m down, and beside the other."""

    import numpy as np

    from mining_pipeline.engine.workflows.deposit_check import execute
    from mining_pipeline.products.deposit_hypotheses import read_results

    spec = _specification(tmp_path)
    licence = tmp_path / "test_deposit_priors.json"
    footprint = box(684_900, 5_451_990, 685_010, 5_452_010)
    # Moved 5 m east, the upright leg's cells are centred on SKARN.
    through = _l_cells() + [5.0, 0.0, 0.0]
    # The other L's upright leg stands 60 m west of SKARN; its flat leg lies below the hole's
    # 100 m, so SKARN passes inside its prism without meeting a cell of it.
    beside = np.array(
        [(east, north, 900.0 - depth) for east in np.arange(684_905.0, 685_010.0, 10.0)
         for north in (5_451_995.0, 5_452_005.0) for depth in (115.0,)]
        + [(684_935.0, north, 900.0 - depth) for north in (5_451_995.0, 5_452_005.0)
           for depth in np.arange(25.0, 115.0, 10.0)]
    )  # fmt: skip
    targets = [
        ("area", "Skarn belt", "Skarn belt", box(684_500, 5_451_500, 685_500, 5_452_500), 0.0,
         200.0, {"magnetic": ["direct"]}),
        ("body", "through L", None, footprint, 20.0, 120.0, {"magnetic": ["direct"]}),
        ("body", "beside L", None, footprint, 20.0, 120.0, {"magnetic": ["direct"]}),
    ]  # fmt: skip
    run = deposit_runs.hypotheses_run(
        tmp_path / "hypotheses",
        licence,
        targets,
        cells={"through L": (through, 10.0), "beside L": (beside, 10.0)},
    )
    written = read_results(run).body_cells
    assert written is not None
    assert sorted(set(written.target)) == ["beside L", "through L"]
    assert len(written) == len(through) + len(beside) and set(written.cell_m) == {10.0}
    database = deposit_runs.database_run(tmp_path / "database")
    result = execute(spec, tmp_path / "out", database_run=database, hypotheses_run=run)
    verdicts = _table(tmp_path / "out" / "package", "hole_verdicts")
    skarn = verdicts[verdicts.hole_id == "SKARN"]
    assert list(skarn.prediction) == ["licence priors", "Skarn belt", "through L"]
    crossed = _table(tmp_path / "out" / "package", "body_crossings")
    assert crossed.to_dict("records") == [
        {"hole_id": "SKARN", "target": "through L", "from_m": 20.0, "to_m": 100.0,
         "read_by": "cells"}
    ]  # fmt: skip
    assert result["body_crossings"]["read_by_cells"] == 1
    assert result["body_crossings"]["bodies_without_cells"] == []


def test_a_hypotheses_run_that_drew_no_body_or_no_area_is_read_with_that_layer_empty(tmp_path):
    """The package leaves an empty layer out of its GeoPackage, so a run that drew no body, or
    no area, is read with that layer empty, its fields and CRS kept, and checked as any other."""

    from mining_pipeline.engine.workflows.deposit_check import execute
    from mining_pipeline.products.deposit_hypotheses import LAYER_FIELDS, read_results

    spec = _specification(tmp_path)
    licence = tmp_path / "test_deposit_priors.json"
    area = ("area", "Skarn belt", "Skarn belt", box(684_500, 5_451_500, 685_500, 5_452_500), 0.0,
            200.0, {"magnetic": ["direct"]})  # fmt: skip
    body = ("body", "lone body", None, box(684_900, 5_451_990, 685_010, 5_452_010), 20.0, 120.0,
            {"magnetic": ["direct"]})  # fmt: skip
    areas_only = deposit_runs.hypotheses_run(tmp_path / "areas", licence, [area])
    read = read_results(areas_only)
    assert list(read.areas.target) == ["Skarn belt"] and read.bodies.empty
    assert list(read.bodies.columns) == [*LAYER_FIELDS["body"], "geometry"]
    assert read.bodies.crs.to_epsg() == deposit_runs.EPSG
    read = read_results(deposit_runs.hypotheses_run(tmp_path / "bodies", licence, [body]))
    assert read.areas.empty and list(read.bodies.target) == ["lone body"]
    assert list(read.areas.columns) == [*LAYER_FIELDS["area"], "geometry"]
    database = deposit_runs.database_run(tmp_path / "database")
    result = execute(spec, tmp_path / "out", database_run=database, hypotheses_run=areas_only)
    assert result["body_crossings"]["read_by_cells"] == 0
    assert result["body_crossings"]["bodies_without_cells"] == []


def test_the_outputs_are_a_package_the_licence_project_files_under_drilling(checked):
    import geopandas as gpd

    from mining_pipeline.products import licence_project

    _result, folder = checked
    for name in (".gpkg", ".xlsx", ".qgz", "_Facts.json", "_Summary.md", "_Index.json"):
        assert (folder / f"{STEM}{name}").is_file(), name
    collars = gpd.read_file(folder / f"{STEM}.gpkg", layer="collars")
    assert set(collars.hole_id) == {"SKARN", "GRANITE", "BLIND"}
    facts = json.loads((folder / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    assert "gross misses" in facts["qualification"]
    assert facts["runs"]["database_run"] == "database"
    summary = (folder / f"{STEM}_Summary.md").read_text(encoding="utf-8")
    assert "## Misses" in summary and "licence priors" in summary
    # The models read as weighted support ratios against barren ground and relative weights.
    assert (
        "| Weighted support ratio against barren ground | Relative weight (licence priors) |"
        in summary
    )
    assert "not probabilities of discovery" in facts["qualification"]
    assert facts["licence"]["barren"] == "barren_lithology"
    verdicts = _table(folder, "hole_verdicts")
    assert {"predicted_weight", "hole_top_support_ratio"} <= set(verdicts.columns)
    columns = [str(column) for column in verdicts.columns]
    assert not any("posterior" in column or "probability" in column for column in columns)
    package = licence_project.read_package(folder)
    assert (package.kind, package.category) == ("deposit check", "Drilling")


def test_the_operation_binds_its_runs_and_specification_and_writes_its_outputs(project, tmp_path):
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.deposit_check import DepositCheckSpec
    from mining_pipeline.engine.workflows.operations import resolve_operation

    assert operation_spec("drilling.deposit-check").native_keys == set(
        DepositCheckSpec.model_fields
    )
    cfg, register, work = project
    spec = _specification(tmp_path)
    database = deposit_runs.database_run(tmp_path / "database")
    invocation = work / "operation.json"
    invocation.write_text(
        json.dumps({"source_spec": str(spec), "inputs": {"database_run": str(database)}}),
        encoding="utf-8",
    )
    operation = resolve_operation("drilling.deposit-check", invocation)
    operation.bind_context(cfg, register)
    bound = {Path(item.path).resolve() for item in operation.input_candidates() if item.path}
    assert (tmp_path / "test_deposit_priors.json").resolve() in bound
    assert deposit_runs.CATALOGUE.resolve() in bound and deposit_runs.LIBRARY.resolve() in bound
    ctx = RunContext(cfg, register, run_id="operation-test")
    operation.run(ctx)
    assert all(item.decision is Decision.PASS for item in operation.qaqc(ctx).items)


def _hole(name: str, **levels: tuple[str, ...]):
    from mining_pipeline.core.drilling.deposit_check import HoleEvidence
    from mining_pipeline.core.interpretation.evidence_contract import (
        Observation,
    )

    return HoleEvidence(
        name, {kind: Observation(value, "test") for kind, value in levels.items()}, pd.DataFrame()
    )


#: A skarn hole: carbonate host, direct magnetics, chargeable (conductive or resistive).
SKARN_HOLE = {
    "host_rock": ("carbonate",),
    "magnetic": ("direct",),
    "ip": ("chargeable_conductive", "chargeable_resistive"),
}
#: A granite hole: felsic intrusive, inside the intrusion, ruling out direct magnetics and
#: chargeability and so allowing every other level of each.
GRANITE_HOLE = {
    "host_rock": ("felsic_intrusive",),
    "intrusion_proximity": ("inside",),
    "magnetic": ("halo", "adjacent", "absent"),
    "ip": ("adjacent_chargeable", "not_chargeable"),
}


def test_each_model_is_read_against_a_uniform_reference(tmp_path):
    import math

    from mining_pipeline.core.drilling.deposit_check import reference_check
    from mining_pipeline.core.interpretation.deposit_models import load_licence

    compiled = load_licence(deposit_runs.licence(tmp_path, PRIORS))
    table = reference_check([_hole("S", **SKARN_HOLE)], compiled).set_index("model")
    # Seven host classes, four magnetic levels, and two of four IP levels allowed: a level set
    # scores the number of its levels over the kind's.
    uniform = math.log(1 / 7) + math.log(1 / 4) + math.log(2 / 4)
    assert table["uniform_log_likelihood"].tolist() == pytest.approx([uniform] * 4)
    # With no other hole the null has no histogram to learn and is the uniform reference.
    assert table["null_log_likelihood"].tolist() == pytest.approx([uniform] * 4)
    # The Fe-Zn skarn row gives carbonate 0.55, direct 0.65 and the two chargeable levels 0.60.
    skarn = math.log(0.55) + math.log(0.65) + math.log(0.45 + 0.15)
    assert table.loc["fe_zn_skarn", "log_likelihood"] == pytest.approx(skarn)
    assert table.loc["fe_zn_skarn", "log_support_ratio_vs_uniform"] == pytest.approx(
        skarn - uniform
    )
    assert not table.loc["fe_zn_skarn", "below_uniform"]
    # A porphyry rates carbonate host 0.03: worse than the uniform guess.
    porphyry = math.log(0.03) + math.log(0.35) + math.log(0.25 + 0.4)
    assert table.loc["porphyry_cu_mo", "log_support_ratio_vs_uniform"] == pytest.approx(
        porphyry - uniform
    )
    assert table.loc["porphyry_cu_mo", "below_uniform"]
    assert (table["observed_kinds"] == 3).all()


def test_the_null_counts_the_other_holes_levels_after_one_shared_count(tmp_path):
    import math

    from mining_pipeline.core.drilling.deposit_check import reference_check
    from mining_pipeline.core.interpretation.deposit_models import load_licence

    compiled = load_licence(deposit_runs.licence(tmp_path, PRIORS))
    holes = [
        _hole("D", magnetic=("direct",)),
        _hole("R", magnetic=("halo", "adjacent", "absent")),
        _hole("C", host_rock=("carbonate",)),
    ]
    null = reference_check(holes, compiled).groupby("hole_id")["null_log_likelihood"].first()
    # D: a quarter count to each of the four levels, and R's observation a third to each it
    # allows, so direct, which no other hole showed, is 1/4 of 2 rather than impossible.
    assert null["D"] == pytest.approx(math.log(1 / 8))
    # R: D's observation adds one to direct, so the three levels R allows hold 3/4 of 2.
    assert null["R"] == pytest.approx(math.log(3 / 8))
    # C: no other hole observed its host rock, so that kind is scored as uniform.
    assert null["C"] == pytest.approx(math.log(1 / 7))


def test_greisen_beats_the_uniform_reference_on_granodiorite_holes_but_not_their_null(tmp_path):
    import math

    from mining_pipeline.core.drilling.deposit_check import reference_check
    from mining_pipeline.core.interpretation.deposit_models import load_licence

    # Ten granodiorite holes inside the intrusion and one in clastic rock beside it, nothing else
    # read. The greisen row (felsic host 0.80) is sharper than a uniform guess at the host nearly
    # every hole shows, but not than the holes' own histogram. Inside an intrusion is the felsic
    # host read again (the catalogue's given), for the models and the references alike, so it
    # scores one everywhere and decides nothing.
    priors = {"greisen": 0.2, "porphyry_cu_mo": 0.3, "barren_lithology": 0.5}
    compiled = load_licence(deposit_runs.licence(tmp_path, priors))
    holes = [
        _hole(f"H{i}", host_rock=("felsic_intrusive",), intrusion_proximity=("inside",))
        for i in range(10)
    ] + [_hole("P", host_rock=("clastic",), intrusion_proximity=("proximal",))]
    table = reference_check(holes, compiled)
    greisen = table[table["model"] == "greisen"].set_index("hole_id")
    uniform = math.log(1 / 7)
    # A common hole's other ten are nine felsic holes and one clastic: (9 + 1/7) of 11.
    common_null = math.log(64 / 77)
    common = math.log(0.8)
    assert greisen.loc["H0", "uniform_log_likelihood"] == pytest.approx(uniform)
    assert greisen.loc["H0", "null_log_likelihood"] == pytest.approx(common_null)
    assert greisen.loc["H0", "log_support_ratio_vs_uniform"] == pytest.approx(common - uniform)
    assert greisen.loc["H0", "log_support_ratio_vs_null"] == pytest.approx(common - common_null)
    # The clastic hole: no other hole is clastic, 1/7 of 11; outside an intrusion its band shares
    # the levels the link leaves free, none of which another hole showed, so a third each. Greisen
    # reads its proximity row without the inside share: 0.22 of 0.30.
    beside = math.log(0.06) + math.log(0.22 / 0.30)
    beside_null = math.log(1 / 77) + math.log(1 / 3)
    assert greisen.loc["P", "null_log_likelihood"] == pytest.approx(beside_null)
    assert greisen.loc["P", "uniform_log_likelihood"] == pytest.approx(
        math.log(1 / 7) + math.log(1 / 3)
    )
    assert greisen["below_uniform"].tolist() == [False] * 10 + [True]
    assert greisen["below_null"].tolist() == [True] * 10 + [False]
    # Over all eleven the null loses: the clastic hole shows a host no other hole shows, which
    # the null deems nearly impossible, and that one hole outweighs the ten it explains better.
    last = greisen.loc["P"]
    assert not last["cumulative_below_uniform"]
    assert not last["cumulative_below_null"]
    assert last["cumulative_log_support_ratio_vs_null"] == pytest.approx(
        10 * (common - common_null) + beside - beside_null
    )


def test_the_reference_takes_each_observation_at_its_family_weight(tmp_path):
    import math

    from mining_pipeline.core.drilling.deposit_check import Verdicts, compare, reference_check
    from mining_pipeline.core.interpretation.deposit_models import load_licence

    compiled = load_licence(deposit_runs.licence(tmp_path, PRIORS))
    levels = compiled.model.levels
    skarn, porphyry = "geochemistry:fe_zn_skarn", "geochemistry:porphyry_cu_mo"
    hole = _hole(
        "G",
        host_rock=("felsic_intrusive",),
        **{skarn: levels[skarn][:1], porphyry: levels[porphyry][:2]},
    )
    row = reference_check([hole], compiled).set_index("model")
    # The two suites are read from the same readings, so each counts half.
    expected = (
        math.log(1 / 7)
        + 0.5 * math.log(1 / len(levels[skarn]))
        + 0.5 * math.log(2 / len(levels[porphyry]))
    )
    assert row["uniform_log_likelihood"].iloc[0] == pytest.approx(expected)
    assert row["null_log_likelihood"].iloc[0] == pytest.approx(expected)
    assert row["effective_observations"].iloc[0] == pytest.approx(2.0)
    # Beside a second hole showing the same levels, the null weights each suite by half too.
    twice = reference_check([hole, hole], compiled).set_index("model")
    counted = (
        math.log((1 + 1 / 7) / 2)
        + 0.5 * math.log((1 + 1 / len(levels[skarn])) / 2)
        + 0.5 * math.log((1 + 2 / len(levels[porphyry])) / 2)
    )
    assert twice["null_log_likelihood"].iloc[0] == pytest.approx(counted)
    # The models' log-likelihoods are the ones the hole's support ratios are read from.
    verdicts = Verdicts.model_validate(
        {
            "miss_below": {"value": 0.1, "basis": "t"},
            "against_from_ratio": {"value": 20, "basis": "t"},
        }
    )
    summary, _rows = compare(hole, PRIORS, compiled, verdicts)
    for key, factor in summary["hole_support_ratios"].items():
        difference = row.loc[key, "log_likelihood"] - row.loc["barren_lithology", "log_likelihood"]
        assert math.exp(difference) == pytest.approx(factor)


def test_a_model_below_a_reference_over_the_holes_is_falsified_whatever_their_order(tmp_path):
    from mining_pipeline.core.drilling.deposit_check import reference_check
    from mining_pipeline.core.interpretation.deposit_models import load_licence

    compiled = load_licence(deposit_runs.licence(tmp_path, PRIORS))
    skarn, granite, empty = _hole("S", **SKARN_HOLE), _hole("G", **GRANITE_HOLE), _hole("E")
    forward = reference_check([skarn, empty, granite], compiled)
    backward = reference_check([granite, empty, skarn], compiled)

    def trace(table, model, column):
        return table[table["model"] == model][column].tolist()

    # Hole by hole the Fe-Zn skarn beats the uniform reference on the skarn hole and loses more
    # on the granite hole; the porphyry the other way round, though its gain on the granite hole
    # is the felsic host alone (inside the intrusion is that host read again) and does not make
    # up its loss on the skarn hole. A hole showing nothing adds nothing.
    assert trace(forward, "fe_zn_skarn", "below_uniform") == [False, False, True]
    assert trace(forward, "fe_zn_skarn", "cumulative_below_uniform") == [False, False, True]
    assert trace(backward, "fe_zn_skarn", "cumulative_below_uniform") == [True, True, True]
    assert trace(forward, "porphyry_cu_mo", "below_uniform") == [True, False, False]
    assert trace(forward, "porphyry_cu_mo", "cumulative_below_uniform") == [True, True, True]
    assert trace(backward, "porphyry_cu_mo", "cumulative_below_uniform") == [False, False, True]
    assert trace(forward, "fe_zn_skarn", "observed_kinds") == [3, 0, 4]
    assert trace(forward, "fe_zn_skarn", "order") == [1, 2, 3]
    # Each hole's null learns from every other hole, so it does not depend on the order either.
    null = {
        name: table.groupby("hole_id")["null_log_likelihood"].first().to_dict()
        for name, table in (("forward", forward), ("backward", backward))
    }
    assert null["forward"] == pytest.approx(null["backward"])
    # The sums over every hole do not depend on their order.
    for column in (
        "cumulative_log_support_ratio_vs_uniform",
        "cumulative_log_support_ratio_vs_null",
    ):
        final = forward[forward["order"] == 3].set_index("model")[column].to_dict()
        assert final == pytest.approx(
            backward[backward["order"] == 3].set_index("model")[column].to_dict()
        )
    last = forward[forward["order"] == 3].set_index("model")
    totals = last["cumulative_log_support_ratio_vs_uniform"].to_dict()
    assert totals["porphyry_cu_mo"] < totals["fe_zn_skarn"] < 0


def test_holes_are_taken_in_the_order_they_were_finished():
    from mining_pipeline.core.drilling.deposit_check import drilling_order

    collars = pd.DataFrame(
        {
            "hole_id": ["A", "B", "C", "D", "E"],
            "finished": ["2026-10-10 00:00:00", "2026-10-05 00:00:00", None, "2026-10-05", "?"],
        }
    )
    order, basis = drilling_order(collars)
    # B and D were finished the same day and keep the database's order; C and E have no
    # readable date and come last.
    assert order == ["B", "D", "A", "C", "E"]
    assert "finished" in basis and "2 without a readable finish date" in basis
    order, basis = drilling_order(collars.drop(columns="finished"))
    assert order == ["A", "B", "C", "D", "E"] and "collar order" in basis


def test_the_package_tables_and_summarises_the_models_against_both_references(checked):
    import math

    result, folder = checked
    table = _table(folder, "models_vs_references")
    assert list(table.columns[:2]) == ["order", "hole_id"]
    assert set(table.model) == set(PRIORS)
    # The run's database lists no finish dates, so the holes are taken in its collar order.
    assert list(dict.fromkeys(table.hole_id)) == ["SKARN", "GRANITE", "BLIND"]
    # The same evidence as the weighted support ratios against barren ground.
    skarn = table[table.hole_id == "SKARN"].set_index("model")["log_likelihood"]
    rankings = _table(folder, "hole_rankings")
    factor = rankings[(rankings.hole_id == "SKARN") & (rankings.model == "fe_zn_skarn")]
    assert math.exp(skarn["fe_zn_skarn"] - skarn["barren_lithology"]) == pytest.approx(
        factor["support_ratio_vs_barren"].iloc[0]
    )
    facts = json.loads((folder / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    references = facts["references"]
    assert references["order"] == ["SKARN", "GRANITE", "BLIND"]
    assert "collar order" in references["order_basis"]
    assert "Mern" in references["basis"] and "Perks' prior" in references["basis"]
    last = table[table.order == 3].set_index("model")
    for key, item in references["models"].items():
        for name in ("uniform", "null"):
            assert item[name]["log_support_ratio"] == pytest.approx(
                last.loc[key, f"cumulative_log_support_ratio_vs_{name}"]
            )
            assert item[name]["falsified"] == bool(last.loc[key, f"cumulative_below_{name}"])
            assert item[name]["holes_below"] == int(
                table[(table.model == key) & table[f"below_{name}"]].shape[0]
            )
    for name in ("uniform", "null"):
        falsified = sorted(
            key for key, item in references["models"].items() if item[name]["falsified"]
        )
        assert sorted(references["falsified"][name]) == falsified
        assert sorted(result["falsified"][name]) == falsified
    summary = (folder / f"{STEM}_Summary.md").read_text(encoding="utf-8")
    assert "## The deposit models against a uniform reference and the null" in summary


def test_a_table_naming_an_alteration_group_the_library_lacks_is_refused(tmp_path):
    from mining_pipeline.engine.workflows.deposit_check import execute

    spec = _specification(tmp_path)
    native = json.loads(spec.read_text(encoding="utf-8"))
    native["alteration"]["groups"]["garnet"] = ["garnet"]
    spec.write_text(json.dumps(native), encoding="utf-8")
    database = deposit_runs.database_run(tmp_path / "database")
    with pytest.raises(ValueError, match="groups the mineral-systems library lacks"):
        execute(spec, tmp_path / "out", database_run=database)


def _units():
    from mining_pipeline.core.interpretation.deposit_sources import RockUnit, RockUnits

    return RockUnits(
        units=(
            RockUnit(name="cover", tokens=("SOIL",), host=None),
            RockUnit(name="granite", tokens=("GD",), host="felsic_intrusive", intrusive=True),
            RockUnit(name="skarn", tokens=("SK",), host="carbonate"),
        ),
        basis="test",
    )


def _composites(stops, rock="GD"):
    return pd.DataFrame(
        {
            "hole_id": "H1",
            "from_m": [stop - 2.0 for stop in stops],
            "to_m": list(stops),
            "rock_class": rock,
            "logged_code": None,
        }
    )


def _host_metres(rocks):
    return rocks.groupby(["code_source", "host"])["metres"].sum().round(6).to_dict()


def test_a_logged_holes_rock_is_its_log_whatever_its_chemistry_covers():
    """Audit ML-03: a hole logged to 200 m, skarn from 60 to 90 m, whose chemistry made
    composites over its first 40 m only. Its logged host metres are the log's, the same with
    every composite or with none past 40 m; a composite fills only what no log covers; the
    hole's end clips a composite's nominal length; a stretch logged with two codes is filled by
    nothing; and with ``inferred`` off no host is read for unlogged core (ML-02)."""

    from mining_pipeline.core.drilling.deposit_check import classify_rocks

    log = pd.DataFrame(
        {
            "hole_id": "H1",
            "from_m": [0.0, 2.0, 60.0, 90.0, 120.0],
            "to_m": [2.0, 60.0, 90.0, 110.0, 200.0],
            "code": ["SOIL", "GD", "SK", "GD", ""],
            "conflict": [False, False, False, False, True],
        }
    )
    units = _units()
    whole = classify_rocks(_composites(range(2, 202, 2)), units, logged=log, depths={"H1": 199.0})
    short = classify_rocks(_composites(range(2, 42, 2)), units, logged=log, depths={"H1": 199.0})
    logged = {"felsic_intrusive": 58.0 + 20.0, "carbonate": 30.0}
    for rocks in (whole, short):
        own = _host_metres(rocks[rocks.code_source == "logged"])
        assert own == {("logged", host): metres for host, metres in logged.items()}
    # Only the gap 110-120 m is filled from the chemistry; the conflicting 120-199 m is not.
    filled = whole[whole.code_source != "logged"]
    assert filled[["from_m", "to_m"]].to_numpy().tolist() == [
        [110.0, 112.0], [112.0, 114.0], [114.0, 116.0], [116.0, 118.0], [118.0, 120.0]
    ]  # fmt: skip
    assert short[short.code_source != "logged"].empty
    # A composite past the hole's end is clipped to it, an unlogged hole's last bin too.
    unlogged = classify_rocks(
        _composites([2.0, 4.0]).assign(hole_id="H2"), units, logged=log, depths={"H2": 3.5}
    ).query("hole_id == 'H2'")
    assert unlogged.to_m.max() == 3.5 and unlogged.metres.sum() == pytest.approx(3.5)
    # With no inferred host, only the log counts.
    alone = classify_rocks(_composites(range(2, 202, 2)), units, logged=log, inferred=False)
    assert set(alone.code_source) == {"logged"}
    # A code the rock-unit table does not match is refused, not dropped.
    odd = log.assign(code=["SOIL", "GD", "BAS", "GD", ""])
    with pytest.raises(ValueError, match="BAS"):
        classify_rocks(_composites([2.0]), units, logged=odd)


def test_a_database_run_without_a_log_table_is_read_by_its_composites_as_before():
    from mining_pipeline.core.drilling.deposit_check import classify_rocks

    composites = _composites([2.0, 4.0, 6.0]).assign(logged_code=["SK", None, None])
    rocks = classify_rocks(composites, _units())
    assert rocks.code.tolist() == ["SK", "GD", "GD"]
    assert rocks.code_source.tolist() == ["logged", "pXRF rock class", "pXRF rock class"]
    assert classify_rocks(composites, _units(), inferred=False).code.tolist() == ["SK"]


def test_a_logged_share_says_it_is_of_the_rated_metres_not_of_the_hole():
    # Audit VAL-14: 3 m of magnetite ratings in a long hole decide the hole, and the words must
    # say the share is of the metres the log rates, the rest of the hole counting neither way.
    import pandas as pd

    from mining_pipeline.core.drilling.deposit_check import (
        HOLE_PRESENT,
        FeatureProxy,
        _response,
    )

    features = pd.DataFrame(
        {"hole_id": "H", "from_m": [100.0, 101.0, 102.0], "to_m": [101.0, 102.0, 103.0],
         "feature": "magnetite", "intensity": [2, 2, 1]}
    )  # fmt: skip
    proxy = FeatureProxy(features=("magnetite",), level=2, minimum_share=0.1, basis="test")
    found = _response(features, proxy, HOLE_PRESENT["magnetic"], "magnetic")
    assert found.levels == HOLE_PRESENT["magnetic"]
    assert "over 2 of the 3 m the log rates for it" in found.reason
    assert "core left unrated is not counted" in found.reason


@pytest.mark.parametrize(
    ("ratings", "drilled_m", "weight"),
    [
        # 3.5 rated metres of a 503 m hole: one magnetite-rich stretch decides it.
        ([(100.0, 103.5, 3)], 503.0, 3.5 / 503.0),
        # A hole rated over its whole length counts as one whole observation.
        ([(0.0, 250.0, 3), (250.0, 503.0, 0)], 503.0, 1.0),
        # Rated metres past the drilled length (a nominal last interval) count no more than one.
        ([(0.0, 260.0, 3), (260.0, 520.0, 0)], 503.0, 1.0),
        # Interval lengths that sum short of the drilled length only in their last places
        # (Nergui Undur's DTDH2605, 200.39999999999998 of 200.4 m) rate the whole hole.
        (
            [(0.0, 17.0, 3), (17.0, 34.0, 3), (34.0, 42.7, 0), (42.7, 182.6, 0), (182.6, 200.4, 0)],
            200.4,
            1.0,
        ),
    ],
)
def test_a_short_log_counts_as_the_share_of_the_hole_it_rates(ratings, drilled_m, weight):
    """Audit VAL-14: the level is judged on the metres the log rates, as before; with the
    hole's drilled length (``logged_support``) the observation counts as the share of the hole
    the log rates, the unrated rest neutral, and the method of record counts it whole."""

    from mining_pipeline.core.drilling.deposit_check import HOLE_PRESENT, FeatureProxy, _response

    features = pd.DataFrame(
        [
            {
                "hole_id": "H",
                "from_m": low,
                "to_m": high,
                "feature": "magnetite",
                "intensity": level,
            }
            for low, high, level in ratings
        ]
    )
    proxy = FeatureProxy(features=("magnetite",), level=2, minimum_share=0.1, basis="test")
    whole = _response(features, proxy, HOLE_PRESENT["magnetic"], "magnetic")
    rated = _response(features, proxy, HOLE_PRESENT["magnetic"], "magnetic", drilled_m)
    assert rated.levels == whole.levels == HOLE_PRESENT["magnetic"]
    assert whole.support is None and whole.weight == 1.0
    assert rated.support is not None and rated.support.unit == "logged metres"
    assert rated.weight == pytest.approx(weight)
    assert rated.measure["rated_share"] == pytest.approx(weight)
    if weight == 1.0:
        assert rated.weight == rated.measure["rated_share"] == 1.0
    assert "counts as that share of one observation" in rated.reason


def test_a_short_log_weighs_a_hole_by_the_share_it_rates_and_a_hole_of_no_length_reads_none(
    tmp_path,
):
    """Audit VAL-14 through the check: with ``logged_support`` a hole's logged minerals carry
    the share of its drilled length the log rates, and a hole whose length is unknown shows
    neither; off, the method of record's numbers are unchanged."""

    from mining_pipeline.engine.workflows.deposit_check import execute

    database = deposit_runs.database_run(tmp_path / "database")
    spec = _specification(tmp_path)
    collars = pd.read_csv(database / "csv" / "Collars.csv")
    # SKARN's log rates 100 m of a hole drilled to 400 m; GRANITE's length is not recorded.
    collars.loc[collars.hole_id == "SKARN", "length_m"] = 400.0
    collars.loc[collars.hole_id == "GRANITE", "length_m"] = float("nan")
    collars.to_csv(database / "csv" / "Collars.csv", index=False)
    execute(spec, tmp_path / "record", database_run=database)
    document = json.loads(spec.read_text(encoding="utf-8")) | {
        "logged_support": True,
        "standard_exceptions": {"logged_support": "test: the alternative off by default"},
    }
    supported = tmp_path / "supported.json"
    supported.write_text(json.dumps(document), encoding="utf-8")
    execute(supported, tmp_path / "support", database_run=database)
    before = _table(tmp_path / "record" / "package", "observations").set_index(
        ["hole_id", "evidence"]
    )
    after = _table(tmp_path / "support" / "package", "observations").set_index(
        ["hole_id", "evidence"]
    )
    assert before.loc[("SKARN", "magnetic"), "levels"] == after.loc[("SKARN", "magnetic"), "levels"]
    measure = json.loads(str(after.loc[("SKARN", "magnetic"), "measure"]))
    assert measure["rated_share"] == pytest.approx(0.25)
    assert after.loc[("GRANITE", "magnetic"), "status"] == "not observed"
    assert "drilled length is unknown" in str(after.loc[("GRANITE", "magnetic"), "reason"])
    assert before.loc[("GRANITE", "magnetic"), "status"] == "observed"
    weights = {
        name: _table(tmp_path / name / "package", "hole_rankings")
        .query("hole_id == 'SKARN'")
        .set_index("model")["relative_weight"]
        for name in ("record", "support")
    }
    # A quarter of an observation moves the skarn hole's weights less than a whole one does.
    assert weights["support"]["fe_zn_skarn"] < weights["record"]["fe_zn_skarn"]


def _alteration(rows):
    return pd.DataFrame(
        [
            {"hole_id": "H", "from_m": low, "to_m": high, "feature": feature, "intensity": level}
            for low, high, feature, level in rows
        ]
    )


def test_a_blank_reads_as_absent_only_where_its_interval_writes_the_group(tmp_path):
    """Audit VAL-15: sericite is rated at 0-10 m and chlorite only at 80-90 m, and the system
    needs both. The method of record reads the 0-10 m blank as no chlorite, since the log
    writes it elsewhere; ``per_interval`` leaves that interval undecided. A chlorite rated none
    at 0-10 m is a negative either way, and splitting an interval gains no decision."""

    from mining_pipeline.core.drilling.deposit_check import AlterationGroups, system_intervals

    groups = AlterationGroups(
        groups={"sericite": ("sericite",), "chlorite_epidote": ("chlorite",)},
        level=2,
        minimum_intervals=1,
        basis="test",
    )
    systems = {"phyllic": (("sericite", "chlorite_epidote"), 2)}

    def reaches(rows, per_interval):
        found = system_intervals(_alteration(rows), groups, systems, per_interval=per_interval)
        return {(low, high): value for _h, low, high, _s, value in found.itertuples(index=False)}

    blank = [(0.0, 10.0, "sericite", 3), (80.0, 90.0, "chlorite", 3)]
    assert reaches(blank, False) == {(0.0, 10.0): False, (80.0, 90.0): False}
    assert reaches(blank, True) == {(0.0, 10.0): None, (80.0, 90.0): None}
    rated = [*blank, (0.0, 10.0, "chlorite", 0)]
    assert reaches(rated, False)[(0.0, 10.0)] is False
    assert reaches(rated, True)[(0.0, 10.0)] is False
    split = [(0.0, 5.0, "sericite", 3), (5.0, 10.0, "sericite", 3), (80.0, 90.0, "chlorite", 3)]
    assert reaches(split, True) == {(0.0, 5.0): None, (5.0, 10.0): None, (80.0, 90.0): None}


def test_a_log_no_geologist_checked_is_named_beside_its_evidence_and_set_aside_on_request(
    tmp_path,
):
    """Audit VAL-13: every log's review status is recorded beside what it shows, unknown where
    the database run records none, and the method of record scores alike whatever the status.
    With ``checked_logs_only`` what an unchecked log shows is set aside: kept with its levels,
    never scored, and so never handed to the drilled update in place of the surface's reading;
    a hole with no log is untouched."""

    from mining_pipeline.engine.workflows.deposit_check import execute
    from mining_pipeline.products.deposit_check import read_results

    database = deposit_runs.database_run(tmp_path / "database")
    spec = _specification(tmp_path)
    execute(spec, tmp_path / "unknown", database_run=database)
    pd.DataFrame(
        {
            "hole_id": ["SKARN", "GRANITE"],
            "file": ["skarn.xlsx", "granite.xlsx"],
            "status": ["checked", "unchecked"],
            "reviewed_by": ["a geologist", None],
            "reviewed_on": ["2026-11-02", None],
            "basis": ["checked against the core", "typed from the logsheet, not checked"],
        }
    ).to_csv(database / "csv" / "Log_Review.csv", index=False)
    execute(spec, tmp_path / "recorded", database_run=database)
    document = json.loads(spec.read_text(encoding="utf-8")) | {
        "checked_logs_only": True,
        "standard_exceptions": {"checked_logs_only": "test: the alternative off by default"},
    }
    gated_spec = tmp_path / "gated.json"
    gated_spec.write_text(json.dumps(document), encoding="utf-8")
    execute(gated_spec, tmp_path / "gated", database_run=database)

    def seen(name):
        return _table(tmp_path / name / "package", "observations").set_index(
            ["hole_id", "evidence"]
        )

    def review(table, key):
        return json.loads(str(table.loc[key, "measure"])).get("log_review")

    unknown, recorded, gated = seen("unknown"), seen("recorded"), seen("gated")
    assert review(unknown, ("SKARN", "magnetic")) == "unknown"
    assert review(recorded, ("SKARN", "magnetic")) == "checked"
    assert review(recorded, ("GRANITE", "mineral_system:skarn")) == "unchecked"
    assert review(recorded, ("BLIND", "host_rock")) is None
    assert recorded["status"].equals(unknown["status"])
    rankings = {
        name: _table(tmp_path / name / "package", "hole_rankings")
        for name in ("unknown", "recorded", "gated")
    }
    pd.testing.assert_frame_equal(rankings["unknown"], rankings["recorded"])
    from_log = ["magnetic", "ip", "host_rock", "intrusion_proximity", "mineral_system:skarn"]
    for kind in from_log:
        assert gated.loc[("GRANITE", kind), "status"] == "set aside"
        assert gated.loc[("GRANITE", kind), "levels"] == recorded.loc[("GRANITE", kind), "levels"]
        assert gated.loc[("SKARN", kind), "status"] == recorded.loc[("SKARN", kind), "status"]
    assert gated.loc[("GRANITE", "geochemistry:fe_zn_skarn"), "status"] == "observed"
    blind = rankings["gated"].query("hole_id == 'BLIND'").reset_index(drop=True)
    pd.testing.assert_frame_equal(
        blind, rankings["recorded"].query("hole_id == 'BLIND'").reset_index(drop=True)
    )
    (tmp_path / "gated" / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.deposit-check"}), encoding="utf-8"
    )
    handed = read_results(tmp_path / "gated").observations("GRANITE")
    assert not set(from_log) & set(handed)
    assert "geochemistry:fe_zn_skarn" in handed
