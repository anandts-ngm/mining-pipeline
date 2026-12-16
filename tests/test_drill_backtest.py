"""The blind back-test orders the drilled holes as the calculation would have drilled them."""

from __future__ import annotations

import dataclasses
import json

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.backtest import (
    DrilledHoles,
    HolePath,
    drilled_order,
    hole_outcomes,
    masked_log_likelihood,
    ordered_measures,
    path_reading,
    run_backtest,
    sequential_order,
    static_order,
)
from mining_pipeline.core.drilling.information import LoggingChannel, log_likelihoods


def _holes(mineralised_m, probability, *, log_likelihood=None, belief=None, realisations=4):
    """Holes every realisation predicts alike: hole i is hit in a share ``probability[i]`` of
    each realisation's position draws."""

    probability = np.asarray(probability, dtype=float)
    count = len(probability)
    return DrilledHoles(
        hole_ids=tuple(f"DH-{i + 1}" for i in range(count)),
        length_m=np.full(count, 100.0),
        mineralised_m=np.asarray(mineralised_m, dtype=float),
        hits=np.tile(probability[:, None], (1, realisations)),
        target_m=np.tile(20.0 * probability[:, None], (1, realisations)),
        log_likelihood=np.zeros((count, realisations))
        if log_likelihood is None
        else np.asarray(log_likelihood, dtype=float),
        belief=probability if belief is None else np.asarray(belief, dtype=float),
        weights=np.full(realisations, 1.0 / realisations),
    )


def _run(holes, drilled_rank=None, *, shuffles=2000, draws=200, seed=7):
    rank = np.arange(len(holes.hole_ids)) if drilled_rank is None else np.asarray(drilled_rank)
    return run_backtest(
        holes,
        rank,
        drilled_basis="hole-id order",
        shuffles=shuffles,
        bootstrap_draws=draws,
        seed=seed,
    )


def test_holes_whose_truth_matches_the_model_are_found_first():
    # Twelve holes, the last three mineralised; the model rates exactly those three highly,
    # and they were drilled last.
    mineralised = np.r_[np.zeros(9), [12.0, 20.0, 18.0]]
    probability = np.r_[np.linspace(0.05, 0.2, 9), [0.9, 0.8, 0.7]]
    result = _run(_holes(mineralised, probability))
    summary = result.summary
    model, drilled = summary["orders"]["model"], summary["orders"]["drilled"]
    assert summary["order_holes"]["model"][:3] == ["DH-10", "DH-11", "DH-12"]
    assert model["holes_to_first"] == 1 and drilled["holes_to_first"] == 10
    assert model["drilled_m_to_first"] == 100.0 and drilled["drilled_m_to_first"] == 1000.0
    # Of the 50 mineralised metres the first two holes the model drills hold 32, past half.
    assert model["holes_to_50pct"] == 2 and model["holes_to_80pct"] == 3
    assert model["roc_auc"] == 1.0 and drilled["roc_auc"] == 0.0
    saved = summary["saved_against_drilled"]["model"]
    assert saved["holes_to_first"]["value"] == 9
    assert saved["drilled_m_to_first"]["value"] == 900.0
    # With 3 of 12 holes mineralised a random first hole is mineralised a quarter of the time,
    # so finding one first proves little; drilling all three first is another matter.
    first = summary["versus_random"]["model"]["holes_to_first"]
    assert first["p_value"] == pytest.approx(0.25, abs=0.03)
    assert first["distinguishable"] is False
    assert summary["versus_random"]["model"]["roc_auc"]["p_value"] < 0.02
    assert summary["versus_random"]["model"]["roc_auc"]["distinguishable"] is True
    assert summary["sentences"][0].startswith(
        "Blind, the calculation's order would have found the first mineralised hole after 1 "
        "hole against 10 in the order they were drilled (random orders: median "
    )
    # The order table lists the holes as drilled, with each order's rank.
    order = result.order
    assert list(order.hole_id) == [f"DH-{i}" for i in range(1, 13)]
    assert list(order.model_rank.iloc[9:]) == [1, 2, 3]
    curves = result.curves
    model_curve = curves[curves.order == "model"]
    assert list(model_curve.mineralised_holes) == [0, 1, 2, 3, *[3] * 9]
    assert model_curve.mineralised_share.iloc[-1] == 1.0


