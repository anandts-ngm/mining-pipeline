import itertools

import numpy as np
import pytest

from mining_pipeline.core.interpretation.volume_stack import (
    BeliefLayer,
    belief_from_values,
    cautious_combination,
    combine_sources,
    target_components,
)


def _layer(name, source, target, against):
    return BeliefLayer(name, source, "volume", np.array([target]), np.array([against]))


def test_dempster_rule_matches_the_hand_computed_combination():
    combined = combine_sources([_layer("a", "mag", 0.6, 0.1), _layer("b", "ip", 0.5, 0.2)])
    assert combined.conflict[0] == pytest.approx(0.17)
    assert combined.belief[0] == pytest.approx(0.63 / 0.83)
    assert combined.plausibility[0] == pytest.approx(1 - 0.11 / 0.83)


def test_a_source_that_cannot_see_a_cell_leaves_the_combination_unchanged():
    alone = combine_sources([_layer("a", "mag", 0.6, 0.1)])
    with_blind = combine_sources([_layer("a", "mag", 0.6, 0.1), _layer("soil", "soil", 0.0, 0.0)])
    assert with_blind.belief[0] == pytest.approx(alone.belief[0])
    assert with_blind.plausibility[0] == pytest.approx(alone.plausibility[0])
    assert with_blind.conflict[0] == 0.0


def test_two_products_of_one_survey_count_once_and_two_surveys_corroborate():
    scalar = _layer("scalar", "magnetics", 0.6, 0.1)
    vector = _layer("mvi", "magnetics", 0.6, 0.1)
    same_survey = combine_sources([scalar, vector])
    assert same_survey.belief[0] == pytest.approx(0.6)
    independent = combine_sources([scalar, _layer("ip", "ip", 0.6, 0.1)])
    assert independent.belief[0] > 0.75


def test_a_dependent_source_agreeing_with_another_adds_nothing_to_it():
    ip, mag = _layer("ip", "ip", 0.6, 0.1), _layer("mag", "magnetics", 0.4, 0.1)
    # Combined with itself the cautious rule returns the source unchanged.
    alone = cautious_combination([ip, ip])
    assert alone.target[0] == pytest.approx(0.6) and alone.against[0] == pytest.approx(0.1)
    independent = combine_sources([ip, mag])
    dependent = combine_sources([ip, mag], dependent=[["ip", "magnetics"]])
    # Declared dependent, two agreeing sources are about as strong as the stronger, not more.
    assert dependent.belief[0] < independent.belief[0]
    assert dependent.belief[0] == pytest.approx(0.6, abs=0.05)
    # Hand computation: weights for T are 0.3/0.9 and 0.5/0.9, for notT 0.3/0.4 and 0.5/0.6;
    # the smaller of each recombined by Dempster's rule.
    w_t, w_f = 0.3 / 0.9, 0.3 / 0.4
    expected = (1 - w_t) * w_f / (1 - (1 - w_t) * (1 - w_f))
    assert dependent.belief[0] == pytest.approx(expected)


def test_a_dependent_group_leaves_unseen_cells_and_other_sources_as_they_were():
    soil = _layer("soil", "soil", 0.5, 0.2)
    blind = _layer("mag", "magnetics", 0.0, 0.0)
    ip = _layer("ip", "ip", 0.6, 0.1)
    plain = combine_sources([ip, soil])
    grouped = combine_sources([ip, blind, soil], dependent=[["ip", "magnetics"]])
    assert grouped.belief[0] == pytest.approx(plain.belief[0])
    assert grouped.plausibility[0] == pytest.approx(plain.plausibility[0])
    # Members that contradict each other report their conflict like independent sources do.
    split = combine_sources(
        [_layer("ip", "ip", 0.8, 0.0), _layer("mag", "magnetics", 0.0, 0.8)],
        dependent=[["ip", "magnetics"]],
    )
    assert split.conflict[0] == pytest.approx(0.64)


def test_total_contradiction_is_reported_rather_than_resolved():
    combined = combine_sources([_layer("a", "mag", 1.0, 0.0), _layer("b", "ip", 0.0, 1.0)])
    assert combined.conflict[0] == pytest.approx(1.0)
    assert combined.belief[0] == 0.0
    assert combined.plausibility[0] == 1.0


