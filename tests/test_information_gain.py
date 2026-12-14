from dataclasses import replace
from itertools import product

import numpy as np
import pytest

from mining_pipeline.core.drilling.contracts import TrajectorySearch
from mining_pipeline.core.drilling.information import (
    LoggingChannel,
    _Encoded,
    _log_likelihood,
    expected_information_gain,
    joint_predictions,
    logging_channel,
)

#: The target read wrong one time in ten either way: a bin inside it is logged mineralised 90 %
#: of the time and one outside it 10 %.
SYMMETRIC = LoggingChannel(on_target=0.9, off_target=0.1)


def _channel_matrix(channel: LoggingChannel, classes: int) -> np.ndarray:
    """P[logged, predicted] over the 2 * classes outcomes, from the channel's definition."""

    size = 2 * classes
    matrix = np.zeros((size, size))
    for predicted, logged in product(range(size), repeat=2):
        true_class, flag = divmod(predicted, 2)
        read_class, mineralised = divmod(logged, 2)
        if read_class == true_class:
            p_class = 1.0 - channel.class_error
        else:
            p_class = channel.class_error / (classes - 1)
        p_mineralised = channel.on_target if flag else channel.off_target
        matrix[logged, predicted] = p_class * (p_mineralised if mineralised else 1 - p_mineralised)
    return matrix


def _enumerated_gain(predictions, weights, groups, channel, classes) -> float:
    """I(K; Y) summed over every reading a log of these bins could have."""

    matrix = _channel_matrix(channel, classes)
    predictions = np.asarray(predictions)
    w = np.asarray(weights, dtype=float) / np.sum(weights)
    groups = np.asarray(groups)
    total = 0.0
    for reading in product(range(2 * classes), repeat=predictions.shape[1]):
        given = np.array([np.prod(matrix[list(reading), row]) for row in predictions])
        marginal = w @ given
        for group in np.unique(groups):
            inside = groups == group
            share = w[inside].sum()
            conditional = w[inside] @ given[inside] / share
            if conditional > 0:
                total += share * conditional * np.log(conditional / marginal)
    return total


def test_a_hole_every_model_predicts_alike_carries_no_information():
    predictions = np.array([[0, 1, 1], [0, 1, 1], [0, 1, 1]])
    assert expected_information_gain(predictions, [1, 1, 1], classes=1).nats == 0.0


def test_a_hole_that_splits_two_equal_interpretations_carries_one_bit():
    predictions = np.array([[0, 0], [1, 1]])
    gain = expected_information_gain(predictions, [0.5, 0.5], [0, 1], classes=1)
    assert gain.nats == pytest.approx(np.log(2.0))
    # Read without error nothing is sampled, so the value carries no Monte Carlo error.
    assert (gain.standard_error, gain.samples) == (0.0, 0)


def test_the_discriminating_hole_beats_the_one_with_agreement():
    groups = np.array([0, 0, 1, 1])
    weights = np.full(4, 0.25)
    agree = np.array([[1, 1], [1, 1], [1, 1], [1, 1]])
    split = np.array([[1, 1], [1, 1], [0, 0], [0, 0]])
    assert (
        expected_information_gain(split, weights, groups, classes=1).nats
        > expected_information_gain(agree, weights, groups, classes=1).nats
    )


def test_differences_inside_one_interpretation_do_not_count_as_information_about_it():
    predictions = np.array([[0], [1], [0], [1]])
    gain = expected_information_gain(predictions, np.full(4, 0.25), [0, 0, 1, 1], classes=1)
    assert gain.nats == pytest.approx(0.0)


@pytest.mark.parametrize(
    "channel",
    [
        LoggingChannel.declared(0.2, 0.1, 0.5),
        LoggingChannel.declared(0.0, 0.0, 0.6),
        LoggingChannel.declared(0.3, 0.2, 1.0),
        LoggingChannel(0.2, on_target=0.1, off_target=0.4),
    ],
    ids=[
        "every-reading-possible",
        "no-class-error-and-no-base-rate",
        "target-always-logged",
        "worse-than-chance",
    ],
)
def test_the_likelihood_of_a_reading_is_the_product_of_its_bins_channel_probabilities(channel):
    rng = np.random.default_rng(4)
    classes, bins = 3, 5
    patterns = np.unique(rng.integers(0, 2 * classes, (12, bins)), axis=0)
    observed = rng.integers(0, 2 * classes, (30, bins))
    matrix = _channel_matrix(channel, classes)
    with np.errstate(divide="ignore"):
        brute = np.log([[np.prod(matrix[o, p]) for p in patterns] for o in observed])
    found = _log_likelihood(observed, _Encoded.of(patterns, classes), channel, classes)
    # A reading the channel cannot make from a pattern has no likelihood under it.
    np.testing.assert_allclose(found, brute, rtol=1e-9, atol=1e-9)


