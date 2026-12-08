"""A drill calculation proposes a hole through each deposit-hypothesis body that glows in the 3-D
view and lies in the area its deposit-type link reads, brightest first, designed by the hole
search every hole is designed with; a body that glows and gets no hole is recorded with why, and
a deposit-body hole is never a target hole (``body_holes``, ``drill_body_holes``)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.datasets.values import as_float
from mining_pipeline.core.drilling.body_holes import (
    BARREN_LISTED,
    NO_COLLAR,
    NOT_GLOWING,
    NOT_IN_GROUND,
    PROPOSED,
    TESTED,
    TOO_SHALLOW,
    DepositBody,
    brightest_first,
    rank_body_designs,
)
from mining_pipeline.core.drilling.hole_tiers import (
    DEPOSIT_BODY,
    EXPLORATION,
    TARGET,
    TIER_CODES,
    TIERS,
    tier_of,
)
from mining_pipeline.core.interpretation.deposit_bands import aimed_at, evidence_band, glows_in_view
from mining_pipeline.core.interpretation.target_model import target_regions
from tests.helpers import deposit_runs
from tests.test_hole_tiers import GRID, GROUND, SPEC, _model, _terrain

#: Levels whose leading deposit model (Cu skarn under these priors) scores a Bayes factor against
#: barren ground of 15 (bright), 7.1 (faint), 2.5 (below the glow), and barren ground first.
BRIGHT = {
    "host_rock": ["carbonate"],
    "magnetic": ["direct"],
    "ip": ["chargeable_conductive"],
    "resistivity": ["conductive"],
}
FAINT = {"host_rock": ["carbonate"], "magnetic": ["direct"]}
WEAK = {"ip": ["chargeable_conductive"]}
BARREN = {"ip": ["not_chargeable"], "magnetic": ["absent"]}
PRIORS = {"porphyry_cu_mo": 0.25, "cu_au_skarn": 0.25, "barren_lithology": 0.5}


def _cells(x0, x1, y0, y1, z0, z1, cell=25.0):
    """The centres of a body's own cells, a block on the 25 m lattice the grid shares."""

    xs, ys, zs = (np.arange(a + cell / 2, b, cell) for a, b in ((x0, x1), (y0, y1), (z0, z1)))
    return np.stack(np.meshgrid(xs, ys, zs, indexing="ij"), axis=-1).reshape(-1, 3)


#: The bodies: (id, area, levels, block). The grid's ground is at 500 m, so z is 500 less the
#: depth. A and B glow in North; H glows below A, where A's hole meets it; DEEP glows beyond the
#: holes' reach; OUT glows beyond the grid; SHALLOW glows above the minimum target depth; WEAK
#: and BARREN do not glow; SOUTH glows in another area.
BODIES = {
    "IP3D-01": ("North", BRIGHT, (400, 500, 400, 500, 300, 400)),
    "IP3D-02": ("North", FAINT, (700, 775, 700, 775, 350, 425)),
    "IP3D-03": ("North", FAINT, (350, 550, 350, 550, 225, 300)),
    "IP3D-04": ("North", FAINT, (150, 225, 700, 775, 0, 75)),
    "IP3D-05": ("North", FAINT, (1100, 1175, 400, 475, 300, 375)),
    "IP3D-06": ("North", FAINT, (700, 775, 150, 225, 475, 500)),
    "IP3D-07": ("North", WEAK, (150, 225, 150, 225, 300, 375)),
    "IP3D-08": ("North", BARREN, (850, 925, 450, 525, 300, 375)),
    "IP3D-09": ("South", BRIGHT, (450, 525, 850, 925, 300, 375)),
}


def _hypotheses(tmp_path):
    """A deposit-hypotheses run of the areas North and South and the bodies above, each with its
    own cells, as the operation writes it."""

    licence = deposit_runs.licence(tmp_path, PRIORS)
    targets = [
        ("area", "North", "North", box(0, 0, 1200, 800), 0.0, 200.0, FAINT),
        ("area", "South", "South", box(0, 800, 1200, 1000), 0.0, 200.0, WEAK),
    ]
    cells = {}
    for body, (area, levels, (x0, x1, y0, y1, z0, z1)) in BODIES.items():
        name = f"run1 {body}"
        targets.append(("body", name, area, box(x0, y0, x1, y1), 500.0 - z1, 500.0 - z0, levels))
        cells[name] = (_cells(x0, x1, y0, y1, z0, z1), 25.0)
    run = deposit_runs.hypotheses_run(tmp_path / "hypotheses", licence, targets, cells=cells)
    return licence, run


