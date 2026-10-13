import numpy as np
import pytest

from mining_pipeline.core.interpretation.volume_stack import (
    BeliefLayer,
    belief_from_presence,
    belief_from_values,
    combine_sources,
    persistence,
    target_components,
    volume_layer,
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


def test_total_contradiction_is_reported_rather_than_resolved():
    combined = combine_sources([_layer("a", "mag", 1.0, 0.0), _layer("b", "ip", 0.0, 1.0)])
    assert combined.conflict[0] == pytest.approx(1.0)
    assert combined.belief[0] == 0.0
    assert combined.plausibility[0] == 1.0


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


def test_presence_layers_commit_separate_masses_for_present_and_absent():
    present = np.array([True, False, False])
    support = np.array([True, True, False])
    layer = belief_from_presence(
        volume_layer("host", present, support), "geology", reliability=0.7, absence_reliability=0.2
    )
    assert layer.target.tolist() == [0.7, 0.0, 0.0]
    assert layer.against.tolist() == [0.0, 0.2, 0.0]


def test_persistence_is_the_weighted_share_of_realisations_reaching_the_threshold():
    beliefs = [np.array([0.9, 0.1]), np.array([0.6, 0.6]), np.array([0.2, 0.7])]
    share = persistence(beliefs, [0.5, 0.25, 0.25], threshold=0.5)
    assert share.tolist() == [0.75, 0.5]


def test_components_keep_diagonal_neighbours_and_drop_small_groups():
    mask = np.zeros((6, 6, 3), bool)
    mask[0, 0, 0] = mask[1, 1, 1] = mask[2, 2, 2] = True
    mask[5, 5, 0] = True
    labels, kept = target_components(mask, minimum_cells=2)
    assert len(kept) == 1
    assert labels[0, 0, 0] == labels[2, 2, 2] == kept[0]
    assert labels[5, 5, 0] == 0
