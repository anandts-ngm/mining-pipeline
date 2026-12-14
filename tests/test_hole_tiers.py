"""A drill calculation always proposes holes, each labelled with its tier: target holes where a
target volume clears the bar, with near-miss holes beside them into the ground that came near
it at any depth, or near-miss holes alone, else, where no deposit-body hole is proposed either,
the best exploration hole with the next two options behind it (``hole_tiers``,
``drill_tiers``)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.drilling.hole_tiers import (
    EXPLORATION,
    NEAR_MISS,
    TARGET,
    HoleTiers,
    aim_values,
    exploration_grounds,
    near_miss_grounds,
    pick_apart,
    rank_exploration,
    tier_of,
)
from mining_pipeline.core.interpretation.target_model import (
    SourceModel,
    build_realisations,
    target_regions,
)
from mining_pipeline.core.interpretation.volume_stack import (
    BeliefLayer,
    VoxelGrid,
    belief_from_values,
)

GRID = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=25.0, shape=(40, 40, 20))
GROUND = 500.0


def _terrain(x, y):
    return np.full(np.shape(x), GROUND, dtype=float)


def _block(x0, x1, y0, y1, z0, z1):
    east, north, up = np.meshgrid(*GRID.centres(), indexing="ij")
    return (east >= x0) & (east < x1) & (north >= y0) & (north < y1) & (up >= z0) & (up < z1)


def _model(
    factors=(0.9, 1.0, 1.1), *, host=0.6, reliability=0.7, count=64, second=0.0, outside=0.1
):
    """Two competing intrusions and a chargeable block. Every IP option above its threshold
    makes a target where it meets the intrusion (``factors`` near one); one strong option in
    five makes a near miss; a weak host and a weak IP make no target anywhere. ``second`` is
    the chargeability of a second block below the first, apart from it by a cell. ``outside``
    is what the geology commits against a target outside the intrusions; with ``host`` 0 and
    ``outside`` 0 the geology reads nothing, as a source declared with no trust."""

    _, _, z = GRID.centres()
    below = np.broadcast_to(z[None, None, :] < GROUND, GRID.shape)
    intrusions = [_block(400, 600, 400, 600, 150, 350), _block(550, 750, 400, 600, 150, 350)]
    classes = np.stack([np.where(body, 1, 0).ravel() for body in intrusions]).astype(np.int8)
    geology = SourceModel(
        "geology",
        [
            BeliefLayer(
                f"host-{i}",
                "geology",
                "volume",
                np.where(body & below, host, 0.0),
                np.where(below & ~body, outside, 0.0),
            )
            for i, body in enumerate(intrusions)
        ],
        np.array([0.5, 0.5]),
        ["A", "B"],
        option_groups=["A", "B"],
    )
    charge = np.where(_block(450, 650, 400, 600, 200, 350), 40.0, 5.0)
    charge = np.where(_block(400, 600, 400, 600, 125, 175), second or 5.0, charge)
    ip = SourceModel(
        "ip",
        [
            belief_from_values(
                f"ip-{m}", "ip", charge * f, below, threshold=20.0, width=5.0,
                reliability=reliability,
            )
            for m, f in enumerate(factors)
        ],
        np.ones(len(factors)),
        [f"m{m}" for m in range(len(factors))],
    )  # fmt: skip
    return build_realisations(
        GRID,
        below_ground=below,
        geology=geology,
        classes=classes,
        class_names=("sediment", "intrusive"),
        sources=[ip],
        count=count,
        belief_threshold=0.5,
        rng=np.random.default_rng(0),
    )


def _depth(model) -> np.ndarray:
    return GROUND - model.centres()[:, 2]


SPEC: dict[str, Any] = {
    "seed": 7,
    "epsg": 32649,
    "equipment": "rigs.json",
    "boundary": "boundary.gpkg",
    "geophysics": {},
    "targets": {
        "minimum_cells": 4,
        "persistence_threshold": 0.5,
        "belief_threshold": 0.5,
        "persistence_decision": {"maximum_standard_error": 0.05, "confidence": 0.95},
    },
    "designs": {
        "minimum_target_depth_m": 30.0,
        "designs_per_region": 20,
        "search": {
            "collar_spacing_m": 50.0,
            "azimuth_step_deg": 30.0,
            "inclinations_deg": [60, 70, 80, 90],
            "screen_paths": 30,
            "information_samples": 128,
            "initial_holes": 2,
            "reserve_holes": 0,
            "deviation_draws": 8,
            "minimum_separation_m": 50.0,
            "hole_id_prefix": "TT",
        },
    },
}


def _run(tmp_path, model, name="run", minimum_depth=30.0, tiers=None):
    """The designs stage and the tiers over ``model``, as the calculation runs them, a target
    volume drilled at its cells at least ``minimum_depth`` below the ground, under the tier
    settings ``tiers`` (``designs.tiers``, the defaults where None); returns the target designs,
    the tiers' record and the designs folder."""

    import geopandas as gpd

    from mining_pipeline.engine.workflows.drill_targeting import Context, design_programme
    from mining_pipeline.engine.workflows.drill_tiers import hole_tiers

    rigs = {"rigs": [{"name": "C1300", "capacities_m": {"HQ": 800}, "wireline_rope_m": 1200}]}
    (tmp_path / "rigs.json").write_text(json.dumps(rigs), encoding="utf-8")
    if not (tmp_path / "boundary.gpkg").exists():
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            geometry=[box(0, 0, 1000, 1000)], crs="EPSG:32649"
        ).to_file(tmp_path / "boundary.gpkg")
    spec = json.loads(json.dumps(SPEC))
    spec["designs"]["minimum_target_depth_m"] = minimum_depth
    if tiers is not None:
        spec["designs"]["tiers"] = tiers
    ctx = Context(
        spec=spec,
        spec_dir=tmp_path,
        output=tmp_path / name,
        rng=np.random.default_rng(0),
        terrain=_terrain,
        extent=box(0, 0, 1000, 1000),
        ground=np.full(GRID.shape[:2], GROUND),
    )
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    targets = {"model": model, "regions": [dict(region) for region in regions]}
    holes: Any = SimpleNamespace(records=[])
    designs = design_programme(ctx, holes, targets)
    folder = tmp_path / name / "06_designs"
    before = {path.name: path.read_bytes() for path in folder.iterdir() if path.suffix == ".csv"}
    found = hole_tiers(ctx, targets, designs)
    ctx.near_misses = found["near_misses"]  # ty: ignore[unresolved-attribute]
    return designs, found["hole_tiers"], folder, before, ctx


