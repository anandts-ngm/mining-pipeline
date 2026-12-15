"""drilling.hole-value: every candidate hole of a drill calculation classed as a resource,
exploration or not-worth-drilling hole by the value of what it would learn about the targets of a
deposit-value run, less its cost."""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.datasets.values import as_float
from mining_pipeline.core.economics import information_value as iv
from mining_pipeline.core.economics.deposit_value import Decision
from mining_pipeline.core.economics.mine_economics import MineEconomics
from mining_pipeline.core.interpretation.deposit_models import load_licence
from tests.helpers import deposit_runs
from tests.helpers import rig_time as rig_reports
from tests.test_deposit_value import PRIORS, _sourced, certain, economics_document

#: The go rule's minimum value: the porphyry ground is worth more, the open ground and its body
#: somewhat less, the barren ground far less, each valued at the decision (about USD 408 million
#: for the porphyry ground, 251 million for the body, 148 million for the open ground and 2 million
#: for the barren ground).
MINIMUM_VALUE = 3e8
TARGETS = [
    ("area", "Porphyry ground", "Porphyry ground", box(0, 0, 1000, 1000), 0.0, 200.0,
     {"intrusion_proximity": ["inside"], "host_rock": ["felsic_intrusive"], "magnetic": ["halo"]}),
    ("area", "Open ground", "Open ground", box(2000, 0, 3000, 1000), 0.0, 200.0,
     {"intrusion_proximity": ["proximal"]}),
    ("area", "Barren ground", "Barren ground", box(4000, 0, 5000, 1000), 0.0, 200.0,
     {"intrusion_proximity": ["remote"], "ip": ["not_chargeable"], "magnetic": ["absent"]}),
    ("body", "open body", "Open ground", box(2300, 300, 2700, 700), 50.0, 250.0,
     {"ip": ["chargeable_resistive"]}),
]  # fmt: skip


def _economics(
    drilling: bool = True, minimum_value: float = MINIMUM_VALUE, sure: bool = True
) -> dict:
    """The test's economic inputs; with ``sure`` every target holds a deposit of every type that
    explains it, so the values are the conditional ones and the tests of what a hole learns
    read as they did before the chance of a deposit entered the value."""

    document = economics_document()
    if sure:
        certain(document)
    document["decision"]["minimum_value_usd"] = _sourced(minimum_value)
    if drilling:
        document["drilling"] = {
            "cost_per_m": _sourced(275.0),
            "mobilisation_per_hole": _sourced(5_000.0),
        }
    return document


def _design(design_id, e, n, *, dip=-90.0, azimuth=0.0, length=200.0, entry, exit_, hit, **extra):
    return {
        "design_id": design_id,
        "region_id": design_id.split("-")[0],
        "easting": e,
        "northing": n,
        "rl_m": 1000.0,
        "azimuth_deg": azimuth,
        "dip_deg": dip,
        "planned_depth_m": length,
        "hit_fraction": hit,
        "entry_m_p50": entry,
        "exit_m_p50": exit_,
        "information_gain_nats": 0.3,
        **extra,
    }


#: Three target volumes TV01-TV03 on a small grid, largest first, as a drill calculation numbers
#: them.
VOLUMES = {
    "TV01": (slice(0, 2), slice(0, 3), slice(0, 2)),
    "TV02": (slice(3, 5), slice(0, 5), slice(0, 1)),
    "TV03": (slice(0, 3), slice(5, 8), slice(2, 3)),
}
SHAPE = (6, 8, 3)


def _targets(folder: Path, *, tv01: float = 0.9, decided_form: bool = True) -> None:
    """The run's target volumes: every cell of each volume at its persistence. A run of the
    decided form records each cell's interval; an earlier one only the persistence."""

    from mining_pipeline.core.interpretation.target_model import persistence_rule

    targets = folder / "05_targets"
    targets.mkdir(parents=True, exist_ok=True)
    persistence = np.zeros(SHAPE)
    for name, cells in VOLUMES.items():
        persistence[cells] = tv01 if name == "TV01" else 0.9
    persistence = persistence.ravel()
    record = {"persistence": persistence, "origin": np.zeros(3), "cell": 25.0}
    record["shape"] = np.asarray(SHAPE)
    if decided_form:
        lower, upper = persistence_rule().bounds(persistence, 2100)
        record.update(persistence_lower=lower, persistence_upper=upper, realisations=2100)
    np.savez(targets / "Target_Model.npz", **record)  # ty: ignore[invalid-argument-type]
    sizes = {name: int(np.zeros(SHAPE)[cells].size) for name, cells in VOLUMES.items()}
    pd.DataFrame({"region_id": list(sizes), "cells": list(sizes.values())}).to_csv(
        targets / "Target_Regions.csv", index=False
    )
    (targets / "Target_Summary.json").write_text(
        json.dumps({"realisations": 512}), encoding="utf-8"
    )


def _drill_run(folder: Path) -> Path:
    """A finished drill calculation of three programme holes, one in each area, a further
    option through the open body, and a declared hole that meets no target."""

    designs = folder / "06_designs"
    designs.mkdir(parents=True)
    (folder / "Operation_Native_Spec.json").write_text(
        json.dumps(
            {
                "project": "Test licence",
                "epsg": deposit_runs.EPSG,
                "targets": {"persistence_threshold": 0.3, "minimum_cells": 8},
            }
        ),
        encoding="utf-8",
    )
    _targets(folder)
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.calculate"}), encoding="utf-8"
    )
    pd.DataFrame(
        [
            _design(
                "TV01-0001",
                500.0,
                500.0,
                entry=50.0,
                exit_=120.0,
                hit=0.6,
                drill_hole_id="TH-01",
                deviated_hit_fraction=0.55,
            ),
            _design(
                "TV02-0001",
                2500.0,
                500.0,
                length=250.0,
                entry=80.0,
                exit_=150.0,
                hit=0.8,
                drill_hole_id="TH-02",
                deviated_hit_fraction=0.75,
            ),
            _design(
                "TV03-0001",
                4500.0,
                500.0,
                entry=40.0,
                exit_=90.0,
                hit=0.7,
                drill_hole_id="TH-03",
                deviated_hit_fraction=0.7,
            ),
        ]  # fmt: skip
    ).to_csv(designs / "Drill_Programme.csv", index=False)
    pd.DataFrame(
        [
            _design(
                "TV01-0001", 500.0, 500.0, entry=50.0, exit_=120.0, hit=0.6, pareto_optimal=True
            ),
            _design(
                "TV02-0002",
                2400.0,
                600.0,
                dip=-60.0,
                azimuth=90.0,
                length=300.0,
                entry=100.0,
                exit_=160.0,
                hit=0.3,
                pareto_optimal=True,
            ),
        ]  # fmt: skip
    ).to_csv(designs / "Design_Options.csv", index=False)
    pd.DataFrame(
        [
            _design(
                "DECL-1", 6000.0, 500.0, entry=np.nan, exit_=np.nan, hit=0.0, status="evaluated"
            ),
            {"design_id": "DECL-2", "region_id": "TV09", "status": "region not among this run's"},
        ]  # fmt: skip
    ).to_csv(designs / "Declared_Designs.csv", index=False)
    return folder


def _inputs(
    tmp_path: Path,
    *,
    drilling: bool = True,
    minimum_value: float = MINIMUM_VALUE,
    selected=None,
    sure: bool = True,
    log: tuple[float, float] | None = (0.3, 0.3),
):
    """A deposit-hypotheses run, its valuation, a drill calculation and a hole-value
    specification (``sure``: every target holds a deposit of each type that explains it).

    ``log`` gives the chances of a mineralised log given a deposit and given none, declared as
    exceptions to the processing standard; by default they are equal, a log that tells nothing,
    so the tests of everything else a hole learns read as they did before the log was read.
    ``None`` leaves them to the standard."""

    from mining_pipeline.engine.workflows.deposit_value import execute as value

    catalogue = deposit_runs.catalogue_with_library(tmp_path)
    licence = deposit_runs.licence(tmp_path, PRIORS, catalogue)
    hypotheses = deposit_runs.hypotheses_run(tmp_path / "hypotheses", licence, TARGETS, selected)
    economics = tmp_path / "mine_economics.json"
    economics.write_text(json.dumps(_economics(drilling, minimum_value, sure)), encoding="utf-8")
    spec = {
        "project": "Test licence",
        "epsg": deposit_runs.EPSG,
        "hypotheses": licence.name,
        "economics": economics.name,
        "draws": 2_000,
        "seed": 7,
    }
    (tmp_path / "deposit_value.json").write_text(json.dumps(spec), encoding="utf-8")
    valued = tmp_path / "value"
    value(tmp_path / "deposit_value.json", valued, hypotheses_run=hypotheses)
    (valued / "Operation_Facts.json").write_text(
        json.dumps({"operation": "interpretation.deposit-value"}), encoding="utf-8"
    )
    drill = _drill_run(tmp_path / "drill")
    path = tmp_path / "hole_value.json"
    document = {
        "project": "Test licence",
        "epsg": deposit_runs.EPSG,
        "hypotheses": licence.name,
        "economics": economics.name,
        "draws": 4_000,
        "seed": 11,
    }
    if log is not None:
        document |= _declared_log(*log)
    path.write_text(json.dumps(document), encoding="utf-8")
    return path, {"drill_run": drill, "value_run": valued, "hypotheses_run": hypotheses}


def _declared_log(given_deposit: float, given_no_deposit: float) -> dict:
    """A specification's own chances of a mineralised log, each with its reason."""

    return {
        "mineralised_log": {"given_deposit": given_deposit, "given_no_deposit": given_no_deposit},
        "standard_exceptions": {
            "mineralised_log.given_deposit": f"The test's own chance, {given_deposit}.",
            "mineralised_log.given_no_deposit": f"The test's own chance, {given_no_deposit}.",
        },
    }


def test_a_hole_reads_what_deposit_check_reads_and_no_more(tmp_path):
    catalogue = deposit_runs.catalogue_with_library(tmp_path)
    compiled = load_licence(deposit_runs.licence(tmp_path, PRIORS, catalogue))
    readings = iv.hole_readings(compiled)
    kinds = {name.split(":", 1)[0] for name in readings}
    assert not kinds & {"shape", "size", "depth", "resistivity", "rock_geochemistry"}
    assert {"host_rock", "magnetic", "ip", "geochemistry", "mineral_system"} <= kinds
    # Logged magnetite and sulphides reach their share or rule it out; a hole cannot tell how far
    # an intrusion it does not cut lies.
    assert readings["magnetic"] == (("direct",), ("halo", "adjacent", "absent"))
    assert readings["ip"][0] == ("chargeable_conductive", "chargeable_resistive")
    assert readings["intrusion_proximity"] == (("inside",), ("proximal", "distal", "remote"))
    for name, sets in readings.items():
        assert sorted(level for group in sets for level in group) == sorted(
            compiled.model.levels[name]
        )


@pytest.fixture
def compiled(tmp_path):
    catalogue = deposit_runs.catalogue_with_library(tmp_path)
    return load_licence(deposit_runs.licence(tmp_path, PRIORS, catalogue))


VOI = "value_of_information_given_crossing_usd"
FLOOR_ALONE = "held_back_by_probability_floor_alone"
#: A log of mineralisation that tells nothing about a deposit: the tests of what a hole learns
#: from its other evidence read it, so their values are those without the log.
SILENT = iv.MineralisedLog(0.3, 0.3)


def _target(
    decision: str = "go", *, observed=(), selected=None, existence=None
) -> iv.TargetEconomics:
    """A target worth USD 2.83 billion whose lower P(economic) is 0.48, which has shown the
    evidence ``observed`` and was drawn for ``selected``. Every such target has one key, so the
    same seed draws it the same results whatever the rule. With ``existence`` each type holds a
    deposit only with its chance, and the target is worth less."""

    return iv.TargetEconomics(
        key="area:A",
        kind="area",
        weights={
            "porphyry_cu_mo": 0.4,
            "polymetallic_vein": 0.2,
            "intrusion_related_gold": 0.1,
            "barren_lithology": 0.3,
        },
        value_given_type={"porphyry_cu_mo": 7e9, "polymetallic_vein": 1.6e8},
        paying_given_type={"porphyry_cu_mo": 0.99, "polymetallic_vein": 0.44},
        not_valued=frozenset({"intrusion_related_gold"}),
        decision=decision,
        observed=frozenset(observed),
        selected=selected or {},
        existence=existence or {},
    )