def _spec(licence, run, *, linked: bool = True) -> dict[str, Any]:
    spec = json.loads(json.dumps(SPEC))
    spec["designs"]["search"]["maximum_length_m"] = 400.0
    if linked:
        spec["targets"]["sources"] = {"ip": {}}
        spec["targets"]["deposit_types"] = {
            "hypotheses": str(licence),
            "hypotheses_run": str(run),
            "value_run": "not read with economics off",
            "target": {"kind": "area", "name": "North"},
            "include_barren": False,
            "sources": {
                "ip": {
                    "kind": "ip",
                    "groups": {
                        "chargeable": ["chargeable_conductive", "chargeable_resistive"],
                        "quiet": ["adjacent_chargeable", "not_chargeable"],
                    },
                    "basis": "test",
                }
            },
            "economics": "off",
            "basis": "test",
        }
    return spec


def _run(tmp_path, model, spec, name="run", *, terrain=_terrain):
    """The designs stage, the tiers and the declared holes over ``model`` under ``spec`` on
    ``terrain``, as the calculation runs them; returns the designs, the tiers' record and the
    designs folder."""

    import geopandas as gpd

    from mining_pipeline.engine.workflows.drill_declared import declared_holes
    from mining_pipeline.engine.workflows.drill_targeting import Context, design_programme
    from mining_pipeline.engine.workflows.drill_tiers import hole_tiers

    rigs = {"rigs": [{"name": "C1300", "capacities_m": {"HQ": 800}, "wireline_rope_m": 1200}]}
    (tmp_path / "rigs.json").write_text(json.dumps(rigs), encoding="utf-8")
    if not (tmp_path / "boundary.gpkg").exists():
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            geometry=[box(0, 0, 1000, 1000)], crs="EPSG:32649"
        ).to_file(tmp_path / "boundary.gpkg")
    ctx = Context(
        spec=spec,
        spec_dir=tmp_path,
        output=tmp_path / name,
        rng=np.random.default_rng(0),
        terrain=terrain,
        extent=box(0, 0, 1000, 1000),
        ground=np.full(GRID.shape[:2], GROUND),
    )
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    targets = {"model": model, "regions": [dict(region) for region in regions]}
    holes: Any = SimpleNamespace(records=[])
    designs = design_programme(ctx, holes, targets)
    found = hole_tiers(ctx, targets, designs)
    designs |= declared_holes(ctx, targets, designs, found["regions"])
    return designs, found["hole_tiers"], tmp_path / name / "06_designs"


@pytest.fixture(scope="module")
def explored(tmp_path_factory):
    """No target and no near miss: deposit-body holes, and no best exploration hole beside
    them (the owner's decision of 7 December 2026)."""

    tmp_path = tmp_path_factory.mktemp("bodies")
    licence, run = _hypotheses(tmp_path)
    _, record, folder = _run(tmp_path, _model(host=0.3, reliability=0.15), _spec(licence, run))
    return record, folder