def test_a_target_without_a_near_miss_gives_target_holes_only_and_changes_nothing(tmp_path):
    designs, record, folder, before, _ = _run(tmp_path, _model())
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    assert len(programme) and set(programme.tier) == {TARGET}
    assert set(pd.read_csv(folder / "Design_Options.csv").tier) == {TARGET}
    assert record["tier"] == TARGET and record["holes"] == list(programme.drill_hole_id)
    assert record["tiers"] == [TARGET] and record["why"].startswith("TARGET HOLES:")
    # The tiers changed no table the designs wrote: the target holes are the run's as ever.
    after = {path.name: path.read_bytes() for path in folder.iterdir() if path.suffix == ".csv"}
    assert {name: after[name] for name in before} == before
    assert pd.read_csv(folder / "Hole_Tier_Grounds.csv").empty
    summary = json.loads((folder / "Designs_Summary.json").read_text(encoding="utf-8"))
    assert summary["hole_tiers"]["tier"] == TARGET
    assert summary["programme_holes"] == summary["target_holes"] == len(programme)
    assert len(programme) == len(designs["programme"])


def test_near_misses_are_drilled_beside_the_target_holes_each_labelled_with_its_tier(tmp_path):
    # Below the target block, a second block only the strongest IP option in five charges up.
    model = _model((1.0, 1.0, 1.0, 1.0, 2.0), second=12.0)
    designs, record, folder, before, ctx = _run(tmp_path, model)
    targeted = designs["programme"].drill_hole_id.tolist()
    assert targeted
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    near = programme[programme.tier == NEAR_MISS]
    # The target holes first, as the designs stage wrote them, then the near-miss holes.
    assert programme.drill_hole_id.tolist()[: len(targeted)] == targeted
    assert set(programme.tier.iloc[: len(targeted)]) == {TARGET}
    assert near.drill_hole_id.tolist() == ["TT-NM01"]
    assert near.programme_rank.tolist() == [len(targeted) + 1]
    assert set(near.stage) == {"NEAR MISS"} and 0.0 < near.iloc[0].hit_fraction < 0.5
    options = pd.read_csv(folder / "Design_Options.csv")
    assert set(options.tier) == {TARGET, NEAR_MISS}
    logs = pd.read_csv(folder / "Predicted_Logs.csv")
    assert set(logs.drill_hole_id) == {*targeted, "TT-NM01"}
    # The near-miss hole keeps clear of the target holes as programme holes keep apart.
    from mining_pipeline.core.drilling.contracts import TrajectorySearch
    from mining_pipeline.core.drilling.planning import design_path, paths_apart

    search = TrajectorySearch(minimum_separation_m=50.0)
    paths = {row["drill_hole_id"]: design_path(row, search) for row in programme.to_dict("records")}
    assert all(paths_apart(paths["TT-NM01"], paths[hole], 50.0) for hole in targeted)
    assert record["tier"] == TARGET and record["tiers"] == [TARGET, NEAR_MISS]
    assert record["holes_by_tier"] == {TARGET: targeted, NEAR_MISS: ["TT-NM01"]}
    assert record["why"].startswith("TARGET HOLES AND NEAR-MISS HOLES")
    assert "NOT TARGET HOLES" in record["why"]
    summary = json.loads((folder / "Designs_Summary.json").read_text(encoding="utf-8"))
    assert summary["programme_holes"] == len(targeted) + 1
    assert summary["target_holes"] == len(targeted)
    # The near misses go on to the trench design with all their cells.
    assert [g["region_id"] for g in ctx.near_misses] == ["NM01"]
    assert len(ctx.near_misses[0]["cells"]) >= 4


