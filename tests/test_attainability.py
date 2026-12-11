"""Whether the declared sources can make a target at all, and the reliability of an absence."""

import dataclasses
import json
from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.interpretation.attainability import (
    attainable_belief,
    best_cell,
    target_attainability,
)
from mining_pipeline.core.interpretation.target_model import SourceModel, build_realisations
from mining_pipeline.core.interpretation.volume_stack import BeliefLayer, VoxelGrid, combine_sources

GRID = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=10.0, shape=(4, 3, 2))


def _layer(name, source, target, against):
    return BeliefLayer(
        name,
        source,
        "volume",
        np.full(GRID.count, 0.0) + np.asarray(target, float),
        np.full(GRID.count, 0.0) + np.asarray(against, float),
    )


def _single(name, target, against=0.0):
    return SourceModel(name, [_layer(name, name, target, against)], np.ones(1), [name])


def _build(sources, *, cutoff=0.5, count=40, dependent=(), seed=3):
    geology = SourceModel(
        "geology",
        [_layer("g0", "geology", 0.0, 0.0), _layer("g1", "geology", 0.0, 0.0)],
        np.ones(2),
        ["geology-000", "geology-001"],
        option_groups=["geology-000", "geology-001"],
    )
    return build_realisations(
        GRID,
        below_ground=np.ones(GRID.count, bool),
        geology=geology,
        classes=np.zeros((2, GRID.count), dtype=np.int8),
        class_names=["rock"],
        sources=sources,
        count=count,
        belief_threshold=cutoff,
        rng=np.random.default_rng(seed),
        dependent=dependent,
    )


def test_the_attainable_belief_is_dempster_s_rule_on_the_largest_target_masses():
    # The review's arithmetic at Tsagaan Del (24 November 2026).
    largest = {"ip": 0.264, "magnetics": 0.145, "surface": 0.150, "geology": 0.0}
    assert attainable_belief(largest) == pytest.approx(1 - 0.736 * 0.855 * 0.850)
    assert attainable_belief(largest) == pytest.approx(0.465, abs=5e-4)
    # A group combined by the cautious rule is no stronger than its strongest member.
    grouped = attainable_belief(largest, [("ip", "magnetics")])
    assert grouped == pytest.approx(1 - 0.736 * 0.850)
    # Per cell, the bound is taken cell by cell.
    cells = attainable_belief({"a": np.array([0.4, 0.0]), "b": np.array([0.0, 0.4])})
    assert cells == pytest.approx([0.4, 0.4])
    assert attainable_belief({}) == 0.0


def test_no_combination_of_the_sources_masses_exceeds_the_bound():
    rng = np.random.default_rng(11)
    for _ in range(200):
        layers, largest = [], {}
        for k in range(4):
            target = rng.uniform(0, 0.6)
            against = rng.uniform(0, 1 - target)
            layers.append(
                BeliefLayer(f"s{k}", f"s{k}", "volume", np.array([target]), np.array([against]))
            )
            largest[f"s{k}"] = target
        combined = combine_sources(layers, dependent=[("s0", "s1")])
        assert combined.belief[0] <= attainable_belief(largest, [("s0", "s1")]) + 1e-12


def test_a_run_whose_trusts_cannot_reach_the_cutoff_says_so():
    model = _build(
        [_single("ip", 0.264, 0.3), _single("magnetics", 0.145), _single("surface", 0.15)]
    )
    record = target_attainability(model)
    assert record["attainable_belief"] == pytest.approx(0.465, abs=5e-4)
    assert not record["attainable"] and not record["reached"]
    assert record["largest_belief"] <= record["attainable_belief"] + 1e-6
    assert record["statement"].startswith(
        "No target can be reached with the declared trusts: the highest attainable belief is "
        "0.465 against the cutoff of 0.5"
    )
    assert "geology commits none" in record["statement"]
    # The record is what Target_Summary.json keeps.
    json.dumps(record)


def test_strongest_readings_that_lie_apart_cannot_make_a_target_in_this_ground():
    apart = np.zeros(GRID.count)
    apart[0] = 0.45
    other = np.zeros(GRID.count)
    other[-1] = 0.45
    sources = [
        SourceModel("ip", [_layer("ip", "ip", apart, 0.0)], np.ones(1), ["ip"]),
        SourceModel("surface", [_layer("s", "surface", other, 0.0)], np.ones(1), ["s"]),
    ]
    record = target_attainability(_build(sources))
    assert record["attainable"] and not record["attainable_in_this_ground"]
    assert record["attainable_belief"] == pytest.approx(1 - 0.55**2)
    assert record["attainable_in_one_cell"] == pytest.approx(0.45)
    assert record["statement"].startswith("No target can be reached in this ground")


