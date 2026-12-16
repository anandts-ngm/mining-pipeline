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

    observed, analysed = binned_outcomes(
        [[0.0, 4.0], [10.0, 14.0], [16.0, 20.0], [20.0, 24.0]],
        [0.0, np.nan, 1.0, np.nan],
        np.arange(0.0, 50.0, 10.0),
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


def _one_hole_near_the_edge(monkeypatch, tmp_path, sources=()):
    """A hold-out of one hole near the grid's edge, its fold's model a stand-in of two
    realisations over three cells whose sources are ``sources``, each drawing its first option
    in the first realisation and its last in the second."""

    from types import SimpleNamespace
    from typing import Any

    import pandas as pd

    from mining_pipeline.engine.workflows import drill_holdout
    from mining_pipeline.engine.workflows.drill_targeting import Context

    # Four position draws per interval: the first interval always lands in the grid, the second
    # and third in three and one draws of four, and the last never.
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
                below_ground=np.ones(3, bool),
                draws={source.name: np.array([0, len(source.options) - 1]) for source in sources},
            ),
            "fits": [],
            "sources": list(sources),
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
    return ctx, holes, shared


def test_a_held_out_interval_is_scored_on_its_position_draws_inside_the_grid(monkeypatch, tmp_path):
    import json

    from mining_pipeline.engine.workflows import drill_holdout

    ctx, holes, shared = _one_hole_near_the_edge(monkeypatch, tmp_path)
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


def test_each_source_s_own_evidence_is_read_at_the_same_draws_and_ranked_alone(
    monkeypatch, tmp_path
):
    import dataclasses
    import json

    import pandas as pd

    from mining_pipeline.core.interpretation.target_model import SourceModel, SourceReading
    from mining_pipeline.core.interpretation.volume_stack import BeliefLayer
    from mining_pipeline.engine.workflows import drill_holdout

    none = np.zeros(3)
    # The first option commits 0.2, 0.4 and 0.6 to the three cells and reads 0.1, nothing and
    # 0.9 there; the second commits and reads nothing. The fold discounts the source by half.
    source = SourceModel(
        "ip",
        [
            BeliefLayer("a", "ip", "volume", np.array([0.2, 0.4, 0.6]), none),
            BeliefLayer("b", "ip", "volume", none, none),
        ],
        np.ones(2),
        ["a", "b"],
        reading=SourceReading(
            "rank", "higher", (lambda cells: np.array([0.1, np.nan, 0.9])[cells], None)
        ),
    )
    ctx, holes, shared = _one_hole_near_the_edge(
        monkeypatch, tmp_path, [dataclasses.replace(source, scale=0.5)]
    )
    found = drill_holdout.historical_holdout(ctx, holes, shared, out=tmp_path)
    table = found["table"]
    # The first realisation's mass over the draws inside the grid, as the belief is read, the
    # second's nothing; with two realisations the median is their mean.
    first = 0.5 * np.array([0.2, (0.4 + 0.6 + 0.6) / 3, 0.6, np.nan])
    for column in ("ip_target_mass_mean", "ip_target_mass_median"):
        assert table[column].tolist() == pytest.approx(first / 2, nan_ok=True)
    # Only the first option reads, and only where its draws read something.
    assert table.ip_reading.tolist() == pytest.approx([0.1, 0.9, 0.9, np.nan], nan_ok=True)
    written = pd.read_csv(tmp_path / "Historical_Holdout_Source_Skill.csv")
    (row,) = written.to_dict("records")
    assert row["source"] == "ip" and row["reading"] == "rank"
    assert row["intervals"] == 3 and row["mineralised"] == 2
    assert row["intervals_with_evidence"] == 3 and row["mineralised_with_evidence"] == 2
    # The mineralised intervals hold 0.05 and 0.15 against the barren one's 0.133; their
    # readings 0.1 and 0.9 against its 0.9, a tie counting half.
    assert row["target_mass_roc_auc_pooled"] == pytest.approx(0.5)
    assert row["reading_roc_auc_pooled"] == pytest.approx(0.25)
    assert row["reading_ranks_first"] == "higher" and row["intervals_with_reading"] == 3
    summary = json.loads((tmp_path / "Historical_Holdout_Summary.json").read_text("utf-8"))
    skill = summary["source_skill"]
    assert skill["file"] == "Historical_Holdout_Source_Skill.csv"
    assert skill["bootstrap_seed"] == 1 and skill["bootstrap_draws"] == 20
    assert set(skill["basis"]) == {
        "target_mass",
        "reading",
        "roc_auc_pooled",
        "roc_auc_within_hole",
        "intervals_with_evidence",
    }
    (record,) = skill["sources"]
    assert record["target_mass"]["roc_auc_pooled"] == pytest.approx(0.5)
    assert record["reading"]["roc_auc_within_hole"] == pytest.approx(0.25)


