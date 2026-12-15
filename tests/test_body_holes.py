"""A drill calculation proposes a hole through each deposit-hypothesis body that glows in the 3-D
view and lies in the area its deposit-type link reads, brightest first, designed by the hole
search every hole is designed with; a body whose run ranks barren ground first is drilled after
the others and its hole flagged so; a body no design meeting every limit runs through keeps the
best design found with them set aside, the licence boundary held, flagged with each limit it
breaks; a body that glows and gets no hole is recorded with why, and a deposit-body hole is never
a target hole (``body_holes``, ``drill_body_holes``)."""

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
    BARREN_FIRST_HOLE,
    NO_COLLAR,
    NOT_GLOWING,
    NOT_IN_GROUND,
    PROPOSED,
    TESTED,
    TOO_SHALLOW,
    VARIANT_COLUMNS,
    DepositBody,
    brightest_first,
    rank_body_designs,
    variant_metres,
)
from mining_pipeline.core.drilling.collar_sites import BEYOND_LIMITS
from mining_pipeline.core.drilling.hole_tiers import (
    DEPOSIT_BODY,
    EXPLORATION,
    TARGET,
    TIER_CODES,
    TIERS,
    tier_of,
)
from mining_pipeline.core.interpretation.deposit_bands import evidence_band, glows_in_view
from mining_pipeline.core.interpretation.target_model import target_regions
from tests.helpers import deposit_runs
from tests.test_hole_tiers import GRID, GROUND, SPEC, _model, _terrain

#: Levels whose leading deposit model (Cu skarn under these priors) scores a weighted support ratio against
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


def _hypotheses(tmp_path, priors=PRIORS, variant_cells=()):
    """A deposit-hypotheses run of the areas North and South and the bodies above, each with its
    own cells and ``variant_cells`` its cells in its variants, as the operation writes it under
    ``priors``."""

    licence = deposit_runs.licence(tmp_path, priors)
    targets = [
        ("area", "North", "North", box(0, 0, 1200, 800), 0.0, 200.0, FAINT),
        ("area", "South", "South", box(0, 800, 1200, 1000), 0.0, 200.0, WEAK),
    ]
    cells = {}
    for body, (area, levels, (x0, x1, y0, y1, z0, z1)) in BODIES.items():
        name = f"run1 {body}"
        targets.append(("body", name, area, box(x0, y0, x1, y1), 500.0 - z1, 500.0 - z0, levels))
        cells[name] = (_cells(x0, x1, y0, y1, z0, z1), 25.0)
    run = deposit_runs.hypotheses_run(
        tmp_path / "hypotheses", licence, targets, cells=cells, variant_cells=variant_cells
    )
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
    # IP3D-01 (support ratio 15) before IP3D-02 and IP3D-04 (7.1), each through its own body,
    # named by the ground it is aimed at; IP3D-04 lies beyond the declared 400 m and keeps its
    # hole flagged (test_a_body_beyond_the_holes_limits_keeps_its_hole_flagged).
    assert bodies.body_id.tolist() == ["IP3D-01", "IP3D-02", "IP3D-04"]
    assert bodies.drill_hole_id.tolist() == ["TT-DB01", "TT-DB02", "TT-DB03"]
    assert bodies.region_id.tolist() == ["DB01", "DB02", "DB03"]
    assert bodies.body_support_ratio.iloc[0] > bodies.body_support_ratio.iloc[1] >= 3.0
    assert bodies.body_band.tolist() == ["positive"] * 3
    assert bodies.body_flag.isna().all()
    assert set(bodies.body_area) == {"North"} and set(bodies.body_model) == {"cu_au_skarn"}
    # Each runs at least the minimum target metres through its body's own cells, and says where.
    assert (bodies.body_m >= 10.0).all()
    assert (bodies.body_to_m > bodies.body_from_m).all()
    assert (bodies.ground_from_m == bodies.body_from_m).all()
    assert bodies.body_crossing_share.between(0.0, 1.0).all()
    # Each stops past its body's exit or the deepest ground the IP sees, here all of it, so at
    # the extension a hole may be drilled to; no declared plane: no true thickness.
    assert (bodies.planned_depth_m <= bodies.extension_depth_m).all()
    assert bodies.planned_depth_m.ge(bodies.body_to_m + 30.0).all()
    assert bodies.body_true_m.isna().all()
    # The deposit-body holes are the programme: no best exploration hole is proposed beside them
    # (the owner's decision of 7 December 2026).
    assert programme.tier.tolist() == [DEPOSIT_BODY] * 3
    assert programme.programme_rank.tolist() == [1, 2, 3]
    assert record["tiers"] == [DEPOSIT_BODY]
    assert record["holes_by_tier"] == {DEPOSIT_BODY: ["TT-DB01", "TT-DB02", "TT-DB03"]}
    assert not (pd.read_csv(folder / "Hole_Tier_Grounds.csv").tier == EXPLORATION).any()


