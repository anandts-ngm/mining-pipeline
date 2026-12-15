"""How deep a deposit-hypothesis body lies and how big it is: measured once on its own cells and
the ground (``core.interpretation.body_dimensions``), as the body inventory measures depths, and
given by the deposit-hypotheses package, the 3-D view and the drill and trench packages."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from shapely import affinity
from shapely.geometry import box

from mining_pipeline.core.interpretation import body_dimensions as bd
from tests.helpers import deposit_runs
from tests.helpers.browser import require_node, run_node, viewer_scripts

CELL = 25.0
PRIORS = {"porphyry_cu_mo": 0.25, "cu_au_skarn": 0.25, "barren_lithology": 0.5}


def _block(columns_east: int, columns_north: int, layers: int, *, top: float = 1000.0):
    """Cells of a box ``columns_east`` by ``columns_north`` columns and ``layers`` deep, its top
    face at ``top`` m."""

    return np.array(
        [
            (684_912.5 + CELL * i, 5_451_912.5 + CELL * j, top - CELL / 2 - CELL * k)
            for i in range(columns_east)
            for j in range(columns_north)
            for k in range(layers)
        ]
    )


def test_a_box_of_cells_measures_its_volume_depths_height_thickness_and_plan():
    points = _block(10, 4, 3)
    # The ground lies 10 m above the body's top face everywhere.
    found = bd.of_cells(points, CELL, depths=1010.0 - points[:, 2])
    assert found.measured_on == bd.CELLS and found.cells == 120 and found.cell_m == CELL
    assert found.volume_m3 == pytest.approx(120 * CELL**3)
    assert (found.depth_to_top_m, found.depth_to_base_m) == pytest.approx((10.0, 85.0))
    assert found.depth_basis == bd.DEPTH_FROM_CELLS
    assert found.vertical_extent_m == pytest.approx(75.0)
    assert found.mean_vertical_thickness_m == pytest.approx(75.0)
    assert found.plan_area_m2 == pytest.approx(40 * CELL**2)
    assert (found.plan_length_m, found.plan_width_m) == pytest.approx((250.0, 100.0))
    # Longest east-west, so its long axis bears 90 degrees; turned, it bears 0.
    assert found.long_axis_bearing_deg == pytest.approx(90.0)
    turned = bd.of_cells(_block(4, 10, 3), CELL)
    assert turned.long_axis_bearing_deg == pytest.approx(0.0)
    assert turned.depth_to_top_m is None and turned.depth_basis.startswith("not measured")
    words = bd.dimension_words(found)
    assert words.startswith(
        "120 cells of 25 m (1,875,000 m3); from 10.0 m to 85.0 m below ground; 75 m high from its "
        "highest cell top to its lowest cell base, 75 m thick"
    )
    # On level ground the height is the depths' difference, so nothing more is said of it.
    assert "in elevation" not in words
    assert "250 m long and 100 m wide in plan, its long axis bearing 90 degrees" in words


def test_a_body_reaching_the_ground_on_a_slope_says_why_its_height_exceeds_its_depths():
    """A body two cells deep whose top cells stand partly above the ground: its top is at the
    surface, and where its base lies less deep than its cells are high, the words say the height
    is read in elevation and each depth from the ground over its own cell."""

    points = np.array(
        [(0.0, 0.0, 1000.0 - CELL / 2 - CELL * k) for k in range(2)]
        + [(CELL, 0.0, 1000.0 - CELL / 2 - CELL * k) for k in range(2)]
    )
    # Ground 7.3 m below the top face over the first column and 5 m above it over the second.
    ground = np.array([992.7, 992.7, 1005.0, 1005.0])
    found = bd.of_cells(points, CELL, depths=ground - points[:, 2])
    assert found.depth_to_top_m == 0.0
    assert found.depth_to_base_m == pytest.approx(55.0)
    assert found.vertical_extent_m == pytest.approx(50.0)
    words = bd.dimension_words(found)
    assert "from the ground surface to 55.0 m below ground" in words
    assert "0.0 to" not in words
    # Its base lies deeper than its cells are high here, so the words say nothing more.
    assert "in elevation" not in words
    level = bd.of_cells(points[:2], CELL, depths=ground[:2] - points[:2, 2])
    assert (level.depth_to_top_m, level.depth_to_base_m) == pytest.approx((0.0, 42.7))
    words = bd.dimension_words(level)
    assert words.startswith(
        "2 cells of 25 m (31,250 m3); from the ground surface to 42.7 m below ground; 50 m high "
        "from its highest cell top to its lowest cell base (in elevation, while each depth is from "
        "the ground over its own cell)"
    )


def test_a_diagonal_body_bears_along_its_diagonal_and_a_round_one_has_no_long_axis():
    diagonal = np.array(
        [(CELL * i, CELL * (i + s), 0.0) for i in range(12) for s in (0, 1)], dtype=float
    )
    found = bd.of_cells(diagonal, CELL)
    assert found.long_axis_bearing_deg == pytest.approx(45.0, abs=1.0)
    assert found.plan_length_m > 3 * found.plan_width_m
    # A footprint less than 1.3 times longer than wide has no long axis: 4 by 4 has none, 4 by 3
    # (1.33) has one.
    assert bd.of_cells(_block(4, 4, 1), CELL).long_axis_bearing_deg is None
    assert bd.of_cells(_block(4, 3, 1), CELL).long_axis_bearing_deg == pytest.approx(90.0)
    assert "nearly round, with no long axis" in bd.dimension_words(
        bd.of_cells(_block(4, 4, 1), CELL)
    )
    one = bd.of_cells([[0.0, 0.0, 0.0]], CELL)
    assert (one.plan_length_m, one.plan_width_m, one.long_axis_bearing_deg) == (CELL, CELL, None)
    assert one.mean_vertical_thickness_m == CELL
    # A sheet dipping east: three cells thick vertically in every column, five columns wide.
    sheet = np.array(
        [
            (CELL * i, CELL * j, -CELL * (i + k))
            for i in range(5)
            for j in range(8)
            for k in range(3)
        ]
    )
    dipping = bd.of_cells(sheet, CELL)
    assert dipping.mean_vertical_thickness_m == pytest.approx(3 * CELL)
    assert dipping.vertical_extent_m == pytest.approx(7 * CELL)


def test_the_depths_are_the_body_inventory_s_on_the_same_cells_and_ground():
    """``of_cells`` reads depths as ``target_geometry.measure_body`` reads them from the
    inventory's depth cube, so the deposit-hypotheses package and the inventory agree."""

    from mining_pipeline.core.interpretation import target_geometry as tg
    from mining_pipeline.core.interpretation.body_inventory import Lattice

    origin, shape = (684_000.0, 5_451_000.0, 800.0), (8, 6, 7)
    lattice = Lattice(origin, CELL, shape)
    xs, ys, zs = (origin[axis] + (np.arange(shape[2 - axis]) + 0.5) * CELL for axis in range(3))
    z, y, x = np.meshgrid(zs, ys, xs, indexing="ij")
    # Sloping ground, 1,000 m at the western edge falling 0.2 m a metre eastwards.
    ground = 1000.0 - 0.2 * (x - origin[0])
    depth_cube = ground - z
    mask = np.zeros(shape, dtype=bool)
    mask[3:7, 1:4, 2:6] = True
    # Its top reaches above the ground in the east, where the top is read as 0.
    mask[7, 2, 5] = True
    grid = np.where(mask, 1.0, 0.0)
    measured = tg.measure_body(
        mask,
        grid,
        origin=origin,
        cell=CELL,
        terrain_of=None,
        doi=None,
        doi_threshold=0.2,
        depth_below_surface=depth_cube,
    )
    found = bd.of_cells(lattice.centres(mask), CELL, depths=depth_cube[mask])
    assert found.depth_to_top_m == pytest.approx(max(0.0, measured["depth_to_top_m"]))
    assert found.depth_to_base_m == pytest.approx(measured["depth_to_bottom_m"])
    assert found.vertical_extent_m == pytest.approx(measured["vertical_extent_m"])
    assert found.volume_m3 == pytest.approx(measured["volume_m3"])
    # The same ground given as a terrain gives the same depths.
    terrain = bd.of_cells(
        lattice.centres(mask), CELL, terrain_of=lambda e, n: 1000.0 - 0.2 * (e - origin[0])
    )
    assert terrain.depth_to_top_m == pytest.approx(found.depth_to_top_m)
    assert terrain.depth_to_base_m == pytest.approx(found.depth_to_base_m)