def test_the_sampled_gain_converges_on_the_gain_enumerated_over_every_reading():
    predictions = np.array([[0, 1, 2], [0, 3, 2], [2, 1, 0], [2, 0, 1]])
    weights, groups = [0.3, 0.2, 0.25, 0.25], [0, 0, 1, 1]
    channel = LoggingChannel.declared(0.15, 0.1, 0.6)
    exact = _enumerated_gain(predictions, weights, groups, channel, classes=2)
    gain = expected_information_gain(
        predictions, weights, groups, classes=2, channel=channel, samples=40000, seed=2
    )
    assert 0.05 < exact < 0.5
    assert gain.nats == pytest.approx(exact, abs=4 * gain.standard_error)


def test_interpretations_that_predict_the_same_logs_gain_nothing_however_the_log_is_read():
    logs = np.array([[0, 3, 5], [2, 1, 4], [0, 3, 5], [2, 1, 4]])
    for channel in (LoggingChannel(), LoggingChannel.declared(0.1, 0.05, 0.2), SYMMETRIC):
        gain = expected_information_gain(
            logs, np.full(4, 0.25), [0, 0, 1, 1], classes=3, channel=channel, samples=512, seed=1
        )
        assert gain.nats == pytest.approx(0.0, abs=1e-12)


def test_a_log_read_without_error_gives_the_exact_gain_and_a_nearly_exact_reading_approaches_it():
    predictions = np.array([[0, 2, 5], [0, 2, 4], [2, 2, 5], [4, 0, 1], [4, 0, 1], [0, 2, 5]])
    weights, groups = [0.1, 0.2, 0.2, 0.15, 0.15, 0.2], [0, 0, 0, 1, 1, 1]
    channel = LoggingChannel.declared(class_error=0.0, base_rate=0.0, reliability=1.0)
    assert channel.exact and channel == LoggingChannel()
    exact = expected_information_gain(predictions, weights, groups, classes=3, channel=channel)
    assert (exact.samples, exact.standard_error) == (0, 0.0)
    assert exact.nats == pytest.approx(
        _enumerated_gain(predictions, weights, groups, channel, classes=3)
    )
    # The sampled estimate, as the reading's errors vanish, is an estimate of the same value.
    nearly = expected_information_gain(
        predictions,
        weights,
        groups,
        classes=3,
        channel=LoggingChannel(1e-9, on_target=1.0 - 1e-9, off_target=1e-9),
        samples=20000,
        seed=3,
    )
    assert nearly.standard_error > 0
    assert nearly.nats == pytest.approx(exact.nats, abs=4 * nearly.standard_error)


def test_a_less_reliable_target_reading_tells_the_interpretations_apart_less():
    logs, weights, groups = _competing_logs()

    def gain(reliability):
        channel = LoggingChannel.declared(0.0, 0.05, reliability)
        return expected_information_gain(
            logs, weights, groups, classes=1, channel=channel, samples=4096, seed=5
        ).nats

    gains = [gain(r) for r in (0.95, 0.6, 0.2)]
    assert gains[0] > gains[1] > gains[2] > 0
    # A target that lifts the chance of mineralisation nowhere above the base rate tells nothing.
    assert gain(0.0) == pytest.approx(0.0, abs=1e-12)
    # One that lowers it still sets the interpretations apart, as far as the chances differ.
    worse = LoggingChannel(0.0, on_target=0.01, off_target=0.3)
    assert LoggingChannel.declared(0.0, 0.05, 0.0).reliability == 0.0 and worse.reliability is None
    assert (
        expected_information_gain(
            logs, weights, groups, classes=1, channel=worse, samples=4096, seed=5
        ).nats
        > gains[2]
    )