def test_each_realisation_family_has_its_own_bound():
    # The magnetics read as a magnetite core commit to the target; read as sulphides with no
    # magnetic expression they commit nothing, so that family cannot reach the cutoff.
    magnetics = SourceModel(
        "magnetics",
        [_layer("direct", "magnetics", 0.4, 0.0), _layer("silent", "magnetics", 0.0, 0.0)],
        np.ones(2),
        ["direct", "silent"],
        option_groups=["magnetite-bearing core", "sulphides with no magnetic expression"],
    )
    record = target_attainability(_build([_single("ip", 0.3), magnetics], count=60))
    families = {family["family"]: family for family in record["families"]}
    assert set(families) == {
        "magnetics=magnetite-bearing core",
        "magnetics=sulphides with no magnetic expression",
    }
    core = families["magnetics=magnetite-bearing core"]
    silent = families["magnetics=sulphides with no magnetic expression"]
    assert core["attainable_belief"] == pytest.approx(1 - 0.7 * 0.6)
    assert core["reaches_cutoff"] and core["largest_belief"] == pytest.approx(0.58)
    assert silent["attainable_belief"] == pytest.approx(0.3) and not silent["reaches_cutoff"]
    assert core["realisations"] + silent["realisations"] == 60
    assert record["reached"]
    assert "In 1 of the 2 realisation families no target can be reached" in record["statement"]
    assert "sulphides with no magnetic expression (at most 0.300)" in record["statement"]


def test_a_source_s_absence_is_discounted_on_its_own():
    # A cell the source rates low: 0.1 for the target, 0.5 against it.
    ip = _single("ip", 0.1, 0.5)
    halved = dataclasses.replace(ip, against_scale=0.5)
    symmetric = target_attainability(_build([ip, _single("surface", 0.45)]))
    weaker = target_attainability(_build([halved, _single("surface", 0.45)]))
    # The bound is the presence side's alone; the absence moves what the cells reach.
    assert symmetric["attainable_belief"] == weaker["attainable_belief"]
    assert weaker["largest_belief"] > symmetric["largest_belief"]
    expected = combine_sources(
        [
            BeliefLayer("ip", "ip", "volume", np.array([0.1]), np.array([0.25])),
            BeliefLayer("s", "surface", "volume", np.array([0.45]), np.array([0.0])),
        ]
    ).belief[0]
    assert weaker["largest_belief"] == pytest.approx(expected)


# ---- the run's record and its readers -----------------------------------------------------------


def _unattainable():
    """The Tsagaan Del record of 24 November 2026's arithmetic, as a run writes it."""

    model = _build(
        [_single("ip", 0.264, 0.3), _single("magnetics", 0.145), _single("surface", 0.15)]
    )
    return target_attainability(model)


def test_the_run_records_whether_its_sources_can_reach_the_cutoff_and_notes_it(tmp_path):
    from mining_pipeline.core.drilling.hole_evidence import no_hole_evidence
    from mining_pipeline.engine.workflows import drill_targeting
    from tests.test_satellite_source import SATELLITE, _anomalous_above, _context, _shared

    evidence = no_hole_evidence(())
    sources = {"ip": {}, "magnetics": {}, "satellite": SATELLITE}
    shared = _shared(evidence, sources, satellite=_anomalous_above(410.0))
    ctx = _context(tmp_path, sources)
    model = drill_targeting.target_model(ctx, evidence, shared, rng=np.random.default_rng(5))
    record = model["summary"]["target_attainability"]
    # The geology commits nothing and the satellite source at most its 0.2: short of 0.3.
    assert record["attainable_belief"] == pytest.approx(0.2)
    assert record["belief_cutoff"] == 0.3 and record["attainable"] is False
    assert record == model["attainability"]
    assert f"Target attainability: {record['statement']}" in ctx.notes
    written = json.loads((ctx.output / "05_targets" / "Target_Summary.json").read_text("utf-8"))
    assert written["target_attainability"]["statement"] == record["statement"]
    # The run records its interpretation groups' prior entropy, which the drill package words a
    # hole's information gain against; it cannot exceed the log of the number of groups.
    entropy = written["interpretation_entropy_nats"]
    assert 0.0 < entropy <= np.log(written["interpretation_groups"]) + 1e-9
    # No IP, magnetic or soil source is built here, so no absence is recorded.
    assert written["absence"] == []
    # Without the calculation's ground no best cell is located; the cells' largest beliefs are
    # still kept with the model.
    assert "best_cell" not in written["target_attainability"]
    with np.load(ctx.output / "05_targets" / "Target_Model.npz") as saved:
        assert saved["largest_belief"].max() == pytest.approx(record["largest_belief"], abs=1e-6)


