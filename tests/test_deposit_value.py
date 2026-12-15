"""interpretation.deposit-value: deposits drawn from grade-tonnage models, valued by a declared
mine model, and mixed over each target's ranked types, from a finished deposit-hypotheses run."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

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


def _anchor(capital_usd: float, capacity_mtpa: float, exponent: float = 0.6) -> dict:
    return {
        "capital_usd": _sourced(capital_usd),
        "capacity_mtpa": _sourced(capacity_mtpa),
        "exponent": _sourced(exponent),
    }


def _taylor() -> dict:
    return {"coefficient": _sourced(0.014), "exponent": _sourced(0.75), "unit": "t/d"}


def _rates(low: float, high: float, reach_km: float) -> dict:
    return {"low": _sourced(low), "high": _sourced(high), "reach_km": _sourced(reach_km)}


#: The test's deposit densities: every deposit type of ``PRIORS`` holds a deposit somewhere, the
#: porphyry rarely (its deposits large), the vein and the gold more often.
DENSITIES = {
    "porphyry_cu_mo": _rates(4e-5, 3.5e-4, 1.0),
    "polymetallic_vein": _rates(0.0033, 0.04, 0.25),
    "intrusion_related_gold": _rates(4e-5, 3.5e-4, 1.0),
}


def certain(document: dict) -> dict:
    """``document`` with every deposit density so high that each test target holds a deposit of
    every type that explains it, so its values are the conditional ones: for tests of what the
    chance of a deposit does not change."""

    document["existence"]["densities"] = {
        key: _rates(1e3, 1e3, 1.0) for key in document["existence"]["densities"]
    }
    return document


def economics_document() -> dict:
    method = {"value": "open_pit", "source": "test", "review": "confirmed"}
    deep = {"value": "underground_bulk", "source": "test", "review": "confirmed"}
    stoped = {"value": "underground_selective", "source": "test", "review": "confirmed"}
    return {
        "schema": "mining-pipeline.mine-economics.v3",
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
        "production": {
            "open_pit": _taylor(),
            "underground_bulk": _taylor(),
            "underground_selective": _taylor(),
            "operating_days_per_year": _sourced(350.0),
        },
        "capital": {
            "mining": {
                "open_pit": _anchor(300e6, 10.0),
                "underground_bulk": _anchor(1e9, 10.0),
                "underground_selective": _anchor(100e6, 0.5),
            },
            "processing": {
                "flotation": _anchor(500e6, 10.0, exponent=0.7),
                "base_metal_plant": _anchor(150e6, 0.5),
            },
            "sustaining_usd_per_t": {
                "open_pit": _sourced(2.0),
                "underground_bulk": _sourced(3.0),
                "underground_selective": _sourced(10.0),
            },
            "closure_share_of_initial_capital": _sourced(0.05),
        },
        "finance": {
            "discount_rate": _sourced(0.08),
            "lead_time_years": _sourced(5.0),
            "construction_years": _sourced(2),
            "income_tax": {
                "currency": "MNT",
                "brackets": [
                    {"from_income": 0, "rate": 0.10},
                    {"from_income": 6e9, "rate": 0.15},
                    {"from_income": 10e9, "rate": 0.25},
                ],
                "source": "test",
                "review": "proposed",
            },
            "exchange_rate_per_usd": _sourced(3_000.0),
        },
        "decision": {
            "resource_floor": _sourced(0.2),
            "margin": _sourced(0.05),
            "exploration_floor": _sourced(0.1),
            "minimum_value_usd": _sourced(1e8),
        },
        "existence": {
            "decided_by": {"value": "low", "source": "test", "review": "proposed"},
            "densities": copy.deepcopy(DENSITIES),
        },
        "deposit_models": {
            "porphyry_cu_mo": {
                "method": method,
                "underground_method": deep,
                "processing_route": {"value": "flotation", "source": "test", "review": "proposed"},
                "processing_cost_usd_per_t": _sourced(8.0),
                "recoveries": {"Cu": _sourced(0.8)},
            },
            "polymetallic_vein": {
                "method": stoped,
                "underground_method": stoped,
                "processing_route": {
                    "value": "base_metal_plant",
                    "source": "test",
                    "review": "proposed",
                },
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


def _real_library():
    from mining_pipeline.core.economics.grade_tonnage import load_grade_tonnage

    return load_grade_tonnage(ROOT / "config" / "methodology" / "grade_tonnage_models.json")


def _regraded(model, extra=None):
    """``model`` with its grades in the reverse of the library's order, and ``extra`` added."""

    import dataclasses

    grades = dict(reversed(list(model.grades.items()))) | dict(extra or {})
    return dataclasses.replace(model, grades=grades)


def test_per_quantity_streams_draw_each_quantity_whatever_the_order_or_number_of_grades():
    """Audit ECO-04: with one stream for a model, each grade takes the random numbers of its
    place in the library, so reordering the library's keys or adding a metal moves every draw
    after it. Per-quantity streams (off by default) give each quantity its own, in a fixed
    order, so the draws depend on the model, the seed and the quantity alone."""

    model = _real_library().models["porphyry_cu_mo_2008"]
    shared = value.draw_deposits(model, 5_000, 1)
    # Off by default: the default options are today's draws.
    default = value.draw_deposits(model, 5_000, 1, value.DrawOptions())
    assert all(np.array_equal(shared.grades[c], default.grades[c]) for c in model.grades)
    moved = value.draw_deposits(_regraded(model), 5_000, 1)
    assert np.array_equal(shared.tonnage_mt, moved.tonnage_mt)
    assert not np.array_equal(shared.grades["Cu"], moved.grades["Cu"])

    own = value.DrawOptions(streams="per_quantity")
    first = value.draw_deposits(model, 5_000, 1, own)
    unpriced = {"Bi": model.grades["Au"]}
    for other in (_regraded(model), _regraded(model, unpriced)):
        again = value.draw_deposits(other, 5_000, 1, own)
        assert np.array_equal(first.tonnage_mt, again.tonnage_mt)
        assert all(np.array_equal(first.grades[c], again.grades[c]) for c in model.grades)
        assert list(again.grades) == sorted(again.grades)
    assert all("random numbers of its own" in text for text in first.drawn_as.values())
    assert not any("random numbers of its own" in text for text in shared.drawn_as.values())
    # The draws are new, from the same distributions.
    assert not np.array_equal(first.tonnage_mt, shared.tonnage_mt)
    for name, drawn in (("tonnage", first.tonnage_mt), ("Cu", first.grades["Cu"])):
        before = shared.tonnage_mt if name == "tonnage" else shared.grades["Cu"]
        assert np.quantile(drawn, [0.1, 0.5, 0.9]) == pytest.approx(
            np.quantile(before, [0.1, 0.5, 0.9]), rel=0.08
        )

    economics = load_economics(REAL_ECONOMICS)
    valued = [
        value.value_type("porphyry_cu_mo", [item], economics, count=2_000, seed=1, options=own)
        for item in (model, _regraded(model))
    ]
    for method in valued[0].value_usd:
        assert np.array_equal(valued[0].value_usd[method], valued[1].value_usd[method])


