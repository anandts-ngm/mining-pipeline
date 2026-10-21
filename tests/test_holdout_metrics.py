import numpy as np
import pytest

from mining_pipeline.core.drilling.validation import holdout_metrics, paired_holdout_comparison


def test_pooled_and_within_hole_auc_measure_different_things():
    # Hole A's mineralised interval scores high; hole B's mineralised interval scores below its
    # barren one. Pooled, three of four pairs are right; within each hole, one of two.
    scores = [0.9, 0.1, 0.2, 0.8]
    labels = [True, False, True, False]
    groups = ["A", "A", "B", "B"]
    report = holdout_metrics(scores, labels, groups, draws=200, seed=1)
    assert report["roc_auc_pooled"] == pytest.approx(0.75)
    assert report["roc_auc_within_hole"] == pytest.approx(0.5)
    assert report["holes_with_both_classes"] == 2
    low, high = report["roc_auc_pooled_interval"]
    assert 0.0 <= low <= high <= 1.0


def test_unscored_intervals_are_left_out_not_counted_as_zero():
    report = holdout_metrics([0.9, np.nan, 0.1], [True, True, False], ["A", "A", "A"], draws=10)
    assert report["intervals"] == 2 and report["roc_auc_pooled"] == pytest.approx(1.0)


def test_a_paired_comparison_resamples_holes_together():
    labels = np.array([True, False, True, False, True, False])
    groups = np.array(["A", "A", "B", "B", "C", "C"])
    baseline = np.array([0.4, 0.6, 0.4, 0.6, 0.4, 0.6])
    same = paired_holdout_comparison(baseline, baseline, labels, groups, draws=200, seed=2)
    assert same["gain"] == pytest.approx(0.0)
    assert same["gain_interval"] == pytest.approx([0.0, 0.0])
    better = paired_holdout_comparison(baseline, 1.0 - baseline, labels, groups, draws=200, seed=2)
    assert better["gain"] == pytest.approx(1.0)
    assert better["share_of_draws_with_gain"] == pytest.approx(1.0)
    with pytest.raises(ValueError, match="same held-out intervals"):
        paired_holdout_comparison(baseline, baseline[:3], labels, groups)


def test_a_bin_reached_only_by_open_composites_is_analysed_but_not_observed():
    from mining_pipeline.core.drilling.validation import binned_outcomes

    centres = np.arange(5.0, 40.0, 10.0)
    observed, analysed = binned_outcomes(
        [[0.0, 4.0], [10.0, 14.0], [16.0, 20.0], [20.0, 24.0]],
        [0.0, np.nan, 1.0, np.nan],
        centres,
        step=10.0,
    )
    # 5 m: known below; 15 m: an open composite and one at the level; 25 m: open only.
    assert observed[:2].tolist() == [0.0, 1.0]
    assert np.isnan(observed[2:]).all()
    assert analysed.tolist() == [True, True, True, False]
