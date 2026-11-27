"""An area's deposit-model weights after drilling: the weights before drilling updated by what
its holes show, as the deposit-hypotheses scorer updates weights, each kind its surface did not
observe counted once for the area."""

from __future__ import annotations

import math

import pytest

from mining_pipeline.core.interpretation import deposit_evidence
from mining_pipeline.core.interpretation import drilled_update as drilled
from mining_pipeline.core.interpretation.deposit_evidence import Observation
from mining_pipeline.core.interpretation.deposit_models import load_licence
from tests.helpers import deposit_runs

PRIORS = {
    "porphyry_cu_mo": 0.2,
    "polymetallic_vein": 0.15,
    "intrusion_related_gold": 0.15,
    "barren_lithology": 0.5,
}


@pytest.fixture
def compiled(tmp_path):
    return load_licence(deposit_runs.licence(tmp_path, PRIORS))


def _seen(**levels) -> dict[str, Observation]:
    return {
        name.replace("__", ":"): Observation(tuple(value), "test") for name, value in levels.items()
    }


def _after(compiled, surface, holes, kind_weight=1.0):
    """The area's weights and Bayes factors after drilling, from its surface's scoring."""

    area = drilled.area_holes(compiled, surface, holes, kind_weight)
    before = deposit_evidence.score(compiled, surface)
    weights, factors = drilled.updated(
        before["probabilities"],
        before["bayes_factors"],
        drilled.log_likelihood(compiled, area),
        compiled.barren,
    )
    return area, weights, factors


def test_one_hole_moves_the_weights_as_the_scorer_would_with_its_new_kinds_added(compiled):
    surface = _seen(magnetic=["direct"], host_rock=["carbonate"])
    hole = _seen(
        magnetic=["halo", "adjacent", "absent"],
        host_rock=["felsic_intrusive"],
        intrusion_proximity=["proximal"],
        ip=["chargeable_conductive", "chargeable_resistive"],
        geochemistry__polymetallic_vein=["strong"],
        geochemistry__porphyry_cu_mo=["absent"],
        mineral_system__porphyry=["not_expressed"],
    )
    area, weights, factors = _after(compiled, surface, {"H1": hole})
    # The magnetic and host readings are in the surface's weights already; the hole's own are
    # not counted again.
    assert area.not_counted == {"magnetic": drilled.SEEN, "host_rock": drilled.SEEN}
    assert area.added == {
        "intrusion_proximity": 1,
        "ip": 1,
        "geochemistry": 1,
        "mineral_system": 1,
    }
    # With one hole and a kind weight of one, the weights after drilling are the scorer's with
    # the hole's new kinds added to the surface's, the proximity read given the surface's host
    # and the suites sharing one weight.
    merged = {
        **surface,
        **{name: item for name, item in hole.items() if name not in ("magnetic", "host_rock")},
    }
    expected = deposit_evidence.score(compiled, merged)
    for key in compiled.model.keys:
        assert weights[key] == pytest.approx(expected["probabilities"][key], rel=1e-12)
        assert factors[key] == pytest.approx(expected["bayes_factors"][key], rel=1e-12)


def test_a_host_read_in_a_hole_is_scored_given_the_proximity_the_surface_read(compiled):
    # The link joins the two: the hole's host counts by Bayes' rule over their joint, so the
    # weights after are the scorer's with both read.
    surface = _seen(intrusion_proximity=["distal"])
    hole = _seen(host_rock=["volcanic"], intrusion_proximity=["proximal"])
    area, weights, _factors = _after(compiled, surface, {"H1": hole})
    assert area.not_counted == {"intrusion_proximity": drilled.SEEN}
    expected = deposit_evidence.score(compiled, {**surface, "host_rock": hole["host_rock"]})
    for key in compiled.model.keys:
        assert weights[key] == pytest.approx(expected["probabilities"][key], rel=1e-12)