def test_near_misses_get_near_miss_holes_scored_as_designs_are(tmp_path):
    model = _model((0.3, 0.3, 0.3, 0.3, 1.0))
    # One option in five reaches the bar: a near miss, never a target.
    assert 0.1 <= model.persistence.max() < 0.5
    designs, record, folder, _, ctx = _run(tmp_path, model)
    assert designs["programme"].empty
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    assert list(programme.drill_hole_id) == ["TT-NM01"]
    assert set(programme.tier) == {NEAR_MISS} and set(programme.stage) == {"NEAR MISS"}
    hole = programme.iloc[0]
    # Its chance of meeting target is the realisations' and lies below the bar: a near miss.
    assert 0.0 < hole.hit_fraction < 0.5 and 0.0 <= hole.deviated_hit_fraction < 0.5
    assert hole.region_id == "NM01" and hole.ground_to_m > hole.ground_from_m
    grounds = pd.read_csv(folder / "Hole_Tier_Grounds.csv")
    assert grounds.loc[0, "status"] == "searched" and grounds.loc[0, "ground_status"] == "near miss"
    assert grounds.loc[0, "holes"] == "TT-NM01"
    assert set(pd.read_csv(folder / "Design_Options.csv").tier) == {NEAR_MISS}
    logs = pd.read_csv(folder / "Predicted_Logs.csv")
    assert set(logs.drill_hole_id) == {"TT-NM01"}
    assert record["tier"] == NEAR_MISS and record["why"].startswith("NOT TARGET HOLES")
    assert "TT-NM01 " in record["why"] and record["why"] in ctx.notes
    summary = json.loads((folder / "Designs_Summary.json").read_text(encoding="utf-8"))
    assert summary["programme_holes"] == 1 and summary["hole_tiers"]["holes"] == ["TT-NM01"]


