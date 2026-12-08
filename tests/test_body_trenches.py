"""A drill calculation trenches each deposit-hypothesis body its deposit-body holes aim at whose
top comes within a trench's reach, as ``<prefix>-DB01``: a body too shallow for a hole gets its
trench, one with a hole gets both, and the minimum information a trench must give in the
calculation's models does not drop it (``body_trenches``, ``drill_trenches``)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.drilling.body_holes import PROPOSED, TOO_SHALLOW
from mining_pipeline.core.drilling.body_trenches import BODY_TRENCH_FIELDS
from mining_pipeline.core.drilling.trench_design import TRENCH_COLUMNS
from mining_pipeline.core.drilling.trench_grounds import DEPOSIT_BODY_GROUND
from mining_pipeline.core.interpretation.target_model import target_regions
from tests.helpers import deposit_runs
from tests.test_body_holes import BARREN, BRIGHT, FAINT, PRIORS, WEAK, _cells, _spec
from tests.test_hole_tiers import GRID, GROUND, _model, _terrain

#: The bodies of North: (levels, block), z being 500 less the depth. DEEP_HOLE reaches the
#: surface and runs deep enough for a hole; SHALLOW glows within 25 m of the ground, too shallow
#: for a hole; DEEP glows below a trench's reach; BARREN_TOP and WEAK_TOP come to the surface but
#: no hole aims at them.
BODIES = {
    "IP3D-01": (BRIGHT, (400, 500, 400, 500, 350, 500)),
    "IP3D-02": (FAINT, (700, 775, 150, 225, 475, 500)),
    "IP3D-03": (FAINT, (150, 225, 700, 775, 350, 425)),
    "IP3D-04": (BARREN, (850, 925, 450, 525, 475, 500)),
    "IP3D-05": (WEAK, (150, 225, 150, 225, 475, 500)),
}


def _hypotheses(tmp_path, bodies=BODIES, priors=PRIORS):
    licence = deposit_runs.licence(tmp_path, priors)
    targets = [("area", "North", "North", box(0, 0, 1200, 1000), 0.0, 200.0, FAINT)]
    cells = {}
    for body, (levels, (x0, x1, y0, y1, z0, z1)) in bodies.items():
        name = f"run1 {body}"
        targets.append(("body", name, "North", box(x0, y0, x1, y1), 500.0 - z1, 500.0 - z0, levels))
        cells[name] = (_cells(x0, x1, y0, y1, z0, z1), 25.0)
    run = deposit_runs.hypotheses_run(tmp_path / "hypotheses", licence, targets, cells=cells)
    return licence, run


def _trenched(tmp_path, spec, name="run"):
    """The designs stage, the tiers and the trenches over a model with no target and no near
    miss, as the calculation runs them; returns the trench record and the designs folder."""

    import geopandas as gpd

    from mining_pipeline.engine.workflows.drill_targeting import Context, design_programme
    from mining_pipeline.engine.workflows.drill_tiers import hole_tiers
    from mining_pipeline.engine.workflows.drill_trenches import trench_programme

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
        terrain=_terrain,
        extent=box(0, 0, 1000, 1000),
        ground=np.full(GRID.shape[:2], GROUND),
    )
    model = _model(host=0.3, reliability=0.15)
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    targets = {"model": model, "regions": [dict(region) for region in regions]}
    holes: Any = SimpleNamespace(records=[])
    designs = design_programme(ctx, holes, targets)
    tiers = hole_tiers(ctx, targets, designs)
    found = trench_programme(ctx, targets, designs, tiers["near_misses"], tiers["deposit_bodies"])
    return found, tmp_path / name / "06_designs"


@pytest.fixture(scope="module")
def trenched(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("body_trenches")
    licence, run = _hypotheses(tmp_path)
    spec = _spec(licence, run)
    spec["designs"]["trenches"] = {"trench_id_prefix": "TR", "basis": "test"}
    return _trenched(tmp_path, spec)


def test_a_glowing_body_within_reach_is_trenched_under_its_deposit_body_code(trenched):
    found, folder = trenched
    grounds = pd.read_csv(folder / "Trench_Grounds.csv")
    bodies = grounds[grounds.ground_kind == DEPOSIT_BODY_GROUND]
    # The two glowing bodies that reach the ground; the deep one is out of reach, and the bodies
    # no hole aims at (barren ground first, or not glowing) are not trenched as bodies.
    assert sorted(bodies.body_id) == ["IP3D-01", "IP3D-02"]
    record = found["trenches"]["deposit_bodies"]
    assert "run1 IP3D-03" in record["out_of_reach"]
    assert "is one a trench reads" in record["out_of_reach"]["run1 IP3D-03"]
    assert "run1 IP3D-04" not in record["aimed_at"] and "run1 IP3D-05" not in record["aimed_at"]
    holes = pd.read_csv(folder / "Deposit_Body_Holes.csv").set_index("body")
    # The body with a hole keeps its hole's code, so its hole and trench share DB01; the body too
    # shallow for a hole takes the code after the holes' (DB02 is the deep body's hole).
    assert (
        holes.loc["IP3D-01", "status"] == PROPOSED and holes.loc["IP3D-01", "region_id"] == "DB01"
    )
    assert holes.loc["IP3D-03", "region_id"] == "DB02"
    assert holes.loc["IP3D-02", "status"] == TOO_SHALLOW
    codes = dict(zip(bodies.body_id, bodies.ground_id, strict=True))
    assert codes == {"IP3D-01": "DB01", "IP3D-02": "DB03"}
    assert set(bodies.status) == {"trenched"}
    by_code = bodies.set_index("ground_id")
    assert by_code.loc["DB01", "body_hole"] == holes.loc["IP3D-01", "hole"]
    assert by_code.loc["DB03", "body_hole_status"] == TOO_SHALLOW


def test_a_body_trench_is_proposed_though_it_settles_nothing_in_the_calculation_s_models(
    trenched,
):
    found, folder = trenched
    table = pd.read_csv(folder / "Trench_Designs.csv")
    assert list(table.columns) == [*TRENCH_COLUMNS, *BODY_TRENCH_FIELDS]
    programme = table[table.programme.astype(bool)]
    assert set(programme.trench_id) == {"TR-DB01", "TR-DB03"}
    # No realisation makes a target there, so no trench tells the calculation's models anything;
    # the body trenches are proposed all the same, each reading its body's own columns.
    assert (programme.information_gain_nats < 0.0001).all()
    assert set(programme.status) == {"proposed"}
    assert (programme.body_m > 0).all() and (programme.body_crossing_share == 1.0).all()
    shallow = programme[programme.trench_id == "TR-DB03"].iloc[0]
    assert shallow.body_id == "IP3D-02" and shallow.ground_kind == DEPOSIT_BODY_GROUND
    assert shallow.purpose.startswith("Tests deposit-hypothesis body IP3D-02")
    assert "NOT A TARGET" in shallow.purpose and f"({TOO_SHALLOW})" in shallow.purpose
    deep = programme[programme.trench_id == "TR-DB01"].iloc[0]
    assert "also drilled by" in deep.purpose
    summary = found["trenches"]
    assert "Deposit-body trenches" in summary["method"]
    assert {row["trench_id"] for row in summary["programme"]} == {"TR-DB01", "TR-DB03"}
    assert all(row["body_id"] for row in summary["programme"])
    assert "TR-DB03 across deposit body DB03 (body IP3D-02" in _note(found)


def _note(found: dict[str, Any]) -> str:
    from mining_pipeline.core.drilling.trench_settings import TrenchSearch
    from mining_pipeline.engine.workflows.drill_trenches import _note as note

    programme = found["programme"]
    return note(programme, found["trenches"]["regions"], TrenchSearch())


def test_a_run_whose_specification_names_no_deposit_bodies_trenches_as_before(tmp_path):
    licence, run = _hypotheses(tmp_path)
    found, folder = _trenched(tmp_path, _spec(licence, run, linked=False))
    table = pd.read_csv(folder / "Trench_Designs.csv")
    grounds = pd.read_csv(folder / "Trench_Grounds.csv")
    assert list(table.columns) == list(TRENCH_COLUMNS)
    assert DEPOSIT_BODY_GROUND not in set(grounds.ground_kind)
    assert "body_target" not in grounds.columns
    assert "deposit_bodies" not in found["trenches"]
    assert "Deposit-body trenches" not in found["trenches"]["method"]


def test_a_stored_layer_keeps_its_body_grounds_and_trenches_them_again(trenched):
    from mining_pipeline.core.drilling.trench_grounds import load_trench_inputs

    _, folder = trenched
    _, grounds, _ = load_trench_inputs(folder / "Trench_Layer.npz")
    bodies = [g for g in grounds if g.kind == DEPOSIT_BODY_GROUND]
    assert [g.ground_id for g in bodies] == ["DB01", "DB03"]
    assert bodies[1].record["body_id"] == "IP3D-02"


#: Bodies whose run, under BARREN_PRIORS, ranks Cu skarn first in the bright ones and barren ground
#: first in the faint ones: a bright body reaching the surface deep enough for a hole, a bright
#: one too shallow for a hole, a faint deep one and a faint one too shallow for a hole.
GROUPED = {
    "IP3D-01": (BRIGHT, (400, 500, 400, 500, 350, 500)),
    "IP3D-02": (BRIGHT, (700, 775, 150, 225, 475, 500)),
    "IP3D-03": (FAINT, (150, 225, 700, 775, 350, 425)),
    "IP3D-04": (FAINT, (850, 925, 450, 525, 475, 500)),
}


def test_a_glowing_body_barren_ground_leads_is_trenched_after_the_others_and_flagged(tmp_path):
    """The owner's decision of 8 December 2026: a body that glows though its run ranks barren
    ground first is drilled and trenched as the others are, after them, its hole and trench
    flagged; its codes follow every code of the others, so the bright bodies' hole and trench
    codes are those a run drilling only them gives (the bright shallow body's trench keeps DB02,
    and the faint deep body's hole takes DB03)."""

    from mining_pipeline.core.drilling.body_holes import BARREN_FIRST_HOLE, BARREN_FIRST_TRENCH
    from tests.test_body_holes import BARREN_PRIORS

    licence, run = _hypotheses(tmp_path, GROUPED, BARREN_PRIORS)
    spec = _spec(licence, run)
    spec["designs"]["trenches"] = {"trench_id_prefix": "TR", "basis": "test"}
    found, folder = _trenched(tmp_path, spec)
    holes = pd.read_csv(folder / "Deposit_Body_Holes.csv").set_index("body")
    assert holes.loc[["IP3D-03", "IP3D-04"], "band"].tolist() == ["barren", "barren"]
    assert holes.loc["IP3D-01", "region_id"] == "DB01" and holes.loc["IP3D-01", "hole"] == "TT-DB01"
    assert holes.loc["IP3D-02", "status"] == TOO_SHALLOW
    assert holes.loc["IP3D-03", "region_id"] == "DB03" and holes.loc["IP3D-03", "hole"] == "TT-DB03"
    assert holes.loc["IP3D-03", "body_flag"] == BARREN_FIRST_HOLE
    grounds = pd.read_csv(folder / "Trench_Grounds.csv")
    bodies = grounds[grounds.ground_kind == DEPOSIT_BODY_GROUND].set_index("body_id")
    codes = bodies.ground_id.to_dict()
    assert codes == {"IP3D-01": "DB01", "IP3D-02": "DB02", "IP3D-04": "DB04"}
    assert bodies.loc[["IP3D-01", "IP3D-02"], "body_flag"].isna().all()
    assert bodies.loc["IP3D-04", "body_flag"] == BARREN_FIRST_TRENCH
    record = found["trenches"]["deposit_bodies"]
    assert record["barren_first"] == ["run1 IP3D-03", "run1 IP3D-04"]
    trenches = pd.read_csv(folder / "Trench_Designs.csv")
    flagged = trenches[trenches.region_id == "DB04"]
    assert len(flagged) and (flagged.body_flag == BARREN_FIRST_TRENCH).all()
    assert flagged.purpose.str.contains(BARREN_FIRST_TRENCH, regex=False).all()
    programme = found["programme"]
    assert (programme[programme.region_id == "DB04"].body_flag == BARREN_FIRST_TRENCH).all()
