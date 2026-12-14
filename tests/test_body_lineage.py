"""Bodies of two runs matched by the cells they occupy (``core/interpretation/body_lineage``) and
the ``runs body-lineage`` command over two sealed deposit-hypotheses runs."""

from __future__ import annotations

import csv
import json
import random
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box
from typer.testing import CliRunner

from mining_pipeline.core.interpretation import body_lineage as bl
from mining_pipeline.core.interpretation.body_stability import axial_change

CELL = 25.0
ORIGIN = (684_000.0, 5_451_000.0, 1_000.0)
MAGNETIC = "magnetic: block_GROUND_B01:SCALAR"
CHARGEABLE = "electrical: IP_3D:IP3D"


def cells(*index, origin=ORIGIN, cell=CELL) -> np.ndarray:
    """The centres of lattice cells given by whole cells (i, j, k) from ``origin``."""

    return np.array(
        [[origin[axis] + (step[axis] + 0.5) * cell for axis in range(3)] for step in index]
    )


def bar(start: int, stop: int, **kwargs) -> np.ndarray:
    """A row of cells along easting, from cell ``start`` up to ``stop``."""

    return cells(*((i, 0, 0) for i in range(start, stop)), **kwargs)


def body(key: str, centres: np.ndarray, family: str = MAGNETIC, cell: float = CELL) -> bl.Body:
    return bl.Body(key, family, centres, cell)


def only(result: bl.BodyLineage) -> bl.Lineage:
    (lineage,) = result.lineages
    return lineage


def link(result: bl.BodyLineage, before: str | None, after: str | None) -> bl.Link:
    (found,) = [item for item in result.links if (item.before, item.after) == (before, after)]
    return found


def test_identical_bodies_hold_the_same_cells():
    result = bl.match([body("r1 B-01", bar(0, 4))], [body("r2 B-01", bar(0, 4))])

    lineage = only(result)
    assert (lineage.status, lineage.before, lineage.after) == (bl.SAME, ("r1 B-01",), ("r2 B-01",))
    pair = link(result, "r1 B-01", "r2 B-01")
    assert pair.iou == pytest.approx(1.0)
    assert pair.centroid_shift_m == pytest.approx(0.0, abs=1e-9)
    assert pair.volume_ratio == pytest.approx(1.0)
    assert pair.shared_volume_m3 == pytest.approx(4 * CELL**3)
    assert pair.same_lattice


def test_renumbered_bodies_are_matched_by_their_cells_never_by_their_ids():
    before = [body("r1 B-01", bar(0, 4)), body("r1 B-02", bar(10, 12))]
    after = [body("r2 B-01", bar(10, 12)), body("r2 B-02", bar(0, 4))]

    result = bl.match(before, after)

    assert {(item.before, item.after, item.status) for item in result.links} == {
        ("r1 B-01", "r2 B-02", bl.SAME),
        ("r1 B-02", "r2 B-01", bl.SAME),
    }


def test_a_shifted_body_shares_part_of_its_cells_and_its_centroid_moves_by_the_shift():
    result = bl.match([body("r1 B-01", bar(0, 4))], [body("r2 B-01", bar(1, 5))])

    pair = link(result, "r1 B-01", "r2 B-01")
    assert pair.status == bl.SHIFTED
    assert pair.iou == pytest.approx(3 / 5)
    assert pair.centroid_shift_m == pytest.approx(CELL)
    assert pair.volume_ratio == pytest.approx(1.0)
    assert (pair.kept_share_of_before, pair.share_of_after_in_before) == pytest.approx((0.75, 0.75))


def test_a_body_inside_the_other_contracted_or_expanded():
    contracted = link(bl.match([body("a", bar(0, 4))], [body("b", bar(0, 2))]), "a", "b")
    expanded = link(bl.match([body("a", bar(0, 2))], [body("b", bar(0, 4))]), "a", "b")

    assert (contracted.status, expanded.status) == (bl.CONTRACTED, bl.EXPANDED)
    assert (contracted.iou, contracted.volume_ratio) == pytest.approx((0.5, 0.5))
    assert (expanded.iou, expanded.volume_ratio) == pytest.approx((0.5, 2.0))
    assert contracted.share_of_after_in_before == pytest.approx(1.0)
    assert contracted.centroid_shift_m == pytest.approx(CELL)