def test_a_model_with_no_skill_matches_random_within_the_band():
    # Scores drawn without regard to the truth: over many such models the order's ROC-AUC
    # centres on one half and falls outside the random orders' 5-95 % band, or is called
    # distinguishable, about as often as chance allows.
    rng = np.random.default_rng(3)
    mineralised = np.r_[np.zeros(15), np.full(5, 10.0)]
    aucs, called, outside = [], 0, 0
    for seed in range(300):
        result = _run(_holes(mineralised, rng.random(20)), shuffles=400, draws=2, seed=seed)
        auc = result.summary["orders"]["model"]["roc_auc"]
        band = result.summary["random"]["roc_auc"]
        aucs.append(auc)
        outside += not band["p05"] <= auc <= band["p95"]
        called += bool(result.summary["versus_random"]["model"]["roc_auc"]["distinguishable"])
    assert np.mean(aucs) == pytest.approx(0.5, abs=0.03)
    assert 0.04 < outside / 300 < 0.16
    assert called / 300 < 0.09
    # And the run says so in words.
    result = _run(_holes(mineralised, np.full(20, 0.3)), seed=1)
    verdict = result.summary["versus_random"]["model"]["holes_to_first"]
    assert verdict["distinguishable"] is False
    assert any("is not distinguishable from random" in s for s in result.summary["sentences"])


def test_the_sequential_reweighting_moves_the_next_pick_after_a_hit():
    # Two realisations alike in weight. Both put the target at DH-1; the first also at DH-2 and
    # the second at DH-3, and DH-3's belief is a little higher, so alone the model drills DH-3
    # second. DH-1's log - mineralised where only the first realisation's target lay - is
    # read far more likely under the first, and the re-weighted order turns to DH-2.
    holes = DrilledHoles(
        hole_ids=("DH-1", "DH-2", "DH-3"),
        length_m=np.full(3, 100.0),
        mineralised_m=np.array([10.0, 20.0, 0.0]),
        hits=np.array([[1.0, 1.0], [1.0, 0.0], [0.0, 1.0]]),
        target_m=np.array([[20.0, 20.0], [20.0, 0.0], [0.0, 20.0]]),
        log_likelihood=np.array([[0.0, -5.0], [0.0, -6.0], [-1.0, 0.0]]),
        belief=np.array([0.4, 0.30, 0.31]),
        weights=np.array([0.5, 0.5]),
    )
    tiebreak = np.zeros(3)
    assert list(static_order(holes, tiebreak)) == [0, 2, 1]
    order, steps = sequential_order(holes, tiebreak, record=True)
    assert list(order) == [0, 1, 2]
    assert steps[0]["effective_realisations"] == pytest.approx(2.0)
    assert steps[1]["hit_probability"] == pytest.approx(1.0 / (1.0 + np.exp(-5.0)))
    assert steps[1]["effective_realisations"] < 1.02
    # No log had moved the weights at the first pick; DH-1's had by the second.
    assert steps[0]["kl_nats"] == 0.0
    moved = np.array([1.0, np.exp(-5.0)]) / (1.0 + np.exp(-5.0))
    assert steps[1]["kl_nats"] == pytest.approx(float(np.sum(moved * np.log(2 * moved))))
    result = _run(holes)
    assert result.summary["orders"]["sequential"]["holes_to_50pct"] == 2
    assert result.summary["orders"]["model"]["holes_to_50pct"] == 3


def test_the_log_likelihood_is_the_channel_s_where_every_bin_is_logged():
    channel = LoggingChannel(class_error=0.1, on_target=0.3, off_target=0.05)
    rng = np.random.default_rng(0)
    categories = rng.integers(0, 4, (6, 9))
    flags = rng.random((6, 9)) < 0.4
    logged_class = rng.integers(0, 4, 9)
    logged_mineralised = (rng.random(9) < 0.3).astype(float)
    ours = masked_log_likelihood(categories, flags, logged_class, logged_mineralised, channel, 4)
    observed = (logged_class * 2 + logged_mineralised.astype(int))[None, :]
    theirs = log_likelihoods(observed, categories * 2 + flags, channel, 4)[0]
    assert ours == pytest.approx(theirs)
    # A bin neither logged nor analysed says nothing; one only analysed counts its analysis.
    logged_class[2], logged_mineralised[2] = -1, np.nan
    logged_class[5] = -1
    partial = masked_log_likelihood(categories, flags, logged_class, logged_mineralised, channel, 4)
    keep = np.r_[0:2, 3:9]
    only = masked_log_likelihood(
        categories[:, keep],
        flags[:, keep],
        logged_class[keep],
        logged_mineralised[keep],
        channel,
        4,
    )
    assert partial == pytest.approx(only)


