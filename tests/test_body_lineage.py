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
from tests.helpers.deposit_runs import EPSG as RUN_EPSG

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


def _cube_overlap(first: np.ndarray, second: np.ndarray, cell: float, other: float) -> float:
    """The volume the cubes of two cell sets have in common, cube by cube: an oracle that knows
    nothing of pieces or keys, exact where the cubes of each set do not overlap each other."""

    low = np.maximum(first[:, None, :] - cell / 2, second[None, :, :] - other / 2)
    high = np.minimum(first[:, None, :] + cell / 2, second[None, :, :] + other / 2)
    return float(np.prod(np.clip(high - low, 0.0, None), axis=2).sum())


def _measures(item) -> tuple:
    return (
        item.status,
        item.before_volume_m3,
        item.after_volume_m3,
        item.shared_volume_m3,
        item.iou,
        item.volume_ratio,
        item.centroid_shift_m,
    )


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ([bar(0, 4)], [bar(1, 5)]),
        ([bar(0, 2)], [bar(0, 1)]),
        ([bar(0, 2)], [bar(0, 4)]),
        ([bar(0, 6)], [bar(0, 2), bar(4, 6)]),
        ([bar(0, 2), bar(4, 6)], [bar(0, 6)]),
    ],
    ids=["shifted", "contracted", "expanded", "split", "merged"],
)
def test_a_key_both_runs_use_names_two_bodies_never_one(before, after):
    """GEO-09: a run's body key is its source run and body id, which two interpretations of one
    source run both carry; the before body's cells must not be read as the after body's."""

    def named(prefix: str, sets) -> list[bl.Body]:
        return [body(f"{prefix} B-{n:02d}", centres) for n, centres in enumerate(sets)]

    reused = bl.match(named("src", before), named("src", after))
    relabelled = bl.match(named("src", before), named("later", after))

    assert [_measures(item) for item in reused.lineages] == [
        _measures(item) for item in relabelled.lineages
    ]
    assert [_measures(item) for item in reused.links] == [
        _measures(item) for item in relabelled.links
    ]
    for item in reused.links:
        old = next(c for n, c in enumerate(before) if item.before == f"src B-{n:02d}")
        new = next(c for n, c in enumerate(after) if item.after == f"src B-{n:02d}")
        assert item.before_volume_m3 == pytest.approx(len(old) * CELL**3)
        assert item.after_volume_m3 == pytest.approx(len(new) * CELL**3)
        assert item.shared_volume_m3 == pytest.approx(_cube_overlap(old, new, CELL, CELL))


def test_a_contracted_body_keeping_its_key_is_not_read_as_the_same_cells():
    result = bl.match([body("src B-01", bar(0, 2))], [body("src B-01", bar(0, 1))])

    pair = link(result, "src B-01", "src B-01")
    assert pair.status == bl.CONTRACTED
    assert (pair.before_volume_m3, pair.after_volume_m3) == (2 * CELL**3, CELL**3)
    assert pair.iou == pytest.approx(0.5)
    assert pair.centroid_shift_m == pytest.approx(CELL / 2)


def test_one_body_given_as_both_runs_is_the_same_cells_not_gone_and_new():
    one = body("src B-01", bar(0, 3))

    result = bl.match([one], [one])

    assert only(result).status == bl.SAME
    assert link(result, "src B-01", "src B-01").iou == pytest.approx(1.0)
    assert result.overlaps == ()


def test_exchanging_the_runs_mirrors_every_measure():
    before = [body("r1 A", bar(0, 3)), body("r1 B", bar(6, 8))]
    after = [body("r2 X", bar(1, 2)), body("r2 Y", bar(5, 10))]

    forward, backward = bl.match(before, after), bl.match(after, before)

    mirror = {bl.CONTRACTED: bl.EXPANDED, bl.EXPANDED: bl.CONTRACTED, bl.NEW: bl.GONE,
              bl.GONE: bl.NEW}  # fmt: skip
    for item in forward.links:
        (other,) = [x for x in backward.links if (x.before, x.after) == (item.after, item.before)]
        assert other.status == mirror.get(item.status, item.status)
        if item.iou is not None and item.volume_ratio is not None:
            assert other.iou == pytest.approx(item.iou)
            assert other.volume_ratio == pytest.approx(1 / item.volume_ratio)
            assert other.shared_volume_m3 == pytest.approx(item.shared_volume_m3)
            assert other.centroid_shift_m == pytest.approx(item.centroid_shift_m)