@pytest.mark.parametrize("order", list(itertools.permutations("abc")))
def test_a_cell_in_complete_conflict_stays_uncommitted_whatever_comes_after_it(order):
    # Audit DRL-02: a source wholly for, one wholly against and a third partly for. Dempster's
    # rule is undefined once the first two meet, and no order of the three may revive the cell.
    layers = {
        "a": _layer("a", "mag", 1.0, 0.0),
        "b": _layer("b", "ip", 0.0, 1.0),
        "c": _layer("c", "soil", 0.75, 0.0),
    }
    combined = combine_sources([layers[name] for name in order])
    assert combined.conflict[0] == 1.0
    assert combined.belief[0] == 0.0
    assert combined.plausibility[0] == 1.0


@pytest.mark.parametrize("order", [("a", "b", "c"), ("c", "a", "b"), ("b", "c", "a")])
def test_a_dependent_group_in_complete_conflict_leaves_the_cell_uncommitted(order):
    # The cautious rule leaves the group's own cell uncommitted; a third, independent source
    # must not then commit it while the reported conflict says the combination is undefined.
    layers = {
        "a": _layer("a", "mag", 1.0, 0.0),
        "b": _layer("b", "ip", 0.0, 1.0),
        "c": _layer("c", "soil", 0.75, 0.0),
    }
    combined = combine_sources([layers[name] for name in order], dependent=[["mag", "ip"]])
    assert combined.conflict[0] == 1.0
    assert combined.belief[0] == 0.0
    assert combined.plausibility[0] == 1.0


def test_conflict_just_short_of_complete_still_combines_every_source():
    # The tolerance's other side: two sources that each leave a billionth uncommitted conflict
    # almost wholly, and Dempster's rule is still defined there. Each then holds half the kept
    # mass, a third source still counts, and one that cannot see the cell changes nothing,
    # whatever its place in the order.
    nearly = [_layer("a", "mag", 1.0 - 1e-9, 0.0), _layer("b", "ip", 0.0, 1.0 - 1e-9)]
    third = combine_sources([*nearly, _layer("c", "soil", 0.75, 0.0)])
    assert third.conflict[0] < 1.0
    assert third.belief[0] == pytest.approx(0.8)
    for order in itertools.permutations([*nearly, _layer("c", "soil", 0.0, 0.0)]):
        combined = combine_sources(list(order))
        assert combined.conflict[0] < 1.0
        assert combined.belief[0] == pytest.approx(0.5, abs=1e-6)
        assert combined.plausibility[0] == pytest.approx(0.5, abs=1e-6)


def test_logistic_masses_split_evenly_at_the_threshold_and_vanish_outside_support():
    layer = belief_from_values(
        "chargeability",
        "ip",
        np.array([20.0, 20.0, 40.0, 5.0]),
        np.array([True, False, True, True]),
        threshold=20.0,
        width=5.0,
        reliability=0.8,
    )
    assert layer.target[0] == pytest.approx(0.4)
    assert layer.against[0] == pytest.approx(0.4)
    assert layer.target[1] == 0.0 and layer.against[1] == 0.0
    assert layer.target[2] == pytest.approx(0.8 / (1 + np.exp(-4.0)))
    assert layer.against[3] > 0.75
    low = belief_from_values(
        "susceptibility",
        "magnetics",
        np.array([0.001]),
        np.array([True]),
        threshold=0.01,
        width=0.002,
        reliability=1.0,
        increasing=False,
    )
    assert low.target[0] > 0.98


def test_components_keep_diagonal_neighbours_and_drop_small_groups():
    mask = np.zeros((6, 6, 3), bool)
    mask[0, 0, 0] = mask[1, 1, 1] = mask[2, 2, 2] = True
    mask[5, 5, 0] = True
    labels, kept = target_components(mask, minimum_cells=2)
    assert len(kept) == 1
    assert labels[0, 0, 0] == labels[2, 2, 2] == kept[0]
    assert labels[5, 5, 0] == 0