def test_a_declared_grade_dependence_reorders_a_grade_s_own_draws_against_tonnage():
    """Audit ECO-03: tonnage and grades are drawn independently, though a model's source may
    record a correlation (porphyry Cu-Mo: Mo grade against tonnage, r = -0.40, n = 51). A declared
    dependence (off by default) reorders the grade's own draws among the deposits reporting it
    so that their ranks follow the declared correlation with tonnage's (Iman and Conover 1982):
    every draw is kept, so each marginal is exactly as before."""

    model = _real_library().models["porphyry_cu_mo_2008"]
    source = "Singer, Berger and Moring (2008): r = -0.40, n = 51"
    plain = value.draw_deposits(model, 20_000, 1)
    declared = value.DrawOptions(
        dependence=(value.GradeDependence("porphyry_cu_mo_2008", "Mo", -0.4, source),)
    )
    joint = value.draw_deposits(model, 20_000, 1, declared)
    assert np.array_equal(plain.tonnage_mt, joint.tonnage_mt)
    for commodity in ("Cu", "Au", "Ag"):
        assert np.array_equal(plain.grades[commodity], joint.grades[commodity])
    assert np.array_equal(np.sort(plain.grades["Mo"]), np.sort(joint.grades["Mo"]))
    assert not np.array_equal(plain.grades["Mo"], joint.grades["Mo"])

    def log_correlation(draws, commodity):
        reported = draws.grades[commodity] > 0
        logs = np.log10(draws.tonnage_mt[reported]), np.log10(draws.grades[commodity][reported])
        return float(np.corrcoef(*logs)[0, 1])

    assert log_correlation(plain, "Mo") == pytest.approx(0.0, abs=0.03)
    assert log_correlation(joint, "Mo") == pytest.approx(-0.4, abs=0.03)
    assert "-0.4" in joint.drawn_as["Mo"] and source in joint.drawn_as["Mo"]
    # A by-product only some deposits report keeps its zeros where they were.
    gold = value.DrawOptions(
        dependence=(value.GradeDependence("porphyry_cu_mo_2008", "Au", 0.5, "test"),)
    )
    paired = value.draw_deposits(model, 20_000, 1, gold)
    assert np.array_equal(paired.grades["Au"] == 0, plain.grades["Au"] == 0)
    assert np.array_equal(np.sort(paired.grades["Au"]), np.sort(plain.grades["Au"]))
    assert log_correlation(paired, "Au") == pytest.approx(0.5, abs=0.04)
    # Another model's dependence leaves this one as it is.
    other = value.DrawOptions(dependence=(value.GradeDependence("climax_mo", "Mo", -0.4, "test"),))
    assert np.array_equal(
        value.draw_deposits(model, 20_000, 1, other).grades["Mo"], plain.grades["Mo"]
    )
    with pytest.raises(ValueError, match="between -1 and 1"):
        value.GradeDependence("porphyry_cu_mo_2008", "Mo", -1.0, source)
    with pytest.raises(ValueError, match="source"):
        value.GradeDependence("porphyry_cu_mo_2008", "Mo", -0.4, " ")
    with pytest.raises(ValueError, match="draws no grade of Zn"):
        value.draw_deposits(
            model,
            100,
            1,
            value.DrawOptions(
                dependence=(value.GradeDependence("porphyry_cu_mo_2008", "Zn", -0.4, "test"),)
            ),
        )


def test_the_draw_settings_are_off_by_default_and_recorded_with_the_run(tmp_path):
    from mining_pipeline.engine.workflows.deposit_value import DepositValueSpec, execute

    spec, run = _value_inputs(tmp_path)
    document = json.loads(spec.read_text(encoding="utf-8"))
    assert DepositValueSpec.model_validate(document).draw_options() == value.DrawOptions()
    execute(spec, tmp_path / "plain", hypotheses_run=run)
    document |= {
        "draw_streams": "per_quantity",
        "grade_dependence": [
            {
                "model": "polymetallic_veins",
                "commodity": "Ag",
                "log_correlation": -0.3,
                "source": "test",
            }
        ],
    }
    spec.write_text(json.dumps(document), encoding="utf-8")
    execute(spec, tmp_path / "joint", hypotheses_run=run)
    facts = {
        name: json.loads(
            (tmp_path / name / "package" / f"{STEM}_Facts.json").read_text(encoding="utf-8")
        )
        for name in ("plain", "joint")
    }
    assert facts["plain"]["settings"]["draw_streams"] == "shared"
    assert facts["plain"]["settings"]["grade_dependence"] == []
    assert facts["joint"]["settings"]["draw_streams"] == "per_quantity"
    assert facts["joint"]["settings"]["grade_dependence"][0]["log_correlation"] == -0.3
    summary = (tmp_path / "joint" / "package" / f"{STEM}_Summary.md").read_text(encoding="utf-8")
    assert "polymetallic_veins Ag" in summary and "independently" not in summary
    plain = (tmp_path / "plain" / "package" / f"{STEM}_Summary.md").read_text(encoding="utf-8")
    assert "independently" in plain
    document["grade_dependence"][0]["commodity"] = "Zn"
    spec.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="draws no grade of Zn"):
        execute(spec, tmp_path / "wrong", hypotheses_run=run)
    document["grade_dependence"][0] |= {"commodity": "Ag", "model": "no_such_model"}
    spec.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="no_such_model"):
        execute(spec, tmp_path / "unknown", hypotheses_run=run)


def test_no_draw_passes_its_ceiling_and_draws_beyond_it_are_redrawn_not_clipped():
    from statistics import NormalDist

    library = grade_tonnage_from(deposit_runs.grade_tonnage_document())
    vein = value.draw_deposits(library.models["polymetallic_veins"], 40_000, 1)
    # No maximum is recorded for the vein, so each quantity stops at the fitted distribution's
    # declared 0.99 quantile: tonnage and Ag through their printed percentiles, Pb (reported by
    # a third) through its log statistics.
    z99 = NormalDist().inv_cdf(0.99) / NormalDist().inv_cdf(0.9)
    assert vein.tonnage_mt.max() <= 0.1 * 10**z99 * (1 + 1e-9)
    assert vein.grades["Ag"].max() <= 400 * 4**z99 * (1 + 1e-9)
    assert vein.grades["Pb"].max() <= 10 ** (0.6 + 0.3 * NormalDist().inv_cdf(0.99)) * (1 + 1e-9)
    assert "0.99 quantile" in vein.drawn_as["tonnage"]

    document = deposit_runs.grade_tonnage_document()
    tonnage = document["models"]["porphyry_cu_mo_2008"]["tonnage"]
    tonnage["maximum"] = {"value": 1e9, "source": "far beyond any draw"}
    free = value.draw_deposits(
        grade_tonnage_from(document).models["porphyry_cu_mo_2008"], 40_000, 1
    ).tonnage_mt
    tonnage["maximum"] = {"value": 1000.0, "source": "the largest deposit"}
    bounded = value.draw_deposits(
        grade_tonnage_from(document).models["porphyry_cu_mo_2008"], 40_000, 1
    )
    capped = bounded.tonnage_mt
    within = free <= 1000.0
    # The draws within the ceiling are kept; those beyond it are drawn again between the printed
    # 90th percentile (800 Mt) and the ceiling, spread there rather than piled at the ceiling.
    assert np.array_equal(capped[within], free[within]) and capped.max() <= 1000.0
    assert 0.03 < (~within).mean() < 0.15
    assert (capped[~within] > 800.0).all()
    assert (capped[~within] > 999.0).mean() < 0.01
    assert "largest recorded deposit (the largest deposit)" in bounded.drawn_as["tonnage"]
    assert "printed 90th percentile" in bounded.drawn_as["tonnage"]