def test_every_link_and_lineage_agrees_with_cube_by_cube_overlap_on_offset_lattices():
    """An offset lattice of the size of Khargant's IP3D-07 (23 cells before, 10 after, the
    after lattice 23 m off): every measure must equal the oracle's, whatever the keys."""

    rng = np.random.default_rng(7)
    offset = (ORIGIN[0] + 23.0, ORIGIN[1] + 11.0, ORIGIN[2] - 7.0)
    grid = [(i, j, k) for i in range(5) for j in range(4) for k in range(3)]
    old = cells(*[grid[n] for n in rng.choice(len(grid), 23, replace=False)])
    new = cells(*[grid[n] for n in rng.choice(len(grid), 10, replace=False)], origin=offset)

    for after_key in ("src IP3D-07", "later IP3D-07"):
        result = bl.match([body("src IP3D-07", old)], [body(after_key, new)])
        (pair,) = [item for item in result.links if item.before and item.after]
        shared = _cube_overlap(old, new, CELL, CELL)
        assert pair.before_volume_m3 == pytest.approx(23 * CELL**3)
        assert pair.after_volume_m3 == pytest.approx(10 * CELL**3)
        assert pair.shared_volume_m3 == pytest.approx(shared)
        assert pair.iou == pytest.approx(shared / ((23 + 10) * CELL**3 - shared))
        assert pair.same_lattice is False


def test_a_body_of_unequal_cell_sizes_is_refused_whatever_its_row_order():
    """GEO-11: sizes a millimetre apart once took the first row's size for the whole body."""

    frame = pd.DataFrame(
        {"target": ["B", "B"], "easting": [0.0, 1.0], "northing": [0.0, 0.0],
         "elevation_m": [0.0, 0.0], "cell_m": [1.0, 1.0008]}
    )  # fmt: skip

    for order in (frame, frame.iloc[::-1]):
        with pytest.raises(ValueError, match="sizes"):
            bl.bodies(order, {"B": MAGNETIC})


def test_whether_two_bodies_share_a_lattice_does_not_depend_on_which_cell_comes_first():
    lattice = bar(0, 3)
    off_grid = np.vstack([lattice, cells((5, 0, 0), origin=(ORIGIN[0] + 9.0, *ORIGIN[1:]))])
    reference = body("r1 A", bar(0, 2))

    first = body("r2 A", off_grid).on_lattice_of(reference)
    reversed_ = body("r2 A", off_grid[::-1]).on_lattice_of(reference)

    assert first is reversed_ is False
    assert body("r2 A", lattice[::-1]).on_lattice_of(reference) is True


def test_two_runs_bodies_are_compared_only_in_one_recorded_frame():
    """GEO-10: overlap in metres is ground only in a common frame, so the frames are checked
    before any cell is."""

    run = {"project": "Nergui Undur", "epsg": 32649}

    frame = bl.common_frame(run, dict(run))
    assert (frame["project"], frame["epsg"]) == ("Nergui Undur", 32649)
    assert frame["vertical_reference"] is None and "not recorded" in frame["vertical_basis"]
    datum = {"vertical_reference": "EGM2008"}
    assert bl.common_frame({**run, **datum}, {**run, **datum})["vertical_reference"] == "EGM2008"
    for other, reason in (
        ({**run, "epsg": 32647}, "coordinate systems differ"),
        ({**run, "project": "Nudengiin Khar"}, "projects differ"),
        ({"project": "Nergui Undur"}, "records no coordinate system"),
        ({"epsg": 32649}, "records no project"),
    ):
        with pytest.raises(ValueError, match=reason):
            bl.common_frame(run, other)
        with pytest.raises(ValueError, match=reason):
            bl.common_frame(other, run)
    geographic = {**run, "epsg": 4326}
    with pytest.raises(ValueError, match="metre axes"):
        bl.common_frame(geographic, dict(geographic))
    with pytest.raises(ValueError, match="vertical references differ"):
        bl.common_frame({**run, **datum}, {**run, "vertical_reference": "ellipsoid"})