def _variant(target, name, family, block, *, present=True, tests=True, topology="separate"):
    """A body's cells in one variant as the deposit-hypotheses package records them: the block
    ``(x0, x1, y0, y1, z0, z1)``'s cells, or one row with no cell where it is absent."""

    centres = _cells(*block) if present else np.full((1, 3), np.nan)
    return pd.DataFrame(
        {
            "target": target,
            "variant": name,
            "family": family,
            "present": present,
            "tests": tests,
            "topology": topology if present else None,
            "easting": centres[:, 0],
            "northing": centres[:, 1],
            "elevation_m": centres[:, 2],
            "cell_m": 25.0,
        }
    )


def test_a_body_hole_is_measured_through_each_variant_of_its_body_and_nothing_else_moves(
    tmp_path, explored
):
    """IP3D-01's hole is measured against its body in each of its variants (audit finding
    GEO-04): through a variant drawing the body's own cells it runs what it runs through the
    body; further where a variant reaches deeper; nothing through a variant whose region lies
    far off, nor where the body is absent. The holes, their order and every other table are
    those of the run that recorded no variants; a body drawn without variants is said to be."""

    body = (400, 500, 400, 500, 300, 400)
    target = "run1 IP3D-01"
    variants = [
        _variant(target, "cutoff p70", "cutoff", body, tests=False),
        _variant(target, "cutoff p80", "cutoff", body),
        _variant(target, "cutoff p95", "cutoff", (400, 500, 400, 500, 200, 400), topology="merged"),
        _variant(target, "doi", "doi", body, present=False),
        _variant(target, "member 01", "member", (900, 975, 100, 175, 300, 375)),
    ]
    licence, run = _hypotheses(tmp_path, variant_cells=variants)
    _, record, folder = _run(tmp_path, _model(host=0.3, reliability=0.15), _spec(licence, run))
    plain_record, plain = explored
    for name in ("Drill_Programme.csv", "Deposit_Body_Holes.csv", "Hole_Tier_Grounds.csv"):
        pd.testing.assert_frame_equal(pd.read_csv(folder / name), pd.read_csv(plain / name))
    measured = pd.read_csv(folder / "Deposit_Body_Hole_Variants.csv")
    assert tuple(measured.columns) == VARIANT_COLUMNS
    assert set(measured.hole) == {"TT-DB01"} and set(measured.body_target) == {target}
    by_name = measured.set_index("variant")
    own = pd.read_csv(folder / "Drill_Programme.csv").set_index("drill_hole_id").loc["TT-DB01"]
    for name in ("cutoff p70", "cutoff p80"):
        assert by_name.loc[name, "body_m"] == pytest.approx(own["body_m"])
        assert by_name.loc[name, "body_from_m"] == pytest.approx(own["body_from_m"])
    assert by_name.loc["cutoff p95", "body_m"] > own["body_m"]
    assert by_name.loc["cutoff p95", "body_to_m"] > own["body_to_m"]
    assert by_name.loc["member 01", "present"] and by_name.loc["member 01", "body_m"] == 0.0
    assert not by_name.loc["doi", "present"] and by_name.loc["doi", "variant_cells"] == 0
    assert by_name.loc["doi", "body_m"] == 0.0
    crossings = record["deposit_bodies"]["variant_crossings"]
    assert crossings["TT-DB01"] == {
        "body": target,
        "variants_tested": 4,
        "variants_present": 3,
        "variants_crossed": 2,
        "crossed_share": 0.5,
        "absent_in": ["doi"],
        "split_or_merged_in": ["cutoff p95"],
    }
    assert crossings["TT-DB02"]["why"] == "its body was drawn without variants"
    assert record["deposit_bodies"]["variant_file"] == "Deposit_Body_Hole_Variants.csv"
    # The run that recorded no variants writes the file with no row and says so of each hole.
    assert pd.read_csv(plain / "Deposit_Body_Hole_Variants.csv").empty
    assert set(plain_record["deposit_bodies"]["variant_crossings"]) == {
        "TT-DB01",
        "TT-DB02",
        "TT-DB03",
    }


