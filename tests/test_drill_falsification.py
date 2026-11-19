"""In the run: the target model tested against the null on the held-out holes, the decision
outputs repeating the verdict, and the back-test's plan designed hidden from the holes."""

from __future__ import annotations

import dataclasses
import json

import numpy as np
import pandas as pd
import pytest

#: Holes H3 and H4 start in the vein where it reaches the ground, about 410 m east; H1 and H2,
#: 655 m east, stay above it (``test_drill_backtest``).
DRILLED = {"H1": (655.0, 300.0), "H2": (655.0, 600.0), "H3": (410.0, 300.0), "H4": (410.0, 600.0)}
#: A satellite anomaly whose declared trust is not refitted on the holes, so its target stands
#: where the anomaly is whatever the holes found.
DECLARED = {"reliability": 0.6, "decay_lengths_m": [100.0]}


def _run(tmp_path, east, *, satellite=DECLARED, designs=False, backtest=False):
    """A calculation's hold-out over the four holes, the satellite anomaly above ``east``."""

    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.core.drilling.hole_evidence import CLASS_COLUMNS, class_rules
    from mining_pipeline.engine.workflows import drill_holdout
    from tests.test_grade_model import GRID, GROUND, _evidence
    from tests.test_satellite_source import SOURCES, _anomalous_above, _context, _shared

    evidence = dataclasses.replace(
        _evidence(DRILLED),
        classes=pd.DataFrame(columns=CLASS_COLUMNS),
        rules=class_rules([{"name": "granite"}]),
    )
    sources = {**SOURCES, "satellite": satellite}
    shared = _shared(evidence, sources, satellite=_anomalous_above(east))
    ctx = _context(tmp_path, sources)
    ctx.spec["holdout"].update(
        {
            "blind_holes": list(DRILLED),
            "blind_together": True,
            "realisations": 8,
            "bin_m": 10.0,
            **({"backtest": {"shuffles": 200}} if backtest else {}),
        }
    )
    if designs:
        rigs = {"rigs": [{"name": "C1300", "capacities_m": {"HQ": 800}, "wireline_rope_m": 1200}]}
        (tmp_path / "rigs.json").write_text(json.dumps(rigs), encoding="utf-8")
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            geometry=[box(300, 200, 700, 800)], crs="EPSG:32649"
        ).to_file(tmp_path / "boundary.gpkg")
        ctx.spec.update(
            {
                "epsg": 32649,
                "equipment": "rigs.json",
                "boundary": "boundary.gpkg",
                "geophysics": {},
                "designs": {
                    "minimum_target_depth_m": 0.0,
                    "designs_per_region": 12,
                    "search": {
                        "collar_spacing_m": 50.0,
                        "azimuth_step_deg": 90.0,
                        "inclinations_deg": [60, 90],
                        "screen_paths": 30,
                        "minimum_length_m": 60.0,
                        "maximum_length_m": 200.0,
                        "minimum_target_m": 5.0,
                        "information_samples": 64,
                        "information_weights": [0.0, 1.0],
                        "length_weights": [1.0],
                        "deviation_draws": 8,
                    },
                },
            }
        )
        ctx.extent = box(300, 200, 700, 800)
        ctx.ground = np.full(GRID.shape[:2], GROUND)
    blind = drill_holdout.blind_tests(ctx, evidence, shared)
    historical = drill_holdout.historical_holdout(
        ctx, evidence, shared, out=ctx.stage("07_holdout")
    )
    return ctx, evidence, shared, blind, historical


@pytest.mark.parametrize(
    "east,verdict,supported",
    [(410.0, "beats the null", True), (655.0, "falsified", False)],
    ids=["over-the-vein", "over-the-barren-holes"],
)
def test_the_run_tests_its_target_model_against_the_null(tmp_path, east, verdict, supported):
    from mining_pipeline.engine.workflows.drill_falsification import FILE, target_model_test

    ctx, evidence, _, blind, historical = _run(tmp_path, east)
    # Every hole is held out on its own and blind; the folds, which know every other hole as
    # the run's model does, are read.
    assert [hole.hole_id for hole in historical["held_out"]] == list(DRILLED)
    assert {hole.test for hole in blind["held_out"]} == {"blind"}
    ctx.notes.append("An earlier note.")
    tested = target_model_test(ctx, evidence, blind, historical)
    summary = tested["summary"]
    assert summary["verdict"] == verdict
    assert summary["holes"] == 4 and summary["tests"] == {"left out": 4}
    out = ctx.output / "07_holdout"
    table = pd.read_csv(out / "Target_Model_Test.csv")
    assert table.hole_id.tolist() == list(DRILLED)
    assert table.log_bayes_factor.sum() == pytest.approx(summary["log_bayes_factor"])
    written = json.loads((out / "Target_Model_Test.json").read_text(encoding="utf-8"))
    assert written["verdict"] == verdict and "Mern et al." in written["null"]
    assert ctx.target_test == {
        "verdict": verdict,
        "targets_supported": supported,
        "sentence": summary["sentence"],
        "file": FILE,
    }
    note = f"Target model against the null: {summary['sentence']}"
    # A falsified model is said first.
    assert (ctx.notes[0] == note) is (verdict == "falsified")
    assert note in ctx.notes


def test_a_target_the_holes_refit_to_nothing_is_not_distinguished_from_the_null(tmp_path):
    from mining_pipeline.engine.workflows.drill_falsification import target_model_test
    from tests.test_satellite_source import SATELLITE

    # Refitted in every fold, the anomaly over the barren holes commits nothing, so the folds
    # put no target anywhere and read every interval as the null does.
    ctx, evidence, _, blind, historical = _run(tmp_path, 655.0, satellite=SATELLITE)
    summary = target_model_test(ctx, evidence, blind, historical)["summary"]
    assert summary["verdict"] == "not distinguished from the null"
    assert summary["log_bayes_factor"] == pytest.approx(0.0, abs=1e-6)