#: Each type's chance of holding a deposit at ``_target``'s ground, as a published density would
#: give it: the target holds one with a chance of 0.07.
HELD = {"porphyry_cu_mo": 0.05, "polymetallic_vein": 0.2, "intrusion_related_gold": 0.1}
#: The processing standard's log of mineralisation, at the time of writing.
LOGGED = iv.MineralisedLog(0.8, 0.24)


def test_a_result_that_cannot_change_the_decision_is_worth_nothing(compiled):
    # No result takes every weight off the porphyry, so the value never falls to a dollar.
    certain = iv.information_value(
        compiled, _target("go"), Decision(0.0, 0.0, 0.0, 1.0), draws=2_000, seed=1, log=SILENT
    )
    assert certain[VOI] == 0.0
    assert certain["share_changing_decision"] == 0.0
    # Just below the minimum, the results that raise the porphyry's weight make it a go.
    rule = Decision(0.2, 0.05, 0.1, 3.2e9)
    near = iv.information_value(compiled, _target("no-go"), rule, draws=4_000, seed=1, log=SILENT)
    assert near["value_mean_now_usd"] < 3.2e9
    assert 0.0 < near["share_changing_decision"] < 1.0
    assert near[VOI] > 0.0 and not near[FLOOR_ALONE]
    # The same target from the same seed gives the same value.
    again = iv.information_value(compiled, _target("no-go"), rule, draws=4_000, seed=1, log=SILENT)
    assert again == near
    # A go target the same results could turn away saves the shortfall below the minimum.
    turned = iv.information_value(
        compiled, _target("go"), Decision(0.2, 0.05, 0.1, 2.6e9), draws=4_000, seed=1, log=SILENT
    )
    assert turned[VOI] > 0.0


LOST = "payoff_lost_to_floor_usd"


def _expected_value_gains(rule, value_now, p_after, value_after):
    """Each result's gain as it was taken before the floor's decisions were followed: a target
    worth at least the minimum gains the shortfall a result saves, whatever the floor says now or
    after; a target worth less gains the payoff it has after a result the rule calls a go."""

    minimum = rule.minimum_value_usd
    if value_now >= minimum:
        return np.maximum(minimum - value_after, 0.0)
    return np.where(rule.is_go(p_after, value_after), value_after - minimum, 0.0)


def _results(seed: int, draws: int = 5_000):
    rng = np.random.default_rng(seed)
    return rng.uniform(0.0, 1.0, draws), rng.uniform(0.0, 6e9, draws)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_where_the_floor_decides_nothing_a_gain_is_an_expected_value_gain(seed):
    p_after, value_after = _results(seed)
    # No floor at all: the rule decides on the value alone.
    for value_now in (1e9, 2.6e9, 2.9e9, 4e9):
        rule = Decision(0.0, 0.0, 0.0, 2.9e9)
        now = {"p_economic_low": 0.3, "value_mean_usd": value_now}
        after = {"p_economic_low": p_after, "value_mean_usd": value_after}
        gains = iv.decision_gains(rule, now, after)
        assert np.array_equal(gains, _expected_value_gains(rule, value_now, p_after, value_after))
    # A floor no result reaches below, now or after.
    rule = Decision(0.2, 0.05, 0.1, 2.9e9)
    lifted = 0.25 + 0.75 * p_after
    for value_now in (1e9, 4e9):
        now = {"p_economic_low": 0.6, "value_mean_usd": value_now}
        after = {"p_economic_low": lifted, "value_mean_usd": value_after}
        gains = iv.decision_gains(rule, now, after)
        assert np.array_equal(gains, _expected_value_gains(rule, value_now, lifted, value_after))
        assert (gains >= 0.0).all()
    # A target worth less than the minimum is not pursued now, so whatever the floor does after a
    # result, the gain is the payoff of a go after it, as before.
    now = {"p_economic_low": 0.6, "value_mean_usd": 1e9}
    after = {"p_economic_low": p_after, "value_mean_usd": value_after}
    gains = iv.decision_gains(rule, now, after)
    assert np.array_equal(gains, _expected_value_gains(rule, 1e9, p_after, value_after))


def test_the_rules_decisions_are_followed_where_the_floor_decides():
    rule = Decision(0.2, 0.05, 0.1, 2.9e9)
    p_after = np.array([0.6, 0.6, 0.1, 0.1])
    value_after = np.array([4e9, 2e9, 4e9, 2e9])
    after = {"p_economic_low": p_after, "value_mean_usd": value_after}
    # Held back by the floor alone now, the target is not pursued: a result that lifts it over
    # the floor gains the payoff of the go it then is, and nothing else gains or loses.
    held = iv.decision_gains(rule, {"p_economic_low": 0.15, "value_mean_usd": 3.5e9}, after)
    assert held.tolist() == [1.1e9, 0.0, 0.0, 0.0]
    assert _expected_value_gains(rule, 3.5e9, p_after, value_after).tolist() == [0, 9e8, 0, 9e8]
    # A go now gives up its payoff on a result that takes it under the floor with its value still
    # above the minimum, and saves the shortfall where a result takes its value below.
    go = iv.decision_gains(rule, {"p_economic_low": 0.6, "value_mean_usd": 3.5e9}, after)
    assert go.tolist() == [0.0, 9e8, -1.1e9, 9e8]


def test_a_target_the_floor_alone_holds_back_gains_from_results_that_lift_it(compiled):
    # The target's value clears a minimum of a dollar; only a floor of 0.55 on P(economic),
    # above its 0.48, holds it back, so it is not pursued now. Results that lift it over the
    # floor make it a go and gain its payoff; none takes it under a dollar or loses anything.
    held = iv.information_value(
        compiled,
        _target("undecided"),
        Decision(0.5, 0.05, 0.1, 1.0),
        draws=4_000,
        seed=1,
        log=SILENT,
    )
    assert held[FLOOR_ALONE]
    assert held["share_changing_decision"] > 0.0
    assert held[VOI] > 0.0 and held[LOST] == 0.0


def test_a_go_target_the_floor_can_turn_away_has_a_negative_value_of_information(compiled):
    # A go now (P(economic) 0.48 against a floor of 0.25, worth more than a dollar), which no
    # result can show worth less than a dollar: a hole can only turn it away by the floor, its
    # value still above the minimum, so following the rule after the hole pays less than now.
    turned = iv.information_value(
        compiled, _target("go"), Decision(0.2, 0.05, 0.1, 1.0), draws=4_000, seed=1, log=SILENT
    )
    assert not turned[FLOOR_ALONE] and turned["share_changing_decision"] > 0.0
    assert turned[LOST] > 0.0
    assert turned[VOI] == pytest.approx(-turned[LOST])
    assert turned["value_of_information_se_usd"] > 0.0


@pytest.mark.parametrize("minimum", [1.0, 1e9, 2.6e9, 2.9e9, 3.2e9, 1e10])
@pytest.mark.parametrize("floors", [(0.0, 0.0, 0.0), (0.2, 0.05, 0.1), (0.5, 0.05, 0.1)])
def test_only_the_floor_turning_a_go_target_away_makes_a_gain_negative(compiled, floors, minimum):
    resource, margin, exploration = floors
    rule = Decision(resource, margin, exploration, minimum)
    found = iv.information_value(compiled, _target(), rule, draws=2_000, seed=3, log=SILENT)
    go_now = bool(rule.is_go(0.484, found["value_mean_now_usd"]))
    assert found[LOST] >= 0.0 and found["value_of_information_se_usd"] >= 0.0
    if not go_now or rule.go_floor == 0.0:
        assert found[LOST] == 0.0
    if found[LOST] == 0.0:
        assert found[VOI] >= 0.0


def test_a_hole_counts_only_what_its_target_has_not_already_shown(compiled):
    everything = iv.hole_readings(compiled)
    # A hole's logged intrusive rock is its host rock read again (the catalogue scores the band
    # given the host): where the hole reads its host, the band adds nothing.
    assert iv.new_readings(compiled, _target()) == {
        name: sets for name, sets in everything.items() if name != "intrusion_proximity"
    }
    hosted = iv.new_readings(compiled, _target(observed=["host_rock"]))
    assert "intrusion_proximity" in hosted and "host_rock" not in hosted
    # The map already gave the host rock and the distance to the intrusion: they are in the
    # target's weights, and a hole logging them again would count them twice.
    mapped = _target(observed=["host_rock", "intrusion_proximity"])
    assert set(iv.new_readings(compiled, mapped)) == set(everything) - set(mapped.observed)
    # The suites are one kind of evidence read from the same samples: one suite observed in the
    # soils and the hole reads no suite, while it still reads the alteration.
    suite = next(name for name in everything if name.startswith("geochemistry:"))
    read = iv.new_readings(compiled, _target(observed=[suite]))
    assert not any(name.startswith("geochemistry:") for name in read)
    assert any(name.startswith("mineral_system:") for name in read)
    # A body drawn for its magnetism or its chargeability shows it whatever the deposit model:
    # its logged magnetite or sulphides say nothing more, even where the run left that kind out.
    magnetic = iv.new_readings(compiled, _target(selected={"magnetic": ("direct",)}))
    assert set(magnetic) == set(everything) - {"magnetic", "intrusion_proximity"}
    chargeable = _target(selected={"ip": ("chargeable_conductive", "chargeable_resistive")})
    assert set(iv.new_readings(compiled, chargeable)) == set(everything) - {
        "ip",
        "intrusion_proximity",
    }

    rule = Decision(0.2, 0.05, 0.1, 3.2e9)
    fresh = iv.information_value(compiled, _target("no-go"), rule, draws=4_000, seed=1, log=SILENT)
    assert fresh["kinds_read"] == len(everything) - 1 and fresh[VOI] > 0.0
    fewer = iv.information_value(compiled, mapped, rule, draws=4_000, seed=1, log=SILENT)
    assert fewer["kinds_read"] == len(everything) - 2
    assert "host_rock" not in fewer["evidence_read"].split("; ")
    # A target that has shown every kind a hole reads learns nothing from one.
    shown = iv.information_value(
        compiled, _target("no-go", observed=everything), rule, draws=4_000, seed=1, log=SILENT
    )
    assert shown[VOI] == 0.0 and shown["share_changing_decision"] == 0.0
    assert (shown["kinds_read"], shown["evidence_read"]) == (0, "")


def test_a_reading_of_what_a_body_was_drawn_for_is_scored_given_its_selection(compiled):
    from mining_pipeline.core.interpretation.deposit_hypotheses import posterior

    # A selection that leaves a hole two levels to tell apart: its reading is scored among the
    # selected levels only, as the scorer scores an observation given its selection.
    selection = tuple(compiled.model.levels["host_rock"][:2])
    sets = iv.new_readings(compiled, _target(selected={"host_rock": selection}))["host_rock"]
    assert sets == tuple((level,) for level in selection)
    table = iv.reading_likelihoods(compiled, "host_rock", sets, selection)
    assert table.sum(axis=1) == pytest.approx(np.ones(len(compiled.model.keys)))
    for column, levels in enumerate(sets):
        scored = posterior(compiled.model, {"host_rock": levels}, given={"host_rock": selection})
        likelihood = scored["contributions"]["host_rock"]["likelihood"]
        assert table[:, column] == pytest.approx([likelihood[key] for key in compiled.model.keys])


def test_the_drift_of_the_family_weighted_update_is_recorded(compiled):
    rule = Decision(0.2, 0.05, 0.1, 3.2e9)
    everything = iv.hole_readings(compiled)
    families = [name for name in everything if ":" in name]
    # With the suites and systems already shown, a hole reads kinds that each count once: the
    # update is an exact Bayes update, and the updated weights average back to the weights now.
    exact = iv.information_value(
        compiled, _target("no-go", observed=families), rule, draws=20_000, seed=1, log=SILENT
    )
    assert exact["largest_weight_drift"] < 0.005
    # Reading the suites and systems, drawn one by one and applied as shares of one kind each,
    # the updated weights no longer average back; how far they move is recorded.
    drawn = iv.information_value(compiled, _target("no-go"), rule, draws=20_000, seed=1, log=SILENT)
    assert 0.005 < drawn["largest_weight_drift"] < 0.5