def test_the_glowing_bodies_of_the_area_get_holes_brightest_first(explored):
    record, folder = explored
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    bodies = programme[programme.tier == DEPOSIT_BODY]
    # IP3D-01 (Bayes factor 15) before IP3D-02 (7.1), each through its own body, named by the
    # ground it is aimed at.
    assert bodies.body_id.tolist() == ["IP3D-01", "IP3D-02"]
    assert bodies.drill_hole_id.tolist() == ["TT-DB01", "TT-DB02"]
    assert bodies.region_id.tolist() == ["DB01", "DB02"]
    assert bodies.body_bayes_factor.iloc[0] > bodies.body_bayes_factor.iloc[1] >= 3.0
    assert bodies.body_band.tolist() == ["positive", "positive"]
    assert set(bodies.body_area) == {"North"} and set(bodies.body_model) == {"cu_au_skarn"}
    # Each runs at least the minimum target metres through its body's own cells, and says where.
    assert (bodies.body_m >= 10.0).all()
    assert (bodies.body_to_m > bodies.body_from_m).all()
    assert (bodies.ground_from_m == bodies.body_from_m).all()
    assert bodies.body_crossing_share.between(0.0, 1.0).all()
    # The deposit-body holes are the programme: no best exploration hole is proposed beside them
    # (the owner's decision of 7 December 2026).
    assert programme.tier.tolist() == [DEPOSIT_BODY, DEPOSIT_BODY]
    assert programme.programme_rank.tolist() == [1, 2]
    assert record["tiers"] == [DEPOSIT_BODY]
    assert record["holes_by_tier"] == {DEPOSIT_BODY: ["TT-DB01", "TT-DB02"]}
    assert not (pd.read_csv(folder / "Hole_Tier_Grounds.csv").tier == EXPLORATION).any()


def test_every_body_of_the_area_is_recorded_with_what_became_of_it(explored):
    record, folder = explored
    table = pd.read_csv(folder / "Deposit_Body_Holes.csv").set_index("body")
    # Only the linked area's bodies: IP3D-09 lies in South.
    assert "IP3D-09" not in table.index and set(table.area) == {"North"}
    status = table.status.to_dict()
    assert status["IP3D-01"] == status["IP3D-02"] == PROPOSED
    assert table.loc["IP3D-01", "hole"] == "TT-DB01"
    # Below IP3D-01, IP3D-03 is crossed by its hole and gets none of its own.
    assert status["IP3D-03"] == TESTED and table.loc["IP3D-03", "tested_by"] == "TT-DB01"
    assert as_float(table.loc["IP3D-03", "metres"]) >= 10.0
    # A body no hole can reach is reported, not dropped: beyond the declared 400 m, beyond the
    # grid, and above the minimum target depth.
    assert status["IP3D-04"] == NO_COLLAR and table.loc["IP3D-04", "region_id"] == "DB03"
    assert status["IP3D-05"] == NOT_IN_GROUND
    assert status["IP3D-06"] == TOO_SHALLOW
    # Bodies that do not glow get no hole: one below 3, one barren ground leads.
    assert status["IP3D-07"] == status["IP3D-08"] == NOT_GLOWING
    assert "below 3" in str(table.loc["IP3D-07", "reason"])
    assert table.loc["IP3D-08", "band"] == "barren"
    assert not table.loc["IP3D-07", "glows"] and table.loc["IP3D-01", "glows"]
    bodies = record["deposit_bodies"]
    assert bodies["holes"] == ["TT-DB01", "TT-DB02"]
    assert bodies["tested_by_other_holes"] == {"run1 IP3D-03": "TT-DB01"}
    assert set(bodies["not_drilled"]) == {"run1 IP3D-04", "run1 IP3D-05", "run1 IP3D-06"}
    grounds = pd.read_csv(folder / "Hole_Tier_Grounds.csv")
    db = grounds[grounds.tier == DEPOSIT_BODY].set_index("region_id")
    assert db.loc["DB01", "holes"] == "TT-DB01" and db.loc["DB03", "status"] == NO_COLLAR


def test_deposit_body_holes_keep_the_rigs_rules_and_their_separation(explored):
    from mining_pipeline.core.drilling.contracts import TrajectorySearch
    from mining_pipeline.core.drilling.planning import design_path, paths_apart

    _, folder = explored
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    # No flatter than 60 degrees below horizontal, within the declared 400 m.
    assert programme.dip_deg.between(-90.0, -60.0).all()
    assert (programme.planned_depth_m <= 400.0).all()
    search = TrajectorySearch(minimum_separation_m=50.0)
    paths = {row["drill_hole_id"]: design_path(row, search) for row in programme.to_dict("records")}
    # The deposit-body holes keep clear of each other as programme holes do.
    assert paths_apart(paths["TT-DB01"], paths["TT-DB02"], 50.0)
    options = pd.read_csv(folder / "Design_Options.csv")
    body_options = options[options.tier == DEPOSIT_BODY]
    assert (body_options.body_m >= 10.0).all() and set(body_options.region_id) == {"DB01", "DB02"}


