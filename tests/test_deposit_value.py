"""interpretation.deposit-value: deposits drawn from grade-tonnage models, valued by a declared
mine model, and mixed over each target's ranked types, from a finished deposit-hypotheses run."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError
from shapely.geometry import box

from mining_pipeline.core.economics import deposit_value as value
from mining_pipeline.core.economics.grade_tonnage import grade_tonnage_from
from mining_pipeline.core.economics.mine_economics import MineEconomics, load_economics
from mining_pipeline.core.qaqc import Decision
from tests.helpers import deposit_runs

ROOT = Path(__file__).resolve().parents[1]
REAL_ECONOMICS = ROOT / "config" / "methodology" / "mine_economics.json"
PRIORS = {
    "porphyry_cu_mo": 0.2,
    "polymetallic_vein": 0.15,
    "intrusion_related_gold": 0.15,
    "barren_lithology": 0.5,
}
STEM = "Test_licence_Deposit_Value"


def _sourced(number, **extra):
    return {"value": number, "source": "test", "review": "proposed", **extra}


def _surtax(brackets, **extra):
    return {
        "product": "concentrate",
        "brackets": [{"from_price": p, "rate": r} for p, r in brackets],
        "source": "test",
        "review": "proposed",
        **extra,
    }


def economics_document() -> dict:
    method = {"value": "open_pit", "source": "test", "review": "confirmed"}
    deep = {"value": "underground_bulk", "source": "test", "review": "confirmed"}
    stoped = {"value": "underground_selective", "source": "test", "review": "confirmed"}
    return {
        "schema": "mining-pipeline.mine-economics.v1",
        "status": "test",
        "currency": "USD",
        "prices": {
            "Cu": _sourced(10_000, unit="USD/t", period="test"),
            "Ag": _sourced(31.1034768, unit="USD/oz", period="test"),
            "Pb": _sourced(2_000, unit="USD/t", period="test"),
        },
        "royalty": {
            "base": _sourced(0.05),
            "surtax": {
                "Cu": _surtax([(0, 0.0), (5_000, 0.10), (9_000, 0.15)]),
                "Ag": _surtax([(0, 0.0)]),
                "Pb": _surtax([(0, 0.0), (1_500, 0.02)], benchmark_price=1_000),
            },
        },
        "mining": {
            "open_pit": _sourced(5.0),
            "underground_bulk": _sourced(10.0),
            "underground_selective": _sourced(50.0),
            "open_pit_maximum_depth_m": _sourced(300.0),
        },
        "deposit_models": {
            "porphyry_cu_mo": {
                "method": method,
                "underground_method": deep,
                "processing_cost_usd_per_t": _sourced(8.0),
                "recoveries": {"Cu": _sourced(0.8)},
            },
            "polymetallic_vein": {
                "method": stoped,
                "underground_method": stoped,
                "processing_cost_usd_per_t": _sourced(40.0),
                "recoveries": {"Ag": _sourced(0.9), "Pb": _sourced(0.0)},
            },
        },
    }


def test_draws_reproduce_the_printed_percentiles_and_the_share_reporting_a_by_product():
    library = grade_tonnage_from(deposit_runs.grade_tonnage_document())
    pit = value.draw_deposits(library.models["porphyry_cu_mo_2008"], 40_000, 1)
    assert np.quantile(pit.tonnage_mt, [0.1, 0.5, 0.9]) == pytest.approx([50, 200, 800], rel=0.04)
    assert np.quantile(pit.grades["Cu"], [0.1, 0.5, 0.9]) == pytest.approx(
        [0.3, 0.5, 0.8], rel=0.03
    )
    vein = value.draw_deposits(library.models["polymetallic_veins"], 40_000, 1)
    # A third of the vein deposits report lead; those that do follow the declared statistics.
    reported = vein.grades["Pb"][vein.grades["Pb"] > 0]
    assert len(reported) / 40_000 == pytest.approx(10 / 30, abs=0.01)
    assert np.log10(reported).mean() == pytest.approx(0.6, abs=0.01)
    assert "Appendix B" in vein.drawn_as["Pb"]
    # A model's draws depend on its key and the seed, not on what is drawn beside it.
    again = value.draw_deposits(library.models["porphyry_cu_mo_2008"], 40_000, 1)
    assert np.array_equal(pit.tonnage_mt, again.tonnage_mt)


def test_a_by_product_with_one_percentile_above_the_zeros_and_no_statistics_is_not_drawn():
    document = deposit_runs.grade_tonnage_document()
    lead = document["models"]["polymetallic_veins"]["grades"]["Pb"]
    del lead["statistics"]
    library = grade_tonnage_from(document)
    draws = value.draw_deposits(library.models["polymetallic_veins"], 100, 1)
    assert "Pb" not in draws.grades and "fewer than two" in draws.not_drawn["Pb"]


def test_a_tonne_of_ore_is_worth_its_recovered_metal_less_royalty_and_surtax():
    economics = MineEconomics.model_validate(economics_document())
    grades = {"Cu": np.array([1.0]), "Ag": np.array([100.0]), "Pb": np.array([5.0])}
    units = {"Cu": "%", "Ag": "g/t", "Pb": "%"}
    # Cu: 1 % of a tonne x 0.8 x 10,000 USD/t, less 5 % and the 15 % surtax above 9,000 USD/t.
    copper = 0.01 * 0.8 * 10_000 * (1 - 0.05 - 0.15)
    net = economics.net_per_tonne("porphyry_cu_mo", {"Cu": grades["Cu"]}, units)
    assert net == pytest.approx([copper])
    # Ag: 100 g is 100 / 31.1 oz at 31.1 USD/oz, recovered 90 %, less 5 %. Pb is recovered at 0.
    silver = 100 * 0.9 * (1 - 0.05)
    vein = {"Ag": grades["Ag"], "Pb": grades["Pb"]}
    assert economics.net_per_tonne("polymetallic_vein", vein, units) == pytest.approx([silver])
    # The Pb surtax is read at its declared benchmark price (1,000), below its first bracket.
    assert economics.royalty.surtax["Pb"].rate(economics.prices["Pb"].value) == 0.0
    assert economics.cost_per_tonne("porphyry_cu_mo", "open_pit") == 13.0


def test_a_deposit_too_deep_for_an_open_pit_is_mined_by_its_underground_method():
    economics = MineEconomics.model_validate(economics_document())
    assert economics.method("porphyry_cu_mo", None) == "open_pit"
    assert economics.method("porphyry_cu_mo", 120.0) == "open_pit"
    assert economics.method("porphyry_cu_mo", 300.0) == "underground_bulk"
    assert economics.method("polymetallic_vein", 10.0) == "underground_selective"
    assert economics.methods_of("porphyry_cu_mo") == ("open_pit", "underground_bulk")


def _broken(change):
    document = copy.deepcopy(economics_document())
    change(document)
    return document


@pytest.mark.parametrize(
    ("document", "message"),
    [
        (_broken(lambda d: d["prices"]["Cu"].pop("source")), "source"),
        (_broken(lambda d: d["prices"]["Cu"].update(unit="USD/lb")), "unit"),
        (_broken(lambda d: d["royalty"]["surtax"].pop("Pb")), "surtax of every priced"),
        (
            _broken(lambda d: d["royalty"]["surtax"]["Cu"]["brackets"].reverse()),
            "start at a price of 0",
        ),
        (_broken(lambda d: d["mining"].pop("underground_bulk")), "underground_bulk"),
        (
            _broken(
                lambda d: d["deposit_models"]["porphyry_cu_mo"]["underground_method"].update(
                    value="open_pit"
                )
            ),
            "underground method",
        ),
        (_broken(lambda d: d["royalty"]["base"].update(value=1.5)), "between 0 and 1"),
        (_broken(lambda d: d["prices"]["Ag"].update(review="maybe")), "review"),
    ],
)
def test_unsourced_or_malformed_economic_inputs_are_refused(document, message):
    with pytest.raises(ValidationError, match=message):
        MineEconomics.model_validate(document)


def test_a_deposit_model_the_economics_cannot_price_is_refused(tmp_path):
    economics = MineEconomics.model_validate(economics_document())
    with pytest.raises(ValueError, match="no mining method or costs for greisen"):
        economics.require("greisen", {"Sn": "%"})
    with pytest.raises(ValueError, match="no recovery of"):
        economics.require("porphyry_cu_mo", {"Cu": "%", "Mo": "%"})
    with pytest.raises(ValueError, match="price must be in USD/oz"):
        economics.require("porphyry_cu_mo", {"Cu": "g/t"})
    document = economics_document()
    document["deposit_models"]["porphyry_cu_mo"]["recoveries"]["Au"] = _sourced(0.7)
    with pytest.raises(ValueError, match="do not price"):
        MineEconomics.model_validate(document).require("porphyry_cu_mo", {"Au": "g/t"})
    with pytest.raises(ValueError, match="does not exist"):
        load_economics(tmp_path / "missing.json")
    assert set(economics.unconfirmed()) >= {"prices.Cu", "royalty.base", "mining.open_pit"}
    assert "deposit_models.porphyry_cu_mo.method" not in economics.unconfirmed()


def test_a_target_mixes_its_types_and_bounds_what_the_unvalued_types_leave_open():
    library = grade_tonnage_from(deposit_runs.grade_tonnage_document())
    economics = MineEconomics.model_validate(economics_document())
    pit = value.value_type(
        "porphyry_cu_mo", [library.models["porphyry_cu_mo_2008"]], economics, count=5_000, seed=3
    )
    # A pit grade of 0.5 % Cu nets about 30 USD/t against 13 USD/t of cost: nearly every draw pays.
    assert pit.summary("open_pit")["p_economic"] > 0.9
    assert (pit.value_usd["open_pit"] >= 0).all()
    types = {"porphyry_cu_mo": pit}
    row = value.target_value(
        {"porphyry_cu_mo": 0.4, "intrusion_related_gold": 0.25, "barren_lithology": 0.35},
        types,
        {"barren_lithology"},
        lambda key: "open_pit",
    )
    p_pays = pit.summary("open_pit")["p_economic"]
    assert row["p_economic_low"] == pytest.approx(0.4 * p_pays)
    assert row["p_economic_high"] == pytest.approx(0.4 * p_pays + 0.25)
    assert (row["weight_valued"], row["weight_worthless"], row["weight_not_valued"]) == (
        0.4,
        0.35,
        0.25,
    )
    assert row["value_mean_usd"] == pytest.approx(0.4 * pit.value_usd["open_pit"].mean())
    # Six tenths of the mixture is worth nothing, so its median is zero.
    assert row["value_p50_usd"] == 0.0 and row["value_p90_usd"] > 0
    rule = value.Decision(0.1, 1e6)
    assert rule(row) == "go"
    assert rule({**row, "p_economic_low": 0.05}) == "undecided"
    assert rule({**row, "p_economic_low": 0.05, "weight_not_valued": 0.05}) == "no-go"


def _value_inputs(tmp_path: Path):
    catalogue = deposit_runs.catalogue_with_library(tmp_path)
    licence = deposit_runs.licence(tmp_path, PRIORS, catalogue)
    targets = [
        ("area", "Porphyry ground", "Porphyry ground", box(0, 0, 1000, 1000), 0.0, 200.0,
         {"intrusion_proximity": ["inside"], "host_rock": ["felsic_intrusive"]}),
        ("area", "Vein ground", "Vein ground", box(2000, 0, 3000, 1000), 0.0, 200.0,
         {"intrusion_proximity": ["distal"], "ip": ["chargeable_conductive"]}),
        ("body", "deep body", "Porphyry ground", box(100, 100, 300, 300), 400.0, 700.0,
         {"magnetic": ["halo"]}),
    ]  # fmt: skip
    run = deposit_runs.hypotheses_run(tmp_path / "hypotheses", licence, targets)
    economics = tmp_path / "mine_economics.json"
    economics.write_text(json.dumps(economics_document()), encoding="utf-8")
    spec = {
        "project": "Test licence",
        "epsg": deposit_runs.EPSG,
        "hypotheses": licence.name,
        "economics": economics.name,
        "draws": 2_000,
        "seed": 7,
        "decision": {
            "minimum_probability": _sourced(0.1),
            "minimum_value_usd": _sourced(1e8),
        },
    }
    path = tmp_path / "deposit_value.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path, run


def test_every_area_and_body_of_the_run_is_valued_and_ranked(tmp_path):
    from mining_pipeline.engine.workflows.deposit_value import execute

    spec, run = _value_inputs(tmp_path)
    result = execute(spec, tmp_path / "out", hypotheses_run=run)
    folder = tmp_path / "out" / "package"
    areas = pd.read_csv(folder / "tables" / "area_values.csv")
    assert list(areas["rank"]) == [1, 2]
    assert areas["value_mean_usd"].is_monotonic_decreasing
    assert set(areas["decision"]) <= {"go", "undecided", "no-go"}
    bodies = pd.read_csv(folder / "tables" / "body_values.csv")
    assert list(bodies["target"]) == ["deep body"]
    kinds = pd.read_csv(folder / "tables" / "target_types.csv")
    deep = kinds[(kinds.target == "deep body") & (kinds.type == "porphyry_cu_mo")]
    # Its top lies below the open pit's 300 m, so the porphyry is valued by its bulk method.
    assert deep["method"].iloc[0] == "underground_bulk"
    irg = kinds[kinds.type == "intrusion_related_gold"]
    assert set(irg["valued"]) == {"not valued"} and irg["reason"].str.contains("no published").all()
    assert set(kinds[kinds.type == "barren_lithology"]["valued"]) == {"worthless"}
    types = pd.read_csv(folder / "tables" / "type_values.csv")
    skarn = types[types.type == "polymetallic_vein"]
    assert set(skarn["method"]) == {"underground_selective"}
    inputs = pd.read_csv(folder / "tables" / "economic_inputs.csv")
    assert inputs["source"].notna().all() and "prices.Cu" in set(inputs["input"])
    facts = json.loads((folder / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    assert facts["status"].startswith("PROVISIONAL")
    assert "decision.minimum_value_usd" in facts["economics"]["unconfirmed"]
    assert "not probabilities of discovery" in facts["qualification"]
    assert facts["types"]["polymetallic_vein"]["models"] == [
        "polymetallic_veins",
        "polymetallic_replacement",
    ]
    summary = (folder / f"{STEM}_Summary.md").read_text(encoding="utf-8")
    assert "Conditional value" in summary and "Intrusion-related gold" in summary
    assert result["status"] == facts["status"]
    # The types read as relative weights and Bayes factors against barren ground, as the
    # deposit-hypotheses run presents them, and P(economic) says what it is computed over.
    assert {"top_weight", "top_bayes_factor", "weight_not_valued"} <= set(areas.columns)
    assert not any("posterior" in column for column in (*areas.columns, *kinds.columns))
    assert {"relative_weight", "bayes_factor_vs_barren"} <= set(kinds.columns)
    barren = kinds[kinds.type == "barren_lithology"]
    assert set(barren["bayes_factor_vs_barren"]) == {1.0}
    assert "computed over the relative weights" in summary
    assert "computed over those relative weights" in facts["qualification"]


def test_a_run_ranked_with_other_priors_is_refused(tmp_path):
    from mining_pipeline.engine.workflows.deposit_value import execute

    spec, run = _value_inputs(tmp_path)
    licence = tmp_path / "test_deposit_priors.json"
    document = json.loads(licence.read_text(encoding="utf-8"))
    document["models"]["barren_lithology"]["prior"] = 0.6
    document["models"]["porphyry_cu_mo"]["prior"] = 0.1
    licence.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="other models or priors"):
        execute(spec, tmp_path / "out", hypotheses_run=run)


def test_the_licence_project_files_the_value_package_under_targeting(tmp_path):
    from mining_pipeline.engine.workflows.deposit_value import execute
    from mining_pipeline.products import licence_project

    spec, run = _value_inputs(tmp_path)
    execute(spec, tmp_path / "out", hypotheses_run=run)
    package = licence_project.read_package(tmp_path / "out" / "package")
    assert (package.kind, package.category) == ("deposit value", "Targeting")


def test_the_operation_binds_its_run_and_specification_and_writes_its_outputs(project, tmp_path):
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.deposit_value import DepositValueSpec
    from mining_pipeline.engine.workflows.operations import resolve_operation

    assert operation_spec("interpretation.deposit-value").native_keys == set(
        DepositValueSpec.model_fields
    )
    cfg, register, work = project
    spec, run = _value_inputs(tmp_path)
    invocation = work / "operation.json"
    invocation.write_text(
        json.dumps({"source_spec": str(spec), "inputs": {"hypotheses_run": str(run)}}),
        encoding="utf-8",
    )
    operation = resolve_operation("interpretation.deposit-value", invocation)
    operation.bind_context(cfg, register)
    bound = {Path(item.path).resolve() for item in operation.input_candidates() if item.path}
    assert {
        (tmp_path / "mine_economics.json").resolve(),
        (tmp_path / "grade_tonnage_models.json").resolve(),
        (tmp_path / "deposit_models.json").resolve(),
    } <= bound
    ctx = RunContext(cfg, register, run_id="operation-test")
    operation.run(ctx)
    report = operation.qaqc(ctx)
    # Every economic input is a proposal, so the run carries a pending qualification.
    assert {item.decision for item in report.items} == {Decision.PASS, Decision.PENDING}


@pytest.mark.licence_config
def test_the_declared_economics_price_every_valued_catalogue_model():
    from mining_pipeline.core.economics.grade_tonnage import load_grade_tonnage
    from mining_pipeline.core.interpretation.deposit_models import load_catalogue

    economics = load_economics(REAL_ECONOMICS)
    catalogue, _library = load_catalogue(deposit_runs.CATALOGUE)
    library = load_grade_tonnage(ROOT / "config" / "methodology" / "grade_tonnage_models.json")
    hypotheses = {key: model.model_dump() for key, model in catalogue.models.items()}
    for key, (models, _basis) in value.type_models(hypotheses, library).items():
        for model in models:
            economics.require(key, {c: grade.unit for c, grade in model.grades.items()})
    assert all(item.source for item in economics.values().values())