@pytest.mark.parametrize(
    ("before", "after", "declared", "grade", "reference"),
    [
        # Both runs record one reference, under any of its names: a decision-grade match.
        ("EGM2008", "EPSG:3855", None, bl.DECISION, "EGM2008"),
        # An older run records none, or says it is unspecified: the elevations of the two may
        # differ by the gap between two terrain models (tens of metres), so only a diagnostic.
        (None, None, None, bl.DIAGNOSTIC, None),
        ("unspecified", "EGM2008", None, bl.DIAGNOSTIC, None),
        ("EGM2008", None, None, bl.DIAGNOSTIC, None),
        # A reference declared with its basis for the run that records none makes it decision-grade.
        (None, None, ("EGM2008", "both read GEDTM30 v1.1 heights"), bl.DECISION, "EGM2008"),
        (
            None,
            "EGM2008",
            ("EGM08", "the earlier run read the same GEDTM30"),
            bl.DECISION,
            "EGM2008",
        ),
        ("EGM2008", "EGM2008", ("EGM2008", "said again"), bl.DECISION, "EGM2008"),
    ],
)
def test_a_match_is_decision_grade_only_on_one_checked_vertical_reference(
    before, after, declared, grade, reference
):
    """GEO-10: the elevations of two runs are compared for a decision only on one vertical
    reference both record or one declared, with its basis, for a run that records none."""

    run = {"project": "Nergui Undur", "epsg": 32649}
    given = None if declared is None else {"reference": declared[0], "basis": declared[1]}

    frame = bl.common_frame(
        {**run, "vertical_reference": before}, {**run, "vertical_reference": after}, declared=given
    )

    assert (frame["match_grade"], frame["vertical_reference"]) == (grade, reference)
    if declared is not None and None in (before, after):
        assert declared[1] in frame["vertical_basis"]
    if grade == bl.DIAGNOSTIC:
        assert "decision-grade" in frame["vertical_basis"]


def test_a_declared_vertical_reference_needs_a_basis_and_may_not_contradict_a_run():
    run = {"project": "Nergui Undur", "epsg": 32649}
    recorded = {**run, "vertical_reference": "EGM2008"}

    for declared, reason in (
        ({"reference": "EGM2008"}, "its basis"),
        ({"reference": "EGM2008", "basis": " "}, "its basis"),
        ({"reference": "unknown", "basis": "a guess"}, "its basis"),
        ({"reference": "EGM96", "basis": "the older terrain"}, "not the EGM96 declared"),
    ):
        with pytest.raises(ValueError, match=reason):
            bl.common_frame(recorded, dict(run), declared=declared)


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
        "leading_support_ratio": 4.0,
        "evidence": "positive",
        "depth_to_top_m": 10.0,
        "depth_to_base_m": 35.0,
    }
    before = pd.DataFrame([{**table, "target": "r1 B-01", "long_axis_bearing_deg": 170.0}])
    after = pd.DataFrame([{**table, "target": "r2 B-01", "long_axis_bearing_deg": 10.0}])

    (row,) = bl.rows(result, before, after, grade=bl.DIAGNOSTIC)

    assert list(row) == list(bl.ROW_COLUMNS)
    assert row["match_grade"] == bl.DIAGNOSTIC
    with pytest.raises(ValueError, match="graded"):
        bl.rows(result, before, after, grade="probable")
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
            fails: bool = False, licence: str = "Test licence",
            epsg: int = RUN_EPSG, vertical: str | None = None) -> Path:  # fmt: skip
    """A run of ``workflow`` whose phase holds a deposit-hypotheses package of ``bodies`` (by
    name: cell centres and family), written by the package's own writer for the project
    ``licence`` in ``epsg``, its body cells' elevations on the ``vertical`` reference (None: not
    recorded): sealed, or, where it ``fails`` its QA/QC, finished with an error and its phase
    unsealed."""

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
            project=licence,
            models={name: tuple(family.split(": ")) for name, (_, family) in bodies.items()},
            epsg=epsg,
            vertical_reference=(vertical, "the test's models" if vertical else "none recorded"),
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
    # Neither run records the vertical reference of its cells, so no match is decision-grade.
    assert {row["match_grade"] for row in table.values()} == {bl.DIAGNOSTIC}
    assert record["frame"]["match_grade"] == bl.DIAGNOSTIC
    assert "Match grade: diagnostic only" in summary

    same = _lineage(str(after), str(_sealed(project, monkeypatch, "hyp-r3", {
        "mag-r3 S-09": (bar(20, 22), MAGNETIC),
        "mag-r3 S-08": (bar(1, 5), MAGNETIC),
        "ip-r3 IP3D-01": (bar(0, 4), CHARGEABLE),
    })), "--out", str(tmp_path / "same"))  # fmt: skip
    assert same.exit_code == 0, same.output