def test_a_deposit_body_hole_is_never_called_a_target_hole(explored):
    record, folder = explored
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    bodies = programme[programme.tier == DEPOSIT_BODY]
    assert set(bodies.stage) == {"DEPOSIT BODY"}
    assert all(tier_of(tier) != TARGET for tier in bodies.tier)
    assert TIER_CODES[DEPOSIT_BODY] == "DB" and len(set(TIER_CODES.values())) == len(TIER_CODES)
    assert TIERS.index(DEPOSIT_BODY) < TIERS.index(EXPLORATION)
    # Each is named by its body's evidence (the owner's decision of 7 December 2026).
    assert record["why"].startswith("DEPOSIT-BODY HOLES: no target hole was designed")
    assert "no best exploration hole beside them" in record["why"]
    assert "DEPOSIT-BODY HOLES, EACH TESTING A DEPOSIT-HYPOTHESIS BODY" in record["why"]
    assert "TT-DB01 through IP3D-01 (" in record["why"]
    assert ", Bayes factor 15, positive)" in record["why"]
    summary = json.loads((folder / "Designs_Summary.json").read_text(encoding="utf-8"))
    assert summary["target_holes"] == 0 and summary["programme_holes"] == 2
    assert summary["hole_tiers"]["deposit_bodies"]["hypotheses_run"]


def _steep(x, y):
    """The grid's ground tilted at 17 degrees to the east about the licence's middle: steeper
    than the rig's 15 degree collar slope limit everywhere."""

    x = np.asarray(x, float)
    return GROUND + (x - 500.0) * np.tan(np.radians(17.0)) + 0.0 * np.asarray(y, float)


def test_a_body_every_site_of_which_is_too_steep_keeps_its_hole_flagged(tmp_path, explored):
    """The owner's decision of 8 December 2026 ("keep the drillhole regardless"): where no site
    from which a design runs through a glowing body meets the collar slope limit, the body is
    searched again with the limit set aside and every other rule held, and its hole is proposed
    with its flag, the body's status saying so; on ground a rig stands on, no hole is flagged."""

    from mining_pipeline.core.drilling.collar_sites import NO_ACCESSIBLE_SITE

    licence, run = _hypotheses(tmp_path)
    model = _model(host=0.3, reliability=0.15)
    _, record, folder = _run(tmp_path, model, _spec(licence, run), terrain=_steep)
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    bodies = programme[programme.tier == DEPOSIT_BODY]
    assert bodies.body_id.tolist() == ["IP3D-01", "IP3D-02"]
    assert (bodies.site_flag == "too steep").all() and (bodies.terrain_slope_deg > 15.0).all()
    assert (bodies.body_m >= 10.0).all()
    table = pd.read_csv(folder / "Deposit_Body_Holes.csv").set_index("body")
    assert table.loc[["IP3D-01", "IP3D-02"], "status"].tolist() == [NO_ACCESSIBLE_SITE] * 2
    assert table.loc[["IP3D-01", "IP3D-02"], "site_flag"].tolist() == ["too steep"] * 2
    sites = pd.read_csv(folder / "Collar_Sites.csv")
    assert sites[sites.tier == DEPOSIT_BODY].fallback.any()
    assert record["no_accessible_site"] == bodies.drill_hole_id.tolist()
    summary = json.loads((folder / "Designs_Summary.json").read_text(encoding="utf-8"))
    kept = "HOLES KEPT WITHOUT AN ACCESSIBLE SITE (the owner's decision of 8 December 2026): "
    assert any(note.startswith(kept + "TT-DB01* (too steep") for note in summary["notes"])
    # On the flat ground of the other run, the same bodies' holes carry no flag.
    _, flat = explored
    assert pd.read_csv(flat / "Drill_Programme.csv").site_flag.isna().all()
    assert pd.read_csv(flat / "Collar_Sites.csv").fallback.eq(False).all()