def test_noisy_logging_lowers_the_gain_and_the_estimate_converges():
    predictions = np.array([[0, 0, 0, 0], [1, 1, 1, 1]])
    exact = expected_information_gain(predictions, [0.5, 0.5], classes=1).nats
    # Each bin's target read wrong 20 % of the time either way.
    channel = LoggingChannel(on_target=0.8, off_target=0.2)
    noisy = expected_information_gain(
        predictions, [0.5, 0.5], classes=1, channel=channel, samples=20000, seed=1
    )
    # Four independent reads, each wrong 20% of the time: the exact value by enumeration.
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
    alone = expected_information_gain(first, weights, groups, classes=1).nats
    with_repeat = expected_information_gain(
        joint_predictions(first, repeat), weights, groups, classes=1
    ).nats
    with_other = expected_information_gain(
        joint_predictions(first, other), weights, groups, classes=1
    ).nats
    assert with_repeat == pytest.approx(alone)
    assert with_other == pytest.approx(2 * alone)


def test_a_class_misread_as_another_is_refused_where_no_other_class_or_too_often():
    logs = np.array([[0, 1], [1, 0]])
    with pytest.raises(ValueError, match="random guess"):
        expected_information_gain(logs, [1, 1], classes=1, channel=LoggingChannel(0.1))
    with pytest.raises(ValueError, match="random guess"):
        expected_information_gain(logs, [1, 1], classes=2, channel=LoggingChannel(0.5))
    with pytest.raises(ValueError, match=r"\[0, 2 \* classes\)"):
        expected_information_gain(np.array([[4]]), [1], classes=2)