def test_truncating_keeps_every_printed_percentile_below_the_ceiling():
    from mining_pipeline.core.economics.grade_tonnage import load_grade_tonnage

    library = load_grade_tonnage(ROOT / "config" / "methodology" / "grade_tonnage_models.json")
    # Low-F porphyry Mo: the largest deposit (1,510 Mt, 0.181 % Mo) lies above the printed 90th
    # percentile, so all three printed percentiles of tonnage and grade are reproduced.
    low_f = value.draw_deposits(library.models["porphyry_mo_low_f"], 100_000, 1)
    assert np.quantile(low_f.tonnage_mt, [0.1, 0.5, 0.9]) == pytest.approx([16, 94, 560], rel=0.02)
    assert low_f.tonnage_mt.max() <= 1510
    assert np.quantile(low_f.grades["Mo"], [0.1, 0.5, 0.9]) == pytest.approx(
        [0.055, 0.085, 0.13], rel=0.01
    )
    assert low_f.grades["Mo"].max() <= 0.181
    # Climax Mo: the largest deposit (800 Mt) lies below the curve's printed 90th percentile
    # (890 Mt), so the 10th and 50th are reproduced and the 90th falls under the ceiling.
    climax = value.draw_deposits(library.models["climax_mo"], 100_000, 1)
    assert np.quantile(climax.tonnage_mt, [0.1, 0.5]) == pytest.approx([46, 200], rel=0.02)
    assert climax.tonnage_mt.max() <= 800
    assert 200 < np.quantile(climax.tonnage_mt, 0.9) < 800
    assert "printed 50th percentile" in climax.drawn_as["tonnage"]

    # A by-product a third of the deposits report, stopped at a largest deposit of 7 % Pb: the
    # printed 90th percentile of all deposits is the 70th of those reporting, and the grades up
    # to it are those of the fitted lognormal (log10 mean 0.6, standard deviation 0.3).
    document = deposit_runs.grade_tonnage_document()
    lead = document["models"]["polymetallic_veins"]["grades"]["Pb"]
    lead["maximum"] = {"value": 7.0, "source": "the largest deposit"}
    vein = value.draw_deposits(grade_tonnage_from(document).models["polymetallic_veins"], 60_000, 1)
    reported = vein.grades["Pb"][vein.grades["Pb"] > 0]
    assert reported.max() <= 7.0
    assert np.quantile(reported, [0.5, 0.7]) == pytest.approx(
        [10**0.6, 10 ** (0.6 + 0.3 * 0.5244)], rel=0.03
    )


def test_a_by_product_with_one_percentile_above_the_zeros_and_no_statistics_is_not_drawn():
    document = deposit_runs.grade_tonnage_document()
    lead = document["models"]["polymetallic_veins"]["grades"]["Pb"]
    del lead["statistics"]
    library = grade_tonnage_from(document)
    draws = value.draw_deposits(library.models["polymetallic_veins"], 100, 1)
    assert "Pb" not in draws.grades and "fewer than two" in draws.not_drawn["Pb"]


def test_a_by_product_with_three_printed_percentiles_above_the_zeros_meets_all_three():
    """A grade nearly every deposit reports (copper in a massive sulphide) can print all three
    percentiles above its zeros; the draws meet each, as a tonnage's do, however skewed."""

    document = deposit_runs.grade_tonnage_document()
    lead = document["models"]["polymetallic_veins"]["grades"]["Pb"]
    del lead["statistics"]
    lead.update(p10=1.0, p50=2.0, p90=8.0, deposits_reporting=29)
    library = grade_tonnage_from(document)
    draws = value.draw_deposits(library.models["polymetallic_veins"], 200_000, 1)
    assert np.quantile(draws.grades["Pb"], [0.1, 0.5, 0.9]) == pytest.approx(
        [1.0, 2.0, 8.0], rel=0.02
    )
    assert (draws.grades["Pb"] > 0).mean() == pytest.approx(29 / 30, abs=0.002)
    assert "two-piece lognormal through the percentiles above the zeros" in draws.drawn_as["Pb"]


def test_the_cu_skarn_distal_and_massive_sulphide_models_reproduce_their_printed_percentiles():
    """Cu skarn (18b), distal disseminated Ag-Au (19c) and the bimodal-mafic and mafic massive
    sulphide models of 2009: every printed percentile below its ceiling is met, a by-product
    with Appendix B statistics follows them, and no draw passes its largest deposit."""

    from mining_pipeline.core.economics.grade_tonnage import load_grade_tonnage

    library = load_grade_tonnage(ROOT / "config" / "methodology" / "grade_tonnage_models.json")
    count = 200_000
    levels = [0.1, 0.5, 0.9]

    skarn = value.draw_deposits(library.models["cu_skarn"], count, 1)
    assert np.quantile(skarn.tonnage_mt, levels) == pytest.approx([0.034, 0.56, 9.2], rel=0.02)
    assert np.quantile(skarn.grades["Cu"], levels) == pytest.approx([0.7, 1.7, 4.0], rel=0.01)
    assert skarn.tonnage_mt.max() <= 100 and skarn.grades["Cu"].max() <= 7.04
    # Ag and Au, which 15 and 16 of the 64 deposits report, follow Appendix B's log statistics.
    for commodity, reporting, mean in (("Ag", 15, 1.331), ("Au", 16, 0.2496)):
        reported = skarn.grades[commodity][skarn.grades[commodity] > 0]
        assert len(reported) / count == pytest.approx(reporting / 64, abs=0.005)
        assert np.median(np.log10(reported)) == pytest.approx(mean, abs=0.01)

    # Cove's 81 Mt, Star Pointer's 4.8 g/t Au and Hardshell's 245 g/t Ag lie below the curves'
    # printed 90th percentiles, so the lower percentiles are met and the 90th falls under the
    # ceiling, as Climax Mo's does.
    distal = value.draw_deposits(library.models["distal_disseminated_ag_au"], count, 1)
    assert np.quantile(distal.tonnage_mt, [0.1, 0.5]) == pytest.approx([0.67, 7.4], rel=0.02)
    assert np.quantile(distal.grades["Ag"], [0.1, 0.5]) == pytest.approx([5.9, 42], rel=0.02)
    assert np.quantile(distal.grades["Au"], 0.5) == pytest.approx(1.1, rel=0.02)
    assert (distal.grades["Au"] > 0).mean() == pytest.approx(0.7, abs=0.005)
    assert distal.tonnage_mt.max() <= 81 and 7.4 < np.quantile(distal.tonnage_mt, 0.9) < 81
    assert distal.grades["Ag"].max() <= 245 and distal.grades["Au"].max() <= 4.8

    bimodal = value.draw_deposits(library.models["vms_bimodal_mafic_2009"], count, 1)
    assert np.quantile(bimodal.tonnage_mt, levels) == pytest.approx([0.14, 1.9, 31], rel=0.02)
    # Copper, which 267 of the 272 deposits report, meets all three of its printed percentiles.
    assert np.quantile(bimodal.grades["Cu"], levels) == pytest.approx([0.35, 1.4, 3.5], rel=0.02)
    for commodity, printed in (("Zn", [1.7, 8.2]), ("Au", [0.24, 2.5]), ("Ag", [9.5, 59])):
        drawn = np.quantile(bimodal.grades[commodity], [0.5, 0.9])
        assert drawn == pytest.approx(printed, rel=0.02), commodity
    assert set(bimodal.not_drawn) == {"Pb"} and bimodal.tonnage_mt.max() <= 469

    mafic = value.draw_deposits(library.models["vms_mafic_2009"], count, 1)
    assert np.quantile(mafic.tonnage_mt, levels) == pytest.approx([0.03, 0.74, 15], rel=0.02)
    assert np.quantile(mafic.grades["Cu"], levels) == pytest.approx([0.61, 1.7, 4.1], rel=0.02)
    assert set(mafic.not_drawn) == {"Zn", "Pb", "Au", "Ag"} and mafic.tonnage_mt.max() <= 67.1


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