def test_a_near_miss_above_the_minimum_target_depth_still_gets_a_hole(tmp_path):
    """A near miss lying wholly above the minimum target depth is drilled, its hole counting
    target metres in its shallow cells, and is handed to the trench design too (the owner's
    decision of 7 December 2026)."""

    model = _model((0.3, 0.3, 0.3, 0.3, 1.0))
    designs, record, folder, _, ctx = _run(tmp_path, model, minimum_depth=400.0)
    assert designs["programme"].empty
    near = ctx.near_misses[0]
    assert near["region_id"] == "NM01" and (_depth(model)[near["cells"]] < 400.0).all()
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    assert list(programme.drill_hole_id) == ["TT-NM01"]
    hole = programme.iloc[0]
    assert hole.tier == NEAR_MISS and 0.0 < hole.hit_fraction < 0.5
    assert hole.ground_to_m > hole.ground_from_m
    grounds = pd.read_csv(folder / "Hole_Tier_Grounds.csv")
    assert grounds.loc[0, "status"] == "searched" and grounds.loc[0, "holes"] == "TT-NM01"
    assert record["tier"] == NEAR_MISS and EXPLORATION not in record["tiers"]


def test_neither_gives_the_best_exploration_hole_and_two_options(tmp_path):
    model = _model(host=0.3, reliability=0.15)
    # No realisation makes a target anywhere: the aim is the mean combined belief.
    assert model.persistence.max() == 0.0 and model.belief_mean.max() > 0.0
    designs, record, folder, _, _ = _run(tmp_path, model)
    assert designs["programme"].empty
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    assert list(programme.drill_hole_id) == ["TT-EX01", "TT-EX02", "TT-EX03"]
    assert set(programme.tier) == {EXPLORATION}
    assert list(programme.stage) == ["BEST", "ALTERNATIVE", "ALTERNATIVE"]
    # No plausible model makes a target there, and each hole says so; each still states the
    # ground it tests and its depth.
    assert (programme.hit_fraction == 0).all() and (programme.deviated_hit_fraction == 0).all()
    assert (programme.ground_to_m > programme.ground_from_m).all()
    assert set(programme.aim_measure) == {"mean belief"}
    # The best hole crosses the most of the ground closest to a target.
    assert programme.aim_m.iloc[0] == programme.aim_m.max()
    grounds = pd.read_csv(folder / "Hole_Tier_Grounds.csv")
    assert grounds.region_id.iloc[0] == "EX01" and grounds.aim_measure.iloc[0] == "mean belief"
    assert record["tier"] == EXPLORATION and record["aim"]["aim_measure"] == "mean belief"
    assert "best exploration hole TT-EX01 with 2 option(s)" in record["why"]
    # The holes keep the programme's separation from one another.
    from mining_pipeline.core.drilling.contracts import TrajectorySearch
    from mining_pipeline.core.drilling.planning import design_path, paths_apart

    search = TrajectorySearch(minimum_separation_m=50.0)
    paths = [design_path(row, search) for row in programme.to_dict("records")]
    assert all(paths_apart(paths[a], paths[b], 50.0) for a in range(3) for b in range(a + 1, 3))


def test_a_near_miss_is_drilled_at_every_one_of_its_cells_however_shallow():
    """The owner's decision of 7 December 2026: a near miss gets a hole at any depth, where a
    target volume is drilled only below the minimum target depth."""

    model = _model((0.3, 0.3, 0.3, 0.3, 1.0))
    floor_args: dict[str, Any] = {
        "floor": 0.1, "dilation": 1, "regions": [], "undecided": [], "maximum": 6
    }  # fmt: skip
    # The near miss lies wholly within 30 m of the ground.
    shallow = _depth(model) - 290.0
    grounds, rows = near_miss_grounds(model, shallow, **floor_args, minimum_cells=4)
    assert [g["region_id"] for g in grounds] == ["NM01"]
    assert rows[0]["status"] == "searched" and rows[0]["focus_id"] == "F01"
    cells = grounds[0]["cells"]
    assert (shallow[cells] < 30.0).all()
    assert rows[0]["deep_cells"] == rows[0]["cells"] == len(cells)
    assert rows[0]["depth_bottom_m"] < 30.0