def test_a_bin_takes_an_outcome_only_from_an_interval_it_shares_length_with():
    # Audit VAL-02: [10, 14) touches the bin [0, 10) only at its edge, which is no length.
    from mining_pipeline.core.drilling.validation import binned_outcomes

    observed, analysed = binned_outcomes([[10.0, 14.0]], [1.0], [0.0, 10.0, 20.0])
    assert np.isnan(observed[0]) and observed[1] == 1.0
    assert analysed.tolist() == [False, True]
    # Touching the upper edge of a bin gives it nothing either; a positive overlap does.
    observed, analysed = binned_outcomes([[0.0, 10.0]], [1.0], [0.0, 10.0, 20.0])
    assert observed[0] == 1.0 and np.isnan(observed[1])
    observed, analysed = binned_outcomes([[9.5, 10.5]], [1.0], [0.0, 10.0, 20.0])
    assert observed.tolist() == [1.0, 1.0]


def test_a_composite_reaching_past_the_end_of_its_hole_marks_no_bin_beyond_it():
    # Audit VAL-04: a nominal 8-12 m composite of a hole drilled to 10 m.
    from mining_pipeline.core.drilling.validation import binned_outcomes

    observed, analysed = binned_outcomes([[8.0, 12.0]], [1.0], [0.0, 10.0, 20.0], end_m=10.0)
    assert observed[0] == 1.0 and np.isnan(observed[1])
    assert analysed.tolist() == [True, False]


@pytest.mark.parametrize(
    "probabilities, observed",
    [
        ([[0.0, 1.0]], [-1]),  # a missing class must not select the last column
        ([[0.0, 1.0]], [2]),
        ([[0.0, 1.0]], [0.5]),
        ([[np.nan, 1.0]], [1]),
        ([[-0.25, 1.25]], [1]),
        ([[0.5, 0.4]], [1]),
    ],
)
def test_the_scoring_rules_refuse_an_impossible_forecast_or_label(probabilities, observed):
    # Audit VAL-17.
    from mining_pipeline.core.drilling import validation

    with pytest.raises(ValueError):
        validation.brier_score(probabilities, observed)
    with pytest.raises(ValueError):
        validation.log_score(probabilities, observed)
    with pytest.raises(ValueError):
        validation.top_k_accuracy(probabilities, observed, 1)


def test_the_log_score_refuses_a_floor_that_is_not_a_small_chance():
    from mining_pipeline.core.drilling import validation

    for floor in (0.0, -1e-6, 1.0, np.nan):
        with pytest.raises(ValueError):
            validation.log_score([[0.5, 0.5]], [0], floor=floor)


def test_top_k_refuses_a_k_no_ranking_has():
    from mining_pipeline.core.drilling import validation

    for k in (0, 3):
        with pytest.raises(ValueError):
            validation.top_k_accuracy([[0.5, 0.5]], [0], k)


def test_the_observed_event_log_score_reads_a_chance_and_refuses_one_above_one():
    from mining_pipeline.core.drilling import validation

    assert validation.event_log_score([0.5, 1.0]) == pytest.approx(np.log(2) / 2)
    for bad in ([1.25], [-0.1], [np.nan]):
        with pytest.raises(ValueError):
            validation.event_log_score(bad)