def test_the_command_grades_a_match_by_the_runs_vertical_reference(project, monkeypatch, tmp_path):
    """GEO-10: runs recording one reference are matched for a decision; a run recording none is
    matched for a decision only on a reference declared for it with its basis."""

    bodies = {"ip-r1 IP3D-01": (bar(0, 4), CHARGEABLE)}
    recorded = _sealed(project, monkeypatch, "hyp-r1", bodies, vertical="EGM2008")
    again = _sealed(project, monkeypatch, "hyp-r2", bodies, vertical="EGM2008")
    older = _sealed(project, monkeypatch, "hyp-old-r1", bodies)
    lower = _sealed(project, monkeypatch, "hyp-egm96-r1", bodies, vertical="EGM96")

    def grade(output: Path) -> set[str]:
        with (output / "body_lineage.csv").open(encoding="utf-8", newline="") as handle:
            return {row["match_grade"] for row in csv.DictReader(handle)}

    assert _lineage(str(recorded), str(again), "--out", str(tmp_path / "a")).exit_code == 0
    assert grade(tmp_path / "a") == {bl.DECISION}
    assert _lineage(str(older), str(recorded), "--out", str(tmp_path / "b")).exit_code == 0
    assert grade(tmp_path / "b") == {bl.DIAGNOSTIC}
    declared = _lineage(str(older), str(recorded), "--out", str(tmp_path / "c"),
                        "--vertical-reference", "EGM2008",
                        "--vertical-basis", "both read GEDTM30 v1.1")  # fmt: skip
    assert declared.exit_code == 0, declared.output
    assert grade(tmp_path / "c") == {bl.DECISION}
    record = json.loads((tmp_path / "c" / "body_lineage.json").read_text(encoding="utf-8"))
    assert "both read GEDTM30 v1.1" in record["frame"]["vertical_basis"]
    for arguments, reason in (
        ((recorded, lower), "vertical references differ"),
        ((older, lower, "--vertical-reference", "EGM2008", "--vertical-basis", "x"), "EGM96"),
        ((older, recorded, "--vertical-reference", "EGM2008"), "given together"),
    ):
        out = tmp_path / f"refused-{len(list(tmp_path.iterdir()))}"
        result = _lineage(*map(str, arguments[:2]), "--out", str(out), *arguments[2:])
        assert result.exit_code == 2, result.output
        assert reason in result.output
        assert not out.exists()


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
    elsewhere = _sealed(project, monkeypatch, "hyp-zone-r1", {"mag-r1 S-01": (bar(0, 4), MAGNETIC)},
                        epsg=32647)  # fmt: skip
    neighbour = _sealed(project, monkeypatch, "hyp-licence-r1",
                        {"mag-r1 S-01": (bar(0, 4), MAGNETIC)}, licence="Other licence")  # fmt: skip
    for other, reason, out in (
        (elsewhere, "coordinate systems differ", "g"),
        (neighbour, "projects differ", "h"),
    ):
        result = _lineage(str(run), str(other), "--out", str(tmp_path / out))
        assert result.exit_code == 2, result.output
        assert reason in result.output
        assert not (tmp_path / out).exists()
    inside = _lineage(str(run), str(_sealed(project, monkeypatch, "hyp-r2", {
        "mag-r2 S-01": (bar(0, 4), MAGNETIC)})), "--out", str(run / "report"))  # fmt: skip
    assert inside.exit_code == 2 and "a run is never written to" in inside.output
    assert not (run / "report").exists()