def test_the_exploration_ground_stands_at_half_its_peak_above_the_background():
    model = _model(host=0.3, reliability=0.15)
    reach = _depth(model) >= 30.0
    measure, values = aim_values(model, reach)
    assert measure == "mean belief"
    grounds, rows, record = exploration_grounds(
        model, _depth(model), reach, count=3, half_maximum=0.5, dilation=1
    )
    assert record["aim_measure"] == "mean belief" and len(grounds) >= 1
    background = record["background"]
    first = grounds[0]
    peak = rows[0]["aim_peak"]
    assert peak == pytest.approx(values[reach].max())
    assert rows[0]["aim_floor"] == pytest.approx(background + 0.5 * (peak - background))
    assert (values[first["cells"]] >= rows[0]["aim_floor"]).all()
    # Each later ground lies outside the earlier ones and their grown ring.
    for later in grounds[1:]:
        assert not set(later["cells"]) & set(first["cells"])
        assert values[later["cells"]].max() <= peak
    # Where any cell in reach has persistence, persistence ranks the cells.
    target = _model()
    assert aim_values(target, _depth(target) >= 30.0)[0] == "persistence"


def test_exploration_designs_rank_by_their_aim_and_keep_apart():
    from mining_pipeline.core.drilling.contracts import TrajectorySearch

    table = pd.DataFrame(
        {
            "design_id": ["A", "B", "C", "D"],
            "easting": [100.0, 110.0, 400.0, 700.0],
            "northing": [100.0, 100.0, 100.0, 100.0],
            "rl_m": [500.0] * 4,
            "azimuth_deg": [0.0] * 4,
            "dip_deg": [-90.0] * 4,
            "planned_depth_m": [100.0] * 4,
            "aim_m": [5.0, 6.0, 4.0, 1.0],
            "information_gain_nats": [0.1, 0.1, 0.2, 0.3],
        }
    )
    ranked = rank_exploration(table)
    assert list(ranked.design_id) == ["B", "A", "C", "D"]
    # A sits 10 m from B, closer than the separation, so the next options are C and D.
    picked = pick_apart(ranked, 3, TrajectorySearch(minimum_separation_m=50.0))
    assert list(picked.design_id) == ["B", "C", "D"]


def test_ground_one_kind_of_evidence_alone_reads_gets_no_hole(tmp_path):
    """Where only one kind of evidence reads the ground, no best exploration hole is aimed there
    (``designs.tiers.minimum_kinds``, two by default, the owner's decision of 1 December 2026):
    the run proposes no hole and says the ground waits for a second kind."""

    model = _model(host=0.0, outside=0.0, reliability=0.15)
    depth = _depth(model)
    reach = depth >= 30.0
    assert model.belief_mean.max() > 0.0
    settings = {"count": 3, "half_maximum": 0.5, "dilation": 1}
    grounds, rows, record = exploration_grounds(model, depth, reach, **settings, minimum_kinds=2)
    assert grounds == [] and rows == []
    assert "ip alone reads it" in record["why"] and "second kind" in record["why"]
    assert exploration_grounds(model, depth, reach, **settings, minimum_kinds=1)[0]
    designs, tiers, folder, _, _ = _run(tmp_path, model)
    assert designs["programme"].empty
    programme = folder / "Drill_Programme.csv"
    assert not programme.exists() or pd.read_csv(programme).empty
    assert tiers["why"].startswith("NO HOLE PROPOSED") and "ip alone reads it" in tiers["why"]