def test_one_body_split_in_two_and_two_merged_in_one():
    whole, parts = [body("r1 B-01", bar(0, 6))], [body("r2 X", bar(0, 2)), body("r2 Y", bar(4, 6))]

    split = bl.match(whole, parts)
    merged = bl.match([replace(item, key=f"r1 {item.key[3:]}") for item in parts],
                      [replace(whole[0], key="r2 B-01")])  # fmt: skip

    lineage = only(split)
    assert (lineage.status, lineage.after) == (bl.SPLIT, ("r2 X", "r2 Y"))
    assert lineage.iou == pytest.approx(4 / 6)
    assert lineage.centroid_shift_m == pytest.approx(0.0, abs=1e-9)
    assert [item.status for item in split.links] == [bl.SPLIT, bl.SPLIT]
    assert link(split, "r1 B-01", "r2 X").iou == pytest.approx(2 / 6)
    assert only(merged).status == bl.MERGED
    assert only(merged).before == ("r1 X", "r1 Y")
    assert only(merged).volume_ratio == pytest.approx(6 / 4)


def test_bodies_joined_both_ways_are_split_and_merged_and_unjoined_pairs_have_no_link():
    before = [body("r1 A", bar(0, 3)), body("r1 B", bar(4, 6))]
    after = [body("r2 X", bar(0, 2)), body("r2 Y", bar(2, 5))]

    result = bl.match(before, after)

    assert only(result).status == bl.SPLIT_AND_MERGED
    assert {(item.before, item.after) for item in result.links} == {
        ("r1 A", "r2 X"),
        ("r1 A", "r2 Y"),
        ("r1 B", "r2 Y"),
    }


def test_a_body_sharing_nothing_is_gone_or_new_and_a_touching_face_shares_nothing():
    result = bl.match([body("r1 B-01", bar(0, 2))], [body("r2 B-01", bar(2, 4))])

    assert sorted(item.status for item in result.lineages) == [bl.GONE, bl.NEW]
    gone, new = link(result, "r1 B-01", None), link(result, None, "r2 B-01")
    assert gone.before_volume_m3 == pytest.approx(2 * CELL**3)
    assert new.after_volume_m3 == pytest.approx(2 * CELL**3)
    assert gone.iou is None and new.iou is None


def test_another_family_s_body_in_the_same_ground_is_never_matched():
    result = bl.match(
        [body("r1 B-01", bar(0, 4), MAGNETIC)], [body("r2 IP3D-01", bar(0, 4), CHARGEABLE)]
    )

    assert {(item.family, item.status) for item in result.lineages} == {
        (MAGNETIC, bl.GONE),
        (CHARGEABLE, bl.NEW),
    }
    assert all(item.before is None or item.after is None for item in result.links)


def test_bodies_on_offset_lattices_share_the_exact_volume_their_cells_have_in_common():
    half = (ORIGIN[0] + CELL / 2, ORIGIN[1], ORIGIN[2])
    shifted = link(bl.match([body("a", bar(0, 1))], [body("b", bar(0, 1, origin=half))]), "a", "b")
    inside = link(bl.match([body("a", bar(0, 4))], [body("b", bar(0, 2, origin=half))]), "a", "b")

    assert (shifted.status, shifted.same_lattice) == (bl.SHIFTED, False)
    assert shifted.shared_volume_m3 == pytest.approx(CELL**3 / 2)
    assert shifted.iou == pytest.approx(1 / 3)
    assert shifted.centroid_shift_m == pytest.approx(CELL / 2)
    assert (inside.status, inside.same_lattice) == (bl.CONTRACTED, False)
    assert inside.iou == pytest.approx(0.5)