def test_a_design_through_a_variant_runs_through_its_cells_alone():
    body = DepositBody(
        target="run B1", body="B1", area="A", rank=1, ranked=1, model="m", label="m",
        factor=10.0, band="strong", depth_from_m=0.0, depth_to_m=50.0,
        footprint=box(0, 0, 25, 25), centres=_cells(0, 25, 0, 25, -50, 0), cell_m=25.0,
    )  # fmt: skip
    rows = pd.DataFrame(
        [
            {"design_id": "H1", "easting": 12.5, "northing": 12.5, "rl_m": 0.0,
             "azimuth_deg": 0.0, "dip_deg": -90.0, "planned_depth_m": 200.0},
        ]
    )  # fmt: skip
    variants = pd.concat(
        [
            _variant("run B1", "deeper", "cutoff", (0, 25, 0, 25, -150, 0)),
            _variant("run B1", "gone", "doi", (0, 25, 0, 25, -50, 0), present=False),
        ]
    )
    found = variant_metres(rows, body, variants, 2.0, exact=True).set_index("variant")
    assert found.loc["deeper", "body_m"] == pytest.approx(150.0)
    assert found.loc["deeper", "body_from_m"] == pytest.approx(0.0)
    assert found.loc["deeper", "body_to_m"] == pytest.approx(150.0)
    assert found.loc["deeper", "topology"] == "separate" and found.loc["deeper", "tests"]
    assert found.loc["gone", "body_m"] == 0.0 and not found.loc["gone", "present"]


def test_a_hole_whose_run_recorded_no_variant_cells_says_so():
    from mining_pipeline.engine.workflows.drill_body_holes import _variant_crossings

    proposed = pd.DataFrame([{"drill_hole_id": "TT-DB01", "body_target": "old B1"}])
    older = SimpleNamespace(body_variant_cells=None, run_id="old")
    rows, found = _variant_crossings({"search": None}, proposed, older, [])
    assert rows == []
    assert found == {
        "TT-DB01": {
            "body": "old B1",
            "why": "old recorded no variant cells (a run written before 15 December 2026)",
        }
    }


def test_a_body_hole_stops_past_its_body_where_the_geophysics_sees_no_deeper(tmp_path):
    """The review of 9 December 2026: 70 % of Altan Jim's body-hole metres lay beyond the
    bodies' exits. Where the IP sees only its upper 100 m, a body hole stops 30 m past its
    body's exit, rounded up to 10 m; a declared plane of the mineralisation gives each hole its
    crossing angle and the true thickness of the body it crosses, which its designs are ranked
    by first."""

    import dataclasses

    licence, run = _hypotheses(tmp_path)
    model = _model(host=0.3, reliability=0.15)
    depth = GROUND - model.centres()[:, 2]
    seen = {
        name: np.where(depth < 100.0, mass, 0.0) for name, mass in model.source_target_mean.items()
    }
    model = dataclasses.replace(model, source_target_mean=seen)
    spec = _spec(licence, run)
    spec["designs"]["geometry"] = {
        "plane": {"dip_azimuth_deg": 90.0, "dip_deg": 60.0, "basis": "a declared test plane"}
    }
    _, _, folder = _run(tmp_path, model, spec)
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    bodies = programme[(programme.tier == DEPOSIT_BODY) & programme.site_flag.isna()]
    assert len(bodies)
    stop = np.ceil((bodies.body_to_m + 30.0) / 10.0) * 10.0
    assert (bodies.planned_depth_m - stop).between(0.0, 10.0).all()
    assert (bodies.extension_depth_m > bodies.planned_depth_m).any()
    assert bodies.crossing_angle_deg.notna().all()
    assert bodies.body_true_m.to_numpy() == pytest.approx(
        (bodies.body_m * bodies.true_thickness_factor).to_numpy()
    )
    options = pd.read_csv(folder / "Design_Options.csv")
    first = options[options.region_id == bodies.region_id.iloc[0]]
    assert first.body_true_m.iloc[0] == first.body_true_m[first.limits_broken == 0].max()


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
    # A body beyond the declared 400 m keeps its hole, flagged; one beyond the grid and one above
    # the minimum target depth are reported, not dropped.
    assert status["IP3D-04"] == BEYOND_LIMITS and table.loc["IP3D-04", "hole"] == "TT-DB03"
    assert status["IP3D-05"] == NOT_IN_GROUND
    assert status["IP3D-06"] == TOO_SHALLOW
    # Bodies that do not glow get no hole: one below 3, one barren ground leads.
    assert status["IP3D-07"] == status["IP3D-08"] == NOT_GLOWING
    assert "below 3" in str(table.loc["IP3D-07", "reason"])
    assert table.loc["IP3D-08", "band"] == "barren"
    assert not table.loc["IP3D-07", "glows"] and table.loc["IP3D-01", "glows"]
    bodies = record["deposit_bodies"]
    assert bodies["holes"] == ["TT-DB01", "TT-DB02", "TT-DB03"]
    assert bodies["tested_by_other_holes"] == {"run1 IP3D-03": "TT-DB01"}
    assert set(bodies["not_drilled"]) == {"run1 IP3D-05", "run1 IP3D-06"}
    assert bodies["barren_first"] == [] and bodies["barren_first_holes"] == []
    grounds = pd.read_csv(folder / "Hole_Tier_Grounds.csv")
    db = grounds[grounds.tier == DEPOSIT_BODY].set_index("region_id")
    assert db.loc["DB01", "holes"] == "TT-DB01" and db.loc["DB03", "holes"] == "TT-DB03"