def test_a_near_miss_one_kind_of_evidence_alone_reads_is_not_drilled():
    model = _model((0.3, 0.3, 0.3, 0.3, 1.0), host=0.0, outside=0.0)
    floor_args: dict[str, Any] = {
        "floor": 0.1, "dilation": 1, "regions": [], "undecided": [], "maximum": 6
    }  # fmt: skip
    grounds, rows = near_miss_grounds(
        model, _depth(model), **floor_args, minimum_cells=4, minimum_kinds=2
    )
    assert grounds == [] and rows[0]["status"] == "one kind of evidence"
    assert rows[0]["reason"].endswith("read by ip")
    # Where the geology reads the ground too, the near miss is drilled.
    grounds, rows = near_miss_grounds(
        _model((0.3, 0.3, 0.3, 0.3, 1.0)), _depth(model), **floor_args, minimum_cells=4,
        minimum_kinds=2,
    )  # fmt: skip
    assert [g["region_id"] for g in grounds] == ["NM01"] and rows[0]["status"] == "searched"


def test_dependent_sources_count_as_one_kind_and_unseen_ground_is_not_read():
    """A kind reads a cell where it commits any mass there, to target or against it; two
    dependent sources are one kind."""

    from mining_pipeline.core.drilling.hole_tiers import kinds_agreeing, kinds_in

    none = np.zeros(3)
    model = SimpleNamespace(
        grid=SimpleNamespace(count=3),
        source_target_mean={
            "ip2d": np.array([0.3, 0.0, 0.0]),
            "ip3d": np.array([0.3, 0.0, 0.0]),
            "soil": np.array([0.2, 0.0, 0.0]),
        },
        source_against_mean={
            "ip2d": np.array([0.0, 0.2, 0.0]),
            "ip3d": none,
            "soil": np.array([0.0, 0.1, 0.0]),
        },  # fmt: skip
        dependent=(("ip2d", "ip3d"),),
    )
    assert list(kinds_agreeing(model)) == [2, 2, 0]
    assert kinds_in(model, np.array([0])) == ["ip2d + ip3d", "soil"]
    assert kinds_in(model, np.array([2])) == []


def test_the_tier_settings_refuse_what_cannot_be_drawn_and_a_row_without_one_is_a_target():
    assert HoleTiers.declared(None) == HoleTiers()
    assert HoleTiers().minimum_kinds == 2
    # The best exploration hole and the two options behind it, unless a specification says
    # otherwise (the owner's decision of 24 November 2026).
    assert HoleTiers().exploration_holes == 3 and HoleTiers().explores
    assert HoleTiers().record()["exploration_holes"] == 3
    with pytest.raises(ValueError, match="minimum_kinds"):
        HoleTiers(minimum_kinds=0)
    with pytest.raises(ValueError, match="holes_per_near_miss"):
        HoleTiers(holes_per_near_miss=0)
    with pytest.raises(ValueError, match="exploration_grounds"):
        HoleTiers(exploration_grounds=0)
    with pytest.raises(ValueError, match="exploration_holes"):
        HoleTiers(exploration_holes=-1, basis=BASIS)
    with pytest.raises(ValueError, match="half_maximum"):
        HoleTiers(half_maximum=1.0)
    assert tier_of(float("nan")) == TARGET and tier_of(NEAR_MISS) == NEAR_MISS


#: The basis a specification gives for switching the best exploration holes off.
BASIS = "The owner's decision of 14 December 2026: no exploration holes in this area."
OFF = {"exploration_holes": 0, "basis": BASIS}


def test_switching_the_best_exploration_holes_off_needs_a_stated_basis():
    """Zero best exploration holes is a decision about an area, so it is refused unless the
    specification says why (``designs.tiers.basis``), and the run fails before its geology."""

    for basis in ("", "   "):
        with pytest.raises(ValueError, match="designs.tiers.basis must say why"):
            HoleTiers(exploration_holes=0, basis=basis)
        with pytest.raises(ValueError, match="designs.tiers.basis must say why"):
            HoleTiers.declared({"exploration_holes": 0, "basis": basis})
    with pytest.raises(ValueError, match="designs.tiers.basis must say why"):
        HoleTiers.declared({"exploration_holes": 0})
    off = HoleTiers.declared(OFF)
    assert not off.explores and off.basis == BASIS
    assert off.record()["exploration_holes"] == 0 and "basis" not in off.record()