def test_a_run_without_a_deposit_type_link_proposes_none_and_says_why(tmp_path):
    licence, run = _hypotheses(tmp_path)
    _, record, folder = _run(
        tmp_path, _model(host=0.3, reliability=0.15), _spec(licence, run, linked=False)
    )
    assert pd.read_csv(folder / "Deposit_Body_Holes.csv").empty
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    assert set(programme.tier) == {EXPLORATION}
    assert programme.programme_rank.tolist() == [1, 2, 3]
    assert record["deposit_bodies"]["why"].startswith("No deposit-body hole")
    assert "targets.deposit_types" in record["deposit_bodies"]["why"]
    assert "designs.tiers.deposit_bodies" in record["deposit_bodies"]["why"]


def _declared(run, area="North") -> dict[str, Any]:
    return {"hypotheses_run": str(run), "area": area, "basis": "test"}


def test_a_run_without_a_link_drills_the_bodies_of_the_run_its_tier_names(tmp_path):
    """An area that can declare no deposit-type link (Buduunkhad's BT-1, the owner's decision of
    30 November 2026) names the deposit-hypotheses run and area for the tier alone, and gets the
    holes a link would give it."""

    licence, run = _hypotheses(tmp_path)
    spec = _spec(licence, run, linked=False)
    spec["designs"]["tiers"] = {"deposit_bodies": _declared(run)}
    _, record, folder = _run(tmp_path, _model(host=0.3, reliability=0.15), spec)
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    bodies = programme[programme.tier == DEPOSIT_BODY]
    assert bodies.drill_hole_id.tolist() == ["TT-DB01", "TT-DB02"]
    assert bodies.body_id.tolist() == ["IP3D-01", "IP3D-02"]
    assert record["deposit_bodies"]["source"] == "designs.tiers.deposit_bodies"
    assert record["deposit_bodies"]["declared_basis"] == "test"
    assert record["deposit_bodies"]["area"] == "North"
    assert record["settings"]["deposit_bodies"]["area"] == "North"


def test_the_tier_reads_one_run_and_refuses_two(tmp_path):
    from mining_pipeline.engine.workflows.drill_body_holes import (
        LINKED,
        body_source,
        check_body_source,
    )
    from mining_pipeline.engine.workflows.drill_deposit_link import deposit_link_source_paths
    from mining_pipeline.engine.workflows.drill_targeting import Context

    licence, run = _hypotheses(tmp_path)
    resolve = tmp_path.joinpath
    # Neither a link nor a declared run: no source.
    assert body_source(_spec(licence, run, linked=False), resolve) is None
    # A link alone, or a link and the same run declared: the link's run and target.
    linked = _spec(licence, run)
    linked["designs"]["tiers"] = {"deposit_bodies": _declared(run)}
    source = body_source(linked, resolve)
    assert source is not None and source["from"] == LINKED
    assert source["target"] == {"kind": "area", "name": "North"}
    # Two different runs, or the link's run in another area, are refused.
    other = tmp_path / "another-run"
    linked["designs"]["tiers"] = {"deposit_bodies": _declared(other)}
    with pytest.raises(ValueError, match="a specification names one deposit-hypotheses run"):
        body_source(linked, resolve)
    linked["designs"]["tiers"] = {"deposit_bodies": _declared(run, area="South")}
    with pytest.raises(ValueError, match="names the area South, but the deposit-type link"):
        body_source(linked, resolve)
    # A run declared without a link must say which area.
    alone = _spec(licence, run, linked=False)
    alone["designs"]["tiers"] = {"deposit_bodies": {"hypotheses_run": str(run), "basis": "x"}}
    with pytest.raises(ValueError, match="names no area"):
        body_source(alone, resolve)
    with pytest.raises(ValueError, match="basis"):
        body_source({"designs": {"tiers": {"deposit_bodies": {"hypotheses_run": "r"}}}}, resolve)
    # An area the declared run does not rank is refused before the run starts.
    alone["designs"]["tiers"] = {"deposit_bodies": _declared(run, area="Nowhere")}
    ctx = Context(spec=alone, spec_dir=tmp_path, output=tmp_path / "out", rng=None)  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="does not rank; its areas are"):
        check_body_source(ctx)
    # A declared run is bound as a link's run is: its package and its bodies' cells.
    alone["designs"]["tiers"] = {"deposit_bodies": _declared(run)}
    bound = {path.name for path in deposit_link_source_paths(alone, resolve)}
    assert "Operation_Facts.json" in bound and "body_rankings.csv" in bound
    assert any(name.endswith("_Body_Cells.parquet") for name in bound)