def test_a_body_without_cells_is_measured_as_the_prism_of_its_footprint():
    footprint = affinity.rotate(box(0.0, 0.0, 50.0, 200.0), -30.0, origin="centroid")
    found = bd.of_footprint(footprint, 12.0, 80.0)
    assert found.measured_on == bd.FOOTPRINT and found.basis == bd.PRISM_BASIS
    assert found.cells is None and found.volume_m3 is None
    assert found.vertical_extent_m is None and found.mean_vertical_thickness_m is None
    assert (found.depth_to_top_m, found.depth_to_base_m) == (12.0, 80.0)
    assert found.plan_area_m2 == pytest.approx(10_000.0)
    # Turned 30 degrees clockwise, the 200 m side bears 30 degrees.
    assert found.plan_length_m == pytest.approx(200.0, abs=6.0)
    assert found.plan_width_m == pytest.approx(50.0, abs=6.0)
    assert found.long_axis_bearing_deg == pytest.approx(30.0, abs=1.0)
    words = bd.dimension_words(found)
    assert words.startswith("Read as the prism of its footprint (its run recorded no cells)")
    assert "its volume and thickness are not measured" in words


def test_no_cells_or_no_size_is_refused():
    with pytest.raises(ValueError, match="at least one cell"):
        bd.of_cells(np.empty((0, 3)), CELL)
    with pytest.raises(ValueError, match="positive size"):
        bd.of_cells([[0.0, 0.0, 0.0]], 0.0)


