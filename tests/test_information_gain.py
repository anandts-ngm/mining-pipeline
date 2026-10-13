import numpy as np
import pytest

from mining_pipeline.core.drilling.information import (
    expected_information_gain,
    joint_predictions,
)


def test_a_hole_every_model_predicts_alike_carries_no_information():
    predictions = np.array([[0, 1, 1], [0, 1, 1], [0, 1, 1]])
    assert expected_information_gain(predictions, [1, 1, 1], categories=2) == 0.0


def test_a_hole_that_splits_two_equal_interpretations_carries_one_bit():
    predictions = np.array([[0, 0], [1, 1]])
    gain = expected_information_gain(predictions, [0.5, 0.5], [0, 1], categories=2)
    assert gain == pytest.approx(np.log(2.0))


def test_the_discriminating_hole_beats_the_one_with_agreement():
    groups = np.array([0, 0, 1, 1])
    weights = np.full(4, 0.25)
    agree = np.array([[1, 1], [1, 1], [1, 1], [1, 1]])
    split = np.array([[1, 1], [1, 1], [0, 0], [0, 0]])
    assert expected_information_gain(split, weights, groups, categories=2) > (
        expected_information_gain(agree, weights, groups, categories=2)
    )


def test_differences_inside_one_interpretation_do_not_count_as_information_about_it():
    predictions = np.array([[0], [1], [0], [1]])
    gain = expected_information_gain(predictions, np.full(4, 0.25), [0, 0, 1, 1], categories=2)
    assert gain == pytest.approx(0.0)


def test_noisy_logging_lowers_the_gain_and_the_estimate_converges():
    predictions = np.array([[0, 0, 0, 0], [1, 1, 1, 1]])
    exact = expected_information_gain(predictions, [0.5, 0.5], categories=2)
    noisy = expected_information_gain(
        predictions,
        [0.5, 0.5],
        categories=2,
        error=0.2,
        samples=20000,
        rng=np.random.default_rng(1),
    )
    # Four independent reads, each wrong 20% of the time: the exact value by enumeration.
    from itertools import product

    total = 0.0
    for observed in product([0, 1], repeat=4):
        k = sum(observed)
        p0 = 0.8 ** (4 - k) * 0.2**k
        p1 = 0.8**k * 0.2 ** (4 - k)
        marginal = 0.5 * (p0 + p1)
        total += 0.5 * p0 * np.log(p0 / marginal) + 0.5 * p1 * np.log(p1 / marginal)
    assert noisy < exact
    assert noisy == pytest.approx(total, abs=0.01)


def test_a_second_hole_that_repeats_the_first_adds_nothing():
    first = np.array([[0], [0], [1], [1]])
    repeat = first.copy()
    other = np.array([[0], [1], [0], [1]])
    weights, groups = np.full(4, 0.25), None
    alone = expected_information_gain(first, weights, groups, categories=2)
    with_repeat = expected_information_gain(
        joint_predictions(first, repeat), weights, groups, categories=2
    )
    with_other = expected_information_gain(
        joint_predictions(first, other), weights, groups, categories=2
    )
    assert with_repeat == pytest.approx(alone)
    assert with_other == pytest.approx(2 * alone)