def test_f1_counts_a_prediction_disjoint_from_the_truth_as_zero_and_leaves_both_empty_open():
    from mining_pipeline.core.drilling import validation

    disjoint = validation.precision_recall_f1([True, False], [False, True])
    assert disjoint == {"precision": 0.0, "recall": 0.0, "f1": 0.0}
    empty = validation.precision_recall_f1([False, False], [False, False])
    assert empty == {"precision": None, "recall": None, "f1": None}


@pytest.mark.parametrize(
    "labels", [[0, 2], [0, -1], [0.0, 0.5], [0.0, np.nan], [False, None], ["no", "yes"]]
)
def test_every_binary_score_refuses_a_label_that_is_not_yes_or_no(labels):
    # Audit VAL-17: scores [0.3, 0.7] with labels [0, 2] had a ROC AUC of one, the class 2 read
    # as a positive. The ranking, precision, programme, calibration and grouped scores share
    # one check.
    from mining_pipeline.core.drilling import validation

    scores, groups = [0.3, 0.7], ["A", "B"]
    calls = [
        lambda: validation.roc_auc(scores, labels),
        lambda: validation.average_precision(scores, labels),
        lambda: validation.precision_at(scores, labels, 1),
        lambda: validation.lift_at(scores, labels, 1),
        lambda: validation.cost_per_success_at(scores, labels, [1.0, 1.0], 1),
        lambda: validation.to_first_success(scores, labels),
        lambda: validation.precision_recall_f1([True, False], labels),
        lambda: validation.calibration_table(scores, labels, 2),
        lambda: validation.within_group_auc(scores, labels, groups),
        lambda: validation.grouped_auc_interval(scores, labels, groups, groups, draws=5),
        lambda: validation.holdout_metrics(scores, labels, groups, draws=5),
        lambda: validation.paired_holdout_comparison(scores, scores, labels, groups, draws=5),
    ]
    for call in calls:
        with pytest.raises(ValueError, match="true or false"):
            call()


def test_yes_or_no_labels_score_alike_as_booleans_or_as_ones_and_zeros():
    from typing import Any

    from mining_pipeline.core.drilling import validation

    scores = [0.3, 0.7, 0.5, 0.5]
    for labels in ([False, True, False, True], [0, 1, 0, 1], [0.0, 1.0, 0.0, 1.0]):
        assert validation.roc_auc(scores, labels) == pytest.approx(0.875)
        assert validation.precision_at(scores, labels, 1) == 1.0
    # A programme of no units, or of part of one, is refused; one longer than the units is
    # undefined, as before.
    programmes: tuple[Any, ...] = (0, -1, 1.5, True)
    for k in programmes:
        with pytest.raises(ValueError, match="whole number"):
            validation.precision_at(scores, [0, 1, 0, 1], k)
    assert validation.precision_at(scores, [0, 1, 0, 1], 5) is None
    # A stated probability outside [0, 1] or missing cannot be calibrated, nor can a bin count
    # that is not a whole number.
    for bad in ([np.nan, 0.5], [1.2, 0.5]):
        with pytest.raises(ValueError, match="between 0 and 1"):
            validation.calibration_table(bad, [0, 1], 2)
    with pytest.raises(ValueError, match="whole number of bins"):
        validation.calibration_table([0.2, 0.5], [0, 1], 0)


def test_the_scorecard_refuses_a_malformed_label_and_keeps_abstentions_apart():
    import pandas as pd

    from mining_pipeline.core.interpretation import hypotheses_scorecard as card

    units = pd.DataFrame(
        {"score": [0.3, 0.7], "label": [0, 2], "abstained": [False, False], "group": ["A", "B"]}
    )
    with pytest.raises(ValueError, match="true or false"):
        card._roc(units)
    # An abstention is its own column, never a label sentinel: scored pessimistically, its
    # label stays what was observed.
    held = pd.DataFrame(
        {"score": [0.7, 0.6, 0.5], "label": [False, False, True], "abstained": [False, True, True]}
    )
    found = card.pessimistic(held, [False, True, True])
    assert found.score.tolist() == [0.7, np.inf, -np.inf]
    assert found.label.tolist() == [False, False, True]