# ---- the deposit-hypotheses package ----------------------------------------------------------
def _run(tmp_path: Path) -> Path:
    """A run of three bodies: one whose cells carry their depths, one whose cells carry none
    (recorded top and base 5 and 80 m) and one with no cells, a prism."""

    licence = deposit_runs.licence(tmp_path, PRIORS)
    points = _block(10, 4, 3)
    footprint = box(684_900, 5_451_900, 685_150, 5_452_000)
    levels = {"magnetic": ["direct"]}
    targets = [
        ("area", "Belt", "Belt", box(684_000, 5_451_000, 686_000, 5_453_000), 0.0, 200.0, levels),
        ("body", "run B-01", "Belt", footprint, 10.0, 85.0, {"ip": ["chargeable_conductive"]}),
        ("body", "run B-02", "Belt", footprint, 5.0, 80.0, levels),
        ("body", "run B-03", "Belt", box(684_900, 5_451_900, 684_950, 5_452_100), 20.0, 90.0,
         levels),
    ]  # fmt: skip
    return deposit_runs.hypotheses_run(
        tmp_path / "hypotheses",
        licence,
        targets,
        cells={"run B-01": (points, CELL, 1010.0 - points[:, 2]), "run B-02": (points, CELL)},
    )


def test_the_package_gives_every_body_s_dimensions_beside_its_ranking(tmp_path):
    import geopandas as gpd
    from openpyxl import load_workbook

    from mining_pipeline.products.deposit_hypotheses import (
        DIMENSION_COLUMNS,
        LAYER_DIMENSIONS,
        read_results,
    )

    run = _run(tmp_path)
    package = run / "package"
    table = pd.read_csv(package / "tables" / "body_dimensions.csv")
    assert list(table.columns) == list(DIMENSION_COLUMNS)
    rows = {row["body"]: row for row in table.to_dict("records")}
    assert set(rows) == {"B-01", "B-02", "B-03"}
    first, second, prism = rows["B-01"], rows["B-02"], rows["B-03"]
    assert (first["cells"], first["volume_m3"]) == (120, round(120 * CELL**3))
    assert (first["depth_to_top_m"], first["depth_to_base_m"]) == (10.0, 85.0)
    assert first["depth_basis"] == bd.DEPTH_FROM_CELLS
    assert (first["plan_length_m"], first["plan_width_m"]) == (250.0, 100.0)
    assert first["long_axis_bearing_deg"] == 90.0
    assert (first["vertical_extent_m"], first["mean_vertical_thickness_m"]) == (75.0, 75.0)
    assert first["area"] == "Belt" and first["area_ranked"] == 3
    assert first["leading_label"] and first["evidence"] in {"weak", "positive", "barren"}
    assert first["dimensions"].startswith("120 cells of 25 m")
    # Cells without depths take the top and base the run recorded.
    assert (second["depth_to_top_m"], second["depth_to_base_m"]) == (5.0, 80.0)
    assert second["depth_basis"] == bd.DEPTH_RECORDED
    # No cells: the prism of its footprint, its volume not given.
    assert prism["measured_on"] == bd.FOOTPRINT and math.isnan(prism["volume_m3"])
    assert (prism["plan_length_m"], prism["plan_width_m"]) == pytest.approx((200, 50), abs=6)
    cells = pd.read_parquet(next(package.glob("*_Body_Cells.parquet")))
    assert "depth_m" in cells and cells[cells.target == "run B-01"]["depth_m"].notna().all()
    assert cells[cells.target == "run B-02"]["depth_m"].isna().all()
    layer = gpd.read_file(next(package.glob("*.gpkg")), layer="bodies")
    assert set(LAYER_DIMENSIONS) <= set(layer.columns)
    assert layer.set_index("target").loc["run B-01", "plan_length_m"] == 250.0
    workbook = load_workbook(next(package.glob("*.xlsx")), read_only=True)
    assert {"body_dimensions", "dimension_notes"} <= set(workbook.sheetnames)
    summary = next(package.glob("*_Summary.md")).read_text(encoding="utf-8")
    assert "## Body dimensions" in summary and bd.ANOMALY_STATEMENT in summary
    facts = json.loads(next(package.glob("*_Facts.json")).read_text(encoding="utf-8"))
    assert facts["body_dimensions"]["statement"] == bd.ANOMALY_STATEMENT
    bodies = {item["name"]: item for item in facts["bodies"]}
    assert bodies["run B-01"]["dimensions"]["plan_width_m"] == 100.0
    # Read back, the run gives the same table.
    again = read_results(run).dimensions()
    assert again["plan_length_m"].tolist() == table["plan_length_m"].tolist()