def test_the_designs_and_the_plans_say_whether_the_drilling_supports_their_targets(tmp_path):
    from mining_pipeline.engine.workflows import drill_targeting
    from mining_pipeline.engine.workflows.drill_falsification import target_model_test

    ctx, evidence, shared, blind, historical = _run(tmp_path, 655.0, designs=True)
    target_model_test(ctx, evidence, blind, historical)
    targets = drill_targeting.target_model(ctx, evidence, shared, rng=np.random.default_rng(5))
    designs = drill_targeting.design_programme(ctx, evidence, targets)
    out = ctx.output / "06_designs"
    summary = json.loads((out / "Designs_Summary.json").read_text(encoding="utf-8"))
    assert summary["target_model_test"]["verdict"] == "falsified"
    assert summary["target_model_test"]["targets_supported"] is False
    assert len(designs["programme"])
    programme = pd.read_csv(out / "Drill_Programme.csv")
    assert (programme.target_model_verdict == "falsified").all()
    assert not programme.targets_supported.any()


def test_the_back_test_counts_the_holes_its_own_plan_needs_to_find_what_the_drilling_found(
    tmp_path,
):
    ctx, *_ = _run(tmp_path, 410.0, designs=True, backtest=True)
    out = ctx.output / "07_holdout"
    summary = json.loads((out / "Backtest_Summary.json").read_text(encoding="utf-8"))
    plan = summary["plan"]
    # Designed hidden from all four holes, from the blind model, to as many holes as drilled.
    assert plan["hidden"] == sorted(DRILLED)
    assert (ctx.output / "06_designs_blind" / "Drill_Programme.csv").is_file()
    blind_designs = json.loads(
        (ctx.output / "06_designs_blind" / "Designs_Summary.json").read_text(encoding="utf-8")
    )
    assert blind_designs["target_model_test"] is None
    assert 0 < plan["plan_holes"] <= 4 and plan["drilled_holes"] == 4
    assert plan["draws"] == 8 and plan["reach_cells"] == 1
    # The drilling found the vein in H3 and H4, the third and fourth holes drilled.
    assert plan["intersections"] == 2
    assert plan["marks"]["first"]["drilled_holes"] == 3
    assert plan["marks"]["all"]["drilled_holes"] == 4
    for mark in plan["marks"].values():
        assert 0.0 <= mark["share_of_draws_reached"] <= 1.0
    holes = pd.read_csv(out / "Backtest_Plan.csv")
    assert len(holes) == plan["plan_holes"] and holes.plan_rank.tolist() == list(
        range(1, len(holes) + 1)
    )
    intersections = pd.read_csv(out / "Backtest_Plan_Intersections.csv")
    assert sorted(intersections.hole_id) == ["H3", "H4"]
    assert any("own plan of" in sentence for sentence in summary["sentences"])
    assert any("own plan of" in note for note in ctx.notes)
    # The plan reads the blind model's target volumes, decided over the run's own count of
    # realisations, not the hold-out's eight.
    blind_targets = json.loads(
        (ctx.output / "05_targets_blind" / "Target_Summary.json").read_text(encoding="utf-8")
    )
    assert blind_targets["realisations"] > 8


def _falsified(folder):
    """A falsified test as a run writes it in ``folder`` (its ``07_holdout``)."""

    from mining_pipeline.core.drilling.target_test import HeldOutHole, score_against_null
    from tests.test_target_test import SEARCH, _holes

    holes: list[HeldOutHole] = _holes("on barren ground")
    found = score_against_null(
        holes,
        SEARCH,
        order=[hole.hole_id for hole in holes],
        order_basis="hole-id order",
        bootstrap_draws=100,
        seed=1,
    )
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "Target_Model_Test.json").write_text(json.dumps(found.summary), encoding="utf-8")
    return found.summary


def test_a_drill_package_opens_with_targets_the_drilling_does_not_support(tmp_path):
    from mining_pipeline.engine.workflows.drill_package import execute
    from mining_pipeline.products.drill_model_test import read_target_test, summary_lines
    from tests.test_drill_package import _synthetic_run

    spec, run = _synthetic_run(tmp_path)
    summary = _falsified(run / "07_holdout")
    execute(spec, run, tmp_path / "out", area="Test", declination_date="2026-10-28", dpi=30)
    package = tmp_path / "out" / "package"
    facts = json.loads((package / "Test_Drill_Design_Package_Facts.json").read_text("utf-8"))
    tested = facts["target_model_test"]
    assert tested["verdict"] == "falsified" and tested["targets_supported"] is False
    assert tested["sentence"] == summary["sentence"]
    table = pd.read_csv(package / "tables" / "Test_Design_Table.csv")
    assert (table.target_model_verdict == "falsified").all()
    assert not table.targets_supported.any()
    lines = summary_lines(read_target_test(run / "07_holdout"), lambda text: [text])
    assert lines[1] == "TARGETS NOT SUPPORTED BY THE DRILLING"


def test_the_hole_values_repeat_what_the_drilling_says_of_the_target_model(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute
    from tests.test_hole_value import _inputs

    spec, inputs = _inputs(tmp_path)
    summary = _falsified(inputs["drill_run"] / "07_holdout")
    execute(spec, tmp_path / "out", **inputs)
    facts = json.loads((tmp_path / "out" / "Hole_Value_Facts.json").read_text("utf-8"))
    assert facts["target_model_test"]["targets_supported"] is False
    written = (tmp_path / "out" / "Hole_Value_Summary.md").read_text("utf-8")
    assert f"**{summary['sentence']}**" in written.splitlines()[2]