def _annuity_exactly(rate: str, years: str):
    from decimal import Decimal, localcontext

    with localcontext() as context:
        context.prec = 400
        r, n = Decimal(rate), Decimal(years)
        return float(n if r == 0 else (1 - (1 + r) ** -n) / r)


@pytest.mark.parametrize("years", ["20", "5.5", "0.25", "60"])
def test_the_annuity_is_exact_on_both_sides_of_zero_where_the_formula_as_written_is_not(years):
    """NUM-01: the annuity written as it reads, ``(1 - (1 + r)^-L) / r``, subtracts two nearly
    equal powers at small rates; the annuity of record (the stable form, the method since the
    owner's decision of 15 December 2026) is accurate to rounding there and everywhere."""

    from mining_pipeline.core.economics.cash_flow import annuity, present_value

    for rate in ("0", "1e-300", "1e-15", "1e-12", "1e-9", "1e-6", "0.08", "0.35"):
        exact = _annuity_exactly(rate, years)
        assert float(annuity(float(rate), float(years))) == pytest.approx(exact, rel=1e-14, abs=0)
    # The counterexample: the formula as written is 9e-5 too large at 1e-12 over 20 years, and
    # at ordinary rates the two forms agree to rounding.
    if years == "20":
        written = (1.0 - (1.0 + 1e-12) ** -20.0) / 1e-12
        assert written / _annuity_exactly("1e-12", "20") - 1 > 8e-5
    written = (1.0 - 1.08 ** -float(years)) / 0.08
    assert float(annuity(0.08, float(years))) == pytest.approx(written, rel=1e-14)
    mine: dict[str, Any] = {
        "capital": 100.0,
        "construction_years": 2,
        "life": float(years),
        "closure": 10.0,
    }
    dated = present_value(1e-12, annual=30.0, lead_years=0.0, **mine)
    assert dated == pytest.approx(present_value(0.0, annual=30.0, lead_years=0.0, **mine))


def test_a_mine_is_worth_its_cash_flows_discounted_to_the_decision():
    from mining_pipeline.core.economics.cash_flow import annuity, internal_rate, present_value

    # 100 spent over two years, then 30 a year for five years, and 10 to close at the end.
    flows = [-50, -50, 30, 30, 30, 30, 30 - 10]
    explicit = sum(flow / 1.1 ** (year + 1) for year, flow in enumerate(flows))
    mine: dict[str, Any] = {"capital": 100.0, "construction_years": 2, "life": 5.0, "closure": 10.0}
    assert present_value(0.1, annual=30.0, lead_years=0.0, **mine) == pytest.approx(explicit)
    # Construction starting three years after the decision: the same flows three years later.
    later = sum(flow / 1.1 ** (year + 4) for year, flow in enumerate(flows))
    assert present_value(0.1, annual=30.0, lead_years=3.0, **mine) == pytest.approx(later)
    # A life that is not a whole number of years is discounted as an annuity of that length.
    assert annuity(0.1, 5.5) == pytest.approx((1 - 1.1**-5.5) / 0.1)
    assert annuity(0.0, 5.5) == pytest.approx(5.5)
    rates = internal_rate(annual=np.array([30.0, -1.0, 1e6]), **mine)
    assert present_value(rates[0], annual=30.0, lead_years=0.0, **mine) == pytest.approx(
        0.0, abs=1e-6
    )
    # Worth more than nothing at 10 %, so it returns more than 10 %.
    assert explicit > 0 and 0.1 < rates[0] < 0.2
    # A mine that never repays its capital has no internal rate of return; one still worth
    # more than nothing at 1,000 % a year returns more than the search reaches.
    assert np.isnan(rates[1]) and np.isinf(rates[2])
    # A long, marginal life whose closure exceeds two years' cash: rates below zero weigh the
    # closure above everything before it, so the value changes sign twice; the rate of return
    # is the one above zero.
    marginal = {"capital": 1000.0, "construction_years": 2, "life": 40.0, "closure": 68.0}

    def worth(rate):
        return present_value(
            rate,
            capital=1000.0,
            construction_years=2,
            annual=30.0,
            life=40.0,
            closure=68.0,
            lead_years=0.0,
        )

    assert worth(-0.5) < 0 < worth(0.0)
    rate = internal_rate(annual=30.0, **marginal)
    assert 0 < rate < 0.08
    assert worth(rate) == pytest.approx(0, abs=1e-6)


def test_income_tax_charges_each_bracket_on_its_own_part_of_a_years_income():
    economics = MineEconomics.model_validate(economics_document())
    # At 3,000 MNT to the dollar: 10 % on the first MNT 6 billion (USD 2 million), 15 % on the
    # next 4 billion (USD 1.33 million), 25 % above MNT 10 billion.
    tax = economics.income_tax_usd(np.array([-5e6, 1e6, 3e6, 10e6]))
    upper = 10e9 / 3_000
    assert tax == pytest.approx(
        [
            0.0,
            0.1e6,
            0.1 * 2e6 + 0.15 * 1e6,
            0.1 * 2e6 + 0.15 * (upper - 2e6) + 0.25 * (10e6 - upper),
        ]
    )