@pytest.mark.parametrize("count", [0.5, -0.5, "0", "3", True, False, None, 3.0])
def test_a_count_that_is_not_a_whole_number_is_refused_not_read_as_a_switch(count):
    """CFG-04: 0.5 or "0" used to switch the search off (int(0.5) is 0) while the record and
    the no-hole sentence still read the tier as on, so an unsearched area read as one where no
    exploration hole could be designed. A count is a whole number, never a Boolean or text."""

    with pytest.raises(ValueError, match="exploration_holes must be a whole number"):
        HoleTiers.declared({"exploration_holes": count, "basis": BASIS})
    for name in ("holes_per_near_miss", "exploration_grounds", "minimum_kinds"):
        with pytest.raises(ValueError, match=f"{name} must be a whole number"):
            HoleTiers.declared({name: 1.5})


@pytest.mark.parametrize("basis", [None, 0, ["a reason"], {"why": "a reason"}])
def test_switching_the_tier_off_needs_a_basis_written_as_text(basis):
    with pytest.raises(ValueError, match="designs.tiers.basis must say why"):
        HoleTiers.declared({"exploration_holes": 0, "basis": basis})


def test_the_search_and_the_record_read_one_validated_switch():
    from mining_pipeline.core.drilling.hole_tiers import exploration_switched_off

    for block, searched in ((OFF, False), ({"exploration_holes": 2}, True), (None, True)):
        tiers = HoleTiers.declared(block)
        record = {"settings": tiers.record(), "declared_basis": tiers.basis}
        assert tiers.explores is searched
        assert (exploration_switched_off(record) is None) is searched


def test_a_drill_calculation_refuses_zero_exploration_holes_without_a_basis_before_its_work(
    tmp_path, monkeypatch
):
    from mining_pipeline.engine.workflows import drill_calculation

    def never(*_args, **_kwargs):
        raise AssertionError("the run went on past its specification's checks")

    spec = json.loads(json.dumps(SPEC))
    spec["designs"]["tiers"] = {"exploration_holes": 0}
    monkeypatch.setattr(
        "mining_pipeline.core.processing_standard.read_specification", lambda *_: spec
    )
    monkeypatch.setattr(drill_calculation, "deposit_type_link", lambda ctx: None)
    monkeypatch.setattr(drill_calculation, "check_body_source", lambda ctx: None)
    monkeypatch.setattr(drill_calculation, "build_grid", never)
    with pytest.raises(ValueError, match="designs.tiers.basis must say why"):
        drill_calculation.execute(tmp_path / "spec.json", tmp_path / "out", stages=["designs"])


