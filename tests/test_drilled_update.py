"""An area's deposit-model weights after drilling: the area scored again by the deposit-hypotheses
scorer with what its holes read directly in place of the surface's readings of the same
evidence, the holes in one area counting as one observation of each unit."""

from __future__ import annotations

import math

import pytest

from mining_pipeline.core.interpretation import drilled_update as drilled
from mining_pipeline.core.interpretation import evidence_contract
from mining_pipeline.core.interpretation.deposit_models import load_licence
from mining_pipeline.core.interpretation.evidence_contract import (
    Observation,
)
from tests.helpers import deposit_runs

PRIORS = {
    "porphyry_cu_mo": 0.2,
    "polymetallic_vein": 0.15,
    "intrusion_related_gold": 0.15,
    "barren_lithology": 0.5,
}
NOT_CHARGEABLE = ["adjacent_chargeable", "not_chargeable"]
SULPHIDES = ["chargeable_conductive", "chargeable_resistive"]


@pytest.fixture
def compiled(tmp_path):
    return load_licence(deposit_runs.licence(tmp_path, PRIORS))


def _seen(**levels) -> dict[str, Observation]:
    return {
        name.replace("__", ":"): Observation(tuple(value), "test") for name, value in levels.items()
    }


def _after(compiled, surface, holes, kind_weight=1.0):
    area = drilled.area_holes(compiled, surface, holes, kind_weight)
    weights, factors, _holes = drilled.after_drilling(compiled, surface, area)
    return area, weights, factors


def _assert_scored(compiled, weights, factors, observations):
    """The weights and support ratios are the scorer's on ``observations``."""

    expected = evidence_contract.score(compiled, observations)
    for key in compiled.model.keys:
        assert weights[key] == pytest.approx(expected["probabilities"][key], rel=1e-12)
        assert factors[key] == pytest.approx(expected["support_ratios"][key], rel=1e-12)


def test_a_hole_s_sulphides_replace_a_non_chargeable_ip_reading(compiled):
    # The surface's IP reads the area not chargeable; a hole logs sulphides over the declared
    # share. The hole sees the rock that makes ground chargeable, so its reading stands for the
    # area's and the IP's is left out; the resistivity, which no hole reads, stays.
    surface = _seen(ip=NOT_CHARGEABLE, resistivity=["neutral"])
    hole = _seen(ip=SULPHIDES)
    area, weights, factors = _after(compiled, surface, {"H1": hole})
    assert area.replaced == {"ip": {"ip": tuple(NOT_CHARGEABLE)}}
    assert drilled.kept(surface, area) == {"resistivity": surface["resistivity"]}
    _assert_scored(compiled, weights, factors, {"resistivity": surface["resistivity"], **hole})
    # The chargeable hole moves weight onto the models that expect chargeable ground.
    before = evidence_contract.score(compiled, surface)["probabilities"]
    rows = compiled.model.likelihoods["ip"]
    likelier = max(compiled.model.keys, key=lambda key: sum(rows[key][x] for x in SULPHIDES))
    assert weights[likelier] > before[likelier]


def test_one_hole_s_readings_stand_in_for_the_surface_s_as_the_scorer_would_score_them(compiled):
    surface = _seen(
        magnetic=["direct"],
        host_rock=["carbonate"],
        intrusion_proximity=["distal"],
        resistivity=["conductive"],
    )
    hole = _seen(
        magnetic=["halo", "adjacent", "absent"],
        host_rock=["volcanic"],
        intrusion_proximity=["proximal"],
        ip=SULPHIDES,
        geochemistry__polymetallic_vein=["strong"],
        geochemistry__porphyry_cu_mo=["absent"],
        mineral_system__porphyry=["not_expressed"],
    )
    area, weights, factors = _after(compiled, surface, {"H1": hole})
    # The host rock and its band are one observation, replaced together; the IP, the suites and
    # the systems the surface did not read are added.
    assert area.replaced == {
        "magnetic": {"magnetic": ("direct",)},
        "geology": {"host_rock": ("carbonate",), "intrusion_proximity": ("distal",)},
    }
    assert area.added == {
        "magnetic": 1,
        "host_rock": 1,
        "intrusion_proximity": 1,
        "ip": 1,
        "geochemistry": 1,
        "mineral_system": 1,
    }
    # With one hole and a kind weight of one, the weights after drilling are the scorer's on the
    # surface's resistivity with the hole's readings, the band read given the hole's host and
    # the suites sharing one weight.
    _assert_scored(compiled, weights, factors, {"resistivity": surface["resistivity"], **hole})