def test_deposit_body_holes_keep_the_rigs_rules_and_their_separation(explored):
    from mining_pipeline.core.drilling.contracts import TrajectorySearch
    from mining_pipeline.core.drilling.planning import design_path, paths_apart

    _, folder = explored
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    # Every hole a design meeting every limit was found for: no flatter than 60 degrees below
    # horizontal, within the declared 400 m; only the kept one carries a flag.
    sited = programme[programme.site_flag.isna()]
    assert sited.drill_hole_id.tolist() == ["TT-DB01", "TT-DB02"]
    assert sited.dip_deg.between(-90.0, -60.0).all()
    assert (sited.planned_depth_m <= 400.0).all()
    search = TrajectorySearch(minimum_separation_m=50.0)
    paths = {row["drill_hole_id"]: design_path(row, search) for row in programme.to_dict("records")}
    # The deposit-body holes keep clear of each other as programme holes do.
    assert paths_apart(paths["TT-DB01"], paths["TT-DB02"], 50.0)
    options = pd.read_csv(folder / "Design_Options.csv")
    body_options = options[options.tier == DEPOSIT_BODY]
    assert (body_options.body_m >= 10.0).all()
    assert set(body_options.region_id) == {"DB01", "DB02", "DB03"}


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
    assert ", support ratio 15, positive)" in record["why"]
    summary = json.loads((folder / "Designs_Summary.json").read_text(encoding="utf-8"))
    assert summary["target_holes"] == 0 and summary["programme_holes"] == 3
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
    bodies = programme[programme.tier == DEPOSIT_BODY].set_index("body_id")
    assert bodies.index.tolist() == ["IP3D-01", "IP3D-02", "IP3D-04"]
    assert (bodies.site_flag == "too steep").all() and (bodies.terrain_slope_deg > 15.0).all()
    assert (bodies.body_m >= 10.0).all()
    # IP3D-04 lies 425-500 m below its own ground, beyond the 400 m maximum on flat ground; on
    # the slope a collar below it reaches it within the maximum, since a body hole stops past
    # the body's exit rather than past the sphere around it.
    assert (bodies.loc[["IP3D-04"], "planned_depth_m"] <= 400.0).all()
    table = pd.read_csv(folder / "Deposit_Body_Holes.csv").set_index("body")
    assert (
        table.loc[["IP3D-01", "IP3D-02", "IP3D-04"], "status"].tolist() == [NO_ACCESSIBLE_SITE] * 3
    )
    assert table.loc[["IP3D-01", "IP3D-02"], "site_flag"].tolist() == ["too steep"] * 2
    sites = pd.read_csv(folder / "Collar_Sites.csv")
    assert sites[sites.tier == DEPOSIT_BODY].fallback.any()
    assert record["no_accessible_site"] == ["TT-DB01", "TT-DB02", "TT-DB03"]
    assert record["beyond_limits"] == []
    summary = json.loads((folder / "Designs_Summary.json").read_text(encoding="utf-8"))
    kept = "HOLES KEPT WITHOUT AN ACCESSIBLE SITE (the owner's decision of 8 December 2026): "
    assert any(note.startswith(kept + "TT-DB01* (too steep") for note in summary["notes"])
    # On the flat ground of the other run, the same bodies' holes carry no flag.
    _, flat = explored
    flat_holes = pd.read_csv(flat / "Drill_Programme.csv").set_index("body_id")
    assert flat_holes.loc[["IP3D-01", "IP3D-02"], "site_flag"].isna().all()
    assert pd.read_csv(flat / "Collar_Sites.csv").fallback.eq(False).all()