@pytest.mark.parametrize("length, centres, ends", [(11.0, [5.0, 10.5], [10.0, 11.0]),
                                                   (20.0, [5.0, 15.0], [10.0, 20.0]),
                                                   (15.0, [5.0, 12.5], [10.0, 15.0])])  # fmt: skip
def test_a_blind_forecast_is_read_within_the_hole_and_keeps_its_nominal_bin_apart(
    monkeypatch, tmp_path, length, centres, ends
):
    # Audit VAL-04: an 11 m hole with 10 m bins was forecast at 5 and 15 m, 4 m past its end,
    # and its bins written as 0-10 and 10-20 m. A last bin half covered (15 m) and one exactly
    # full (20 m) are read alike.
    from pathlib import Path
    from types import SimpleNamespace
    from typing import Any

    import pandas as pd

    from mining_pipeline.core.interpretation import evidence_sources
    from mining_pipeline.engine.workflows import drill_holdout
    from mining_pipeline.engine.workflows.drill_targeting import Context

    asked: list[list[float]] = []

    def cells_at(_ctx, _position, depths, draws, _rng):
        asked.append([float(d) for d in depths])
        return np.ones((draws, len(depths)), dtype=int)

    monkeypatch.setattr(drill_holdout, "_path_cells", cells_at)
    monkeypatch.setattr(evidence_sources, "downhole_favour", lambda table, _: table)
    monkeypatch.setattr(evidence_sources, "outcome_known", lambda t, _: t.outcome.to_numpy(float))
    monkeypatch.setattr(evidence_sources, "outcome_level", lambda _: 0.5)
    model = SimpleNamespace(
        count=2, target=np.array([[False, True]] * 2), classes=np.array([[0, 1]]),
        geology_index=np.array([0, 0]), class_names=("granite", "skarn"),
        weights=np.array([0.5, 0.5]), below_ground=np.ones(2, bool),
    )  # fmt: skip
    holes: Any = SimpleNamespace(
        records=[{"position": SimpleNamespace(hole_id="T", length_m=length)}],
        rules=[SimpleNamespace(name="granite"), SimpleNamespace(name="skarn")],
        classes=pd.DataFrame(
            {"hole_id": "T", "from_m": [0.0], "to_m": [length], "class_index": [1]}
        ),  # fmt: skip
        # The last nominal composite runs past the end of the hole.
        composites=pd.DataFrame(
            {"hole_id": "T", "from_m": [0.0, 10.0], "to_m": [10.0, 20.0], "outcome": [0.0, 1.0]}
        ),  # fmt: skip
    )
    ctx = Context(
        spec={"seed": 1, "holdout": {"bin_m": 10.0, "position_draws": 2},
              "targets": {"sources": {"downhole": {"elements": {}}}}},
        spec_dir=Path(tmp_path), output=Path(tmp_path), rng=np.random.default_rng(0),
    )  # fmt: skip
    blind = {"model": model, "sources": [], "fits": [], "grade": None}
    scores, bins, path, held = drill_holdout._score_blind_hole(
        ctx, holes, blind, "T", rng=np.random.default_rng(1), out=Path(tmp_path)
    )
    assert asked == [centres]
    assert bins.from_m.tolist() == [0.0, 10.0] and bins.to_m.tolist() == ends
    assert bins.nominal_to_m.tolist() == [10.0, 20.0]
    written = pd.read_csv(Path(tmp_path) / "Model_Prognosis_T.csv")
    assert written.to_m.tolist() == ends and written.nominal_to_m.tolist() == [10.0, 20.0]
    assert path.bin_lengths.tolist() == pytest.approx([10.0, ends[1] - 10.0])
    # The log reaches the last bin's centre, so its class is scored there; no metre of the
    # composite past the hole's end is observed.
    assert path.logged_class.tolist() == [1, 1]
    assert scores["bins"] == 2 and scores["measured_bins"] == 2
    assert bins.observed_target.tolist() == [0.0, 1.0]
    assert held is not None and held.mineralised.tolist() == [False, True]