def test_the_same_ground_drawn_on_a_finer_mesh_is_the_same_volume():
    fine = cells(*((i, j, k) for i in range(8) for j in range(2) for k in range(2)), cell=CELL / 2)

    pair = link(bl.match([body("a", bar(0, 4))], [body("b", fine, cell=CELL / 2)]), "a", "b")

    assert (pair.status, pair.same_lattice) == (bl.SAME, False)
    assert pair.iou == pytest.approx(1.0)
    assert pair.volume_ratio == pytest.approx(1.0)


def test_float_rounding_of_the_recorded_centres_moves_no_cell():
    noisy = bar(0, 4) + np.array([3e-7, -2e-7, 1e-7])

    pair = link(bl.match([body("a", bar(0, 4))], [body("b", noisy)]), "a", "b")

    assert (pair.status, pair.same_lattice) == (bl.SAME, True)


def test_the_lineages_do_not_depend_on_the_order_the_bodies_are_given_in():
    before = [body(f"r1 B-{n:02d}", bar(3 * n, 3 * n + 2)) for n in range(6)]
    after = [body(f"r2 B-{n:02d}", bar(3 * n + 1, 3 * n + 3)) for n in range(6)]
    shuffled = random.Random(0)
    first = bl.match(before, after)
    again = bl.match(shuffled.sample(before, len(before)), shuffled.sample(after, len(after)))

    assert first == again


def test_bodies_of_one_run_and_family_sharing_ground_are_reported():
    result = bl.match([body("r1 B-01", bar(0, 3)), body("q1 B-01", bar(2, 4))], [])

    (overlap,) = result.overlaps
    assert (overlap.side, overlap.shared_volume_m3) == (bl.BEFORE, pytest.approx(CELL**3))


def test_a_body_with_no_family_or_cells_is_refused():
    table = pd.DataFrame({"target": ["r1 B-01"], "method": ["magnetic"], "model": [None]})
    frame = pd.DataFrame(bar(0, 2), columns=["easting", "northing", "elevation_m"])
    frame = frame.assign(target="r1 B-01", cell_m=CELL)

    with pytest.raises(ValueError, match="no method or model"):
        bl.families(table)
    with pytest.raises(ValueError, match="bodies without cells"):
        bl.bodies(frame, {"r1 B-01": MAGNETIC, "r1 B-02": MAGNETIC})
    with pytest.raises(ValueError, match="cells of no listed body"):
        bl.bodies(frame, {})
    with pytest.raises(ValueError, match="sizes"):
        bl.bodies(frame.assign(cell_m=[CELL, CELL / 2]), {"r1 B-01": MAGNETIC})


def test_rows_carry_each_body_s_sealed_dimensions_and_turn_its_bearing_as_a_line():
    result = bl.match([body("r1 B-01", bar(0, 4))], [body("r2 B-01", bar(1, 4))])
    table = {
        "body": "B-01",
        "area": "Belt",
        "area_rank": 1,
        "area_ranked": 2,
        "leading_deposit_model": "fe_zn_skarn",
        "leading_bayes_factor": 4.0,
        "evidence": "positive",
        "depth_to_top_m": 10.0,
        "depth_to_base_m": 35.0,
    }
    before = pd.DataFrame([{**table, "target": "r1 B-01", "long_axis_bearing_deg": 170.0}])
    after = pd.DataFrame([{**table, "target": "r2 B-01", "long_axis_bearing_deg": 10.0}])

    (row,) = bl.rows(result, before, after)

    assert list(row) == list(bl.ROW_COLUMNS)
    assert row["bearing_change_deg"] == pytest.approx(20.0)
    assert (row["before_area_rank"], row["after_leading_deposit_model"]) == (1, "fe_zn_skarn")
    assert row["before_volume_m3"] == 4 * CELL**3 and row["status"] == bl.CONTRACTED
    assert axial_change(None, 10.0) is None
    assert axial_change(0.0, 90.0) == pytest.approx(90.0)