def test_a_body_beyond_the_holes_limits_keeps_its_hole_flagged(explored):
    """The owner's decisions of 8 December 2026, "keep the drillhole regardless" extended to every
    limit: IP3D-04 glows 425-500 m below the ground, beyond the declared 400 m maximum, so no
    design meeting every limit runs through it. Its ground is searched once more with every limit
    but the licence boundary set aside, and the best design found is proposed, flagged with the
    limit it breaks, which every note and the hole's row name."""

    record, folder = explored
    programme = pd.read_csv(folder / "Drill_Programme.csv").set_index("drill_hole_id")
    hole = programme.loc["TT-DB03"]
    assert hole.body_id == "IP3D-04" and hole.planned_depth_m > 400.0 and hole.body_m >= 10.0
    assert hole.site_flag == "longer than the 400 m maximum"
    # The rig takes it (800 m of HQ), and it keeps clear of the holes proposed before it.
    assert hole.rig == "C1300"
    table = pd.read_csv(folder / "Deposit_Body_Holes.csv").set_index("body")
    assert table.loc["IP3D-04", "status"] == BEYOND_LIMITS
    assert table.loc["IP3D-04", "site_flag"] == "longer than the 400 m maximum"
    sites = pd.read_csv(folder / "Collar_Sites.csv").set_index("region_id")
    assert sites.loc["DB03", "limits_fallback"]
    assert as_float(sites.loc["DB03", "limits_fallback_designs"]) > 0
    assert not sites.loc[["DB01", "DB02"], "limits_fallback"].any()
    assert record["beyond_limits"] == ["TT-DB03"] and record["no_accessible_site"] == []
    summary = json.loads((folder / "Designs_Summary.json").read_text(encoding="utf-8"))
    note = next(n for n in summary["notes"] if n.startswith("HOLES KEPT BEYOND THE SEARCH'S"))
    assert "TT-DB03* (longer than the 400 m maximum; collar slope" in note
    assert "the 400 m maximum hole length, the declared rigs and the 50 m separation" in note
    assert "the licence boundary held" in note
    assert summary["collar_sites"]["maximum_length_m"] == 400.0


def test_a_body_reachable_only_from_outside_the_licence_gets_no_hole_and_says_why(tmp_path):
    """The licence boundary is never set aside: IP3D-02 lies east of a licence that ends at
    600 m east, so no design inside it reaches the body, even with every other limit set aside,
    and its row says so; the bodies inside the licence keep their holes."""

    import geopandas as gpd

    licence, run = _hypotheses(tmp_path)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(0, 0, 600, 1000)], crs="EPSG:32649"
    ).to_file(tmp_path / "boundary.gpkg")
    _, record, folder = _run(tmp_path, _model(host=0.3, reliability=0.15), _spec(licence, run))
    table = pd.read_csv(folder / "Deposit_Body_Holes.csv").set_index("body")
    assert table.loc["IP3D-02", "status"] in {NO_COLLAR, "no design runs through it"}
    assert pd.isna(table.loc["IP3D-02", "hole"])
    reason = str(table.loc["IP3D-02", "reason"])
    assert "the licence boundary, which is never set aside" in reason
    assert "even with every other limit set aside" in reason
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    assert "IP3D-02" not in set(programme.body_id)
    assert {"IP3D-01", "IP3D-04"} <= set(programme.body_id)
    assert "run1 IP3D-02" in record["deposit_bodies"]["not_drilled"]