GIVEN_SE = "value_of_information_se_usd"


@pytest.mark.parametrize(
    "rule",
    [
        Decision(0.2, 0.05, 0.1, 3.2e9),  # a no-go the results can lift
        Decision(0.2, 0.05, 0.1, 2.6e9),  # a go the results can show worth less
        Decision(0.2, 0.05, 0.1, 1.0),  # a go only the floor can turn away
    ],
)
def test_one_crossing_share_for_every_type_is_that_share_times_the_value_given_crossing(
    compiled, rule
):
    target = _target("go" if rule.minimum_value_usd < 2.83e9 else "no-go")
    results = iv.crossing_results(compiled, target, draws=4_000, seed=1, log=SILENT)
    given = iv.information_value(
        compiled, target, rule, draws=4_000, seed=1, log=SILENT, results=results
    )
    assert given == iv.information_value(compiled, target, rule, draws=4_000, seed=1, log=SILENT)
    assert given[VOI] != 0.0
    for share in (0.0, 0.3, 0.75, 1.0):
        found = iv.crossing_value_by_type(
            results, target, rule, dict.fromkeys(target.weights, share)
        )
        # A miss then says nothing about the type, and the weights stay as they are.
        assert found["value_of_information_on_miss_usd"] == 0.0
        assert found["crossing_share_over_types"] == pytest.approx(share)
        assert found["value_of_information_usd"] == pytest.approx(share * given[VOI], abs=1e-3)
        assert found[GIVEN_SE] == pytest.approx(share * given[GIVEN_SE], abs=1e-3)
        assert found[LOST] == pytest.approx(share * given[LOST], abs=1e-3)
        assert found["share_changing_decision"] == pytest.approx(
            share * given["share_changing_decision"]
        )


def test_a_miss_moves_the_weights_towards_the_types_the_hole_would_miss(compiled):
    target = _target("go")
    keys = list(compiled.model.keys)
    weights = np.array([target.weights.get(key, 0.0) for key in keys])
    values = np.array([target.value_given_type.get(key, 0.0) for key in keys])
    results = iv.crossing_results(compiled, target, draws=4_000, seed=1, log=SILENT)
    # The hole meets the target in nine of ten of the porphyry's realisations and in one of ten
    # of every other type's: missing it says the porphyry is unlikely.
    shares = {key: 0.9 if key == "porphyry_cu_mo" else 0.1 for key in target.weights}
    share = np.array([shares.get(key, 0.0) for key in keys])
    missed = weights * (1 - share) / (weights * (1 - share)).sum()
    rule = Decision(0.2, 0.05, 0.1, 2.6e9)
    found = iv.crossing_value_by_type(results, target, rule, shares)
    value_now = float(weights @ values)
    assert found["value_mean_after_miss_usd"] == pytest.approx(float(missed @ values))
    assert found["value_mean_after_miss_usd"] < 0.3 * value_now
    # A go target a miss shows worth less than the minimum saves that shortfall on a miss.
    assert found["value_of_information_on_miss_usd"] == pytest.approx(
        rule.minimum_value_usd - float(missed @ values)
    )
    assert found["crossing_share_over_types"] == pytest.approx(float(weights @ share))
    # A crossing says the porphyry is likelier, as its readings do; the update over both stays
    # an exact Bayes update in the crossing, so the weights still average back closely.
    assert found["largest_weight_drift"] < 0.1
    # The other way round, missing says the porphyry is likelier, and a miss raises the value.
    other = {key: 0.1 if key == "porphyry_cu_mo" else 0.9 for key in target.weights}
    raised = iv.crossing_value_by_type(results, target, rule, other)
    assert raised["value_mean_after_miss_usd"] > value_now
    with pytest.raises(ValueError, match="no crossing share"):
        iv.crossing_value_by_type(results, target, rule, {"porphyry_cu_mo": 0.5})


def _weights(score: np.ndarray) -> np.ndarray:
    score = score - score.max(axis=1, keepdims=True)
    updated = np.exp(score)
    return updated / updated.sum(axis=1, keepdims=True)


def _without_log(results, target, rule) -> dict:
    """A crossing hole's value of information about ``target`` as it was taken before the hole
    logged whether its target is mineralised: the weights moved by its other evidence alone and
    every type's chance of a deposit left as it is."""

    keys, prior = list(results.keys), results.prior
    updated = _weights(results.score)
    after = target.row(updated, keys)
    before = target.row(prior[None, :], keys)
    value_now = float(before["value_mean_usd"][0])
    go_now = bool(rule.is_go(before["p_economic_low"][0], value_now))
    go_after = rule.is_go(after["p_economic_low"], after["value_mean_usd"])
    gain = iv.decision_gains(rule, before, after)
    return {
        VOI: float(gain.mean()),
        GIVEN_SE: float(gain.std(ddof=1) / math.sqrt(len(gain))),
        LOST: float(np.maximum(-gain, 0.0).mean()),
        "share_changing_decision": float((go_after != go_now).mean()),
        "value_mean_now_usd": value_now,
        **{
            f"value_mean_after_p{int(100 * q)}_usd": float(np.quantile(after["value_mean_usd"], q))
            for q in (0.1, 0.5, 0.9)
        },
        "largest_weight_drift": float(np.abs(updated.mean(axis=0) - prior).max()),
    }


def _without_log_by_type(results, target, rule, shares) -> dict:
    """``crossing_value_by_type`` as it was before the hole logged whether its target is
    mineralised."""

    keys = list(results.keys)
    share = np.array([float(shares.get(key, 0.0)) for key in keys])
    before = target.row(results.prior[None, :], keys)
    value_now = float(before["value_mean_usd"][0])
    go_now = bool(rule.is_go(before["p_economic_low"][0], value_now))
    with np.errstate(divide="ignore", invalid="ignore"):
        crossed = np.nan_to_num(_weights(results.score + np.log(share)[None, :]))
        missed_score = np.log(results.prior) + np.log1p(-share)
    met = share[results.truth]
    after = target.row(crossed, keys)
    gain_met = np.where(met > 0, iv.decision_gains(rule, before, after), 0.0)
    go_met = rule.is_go(after["p_economic_low"], after["value_mean_usd"])
    missed = _weights(missed_score[None, :])
    after_miss = target.row(missed, keys)
    gain_missed = float(iv.decision_gains(rule, before, after_miss)[0])
    go_missed = bool(rule.is_go(after_miss["p_economic_low"][0], after_miss["value_mean_usd"][0]))
    gain = met * gain_met + (1.0 - met) * gain_missed
    lost = met * np.maximum(-gain_met, 0.0) + (1.0 - met) * max(-gain_missed, 0.0)
    changed = met * (go_met != go_now) + (1.0 - met) * (go_missed != go_now)
    drift = (met[:, None] * crossed + (1.0 - met)[:, None] * missed).mean(axis=0)
    return {
        "value_of_information_usd": float(gain.mean()),
        GIVEN_SE: float(gain.std(ddof=1) / math.sqrt(len(gain))),
        LOST: float(lost.mean()),
        "share_changing_decision": float(changed.mean()),
        "value_of_information_on_miss_usd": gain_missed,
        "largest_weight_drift": float(np.abs(drift - results.prior).max()),
    }


@pytest.mark.parametrize(
    "rule",
    [
        Decision(0.2, 0.05, 0.1, 3.2e9),  # a no-go the results can lift
        Decision(0.2, 0.05, 0.1, 2.6e9),  # a go the results can show worth less
        Decision(0.2, 0.05, 0.1, 1.0),  # a go only the floor can turn away
        Decision(0.2, 0.05, 0.1, 1.5e8),  # with a chance of a deposit, a go to be turned away
    ],
)
@pytest.mark.parametrize("existence", [None, HELD])
def test_a_log_that_tells_nothing_about_a_deposit_leaves_every_value_exactly_as_it_was(
    compiled, rule, existence
):
    target = _target("go", existence=existence)
    informative = iv.crossing_results(compiled, target, draws=4_000, seed=1, log=LOGGED)
    shares = {"porphyry_cu_mo": 0.9, "polymetallic_vein": 0.4, "intrusion_related_gold": 0.6}
    shares |= {"barren_lithology": 0.2}
    for chance in (0.05, 0.3, 0.9):
        log = iv.MineralisedLog(chance, chance)
        results = iv.crossing_results(compiled, target, draws=4_000, seed=1, log=log)
        # The log is drawn last: every draw before it is the same whatever the log.
        assert np.array_equal(results.truth, informative.truth)
        assert np.array_equal(results.score, informative.score)
        found = iv.information_value(
            compiled, target, rule, draws=4_000, seed=1, log=log, results=results
        )
        without = _without_log(results, target, rule)
        assert {key: found[key] for key in without} == without
        assert found["p_deposit_after_mineralised_log"] == pytest.approx(found["p_deposit_now"])
        assert found["p_deposit_after_unmineralised_log"] == pytest.approx(found["p_deposit_now"])
        by_type = iv.crossing_value_by_type(results, target, rule, shares)
        before = _without_log_by_type(results, target, rule, shares)
        assert {key: by_type[key] for key in before} == before


def test_a_mineralised_log_raises_the_chance_of_a_deposit_and_an_unmineralised_one_lowers_it(
    compiled,
):
    target = _target("no-go", existence=HELD)
    found = iv.information_value(
        compiled, target, Decision(0.2, 0.05, 0.1, 3.2e9), draws=2_000, seed=1, log=LOGGED
    )
    now = found["p_deposit_now"]
    # The porphyry, the vein and intrusion-related gold each by its weight and its chance; barren
    # rock never holds a deposit.
    assert now == pytest.approx(0.4 * 0.05 + 0.2 * 0.2 + 0.1 * 0.1)
    hit = found["p_deposit_after_mineralised_log"]
    miss = found["p_deposit_after_unmineralised_log"]
    assert miss < now < hit
    # Bayes' rule over the deposit type and whether a deposit lies there.
    mineralised = now * 0.8 + (1.0 - now) * 0.24
    assert found["p_mineralised_log"] == pytest.approx(mineralised)
    assert hit == pytest.approx(now * 0.8 / mineralised)
    assert miss == pytest.approx(now * 0.2 / (1.0 - mineralised))
    assert mineralised * hit + (1.0 - mineralised) * miss == pytest.approx(now)
    # Each type is worth its weight and its chance of a deposit together, which a log moves as
    # it moves the chance of a deposit as a whole.
    value = found["value_mean_now_usd"]
    assert found["value_mean_after_mineralised_log_usd"] == pytest.approx(value * 0.8 / mineralised)
    assert found["value_mean_after_unmineralised_log_usd"] == pytest.approx(
        value * 0.2 / (1.0 - mineralised)
    )


def test_a_hole_that_reads_nothing_else_new_is_valued_by_its_log_of_mineralisation(compiled):
    """A target that has shown every kind of evidence a hole reads, as Nudengiin Khar's deposit
    bodies have: before the log, no result could change its decision and a crossing hole was
    worth nothing. Whether the hole logs the target mineralised still moves its chance of a
    deposit, and that is what a hole into it is worth."""

    everything = iv.hole_readings(compiled)
    target = _target("undecided", observed=everything, existence=HELD)
    probe = iv.information_value(
        compiled, target, Decision(0.2, 0.05, 0.1, 1e30), draws=2_000, seed=1, log=LOGGED
    )
    now = probe["value_mean_now_usd"]
    hit = probe["value_mean_after_mineralised_log_usd"]
    miss = probe["value_mean_after_unmineralised_log_usd"]
    assert miss < now < hit
    # A minimum between the value now and after a mineralised log: not pursued now, a go after
    # a mineralised log.
    rule = Decision(0.2, 0.05, 0.1, (now + hit) / 2)
    silent = iv.information_value(compiled, target, rule, draws=4_000, seed=1, log=SILENT)
    assert silent["kinds_read"] == 0 and silent[VOI] == 0.0
    found = iv.information_value(compiled, target, rule, draws=4_000, seed=1, log=LOGGED)
    assert found[VOI] == pytest.approx(
        found["p_mineralised_log"] * (hit - rule.minimum_value_usd), rel=0.02
    )
    assert found["share_changing_decision"] == pytest.approx(found["p_mineralised_log"], rel=0.02)
    assert found[LOST] == 0.0
    # A go now that an unmineralised log takes below the minimum saves that shortfall.
    rule = Decision(0.2, 0.05, 0.1, (now + miss) / 2)
    saved = iv.information_value(compiled, target, rule, draws=4_000, seed=1, log=LOGGED)
    assert saved[VOI] == pytest.approx(
        (1.0 - saved["p_mineralised_log"]) * (rule.minimum_value_usd - miss), rel=0.02
    )
    # A hole that misses the target does not log it: only a crossing informs.
    results = iv.crossing_results(compiled, target, draws=4_000, seed=1, log=LOGGED)
    half = iv.crossing_value_by_type(results, target, rule, dict.fromkeys(target.weights, 0.5))
    assert half["value_of_information_on_miss_usd"] == 0.0
    assert half["value_of_information_usd"] == pytest.approx(0.5 * saved[VOI])