def test_a_drawn_deposit_is_valued_as_a_mine_its_tonnage_sizes():
    from mining_pipeline.core.economics.cash_flow import value_projects

    economics = MineEconomics.model_validate(economics_document())
    mine = value_projects(
        economics, "porphyry_cu_mo", "open_pit", np.array([1e8]), np.array([30.0])
    )
    # Taylor's rule: 0.014 t a day per tonne^0.75 for 350 days, 4.9 Mt a year for 20.4 years.
    rate = 0.014 * 1e8**0.75 * 350
    life = 1e8 / rate
    assert mine.rate_tpy == pytest.approx([rate]) and mine.life_years == pytest.approx([life])
    # The pit's and the flotation plant's study capital, each at 10 Mt a year, scaled by the
    # power each declares.
    capital = 300e6 * (rate / 10e6) ** 0.6 + 500e6 * (rate / 10e6) ** 0.7
    assert mine.initial_capital_usd == pytest.approx([capital])
    # 30 USD/t net, less 13 USD/t of mining and processing and 2 USD/t of sustaining capital.
    annual = rate * (30.0 - 13.0 - 2.0)
    taxable = annual - capital / life
    upper = 10e9 / 3_000
    assert taxable > upper
    tax = 0.10 * 2e6 + 0.15 * (upper - 2e6) + 0.25 * (taxable - upper)
    assert mine.income_tax_usd == pytest.approx([tax])
    discount = 1 / 1.08

    def worth(flow: float) -> float:
        building = capital / 2 * (discount + discount**2)
        producing = flow * (1 - discount**life) / 0.08 * discount**2
        return producing - building - 0.05 * capital * discount ** (2 + life)

    # Valued at the decision, the declared five years before construction starts.
    assert mine.npv_pre_tax_usd == pytest.approx([worth(annual) * discount**5])
    assert mine.npv_after_tax_usd == pytest.approx([worth(annual - tax) * discount**5])
    assert mine.npv_after_tax_at_construction_usd == pytest.approx([worth(annual - tax)])
    assert mine.irr_after_tax[0] < mine.irr_pre_tax[0]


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
        (_broken(lambda d: d.pop("production")), "production"),
        (_broken(lambda d: d.pop("decision")), "decision"),
        (_broken(lambda d: d["decision"].pop("resource_floor")), "resource_floor"),
        (_broken(lambda d: d["decision"].pop("margin")), "margin"),
        (_broken(lambda d: d["decision"].pop("exploration_floor")), "exploration_floor"),
        (_broken(lambda d: d["decision"]["resource_floor"].pop("source")), "source"),
        (_broken(lambda d: d["decision"]["margin"].update(value=-0.05)), "between 0 and 1"),
        (
            _broken(lambda d: d["decision"]["exploration_floor"].update(value=0.2)),
            "exploration floor must lie below the resource floor",
        ),
        (
            _broken(lambda d: d["decision"]["exploration_floor"].update(value=0.3)),
            "exploration floor must lie below the resource floor",
        ),
        (
            _broken(lambda d: d["decision"]["resource_floor"].update(value=0.98)),
            "plus its margin must not exceed 1",
        ),
        (
            _broken(lambda d: d["decision"].update(minimum_probability=_sourced(0.1))),
            "minimum_probability",
        ),
        (_broken(lambda d: d["capital"]["mining"].pop("open_pit")), "open_pit"),
        (
            _broken(lambda d: d["capital"]["processing"]["flotation"]["capital_usd"].pop("source")),
            "source",
        ),
        (
            _broken(
                lambda d: d["capital"]["processing"]["flotation"]["exponent"].update(value=1.2)
            ),
            "exponent",
        ),
        (
            _broken(
                lambda d: d["deposit_models"]["porphyry_cu_mo"]["processing_route"].update(
                    value="heap_leach"
                )
            ),
            "capital of every processing route",
        ),
        (_broken(lambda d: d["production"].pop("operating_days_per_year")), "operating_days"),
        (_broken(lambda d: d["finance"]["construction_years"].update(value=1.5)), "whole"),
        (_broken(lambda d: d["finance"]["discount_rate"].update(value=0.0)), "positive"),
        (
            _broken(lambda d: d["finance"]["income_tax"]["brackets"].reverse()),
            "start at an income of 0",
        ),
        (_broken(lambda d: d.pop("existence")), "existence"),
        (
            _broken(lambda d: d["existence"]["densities"]["porphyry_cu_mo"]["low"].pop("source")),
            "source",
        ),
        (
            _broken(
                lambda d: d["existence"]["densities"]["porphyry_cu_mo"]["low"].update(value=1.0)
            ),
            "low deposit density must not exceed its high one",
        ),
        (
            _broken(
                lambda d: d["existence"]["densities"]["porphyry_cu_mo"]["high"].update(value=0.0)
            ),
            "positive",
        ),
        (_broken(lambda d: d["existence"]["densities"]["porphyry_cu_mo"].pop("reach_km")), "reach"),
        (_broken(lambda d: d["existence"]["decided_by"].update(value="median")), "decided_by"),
        (_broken(lambda d: d.update(schema="mining-pipeline.mine-economics.v2")), "schema"),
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
    # A pit grade of 0.5 % Cu nets about 30 USD/t against 13 USD/t of cost, but the small and
    # poor draws do not repay their capital.
    mine = pit.projects["open_pit"]
    assert 0.3 < pit.summary("open_pit")["p_economic"] < 0.95
    assert (pit.economic["open_pit"] == (mine.npv_after_tax_usd > 0)).all()
    assert (pit.value_usd["open_pit"] == np.maximum(mine.npv_after_tax_usd, 0.0)).all()
    assert (mine.npv_after_tax_usd <= mine.npv_pre_tax_usd).all()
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
    assert row["p_deposit"] == pytest.approx(0.65) and row["weight_no_deposit"] == 0.0


def test_a_target_holds_a_deposit_at_the_base_rate_over_its_ground_moved_by_its_evidence():
    import math

    # The ground a deposit's counted point may lie in is the outline grown by the type's reach:
    # a square kilometre grown by 250 m.
    ground = value.reach_area_km2(box(0, 0, 1000, 1000), 0.25)
    assert ground == pytest.approx(1 + 4 * 0.25 + math.pi * 0.25**2, rel=1e-3)
    # The deposits fall as a Poisson process, so the ground holds at least one with chance
    # 1 - exp(-density x area), a larger chance on larger ground.
    assert value.existence_chance(0.01, 10.0) == pytest.approx(1 - math.exp(-0.1))
    assert value.existence_chance(0.01, 20.0) > value.existence_chance(0.01, 10.0)
    assert value.existence_chance(4e-5, 0.0) == 0.0
    # Given the type, the chance is the base rate over the type's prior, at most one: with no
    # evidence (weight = prior) the target holds a deposit at the base rate itself.
    assert value.existence_given_type(0.02, 0.1) == pytest.approx(0.2)
    assert 0.1 * value.existence_given_type(0.02, 0.1) == pytest.approx(0.02)
    assert value.existence_given_type(0.5, 0.1) == 1.0
    assert value.existence_given_type(0.5, 0.0) == 0.0


def test_a_base_rate_above_the_type_s_prior_is_flagged_as_capped():
    """Audit ECO-01: a deposit implies its system, so the chance of a deposit cannot exceed the
    type's prior on the same ground. Where the base rate does, the chance given the type is
    capped at one and ground with no evidence holds a deposit at the prior, not at the base
    rate: the two chances conflict, and the capped rows are flagged, not hidden."""

    import math

    # Below, at and above the prior; with no evidence the weight is the prior.
    for chance, prior, capped in ((0.02, 0.1, False), (0.1, 0.1, False), (0.5, 0.1, True)):
        assert value.existence_capped(chance, prior) is capped
        assert value.existence_ratio(chance, prior) == pytest.approx(chance / prior)
        held = prior * value.existence_given_type(chance, prior)
        assert (held == pytest.approx(chance)) is not capped
    assert value.existence_ratio(0.5, 0.0) == math.inf and value.existence_capped(0.5, 0.0)
    assert math.isnan(value.existence_ratio(0.0, 0.0)) and not value.existence_capped(0.0, 0.0)