#: Priors under which barren ground outranks Cu skarn in every faint body (support ratio 7.1,
#: posterior odds 7.1 x 0.1 / 0.8 < 1) but not in the bright one (15 x 0.1 / 0.8 > 1): the
#: factors, and so the glow, are those of the other fixtures.
BARREN_PRIORS = {"porphyry_cu_mo": 0.1, "cu_au_skarn": 0.1, "barren_lithology": 0.8}


@pytest.fixture(scope="module")
def barren_first(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("barren")
    licence, run = _hypotheses(tmp_path, BARREN_PRIORS)
    _, record, folder = _run(tmp_path, _model(host=0.3, reliability=0.15), _spec(licence, run))
    return record, folder


def test_a_glowing_body_barren_ground_leads_is_drilled_after_the_others_and_flagged(
    barren_first, explored
):
    """The owner's decision of 8 December 2026 ("include them anyway"): a body that glows though
    its run ranks barren ground first gets a deposit-body hole too, after those whose run ranks a
    deposit model first, flagged in its rows and notes; a body that does not glow gets none."""

    record, folder = barren_first
    table = pd.read_csv(folder / "Deposit_Body_Holes.csv").set_index("body")
    assert table.loc["IP3D-01", "band"] == "positive"
    assert table.loc[["IP3D-02", "IP3D-04"], "band"].tolist() == ["barren", "barren"]
    assert table.loc[["IP3D-02", "IP3D-04"], "aimed_at"].all()
    programme = pd.read_csv(folder / "Drill_Programme.csv")
    bodies = programme[programme.tier == DEPOSIT_BODY]
    assert bodies.body_id.tolist() == ["IP3D-01", "IP3D-02", "IP3D-04"]
    assert bodies.drill_hole_id.tolist() == ["TT-DB01", "TT-DB02", "TT-DB03"]
    assert pd.isna(bodies.body_flag.iloc[0])
    assert bodies.body_flag.iloc[1:].tolist() == [BARREN_FIRST_HOLE] * 2
    assert BARREN_FIRST_HOLE == (
        "barren ground ranked first; drilled on its evidence (owner's decision of 8 December 2026)"
    )
    assert table.loc["IP3D-02", "status"] == PROPOSED
    assert table.loc["IP3D-02", "body_flag"] == BARREN_FIRST_HOLE
    # A body that does not glow gets none, whatever its run ranks first.
    assert table.loc["IP3D-07", "status"] == table.loc["IP3D-08", "status"] == NOT_GLOWING
    assert not table.loc[["IP3D-07", "IP3D-08"], "aimed_at"].any()
    assert pd.isna(table.loc["IP3D-08", "body_flag"])
    bodies_record = record["deposit_bodies"]
    faint = ["IP3D-02", "IP3D-03", "IP3D-04", "IP3D-05", "IP3D-06"]
    assert bodies_record["barren_first"] == [f"run1 {body}" for body in faint]
    assert bodies_record["barren_first_holes"] == ["TT-DB02", "TT-DB03"]
    # Its note names the body by the flag in place of its band.
    assert "TT-DB02 through IP3D-02 (" in record["why"]
    assert f", support ratio 7.1, {BARREN_FIRST_HOLE})" in record["why"]
    assert "2 of them run through bodies whose run still ranks barren ground first" in record["why"]
    # The first group's hole is the hole it would be without the second: the same design as the
    # bright body's hole where every faint body ranks a deposit model first.
    _, other = explored
    before = pd.read_csv(other / "Drill_Programme.csv").set_index("drill_hole_id")
    after = programme.set_index("drill_hole_id")
    columns = ["design_id", "easting", "northing", "rl_m", "azimuth_deg", "dip_deg",
               "planned_depth_m", "body_m", "programme_rank"]  # fmt: skip
    assert [after.at["TT-DB01", c] for c in columns] == [before.at["TT-DB01", c] for c in columns]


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
    assert bodies.drill_hole_id.tolist() == ["TT-DB01", "TT-DB02", "TT-DB03"]
    assert bodies.body_id.tolist() == ["IP3D-01", "IP3D-02", "IP3D-04"]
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


def test_switching_exploration_off_changes_no_run_that_drills_the_glowing_bodies(
    explored, tmp_path
):
    """A run whose deposit-body holes are its only holes proposes no best exploration hole
    beside them, so switching the tier off (``designs.tiers.exploration_holes`` 0, with its
    basis) changes nothing it writes but the record of its settings."""

    from tests.test_hole_tiers import OFF

    record, folder = explored
    licence, run = _hypotheses(tmp_path)
    spec = _spec(licence, run)
    spec["designs"]["tiers"] = OFF
    _, off, off_folder = _run(tmp_path, _model(host=0.3, reliability=0.15), spec)
    assert off["tiers"] == [DEPOSIT_BODY] and off["holes"] == record["holes"]
    tables = sorted(path.name for path in folder.iterdir() if path.suffix == ".csv")
    assert tables == sorted(path.name for path in off_folder.iterdir() if path.suffix == ".csv")
    for name in tables:
        assert (folder / name).read_bytes() == (off_folder / name).read_bytes(), name
    assert off["settings"] == {**record["settings"], "exploration_holes": 0}
    assert off["why"] == record["why"] and off["grounds"] == record["grounds"]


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
    # A hole aims at every body the view glows, by its ratio alone, whatever its run ranks
    # first (the owner's decision of 8 December 2026).
    assert _body("e", 58.0, "barren").aimed and _body("c", 3.0, "positive").aimed
    assert not _body("b", 2.0, "weak").aimed and not _body("f", 2.0, "barren").aimed
    assert glows_in_view(58.0) and not glows_in_view(2.9)
    ordered = brightest_first(
        [
            _body("a", 4.0, "positive", 2),
            _body("b", 2.0, "weak"),
            _body("c", 47.0, "strong"),
            _body("d", 4.0, "positive", 1),
            _body("e", 58.0, "barren"),
            _body("g", 3.5, "barren"),
        ]
    )
    # A glowing body barren ground leads comes after every body whose run ranks a deposit model
    # first, however strong its ratio; a body that does not glow comes last.
    assert [body.target for body in ordered] == ["c", "d", "a", "e", "g", "b"]
    assert ordered[3].aimed and ordered[3].barren_first and not ordered[0].barren_first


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
    # Where the limits were set aside, the design breaking fewest of the hole's limits comes
    # first, however far it runs through the body; what a collar breaks does not count.
    flags = {
        "x": None,
        "y": "too steep",
        "z": "longer than the 400 m maximum; within 50 m of TT-DB01",
        "w": "longer than the 400 m maximum",
    }
    flagged = table.assign(site_flag=table.design_id.map(flags))
    assert rank_body_designs(flagged).design_id.tolist() == ["y", "x", "w", "z"]


def test_a_glowing_body_barren_ground_leads_is_aimed_at_and_flagged_as_such():
    """A body whose run ranks barren ground first and that glows is one a hole aims at, its row
    flagged; one that does not glow is not, and carries no flag; with no glowing body, the note
    says no body glows."""

    from mining_pipeline.core.drilling.body_holes import (
        BARREN_FIRST_TRENCH,
        BODY_FLAG,
        body_evidence,
        body_flag,
    )
    from mining_pipeline.engine.workflows.drill_body_holes import _why

    barren = _body("e", 9.5, "barren")
    record = barren.record()
    assert record["glows"] is True and record["aimed_at"] is True and record["band"] == "barren"
    assert record[BODY_FLAG] == BARREN_FIRST_HOLE
    assert body_flag(barren, trench=True) == BARREN_FIRST_TRENCH
    assert BARREN_FIRST_TRENCH == (
        "barren ground ranked first; trenched on its evidence (owner's decision of 8 December 2026)"
    )
    faint = _body("f", 2.0, "barren")
    assert faint.record()["aimed_at"] is False and faint.record()[BODY_FLAG] is None
    assert body_flag(_body("c", 47.0, "strong")) is None
    # A hole's pages name its body by the flag in place of its band.
    row = {"body_id": "e", "body_model_label": "m", "body_support_ratio": 9.5, "body_band": "barren",
           BODY_FLAG: BARREN_FIRST_HOLE}  # fmt: skip
    assert body_evidence(row) == f"e (m, support ratio 9.5, {BARREN_FIRST_HOLE})"
    assert body_evidence({**row, BODY_FLAG: None}) == "e (m, support ratio 9.5, barren)"
    note = _why("run1", "North", [faint, _body("b", 2.0, "weak")], pd.DataFrame(), [])
    assert note.startswith("No deposit-body hole: no body of run1 in North glows in the 3-D view")
    assert "listed, not drilled" not in note