def test_switched_off_best_exploration_holes_are_neither_sought_nor_proposed(tmp_path, monkeypatch):
    """Where no target, near-miss or deposit-body hole is proposed and the specification
    switches the best exploration holes off, no exploration ground is searched, no hole is
    designed or ranked, and the run says the tier is switched off, quoting its basis, where it
    would otherwise say that no best exploration hole could be designed."""

    from mining_pipeline.core.drilling import hole_tiers as tiers_module
    from mining_pipeline.core.drilling.no_hole import why_no_hole
    from mining_pipeline.engine.workflows import drill_tiers

    def never(*_args, **_kwargs):
        raise AssertionError("the exploration ground was searched with the tier switched off")

    monkeypatch.setattr(tiers_module, "exploration_grounds", never)
    monkeypatch.setattr(drill_tiers, "_exploration_holes", never)
    model = _model(host=0.3, reliability=0.15)
    # The model that gives the best exploration hole and two options with the tier on.
    assert model.persistence.max() == 0.0 and model.belief_mean.max() > 0.0
    designs, record, folder, _, ctx = _run(tmp_path, model, tiers=OFF)
    assert designs["programme"].empty
    for name in ("Drill_Programme.csv", "Design_Options.csv", "Predicted_Logs.csv"):
        assert not (folder / name).exists()
    assert pd.read_csv(folder / "Hole_Tier_Grounds.csv").empty
    assert record["tier"] is None and record["tiers"] == [] and record["holes"] == []
    assert record["aim"] == {} and record["grounds"] == []
    assert record["settings"]["exploration_holes"] == 0 and record["declared_basis"] == BASIS
    said = (
        "Best exploration holes are switched off in the area's specification "
        f'(designs.tiers.exploration_holes is 0), on the basis it states: "{BASIS[:-1]}".'
    )
    assert record["why"].startswith("NO HOLE PROPOSED: no target hole was designed and no near ")
    assert said in record["why"] and record["why"] in ctx.notes
    assert "could be designed" not in record["why"]
    summary = json.loads((folder / "Designs_Summary.json").read_text(encoding="utf-8"))
    assert summary["programme_holes"] == summary["target_holes"] == 0
    assert summary["hole_tiers"]["settings"]["exploration_holes"] == 0
    # The drill package, the hole value and the area ranking say why from here.
    why = why_no_hole(folder.parent, json.loads(json.dumps(SPEC)))
    assert not why["designed"] and why["proposed"] == []
    assert why["exploration_switched_off"] == said
    assert why["statement"].startswith("No hole was designed because the evidence outlines no ")
    assert why["statement"].endswith(" " + said)
    assert "could be designed" not in why["statement"]


def test_a_run_with_the_tier_on_says_nothing_of_a_switch(tmp_path):
    """The tiers' record of a run made with the tier on, or before it could be switched off,
    gives no sentence on it."""

    from mining_pipeline.core.drilling.hole_tiers import exploration_switched_off
    from mining_pipeline.core.drilling.no_hole import why_no_hole

    assert exploration_switched_off(None) is None and exploration_switched_off({}) is None
    on = {"settings": HoleTiers().record(), "declared_basis": ""}
    assert exploration_switched_off(on) is None
    _, record, folder, _, _ = _run(tmp_path, _model(host=0.3, reliability=0.15))
    assert record["tier"] == EXPLORATION
    why = why_no_hole(folder.parent, json.loads(json.dumps(SPEC)))
    assert why["exploration_switched_off"] is None and "switched off" not in why["statement"]


@pytest.mark.parametrize(
    "factors, second",
    [((0.9, 1.0, 1.1), 0.0), ((1.0, 1.0, 1.0, 1.0, 2.0), 12.0), ((0.3, 0.3, 0.3, 0.3, 1.0), 0.0)],
    ids=["target holes", "target and near-miss holes", "near-miss holes"],
)
def test_switching_exploration_off_changes_no_run_that_drills_another_tier(
    tmp_path, factors, second
):
    """A run that proposes target or near-miss holes proposes no best exploration hole, so
    switching the tier off changes nothing it writes but the record of its settings."""

    model = _model(factors, second=second)
    _, on, on_folder, _, on_ctx = _run(tmp_path, model, name="on")
    _, off, off_folder, _, off_ctx = _run(tmp_path, model, name="off", tiers=OFF)
    assert on["holes"] and EXPLORATION not in on["tiers"]
    tables = sorted(path.name for path in on_folder.iterdir() if path.suffix == ".csv")
    assert tables == sorted(path.name for path in off_folder.iterdir() if path.suffix == ".csv")
    for name in tables:
        assert (on_folder / name).read_bytes() == (off_folder / name).read_bytes(), name
    assert off["settings"] == {**on["settings"], "exploration_holes": 0}
    assert off["declared_basis"] == BASIS and on["declared_basis"] == ""
    unset = ("settings", "declared_basis")
    assert {k: v for k, v in off.items() if k not in unset} == {
        k: v for k, v in on.items() if k not in unset
    }
    assert off_ctx.notes == on_ctx.notes