def test_a_run_s_dimensions_are_read_as_it_sealed_them(tmp_path):
    """A run since 2 December 2026 is read from the dimensions table it sealed, so a package
    citing it gives the sizes the run's own package gives even after the way a body is measured
    changes; measured again by the code that wrote it, the table is the same, value for value."""

    from mining_pipeline.products import deposit_hypotheses as dh

    run = _run(tmp_path)
    table = run / "package" / dh.DIMENSIONS_TABLE
    sealed = dh.read_results(run).dimensions()
    assert sealed.attrs["basis"] == dh.DIMENSIONS_SEALED
    kept = table.rename(table.with_suffix(".kept"))
    again = dh.read_results(run).dimensions()
    assert again.attrs["basis"] == dh.DIMENSIONS_MEASURED
    pd.testing.assert_frame_equal(sealed, again, check_exact=True)
    # A sealed size is what is read, never one measured again.
    changed = pd.read_csv(kept)
    changed.loc[changed["body"] == "B-01", "plan_length_m"] = 999.0
    changed.to_csv(table, index=False)
    read = dh.read_results(run).dimensions().set_index("body")
    assert read.loc["B-01", "plan_length_m"] == 999.0
    assert read.attrs["basis"] == dh.DIMENSIONS_SEALED


def test_a_run_written_before_its_cells_carried_depths_or_before_it_had_cells_is_read(tmp_path):
    """A run of 20 November to 1 December 2026 sealed no dimensions table and recorded cells
    without depths, and one before 20 November no cells either: both are measured again, the
    first taking the top and base it recorded, the second read as prisms, and neither fails."""

    from mining_pipeline.products.deposit_hypotheses import (
        DIMENSIONS_MEASURED,
        DIMENSIONS_TABLE,
        read_results,
    )

    run = _run(tmp_path)
    (run / "package" / DIMENSIONS_TABLE).unlink()
    path = next((run / "package").glob("*_Body_Cells.parquet"))
    pd.read_parquet(path).drop(columns="depth_m").to_parquet(path, index=False)
    table = read_results(run).dimensions().set_index("body")
    assert table.attrs["basis"] == DIMENSIONS_MEASURED
    assert table.loc["B-01", "depth_basis"] == bd.DEPTH_RECORDED
    assert (table.loc["B-01", "depth_to_top_m"], table.loc["B-01", "depth_to_base_m"]) == (
        10.0,
        85.0,
    )
    path.unlink()
    table = read_results(run).dimensions().set_index("body")
    assert set(table["measured_on"]) == {bd.FOOTPRINT}
    assert table["volume_m3"].isna().all() and table["plan_length_m"].notna().all()


