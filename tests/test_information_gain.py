import numpy as np
import pytest

from mining_pipeline.core.drilling.information import (
    expected_information_gain,
    joint_predictions,
)


def test_a_hole_every_model_predicts_alike_carries_no_information():
    predictions = np.array([[0, 1, 1], [0, 1, 1], [0, 1, 1]])
    assert expected_information_gain(predictions, [1, 1, 1], categories=2).nats == 0.0


def test_a_hole_that_splits_two_equal_interpretations_carries_one_bit():
    predictions = np.array([[0, 0], [1, 1]])
    gain = expected_information_gain(predictions, [0.5, 0.5], [0, 1], categories=2)
    assert gain.nats == pytest.approx(np.log(2.0))
    # Without logging error nothing is sampled, so the value carries no Monte Carlo error.
    assert (gain.standard_error, gain.samples) == (0.0, 0)


def test_the_discriminating_hole_beats_the_one_with_agreement():
    groups = np.array([0, 0, 1, 1])
    weights = np.full(4, 0.25)
    agree = np.array([[1, 1], [1, 1], [1, 1], [1, 1]])
    split = np.array([[1, 1], [1, 1], [0, 0], [0, 0]])
    assert (
        expected_information_gain(split, weights, groups, categories=2).nats
        > expected_information_gain(agree, weights, groups, categories=2).nats
    )


def test_differences_inside_one_interpretation_do_not_count_as_information_about_it():
    predictions = np.array([[0], [1], [0], [1]])
    gain = expected_information_gain(predictions, np.full(4, 0.25), [0, 0, 1, 1], categories=2)
    assert gain.nats == pytest.approx(0.0)