def test_a_path_s_hits_metres_and_log_average_its_position_draws():
    # One realisation, two position draws of three 10 m bins, the last bin 5 m inside the hole.
    path = HolePath(
        "A", 25.0, np.zeros((2, 3), dtype=int), np.array([0.0, 10.0, 20.0, 30.0]), np.full(3, -1)
    )
    assert path.bin_lengths == pytest.approx([10.0, 10.0, 5.0])
    flags = np.array([[[True, True, False], [False, True, True]]])
    categories = np.zeros((1, 2, 3), dtype=int)
    channel = LoggingChannel(class_error=0.0, on_target=0.5, off_target=0.1)
    hits, metres, log_like = path_reading(
        flags,
        categories,
        path.bin_lengths,
        logged_class=np.full(3, -1),
        logged_mineralised=np.array([1.0, np.nan, 0.0]),
        channel=channel,
        classes=1,
        minimum_target_m=20.0,
    )
    assert hits == pytest.approx([0.5]) and metres == pytest.approx([17.5])
    expected = np.log(np.mean([0.5 * 0.9, 0.1 * 0.5]))
    assert log_like == pytest.approx([expected])


def test_the_drilled_order_is_read_from_dates_when_given():
    holes = ["ZH-2", "DH-10", "ZH-1", "DH-2", "ZH-3", "ZH-4"]
    roles = ["recent", "historical", "recent", "historical", "recent", "recent"]
    dates = ["2026-10-05", None, "2026-09-27", None, None, "2026-10-05"]
    order, basis = drilled_order(holes, roles, dates)
    # The register's holes first by number, then the dated holes by date, a day's holes by id,
    # then the undated.
    assert [holes[i] for i in order] == ["DH-2", "DH-10", "ZH-1", "ZH-2", "ZH-4", "ZH-3"]
    assert basis.startswith("the historical register's holes first")
    assert "1 without a recorded date" in basis
    order, basis = drilled_order(["B-10", "B-9", "A-1"], ["recent"] * 3, [None] * 3)
    assert list(order) == [2, 1, 0]
    assert basis.startswith("hole-id order, since no back-tested hole has a drilling date")


def test_the_engine_reads_each_hole_s_start_date_from_its_collar_sheet(tmp_path):
    from mining_pipeline.core.drilling.hole_evidence import HoleEvidence
    from mining_pipeline.core.drilling.positions import HolePosition
    from mining_pipeline.engine.workflows.drill_backtest import drilling_dates

    sheet = pd.DataFrame(
        {
            "Hole Id": ["ZH-1", "ZH-2", "ZH-3"],
            "E": [1.0, 2.0, 3.0],
            "N": [1.0, 2.0, 3.0],
            "Started": [pd.Timestamp("2026-10-04"), pd.NaT, pd.NaT],
            "Finished": [pd.Timestamp("2026-10-10"), pd.Timestamp("2026-10-12"), pd.NaT],
        }
    )
    workbook = tmp_path / "collars.xlsx"
    sheet.to_excel(workbook, sheet_name="collar", index=False)

    def record(hole, role="recent"):
        position = HolePosition(hole, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 90.0, 100.0, None, "test")
        declared = {"hole_id": hole, "collar_workbook": "collars.xlsx", "collar_sheet": "collar"}
        return {"position": position, "role": role, **({"spec": declared} if role else {})}

    holes = HoleEvidence(
        records=[record("ZH-1"), record("ZH-2"), record("ZH-3"), record("DH-1", role="")],
        holes=pd.DataFrame(),
        classes=pd.DataFrame(),
        analyses=pd.DataFrame(),
        composites=pd.DataFrame(),
        rules=(),
    )
    dates = drilling_dates(holes, lambda value: tmp_path / value)
    assert dates["ZH-1"] == (pd.Timestamp("2026-10-04"), "started")
    assert dates["ZH-2"] == (pd.Timestamp("2026-10-12"), "finished")
    assert dates["ZH-3"] == (None, "") and dates["DH-1"] == (None, "")


def test_bootstrap_intervals_behave():
    mineralised = np.r_[np.zeros(9), [12.0, 20.0, 18.0]]
    probability = np.r_[np.linspace(0.05, 0.2, 9), [0.9, 0.8, 0.7]]
    holes = _holes(mineralised, probability)
    # Drilled last, the mineralised holes are saved in nearly every resample, and the interval
    # lies above nothing saved and holds the value itself.
    saved = _run(holes, draws=500).summary["saved_against_drilled"]["model"]["holes_to_first"]
    low, high = saved["interval"]
    assert 0 < low <= saved["value"] <= high
    assert saved["share_saving"] > 0.9 and saved["resamples"] > 450
    # Drilled in the model's own order, every resample saves exactly nothing.
    same = _run(holes, np.argsort(np.argsort(-probability)), draws=300).summary
    for measure in ("holes_to_first", "drilled_m_to_50pct"):
        record = same["saved_against_drilled"]["model"][measure]
        assert record["value"] == 0 and record["interval"] == [0.0, 0.0]
    # A resample holding no mineralised hole reaches no mark and is left out, counted: with one
    # mineralised hole in ten, (9/10)^10 of resamples miss it.
    lone = _run(_holes(np.r_[np.zeros(9), 5.0], np.linspace(0.1, 0.9, 10)), draws=2000).summary
    assert lone["bootstrap"]["without_mineralised_hole"] / 2000 == pytest.approx(0.349, abs=0.03)
    assert lone["saved_against_drilled"]["model"]["holes_to_first"]["resamples"] == (
        2000 - lone["bootstrap"]["without_mineralised_hole"]
    )