def test_an_inventory_body_s_cells_carry_the_ground_its_depths_were_measured_on(tmp_path):
    """Drawn by the body inventory from a model, each body's cells carry their depth below the
    model's ground, and the package measures the depths the run recorded from them."""

    from mining_pipeline.products.deposit_hypotheses import read_results
    from tests.helpers.coincidence import joint_ip_run, magnetic_run
    from tests.test_scene_deposits import CHARGEABLE, EPSG, MAGNETIC, ORIGIN, _hypotheses

    magnetic = magnetic_run(tmp_path / "mag", ORIGIN, MAGNETIC)
    chargeable = joint_ip_run(tmp_path / "ip", ORIGIN, CHARGEABLE, epsg=EPSG, graded=True)
    run = read_results(_hypotheses(tmp_path, magnetic, chargeable))
    assert run.body_cells is not None and run.body_cells["depth_m"].notna().all()
    table = run.dimensions().set_index("target")
    layer = run.bodies.set_index("target")
    for target, row in table.iterrows():
        assert row["depth_basis"] == bd.DEPTH_FROM_CELLS
        assert row["depth_to_top_m"] == pytest.approx(layer.loc[target, "depth_from_m"], abs=0.05)
        assert row["depth_to_base_m"] == pytest.approx(layer.loc[target, "depth_to_m"], abs=0.05)
        assert np.isfinite(row["level"]) and np.isfinite(row["peak"]) and row["unit"]
    chargeable_body = table.loc["ip IP3D-01"]
    assert (chargeable_body["plan_length_m"], chargeable_body["plan_width_m"]) == (300.0, 100.0)
    assert chargeable_body["long_axis_bearing_deg"] == 0.0
    # The body inventory gives each of these bodies the same volume.
    from mining_pipeline.engine.workflows.deposit_hypotheses import read_ip, read_magnetics

    notes: list[str] = []
    _cells, magnetic_bodies, _facts = read_magnetics([magnetic], ("SCALAR",), notes)
    _cells, _resistivity, chargeable_bodies, _facts = read_ip([chargeable], (), EPSG, notes)
    drawn = {
        f"{run_id} {body.body_id}": body
        for _label, run_id, body in (*magnetic_bodies, *chargeable_bodies)
    }
    assert set(drawn) == set(table.index)
    for target, body in drawn.items():
        # The operation draws the base bodies of either kind alone, no variant: what it reads of
        # them is the same with or without the variants (test_body_inventory).
        assert body.variants == []
        assert body.record["volume_m3"] == pytest.approx(table.loc[target, "volume_m3"])
        assert body.ranges["volume_m3"]["base"] == pytest.approx(table.loc[target, "volume_m3"])