def test_noisy_logging_lowers_the_gain_and_the_estimate_converges():
    predictions = np.array([[0, 0, 0, 0], [1, 1, 1, 1]])
    exact = expected_information_gain(predictions, [0.5, 0.5], categories=2).nats
    noisy = expected_information_gain(
        predictions, [0.5, 0.5], categories=2, error=0.2, samples=20000, seed=1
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
    assert noisy.nats < exact
    assert noisy.nats == pytest.approx(total, abs=0.01)
    assert noisy.samples == 20000 and 0.0 < noisy.standard_error < 0.01


def test_a_second_hole_that_repeats_the_first_adds_nothing():
    first = np.array([[0], [0], [1], [1]])
    repeat = first.copy()
    other = np.array([[0], [1], [0], [1]])
    weights, groups = np.full(4, 0.25), None
    alone = expected_information_gain(first, weights, groups, categories=2).nats
    with_repeat = expected_information_gain(
        joint_predictions(first, repeat), weights, groups, categories=2
    ).nats
    with_other = expected_information_gain(
        joint_predictions(first, other), weights, groups, categories=2
    ).nats
    assert with_repeat == pytest.approx(alone)
    assert with_other == pytest.approx(2 * alone)


def _competing_logs(realisations: int = 200, bins: int = 8):
    """Predicted logs of two interpretations that differ in half the bins of a hole, with
    realisations that scatter around each: a gain of about a third of a nat at 10 % error."""

    rng = np.random.default_rng(11)
    groups = np.arange(realisations) % 2
    logs = np.where(np.arange(bins)[None, :] < bins // 2, groups[:, None], 0)
    scatter = rng.random((realisations, bins)) < 0.25
    return np.where(scatter, 1 - logs, logs), np.full(realisations, 1.0 / realisations), groups


def _gain(logs, weights, groups, *, samples, seed):
    return expected_information_gain(
        logs, weights, groups, categories=2, error=0.1, samples=samples, seed=seed
    )


def test_two_identical_designs_get_identical_gains_on_one_seed():
    logs, weights, groups = _competing_logs()
    first = _gain(logs, weights, groups, samples=512, seed=7)
    again = _gain(logs.copy(), weights, groups, samples=512, seed=7)
    assert first.nats == again.nats and first.standard_error == again.standard_error
    assert first.samples == 512 and first.standard_error > 0
    # Another seed is another stream, so the estimate moves within its error.
    other = _gain(logs, weights, groups, samples=512, seed=8)
    assert other.nats != first.nats
    assert abs(other.nats - first.nats) < 5 * first.standard_error


def test_designs_compared_on_one_seed_share_their_random_numbers():
    logs, weights, groups = _competing_logs()
    # A bin every realisation predicts alike tells the interpretations apart no better: the
    # longer hole's true gain is the shorter one's. On one seed both estimates sample the same
    # realisations and misread their shared bins alike, so they agree to rounding; on two seeds
    # their difference is two estimates' worth of noise.
    longer = np.column_stack((logs, np.zeros(len(logs), dtype=int)))
    shared = [
        _gain(longer, weights, groups, samples=512, seed=seed).nats
        - _gain(logs, weights, groups, samples=512, seed=seed).nats
        for seed in range(20)
    ]
    apart = [
        _gain(longer, weights, groups, samples=512, seed=100 + seed).nats
        - _gain(logs, weights, groups, samples=512, seed=seed).nats
        for seed in range(20)
    ]
    assert np.abs(shared).max() < 1e-9
    assert np.std(apart) > 0.01
    # A bin that tells the interpretations apart a little adds a little. On one seed the gain
    # it adds carries the error of the paired samples, far below the two errors combined, and
    # that is how far the added gain moves from seed to seed.
    wrong = np.random.default_rng(5).random(len(groups)) < 0.4
    informative = np.column_stack((logs, np.where(wrong, 1 - groups, groups)))
    base = _gain(logs, weights, groups, samples=4096, seed=3)
    more = _gain(informative, weights, groups, samples=4096, seed=3)
    marginal = more.minus(base)
    assert marginal.nats == pytest.approx(more.nats - base.nats) and marginal.nats > 0
    combined = np.hypot(more.standard_error, base.standard_error)
    assert marginal.standard_error < 0.4 * combined
    added = [
        _gain(informative, weights, groups, samples=4096, seed=seed)
        .minus(_gain(logs, weights, groups, samples=4096, seed=seed))
        .nats
        for seed in range(20)
    ]
    assert np.std(added) == pytest.approx(marginal.standard_error, rel=0.5)
    unpaired = [
        _gain(informative, weights, groups, samples=4096, seed=100 + seed).nats
        - _gain(logs, weights, groups, samples=4096, seed=seed).nats
        for seed in range(20)
    ]
    assert np.std(unpaired) == pytest.approx(combined, rel=0.5)
    # Estimates that do not pair (another sample count) combine their errors.
    short = _gain(logs, weights, groups, samples=256, seed=3)
    assert more.minus(short).standard_error == pytest.approx(
        np.hypot(more.standard_error, short.standard_error)
    )
    assert more.minus(None) is more


def test_the_spread_across_seeds_falls_with_the_root_of_the_samples_and_is_the_reported_error():
    logs, weights, groups = _competing_logs()
    seeds = range(60)
    few = [_gain(logs, weights, groups, samples=256, seed=seed) for seed in seeds]
    many = [_gain(logs, weights, groups, samples=4096, seed=seed) for seed in seeds]
    assert np.mean([gain.nats for gain in many]) == pytest.approx(0.33, abs=0.05)
    spread_few = np.std([gain.nats for gain in few])
    spread_many = np.std([gain.nats for gain in many])
    # Sixteen times the samples: a quarter of the spread.
    assert spread_few / spread_many == pytest.approx(4.0, rel=0.3)
    # Each estimate reports that spread as its standard error.
    assert np.mean([gain.standard_error for gain in few]) == pytest.approx(spread_few, rel=0.3)
    assert np.mean([gain.standard_error for gain in many]) == pytest.approx(spread_many, rel=0.3)


def test_the_default_sample_count_holds_the_error_near_a_hundredth_of_a_nat():
    from mining_pipeline.core.drilling.contracts import TrajectorySearch

    logs, weights, groups = _competing_logs()
    search = TrajectorySearch()
    assert search.information_samples == 4096
    gain = expected_information_gain(
        logs,
        weights,
        groups,
        categories=2,
        error=search.logging_error,
        samples=search.information_samples,
    )
    assert gain.samples == 4096 and gain.standard_error < 0.015
