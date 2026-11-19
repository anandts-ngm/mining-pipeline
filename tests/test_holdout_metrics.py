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


def test_a_variant_is_scored_on_the_blind_holes_beside_the_base_run():
    from pathlib import Path

    import pandas as pd

    from mining_pipeline.engine.workflows.drill_holdout import _paired_blind
    from mining_pipeline.engine.workflows.drill_targeting import Context

    rows = []
    for hole in ("H1", "H2", "H3"):
        for start in range(0, 100, 10):
            rows.append({"hole_id": hole, "from_m": float(start), "to_m": start + 10.0,
                         "observed_target": float(start in (40, 50))})  # fmt: skip
    bins = pd.DataFrame(rows)
    # The base forecasts nothing; the variant forecasts the mineralised bins.
    base = {"bins": bins.assign(target_fraction=0.1)}
    variant = {
        "bins": bins.assign(target_fraction=np.where(bins.observed_target == 1, 0.8, 0.1)),
        "summary": {"roc_auc": 1.0, "roc_auc_within_hole": 1.0},
    }
    ctx = Context(
        spec={"seed": 1, "holdout": {"bootstrap_draws": 50}}, spec_dir=Path("."), output=Path("."),
        rng=np.random.default_rng(0),
    )  # fmt: skip
    found = _paired_blind(ctx, base, variant)
    assert found["blind_roc_auc"] == 1.0
    assert found["blind_gain_over_base"] == pytest.approx(0.5)
    assert found["blind_share_of_draws_with_gain"] == pytest.approx(1.0)
    # Without the base run's bins a variant still reports its own score.
    assert set(_paired_blind(ctx, None, variant)) == {"blind_roc_auc", "blind_roc_auc_within_hole"}


def test_a_held_out_interval_is_scored_on_its_position_draws_inside_the_grid(monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace
    from typing import Any

    import pandas as pd

    from mining_pipeline.engine.workflows import drill_holdout
    from mining_pipeline.engine.workflows.drill_targeting import Context

    # One hole near the grid's edge, four position draws per interval: the first interval
    # always lands in the grid, the second and third in three and one draws of four, and the
    # last never.
    intervals = pd.DataFrame(
        {
            "hole_id": "H1",
            "from_m": [0.0, 2.0, 4.0, 6.0],
            "to_m": [2.0, 4.0, 6.0, 8.0],
            "favour": [0.9, 0.1, 0.8, 0.1],
            "mineralised": [True, False, True, False],
        }
    )
    belief = np.array([0.1, 0.5, 0.9])
    persistence = np.array([0.0, 1.0, 0.5])
    # Two realisations of equal weight whose targets give that persistence.
    target = np.array([[False, True, True], [False, True, False]])
    cells = np.array([[0, 1, -1, -1], [0, -1, -1, -1], [0, 2, 2, -1], [0, 2, -1, -1]])
    monkeypatch.setattr(
        drill_holdout,
        "target_model",
        lambda *_, **__: {
            "model": SimpleNamespace(
                belief_mean=belief,
                persistence=persistence,
                target=target,
                weights=np.array([0.5, 0.5]),
            ),
            "fits": [],
        },
    )
    monkeypatch.setattr(drill_holdout, "_path_cells", lambda *_: cells)
    ctx = Context(
        spec={
            "seed": 1,
            "holdout": {"fold_realisations": 4, "position_draws": 4, "bootstrap_draws": 20},
            "targets": {"sources": {}},
        },
        spec_dir=tmp_path,
        output=tmp_path,
        rng=np.random.default_rng(0),
    )
    # Stand-ins holding only what the hold-out reads of the holes and the shared evidence.
    holes: Any = SimpleNamespace(positions=lambda: {"H1": None})
    shared: Any = SimpleNamespace(intervals=intervals)
    table = drill_holdout.holdout_predictions(ctx, holes, shared)
    # A draw outside the grid has no belief: it neither lowers the score nor voids it.
    assert table.belief_without_hole.tolist() == pytest.approx(
        [0.1, (0.5 + 0.9 + 0.9) / 3, 0.9, np.nan], nan_ok=True
    )
    # The share of the fold's realisations whose target covers the interval, read alike.
    assert table.target_fraction_without_hole.tolist() == pytest.approx(
        [0.0, (1.0 + 0.5 + 0.5) / 3, 0.5, np.nan], nan_ok=True
    )
    assert table.draws_inside_grid.tolist() == [1.0, 0.75, 0.25, 0.0]

    found = drill_holdout.historical_holdout(ctx, holes, shared, out=tmp_path)
    summary = found["summary"]
    # Each realisation's share of the interval's draws inside the grid covered by its target,
    # the interval with no draw inside left out: what the test against the null reads.
    (held,) = found["held_out"]
    assert held.hole_id == "H1" and held.test == "left out"
    assert np.allclose(held.cover, [[0.0, 1.0, 1.0], [0.0, 1 / 3, 0.0]])
    assert held.mineralised.tolist() == [True, False, True]
    assert held.target_fraction.tolist() == pytest.approx([0.0, (1.0 + 0.5 + 0.5) / 3, 0.5])
    written = json.loads((tmp_path / "Historical_Holdout_Summary.json").read_text("utf-8"))
    assert written == json.loads(json.dumps(summary))
    # Every withheld interval is counted, with how many were scored, how many had a draw
    # outside the grid and how many were dropped because none of their draws was inside.
    assert summary["composites"] == 4 and summary["intervals"] == 3
    assert summary["intervals_with_draws_outside_grid"] == 3
    assert summary["intervals_dropped_outside_grid"] == 1
    # The two mineralised intervals (0.1 and 0.9) against the scored barren one (0.767).
    assert summary["roc_auc"] == pytest.approx(0.5)
    assert ctx.notes == [
        "Historical hold-out: 3 of 4 withheld intervals had position draws outside the grid "
        "and are scored on the draws inside it; 1 of them had none inside and is not scored."
    ]