# ---- the drill and trench packages ------------------------------------------------------------
def _scene(sizes: dict | None):
    crossed = [
        {"target": "run B-09", "body": "B-09", "model": "Polymetallic vein", "band": "barren",
         "from_m": 90.0, "to_m": 110.0}
    ]  # fmt: skip
    hole = {
        "programme": True,
        "tier": "deposit body",
        "name": "DH-DB01",
        "field_id": "drill/DH-DB01",
        "design_id": "DB01-0001",
        "region_id": "DB01",
        # Collared 50 m west of the bodies' cells, heading east down through their top 75 m.
        "collar": (684_950.0, 5_451_950.0, 1010.0),
        "azimuth_grid": 90.0,
        "dip": -60.0,
        "length": 200.0,
        "row": {
            "body_target": "run B-01", "body_id": "B-01", "body_area": "Belt", "body_rank": 1,
            "body_ranked": 3, "body_model_label": "Greisen Sn-W", "body_support_ratio": 17.86,
            "body_band": "positive", "body_from_m": 0.0, "body_to_m": 80.0,
            "ground_from_m": 0.0, "ground_to_m": 80.0, "bodies_crossed": json.dumps(crossed),
            "hit_fraction": 0.0,
        },
    }  # fmt: skip
    target = {
        **hole, "tier": "target", "name": "DH-01", "field_id": "drill/DH-01",
        "design_id": "TV01-0001",
        "row": {"hit_fraction": 0.5},
    }  # fmt: skip
    trench = {
        "programme": True,
        "kind": "deposit body",
        "name": "TR-DB01",
        "field_id": "drill/TR-DB01",
        "row": {
            "design_id": "DB01-TR01", "body_target": "run B-01", "body_id": "B-01",
            "body_area": "Belt", "body_area_rank": 1, "body_area_ranked": 3,
            "body_model_label": "Greisen Sn-W", "body_support_ratio": 17.86,
            "body_band": "positive", "body_m": 138.6, "length_m": 221.3,
            "body_hole": "DH-DB01",
        },
    }  # fmt: skip
    return SimpleNamespace(
        title="Test",
        run_id="drill",
        designs=[target, hole],
        trench_designs=[
            trench,
            {**trench, "kind": "target", "name": "TR-01", "field_id": "drill/TR-01"},
        ],
        deposit_bodies=sizes,
        deposit_bodies_run="hypotheses" if sizes else None,
    )


def _sizes() -> dict:
    found = bd.of_cells(_block(10, 4, 3), CELL, depths=np.full(120, 50.0)).record()
    return {"run B-01": {**found, "target": "run B-01", "body": "B-01"}}


def test_the_drill_package_names_each_body_a_deposit_body_hole_tests_and_where_it_passes():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from mining_pipeline.core.drilling.package_tiers import body_size_lines
    from mining_pipeline.products import drill_package_bodies as bodies
    from mining_pipeline.products.package_pages import table_pages

    S = _scene(_sizes())
    table = bodies.hole_bodies(S)
    assert table["drill_hole_id"].tolist() == ["DH-DB01", "DH-DB01"]
    assert table["field_id"].tolist() == ["drill/DH-DB01", "drill/DH-DB01"]
    assert table["role"].tolist() == ["aimed at", "also crosses"]
    aimed, also = table.to_dict("records")
    assert (aimed["enters_m"], aimed["leaves_m"], aimed["metres_inside"]) == (0.0, 80.0, 80.0)
    assert aimed["leaves_vertical_m"] == pytest.approx(80.0 * math.sin(math.radians(60.0)), 0.1)
    assert (aimed["plan_length_m"], aimed["plan_width_m"]) == (250.0, 100.0)
    assert aimed["depth_to_top_m"] == pytest.approx(37.5) and aimed["cells"] == 120
    # A body the hole crosses beside the one it tests, whose size the package was not given.
    assert (also["body"], also["enters_m"], also["leaves_m"]) == ("B-09", 90.0, 110.0)
    assert pd.isna(also["plan_length_m"])
    page = bodies.hole_bodies_page(S, table)
    assert page is not None and page[2][0]["plan"] == "250 x 100; 90"
    assert page[2][1]["plan"] == "not given"
    figures = table_pages(*page[:3], subtitle=page[3])
    assert figures
    for figure in figures:
        plt.close(figure)
    # That the sizes are an anomaly's, with no tonnage, is said once, in the Methods: not on the
    # bodies page, nor on the hole's design page (the owner's decision of 3 December 2026).
    method = bodies.dimensions_method(S, "holes")
    assert len(method) == 1 and "hypotheses" in method[0] and bd.ANOMALY_STATEMENT in method[0]
    assert "tonnage" not in page[3]
    lines = body_size_lines(S, S.designs[1], lambda text: [text])
    assert lines == [f"THE BODY: B-01: {bd.dimension_words(_sizes()['run B-01'])}"]
    assert lines[0].startswith("THE BODY: B-01: 120 cells of 25 m") and "tonnage" not in lines[0]
    assert body_size_lines(_scene(None), S.designs[1], lambda text: [text]) == []
    assert body_size_lines(S, S.designs[0], lambda text: [text]) == []
    # Without the run's dimensions the table still names the bodies and where the hole passes.
    bare = bodies.hole_bodies(_scene(None))
    assert bare["enters_m"].tolist() == [0.0, 90.0] and bare["plan_length_m"].isna().all()
    assert bodies.dimensions_method(_scene(None), "holes") == []