def test_a_set_with_no_mineralised_hole_reaches_no_mark_and_says_so():
    result = _run(_holes(np.zeros(5), np.linspace(0.1, 0.5, 5)), draws=20)
    assert result.summary["orders"]["model"]["holes_to_first"] is None
    assert result.summary["sentences"] == [
        "None of the 5 back-tested holes is mineralised at the follow-up level, so no order "
        "finds anything sooner than another."
    ]
    measures = ordered_measures(np.zeros(4), np.full(4, 50.0))
    assert np.isnan(measures["roc_auc"][0]) and np.isnan(measures["holes_to_80pct"][0])


def test_overlapping_intervals_of_two_analysis_sources_count_once():
    composites = pd.DataFrame(
        {
            "hole_id": "A",
            "element": "Ag",
            "from_m": [0.0, 4.0, 2.0, 20.0],
            "to_m": [4.0, 8.0, 6.0, 24.0],
            "value": [50.0, 50.0, 50.0, 1.0],
            "reliability": 0.7,
            "source": ["assay", "assay", "core pXRF", "assay"],
            "censored": 0.0,
            "censored_bound": 0.0,
        }
    )
    elements = {"Ag": {"threshold": 10.0, "width_log10": 0.25}}
    outcomes = hole_outcomes(composites, elements, 0.5)
    assert outcomes.loc["A"].mineralised_m == 8.0 and outcomes.loc["A"].measured_m == 12.0
    # The three mineralised intervals touch or overlap, one intersection of 8 m: it counts for
    # an 8 m minimum and not for a 10 m one.
    assert outcomes.loc["A"].longest_intersection_m == 8.0
    assert hole_outcomes(composites, elements, 0.5, minimum_intersection_m=8.0).loc[
        "A"
    ].mineralised_m == pytest.approx(8.0)
    longer = hole_outcomes(composites, elements, 0.5, minimum_intersection_m=10.0).loc["A"]
    assert longer.mineralised_m == 0.0 and longer.measured_m == 12.0


def _two_cell_model(cell_zero_target: bool, cell_zero_class: int = 0):
    from types import SimpleNamespace

    # Two realisations alike: cell 1 is target and of class 1; cell 0 is unrelated ground.
    target = np.array([[cell_zero_target, True]] * 2)
    return SimpleNamespace(
        count=2,
        target=target,
        classes=np.array([[cell_zero_class, 1]]),
        geology_index=np.array([0, 0]),
        class_names=("granite", "skarn"),
        weights=np.array([0.5, 0.5]),
    )


@pytest.mark.parametrize("cell_zero_target", [False, True])
def test_a_draw_outside_the_grid_is_no_target_and_no_class_whatever_cell_zero_holds(
    cell_zero_target,
):
    # Audit VAL-03: bin 0 has one draw inside (the target cell) and one outside; bin 1 has both
    # outside; bin 2 both inside.
    from mining_pipeline.core.drilling.backtest import path_forecast
    from mining_pipeline.core.drilling.target_test import HeldOutHole

    cells = np.array([[1, -1, 1], [-1, -1, 1]])
    model = _two_cell_model(cell_zero_target, cell_zero_class=0)
    target, classes, inside = path_forecast(model, cells)
    assert target.tolist() == [0.5, 0.0, 1.0]
    assert inside.tolist() == [0.5, 0.0, 1.0]
    # A bin wholly outside the grid has no class at all, so the blind test counts it outside.
    assert classes[1].tolist() == [0.0, 0.0]
    assert classes[0].tolist() == [0.0, 0.5] and classes[2].tolist() == [0.0, 1.0]
    # The falsification test reads the same draws alike.
    held = HeldOutHole.predicted(
        model, cells, [1.0, 0.0, 1.0], hole_id="H", test="blind", outside_is_barren=True
    )
    assert held is not None
    assert held.target_fraction.tolist() == pytest.approx(target.tolist())