def test_beside_target_holes_the_deposit_body_holes_follow_them(tmp_path):
    licence, run = _hypotheses(tmp_path)
    designs, record, folder = _run(tmp_path, _model(), _spec(licence, run))
    targeted = designs["programme"].drill_hole_id.tolist()
    assert targeted
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    assert programme.drill_hole_id.tolist()[: len(targeted)] == targeted
    bodies = programme[programme.tier == DEPOSIT_BODY]
    assert len(bodies) and bodies.programme_rank.min() == len(targeted) + 1
    # With a target hole no best exploration hole is proposed.
    assert EXPLORATION not in set(programme.tier)
    assert record["tiers"][0] == TARGET and DEPOSIT_BODY in record["tiers"]


def _body(target, factor, band, rank=1):
    return DepositBody(
        target=target,
        body=target,
        area="North",
        rank=rank,
        ranked=3,
        model="m",
        label="m",
        factor=factor,
        band=band,
        depth_from_m=0.0,
        depth_to_m=10.0,
        footprint=box(0, 0, 1, 1),
    )


def test_the_view_and_the_calculation_read_one_glow_rule():
    assert [evidence_band(f, False) for f in (2.99, 3.0, 19.9, 20.0, 150.0)] == [
        "weak",
        "positive",
        "positive",
        "strong",
        "very strong",
    ]
    # A hole aims only at a body whose run ranks a deposit model first, its factor 3 or more;
    # the view glows a body by its factor alone, whatever its run ranks first.
    assert not aimed_at(evidence_band(58.0, True)) and not aimed_at(evidence_band(2.0, False))
    assert aimed_at(evidence_band(3.0, False)) and glows_in_view(58.0) and not glows_in_view(2.9)
    ordered = brightest_first(
        [
            _body("a", 4.0, "positive", 2),
            _body("b", 2.0, "weak"),
            _body("c", 47.0, "strong"),
            _body("d", 4.0, "positive", 1),
            _body("e", 58.0, "barren"),
        ]
    )
    # A body barren ground leads glows in the view, but comes after every body a hole aims at,
    # however strong its factor.
    assert [body.target for body in ordered] == ["c", "d", "a", "e", "b"]
    assert ordered[3].glows and not ordered[3].aimed


def test_a_body_is_tested_best_by_the_design_running_furthest_through_it():
    table = pd.DataFrame(
        {
            "design_id": ["x", "y", "z", "w"],
            "body_m": [80.0, 120.0, 120.0, 120.0],
            "body_core_distance_m": [0.0, 30.0, 10.0, 10.0],
            "planned_depth_m": [200.0, 250.0, 260.0, 240.0],
            "information_gain_nats": [0.1, 0.1, 0.1, 0.1],
        }
    )
    assert rank_body_designs(table).design_id.tolist() == ["w", "z", "y", "x"]


def test_a_body_barren_ground_leads_is_listed_not_drilled_however_it_glows():
    """A body whose run ranks barren ground first glows in the 3-D view where its leading factor
    is 3 or more, drawn solid as every body is: the record says it glows and that no hole aims at
    it, and the run's note lists it as not drilled; with no body a hole aims at, the note says no
    hole is proposed."""

    import pandas as pd

    from mining_pipeline.engine.workflows.drill_body_holes import _why

    barren = _body("e", 9.5, "barren")
    record = barren.record()
    assert record["glows"] is True and record["aimed_at"] is False and record["band"] == "barren"
    note = _why("run1", "North", [barren, _body("b", 2.0, "weak")], pd.DataFrame(), [record])
    assert note.startswith(
        "No deposit-body hole: no body of run1 in North glows in the 3-D view with a deposit "
        "model ranked first"
    )
    assert note.endswith(
        "Bodies that glow though their run ranks barren ground first are listed, not drilled: e."
    )
    assert "faint" not in note
    assert BARREN_LISTED == "barren ranked first: listed, not drilled"