def test_the_trench_package_names_each_body_a_deposit_body_trench_crosses():
    from mining_pipeline.products import drill_package_bodies as bodies

    S = _scene(_sizes())
    table = bodies.trench_bodies(S)
    assert table["trench"].tolist() == ["TR-DB01"]
    assert table["field_id"].tolist() == ["drill/TR-DB01"]
    row = table.iloc[0]
    assert (row["metres_across"], row["trench_length_m"], row["also_drilled_by"]) == (
        138.6,
        221.3,
        "DH-DB01",
    )
    assert (row["plan_length_m"], row["mean_vertical_thickness_m"]) == (250.0, 75.0)
    page = bodies.trench_bodies_page(S, table)
    assert page is not None and page[2][0]["across"] == "139 of 221"
    assert bodies.dimensions_method(S, "trenches")
    assert bodies.trench_bodies_page(S, table.iloc[:0]) is None


def test_the_packages_read_and_bind_the_run_the_deposit_body_tier_read(tmp_path):
    from mining_pipeline.engine.workflows.drill_package import _deposit_bodies, source_paths

    run = _run(tmp_path)
    spec = {
        "designs": {
            "tiers": {"deposit_bodies": {"hypotheses_run": str(run), "area": "Belt", "basis": "t"}}
        }
    }
    bound = {path.name for path in source_paths(spec, tmp_path)}
    assert {
        "Operation_Facts.json",
        "Test_licence_Deposit_Hypotheses_Body_Cells.parquet",
        "body_dimensions.csv",
    } <= bound
    scene = _scene(None)
    scene.spec, scene.resolve, scene.notes, scene.inputs = spec, Path, [], []
    _deposit_bodies(scene)
    assert set(scene.deposit_bodies) == {"run B-01", "run B-02", "run B-03"}
    assert scene.deposit_bodies["run B-01"]["plan_length_m"] == 250.0
    assert scene.deposit_bodies_run == "hypotheses"
    # The sizes are the run's sealed table's, which the package binds; no note is needed.
    assert {path.name for _, path, _ in scene.inputs} >= {
        "Test_licence_Deposit_Hypotheses_Body_Cells.parquet",
        "body_dimensions.csv",
    }
    assert not scene.notes
    # The trench package names what a body trench's logging looks for from the models the run
    # ranks for its body, barren ground among them, and draws the body's plan footprint.
    ranked = scene.deposit_rankings["run B-01"]
    assert [model["rank"] for model in ranked] == sorted(model["rank"] for model in ranked)
    assert any(model["barren"] for model in ranked) and any(not m["barren"] for m in ranked)
    assert set(scene.deposit_footprints) == {"run B-01"}
    assert scene.deposit_footprints["run B-01"].bounds == (684_900, 5_451_900, 685_150, 5_452_000)
    # Every drawn hole's page names each body its planned path crosses, whatever its tier, read as
    # the drill calculation, the deposit check and the 3-D view read a hole against a body: here
    # the target hole's path crosses B-01's and B-02's cells, 1000 to 925 m, from about 11.5 to
    # 98 m along it, and passes beside the prism B-03.
    from mining_pipeline.products.drill_package_bodies import crossing_lines

    for name in ("TV01-0001", "DB01-0001"):
        stretches = scene.body_crossings[name]
        assert [item["body"] for item in stretches] == ["B-01", "B-02"]
        for item in stretches:
            assert (item["from_m"], item["to_m"]) == pytest.approx((11.5, 98.1), abs=2.5)
    assert {"run B-01", "run B-02"} <= set(scene.deposit_body_cells)
    target = scene.designs[0]
    lines = crossing_lines(scene, target, lambda text: [f"  {text}"])
    assert lines[0] == "DEPOSIT-HYPOTHESIS BODIES ON ITS PLANNED PATH"
    assert lines[1].startswith("  B-01 (") and "m along the hole" in lines[1]
    assert crossing_lines(scene, {**target, "design_id": "none"}, lambda text: [text])[1] == (
        "none: it passes through no body of hypotheses"
    )
    # A run that is gone is noted, not read.
    gone = _scene(None)
    missing = {"designs": {"tiers": {"deposit_bodies": {**spec["designs"]["tiers"][
        "deposit_bodies"], "hypotheses_run": str(tmp_path / "gone")}}}}  # fmt: skip
    gone.spec, gone.resolve, gone.notes, gone.inputs = missing, Path, [], []
    _deposit_bodies(gone)
    assert gone.deposit_bodies is None and "not there" in gone.notes[0]
    # A run written before it sealed its dimensions is measured again, and the package says so.
    from mining_pipeline.products.deposit_hypotheses import DIMENSIONS_TABLE

    (run / "package" / DIMENSIONS_TABLE).unlink()
    older = _scene(None)
    older.spec, older.resolve, older.notes, older.inputs = spec, Path, [], []
    _deposit_bodies(older)
    assert older.deposit_bodies is not None
    assert older.deposit_bodies["run B-01"]["plan_length_m"] == 250.0
    assert len(older.notes) == 1 and "measured again" in older.notes[0]