def test_metres_past_the_end_of_a_hole_are_not_measured(tmp_path):
    # Audit VAL-04: a hole drilled to 10 m whose last nominal 4 m composite runs to 12 m.
    composites = pd.DataFrame(
        {
            "hole_id": "A",
            "element": "Ag",
            "from_m": [0.0, 4.0, 8.0],
            "to_m": [4.0, 8.0, 12.0],
            "value": [1.0, 1.0, 50.0],
            "reliability": 0.7,
            "source": "assay",
            "censored": 0.0,
            "censored_bound": 0.0,
        }
    )
    elements = {"Ag": {"threshold": 10.0, "width_log10": 0.25}}
    found = hole_outcomes(composites, elements, 0.5, lengths={"A": 10.0}).loc["A"]
    assert found.measured_m == pytest.approx(10.0)
    assert found.mineralised_m == pytest.approx(2.0)
    # An exactly full last composite keeps its length.
    found = hole_outcomes(composites, elements, 0.5, lengths={"A": 12.0}).loc["A"]
    assert found.measured_m == pytest.approx(12.0) and found.mineralised_m == pytest.approx(4.0)


def test_a_hole_counts_as_barren_only_where_no_unjudged_stretch_could_hold_the_intersection():
    # Audit VAL-01, with a 10 m intersection required and every hole drilled to 40 m (H1 100 m).
    def stretch(hole, start, stop, value):
        return [{"hole_id": hole, "element": "Ag", "from_m": a, "to_m": a + 4.0, "value": value,
                 "reliability": 0.7, "source": "core pXRF", "censored": 0.0,
                 "censored_bound": 0.0} for a in np.arange(start, stop, 4.0)]  # fmt: skip

    rows = (
        stretch("H1", 0, 4, 50.0)  # one high sample, the rest of the hole unmeasured
        + stretch("H2", 0, 8, 1.0) + stretch("H2", 20, 28, 1.0)  # two barren 8 m runs
        + stretch("H3", 0, 40, 1.0)  # judged barren throughout
        + stretch("H4", 0, 12, 50.0) + stretch("H4", 12, 40, 1.0)  # a positive
        + stretch("H5", 0, 20, 1.0) + stretch("H5", 20, 24, 50.0) + stretch("H5", 24, 36, 1.0)
    )  # fmt: skip
    composites = pd.DataFrame(rows)
    elements = {"Ag": {"threshold": 10.0, "width_log10": 0.25}}
    lengths = {"H1": 100.0, "H2": 40.0, "H3": 40.0, "H4": 40.0, "H5": 40.0}
    found = hole_outcomes(composites, elements, 0.5, minimum_intersection_m=10.0, lengths=lengths)
    assert found.outcome.to_dict() == {
        "H1": "inconclusive",
        "H2": "inconclusive",
        "H3": "supported negative",
        "H4": "mineralised",
        "H5": "supported negative",
    }
    assert found.loc["H2"].longest_measured_m == 8.0 and found.loc["H2"].longest_possible_m == 12.0
    assert found.loc["H1"].longest_possible_m == 100.0
    assert found.loc["H5"].longest_possible_m == 4.0
    assert set(found.outcome_sources) == {"core pXRF"}
    # Without a required length any unjudged stretch could hold a mineralised interval.
    plain = hole_outcomes(composites, elements, 0.5, lengths=lengths)
    assert plain.loc["H3"].outcome == "supported negative"
    assert plain.loc["H5"].outcome == "mineralised"
    assert plain.loc["H2"].outcome == "inconclusive"


# --------------------------------------------------------------------------- in the run

# Holes H3 and H4 start in the vein where it reaches the ground, about 410 m east; H1 and H2,
# 655 m east, stay above it. Listed by id they were drilled barren first.
DRILLED = {"H1": (655.0, 300.0), "H2": (655.0, 600.0), "H3": (410.0, 300.0), "H4": (410.0, 600.0)}
SATELLITE = {"reliability": 0.6, "fit_prior_count": 5, "decay_lengths_m": [100.0]}


def _blind_run(tmp_path, east, *, level=None, backtest=True, settings=None, keep=None):
    from mining_pipeline.core.drilling.hole_evidence import CLASS_COLUMNS, class_rules
    from mining_pipeline.engine.workflows import drill_holdout
    from tests.test_grade_model import _evidence
    from tests.test_satellite_source import SOURCES, _anomalous_above, _context, _shared

    # One loggable class, which the one geological model puts everywhere; no hole is logged.
    found = _evidence(DRILLED)
    if keep is not None:
        found = dataclasses.replace(found, composites=found.composites[keep(found.composites)])
    evidence = dataclasses.replace(
        found,
        classes=pd.DataFrame(columns=CLASS_COLUMNS),
        rules=class_rules([{"name": "granite"}]),
    )
    sources = {**SOURCES, "satellite": SATELLITE}
    shared = _shared(evidence, sources, satellite=_anomalous_above(east))
    ctx = _context(tmp_path, sources)
    ctx.spec["holdout"].update(
        {
            "blind_holes": list(DRILLED),
            "blind_together": True,
            "realisations": 8,
            "bin_m": 10.0,
            **({"backtest": {"shuffles": 500, **(settings or {})}} if backtest else {}),
        }
    )
    if level is not None:
        ctx.spec["targets"]["calibration"]["outcome_favour"] = level
    return ctx, drill_holdout.blind_tests(ctx, evidence, shared)