# ---- the command over sealed runs -------------------------------------------------------------
HYPOTHESES = "interpretation.deposit-hypotheses"
PRIORS = {"porphyry_cu_mo": 0.25, "cu_au_skarn": 0.25, "barren_lithology": 0.5}


def _targets(bodies: dict[str, np.ndarray]):
    area = box(ORIGIN[0] - 100, ORIGIN[1] - 100, ORIGIN[0] + 500, ORIGIN[1] + 200)
    found = [("area", "Belt", "Belt", area, 0.0, 200.0, {"magnetic": ["direct"]})]
    for name, centres in bodies.items():
        low, high = centres.min(axis=0) - CELL / 2, centres.max(axis=0) + CELL / 2
        footprint = box(low[0], low[1], high[0], high[1])
        found.append(("body", name, "Belt", footprint, 10.0, 60.0, {"magnetic": ["direct"]}))
    return found


def _sealed(project, monkeypatch, run_id: str, bodies: dict[str, tuple[np.ndarray, str]],
            *, workflow: str = HYPOTHESES, keep_cells: bool = True,
            fails: bool = False) -> Path:  # fmt: skip
    """A run of ``workflow`` whose phase holds a deposit-hypotheses package of ``bodies`` (by
    name: cell centres and family), written by the package's own writer: sealed, or, where it
    ``fails`` its QA/QC, finished with an error and its phase unsealed."""

    from mining_pipeline.core.qaqc import Decision
    from mining_pipeline.engine.run_context import PhaseResult
    from mining_pipeline.engine.workflows import operations
    from tests.helpers import deposit_runs
    from tests.helpers.runs import (
        LITERAL_OPERATION,
        LITERAL_WORKFLOW,
        literal_operation,
        passing_report,
    )

    _config, _register, work = project

    def write(operation, ctx):
        folder = ctx.phase_dir(operation.id) / "scientific"
        deposit_runs.hypotheses_run(
            folder,
            deposit_runs.licence(work, PRIORS),
            _targets({name: centres for name, (centres, _) in bodies.items()}),
            cells={name: (centres, CELL) for name, (centres, _) in bodies.items()},
            models={name: tuple(family.split(": ")) for name, (_, family) in bodies.items()},
        )
        if not keep_cells:
            next((folder / "package").glob("*_Body_Cells.parquet")).unlink()
        return PhaseResult(operation.id, outputs=sorted(folder.rglob("*.*")))

    def judged(operation, _ctx):
        report = passing_report(operation)
        if fails:
            report.add("Known failure", "A blocking item.", decision=Decision.FAIL)
        return report

    spec = literal_operation(monkeypatch, work, write, qaqc=judged, name=f"spec-{run_id}")
    registered = operations.operation_spec
    declared = replace(LITERAL_OPERATION, id=workflow)
    monkeypatch.setattr(
        operations,
        "operation_spec",
        lambda name: declared if name in (workflow, LITERAL_WORKFLOW) else registered(name),
    )
    from mining_pipeline.pipeline import load_project, run_pipeline

    with monkeypatch.context() as patch:
        patch.setenv("MINING_PIPELINE_WORK_ROOT", str(work / "root"))
        config, register = load_project(work / "config" / "areas" / "buduunkhad.json")
        manifest = run_pipeline(config, register, workflow=workflow, spec=spec, run_id=run_id)
        folder = config.runs_root / run_id
    assert bool(manifest.error) == fails, manifest.error
    return folder


def _lineage(*arguments: str):
    from mining_pipeline.cli import app

    return CliRunner().invoke(app, ["runs", "body-lineage", *arguments])