def test_the_run_records_where_its_largest_belief_lies(tmp_path):
    """Target_Summary.json locates the cell of the run's largest belief on the ground (the
    owner's request of 7 December 2026)."""

    from mining_pipeline.core.drilling.hole_evidence import no_hole_evidence
    from mining_pipeline.engine.workflows import drill_targeting
    from tests.test_grade_model import GRID, GROUND
    from tests.test_satellite_source import SATELLITE, _anomalous_above, _context, _shared

    evidence = no_hole_evidence(())
    sources = {"ip": {}, "magnetics": {}, "satellite": SATELLITE}
    shared = _shared(evidence, sources, satellite=_anomalous_above(410.0))
    ctx = _context(tmp_path, sources)
    ctx.ground = np.full(GRID.shape[:2], GROUND)
    model = drill_targeting.target_model(ctx, evidence, shared, rng=np.random.default_rng(5))
    written = json.loads((ctx.output / "05_targets" / "Target_Summary.json").read_text("utf-8"))
    cell = written["target_attainability"]["best_cell"]
    assert cell == model["attainability"]["best_cell"]
    assert cell["largest_belief"] == pytest.approx(model["attainability"]["largest_belief"])
    assert cell["depth_m"] == pytest.approx(GROUND - cell["rl_m"])
    assert cell["easting"] > 410.0
    assert (
        0.0 <= cell["persistence"] <= 1.0 and 0.0 <= cell["belief_mean"] <= cell["largest_belief"]
    )


def test_the_readers_of_a_run_say_when_no_target_can_be_reached(tmp_path):
    from types import SimpleNamespace

    from mining_pipeline.core.drilling.no_hole import attainability, why_no_hole
    from mining_pipeline.engine.workflows.area_ranking import read_drill_run
    from mining_pipeline.products.area_ranking_words import _drill_words
    from mining_pipeline.products.drill_package import attainability_lines
    from tests.test_area_ranking import _drill_run

    record = _unattainable()
    drill = _drill_run(tmp_path / "drill", "hypotheses", "value", "Skarn belt")
    summary_path = drill / "05_targets" / "Target_Summary.json"
    assert attainability(drill) is None
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    summary_path.write_text(
        json.dumps({**summary, "target_attainability": record}), encoding="utf-8"
    )
    (drill / "05_targets" / "Target_Regions.csv").write_text("region_id\n", encoding="utf-8")
    assert attainability(drill) == record
    why = why_no_hole(drill)
    assert why["attainability"] == record
    # Where no target volume was outlined, it is said after the persistence.
    assert why["reasons"][1] == record["statement"]
    # The drill package's summary.
    lines = attainability_lines(SimpleNamespace(no_hole=why))  # ty: ignore[invalid-argument-type]
    assert lines[1] == "CAN A TARGET BE REACHED"
    assert " ".join(" ".join(lines[2:]).split()) == record["statement"]
    assert attainability_lines(SimpleNamespace(no_hole={})) == []  # ty: ignore[invalid-argument-type]
    # The area ranking.
    row = read_drill_run(drill).record
    assert row["target_attainable"] is False and row["belief_cutoff"] == 0.5
    assert row["attainable_belief"] == pytest.approx(0.465, abs=5e-4)
    english, mongolian = _drill_words({**row, "drill_run": "drill"})
    assert (
        "no target can be reached with the declared trusts: highest attainable 0.465 against 0.50"
        in english
    )
    assert "зорилтод хүрэх боломжгүй" in mongolian and "0.465" in mongolian