def test_a_blind_together_run_back_tests_its_holes(tmp_path):
    from mining_pipeline.products.drill_backtest_page import read_backtest

    ctx, blind = _blind_run(tmp_path / "over_the_vein", 410.0)
    out = ctx.output / "07_holdout"
    order = pd.read_csv(out / "Backtest_Order.csv")
    assert list(order.hole_id) == ["H1", "H2", "H3", "H4"]
    assert sorted(order.model_rank[order.mineralised]) == [1, 2]
    assert sorted(order.sequential_rank[order.mineralised]) == [1, 2]
    assert (order.hit_probability[order.mineralised] == 1.0).all()
    assert (order.hit_probability[~order.mineralised] == 0.0).all()
    summary = json.loads((out / "Backtest_Summary.json").read_text(encoding="utf-8"))
    assert summary["orders"]["model"]["holes_to_first"] == 1
    assert summary["orders"]["drilled"]["holes_to_first"] == 3
    assert summary["saved_against_drilled"]["model"]["holes_to_first"]["value"] == 2
    assert summary["back_tested"] == list(DRILLED) and summary["without_known_result"] == []
    assert summary["drilled_order_basis"].startswith("hole-id order")
    assert blind["summary"]["backtest"]["file"] == "Backtest_Summary.json"
    assert any(note.startswith("Back-test: Blind, the calculation's order") for note in ctx.notes)
    assert read_backtest(out) is not None
    # With the anomaly over the barren holes the calculation drills them first.
    ctx, _ = _blind_run(tmp_path / "beside_it", 655.0)
    order = pd.read_csv(ctx.output / "07_holdout" / "Backtest_Order.csv")
    assert sorted(order.model_rank[order.mineralised]) == [3, 4]


def test_a_back_test_names_the_holes_whose_barren_result_is_not_supported(tmp_path):
    # Audit VAL-01: H2 (barren, beside the vein) keeps only its first 8 m of analyses.
    def keep(composites):
        return (composites.hole_id != "H2") | (composites.to_m <= 8.0)

    settings = {"minimum_intersection_m": 10.0}
    ctx, _ = _blind_run(tmp_path / "measured", 410.0, settings=settings, keep=keep)
    out = ctx.output / "07_holdout"
    summary = json.loads((out / "Backtest_Summary.json").read_text(encoding="utf-8"))
    order = pd.read_csv(out / "Backtest_Order.csv").set_index("hole_id")
    # The method of record keeps it as barren and says the barren result is not supported.
    assert "H2" in summary["back_tested"] and summary["inconclusive"] == ["H2"]
    assert order.loc["H2", "outcome"] == "inconclusive"
    assert order.loc["H2", "longest_measured_m"] == 8.0
    assert order.loc["H1", "outcome"] == "supported negative"
    assert summary["outcome_sources"]["H1"] == "assay"
    assert any("not enough judged core" in note or "without enough judged core" in note
               for note in ctx.notes)  # fmt: skip
    # Supported negatives only: H2 leaves the orders and is named.
    ctx, _ = _blind_run(
        tmp_path / "supported", 410.0, settings={**settings, "negatives": "supported"}, keep=keep
    )
    summary = json.loads(
        (ctx.output / "07_holdout" / "Backtest_Summary.json").read_text(encoding="utf-8")
    )
    assert "H2" not in summary["back_tested"] and summary["without_known_result"] == ["H2"]


