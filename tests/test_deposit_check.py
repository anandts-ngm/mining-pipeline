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
    top = hole.sort_values("bayes_factor_vs_barren").index[-1]
    assert top == "fe_zn_skarn" == skarn["hole_top"]
    # The hole's Bayes factor of a model against barren ground is its weight's odds over the
    # priors' odds, and the best other model's ratio is the quotient of two of them.
    barren = hole.loc["barren_lithology"]
    assert barren["bayes_factor_vs_barren"] == 1.0
    skarn_row = hole.loc["fe_zn_skarn"]
    odds = (skarn_row["relative_weight"] / skarn_row["prior"]) / (
        barren["relative_weight"] / barren["prior"]
    )
    assert skarn_row["bayes_factor_vs_barren"] == pytest.approx(odds)
    assert skarn["alternative_ratio"] == pytest.approx(skarn_row["bayes_factor_vs_barren"])
    assert skarn["hole_top_bayes_factor"] == pytest.approx(skarn_row["bayes_factor_vs_barren"])
    assert result["predictions"] == 3


def test_a_level_the_prediction_gave_little_chance_is_a_miss(tmp_path):
    from mining_pipeline.core.drilling.deposit_check import HoleEvidence, Verdicts, compare
    from mining_pipeline.core.interpretation.deposit_evidence import Observation
    from mining_pipeline.core.interpretation.deposit_models import load_licence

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
    # The models read as Bayes factors against barren ground and relative weights.
    assert "| Bayes factor against barren ground | Relative weight (licence priors) |" in summary
    assert "not probabilities of discovery" in facts["qualification"]
    assert facts["licence"]["barren"] == "barren_lithology"
    verdicts = _table(folder, "hole_verdicts")
    assert {"predicted_weight", "hole_top_bayes_factor"} <= set(verdicts.columns)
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


def test_a_table_naming_an_alteration_group_the_library_lacks_is_refused(tmp_path):
    from mining_pipeline.engine.workflows.deposit_check import execute

    spec = _specification(tmp_path)
    native = json.loads(spec.read_text(encoding="utf-8"))
    native["alteration"]["groups"]["garnet"] = ["garnet"]
    spec.write_text(json.dumps(native), encoding="utf-8")
    database = deposit_runs.database_run(tmp_path / "database")
    with pytest.raises(ValueError, match="groups the mineral-systems library lacks"):
        execute(spec, tmp_path / "out", database_run=database)