# ---- the 3-D view --------------------------------------------------------------------------------
def test_the_view_gives_a_deposit_body_s_size_and_depth_in_both_languages(tmp_path):
    node = require_node("a deposit body's size and depth")
    checks = r"""
const assert=require('node:assert/strict');
const lead={rank:1,model:'greisen',label:'Greisen Sn-W',barren:false,support_ratio_vs_barren:17.86,factor_text:'18',relative_weight:0.38};
const deposit={run:'r',target:'r IP3D-03',body:'IP3D-03',area:'BT-1',rank:2,ranked:20,method:'electrical',model:'m',level:12,unit:'mV/V',
 level_basis:'the chargeable threshold the run recorded for the fit',cells:76,cell_m:25,volume_m3:1187500,depth_from_m:0,depth_to_m:76.6,
 vertical_extent_m:75,mean_vertical_thickness_m:46.3,plan_length_m:245.4,plan_width_m:166.4,long_axis_bearing_deg:160.7,
 leading:lead,top:lead,barren_weight:0.29,models:[lead],evidence:'positive',glow:'positive',barren_first:false};
const size=d=>Object.fromEntries(SceneInspection.bodyDetails({name:'b',deposit:d},32647).sections.find(s=>s.title==='Size and depth').rows);
const rows=size(deposit);
assert.equal(rows['Top depth'],'0 m');
assert.equal(rows['Base depth'],'76.6 m');
assert.equal(rows.Height,'75 m');
assert.equal(rows['Mean vertical thickness'],'46 m');
assert.equal(rows.Volume,'1,187,500 m³');
assert.equal(rows['Plan length'],'245 m');
assert.equal(rows['Plan width'],'166 m');
assert.equal(rows['Long-axis bearing'],'161 °');
assert.ok(rows.Reading.includes('not of an orebody'));
assert.equal(size({...deposit,long_axis_bearing_deg:null})['Long-axis bearing'],'None: nearly round in plan');
// A page written before 2 December 2026 shows what it recorded.
const old={...deposit};for(const key of ['vertical_extent_m','mean_vertical_thickness_m','plan_length_m','plan_width_m','long_axis_bearing_deg'])delete old[key];
assert.ok(!Object.hasOwn(size(old),'Plan length')&&!Object.hasOwn(size(old),'Height'));
SceneI18n.set('mn');
const english=/[A-Za-z]{3,}/;
const section=SceneInspection.bodyDetails({name:'b',deposit},32647).sections.find(s=>s.title==='Size and depth');
for(const text of [SceneI18n.t(section.title),...section.rows.flatMap(([label,value])=>[SceneI18n.t(label),value])])
 assert.ok(!english.test(text),`left in English: ${text}`);
assert.ok(!english.test(size({...deposit,long_axis_bearing_deg:null})['Long-axis bearing']));
"""
    run_node(
        node,
        tmp_path,
        viewer_scripts("scene_inspection.js") + checks,
        name="deposit_size.cjs",
        timeout=20,
    )