def _competing_logs(realisations: int = 200, bins: int = 8):
    """Predicted logs of two interpretations whose targets differ in half the bins of a hole,
    with realisations that scatter around each: a gain of about a third of a nat when the
    target is read wrong one time in ten."""

    rng = np.random.default_rng(11)
    groups = np.arange(realisations) % 2
    logs = np.where(np.arange(bins)[None, :] < bins // 2, groups[:, None], 0)
    scatter = rng.random((realisations, bins)) < 0.25
    return np.where(scatter, 1 - logs, logs), np.full(realisations, 1.0 / realisations), groups


def _gain(logs, weights, groups, *, samples, seed):
    # Two class categories, so that each draw also misreads classes: they are alike in every
    # log here and tell nothing, but the draws for them must pair as the target's do.
    return expected_information_gain(
        logs,
        weights,
        groups,
        classes=2,
        channel=replace(SYMMETRIC, class_error=0.1),
        samples=samples,
        seed=seed,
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
    # realisations and read their shared bins alike, so they agree to rounding; on two seeds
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
    logs, weights, groups = _competing_logs()
    search = TrajectorySearch()
    assert search.information_samples == 4096
    gain = _gain(logs, weights, groups, samples=search.information_samples, seed=0)
    assert gain.samples == 4096 and gain.standard_error < 0.015


#: The declared reading of the tests below: b = 0.05 and r = 0.2, so 0.24 on target, and a
#: prior of 20 intervals on each side.
DECLARED = TrajectorySearch(
    mineralised_base_rate=0.05, target_reliability=0.2, target_prior_count=20.0
)


def test_both_chances_are_estimated_on_withheld_intervals_and_shrunk_towards_the_declared_ones():
    # 200 withheld intervals and one outside the grid: the realisations' target covers 50 of
    # them, 30 of which are mineralised, and 15 of the other 150 are.
    fraction = np.r_[np.ones(50), np.zeros(150), np.nan]
    mineralised = np.r_[np.ones(30), np.zeros(20), np.ones(15), np.zeros(135), 1].astype(bool)
    channel, record = logging_channel(DECLARED, fraction, mineralised)
    on, off = (30 + 20 * 0.24) / (50 + 20), (15 + 20 * 0.05) / (150 + 20)
    assert (on, off) == pytest.approx((0.497142857, 0.094117647))
    assert channel.class_error == DECLARED.logging_error
    assert (channel.on_target, channel.off_target) == pytest.approx((on, off))
    assert record["target_reading"] == "fitted" and not record["worse_than_chance"]
    assert (record["on_target"], record["off_target"]) == (channel.on_target, channel.off_target)
    assert record["implied_reliability"] == pytest.approx((on - off) / (1 - off))
    assert (record["intervals"], record["mineralised_intervals"]) == (200, 45)
    assert (record["target_support"], record["target_support_mineralised"]) == (50.0, 30.0)
    assert (record["outside_support"], record["outside_support_mineralised"]) == (150.0, 15.0)
    assert record["declared_on_target"] == pytest.approx(0.24)
    assert (record["declared_base_rate"], record["prior_count"]) == (0.05, 20.0)
    # A partly covered interval counts on each side in proportion; without a prior the
    # measured shares stand: 1.5 of 2 intervals' worth on target, 0.5 of 2 off it.
    partial, _ = logging_channel(
        replace(DECLARED, target_prior_count=0.0),
        np.array([0.5, 0.5, 1.0, 0.0]),
        np.array([1, 0, 1, 0], bool),
    )
    assert (partial.on_target, partial.off_target) == pytest.approx((0.75, 0.25))
    assert partial.reliability == pytest.approx(2 / 3)


def test_an_area_with_no_mineralised_interval_keeps_a_chance_off_target_from_its_prior():
    fraction = np.r_[np.ones(30), np.zeros(170)]
    channel, record = logging_channel(DECLARED, fraction, np.zeros(200, bool))
    # Both chances fall towards zero with the barren intervals, but neither reaches it.
    assert channel.on_target == pytest.approx(20 * 0.24 / (30 + 20))
    assert channel.off_target == pytest.approx(20 * 0.05 / (170 + 20))
    assert 0 < channel.off_target < channel.on_target
    assert record["target_reading"] == "fitted" and record["mineralised_intervals"] == 0
    # Every interval mineralised pulls both chances up, and leaves both short of one.
    every, _ = logging_channel(DECLARED, fraction, np.ones(200, bool))
    assert every.on_target == pytest.approx((30 + 4.8) / 50)
    assert every.off_target == pytest.approx((170 + 1) / 190)


def test_a_target_mineralised_less_often_than_the_ground_outside_it_reads_worse_than_chance():
    # The target covers 40 intervals, 2 of them mineralised; 40 of the other 160 are.
    fraction = np.r_[np.ones(40), np.zeros(160)]
    mineralised = np.r_[np.ones(2), np.zeros(38), np.ones(40), np.zeros(120)].astype(bool)
    channel, record = logging_channel(DECLARED, fraction, mineralised)
    # The estimates are kept as they are: the gain still measures how far the logs differ.
    assert channel.on_target == pytest.approx((2 + 4.8) / 60)
    assert channel.off_target == pytest.approx((40 + 1) / 180)
    assert channel.reliability is None
    assert record["worse_than_chance"] and record["implied_reliability"] is None
    assert "worse than chance" in record["basis"]
    # The run's note says so too, in place of an implied reliability.
    from mining_pipeline.core.drilling.information import reading_note

    note = reading_note(record)
    assert "The target reads worse than chance" in note and "implied reliability" not in note
    assert "2.0 of 40.0 intervals' worth inside the target and 40.0 of 160.0 outside it" in note


@pytest.mark.parametrize(
    "fraction,mineralised,reason",
    [
        (None, None, "no drilled interval was withheld"),
        (np.zeros(0), np.zeros(0, bool), "no drilled interval was withheld"),
        (np.full(3, np.nan), np.ones(3, bool), "no withheld interval lies inside the grid"),
    ],
    ids=["none", "empty", "outside-grid"],
)
def test_without_a_withheld_interval_the_declared_reading_stands(fraction, mineralised, reason):
    channel, record = logging_channel(DECLARED, fraction, mineralised)
    assert channel == DECLARED.declared_channel()
    assert channel == LoggingChannel.declared(DECLARED.logging_error, 0.05, 0.2)
    assert record["target_reading"] == "declared" and reason in record["basis"]
    assert record["on_target"] == pytest.approx(0.24) and record["off_target"] == 0.05
    assert record["implied_reliability"] == 0.2


def test_a_side_with_no_prior_and_no_interval_keeps_its_declared_chance():
    channel, _ = logging_channel(
        replace(DECLARED, target_prior_count=0.0), np.zeros(4), np.array([1, 0, 0, 0], bool)
    )
    assert (channel.on_target, channel.off_target) == pytest.approx((0.24, 0.25))


def test_the_declared_target_reading_is_the_standard_s_and_says_it_is_a_judgement():
    from mining_pipeline.core.processing_standard import (
        processing_standard,
        standard_specification,
    )

    section = processing_standard()["operations"]["drilling.calculate"]
    declared = section["specification"]["designs?"]["search"]
    search = TrajectorySearch()
    assert search.declared_channel() == LoggingChannel.declared(
        search.logging_error, declared["mineralised_base_rate"], declared["target_reliability"]
    )
    assert search.target_prior_count == declared["target_prior_count"]
    for key in ("mineralised_base_rate", "target_reliability", "target_prior_count"):
        assert section["basis"][f"designs?.search.{key}"].startswith("Judgement: ")
    # The flattest hole is the drillers' practice, stated as such, not a judgement.
    assert section["basis"]["designs?.search.shallowest_inclination_deg"].startswith(
        "The company's drilling practice"
    )
    # A specification that designs takes them beside its own search settings; one that does
    # not design is given no designs block.
    laid = standard_specification("drilling.calculate", {"designs": {"search": {"top_k": 2}}})
    assert laid["designs"]["search"] == {"top_k": 2, **declared}
    assert "designs" not in standard_specification("drilling.calculate", {})
    with pytest.raises(ValueError, match="mineralised base rate"):
        TrajectorySearch(mineralised_base_rate=1.0)


def test_an_information_gain_is_said_in_nats_and_never_as_a_share_narrowed():
    """Gains were worded "expected to narrow the competing interpretations by about 92%", from
    1 - e^-g, a share the gain does not define (review of the Nudengiin Khar packages, approved
    14 December 2026). A gain is said in nats, how much the logging is expected to tell, and
    one that rounds to nought tells nothing."""

    from mining_pipeline.core.drilling import information
    from mining_pipeline.core.drilling.information import information_cell, information_words

    assert information_words(np.log(2.0)) == (
        "expected to give 0.693 nats of information about the competing interpretations"
    )
    assert information_words(2.363, what="them") == (
        "expected to give 2.363 nats of information about them"
    )
    assert information_words(0.5, ".2f", error=0.01) == (
        "expected to give 0.50 nats of information about the competing interpretations "
        "(standard error 0.01 nats)"
    )
    assert information_words(0.00004, ".4f", error=0.0) == (
        "expected to tell nothing about the competing interpretations (information gain 0.0000 "
        "nats, standard error 0.0000 nats)"
    )
    assert information_words(None) == "information gain not recorded"
    assert information_cell(2.584) == "2.584 nats"
    assert information_cell(0.0) == "none (0.000 nats)"
    assert information_cell(float("nan")) == "-"
    for words in (
        information_words(6.0),
        information_words(0.004),
        information.INFORMATION_MEANING,
    ):
        assert "narrow" not in words and "%" not in words and "e^" not in words
    assert not hasattr(information, "narrowed")


def test_a_gain_is_said_as_its_share_of_the_uncertainty_it_could_remove():
    """Given the interpretation groups' prior entropy H, a gain I is also said as I/H, the part of
    all their uncertainty the logging is expected to remove. Altan Jim's best trench (run
    nkh-drill-altan-jim-reviews-20261210-r1) gives 2.584 nats against the run's 6.8136 nats over
    1,078 groups: 38%, where the retired wording said it narrowed them by about 92%."""

    from mining_pipeline.core.drilling.information import (
        entropy_share,
        information_cell,
        information_words,
        interpretation_entropy,
    )

    # Four equal groups carry log 4 nats; groups weigh the sum of their realisations' weights.
    assert interpretation_entropy(np.ones(8), [0, 0, 1, 1, 2, 2, 3, 3]) == pytest.approx(np.log(4))
    assert interpretation_entropy([3.0, 1.0], None) == pytest.approx(
        -(0.75 * np.log(0.75) + 0.25 * np.log(0.25))
    )
    assert pytest.approx(0.37924, abs=1e-5) == 2.584 / 6.8136
    assert information_words(2.584, entropy=6.8136, groups=1078) == (
        "expected to give 2.584 nats of information about the competing interpretations, 38% of "
        "the 6.81 nats of uncertainty among 1,078 interpretation groups"
    )
    assert information_cell(2.584, entropy=6.8136) == "2.584 nats; 38% of 6.81"
    # Half of log 4 nats is half the uncertainty of four equal groups.
    assert entropy_share(np.log(4) / 2, np.log(4)) == "50%"
    assert entropy_share(0.001, 6.8) == "under 1%"
    # Sampling error may put a gain past the entropy it is about; no more than all is removed.
    assert entropy_share(7.0, 6.8) == "100%"
    # Without a recorded entropy the gain is said in nats alone.
    assert entropy_share(2.5, None) is None and entropy_share(2.5, 0.0) is None
    assert information_words(2.50, ".2f", entropy=None, groups=1099) == (
        "expected to give 2.50 nats of information about the competing interpretations"
    )