def test_a_target_records_the_chance_of_a_deposit_at_which_a_mineralised_log_turns_it(compiled):
    """Altan Jim's body holes were worth nothing at the low base rate because a mineralised log
    left each body below the minimum value, which said nothing of how far from a go it stood
    (review of 9 December 2026). Each target records the least factor on its types' chances of
    a deposit at which a mineralised log alone makes it a go, and its chance and value there."""

    everything = iv.hole_readings(compiled)
    target = _target("undecided", observed=everything, existence=HELD)
    probe = iv.information_value(
        compiled, target, Decision(0.2, 0.05, 0.1, 1e30), draws=2_000, seed=1, log=LOGGED
    )
    hit = probe["value_mean_after_mineralised_log_usd"]
    assert probe["flip_scale"] is None
    # A minimum three times the value after a mineralised log: the chances must roughly treble.
    rule = Decision(0.2, 0.05, 0.1, 3 * hit)
    found = iv.information_value(compiled, target, rule, draws=2_000, seed=1, log=LOGGED)
    assert found[VOI] == 0.0
    factor = found["flip_scale"]
    assert 2.5 < factor < 1 / max(HELD.values())
    scaled = _target(
        "undecided",
        observed=everything,
        existence={key: chance * factor for key, chance in HELD.items()},
    )
    at = iv.information_value(compiled, scaled, rule, draws=2_000, seed=1, log=LOGGED)
    assert at["value_mean_after_mineralised_log_usd"] == pytest.approx(rule.minimum_value_usd)
    assert found["flip_p_deposit_now"] == pytest.approx(at["p_deposit_now"])
    assert found["flip_value_mean_now_usd"] == pytest.approx(at["value_mean_now_usd"])
    # Where the log already turns it, the factor is one; a go now records none.
    easy = iv.information_value(
        compiled, target, Decision(0.2, 0.05, 0.1, hit / 2), draws=2_000, seed=1, log=LOGGED
    )
    assert easy["flip_scale"] == 1.0
    assert easy["flip_p_deposit_now"] == pytest.approx(easy["p_deposit_now"])
    gone = iv.information_value(
        compiled, target, Decision(0.2, 0.05, 0.1, 0.0), draws=2_000, seed=1, log=LOGGED
    )
    assert gone["flip_scale"] is None
    # A floor on P(economic) no log can clear leaves no factor at all.
    floored = iv.information_value(
        compiled, target, Decision(0.9, 0.05, 0.1, 3 * hit), draws=2_000, seed=1, log=LOGGED
    )
    assert floored["flip_scale"] is None


def test_a_mineralised_log_needs_chances_a_target_without_a_deposit_can_meet():
    with pytest.raises(ValueError, match="strictly between 0 and 1"):
        iv.MineralisedLog(0.8, 0.0)
    with pytest.raises(ValueError, match="given a deposit"):
        iv.MineralisedLog(1.2, 0.2)
    assert iv.MineralisedLog(0.8, 0.24).ratios == pytest.approx((0.8 / 0.24, 0.2 / 0.76))
    assert iv.MineralisedLog(0.3, 0.3).ratios == (1.0, 1.0)


def _with_shares(drill: Path, shares) -> None:
    """Every candidate of the drill run in ``drill`` given crossing shares by deposit type, as a
    calculation whose realisations carried types writes them: ``shares(row, on)`` gives the
    shares of the design ``row`` on its planned path (``on`` "planned") or deviated paths."""

    folder = drill / "06_designs"
    for name in ("Drill_Programme.csv", "Design_Options.csv", "Declared_Designs.csv"):
        table = pd.read_csv(folder / name)
        planned, deviated = [], []
        for row in table.to_dict("records"):
            known = np.isfinite(float(row.get("hit_fraction", np.nan)))
            planned.append(json.dumps(shares(row, "planned")) if known else None)
            on_paths = np.isfinite(float(row.get("deviated_hit_fraction", np.nan)))
            deviated.append(json.dumps(shares(row, "deviated")) if on_paths else None)
        table["hit_fraction_by_type"] = planned
        table["deviated_hit_fraction_by_type"] = deviated
        table.to_csv(folder / name, index=False)


def test_crossing_shares_by_type_replace_one_share_and_reduce_to_it_when_alike(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import INFORMATION_BASES, execute

    spec, inputs = _inputs(tmp_path)
    drill = inputs["drill_run"]
    execute(spec, tmp_path / "one", **inputs)
    one = pd.read_csv(tmp_path / "one" / "Hole_Values.csv").set_index("hole_id")
    assert (one["information_basis"] == INFORMATION_BASES[False]).all()

    def alike(row, on):
        share = row["deviated_hit_fraction" if on == "deviated" else "hit_fraction"]
        return dict.fromkeys(PRIORS, float(share))

    _with_shares(drill, alike)
    execute(spec, tmp_path / "alike", **inputs)
    same = pd.read_csv(tmp_path / "alike" / "Hole_Values.csv").set_index("hole_id")
    assert (same.loc[["TH-01", "TH-02"], "information_basis"] == INFORMATION_BASES[True]).all()
    assert same["value_of_information_usd"].to_dict() == pytest.approx(
        one["value_of_information_usd"].to_dict(), abs=1e-3
    )
    assert same["hole_class"].to_dict() == one["hole_class"].to_dict()

    # The porphyry's and the vein's target is met far more often than a barren rock unit's,
    # which this calculation drew no realisation of: it takes the hole's overall share.
    def apart(row, on):
        return {"porphyry_cu_mo": 0.95, "polymetallic_vein": 0.9, "intrusion_related_gold": 0.5}

    _with_shares(drill, apart)
    summary = drill / "05_targets" / "Target_Summary.json"
    link = {"hypotheses_run": "hypotheses", "value_run": "value", "target": {"kind": "area"}}
    summary.write_text(json.dumps({"realisations": 512, "deposit_types": link}), encoding="utf-8")
    execute(spec, tmp_path / "apart", **inputs)
    holes = pd.read_csv(tmp_path / "apart" / "Hole_Values.csv").set_index("hole_id")
    second = holes.loc["TH-02"]
    assert second["types_at_overall_crossing_share"] == "barren_lithology"
    assert json.loads(str(second["crossing_share_by_type"]))["porphyry_cu_mo"] == 0.95
    assert second["value_of_information_usd"] != pytest.approx(
        same.loc["TH-02", "value_of_information_usd"], abs=1.0
    )
    assert np.isfinite(second["value_of_information_on_miss_usd"])
    facts = json.loads((tmp_path / "apart" / "Hole_Value_Facts.json").read_text("utf-8"))
    crossing = facts["crossing"]
    assert crossing["holes_with_shares_by_type"] == len(holes) == 5
    assert crossing["drill_deposit_types"]["hypotheses_run"] == "hypotheses"
    assert crossing["same_hypotheses_run"] is True
    assert crossing["rule"] in facts["method"]


def _run(tmp_path, **kwargs):
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path, **kwargs)
    result = execute(spec, tmp_path / "out", **inputs)
    holes = pd.read_csv(tmp_path / "out" / "Hole_Values.csv", dtype={"design_id": str})
    return result, holes.set_index("hole_id")