def test_hole_values_say_when_no_target_can_be_reached(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute
    from tests.test_hole_value import _inputs

    record = _unattainable()
    spec, inputs = _inputs(tmp_path)
    path = Path(inputs["drill_run"]) / "05_targets" / "Target_Summary.json"
    summary = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    path.write_text(json.dumps({**summary, "target_attainability": record}), encoding="utf-8")
    execute(spec, tmp_path / "out", **inputs)
    facts = json.loads((tmp_path / "out" / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    assert facts["target_attainability"] == record
    text = (tmp_path / "out" / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    assert f"**{record['statement']}**" in text


def test_the_hold_out_folds_record_the_range_of_each_fitted_absence():
    import pandas as pd

    from mining_pipeline.engine.workflows.drill_holdout import fold_reliabilities

    table = pd.DataFrame(
        {
            "hole_id": ["A", "A", "B", "C"],
            "reliability_ip": [0.5, 0.5, 0.3, 0.4],
            "absence_reliability_ip": [0.1, 0.1, 0.25, 0.2],
            "reliability_grade_model": [0.6, 0.6, 0.55, 0.5],
        }
    )
    spec = {"ip": {"reliability": 0.4}, "grade_model": {"reliability": 0.6}}
    records = {(r["source"], r.get("side", "presence")): r for r in fold_reliabilities(table, spec)}
    assert set(records) == {("ip", "presence"), ("ip", "absence"), ("grade_model", "presence")}
    absence = records["ip", "absence"]
    # Declared at the processing standard's share of the reliability.
    assert absence["declared_reliability"] == pytest.approx(0.2)
    assert (absence["folds"], absence["fitted_min"], absence["fitted_max"]) == (3, 0.1, 0.25)
    assert absence["fitted_median"] == pytest.approx(0.2)
    assert records["ip", "presence"]["declared_reliability"] == 0.4


def test_a_reading_that_falls_short_under_every_deposit_type_is_named_once():
    from mining_pipeline.core.interpretation.attainability import statement

    def family(kind, reading, bound):
        return {
            "family": f"deposit type={kind}; magnetics={reading}",
            "attainable_belief": bound,
            "reaches_cutoff": bound >= 0.5,
        }

    # Nogoon Tolgoi's families on 25 November 2026, two of its six deposit types.
    families = [
        family(kind, reading, bound)
        for kind in ("porphyry_mo", "cu_zn_vms")
        for reading, bound in (("magnetite-destructive halo", 0.611), ("silent", 0.453))
    ]
    families.append(family("porphyry_mo", "magnetite-bearing core", 0.48))
    record = {
        "belief_cutoff": 0.5, "attainable_belief": 0.611, "attainable_in_one_cell": 0.596,
        "largest_belief": 0.596, "attainable": True, "attainable_in_this_ground": True,
        "reached": True, "largest_target_mass": {"ip": 0.158, "magnetics": 0.29},
        "families": families,
    }  # fmt: skip
    words = statement(record)
    assert words.startswith(
        "A target can be reached with the declared trusts: up to 0.611 with every source at its "
        "strongest, 0.596 in any one cell of this ground"
    )
    assert words.endswith(
        "In 3 of the 5 realisation families no target can be reached: magnetics=silent, under "
        "every deposit type (at most 0.453); deposit type=porphyry_mo; magnetics=magnetite-"
        "bearing core (at most 0.480)."
    )


def test_the_statement_names_each_source_in_words_also_for_a_run_sealed_before(tmp_path):
    """Altan Jim's drill package printed "ip 0.200, ... modelled_structure 0.150" among the
    sources' largest target masses (documents audit, 5 December 2026); the statement names
    them in words, and a run that recorded the old words is read in the new ones, in the
    package's summary (``why_no_hole``) as in its facts."""

    from mining_pipeline.core.drilling.no_hole import attainability, why_no_hole
    from mining_pipeline.core.interpretation.attainability import statement

    record = {
        "belief_cutoff": 0.5, "attainable_belief": 0.7, "attainable_in_one_cell": 0.6,
        "largest_belief": 0.4, "attainable": True, "attainable_in_this_ground": True,
        "reached": False, "families": [],
        "largest_target_mass": {"ip": 0.2, "modelled_structure": 0.15, "surface_soil": 0.0},
    }  # fmt: skip
    words = statement(record)
    assert "IP 0.200, modelled structure 0.150; surface soil commits none" in words
    assert "_" not in words

    folder = tmp_path / "05_targets"
    folder.mkdir()
    sealed = {**record, "statement": "each source's largest target mass: modelled_structure 0.150"}
    (folder / "Target_Summary.json").write_text(
        json.dumps({"target_attainability": sealed}), encoding="utf-8"
    )
    read = attainability(tmp_path)
    assert read is not None and read["statement"] == words
    spec = {"targets": {"persistence_threshold": 0.5, "minimum_cells": 8}}
    assert why_no_hole(tmp_path, spec)["attainability"]["statement"] == words
    assert attainability(tmp_path / "older") is None


def test_the_best_cell_is_where_the_largest_belief_was_reached():
    """Each cell keeps its largest combined belief over the realisations, and the run records the
    cell where the highest of them lies (the owner's request of 7 December 2026): its centre, its
    depth below the ground, and its persistence and mean belief, which may be nought where no
    realisation took it to the cutoff."""

    favour = np.zeros(GRID.count)
    favour[7] = 0.45
    model = _build([_single("ip", favour, 0.1), _single("surface", 0.0)])
    assert model.largest_belief is not None
    assert model.largest_belief.max() == pytest.approx(
        target_attainability(model)["largest_belief"], abs=1e-9
    )
    depth = np.arange(GRID.count, dtype=float)
    cell = best_cell(model, depth)
    assert cell is not None
    assert (cell["easting"], cell["northing"], cell["rl_m"]) == pytest.approx(
        tuple(model.centres()[7])
    )
    assert cell["depth_m"] == 7.0
    assert cell["largest_belief"] == pytest.approx(float(model.largest_belief[7]))
    assert cell["persistence"] == 0.0
    assert cell["belief_mean"] == pytest.approx(float(model.belief_mean[7]))
    # A set built before the largest beliefs were kept records no best cell.
    assert best_cell(dataclasses.replace(model, largest_belief=None), depth) is None


def test_the_highest_cutoff_a_target_volume_could_form_at_is_read_from_the_largest_beliefs():
    """Altan Jim's run of 8 December 2026 reached 0.499 in one cell but no target volume: the
    cells some realisation brings to a cutoff of 0.45 make no group of its 8 cells, so a variant
    at that cutoff is empty before it runs (review of 9 December 2026). The bound is the highest
    largest belief at which the cells reaching it hold a connected group of the minimum."""

    from mining_pipeline.core.interpretation.attainability import statement, volume_cutoff

    model = _build([_single("ip", 0.2), _single("surface", 0.2)])
    largest = np.zeros(GRID.count)
    # A connected run of three cells at 0.40 and above, and a lone cell at 0.48 apart from it.
    largest[[0, 1, 2]] = [0.40, 0.42, 0.44]
    largest[23] = 0.48
    model = dataclasses.replace(model, largest_belief=largest)
    assert volume_cutoff(model, 1) == pytest.approx(0.48)
    assert volume_cutoff(model, 2) == pytest.approx(0.42)
    assert volume_cutoff(model, 3) == pytest.approx(0.40)
    assert volume_cutoff(model, 4) is None
    assert volume_cutoff(dataclasses.replace(model, largest_belief=None), 3) is None

    record = target_attainability(model, 3)
    assert record["minimum_cells"] == 3 and record["volume_cutoff"] == pytest.approx(0.40)
    assert (
        "No target volume of 3 cells could form at a cutoff above 0.400: above it, the cells any "
        "realisation brings to the cutoff make no connected group that large."
    ) in record["statement"]
    # A run recorded before the bound was kept is worded without it.
    older = {key: value for key, value in record.items() if key != "volume_cutoff"}
    assert "target volume" not in statement(older)


def test_the_statement_gives_the_trusts_own_bound_beside_the_one_cell_bound():
    """Altan Jim's summary gave 0.530 in one cell but not the 0.666 its declared trusts reach
    with every source at its strongest (review of 9 December 2026)."""

    from mining_pipeline.core.interpretation.attainability import statement

    record = {
        "belief_cutoff": 0.5, "attainable_belief": 0.666, "attainable_in_one_cell": 0.530,
        "largest_belief": 0.499, "attainable": True, "attainable_in_this_ground": True,
        "reached": False, "families": [], "largest_target_mass": {"ip": 0.2, "surface": 0.316},
    }  # fmt: skip
    assert statement(record).startswith(
        "A target could be reached with the declared trusts (up to 0.666 with every source at "
        "its strongest, 0.530 in any one cell of this ground, against the cutoff of 0.5;"
    )