def test_a_reading_the_link_makes_impossible_beside_the_surface_is_left_out(compiled):
    # An intrusive host fixes the band at inside, so a hole's proximal band cannot be scored
    # beside it, as the scorer leaves out such a pair's conditioned kind.
    surface = _seen(host_rock=["felsic_intrusive"])
    area = drilled.area_holes(compiled, surface, {"H1": _seen(intrusion_proximity=["proximal"])}, 1)
    assert not area.counted and area.not_counted == {"intrusion_proximity": drilled.IMPOSSIBLE}


def test_a_family_the_surface_observed_any_member_of_is_not_read_from_a_hole(compiled):
    surface = _seen(geochemistry__porphyry_cu_mo=["weak"])
    hole = _seen(geochemistry__polymetallic_vein=["strong"], mineral_system__porphyry=["weak"])
    area = drilled.area_holes(compiled, surface, {"H1": hole}, 1.0)
    assert area.not_counted == {"geochemistry": drilled.SEEN}
    assert [reading.unit for reading in area.readings] == ["mineral_system"]


def test_the_holes_of_one_area_count_as_one_observation_of_each_kind(compiled):
    surface = _seen(host_rock=["carbonate"])
    strong = _seen(geochemistry__polymetallic_vein=["strong"], magnetic=["direct"])
    absent = _seen(geochemistry__polymetallic_vein=["absent"])
    one = drilled.log_likelihood(compiled, drilled.area_holes(compiled, surface, {"A": strong}, 1))
    # Two holes reading alike say what one says: they read one target's level.
    twice = drilled.area_holes(compiled, surface, {"A": strong, "B": strong}, 1.0)
    assert [reading.share for reading in twice.readings] == [0.5] * 4
    for key, value in drilled.log_likelihood(compiled, twice).items():
        assert value == pytest.approx(one[key])
    # Holes reading apart share the kind's one weight equally: the geometric mean of their
    # likelihoods; a kind only one of them read keeps its whole weight.
    apart = drilled.area_holes(compiled, surface, {"A": strong, "B": absent}, 1.0)
    rows = compiled.model.likelihoods
    suite = rows["geochemistry:polymetallic_vein"]
    for key, value in drilled.log_likelihood(compiled, apart).items():
        expected = 0.5 * (math.log(suite[key]["strong"]) + math.log(suite[key]["absent"]))
        expected += math.log(rows["magnetic"][key]["direct"])
        assert value == pytest.approx(expected)
    assert apart.added == {"geochemistry": 2, "magnetic": 1}
    # The kind weight scales every reading's share.
    half = drilled.area_holes(compiled, surface, {"A": strong, "B": absent}, 0.5)
    assert {reading.share for reading in half.readings} == {0.25, 0.5}
    with pytest.raises(ValueError, match="kind weight"):
        drilled.area_holes(compiled, surface, {"A": strong}, 1.5)


def test_each_hole_s_share_of_the_holes_bayes_factor_says_which_hole_moved_a_model(compiled):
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


def test_the_update_is_bayes_rule_on_the_weights_before(compiled):
    weights = {"a": 0.5, "b": 0.3, "c": 0.2, "barren": 0.0}
    factors = {"a": 2.0, "b": 1.0, "c": math.nan, "barren": 1.0}
    holes = {"a": math.log(0.2), "b": math.log(0.6), "c": 0.0, "barren": math.log(0.4)}
    after, moved = drilled.updated(weights, factors, holes, "barren")
    total = 0.5 * 0.2 + 0.3 * 0.6 + 0.2
    assert after == pytest.approx(
        {"a": 0.1 / total, "b": 0.18 / total, "c": 0.2 / total, "barren": 0.0}
    )
    # A Bayes factor after drilling is the factor before times the holes'.
    assert moved["a"] == pytest.approx(2.0 * 0.2 / 0.4) and moved["barren"] == 1.0
    assert math.isnan(moved["c"])