def test_the_command_matches_two_sealed_runs_bodies_by_their_cells(project, monkeypatch, tmp_path):
    before = _sealed(project, monkeypatch, "hyp-r1", {
        "mag-r1 S-01": (bar(0, 4), MAGNETIC),
        "mag-r1 S-02": (bar(10, 12), MAGNETIC),
        "ip-r1 IP3D-01": (bar(0, 4), CHARGEABLE),
    })  # fmt: skip
    after = _sealed(project, monkeypatch, "hyp-r2", {
        "mag-r2 S-01": (bar(20, 22), MAGNETIC),
        "mag-r2 S-02": (bar(1, 5), MAGNETIC),
        "ip-r2 IP3D-01": (bar(0, 4), CHARGEABLE),
    })  # fmt: skip
    output = tmp_path / "lineage"

    result = _lineage(str(before), str(after), "--out", str(output))

    assert result.exit_code == 1, result.output
    with (output / "body_lineage.csv").open(encoding="utf-8", newline="") as handle:
        table = {(row["before"], row["after"]): row for row in csv.DictReader(handle)}
    assert {key: row["status"] for key, row in table.items()} == {
        ("ip-r1 IP3D-01", "ip-r2 IP3D-01"): bl.SAME,
        ("mag-r1 S-01", "mag-r2 S-02"): bl.SHIFTED,
        ("mag-r1 S-02", ""): bl.GONE,
        ("", "mag-r2 S-01"): bl.NEW,
    }
    shifted = table[("mag-r1 S-01", "mag-r2 S-02")]
    assert float(shifted["iou"]) == pytest.approx(0.6)
    assert float(shifted["centroid_shift_m"]) == pytest.approx(CELL)
    assert shifted["before_depth_to_top_m"] and shifted["after_leading_deposit_model"]
    record = json.loads((output / "body_lineage.json").read_text(encoding="utf-8"))
    assert record["runs"]["before"]["run_id"] == "hyp-r1"
    assert record["counts"][bl.SAME] == {"lineages": 1, "before": 1, "after": 1}
    summary = (output / "body_lineage.md").read_text(encoding="utf-8")
    assert bl.MATCH_STATEMENT in summary
    assert "| L001 |" in summary

    same = _lineage(str(after), str(_sealed(project, monkeypatch, "hyp-r3", {
        "mag-r3 S-09": (bar(20, 22), MAGNETIC),
        "mag-r3 S-08": (bar(1, 5), MAGNETIC),
        "ip-r3 IP3D-01": (bar(0, 4), CHARGEABLE),
    })), "--out", str(tmp_path / "same"))  # fmt: skip
    assert same.exit_code == 0, same.output


def test_the_command_refuses_what_it_cannot_match(project, monkeypatch, tmp_path):
    run = _sealed(project, monkeypatch, "hyp-r1", {"mag-r1 S-01": (bar(0, 4), MAGNETIC)})
    other = _sealed(project, monkeypatch, "other-r1", {"mag-r1 S-01": (bar(0, 4), MAGNETIC)},
                    workflow="test.other")  # fmt: skip
    old = _sealed(project, monkeypatch, "hyp-old-r1", {"mag-r1 S-01": (bar(0, 4), MAGNETIC)},
                  keep_cells=False)  # fmt: skip

    failed = _sealed(project, monkeypatch, "hyp-failed-r1", {"mag-r1 S-01": (bar(0, 4), MAGNETIC)},
                     fails=True)  # fmt: skip

    for arguments, reason in (
        ((run, other, tmp_path / "a"), "not a interpretation.deposit-hypotheses run"),
        ((failed, run, tmp_path / "f"), "did not finish with every phase sealed"),
        ((run, old, tmp_path / "b"), "recorded no body cells"),
        ((run, run, tmp_path / "c"), "compared with itself"),
        ((run, tmp_path, tmp_path / "d"), "is not a run folder"),
        ((run, old.parent / "hyp-r9", tmp_path / "e"), "is not a run folder"),
    ):
        result = _lineage(str(arguments[0]), str(arguments[1]), "--out", str(arguments[2]))
        assert result.exit_code == 2, (arguments, result.output)
        assert reason in result.output
    inside = _lineage(str(run), str(_sealed(project, monkeypatch, "hyp-r2", {
        "mag-r2 S-01": (bar(0, 4), MAGNETIC)})), "--out", str(run / "report"))  # fmt: skip
    assert inside.exit_code == 2 and "a run is never written to" in inside.output
    assert not (run / "report").exists()