def test_a_back_test_counts_its_judged_core_and_bounds_each_order_by_its_open_results(tmp_path):
    """Audit VAL-01: the method of record keeps H2 as barren on 8 judged metres; the summary
    says how many metres an analysis decides and how far H2's open result could move each
    order's ROC-AUC, without changing any order."""

    def keep(composites):
        return (composites.hole_id != "H2") | (composites.to_m <= 8.0)

    ctx, _ = _blind_run(tmp_path, 410.0, settings={"minimum_intersection_m": 10.0}, keep=keep)
    summary = json.loads(
        (ctx.output / "07_holdout" / "Backtest_Summary.json").read_text(encoding="utf-8")
    )
    coverage = summary["coverage"]
    assert 0 < coverage["measured_m"] < coverage["drilled_m"]
    bounds = summary["outcome_bounds"]
    assert bounds["holes"] == len(summary["back_tested"]) and bounds["open"] == 1
    for order in ("model", "sequential", "drilled"):
        auc = bounds["orders"][order]["roc_auc"]
        assert auc["counted"] == summary["orders"][order]["roc_auc"]
        values = [value for value in (auc["counted"], auc["open_left_out"]) if value is not None]
        if auc["lowest"] is not None:
            assert all(auc["lowest"] - 1e-12 <= value <= auc["highest"] + 1e-12 for value in values)
    assert any("counted barren without enough judged core" in line for line in summary["sentences"])


def test_open_results_bound_an_order_by_every_way_they_could_turn_out():
    """Four holes drilled in order A, B, C, D: A and D mineralised, B open, C barren. With B
    counted barren, A is drilled before both barren holes and D before neither, 2 of 4 pairs;
    B mineralised, A and B come before C and D does not, 2 of 3; B left out, A comes before C
    and D does not, 1 of 2. Reversed, B mineralised comes after C, 1 of 3. No hole with an
    intersection may be open."""

    from mining_pipeline.core.drilling.backtest import outcome_bounds

    mineralised = np.array([True, False, False, True])
    open_results = np.array([False, True, False, False])
    found = outcome_bounds({"drilled": np.arange(4)}, mineralised, open_results)
    auc = found["orders"]["drilled"]["roc_auc"]
    assert auc["counted"] == pytest.approx(1 / 2)
    assert auc["open_left_out"] == pytest.approx(1 / 2)
    assert (auc["lowest"], auc["highest"]) == (pytest.approx(1 / 2), pytest.approx(2 / 3))
    first = found["orders"]["drilled"]["holes_to_first"]
    assert first["counted"] == first["lowest"] == first["highest"] == 1.0
    # Reversed, B set mineralised lowers the order's ROC-AUC; with no open hole the bounds meet.
    reversed_ = outcome_bounds({"drilled": np.arange(4)[::-1]}, mineralised, open_results)
    auc = reversed_["orders"]["drilled"]["roc_auc"]
    assert (auc["lowest"], auc["highest"]) == (pytest.approx(1 / 3), pytest.approx(1 / 2))
    closed = outcome_bounds({"drilled": np.arange(4)}, mineralised, np.zeros(4, bool))
    auc = closed["orders"]["drilled"]["roc_auc"]
    assert auc["counted"] == auc["lowest"] == auc["highest"] == auc["open_left_out"]
    with pytest.raises(ValueError, match="not open"):
        outcome_bounds({"drilled": np.arange(4)}, mineralised, np.array([True, 0, 0, 0], bool))


def test_the_blind_tests_score_at_the_declared_outcome_level(tmp_path):
    counts = {}
    for level in (0.5, 0.95):
        ctx, _ = _blind_run(tmp_path / str(level), 410.0, level=level, backtest=False)
        bins = pd.read_csv(ctx.output / "07_holdout" / "Blind_Test_Bins.csv")
        counts[level] = int(np.nansum(bins.observed_target))
        assert not (ctx.output / "07_holdout" / "Backtest_Summary.json").exists()
    assert 0 < counts[0.95] < counts[0.5]


def test_a_run_with_no_drilled_hole_writes_no_back_test_and_says_so(tmp_path):
    from mining_pipeline.core.drilling.hole_evidence import no_hole_evidence
    from mining_pipeline.engine.workflows import drill_holdout
    from tests.test_satellite_source import _anomalous_above, _context, _shared

    evidence = no_hole_evidence(())
    sources = {"ip": {}, "magnetics": {}, "satellite": SATELLITE}
    shared = _shared(evidence, sources, satellite=_anomalous_above(410.0))
    ctx = _context(tmp_path, sources)
    ctx.spec["holdout"].update({"blind_holes": [], "backtest": {}})
    blind = drill_holdout.blind_tests(ctx, evidence, shared)
    assert "backtest" not in blind["summary"]
    assert not list((ctx.output / "07_holdout").glob("Backtest_*"))
    assert any("no drilled hole is tested blind" in note for note in ctx.notes)


def test_a_back_test_needs_the_blind_holes_predicted_together():
    from mining_pipeline.engine.workflows.drill_backtest import check_backtest

    check_backtest({"holdout": {"blind_holes": ["A"]}})
    check_backtest({"holdout": {"blind_holes": [], "backtest": {}}})
    check_backtest({"holdout": {"blind_holes": ["A"], "blind_together": True, "backtest": {}}})
    with pytest.raises(ValueError, match="declare holdout.blind_together"):
        check_backtest({"holdout": {"blind_holes": ["A"], "backtest": {}}})
    with pytest.raises(ValueError, match=r"(?s)holdout.backtest cannot be read.*shufle"):
        check_backtest({"holdout": {"blind_holes": [], "backtest": {"shufle": 10}}})