def test_every_candidate_is_classed_and_ranked_by_what_it_would_learn_less_its_cost(tmp_path):
    result, holes = _run(tmp_path)
    classes = holes["hole_class"].to_dict()
    assert classes == {
        "TH-01": "resource",
        "TH-02": "exploration",
        "TV02-0002": "exploration",
        "TH-03": "not worth drilling",
        "DECL-1": "not worth drilling",
    }
    # Each design is valued once: the programme hole stands for its option.
    assert "TV01-0001" not in holes.index and "DECL-2" not in holes.index
    assert list(holes.sort_values("rank")["hole_class"]) == [
        "resource",
        "exploration",
        "exploration",
        "not worth drilling",
        "not worth drilling",
    ]
    explore = holes[holes.hole_class == "exploration"]
    assert explore["net_value_of_information_usd"].is_monotonic_decreasing
    first = holes.loc["TH-01"]
    assert first["target"] == "Porphyry ground" and first["target_decision"] == "go"
    assert first["hole_cost_usd"] == pytest.approx(5_000 + 275 * 200)
    # A hole learns about a target only where it meets it: over its deviated paths here.
    assert (first["crossing_share"], first["crossing_basis"]) == (0.55, "deviated paths")
    second = holes.loc["TH-02"]
    assert second["targets_tested"] == "area:Open ground; body:open body"
    targets = pd.read_csv(tmp_path / "out" / "Target_Information.csv").set_index("target")
    best = targets.loc[second["information_target"], "value_of_information_given_crossing_usd"]
    assert second["value_of_information_usd"] == pytest.approx(0.75 * best)
    assert second["value_of_information_usd"] > second["hole_cost_usd"]
    # A hole counts only the evidence its target has not already shown: the porphyry ground's
    # weights hold its host rock, its distance to the intrusion and its magnetic level.
    read = set(str(targets.loc["Porphyry ground", "evidence_read"]).split("; "))
    assert not read & {"host_rock", "intrusion_proximity", "magnetic"} and "ip" in read
    assert {"largest_weight_drift", "held_back_by_probability_floor_alone"} <= set(targets.columns)
    # The inclined option passes through the body within its predicted interval.
    assert "body:open body" in holes.loc["TV02-0002", "targets_tested"]
    # A hole that meets no target in any plausible model tests nothing and learns nothing.
    assert pd.isna(holes.loc["DECL-1", "targets_tested"])
    assert holes.loc["DECL-1", "value_of_information_usd"] == 0.0
    facts = json.loads((tmp_path / "out" / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    assert facts["status"].startswith("PROVISIONAL")
    assert {"drilling.cost_per_m", "decision.minimum_value_usd"} <= set(facts["unconfirmed"])
    assert facts["drilling"]["cost_per_m"]["source"] == "test"
    assert set(facts["not_worth_drilling"]) == {"TH-03", "DECL-1"}
    assert facts["runs"]["value_run"] == "value" and facts["runs"]["drill_run"] == "drill"
    assert "magnetic" in facts["readings"] and len(facts["holes"]) == 5
    assert result["classes"] == {"resource": 1, "exploration": 2, "not worth drilling": 2}
    summary = (tmp_path / "out" / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    assert "not probabilities of discovery" in summary and "Eidsvik" in summary
    # The targets' values are after-tax net present values, with capital and discounting.
    assert "after-tax net present value" in facts["qualification"]
    assert "undiscounted" not in facts["qualification"]
    assert "no capital cost" not in facts["qualification"]
    # The test run's body records no cells, so it is read as its prism, and the run says so.
    crossings = facts["body_crossings"]
    assert crossings["bodies_without_cells"] == ["open body"]
    assert (crossings["read_by_cells"], crossings["read_by_prism"]) == (0, 2)
    assert "except those that record none (open body)" in summary


def test_a_hole_kept_without_an_accessible_site_is_starred_with_its_footnote(tmp_path):
    """A hole the drill calculation kept though no site met the collar slope limit or the
    vehicle reach (the owner's decision of 8 December 2026) keeps its flag in Hole_Values.csv and
    is named with an asterisk in the summary, whose footnote the drill run's record words."""

    from mining_pipeline.core.drilling.collar_sites import site_footnote
    from mining_pipeline.engine.workflows.hole_value import execute
    from tests.helpers.proposed import SITE_RECORD, without_access

    spec, inputs = _inputs(tmp_path)
    without_access(inputs["drill_run"])
    execute(spec, tmp_path / "out", **inputs)
    holes = pd.read_csv(tmp_path / "out" / "Hole_Values.csv").set_index("hole_id")
    assert holes.loc["TH-01", "site_flag"] == "unreachable"
    assert holes.drop(index="TH-01").site_flag.isna().all()
    summary = (tmp_path / "out" / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    footnote = site_footnote(SITE_RECORD)
    assert "| TH-01* |" in summary and "| TH-02 |" in summary
    assert summary.count(footnote) == 1


def test_holes_are_valued_and_classed_at_each_base_rate_with_the_chance_of_a_deposit(tmp_path):
    """With published deposit densities a target holds a deposit only with its chance, so the
    porphyry ground that TH-01 tests, a go where every type holds a deposit, is worth less than
    the minimum at either base rate: explored further, never drilled for a resource. The class
    and value of record are those at the low base rate, the high one's beside them."""

    for name in ("sure", "rates"):
        (tmp_path / name).mkdir()
    _result, sure = _run(tmp_path / "sure")
    _result, holes = _run(tmp_path / "rates", sure=False)
    first, surely = holes.loc["TH-01"], sure.loc["TH-01"]
    assert surely["hole_class"] == "resource" and surely["target_decision"] == "go"
    for rate in ("low", "high"):
        assert first[f"target_decision_{rate}"] == "undecided"
        assert first[f"hole_class_{rate}"] != "resource"
        assert first[f"target_value_mean_usd_{rate}"] < surely["target_value_mean_usd"] / 10
    assert first["target_value_mean_usd_low"] <= first["target_value_mean_usd_high"]
    assert (holes["hole_class"] == holes["hole_class_low"]).all()
    assert holes["value_of_information_usd"].to_numpy() == pytest.approx(
        holes["value_of_information_usd_low"].to_numpy()
    )
    targets = pd.read_csv(tmp_path / "rates" / "out" / "Target_Information.csv")
    assert {"decision_low", "decision_high", "value_mean_usd_low", "value_mean_usd_high"} <= set(
        targets.columns
    )
    folder = tmp_path / "rates" / "out"
    facts = json.loads((folder / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    assert facts["base_rate"] == "low" and facts["existence"]["decided_by"]["value"] == "low"
    summary = (folder / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    assert "Classes, values and ranks of record are at the low base rate" in summary
    assert "whether a deposit is there through two chances" in facts["qualification"]


def test_a_value_run_made_before_the_chance_of_a_deposit_is_refused(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path)
    facts_file = next((inputs["value_run"] / "package").glob("*_Deposit_Value_Facts.json"))
    facts = json.loads(facts_file.read_text(encoding="utf-8"))
    del facts["settings"]["existence"]
    facts_file.write_text(json.dumps(facts), encoding="utf-8")
    with pytest.raises(ValueError, match="value its targets again"):
        execute(spec, tmp_path / "out", **inputs)


def test_a_planned_hole_tests_a_body_only_where_its_interval_passes_through_its_cells():
    """BESIDE's predicted interval runs inside the L body's prism, under its flat leg and short
    of its upright one, and tests nothing; DOWN's runs down the upright leg and tests it there.
    Read as its prism, as a body that records no cells is, the L is tested by both."""

    import geopandas as gpd

    from tests.test_deposit_check import L_FOOTPRINT, _l_cells

    bodies = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"target": ["L body"], "depth_from_m": [20.0], "depth_to_m": [120.0]},
        geometry=[L_FOOTPRINT],
        crs=32649,
    )
    areas = gpd.GeoDataFrame({"target": []}, geometry=[], crs=32649)  # ty: ignore[no-matching-overload]
    cells = pd.DataFrame(_l_cells(), columns=["easting", "northing", "elevation_m"]).assign(
        target="L body", cell_m=10.0
    )
    holes = pd.DataFrame(
        [
            {"hole_id": "BESIDE", "easting": 684_850.0, "azimuth_deg": 90.0, "dip_deg": -45.0,
             "entry_m": 60.0, "exit_m": 140.0},
            {"hole_id": "DOWN", "easting": 684_995.0, "azimuth_deg": 0.0, "dip_deg": -90.0,
             "entry_m": 40.0, "exit_m": 110.0},
        ]
    ).assign(northing=5_452_000.0, rl_m=900.0)  # fmt: skip
    tested, crossings = iv.tested_targets(holes, areas, bodies, cells)
    assert tested == {"BESIDE": [], "DOWN": [("body", "L body")]}
    assert crossings.to_dict("records") == [
        {"hole_id": "DOWN", "target": "L body", "from_m": 40.0, "to_m": 110.0, "read_by": "cells"}
    ]
    tested, crossings = iv.tested_targets(holes, areas, bodies)
    assert tested == {"BESIDE": [("body", "L body")], "DOWN": [("body", "L body")]}
    assert set(crossings.read_by) == {"footprint, top and base"}


def test_holes_valued_on_one_target_are_alternatives_with_one_value_for_it(tmp_path):
    result, holes = _run(tmp_path)
    holes = holes.fillna({"holes_sharing_information_target": ""})
    # The programme hole and the inclined option both learn most about the same target of the
    # open ground: the second reads the same kinds of evidence as the first.
    second, option = holes.loc["TH-02"], holes.loc["TV02-0002"]
    target = (second["information_target_kind"], second["information_target"])
    assert target == (option["information_target_kind"], option["information_target"])
    assert second["holes_sharing_information_target"] == "TV02-0002"
    assert option["holes_sharing_information_target"] == "TH-02"
    assert holes.loc["TH-01", "holes_sharing_information_target"] == ""
    assert holes.loc["DECL-1", "holes_sharing_information_target"] == ""
    # The target has one value at programme level, its best hole's, never the two added.
    targets = pd.read_csv(tmp_path / "out" / "Target_Information.csv")
    row = targets.set_index(["kind", "target"]).loc[target]
    assert row["holes_valued_on_it"] == "TH-02; TV02-0002"
    assert row["best_hole"] == "TH-02"
    assert row["programme_value_of_information_usd"] == pytest.approx(
        second["value_of_information_usd"]
    )
    assert row["programme_value_of_information_usd"] < (
        second["value_of_information_usd"] + option["value_of_information_usd"]
    )
    # The open ground's other framing, which no hole's value is of, has no value of its own.
    other = targets[
        targets["target"].isin(["Open ground", "open body"]) & (targets["target"] != target[1])
    ].iloc[0]
    assert pd.isna(other["best_hole"]) and pd.isna(other["programme_value_of_information_usd"])
    assert result["programme_value_of_information_usd_m"][f"{target[0]}:{target[1]}"] == (
        pytest.approx(second["value_of_information_usd"] / 1e6, abs=1e-3)
    )
    assert (
        f"{other['kind']}:{other['target']}" not in result["programme_value_of_information_usd_m"]
    )
    facts = json.loads((tmp_path / "out" / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    assert "alternatives, not a sum" in facts["alternatives"]
    assert any("alternatives, not a sum" in item for item in facts["method"])
    summary = (tmp_path / "out" / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    assert facts["alternatives"] in summary


def test_a_hole_through_a_target_in_the_exploration_band_is_not_a_resource_hole(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    # At a minimum of USD 100 million the open ground is worth more than the minimum, but its
    # lower P(economic) lies in the exploration band, below the go floor of 0.25: it is
    # undecided, where a single floor of 0.1 called it a go.
    spec, inputs = _inputs(tmp_path, minimum_value=1e8)
    options = inputs["drill_run"] / "06_designs" / "Design_Options.csv"
    beside = _design(
        "TV02-0003", 2100.0, 100.0, entry=80.0, exit_=150.0, hit=0.5, pareto_optimal=True
    )
    pd.concat([pd.read_csv(options), pd.DataFrame([beside])]).to_csv(options, index=False)
    execute(spec, tmp_path / "out", **inputs)
    areas = pd.read_csv(inputs["value_run"] / "package" / "tables" / "area_values.csv")
    ground = areas.set_index("target").loc["Open ground"]
    assert ground["value_mean_usd"] >= 1e8 and 0.1 <= ground["p_economic_low"] < 0.25
    assert ground["decision"] == "undecided"
    holes = pd.read_csv(tmp_path / "out" / "Hole_Values.csv").set_index("hole_id")
    # A hole through the open ground beside its body explores; only the hole through the body,
    # a go at this minimum, is drilled for a resource.
    assert holes.loc["TV02-0003", "targets_tested"] == "area:Open ground"
    assert holes.loc["TV02-0003", "hole_class"] == "exploration"
    assert holes.loc["TH-02", "hole_class"] == "resource"


def test_a_body_is_not_credited_again_with_what_it_was_drawn_for(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    # The open body is a magnetic body whose own magnetic evidence its run left out, and whose
    # chargeability the run observed.
    spec, inputs = _inputs(tmp_path, selected={"open body": {"magnetic": ("direct",)}})
    execute(spec, tmp_path / "out", **inputs)
    targets = pd.read_csv(tmp_path / "out" / "Target_Information.csv").set_index("target")
    read = {name: set(kinds.split("; ")) for name, kinds in targets["evidence_read"].items()}
    assert not read["open body"] & {"magnetic", "ip"} and "host_rock" in read["open body"]
    # The area it lies in was drawn for nothing and has shown only its distance to an intrusion.
    assert {"magnetic", "ip", "host_rock"} <= read["Open ground"]
    assert "intrusion_proximity" not in read["Open ground"]


def test_a_hole_aimed_at_an_undecided_target_volume_is_never_a_resource_hole(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import decided_regions, execute

    spec, inputs = _inputs(tmp_path)
    drill = inputs["drill_run"]
    assert decided_regions(drill) == {"TV01": True, "TV02": True, "TV03": True}
    # An earlier run drew TV01 on persistence alone: its cells at 0.32 over 512 realisations
    # could lie below the 0.3 bar, so the volume is undecided and its hole can only explore.
    _targets(drill, tv01=0.32, decided_form=False)
    assert decided_regions(drill) == {"TV01": False, "TV02": True, "TV03": True}
    execute(spec, tmp_path / "out", **inputs)
    holes = pd.read_csv(tmp_path / "out" / "Hole_Values.csv").set_index("hole_id")
    first = holes.loc["TH-01"]
    assert not first["region_decided"]
    assert first["hole_class"] == "exploration"
    assert first["value_of_information_usd"] > first["hole_cost_usd"]


def test_a_hole_is_never_costed_without_declared_drilling_costs(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    with pytest.raises(ValueError, match="no drilling costs"):
        MineEconomics.model_validate(_economics(drilling=False)).require_drilling()
    spec, inputs = _inputs(tmp_path, drilling=False)
    with pytest.raises(ValueError, match="no drilling costs"):
        execute(spec, tmp_path / "out", **inputs)
    broken = copy.deepcopy(_economics())
    del broken["drilling"]["cost_per_m"]["source"]
    with pytest.raises(ValueError, match="source"):
        MineEconomics.model_validate(broken)


def test_economic_inputs_other_than_those_valued_with_are_refused(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path)
    economics = tmp_path / "mine_economics.json"
    document = json.loads(economics.read_text(encoding="utf-8"))
    document["prices"]["Cu"]["value"] = 12_000
    economics.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="other economic inputs"):
        execute(spec, tmp_path / "out", **inputs)


def test_the_operation_binds_its_runs_and_specification(project, tmp_path):
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.hole_value import HoleValueSpec
    from mining_pipeline.engine.workflows.operations import resolve_operation

    assert operation_spec("drilling.hole-value").native_keys == set(HoleValueSpec.model_fields)
    cfg, register, work = project
    spec, inputs = _inputs(tmp_path)
    invocation = work / "operation.json"
    invocation.write_text(
        json.dumps({"source_spec": str(spec), "inputs": {k: str(v) for k, v in inputs.items()}}),
        encoding="utf-8",
    )
    operation = resolve_operation("drilling.hole-value", invocation)
    operation.bind_context(cfg, register)
    bound = {Path(item.path).resolve() for item in operation.input_candidates() if item.path}
    assert {
        (tmp_path / "mine_economics.json").resolve(),
        (tmp_path / "deposit_models.json").resolve(),
    } <= bound
    ctx = RunContext(cfg, register, run_id="operation-test")
    operation.run(ctx)
    report = operation.qaqc(ctx)
    assert any(item.decision.name == "PENDING" for item in report.items)


def _realised(
    drill: Path,
    gains: dict[str, float],
    *,
    decision: str = "undecided",
    plan_first: str | None = None,
    plan_drills: bool = True,
    mode: str = "on",
    value_run: str = "value",
) -> None:
    """The drill calculation's own values of its designs and its economics record, as a run
    with its deposit-type link's economics on writes them (``drill_economics``)."""

    designs = drill / "06_designs"
    lengths = {"TV01-0001": 200.0, "TV02-0001": 250.0, "TV03-0001": 200.0, "TV02-0002": 300.0}
    rows = []
    for design, gain in gains.items():
        cost = 5_000.0 + 275.0 * lengths.get(design, 200.0)
        rows.append(
            {
                "design_id": design,
                "value_of_information_usd": gain,
                "value_of_information_se_usd": gain / 10.0,
                "hole_cost_usd": cost,
                "net_value_usd": gain - cost,
            }
        )
    pd.DataFrame(rows).to_csv(designs / "Design_Values.csv", index=False)
    record = {
        "mode": mode,
        "why": "test",
        "value_run": value_run,
        "now": {
            "value_mean_usd": 4.0e8,
            "p_economic_low": 0.2,
            "weight_not_valued": 0.17,
            "decision_now": decision,
            "cost_per_m_usd": 275.0,
            "cost_per_hole_usd": 5_000.0,
        },
        "values": {"file": "Design_Values.csv"},
        "types_counted_worth_nothing": {"intrusion_related_gold": 0.17},
        "economic_plan": {"first_hole": plan_first, "drill_first_hole": plan_drills}
        if plan_first
        else None,
    }
    (designs / "Designs_Summary.json").write_text(json.dumps({"economics": record}))
    summary = drill / "05_targets" / "Target_Summary.json"
    found = json.loads(summary.read_text(encoding="utf-8"))
    found["deposit_types"] = {"target": {"kind": "area", "name": "Porphyry ground"}}
    summary.write_text(json.dumps(found), encoding="utf-8")


#: The drill calculation's values of its designs: the first worth more than its cost, the
#: programme's second and the inclined option unable to change any decision, the third worth
#: less than its cost.
GAINS = {
    "TV01-0001": 2.0e6,
    "TV02-0001": 0.0,
    "TV03-0001": 1.0e4,
    "TV02-0002": 0.0,
    "DECL-1": 0.0,
}


def test_holes_take_the_drill_calculation_s_own_values_where_it_recorded_them(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path)
    _realised(inputs["drill_run"], GAINS, plan_first="TV03-0001")
    result = execute(spec, tmp_path / "out", **inputs)
    holes = pd.read_csv(tmp_path / "out" / "Hole_Values.csv", dtype={"design_id": str})
    holes = holes.set_index("design_id")
    # Every value is the calculation's, its plan's first step, and nothing is drawn here.
    for design, gain in GAINS.items():
        assert holes.loc[design, "value_of_information_usd"] == gain
        assert holes.loc[design, "value_of_information_se_usd"] == gain / 10.0
    assert holes["information_basis"].str.startswith("realisations").all()
    assert set(holes["information_target"]) == {"Porphyry ground"}
    # The target is undecided over the realisations, so no hole is a resource hole: a hole
    # worth more than its cost explores, and so does the economic plan's first hole, which the
    # plan drills although alone it is worth less than its cost. A hole that can change no
    # decision is worth nothing and is not worth drilling.
    assert holes["hole_class"].to_dict() == {
        "TV01-0001": "exploration",
        "TV03-0001": "exploration",
        "TV02-0001": "not worth drilling",
        "TV02-0002": "not worth drilling",
        "DECL-1": "not worth drilling",
    }
    assert holes.loc["TV03-0001", "first_hole_of_economic_plan"]
    assert holes.loc["TV03-0001", "value_status"] == "opens plan"
    assert holes.loc["TV01-0001", "value_status"] == "above cost"
    assert {holes.loc[design, "value_status"] for design in ("TV02-0001", "TV02-0002")} <= {
        "below cost",
        "changes no decision",
    }
    assert holes["net_value_of_information_usd"].to_dict()["TV03-0001"] < 0
    assert holes.loc["TV01-0001", "hole_cost_usd"] == pytest.approx(5_000 + 275 * 200)
    # The targets each hole tests stay as context, valued by the deposit-value run.
    assert holes.loc["TV01-0001", "target"] == "Porphyry ground"
    targets = pd.read_csv(tmp_path / "out" / "Target_Information.csv")
    assert len(targets) == 1
    row = targets.iloc[0]
    assert (row["target"], row["decision"], row["best_hole"]) == (
        "Porphyry ground",
        "undecided",
        "TH-01",
    )
    assert row["programme_value_of_information_usd"] == 2.0e6
    facts = json.loads((tmp_path / "out" / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    assert facts["basis"] == "realisations" and "readings" not in facts
    assert facts["economics"]["types_counted_worth_nothing"] == {"intrusion_related_gold": 0.17}
    assert "economic contingent plan" in facts["classes"]["exploration"]
    assert "first step" in " ".join(facts["method"])
    assert result["basis"] == "realisations" and "realisations" in result["qualification"]
    summary = (tmp_path / "out" / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    assert "Basis: the drill calculation's own values (economics on: test)." in summary
    assert "intrusion_related_gold (17% of the realisations)" in summary
    assert "first hole is TV03-0001" in summary


def test_with_the_target_a_go_over_the_realisations_its_crossing_holes_are_resource_holes(
    tmp_path,
):
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path)
    _realised(inputs["drill_run"], GAINS, decision="go")
    execute(spec, tmp_path / "out", **inputs)
    holes = pd.read_csv(tmp_path / "out" / "Hole_Values.csv").set_index("design_id")
    # Each hole aimed at a decided volume that meets the target in some plausible model drills
    # for a resource, whatever its value; the declared hole meets it in none.
    assert holes.loc["TV02-0001", "hole_class"] == "resource"
    assert holes.loc["TV02-0002", "hole_class"] == "resource"
    assert holes.loc["DECL-1", "hole_class"] == "not worth drilling"
    # Without the plan drilling it, the hole worth less than its cost is not worth drilling.
    _realised(inputs["drill_run"], GAINS, plan_first="TV03-0001", plan_drills=False)
    execute(spec, tmp_path / "again", **inputs)
    holes = pd.read_csv(tmp_path / "again" / "Hole_Values.csv").set_index("design_id")
    assert holes.loc["TV03-0001", "hole_class"] == "not worth drilling"


def test_the_drill_calculation_s_values_are_read_only_as_it_made_them(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path)
    drill = inputs["drill_run"]
    _realised(drill, GAINS, mode="off")
    with pytest.raises(ValueError, match="economics off"):
        execute(spec, tmp_path / "off", **inputs)
    _realised(drill, GAINS, value_run="other-value")
    with pytest.raises(ValueError, match="against other-value, not value"):
        execute(spec, tmp_path / "other", **inputs)
    economics = tmp_path / "mine_economics.json"
    document = json.loads(economics.read_text(encoding="utf-8"))
    _realised(drill, GAINS)
    document["drilling"]["cost_per_m"]["value"] = 300.0
    economics.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="costed its designs at USD 275.0 a metre"):
        execute(spec, tmp_path / "costs", **inputs)


def test_the_first_hole_of_a_plan_worth_drilling_is_worth_drilling():
    assert iv.classify(False, 0.0, 1e5) == "not worth drilling"
    assert iv.classify(False, 0.0, 1e5, opens_plan=True) == "exploration"
    assert iv.classify(False, 2e5, 1e5) == "exploration"
    assert iv.classify(True, -1.0, 1e5) == "resource"


def test_a_hole_s_class_carries_why_it_was_given():
    """Audit ECO-06: a hole testing no valued target and a hole valued below its cost both fall
    in the class not worth drilling, the owner's strict rule, but for different reasons: the
    first has a value of information of nought by design, since nothing it tests is valued."""

    nan = float("nan")
    judged = iv.judged_hole
    assert judged(False, 0.0, 1e5, valued=False) == {
        "hole_class": "not worth drilling",
        "value_status": "no valued target",
    }
    # A valued target whose decision no result could change, and one worth less than the hole.
    assert judged(False, 0.0, 1e5)["value_status"] == "changes no decision"
    assert judged(False, 5e4, 1e5)["value_status"] == "below cost"
    assert judged(False, -2e3, 1e5)["value_status"] == "below cost"
    assert {judged(False, v, 1e5)["hole_class"] for v in (0.0, 5e4)} == {"not worth drilling"}
    assert judged(False, 2e5, 1e5) == {"hole_class": "exploration", "value_status": "above cost"}
    # A hole that costs nothing is worth drilling only for something it would learn.
    assert judged(False, 0.0, 0.0)["value_status"] == "changes no decision"
    assert judged(False, 10.0, 0.0)["value_status"] == "above cost"
    assert judged(False, 10.0, nan)["value_status"] == "no cost"
    assert judged(False, 0.0, 1e5, opens_plan=True) == {
        "hole_class": "exploration",
        "value_status": "opens plan",
    }
    assert judged(True, -1.0, 1e5) == {"hole_class": "resource", "value_status": "go target"}
    assert set(iv.VALUE_STATUSES) >= {
        judged(*args)["value_status"] for args in ((True, 0.0, 1.0), (False, 0.0, 1.0))
    }


def test_the_hole_values_say_why_each_hole_has_its_class(tmp_path):
    _, holes = _run(tmp_path)
    status = holes["value_status"].to_dict()
    # DECL-1 meets no target in any plausible model: nothing it tests is valued.
    assert status["DECL-1"] == "no valued target"
    assert status["TH-01"] == "go target"
    assert status["TH-02"] == status["TV02-0002"] == "above cost"
    assert status["TH-03"] in {"below cost", "changes no decision"}
    for rate in ("low", "high"):
        assert holes.loc["DECL-1", f"value_status_{rate}"] == "no valued target"
    facts = json.loads((tmp_path / "out" / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    assert facts["value_statuses"] == iv.VALUE_STATUSES
    summary = (tmp_path / "out" / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    assert "not worth drilling (no valued target)" in summary


def test_a_value_of_information_is_named_a_scenario_score_of_the_model(tmp_path):
    """Audit ECO-05: the value of information reads both payoffs at the family-weighted value a
    drawn result leaves, which is not the expected payoff under the model that drew the
    results where a result changes the decision; the records and pages say what it is."""

    from mining_pipeline.products import hole_value as product

    meaning = iv.VALUE_OF_INFORMATION_MEANING
    assert "scenario" in meaning and "not a forecast of money" in meaning
    assert "not the expected payoff" in meaning
    assert meaning in product.QUALIFICATION
    assert "scenario" in product.QUALIFICATION_REALISED
    _, holes = _run(tmp_path)
    facts = json.loads((tmp_path / "out" / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    assert meaning in facts["qualification"]
    summary = (tmp_path / "out" / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    assert "scenario dollars" in summary


def _no_hole(drill: Path) -> None:
    """The drill run of ``_drill_run`` as a run that designed no hole: its one target volume lay
    too near the surface for a hole and was trenched."""

    designs = drill / "06_designs"
    for name in ("Drill_Programme.csv", "Design_Options.csv", "Declared_Designs.csv"):
        (designs / name).unlink()
    pd.DataFrame(
        [
            {
                "region_id": "TV01",
                "cells": 12,
                "deep_cells": 4,
                "expected_target_cells": 1.9,
                "priority_rank": None,
                "status": "trench_target",
                "reason": "fewer than 8 cells deeper than 30 m",
            }
        ]
    ).to_csv(designs / "Search_Coverage.csv", index=False)
    trench = {"trench_id": "TR-01", "length_m": 85.0, "azimuth_deg": 120.0}
    (designs / "Designs_Summary.json").write_text(
        json.dumps(
            {
                "designs": 0,
                "minimum_target_depth_m": 30.0,
                "trenches": {
                    "programme": [{**trench, "region_id": "TV01", "expected_target_m": 31.5}],
                    "regions": [
                        {"region_id": "TV01", "status": "trenched", "programme_trench": "TR-01"}
                    ],
                },
            }
        ),
        encoding="utf-8",
    )


def test_a_run_that_designed_no_hole_is_valued_as_empty_and_says_why(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute
    from mining_pipeline.products.hole_value import (
        HOLE_COLUMNS,
        TARGET_COLUMNS,
        read_hole_values,
    )

    spec, inputs = _inputs(tmp_path)
    # A run with holes writes exactly the columns a run of none writes empty.
    execute(spec, tmp_path / "valued", **inputs)
    assert list(pd.read_csv(tmp_path / "valued" / "Hole_Values.csv").columns) == list(HOLE_COLUMNS)
    targets = pd.read_csv(tmp_path / "valued" / "Target_Information.csv")
    assert list(targets.columns) == list(TARGET_COLUMNS)
    _no_hole(inputs["drill_run"])
    out = tmp_path / "out"
    result = execute(spec, out, **inputs)
    assert result["holes"] == [] and set(result["classes"].values()) == {0}
    holes = pd.read_csv(out / "Hole_Values.csv")
    assert holes.empty and list(holes.columns) == list(HOLE_COLUMNS)
    assert pd.read_csv(out / "Target_Information.csv").empty
    facts = json.loads((out / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    assert facts["basis"] == "no hole" and facts["holes"] == []
    statement = facts["no_hole"]["statement"]
    assert statement.startswith("No hole was designed because every target volume (TV01)")
    assert any("trench TR-01 crosses it" in reason for reason in facts["no_hole"]["reasons"])
    assert facts["runs"]["drill_run"] == "drill"
    summary = (out / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    assert "## No hole designed" in summary and statement in summary
    # A drill package reads the record as any other: no hole to class.
    (out / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.hole-value"}), encoding="utf-8"
    )
    read = read_hole_values(out)
    assert read.drill_run == "drill" and read.holes.empty and read.drawn(["TV01-0001"]) == []


def test_declared_holes_none_of_which_was_evaluated_are_valued_as_no_hole(tmp_path):
    """Sant's run of 24 November 2026: the specification declares earlier holes, but their
    target volume is not among the run's drill regions, so none is evaluated; the run is valued
    as one that designed no hole rather than failing on the unevaluated rows."""

    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path)
    _no_hole(inputs["drill_run"])
    pd.DataFrame(
        [
            {
                "design_id": "STDH-01-R4",
                "region_id": "TV01",
                "status": "region not among this run's drill regions",
                "basis": "an earlier delivered hole",
            }
        ]
    ).to_csv(inputs["drill_run"] / "06_designs" / "Declared_Designs.csv", index=False)
    result = execute(spec, tmp_path / "out", **inputs)
    assert result["holes"] == [] and set(result["classes"].values()) == {0}
    assert pd.read_csv(tmp_path / "out" / "Hole_Values.csv").empty


def test_a_near_miss_hole_carries_its_tier_and_is_never_a_resource_hole(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path)
    designs = Path(inputs["drill_run"]) / "06_designs"
    programme = pd.read_csv(designs / "Drill_Programme.csv", dtype={"design_id": str})
    # The run's first hole as a near-miss hole: aimed at a near miss, no target volume.
    first = programme["drill_hole_id"] == "TH-01"
    # A run made before the tiers wrote none: an empty tier is a target hole.
    programme["tier"] = np.where(first, "near miss", "")
    programme.loc[first, "region_id"] = "NM01"
    programme.to_csv(designs / "Drill_Programme.csv", index=False)
    execute(spec, tmp_path / "out", **inputs)
    holes = pd.read_csv(tmp_path / "out" / "Hole_Values.csv").set_index("hole_id")
    assert holes.loc["TH-01", "tier"] == "near miss" and holes.loc["TH-02", "tier"] == "target"
    assert holes.loc["TH-01", "hole_class"] != "resource"
    assert not holes.loc["TH-01", "region_decided"]
    summary = (tmp_path / "out" / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    # Beside the target hole TH-02 the near-miss hole is named as no target.
    assert "**NOT TARGET HOLES among them: beside its target holes" in summary
    assert "| TH-01 | programme | NEAR MISS (NOT A TARGET) |" in summary
    facts = json.loads((tmp_path / "out" / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    assert {hole["hole_id"]: hole["tier"] for hole in facts["holes"]}["TH-01"] == "near miss"


def _with_body_hole(drill: Path, body: str = "open body") -> None:
    """``drill`` with a deposit-body hole TH-DB01 aimed through ``body``: vertical through the
    open body's prism from 50 to 250 m, meeting the calculation's target in no plausible model,
    and nine in ten of its deviated paths running the minimum target metres through the body."""

    designs = drill / "06_designs"
    programme = pd.read_csv(designs / "Drill_Programme.csv", dtype={"design_id": str})
    hole = _design(
        "DB01-0001",
        2500.0,
        500.0,
        length=300.0,
        entry=np.nan,
        exit_=np.nan,
        hit=0.0,
        drill_hole_id="TH-DB01",
        deviated_hit_fraction=0.0,
        tier="deposit body",
        stage="DEPOSIT BODY",
        programme_rank=4,
        body_target=body,
        body_id=body,
        body_m=200.0,
        body_from_m=50.0,
        body_to_m=250.0,
        body_crossing_share=0.9,
    )
    pd.concat([programme, pd.DataFrame([hole])], ignore_index=True).to_csv(
        designs / "Drill_Programme.csv", index=False
    )
    _with_bodies_run(drill)


def _with_bodies_run(drill: Path) -> None:
    """``drill``'s ``Designs_Summary.json`` naming the deposit-hypotheses run its deposit-body
    tier read, as a finished calculation records it."""

    path = drill / "06_designs" / "Designs_Summary.json"
    summary = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    summary["hole_tiers"] = {"deposit_bodies": {"hypotheses_run": "hypotheses"}}
    path.write_text(json.dumps(summary), encoding="utf-8")


def test_a_deposit_body_hole_is_valued_by_the_body_it_is_aimed_at(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path)
    _with_body_hole(inputs["drill_run"])
    execute(spec, tmp_path / "out", **inputs)
    holes = pd.read_csv(tmp_path / "out" / "Hole_Values.csv").set_index("hole_id")
    hole = holes.loc["TH-DB01"]
    assert hole["tier"] == "deposit body"
    # It tests the body it is aimed at alone, though the calculation's target is met in no
    # plausible model along it; its share is that of its paths through the body.
    assert hole["targets_tested"] == "body:open body"
    assert (hole["information_target"], hole["information_target_kind"]) == ("open body", "body")
    assert hole["crossing_share"] == pytest.approx(0.9)
    assert hole["crossing_basis"] == "deviated paths through the body's own cells"
    assert hole["information_basis"].startswith("deposit body")
    targets = pd.read_csv(tmp_path / "out" / "Target_Information.csv").set_index("target")
    given = targets.loc["open body", "value_of_information_given_crossing_usd"]
    assert hole["value_of_information_usd"] == pytest.approx(0.9 * as_float(given))
    # Aimed at no target volume, it is at most an exploration hole.
    assert hole["hole_class"] in ("exploration", "not worth drilling")
    assert not hole["region_decided"]
    facts = json.loads((tmp_path / "out" / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    assert facts["deposit_body_holes"]["holes"] == ["TH-DB01"]
    assert any(line.startswith("A deposit-body hole") for line in facts["method"])
    summary = (tmp_path / "out" / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    assert "| TH-DB01 | programme | DEPOSIT BODY (tests a deposit-hypothesis body) |" in summary
    assert "deposit-body holes" in summary


def test_a_barren_first_deposit_body_hole_kept_beyond_its_limits_is_valued_as_any(tmp_path):
    """The owner's decisions of 8 December 2026: a deposit-body hole through a body whose run
    ranks barren ground first, kept though it breaks a limit of the hole, is valued by its body
    as every deposit-body hole is, and keeps both flags: its row, its tier cell and the footnote
    of its asterisk, worded from the drill run's record, say so."""

    from mining_pipeline.core.drilling.body_holes import BARREN_FIRST_HOLE
    from mining_pipeline.core.drilling.collar_sites import site_footnote
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path)
    drill = inputs["drill_run"]
    _with_body_hole(drill)
    designs = drill / "06_designs"
    programme = pd.read_csv(designs / "Drill_Programme.csv", dtype={"design_id": str})
    body = programme.drill_hole_id == "TH-DB01"
    programme["site_flag"] = None
    programme["body_flag"] = None
    programme.loc[body, "site_flag"] = "longer than the 300 m maximum"
    programme.loc[body, "body_flag"] = BARREN_FIRST_HOLE
    programme.to_csv(designs / "Drill_Programme.csv", index=False)
    record = {"maximum_terrain_slope_deg": 15.0, "maximum_length_m": 300.0,
              "minimum_separation_m": 50.0}  # fmt: skip
    path = designs / "Designs_Summary.json"
    summary = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    path.write_text(json.dumps({**summary, "collar_sites": record}), encoding="utf-8")
    execute(spec, tmp_path / "out", **inputs)
    holes = pd.read_csv(tmp_path / "out" / "Hole_Values.csv").set_index("hole_id")
    hole = holes.loc["TH-DB01"]
    assert hole["site_flag"] == "longer than the 300 m maximum"
    assert hole["body_flag"] == BARREN_FIRST_HOLE
    assert holes.drop(index="TH-DB01").body_flag.isna().all()
    targets = pd.read_csv(tmp_path / "out" / "Target_Information.csv").set_index("target")
    given = targets.loc["open body", "value_of_information_given_crossing_usd"]
    assert hole["value_of_information_usd"] == pytest.approx(0.9 * as_float(given))
    summary = (tmp_path / "out" / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    assert (
        "| TH-DB01* | programme | DEPOSIT BODY (tests a deposit-hypothesis body; "
        f"{BARREN_FIRST_HOLE}) |"
    ) in summary
    assert summary.count(site_footnote(record, beyond=True)) == 1
    assert site_footnote(record) not in summary


def test_on_the_realisations_basis_a_deposit_body_hole_is_still_valued_by_its_body(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path)
    _with_body_hole(inputs["drill_run"])
    _realised(inputs["drill_run"], GAINS)
    execute(spec, tmp_path / "out", **inputs)
    holes = pd.read_csv(tmp_path / "out" / "Hole_Values.csv").set_index("hole_id")
    assert str(holes.loc["TH-DB01", "information_basis"]).startswith("deposit body")
    assert holes.loc["TH-DB01", "information_target"] == "open body"
    assert str(holes.loc["TH-01", "information_basis"]).startswith("realisations")
    # One ranking over both, each rank once.
    assert sorted(holes["rank"]) == list(range(1, len(holes) + 1))
    targets = pd.read_csv(tmp_path / "out" / "Target_Information.csv")
    assert set(targets["target"]) == {"Porphyry ground", "open body"}
    assert targets.set_index("target").loc["open body", "best_hole"] == "TH-DB01"


def test_a_deposit_body_hole_through_a_body_the_value_run_does_not_value_is_refused(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path)
    _with_body_hole(inputs["drill_run"], body="a body of another run")
    with pytest.raises(ValueError, match="does not value the body a body of another run"):
        execute(spec, tmp_path / "out", **inputs)


def test_deposit_body_holes_are_valued_against_the_run_they_were_drilled_through(tmp_path):
    """A drill calculation records the deposit-hypotheses run its deposit-body tier read, from its
    link or from designs.tiers.deposit_bodies alone; its holes are valued against that run (and
    the value run of it), and another run is refused."""

    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path)
    _with_body_hole(inputs["drill_run"])
    summary = Path(inputs["drill_run"]) / "06_designs" / "Designs_Summary.json"
    record = {"hole_tiers": {"deposit_bodies": {"hypotheses_run": "hypotheses"}}}
    summary.write_text(json.dumps(record), encoding="utf-8")
    execute(spec, tmp_path / "out", **inputs)
    holes = pd.read_csv(tmp_path / "out" / "Hole_Values.csv").set_index("hole_id")
    assert holes.loc["TH-DB01", "information_target"] == "open body"
    record["hole_tiers"]["deposit_bodies"]["hypotheses_run"] = "bkh-deposit-hypotheses-other"
    summary.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError, match="through the bodies of bkh-deposit-hypotheses-other"):
        execute(spec, tmp_path / "out2", **inputs)


def test_a_crossing_hole_logs_mineralisation_by_the_processing_standard_s_chances(tmp_path):
    from mining_pipeline.core.processing_standard import processing_standard

    section = processing_standard()["operations"]["drilling.hole-value"]
    declared = section["specification"]["mineralised_log"]
    assert 0.0 < declared["given_no_deposit"] < declared["given_deposit"] <= 1.0
    for reason in section["basis"].values():
        assert reason.startswith("Judgement: ") and "owner's review" in reason

    (tmp_path / "standard").mkdir()
    _run(tmp_path / "standard", sure=False, log=None)
    folder = tmp_path / "standard" / "out"
    facts = json.loads((folder / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    logged = facts["mineralised_log"]
    assert logged["given_deposit"] == declared["given_deposit"]
    assert logged["given_no_deposit"] == declared["given_no_deposit"]
    assert logged["basis"] == {
        "given_deposit": section["basis"]["mineralised_log.given_deposit"],
        "given_no_deposit": section["basis"]["mineralised_log.given_no_deposit"],
    }
    # What counts as mineralised is the drill calculation's own: its minimum target length and
    # follow-up level, here their defaults.
    assert (logged["minimum_intersection_m"], logged["follow_up_favour"]) == (10.0, 0.5)
    assert logged["statement"] in facts["method"]
    assert logged["drill_channel_not_read"] in logged["statement"]
    assert logged["drill_logging_channel"] is None
    targets = pd.read_csv(folder / "Target_Information.csv")
    assert (targets["p_deposit_after_mineralised_log"] > targets["p_deposit_now"]).all()
    assert (targets["p_deposit_now"] > targets["p_deposit_after_unmineralised_log"]).all()
    assert (targets["value_mean_after_mineralised_log_usd"] > targets["value_mean_usd"]).all()
    summary = (folder / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    assert "Chance of a deposit now, after a mineralised log alone" in summary
    assert logged["statement"] in summary

    # A specification's own chances carry its own reasons, and the drill calculation's logging
    # channel is set beside them where it recorded one.
    (tmp_path / "own").mkdir()
    spec, inputs = _inputs(tmp_path / "own", sure=False, log=(0.9, 0.3))
    summary_path = inputs["drill_run"] / "06_designs" / "Designs_Summary.json"
    channel = {"on_target": 0.24, "off_target": 0.05, "target_reading": "declared", "basis": "b"}
    summary_path.write_text(
        json.dumps({"information": {"logging_channel": channel}}), encoding="utf-8"
    )
    from mining_pipeline.engine.workflows.hole_value import execute

    execute(spec, tmp_path / "own" / "out", **inputs)
    own = json.loads((tmp_path / "own" / "out" / "Hole_Value_Facts.json").read_text("utf-8"))
    assert own["mineralised_log"]["basis"]["given_deposit"] == "The test's own chance, 0.9."
    assert own["mineralised_log"]["likelihood_ratio_mineralised"] == pytest.approx(3.0)
    assert own["mineralised_log"]["drill_logging_channel"] == channel
    assert "0.240 on target and 0.050 off it" in own["mineralised_log"]["statement"]


def _timed(tmp_path, *, drill_spec: dict | None = None):
    """The test's specification with rig time declared, its inputs with the synthetic drillhole
    database run (``tests.helpers.rig_time``), and the drill run's recorded specification
    extended by ``drill_spec`` where given."""

    spec, inputs = _inputs(tmp_path)
    rig_reports.equipment(tmp_path / "rigs.json")
    document = json.loads(spec.read_text(encoding="utf-8"))
    document["rig_time"] = rig_reports.rig_time_spec()
    spec.write_text(json.dumps(document), encoding="utf-8")
    if drill_spec is not None:
        native = Path(inputs["drill_run"]) / "Operation_Native_Spec.json"
        recorded = json.loads(native.read_text(encoding="utf-8"))
        native.write_text(json.dumps({**recorded, **drill_spec}), encoding="utf-8")
    return spec, {**inputs, "database_run": rig_reports.database_run(tmp_path / "database")}


def test_each_hole_is_timed_on_each_rig_from_a_database_run_s_shift_reports(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute, source_paths

    spec, inputs = _timed(tmp_path)
    out = tmp_path / "out"
    result = execute(spec, out, **inputs)
    holes = pd.read_csv(out / "Hole_Values.csv").set_index("hole_id")
    words = {str(hole): str(text) for hole, text in holes["rig_time"].items()}
    times = {str(hole): json.loads(str(text)) for hole, text in holes["rig_time_by_rig"].items()}
    by_rig = times["TH-01"]
    # The drill run declares no core size, so each rig's most conservative capacity stands.
    assert by_rig["Small"]["capacity_m"] == 250.0 and by_rig["Large"]["capacity_m"] == 900.0
    # 200 m at the Small's pooled 26 m a shift, two shifts a day; the range is that of its
    # fastest (40 m a shift) and slowest (15 m a shift) measured hole.
    assert by_rig["Small"]["days"] == pytest.approx(200 / 26 / 2, abs=0.01)
    assert (by_rig["Small"]["days_low"], by_rig["Small"]["days_high"]) == pytest.approx(
        (2.5, 200 / 15 / 2), abs=0.01
    )
    assert by_rig["Large"]["total_days"] == pytest.approx((200 / 31 + 2) / 2, abs=0.01)
    assert by_rig["Small"]["beyond_measured_depth"] and by_rig["Small"]["move_days"] == 0.0
    assert words["TH-01"].startswith(
        "Small: 3.8 (2.5-6.7) days drilling, 7.7 shifts, moving within the shift the move began "
        "in, deeper than any shift measured on it; Large: 3.2 (2.5-4.0) days drilling"
    )
    # The 300 m option is beyond the Small's most conservative capacity and says so.
    option = times["TV02-0002"]["Small"]
    assert not option["drillable"] and "beyond the Small's 250 m" in option["note"]
    assert "Small cannot drill it" in words["TV02-0002"]
    timed = pd.read_csv(out / "Hole_Rig_Time.csv")
    assert len(timed) == 2 * len(holes) and set(timed["rig"]) == {"Small", "Large"}
    rates = pd.read_csv(out / "Rig_Rates.csv")
    assert set(rates["hole_id"]) == {"H1", "H2", "H3", "L1", "L2", "L3"}
    facts = json.loads((out / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    assert facts["runs"]["database_run"] == "database"
    record = facts["rig_time"]
    assert record["rows"] == {
        "drilling_shifts": 17,
        "read": 14,
        "left_out": 3,
        "left_out_by_reason": {
            "rig written as Unsure: the report marks the rig unverified": 1,
            "no rig written": 1,
            "rig written as L-9: no company rig": 1,
        },
        "other_tables": {"casing": 1},
    }
    assert record["core_size"] is None and record["rates"]["Small"]["metres_per_day"] == 52.0
    # The programme is the drill calculation's three programme holes, each with one move.
    programme = record["programme"]
    assert programme["holes"] == ["TH-01", "TH-02", "TH-03"]
    assert programme["by_rig"]["Small"]["days"] == pytest.approx(650 / 26 / 2)
    assert programme["by_rig"]["Large"]["move_days"] == 3.0
    assert result["rig_time"]["programme_total_days"]["Small"] == round(650 / 26 / 2, 1)
    assert {"Hole_Rig_Time.csv", "Rig_Rates.csv"} <= set(result["outputs"])
    summary = (out / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    assert "## Time on each rig" in summary and "| Small | S-1, S1 | 3 |" in summary
    assert "drillhole database database (rig time)" in summary
    assert "L3 on the Large (its stretch holds rows not of the Large" in record["statement"]
    # The rig file is bound as an input of the operation.
    bound = source_paths(json.loads(spec.read_text(encoding="utf-8")), spec.parent)
    assert (tmp_path / "rigs.json").resolve() in bound


def test_the_operation_times_its_holes_from_the_database_run_it_is_given(project, tmp_path):
    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import resolve_operation

    cfg, register, work = project
    spec, inputs = _timed(tmp_path)
    invocation = work / "operation.json"
    invocation.write_text(
        json.dumps({"source_spec": str(spec), "inputs": {k: str(v) for k, v in inputs.items()}}),
        encoding="utf-8",
    )
    operation = resolve_operation("drilling.hole-value", invocation)
    operation.bind_context(cfg, register)
    bound = {Path(item.path).resolve() for item in operation.input_candidates() if item.path}
    assert (tmp_path / "rigs.json").resolve() in bound
    ctx = RunContext(cfg, register, run_id="operation-rig-test")
    operation.run(ctx)
    output = ctx.phase_dir(operation.id) / "scientific"
    facts = json.loads((output / "Operation_Facts.json").read_text(encoding="utf-8"))
    assert facts["result"]["rig_time"]["metres_per_day"] == {"Small": 52.0, "Large": 62.0}


def test_holes_are_timed_at_the_drill_calculation_s_core_size(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _timed(tmp_path, drill_spec={"designs": {"search": {"core_size": "HQ"}}})
    execute(spec, tmp_path / "out", **inputs)
    holes = pd.read_csv(tmp_path / "out" / "Hole_Values.csv").set_index("hole_id")
    option = json.loads(str(holes.at["TV02-0002", "rig_time_by_rig"]))
    assert option["Small"]["capacity_m"] == 400.0 and option["Small"]["drillable"]
    facts = json.loads((tmp_path / "out" / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    assert facts["rig_time"]["core_size"] == "HQ"


def test_rig_time_and_a_database_run_go_together(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _timed(tmp_path)
    alone = {key: value for key, value in inputs.items() if key != "database_run"}
    with pytest.raises(ValueError, match="go together"):
        execute(spec, tmp_path / "out", **alone)
    document = json.loads(spec.read_text(encoding="utf-8"))
    declared = document.pop("rig_time")
    spec.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="does not declare"):
        execute(spec, tmp_path / "out", **inputs)
    # A rig the equipment file does not hold is refused.
    document["rig_time"] = {**declared, "rigs": {"Small": ["S-1", "S1"], "Huge": ["L-1"]}}
    spec.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match=r"\['Huge'\], which rigs.json does not hold"):
        execute(spec, tmp_path / "out", **inputs)


def test_a_run_that_designed_no_hole_still_records_the_rates_it_measured(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _timed(tmp_path)
    _no_hole(inputs["drill_run"])
    execute(spec, tmp_path / "out", **inputs)
    facts = json.loads((tmp_path / "out" / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    assert facts["rig_time"]["rates"]["Large"]["metres_per_shift"] == pytest.approx(31.0)
    assert facts["rig_time"]["programme"]["holes"] == []
    assert pd.read_csv(tmp_path / "out" / "Hole_Rig_Time.csv").empty


def test_the_class_rules_say_where_a_hole_of_neither_class_is_drawn():
    """REL-05: a hole that is neither a resource nor an exploration hole is drawn in a drill
    package whose economics does not filter its holes (the default), with its value and no
    class, so the rules may not say it is never in a drill package."""

    from mining_pipeline.engine.workflows.hole_value import CLASS_RULES, CLASS_RULES_REALISED
    from mining_pipeline.products.drill_package_value import NAMED_CLASSES

    for rules in (CLASS_RULES, CLASS_RULES_REALISED):
        neither = rules[-1]
        assert "never in a drill package" not in neither
        assert "economics_filter" in neither and "no class" in neither
    assert len(NAMED_CLASSES) == len(CLASS_RULES) - 1