def test_the_value_run_flags_every_type_whose_base_rate_exceeds_its_prior(tmp_path):
    from mining_pipeline.engine.workflows.deposit_value import execute

    spec, run = _value_inputs(tmp_path)
    economics = tmp_path / "mine_economics.json"
    economics.write_text(json.dumps(certain(economics_document())), encoding="utf-8")
    execute(spec, tmp_path / "out", hypotheses_run=run)
    folder = tmp_path / "out" / "package"
    kinds = pd.read_csv(folder / "tables" / "target_types.csv")
    deposits = kinds[kinds.type != "barren_lithology"]
    for rate in ("low", "high"):
        ratio = deposits[f"deposit_chance_over_prior_{rate}"]
        assert ratio.to_numpy() == pytest.approx(
            (deposits[f"deposit_chance_{rate}"] / deposits["prior"]).to_numpy()
        )
        # Every density is a thousand a km2 here, so every type's base rate is near one.
        assert deposits[f"existence_capped_{rate}"].all()
        assert (deposits[f"existence_given_type_{rate}"] == 1.0).all()
    areas = pd.read_csv(folder / "tables" / "area_values.csv").set_index("target")
    assert set(str(areas.loc["Vein ground", "types_capped_low"]).split("; ")) == {
        "intrusion_related_gold",
        "polymetallic_vein",
        "porphyry_cu_mo",
    }
    facts = json.loads((folder / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    assert facts["existence"]["capped"]["low"] == {"type_rows": len(deposits), "targets": 3}
    summary = (folder / f"{STEM}_Summary.md").read_text(encoding="utf-8")
    assert "exceeds the type's prior" in summary


def test_the_declared_densities_cap_no_type_in_the_test_fixture(tmp_path):
    from mining_pipeline.engine.workflows.deposit_value import execute

    spec, run = _value_inputs(tmp_path)
    execute(spec, tmp_path / "out", hypotheses_run=run)
    folder = tmp_path / "out" / "package"
    kinds = pd.read_csv(folder / "tables" / "target_types.csv")
    deposits = kinds[kinds.type != "barren_lithology"]
    assert not deposits["existence_capped_low"].any()
    areas = pd.read_csv(folder / "tables" / "area_values.csv")
    assert areas["types_capped_low"].isna().all()
    facts = json.loads((folder / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    assert facts["existence"]["capped"]["low"] == {"type_rows": 0, "targets": 0}


def test_each_type_weighs_its_weight_times_its_chance_and_the_rule_reads_the_value_with_it():
    library = grade_tonnage_from(deposit_runs.grade_tonnage_document())
    economics = MineEconomics.model_validate(economics_document())
    pit = value.value_type(
        "porphyry_cu_mo", [library.models["porphyry_cu_mo_2008"]], economics, count=5_000, seed=3
    )
    types, worthless = {"porphyry_cu_mo": pit}, {"barren_lithology"}
    weights = {"porphyry_cu_mo": 0.7, "intrusion_related_gold": 0.05, "barren_lithology": 0.25}

    def method(key: str) -> str:
        return "open_pit"

    conditional = value.target_value(weights, types, worthless, method)
    chances = {"porphyry_cu_mo": 0.01, "intrusion_related_gold": 0.2}
    row = value.target_value(weights, types, worthless, method, chances)
    p_pays = pit.summary("open_pit")["p_economic"]
    assert row["value_mean_usd"] == pytest.approx(0.7 * 0.01 * pit.value_usd["open_pit"].mean())
    assert row["p_economic_low"] == pytest.approx(0.7 * 0.01 * p_pays)
    assert row["p_economic_high"] == pytest.approx(0.7 * 0.01 * p_pays + 0.05 * 0.2)
    assert row["p_deposit"] == pytest.approx(0.007 + 0.01)
    assert row["weight_no_deposit"] == pytest.approx(0.7 * 0.99 + 0.05 * 0.8)
    # Almost all of the mixture now holds no deposit, so even its P90 is nothing.
    assert row["value_p90_usd"] == 0.0 < conditional["value_p90_usd"]
    with pytest.raises(ValueError, match="no chance of holding a deposit"):
        value.target_value(weights, types, worthless, method, {"porphyry_cu_mo": 0.1})
    # The go rule's floors read the mix of types (the conditional shares); its minimum value
    # reads the value with the chance of a deposit. A go on the conditional value whose value
    # with the chance falls below the minimum is explored further, not drilled for a resource.
    rule = value.Decision(0.2, 0.05, 0.1, 1e8)
    judged = value.decision_row(conditional, row)
    assert judged == {
        "p_economic_low": conditional["p_economic_low"],
        "weight_not_valued": conditional["weight_not_valued"],
        "value_mean_usd": row["value_mean_usd"],
    }
    assert rule(conditional) == "go"
    assert rule.judge(judged) == (
        "undecided",
        "P(economic) given a deposit at or above the go floor 0.25, mean below the minimum",
    )
    certainly = value.target_value(weights, types, worthless, method, dict.fromkeys(chances, 1.0))
    assert certainly["value_mean_usd"] == pytest.approx(conditional["value_mean_usd"])


def test_a_go_needs_the_resource_floor_and_its_margin_and_the_band_below_stays_undecided():
    rule = value.Decision(
        resource_floor=0.2, margin=0.05, exploration_floor=0.1, minimum_value_usd=5e7
    )
    declared = MineEconomics.model_validate(economics_document()).decision.thresholds()
    assert value.Decision(**declared) == value.Decision(0.2, 0.05, 0.1, 1e8)

    def judged(low: float, mean: float = 6e7, not_valued: float = 0.0) -> str:
        return rule(
            {"p_economic_low": low, "value_mean_usd": mean, "weight_not_valued": not_valued}
        )

    # A go from the go floor, the resource floor plus its margin, up; undecided in the band from
    # the exploration floor up to it; a no-go below the exploration floor.
    assert [judged(low) for low in (1.0, 0.25, 0.2499, 0.2, 0.107, 0.1, 0.0999, 0.0)] == [
        "go",
        "go",
        "undecided",
        "undecided",
        "undecided",
        "undecided",
        "no-go",
        "no-go",
    ]
    # Clearing the go floor is not enough when the target is worth less than the minimum.
    assert judged(0.9, mean=4.99e7) == "undecided" and judged(0.25, mean=5e7) == "go"
    assert judged(0.05, mean=1e10) == "no-go"
    # Below the exploration floor, types not valued holding at least that share of the weight
    # keep the target open.
    assert judged(0.05, not_valued=0.1) == "undecided"
    assert judged(0.05, not_valued=0.0999) == "no-go"
    # drilling.hole-value asks the same question of arrays of updated targets.
    assert rule.is_go([0.2499, 0.25, 0.9], [6e7, 6e7, 4e7]).tolist() == [False, True, False]
    # Each decision names the condition it was given on.
    reasons = {
        low: rule.judge({"p_economic_low": low, "value_mean_usd": 6e7, "weight_not_valued": 0.0})
        for low in (0.3, 0.15, 0.05)
    }
    assert reasons[0.3] == (
        "go",
        "P(economic) given a deposit at or above the go floor 0.25, mean at least the minimum",
    )
    assert reasons[0.15] == (
        "undecided",
        "P(economic) given a deposit in the exploration band, 0.1 to below 0.25",
    )
    assert reasons[0.05] == ("no-go", "P(economic) given a deposit below the exploration floor 0.1")
    described = rule.describe()
    assert described["go_floor"] == 0.25 and described["exploration_band"] == [0.1, 0.25]
    assert set(described["states"]) == {"go", "undecided", "no-go"}


def test_the_decision_names_its_conditional_event_and_the_chance_of_a_deposit_beside_it(
    tmp_path,
):
    """Audit ECO-02: the go rule's probability floor reads P(economic) given that a deposit of
    the explaining type is there, over the relative weights; it is not the chance of an
    economic discovery. That chance, the same share with each type's weight times its chance of
    holding a deposit, is written beside the decision and read by no rule."""

    from mining_pipeline.engine.workflows.deposit_value import execute

    rule = value.Decision(0.2, 0.05, 0.1, 1e8)
    described = rule.describe()
    assert "given a deposit" in described["states"]["go"]
    assert "not the chance of an economic discovery" in described["probability"]
    spec, run = _value_inputs(tmp_path)
    execute(spec, tmp_path / "out", hypotheses_run=run)
    folder = tmp_path / "out" / "package"
    areas = pd.read_csv(folder / "tables" / "area_values.csv")
    # The chance of an economic deposit of record is the one at the base rate decided by, and it
    # never exceeds the conditional share the floor reads.
    assert (areas["p_economic_deposit"] == areas["p_economic_deposit_low"]).all()
    assert (areas["p_economic_deposit"] <= areas["p_economic_low"]).all()
    # The decision is the rule's on the conditional share and the mean with the chance of a
    # deposit, whatever the chance of an economic deposit is.
    for row in areas.to_dict("records"):
        judged = rule.judge(
            {
                "p_economic_low": row["p_economic_low"],
                "weight_not_valued": row["weight_not_valued"],
                "value_mean_usd": row["value_mean_usd"],
            }
        )
        assert (row["decision"], row["decision_basis"]) == judged
        assert row["decision_basis"].startswith("P(economic) given a deposit")
    summary = (folder / f"{STEM}_Summary.md").read_text(encoding="utf-8")
    assert "P(economic) given a deposit" in summary
    assert "chance of an economic deposit" in summary
    facts = json.loads((folder / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    assert "not the chance of an economic discovery" in facts["existence"]["decision"]
    assert all("p_economic_deposit" in area for area in facts["areas"])


def _value_inputs(tmp_path: Path, further=()):
    catalogue = deposit_runs.catalogue_with_library(tmp_path)
    licence = deposit_runs.licence(tmp_path, PRIORS, catalogue)
    targets = [
        ("area", "Porphyry ground", "Porphyry ground", box(0, 0, 1000, 1000), 0.0, 200.0,
         {"intrusion_proximity": ["inside"], "host_rock": ["felsic_intrusive"]}),
        ("area", "Vein ground", "Vein ground", box(2000, 0, 3000, 1000), 0.0, 200.0,
         {"intrusion_proximity": ["distal"], "ip": ["chargeable_conductive"]}),
        ("body", "deep body", "Porphyry ground", box(100, 100, 300, 300), 400.0, 700.0,
         {"magnetic": ["halo"]}),
        *further,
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
    assert {
        "decision.resource_floor",
        "decision.margin",
        "decision.exploration_floor",
        "decision.minimum_value_usd",
    } <= set(facts["economics"]["unconfirmed"])
    # Every target says which condition decided it, and the facts and summary name the band.
    assert "decision_basis" in areas.columns and areas["decision_basis"].notna().all()
    assert facts["settings"]["decision_rule"]["exploration_band"] == [0.1, 0.25]
    assert all("decision_basis" in area for area in facts["areas"])
    assert "not probabilities of discovery" in facts["qualification"]
    assert facts["types"]["polymetallic_vein"]["models"] == [
        "polymetallic_veins",
        "polymetallic_replacement",
    ]
    summary = (folder / f"{STEM}_Summary.md").read_text(encoding="utf-8")
    assert "value before drilling" in summary and "Intrusion-related gold" in summary
    assert "conditional value" in summary and "## The chance of a deposit" in summary
    assert "exploration band, at least 0.1 and below 0.25" in summary
    # Every value and decision is written at each base rate and as the conditional one, and
    # the value of record is the one at the base rate the economic inputs decide by.
    for column in ("decision", "value_mean_usd", "p_deposit", "p_economic_deposit"):
        assert {f"{column}_low", f"{column}_high"} <= set(areas.columns)
    assert {"conditional_decision", "conditional_value_mean_usd", "conditional_rank"} <= set(
        areas.columns
    )
    assert set(areas["base_rate"]) == {"low"}
    assert (areas["value_mean_usd"] == areas["value_mean_usd_low"]).all()
    assert (areas["decision"] == areas["decision_low"]).all()
    assert (areas["value_mean_usd_low"] <= areas["value_mean_usd_high"]).all()
    assert (areas["value_mean_usd_high"] <= areas["conditional_value_mean_usd"]).all()
    assert facts["existence"]["decided_by"] == "low"
    assert "1 - exp(-D x A)" in facts["existence"]["rule"]
    assert "priors.barren.minimum" in facts["existence"]["barren_floor"]
    assert "existence.densities.porphyry_cu_mo.low" in set(inputs["input"])
    assert result["status"] == facts["status"]
    # The types read as relative weights and weighted support ratios against barren ground, as the
    # deposit-hypotheses run presents them, and P(economic) says what it is computed over.
    assert {"top_weight", "top_support_ratio", "weight_not_valued"} <= set(areas.columns)
    assert not any("posterior" in column for column in (*areas.columns, *kinds.columns))
    assert {"relative_weight", "support_ratio_vs_barren"} <= set(kinds.columns)
    barren = kinds[kinds.type == "barren_lithology"]
    assert set(barren["support_ratio_vs_barren"]) == {1.0}
    assert "computed over the relative weights" in summary
    assert "computed over those relative weights" in facts["qualification"]


def test_each_draw_is_written_with_its_mine_and_the_go_rule_comes_from_the_economics(tmp_path):
    from mining_pipeline.engine.workflows.deposit_value import DepositValueSpec, execute

    spec, run = _value_inputs(tmp_path)
    execute(spec, tmp_path / "out", hypotheses_run=run)
    folder = tmp_path / "out" / "package"
    draws = pd.read_parquet(folder / f"{STEM}_Draws.parquet")
    pit = draws[(draws.type == "porphyry_cu_mo") & (draws.method == "open_pit")]
    assert len(pit) == 2_000 and set(pit.grade_tonnage_model) == {"porphyry_cu_mo_2008"}
    assert (pit.value_usd == pit.npv_after_tax_usd.clip(lower=0)).all()
    assert np.allclose(pit.life_years * pit.rate_mtpa, pit.tonnage_mt)
    types = pd.read_csv(folder / "tables" / "type_values.csv")
    assert {"npv_after_tax_p50_usd", "initial_capital_p50_usd", "life_p50_years"} <= set(types)
    facts = json.loads((folder / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    assert facts["settings"]["decision"]["minimum_value_usd"]["value"] == 1e8
    inputs = pd.read_csv(folder / "tables" / "economic_inputs.csv").set_index("input")
    assert inputs.loc["finance.income_tax", "value"] == (
        "from 0 MNT: 0.1; from 6e+09 MNT: 0.15; from 1e+10 MNT: 0.25"
    )
    document = json.loads(spec.read_text(encoding="utf-8"))
    document["decision"] = {"resource_floor": _sourced(0.2)}
    with pytest.raises(ValidationError, match="declared in the economic inputs"):
        DepositValueSpec.model_validate(document)


def test_ground_with_no_evidence_keeps_its_priors_and_is_not_a_go(tmp_path):
    from mining_pipeline.engine.workflows.deposit_value import execute

    untested = ("area", "Untested", "Untested", box(4000, 0, 5000, 1000), 0.0, 200.0, {})
    spec, run = _value_inputs(tmp_path, [untested])
    execute(spec, tmp_path / "out", hypotheses_run=run)
    tables = tmp_path / "out" / "package" / "tables"
    kinds = pd.read_csv(tables / "target_types.csv")
    kinds = kinds[kinds.target == "Untested"]
    # Nothing was observed, so no model explains the ground better than barren rock and the
    # relative weights are the licence's priors.
    assert (kinds["support_ratio_vs_barren"] == 1.0).all()
    assert dict(zip(kinds["type"], kinds["relative_weight"], strict=True)) == pytest.approx(PRIORS)
    areas = pd.read_csv(tables / "area_values.csv").set_index("target")
    area = areas.loc["Untested"]
    # The priors alone are worth more than the minimum conditionally and clear the exploration
    # floor, so a single floor there would call ground nobody has looked at a resource target.
    # The resource floor and its margin keep it undecided.
    assert area["conditional_value_mean_usd"] >= 1e8
    assert 0.1 <= area["p_economic_low"] < 0.25
    assert area["conditional_decision"] == "undecided"
    assert "exploration band" in area["conditional_decision_basis"]
    # With no evidence, its chance of holding a deposit of each type is the published base rate
    # over its ground: the type's prior times the chance given the type.
    deposits = kinds[kinds.type != "barren_lithology"]
    for rate in ("low", "high"):
        assert deposits[f"p_deposit_{rate}"].to_numpy() == pytest.approx(
            deposits[f"deposit_chance_{rate}"].to_numpy()
        )
        assert area[f"p_deposit_{rate}"] == pytest.approx(deposits[f"p_deposit_{rate}"].sum())
        assert area[f"decision_{rate}"] != "go"
        assert area[f"value_mean_usd_{rate}"] < area["conditional_value_mean_usd"] / 10


@pytest.mark.licence_config
def test_the_installed_priors_alone_are_never_a_go_by_the_declared_inputs():
    """A target of an installed licence with no evidence at all keeps the licence's priors.
    By the declared prices, costs and go rule it must not be a go, at the surface or too deep
    for an open pit: a go has to come from evidence, never from the priors."""

    from mining_pipeline.core.economics.grade_tonnage import load_grade_tonnage
    from mining_pipeline.core.interpretation.deposit_models import load_licence

    economics = load_economics(REAL_ECONOMICS)
    rule = value.Decision(**economics.decision.thresholds())
    library = load_grade_tonnage(ROOT / "config" / "methodology" / "grade_tonnage_models.json")
    licences = sorted((ROOT / "config" / "interpretation").glob("*_deposit_priors.json"))
    assert licences
    for path in licences:
        model = load_licence(path).model
        types = {
            key: value.value_type(key, models, economics, count=20_000, seed=1)
            for key, (models, _basis) in value.type_models(model.hypotheses, library).items()
            if models
        }
        worthless = {key for key, item in model.hypotheses.items() if not item["commodities"]}
        for depth in (None, economics.mining.open_pit_maximum_depth_m.value):
            row = value.target_value(
                dict(model.priors),
                types,
                worthless,
                lambda key, depth=depth: economics.method(key, depth),
            )
            assert rule(row) != "go", (path.name, depth, row)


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


def test_the_decisions_are_drawn_hatched_and_labelled_in_colour_blind_safe_colours(tmp_path):
    import geopandas as gpd

    from mining_pipeline.engine.workflows.deposit_value import execute
    from mining_pipeline.products.deposit_value import DECISION_COLOURS, decision_style

    # Okabe and Ito's blue, orange and vermillion; test_area_ranking holds every pair apart for
    # protan and deutan readers.
    assert DECISION_COLOURS == {"go": "#0072B2", "undecided": "#E69F00", "no-go": "#D55E00"}
    style = decision_style()
    # No-go alone is hatched, so it is not read from its colour alone.
    assert style.count("b_diagonal") == 1
    assert all(f"{r},{g},{b},255" in style for r, g, b in ((0, 114, 178), (213, 94, 0)))
    spec, run = _value_inputs(tmp_path)
    execute(spec, tmp_path / "out", hypotheses_run=run)
    layer = gpd.read_file(tmp_path / "out" / "package" / f"{STEM}.gpkg", layer="areas")
    assert list(layer["label"]) == [
        f"{target} ({decision})"
        for target, decision in zip(layer["target"], layer["decision"], strict=True)
    ]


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


def test_the_declared_economics_give_every_catalogue_deposit_type_two_cited_base_rates():
    """Every catalogue type that could hold a deposit has a low and a high published deposit
    density and a reach, each citing its source or labelled judgement, and the go rule decides
    at the low one; the owner confirmed them on 25 November 2026."""

    from mining_pipeline.core.interpretation.deposit_models import load_catalogue

    economics = load_economics(REAL_ECONOMICS)
    catalogue, _library = load_catalogue(deposit_runs.CATALOGUE)
    deposits = {key for key, model in catalogue.models.items() if model.model_dump()["commodities"]}
    assert set(economics.existence.densities) == deposits
    for rates in economics.existence.densities.values():
        assert 0 < rates.low.value <= rates.high.value and rates.reach_km.value > 0
        for item in (rates.low, rates.high, rates.reach_km):
            assert "Singer" in item.source or "1640-A" in item.source, item.source
            assert item.review == "confirmed"
    assert economics.existence.decided_by.value == "low"
    assert economics.existence.decided_by.review == "confirmed"
    assert "Judgement" in economics.existence.decided_by.source


def test_the_declared_economics_value_every_catalogue_type_but_intrusion_related_gold():
    """Every type of the catalogue, Nudengiin Khar's among them, is drawn from its grade-tonnage
    models and valued by the declared economics, but intrusion-related gold, for which no
    grade-tonnage model is published, and the barren rock unit, which holds no deposit."""

    from mining_pipeline.core.economics.grade_tonnage import load_grade_tonnage
    from mining_pipeline.core.interpretation.deposit_models import load_catalogue

    economics = load_economics(REAL_ECONOMICS)
    catalogue, _library = load_catalogue(deposit_runs.CATALOGUE)
    library = load_grade_tonnage(ROOT / "config" / "methodology" / "grade_tonnage_models.json")
    hypotheses = {key: model.model_dump() for key, model in catalogue.models.items()}
    mapped = value.type_models(hypotheses, library)
    assert {key for key, (models, _basis) in mapped.items() if not models} == {
        "intrusion_related_gold",
        "barren_lithology",
    }
    assert "no grade-tonnage model" in mapped["intrusion_related_gold"][1]
    nudengiin_khar = {
        "cu_au_skarn",
        "porphyry_mo",
        "polymetallic_vein",
        "pyritic_silicified_replacement",
        "cu_zn_vms",
    }
    assert nudengiin_khar <= set(mapped)
    for key, (models, _basis) in mapped.items():
        if not models:
            continue
        typed = value.value_type(key, models, economics, count=2_000, seed=1)
        assert set(typed.value_usd) == set(economics.methods_of(key)), key
        # Each type's recovered commodities are priced, so some of its deposits are worth
        # something a tonne.
        assert (typed.net_per_t > 0).any(), key
    assert all(item.source for item in economics.values().values())


def test_the_economics_status_is_counted_from_each_inputs_own_review_flag():
    """REL-06: the valuation's economics status is counted from each declared input's review
    flag, so it cannot say none is confirmed while every input is; the configuration's own
    narrative is kept apart as what it declared, and a confirmation is not a calibration."""

    from mining_pipeline.core.economics.mine_economics import review_status

    document = json.loads(REAL_ECONOMICS.read_text(encoding="utf-8"))
    document["status"] = "Proposed defaults for the owner's review; none is confirmed."
    economics = MineEconomics.model_validate(document)
    review = economics.review()
    total = len(economics.values())
    assert review["inputs"] == total and review["confirmed"] == total - len(review["unconfirmed"])
    assert review["status"] == review_status(review["unconfirmed"])
    assert review["declared_note"] == document["status"]
    assert "not a calibration" in review["means"]
    # A mixture: two inputs set back to proposed are counted, named and lead the status.
    document["prices"]["Cu"]["review"] = "proposed"
    document["prices"]["Zn"]["review"] = "proposed"
    mixed = MineEconomics.model_validate(document).review()
    assert {"prices.Cu", "prices.Zn"} <= set(mixed["unconfirmed"])
    assert mixed["confirmed"] == total - len(mixed["unconfirmed"])
    assert mixed["status"].startswith(f"PROVISIONAL: {len(mixed['unconfirmed'])} economic inputs")
    assert review_status([]) == "Every economic input is confirmed by the owner"