def test_the_package_page_draws(tmp_path):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from mining_pipeline.products.drill_backtest_page import backtest_figure, read_backtest

    assert read_backtest(tmp_path) is None
    summary = _write_backtest(tmp_path)
    found = read_backtest(tmp_path)
    assert found is not None
    assert set(found.tables("Zuun")) == {"Zuun_Backtest_Order", "Zuun_Backtest_Curves"}
    figure = backtest_figure(found, "Zuun: blind back-test")
    words = " ".join(text.get_text() for axis in figure.axes for text in axis.texts)
    assert summary["sentences"][0][:60] in words.replace("\n", " ")
    assert "DH-99" in words
    left, right = figure.axes[:2]
    assert {line.get_label() for line in left.get_lines()} >= {
        "Calculation's order",
        "Re-weighted after each log",
        "Order drilled",
        "Random orders, median",
    }
    assert right.get_ylabel() == "Share of the mineralised metres found"
    figure.savefig(tmp_path / "page.png", dpi=60)
    plt.close(figure)
    assert (tmp_path / "page.png").stat().st_size > 10_000


def _write_backtest(folder):
    """A back-test's three files in ``folder``, as the run writes them; returns its summary."""

    folder.mkdir(parents=True, exist_ok=True)
    mineralised = np.r_[np.zeros(9), [12.0, 20.0, 18.0]]
    result = _run(_holes(mineralised, np.r_[np.linspace(0.05, 0.2, 9), [0.9, 0.8, 0.7]]))
    result.order.to_csv(folder / "Backtest_Order.csv", index=False)
    result.curves.to_csv(folder / "Backtest_Curves.csv", index=False)
    summary = {**result.summary, "without_known_result": ["DH-99"]}
    (folder / "Backtest_Summary.json").write_text(json.dumps(summary), encoding="utf-8")
    return summary


def test_a_drill_package_draws_the_back_test_and_files_its_tables(tmp_path):
    from mining_pipeline.engine.workflows.drill_package import execute
    from tests.test_drill_package import _synthetic_run

    spec, run = _synthetic_run(tmp_path)
    _write_backtest(run / "07_holdout")
    execute(spec, run, tmp_path / "out", area="Test", declination_date="2026-10-28", dpi=30)
    package = tmp_path / "out" / "package"
    facts = json.loads((package / "Test_Drill_Design_Package_Facts.json").read_text("utf-8"))
    pages = facts["pages"]
    # After the design table and before the plan.
    assert pages.index("Test_Backtest.png") == pages.index("Test_Plan.png") - 1
    order = pd.read_csv(package / "tables" / "Test_Backtest_Order.csv")
    assert list(order.model_rank.iloc[9:]) == [1, 2, 3]
    assert (package / "tables" / "Test_Backtest_Curves.csv").is_file()


def test_with_every_hole_hidden_the_grade_model_has_nothing_to_fit_and_every_hole_ties(tmp_path):
    # As if none had been drilled: the grade model, the only source, is fitted from no hole, so
    # the model has no target anywhere, every hole ties and the calculation's order is a
    # random one, which the summary says.
    from mining_pipeline.core.drilling.logged_holes import ClassRule
    from mining_pipeline.engine.workflows import drill_holdout
    from tests.test_grade_model import HOLES, _evidence, _holdout_case

    evidence = dataclasses.replace(
        _evidence(),
        classes=pd.DataFrame(columns=["hole_id", "from_m", "to_m", "class_index"]),
        rules=(ClassRule("granite", ("granite",)),),
    )
    ctx, shared = _holdout_case(
        tmp_path,
        evidence,
        {
            "blind_holes": list(HOLES),
            "blind_together": True,
            "realisations": 4,
            "bin_m": 20.0,
            "position_draws": 2,
            "bootstrap_draws": 50,
            "backtest": {"shuffles": 200},
        },
    )
    drill_holdout.blind_tests(ctx, evidence, shared)
    summary = json.loads((tmp_path / "07_holdout" / "Backtest_Summary.json").read_text("utf-8"))
    assert summary["back_tested"] == list(HOLES)
    assert summary["tied_holes"] == len(HOLES)
    order = pd.read_csv(tmp_path / "07_holdout" / "Backtest_Order.csv")
    assert (order.hit_probability == 0).all() and order.tied.all()