def test_the_core_s_suites_replace_the_soils_whole_family_and_rock_chips_stay(compiled):
    # The suites count together as one observation, so the core's replaces the soils' family
    # whole, even a suite the core does not read; the rock chips are a kind of their own.
    surface = _seen(
        geochemistry__porphyry_cu_mo=["weak"],
        geochemistry__polymetallic_vein=["strong"],
        rock_geochemistry__polymetallic_vein=["strong"],
    )
    hole = _seen(geochemistry__polymetallic_vein=["absent"])
    area, weights, factors = _after(compiled, surface, {"H1": hole})
    assert area.replaced == {
        "geochemistry": {
            "geochemistry:porphyry_cu_mo": ("weak",),
            "geochemistry:polymetallic_vein": ("strong",),
        }
    }
    chips = {"rock_geochemistry:polymetallic_vein": surface["rock_geochemistry:polymetallic_vein"]}
    _assert_scored(compiled, weights, factors, {**chips, **hole})


def test_a_unit_no_hole_reads_keeps_the_surface_s_reading(compiled):
    surface = _seen(magnetic=["direct"], ip=NOT_CHARGEABLE)
    hole = _seen(mineral_system__quartz_veins=["expressed"])
    area, weights, factors = _after(compiled, surface, {"H1": hole})
    assert area.replaced == {}
    _assert_scored(compiled, weights, factors, {**surface, **hole})
    # Holes that read nothing the models score leave the area as it was.
    empty = drilled.area_holes(compiled, surface, {"H2": {}}, 1.0)
    assert not empty.counted and empty.holes == ("H2",)


def test_the_holes_of_one_area_count_as_one_observation_of_each_unit(compiled):
    surface = _seen(host_rock=["carbonate"])
    strong = _seen(geochemistry__polymetallic_vein=["strong"], magnetic=["direct"])
    absent = _seen(geochemistry__polymetallic_vein=["absent"])
    one = drilled.log_likelihood(compiled, drilled.area_holes(compiled, surface, {"A": strong}, 1))
    # Two holes reading alike say what one says: they read one target's level.
    twice = drilled.area_holes(compiled, surface, {"A": strong, "B": strong}, 1.0)
    assert [reading.share for reading in twice.readings] == [0.5] * 4
    for key, value in drilled.log_likelihood(compiled, twice).items():
        assert value == pytest.approx(one[key])
    # Holes reading apart share the unit's one weight equally: the geometric mean of their
    # likelihoods; a unit only one of them read keeps its whole weight.
    apart = drilled.area_holes(compiled, surface, {"A": strong, "B": absent}, 1.0)
    rows = compiled.model.likelihoods
    suite = rows["geochemistry:polymetallic_vein"]
    for key, value in drilled.log_likelihood(compiled, apart).items():
        expected = 0.5 * (math.log(suite[key]["strong"]) + math.log(suite[key]["absent"]))
        expected += math.log(rows["magnetic"][key]["direct"])
        assert value == pytest.approx(expected)
    assert apart.added == {"geochemistry": 2, "magnetic": 1}
    # The kinds are counted in one order whatever the process's string hashing, so a ranking's
    # words list them alike in every run.
    assert list(apart.added) == sorted(apart.added)
    # The kind weight scales every reading's share.
    half = drilled.area_holes(compiled, surface, {"A": strong, "B": absent}, 0.5)
    assert {reading.share for reading in half.readings} == {0.25, 0.5}
    with pytest.raises(ValueError, match="kind weight"):
        drilled.area_holes(compiled, surface, {"A": strong}, 1.5)


def test_each_hole_s_share_of_the_holes_support_ratio_says_which_hole_moved_a_model(compiled):
    surface = _seen(host_rock=["carbonate"])
    holes = {
        "A": _seen(geochemistry__polymetallic_vein=["strong"]),
        "B": _seen(geochemistry__polymetallic_vein=["absent"], magnetic=["direct"]),
    }
    area = drilled.area_holes(compiled, surface, holes, 1.0)
    readings = drilled.reading_log_likelihoods(compiled, area)
    shares = drilled.hole_factors(readings, compiled.barren)
    total = drilled.log_likelihood(compiled, area)
    for key in compiled.model.keys:
        pooled = total[key] - total[compiled.barren]
        assert shares["A"][key] + shares["B"][key] == pytest.approx(pooled)
    assert all(shares[hole][compiled.barren] == 0 for hole in shares)


def test_the_update_is_bayes_rule_on_the_weights_it_is_given(compiled):
    weights = {"a": 0.5, "b": 0.3, "c": 0.2, "barren": 0.0}
    factors = {"a": 2.0, "b": 1.0, "c": math.nan, "barren": 1.0}
    holes = {"a": math.log(0.2), "b": math.log(0.6), "c": 0.0, "barren": math.log(0.4)}
    after, moved = drilled.updated(weights, factors, holes, "barren")
    total = 0.5 * 0.2 + 0.3 * 0.6 + 0.2
    assert after == pytest.approx(
        {"a": 0.1 / total, "b": 0.18 / total, "c": 0.2 / total, "barren": 0.0}
    )
    # A support ratio after the update is the ratio before times the holes'.
    assert moved["a"] == pytest.approx(2.0 * 0.2 / 0.4) and moved["barren"] == 1.0
    assert math.isnan(moved["c"])
