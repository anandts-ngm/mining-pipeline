"""Each evidence source's own evidence at the scored intervals, and its skill alone."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.source_skill import source_evidence, source_skill
from mining_pipeline.core.interpretation.target_model import (
    ActiveCells,
    SourceModel,
    SourceReading,
)
from tests.test_target_model import GRID, _build


def test_a_source_s_mass_is_what_the_realisations_took_from_it_at_the_draws():
    below = np.arange(GRID.count) % 4 > 0
    model, every = _build(below, count=7)
    active = ActiveCells.where(below)
    ip = every[1]
    # Three draws for each of four intervals: all in one combined cell; one in it and two
    # outside the grid; one in a cell above ground and two in combined ones; none in the grid.
    cell, above, other = 5, 4, 6
    cells = np.array([[cell, cell, above, -1], [cell, -1, cell, -1], [cell, -1, other, -1]])
    found = source_evidence(model, [ip], cells, outside_commits_nothing=False)
    assert list(found.columns) == ["ip_target_mass_median", "ip_target_mass_mean"]
    # The mean over the realisations is the realisations' own mean mass at the cell.
    assert found.ip_target_mass_mean[0] == pytest.approx(model.source_target_mean["ip"][cell])
    each = np.array(
        [ip.compact(int(option), active)[0][np.searchsorted(active.index, cell)]
         for option in model.draws["ip"]]
    )  # fmt: skip
    assert found.ip_target_mass_median[0] == pytest.approx(np.median(each))
    # Only the draw inside the grid counts in the hold-out; a cell above ground commits nothing.
    assert found.ip_target_mass_mean[1] == pytest.approx(each.mean())
    on = model.source_target_mean["ip"]
    assert found.ip_target_mass_mean[2] == pytest.approx((on[cell] + on[other]) / 3)
    assert np.isnan(found.ip_target_mass_mean[3])
    # Blind, every draw counts and one outside the grid commits nothing.
    blind = source_evidence(model, [ip], cells, outside_commits_nothing=True)
    assert blind.ip_target_mass_mean[1] == pytest.approx(each.mean() / 3)
    assert blind.ip_target_mass_mean[3] == 0.0


def test_a_reading_is_averaged_over_the_realisations_whose_option_reads_there():
    below = np.ones(GRID.count, bool)
    model, every = _build(below, count=8)
    magnetics = every[2]
    # Option k reads k + 1 everywhere, except that the last option reads nothing.
    options = len(magnetics.options)
    reads = [lambda cells, k=k: np.full(np.shape(cells), k + 1.0) for k in range(options - 1)]
    read = SourceModel(
        magnetics.name,
        magnetics.options,
        magnetics.option_weights,
        magnetics.option_labels,
        reading=SourceReading("value", "higher", (*reads, None)),
    )
    found = source_evidence(model, [read], np.array([[3], [7]]), outside_commits_nothing=False)
    drawn = model.draws["magnetics"]
    reading = drawn[drawn < options - 1] + 1.0
    assert found.magnetics_reading[0] == pytest.approx(reading.mean())


def test_a_source_ranked_alone_by_the_hold_out_s_measure():
    from mining_pipeline.core.drilling.validation import holdout_metrics

    table = pd.DataFrame(
        {
            "hole_id": ["A", "A", "B", "B", "C"],
            "ip_target_mass_mean": [0.4, 0.0, 0.3, 0.1, np.nan],
            "ip_target_mass_median": [0.4, 0.0, 0.3, 0.1, np.nan],
            "structure_target_mass_mean": [0.0, 0.0, 0.0, 0.2, 0.0],
            "structure_target_mass_median": [0.0, 0.0, 0.0, 0.2, 0.0],
            "structure_reading": [5.0, 50.0, 20.0, 1.0, np.nan],
        }
    )
    mineralised = np.array([True, False, True, False, False])
    readings = {
        "ip": None,
        "structure": SourceReading("distance", "lower", (None,)),
        "satellite": None,
    }
    skill = source_skill(table, mineralised, table.hole_id, readings, draws=40, seed=3)
    rows = skill.table.set_index("source")
    # A source no model of the test held has no row.
    assert list(rows.index) == ["ip", "structure"]
    expected = holdout_metrics(
        table.ip_target_mass_mean, mineralised, table.hole_id, draws=40, seed=3
    )
    assert rows.loc["ip", "target_mass_roc_auc_pooled"] == expected["roc_auc_pooled"] == 1.0
    interval = ["target_mass_roc_auc_pooled_low", "target_mass_roc_auc_pooled_high"]
    assert [rows.at["ip", column] for column in interval] == expected["roc_auc_pooled_interval"]
    assert rows.loc["ip", "intervals"] == 4 and rows.loc["ip", "intervals_with_evidence"] == 3
    assert pd.isna(rows.loc["ip", "reading"])
    # The structure's mass sits on a barren interval, the rest tying at none; its distances
    # rank nearer first.
    assert rows.loc["structure", "target_mass_roc_auc_pooled"] == pytest.approx(1 / 3)
    assert rows.loc["structure", "mineralised_with_evidence"] == 0
    assert rows.loc["structure", "reading_ranks_first"] == "lower"
    assert rows.loc["structure", "reading_roc_auc_pooled"] == pytest.approx(0.5)
    assert rows.loc["structure", "reading_roc_auc_within_hole"] == pytest.approx(0.5)
    assert rows.loc["structure", "intervals_with_reading"] == 4
    assert skill.summary["bootstrap_seed"] == 3 and skill.summary["confidence"] == 0.9


def test_the_hold_outs_rank_the_satellite_source_alone_where_it_lies(tmp_path):
    """The satellite source of the four holes, over the vein that holes A and B start in and
    beside it: its mass and reading rank the mineralised intervals first only over the vein."""

    from mining_pipeline.engine.workflows import drill_holdout
    from tests.test_grade_model import _evidence
    from tests.test_satellite_source import (
        DRILLED,
        SATELLITE,
        SOURCES,
        _anomalous_above,
        _context,
        _shared,
    )

    evidence = _evidence(DRILLED)
    sources = {**SOURCES, "satellite": SATELLITE}
    found = {}
    for name, east in (("over", 410.0), ("beside", 655.0)):
        shared = _shared(evidence, sources, satellite=_anomalous_above(east))
        ctx = _context(tmp_path / name, sources)
        holdout = drill_holdout.historical_holdout(
            ctx, evidence, shared, out=ctx.stage("07_holdout")
        )
        table = holdout["table"]
        assert {"satellite_target_mass_median", "satellite_reading"} <= set(table.columns)
        geology, record = holdout["summary"]["source_skill"]["sources"]
        assert geology["source"] == "geology" and geology["reading"] is None
        assert record["source"] == "satellite"
        assert record["intervals"] == int(table.belief_without_hole.notna().sum())
        written = pd.read_csv(ctx.output / "07_holdout" / "Historical_Holdout_Source_Skill.csv")
        assert list(written.source) == ["geology", "satellite"]
        assert written.target_mass_roc_auc_pooled[1] == pytest.approx(
            record["target_mass"]["roc_auc_pooled"]
        )
        found[name] = record
    assert found["over"]["target_mass"]["roc_auc_pooled"] > 0.5
    assert found["over"]["reading"]["roc_auc_pooled"] > 0.5
    assert found["beside"]["reading"]["roc_auc_pooled"] < 0.5
    assert found["over"]["reading"]["description"].startswith("the share of the assemblage")


def test_the_blind_tests_rank_each_source_alone_on_their_measured_bins(tmp_path):
    from tests.test_drill_backtest import _blind_run

    ctx, blind = _blind_run(tmp_path, 410.0, backtest=False)
    out = ctx.output / "07_holdout"
    bins = pd.read_csv(out / "Blind_Test_Bins.csv")
    assert {"satellite_target_mass_mean", "satellite_target_mass_median"} <= set(bins.columns)
    assert {"geology_target_mass_mean", "satellite_reading"} <= set(bins.columns)
    summary = json.loads((out / "Blind_Test_Summary.json").read_text("utf-8"))
    skill = summary["source_skill"]
    assert skill["file"] == "Blind_Test_Source_Skill.csv"
    assert skill == json.loads(json.dumps(blind["summary"]["source_skill"]))
    by_source = {record["source"]: record for record in skill["sources"]}
    measured = int(np.isfinite(bins.observed_target).sum())
    assert by_source["satellite"]["intervals"] == measured
    # Over the vein the anomaly lies above the mineralised holes; the geology commits nothing.
    assert by_source["satellite"]["reading"]["roc_auc_pooled"] > 0.5
    assert by_source["geology"]["target_mass"]["intervals_with_evidence"] == 0
    assert by_source["geology"]["reading"] is None
    table = pd.read_csv(out / "Blind_Test_Source_Skill.csv")
    assert list(table.source) == list(by_source)
