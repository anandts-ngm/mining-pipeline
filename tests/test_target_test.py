"""The drill calculation's target model against a null that knows no target."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from mining_pipeline.core.drilling.contracts import TrajectorySearch
from mining_pipeline.core.drilling.information import LoggingChannel
from mining_pipeline.core.drilling.target_test import (
    BEATS,
    FALSIFIED,
    NOT_DISTINGUISHED,
    UNTESTED,
    HeldOutHole,
    decision,
    outcome_log_likelihood,
    score_against_null,
    summed_verdict,
)

SEARCH = TrajectorySearch(mineralised_base_rate=0.05, target_reliability=0.2, target_prior_count=5)


def _hole(name, mineralised, cover, *, types=None, names=()):
    """A hole of intervals ``mineralised`` whose realisations' targets cover them as ``cover``
    (realisations, intervals), every realisation weighted alike."""

    cover = np.asarray(cover, dtype=float)
    return HeldOutHole(
        name,
        "left out",
        cover,
        np.asarray(mineralised, dtype=bool),
        np.full(len(cover), 1.0 / len(cover)),
        None if types is None else np.asarray(types),
        tuple(names),
    )


def _holes(where, *, count=6):
    """``count`` holes of 20 intervals, the first five of the even holes mineralised; ``where``
    says where the two realisations put the target: on the mineralised intervals, on barren
    ones, or nowhere."""

    holes = []
    for h in range(count):
        mineralised = np.zeros(20, dtype=bool)
        if h % 2 == 0:
            mineralised[:5] = True
        target = {
            "on the mineralised": mineralised,
            "on barren ground": np.r_[np.zeros(10, bool), np.ones(5, bool), np.zeros(5, bool)],
            "nowhere": np.zeros(20, bool),
        }[where]
        holes.append(_hole(f"DH-{h + 1}", mineralised, np.tile(target, (2, 1))))
    return holes


def _score(holes, **kwargs):
    return score_against_null(
        holes,
        SEARCH,
        order=[hole.hole_id for hole in holes],
        order_basis="hole-id order",
        bootstrap_draws=500,
        seed=7,
        **kwargs,
    )


def test_a_target_on_the_mineralised_intervals_beats_the_null():
    found = _score(_holes("on the mineralised"))
    summary = found.summary
    assert summary["verdict"] == BEATS
    assert summary["log_bayes_factor"] > 0
    assert summary["share_of_resamples_at_or_below_null"] <= 0.05
    assert summary["brier_model"] < summary["brier_null"]
    assert summary["holes_below_null"] == []
    assert found.table.cumulative_log_bayes_factor.iloc[-1] == pytest.approx(
        summary["log_bayes_factor"]
    )
    assert decision(summary, file="f")["targets_supported"] is True


def test_a_target_on_barren_ground_is_falsified_and_the_decision_says_so():
    found = _score(_holes("on barren ground"))
    summary = found.summary
    assert summary["verdict"] == FALSIFIED
    assert summary["log_bayes_factor"] < 0
    said = decision(summary, file="07_holdout/Target_Model_Test.json")
    assert said["targets_supported"] is False
    assert said["sentence"].startswith("TARGETS NOT SUPPORTED")
    assert "not supported by the drilling" in said["sentence"]


def test_a_model_with_no_target_is_the_null_and_not_distinguished_from_it():
    # With no target anywhere the model reads every interval at the chance off target, which
    # the null's base rate is by construction.
    found = _score(_holes("nowhere"))
    assert np.allclose(found.table.log_bayes_factor, 0.0)
    assert found.summary["verdict"] == NOT_DISTINGUISHED
    assert decision(found.summary, file="f")["targets_supported"] is None


def test_a_reading_worse_than_chance_is_floored_so_a_target_on_barren_ground_never_wins():
    # The other holes read the target on barren ground worse than chance; floored, the chance
    # on target is the chance off it.
    found = _score(_holes("on barren ground"))
    assert found.table.lift_floored.all()
    assert (found.table.on_target == found.table.off_target).all()


def test_each_hole_is_read_with_the_chances_of_the_other_holes_only():
    holes = _holes("on the mineralised")
    before = _score(holes).table.set_index("hole_id")
    # Turning the first hole barren changes how the other holes are read, not how it is.
    first = holes[0]
    holes[0] = _hole(first.hole_id, np.zeros(20, bool), first.cover)
    after = _score(holes).table.set_index("hole_id")
    assert after.loc["DH-1", "on_target"] == before.loc["DH-1", "on_target"]
    assert after.loc["DH-1", "null_rate"] == before.loc["DH-1", "null_rate"]
    assert after.loc["DH-3", "null_rate"] < before.loc["DH-3", "null_rate"]


def test_a_hole_is_scored_whole_as_the_mixture_of_its_realisations():
    # One realisation puts the target along the whole hole, the other nowhere; the hole is
    # mineralised throughout. The mixture of the two joint chances is far likelier than the
    # product of each interval's mixed chance.
    channel = LoggingChannel(0.1, 0.6, 0.1)
    cover = np.array([[1.0] * 4, [0.0] * 4])
    each = outcome_log_likelihood(cover, np.ones(4, bool), channel)
    assert each == pytest.approx([4 * np.log(0.6), 4 * np.log(0.1)])
    whole = np.log(0.5 * 0.6**4 + 0.5 * 0.1**4)
    product = 4 * np.log(0.5 * 0.6 + 0.5 * 0.1)
    holes = [
        _hole("A", np.ones(4, bool), cover),
        _hole("B", np.zeros(4, bool), np.zeros((2, 4))),
    ]
    found = score_against_null(
        holes, SEARCH, order=["A", "B"], order_basis="", bootstrap_draws=50, seed=1
    )
    row = found.table.set_index("hole_id").loc["A"]
    on, off = row.on_target, row.off_target
    assert row.log_likelihood_model == pytest.approx(np.log(0.5 * on**4 + 0.5 * off**4))
    assert whole > product


def test_a_negative_sum_within_its_spread_is_falsified_only_by_the_point_rule():
    # Audit VAL-07: two holes of -1 and +0.999999 nats sum just below zero, with a 5-95 % span
    # over resampled holes of about -2 to +2.
    factors = [-1.0, 0.999999]

    def judged(rule):
        return summed_verdict(factors, draws=2000, rng=np.random.default_rng(3), falsification=rule)

    point, interval = judged("point"), judged("interval")
    assert point["verdict"] == FALSIFIED
    assert interval["verdict"] == NOT_DISTINGUISHED
    assert interval["interval"][0] < -1.5 and interval["interval"][1] > 1.5
    # The interval rule is symmetric: mirrored factors beat the null by neither rule.
    mirrored = summed_verdict(
        [1.0, -0.999999], draws=2000, rng=np.random.default_rng(3), falsification="interval"
    )
    assert mirrored["verdict"] == NOT_DISTINGUISHED
    # A shortfall in every hole is falsified by both rules, and an unknown rule is refused.
    clear = [-2.0, -1.5, -2.5, -1.0]
    for rule in ("point", "interval"):
        found = summed_verdict(clear, draws=2000, rng=np.random.default_rng(3), falsification=rule)
        assert found["verdict"] == FALSIFIED
    with pytest.raises(ValueError, match="falsification"):
        summed_verdict(clear, draws=10, rng=np.random.default_rng(3), falsification="loose")


@pytest.mark.parametrize("rule", ["point", "interval"])
@pytest.mark.parametrize(
    "factors",
    [
        [0.0, 0.0],  # a model reading every hole exactly as the null does
        [1e-12, 1e-12],  # a gain within the rounding of zero
        [-1e-12, -1e-12],  # a loss within it
        [0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        [5e-11, -5e-11, 5e-11, -5e-11],  # symmetric near-zero differences
    ],
)
def test_a_tie_with_the_null_is_neither_falsified_nor_a_win(factors, rule):
    # Audit VAL-07: the interval rule counted a resample at or below zero as a loss, so a model
    # tying the null in every resample was falsified ([0, 0] and [1e-12, 1e-12]).
    found = summed_verdict(factors, draws=2000, rng=np.random.default_rng(6), falsification=rule)
    assert found["verdict"] == NOT_DISTINGUISHED
    assert found["share_of_resamples_below_null"] == 0.0


def test_the_interval_rule_falsifies_on_losses_beyond_the_rounding_and_not_on_ties():
    # A shortfall just beyond the tolerance in every hole is a loss in every resample.
    found = summed_verdict(
        [-1e-8, -1e-8], draws=2000, rng=np.random.default_rng(6), falsification="interval"
    )
    assert found["verdict"] == FALSIFIED and found["share_of_resamples_below_null"] == 1.0
    # One clear loss among holes that tie the null: the resamples without the losing hole tie,
    # and the rule asks for a loss in 95 % of them.
    mixed = summed_verdict(
        [-1.0, 0.0, 0.0], draws=2000, rng=np.random.default_rng(6), falsification="interval"
    )
    assert mixed["verdict"] == NOT_DISTINGUISHED
    # 1 - (2/3)^3 of the resamples draw the losing hole.
    assert 0.6 < mixed["share_of_resamples_below_null"] < 0.8


def test_the_interval_rule_judges_the_spread_over_holes_and_says_which_rule_judged():
    # The target on barren ground is read at the chance off target (its lift floored), so its
    # sum, -0.74 nats, lies well inside its spread over resampled holes (-4.6 to +3.1, at or
    # below zero in 64 % of them): falsified by the point rule only.
    point = _score(_holes("on barren ground")).summary
    interval = _score(_holes("on barren ground"), falsification="interval").summary
    assert point["verdict"] == FALSIFIED and point["falsification"] == "point"
    assert interval["verdict"] == NOT_DISTINGUISHED and interval["falsification"] == "interval"
    assert interval["log_bayes_factor"] == pytest.approx(point["log_bayes_factor"])
    assert "at least 95%" in interval["rule"]
    # A model that beats the null does so by either rule.
    beats = _score(_holes("on the mineralised"), falsification="interval").summary
    assert beats["verdict"] == BEATS


def test_one_hole_tests_nothing():
    found = _score(_holes("on the mineralised", count=1))
    assert found.summary["verdict"] == UNTESTED
    assert found.table.empty
    assert "only one drilled hole" in found.summary["sentence"]
    assert decision(found.summary, file="f")["targets_supported"] is None


def test_the_rows_follow_the_order_drilled_and_their_sums_run_in_it():
    holes = _holes("on the mineralised", count=4)
    found = score_against_null(
        holes,
        SEARCH,
        order=["DH-4", "DH-2", "DH-3", "DH-1"],
        order_basis="by date",
        bootstrap_draws=50,
        seed=1,
    )
    assert found.table.hole_id.tolist() == ["DH-4", "DH-2", "DH-3", "DH-1"]
    assert np.allclose(
        found.table.cumulative_log_bayes_factor, found.table.log_bayes_factor.cumsum()
    )
    assert found.summary["order_basis"] == "by date"


def test_each_deposit_type_is_tested_on_its_own_realisations():
    # Realisation 0 is of the type that puts the target on the mineralised intervals, 1 of the
    # type that puts it on barren ground.
    holes = []
    for h in range(6):
        mineralised = np.zeros(20, bool)
        if h % 2 == 0:
            mineralised[:5] = True
        barren = np.r_[np.zeros(10, bool), np.ones(5, bool), np.zeros(5, bool)]
        cover = np.stack([mineralised, barren]).astype(float)
        holes.append(
            _hole(f"DH-{h + 1}", mineralised, cover, types=[0, 1], names=("skarn", "greisen"))
        )
    found = _score(holes)
    by_type = found.summary["by_type"]
    assert by_type["skarn"]["verdict"] == BEATS
    assert by_type["greisen"]["verdict"] == FALSIFIED
    assert set(found.by_type.deposit_type) == {"skarn", "greisen"}
    assert (found.by_type.realisations == 1).all()


def test_a_held_out_hole_reads_its_realisations_along_its_position_draws():
    # Two realisations over three cells; two draws per interval, the second interval's second
    # draw outside the grid and the third interval's outcome open.
    model = SimpleNamespace(
        target=np.array([[True, False, True], [False, False, True]]),
        weights=np.array([0.25, 0.75]),
        deposit_type=np.array([1, 0]),
        deposit_types=("a", "b"),
    )
    cells = np.array([[0, 2, 1], [0, -1, 1]])
    left_out = HeldOutHole.predicted(
        model, cells, [1.0, 0.0, np.nan], hole_id="H", test="left out", outside_is_barren=False
    )
    assert left_out is not None
    assert np.allclose(left_out.cover, [[1.0, 1.0], [0.0, 1.0]])
    assert left_out.mineralised.tolist() == [True, False]
    assert left_out.type_names == ("a", "b") and left_out.types is not None
    assert left_out.types.tolist() == [1, 0]
    blind = HeldOutHole.predicted(
        model, cells, [1.0, 0.0, np.nan], hole_id="H", test="blind", outside_is_barren=True
    )
    assert blind is not None
    assert np.allclose(blind.cover, [[1.0, 0.5], [0.0, 0.5]])
    assert (
        HeldOutHole.predicted(
            model, cells, [np.nan] * 3, hole_id="H", test="blind", outside_is_barren=True
        )
        is None
    )
