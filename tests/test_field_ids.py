"""A planned hole's or trench's field identifier, ``<drill run id>/<name>`` (audit REL-07, the
owner's decision of 15 December 2026).

A design numbers its holes and trenches within itself, so one name pointed to different ground in
two of BT-1's designs. Every table and file that lists a planned hole or trench carries the
run-qualified identifier beside the short name: the drill and trench packages' tables and
GeoPackage layers (which the licence project copies), the hole-value run's tables and the 3-D
view's data and details. Every drawing keeps the short name, with the drill run's id in its
title.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.field_ids import FIELD_ID, field_id, with_field_ids

RUN = "test-run"


def test_a_field_identifier_is_its_drill_run_and_its_name():
    assert field_id("bkh-drill-bt1-20261214-r1", "BT1DH-DB01") == (
        "bkh-drill-bt1-20261214-r1/BT1DH-DB01"
    )
    # The same name in two designs is two identifiers.
    assert field_id("bkh-drill-glowing-20261208-r1", "BT1DH-DB01") != field_id(
        "bkh-drill-bt1-20261214-r1", "BT1DH-DB01"
    )


@pytest.mark.parametrize(
    ("run", "name"), [("", "DH-01"), (" ", "DH-01"), (RUN, ""), ("a/b", "DH-01")]
)
def test_an_identifier_missing_a_part_or_splitting_ambiguously_is_refused(run, name):
    with pytest.raises(ValueError):
        field_id(run, name)


def test_a_table_carries_the_identifier_right_after_the_name_and_none_for_an_unnamed_row():
    frame = pd.DataFrame({"drill_hole_id": ["DH-01", "", None, np.nan], "depth_m": [1, 2, 3, 4]})
    found = with_field_ids(frame, RUN, "drill_hole_id")
    assert list(found.columns) == ["drill_hole_id", FIELD_ID, "depth_m"]
    assert found[FIELD_ID].tolist() == [f"{RUN}/DH-01", "", "", ""]
    assert FIELD_ID not in frame
    # Given again, the column is replaced in its place, never doubled.
    again = with_field_ids(found, "other-run", "drill_hole_id")
    assert list(again.columns) == ["drill_hole_id", FIELD_ID, "depth_m"]
    assert again[FIELD_ID].iloc[0] == "other-run/DH-01"
    empty = with_field_ids(pd.DataFrame(columns=["trench_id"]), RUN, "trench_id")
    assert list(empty.columns) == ["trench_id", FIELD_ID] and empty.empty


def test_a_table_keyed_otherwise_takes_each_holes_name_and_gives_a_step_naming_none_no_identifier():
    # A contingent plan names its holes by design id and a step that drills nothing "stop".
    plan = pd.DataFrame({"step": [1, 2, 2], "hole": ["D-0007", "stop", "D-0003"]})
    found = with_field_ids(plan, RUN, "hole", names={"D-0007": "AR-01", "D-0003": "AR-02"})
    assert found[FIELD_ID].tolist() == [f"{RUN}/AR-01", "", f"{RUN}/AR-02"]


def _headings(monkeypatch) -> list[tuple[str, str]]:
    """Every saved sheet's name and heading, from now on."""

    from mining_pipeline.products import sheet_package

    found: list[tuple[str, str]] = []
    original = sheet_package.save_sheet

    def saving(figure, destination, **kwargs):
        # A drawing's heading is its suptitle; a text page's is its first text (package_pages).
        heading = figure.get_suptitle() or (figure.texts[0].get_text() if figure.texts else "")
        found.append((Path(destination).name, heading))
        return original(figure, destination, **kwargs)

    monkeypatch.setattr(sheet_package, "save_sheet", saving)
    return found


def _identified(frame: pd.DataFrame, name: str) -> None:
    """``frame`` carries each named row's field identifier right after its name."""

    columns = list(frame.columns)
    assert columns[columns.index(name) + 1] == FIELD_ID, columns
    for short, found in zip(frame[name], frame[FIELD_ID], strict=True):
        named = isinstance(short, str) and short.strip()
        assert found == (f"{RUN}/{short}" if named else "") or (
            not named and isinstance(found, float) and math.isnan(found)
        ), (short, found)


def test_a_drill_package_lists_every_design_by_its_field_id_and_titles_its_drawings_with_the_run(
    tmp_path, monkeypatch
):
    import geopandas as gpd
    import openpyxl

    from mining_pipeline.engine.workflows.drill_package import execute
    from tests.test_drill_package import _synthetic_run

    headings = _headings(monkeypatch)
    spec, run = _synthetic_run(tmp_path)
    out = tmp_path / "package"
    execute(spec, run, out, area="Test Area", declination_date="2026-10-28", dpi=30, hole_data=True)
    package = out / "package"
    tables = package / "tables"
    design = pd.read_csv(tables / "Test_Area_Design_Table.csv")
    # A programme hole by its drill-hole id, an option by its design id, as the view names both.
    assert design[FIELD_ID].tolist() == [f"{RUN}/AR-01", f"{RUN}/AR-02", f"{RUN}/D-0003"]
    for name in ("Design_Survey_10m", "Design_Along_Hole", "Design_Expected_Intervals"):
        _identified(pd.read_csv(tables / f"Test_Area_{name}.csv"), "design")
    gpkg = package / "Test_Area_Drill_Design_Package.gpkg"
    for layer in ("collars", "traces", "survey_10m", "target_intervals"):
        found = gpd.read_file(gpkg, layer=layer)
        assert set(found[FIELD_ID]) <= set(design[FIELD_ID]) and len(found), layer
        assert (
            found[FIELD_ID]
            == found["design_id"].map(dict(zip(design.design_id, design[FIELD_ID], strict=True)))
        ).all()
    first = package / "Hole_Data" / "AR-01"
    fields = pd.read_csv(first / "AR-01_Design.csv").set_index("field")["value"]
    assert fields[FIELD_ID] == f"{RUN}/AR-01"
    _identified(pd.read_csv(first / "AR-01_Planned_Survey_10m.csv"), "design")
    summary = openpyxl.load_workbook(package / "Hole_Data" / "Test_Area_Hole_Data.xlsx")["Summary"]
    rows = list(summary.values)
    assert rows[0][:2] == ("Hole", "Field id")
    assert [row[1] for row in rows[1:]] == [f"{RUN}/AR-01", f"{RUN}/AR-02"]
    # Every drawing of the designs keeps the short name and names the run in its title.
    drawings = [
        (sheet, title)
        for sheet, title in headings
        if any(part in sheet for part in ("_Plan", "_Section", "_Long", "_Structure", "_Design_AR"))
    ]
    assert drawings
    for sheet, title in drawings:
        assert f"(run {RUN})" in title, (sheet, title)
        assert f"{RUN}/" not in title, (sheet, title)


def test_a_trench_package_lists_every_trench_by_its_field_id_and_titles_its_drawings_with_the_run(
    tmp_path, monkeypatch
):
    import geopandas as gpd

    from mining_pipeline.engine.workflows.trench_package import execute
    from tests.test_drill_package import _synthetic_run, _with_trenches
    from tests.test_trench_package import AREA, DATE, _searched

    headings = _headings(monkeypatch)
    spec, run = _synthetic_run(tmp_path)
    _with_trenches(run)
    _searched(run)
    out = tmp_path / "trenches"
    execute(spec, run, out, dpi=30, area=AREA, declination_date=DATE)
    package = out / "package"
    tables = package / "tables"
    table = pd.read_csv(tables / "Test_Area_Trench_Table.csv")
    assert table[FIELD_ID].tolist() == [f"{RUN}/TR-01", f"{RUN}/TV01-TR02"]
    for name in ("Trench_Table", "Trench_Ends", "Trench_Samples", "Trench_Chainage",
                 "Trench_Strip_Log", "Trench_Look_For"):  # fmt: skip
        _identified(pd.read_csv(tables / f"Test_Area_{name}.csv"), "trench")
    gpkg = package / "Test_Area_Trench_Package.gpkg"
    for layer in ("proposed_trenches", "trench_ends", "trench_chainage", "trench_channel_samples"):
        _identified(gpd.read_file(gpkg, layer=layer), "trench")
    drawings = [
        (sheet, title)
        for sheet, title in headings
        if "_Trench_TR-01" in sheet or sheet.endswith("_Trench_Plan.png")
    ]
    assert len(drawings) >= 4
    for sheet, title in drawings:
        assert f"(run {RUN})" in title and f"{RUN}/" not in title, (sheet, title)


def test_a_hole_value_run_lists_each_hole_and_trench_by_its_drill_run_s_field_id(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute
    from tests.test_body_trench_values import _with_body_trench
    from tests.test_hole_value import _inputs, _with_body_hole

    spec, inputs = _inputs(tmp_path)
    _with_body_hole(inputs["drill_run"])
    _with_body_trench(inputs["drill_run"])
    output = tmp_path / "valued"
    execute(spec, output, **inputs)
    drill_id = Path(inputs["drill_run"]).name
    holes = pd.read_csv(output / "Hole_Values.csv")
    columns = list(holes.columns)
    assert columns[columns.index("hole_id") + 1] == FIELD_ID
    assert holes[FIELD_ID].tolist() == [f"{drill_id}/{name}" for name in holes.hole_id]
    trenches = pd.read_csv(output / "Trench_Values.csv")
    columns = list(trenches.columns)
    assert columns[columns.index("trench_id") + 1] == FIELD_ID
    assert trenches[FIELD_ID].tolist() == [f"{drill_id}/{name}" for name in trenches.trench_id]


def test_a_run_of_no_hole_writes_the_field_id_column_empty(tmp_path):
    from mining_pipeline.products.hole_value import HOLE_COLUMNS

    assert HOLE_COLUMNS[HOLE_COLUMNS.index("hole_id") + 1] == FIELD_ID


def test_the_view_carries_each_proposed_hole_s_and_trench_s_field_id(tmp_path):
    from mining_pipeline.products.proposed_holes import proposed_holes
    from mining_pipeline.products.proposed_trenches import proposed_trenches
    from tests.helpers.proposed import drill_run, with_trenches
    from tests.test_proposed_holes import AREAS, E0, EPSG, N0

    drill = with_trenches(
        drill_run(tmp_path / "drill", E0, N0, epsg=EPSG), E0 - 100.0, N0, ("TR-01", "TR-02")
    )
    holes, _ = proposed_holes([drill], [], epsg=EPSG, areas=AREAS)
    assert [hole["proposal"][FIELD_ID] for hole in holes] == [
        f"drill/{hole['id']}" for hole in holes
    ]
    assert [hole["id"] for hole in holes][:2] == ["TH-01", "TH-02"]
    trenches, _ = proposed_trenches([drill])
    assert [trench["record"][FIELD_ID] for trench in trenches] == ["drill/TR-01", "drill/TR-02"]


DETAILS = r"""
const assert=require('node:assert/strict');
const proposal={tier:'target',rank:1,drawn:3,hit_fraction:0.5,intervals:[],drill_run:'drill-r1',design_id:'D1',region_id:'R1',candidate:'programme'};
const runs=details=>Object.fromEntries(details.sections.find(section=>section.title==='Runs').rows);
const hole=extra=>SceneInspection.drillDetails({id:'PH-1',kind:'proposed',e:1,n:2,z:3,azimuth_deg:90,dip_deg:-60,depth_m:300,proposal:{...proposal,...extra}},32648);
// The details give the field id beside the drill run and keep the short name as the title.
assert.equal(runs(hole({field_id:'drill-r1/PH-1'}))['Field id'],'drill-r1/PH-1');
assert.equal(hole({field_id:'drill-r1/PH-1'}).title,'PH-1');
// A page written before 15 December 2026 carries none, and the row is left out.
assert.equal('Field id' in runs(hole({})),false);
const trench=extra=>SceneInspection.proposedTrenchDetails({id:'TR-1',run:'drill-r1',design_id:'T1',region_id:'R1',ground_kind:'target',length_m:80,azimuth_deg:45,crossing_fraction:0.4,...extra});
assert.equal(runs(trench({field_id:'drill-r1/TR-1'}))['Field id'],'drill-r1/TR-1');
assert.equal('Field id' in runs(trench({})),false);
"""


def test_the_view_s_details_give_a_design_s_field_id_and_keep_its_short_name(tmp_path):
    from tests.helpers.browser import require_node, run_node, viewer_scripts

    node = require_node("the field ids in the details")
    run_node(
        node, tmp_path, viewer_scripts("scene_inspection.js") + DETAILS, name="ids.cjs", timeout=20
    )


def test_the_field_id_label_has_its_mongolian_entry():
    import mining_pipeline.products as products

    words = (Path(products.__file__).parent / "viewer" / "scene_i18n.ts").read_text("utf-8")
    assert "'Field id': '" in words


def _manifest(run: Path, run_id: str) -> None:
    run.mkdir(parents=True, exist_ok=True)
    (run / "run_manifest.json").write_text(json.dumps({"run_id": run_id}), encoding="utf-8")


@pytest.mark.parametrize(
    "above",
    [
        ("work", "runs"),
        # A work root nested in a folder that is itself named like a run, and a run store of
        # that name above it (the audit's counterexample returned "branch").
        ("runs", "branch", "work", "runs"),
        # A runs root spelt with capitals (the audit's counterexample returned "scientific").
        ("work", "Runs"),
        ("RUNS", "x", "work", "runs"),
    ],
)
def test_a_folder_s_drill_run_is_the_run_holding_it_whatever_the_folders_above(tmp_path, above):
    from mining_pipeline.core.datasets.run_folders import recorded_run_id, run_identity

    run = tmp_path.joinpath(*above, "a-r1")
    scientific = run / "phases" / "11" / "scientific"
    (scientific / "06_designs").mkdir(parents=True)
    # Outside the run store (a test's or scratch calculation) the run layout names it.
    assert recorded_run_id(scientific) is None
    assert run_identity(scientific) == "a-r1"
    # A sealed run is named by its own manifest, the nearest one above the folder, even where
    # a folder further up holds a manifest of its own.
    _manifest(run, "a-r1")
    _manifest(tmp_path / above[0] / "branch", "branch")
    for folder in (run, scientific, scientific / "06_designs"):
        assert recorded_run_id(folder) == run_identity(folder) == "a-r1"


def test_a_run_folder_copied_or_renamed_under_another_id_has_no_identity(tmp_path):
    from mining_pipeline.core.datasets.run_folders import run_identity

    run = tmp_path / "work" / "runs" / "a-r2"
    scientific = run / "phases" / "11" / "scientific"
    scientific.mkdir(parents=True)
    _manifest(run, "a-r1")
    with pytest.raises(ValueError, match="a-r1"):
        run_identity(scientific)
    (run / "run_manifest.json").write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="cannot be read"):
        run_identity(scientific)


@pytest.mark.skipif(
    os.name != "nt", reason="only a case-insensitive file system spells one folder two ways"
)
def test_a_run_folder_spelt_in_other_capitals_is_named_as_its_manifest_names_it(tmp_path):
    from mining_pipeline.core.datasets.run_folders import run_identity

    run = tmp_path / "work" / "runs" / "bkh-drill-bt1-r1"
    (run / "phases" / "11" / "scientific").mkdir(parents=True)
    _manifest(run, "bkh-drill-bt1-r1")
    spelt = tmp_path / "WORK" / "Runs" / "BKH-Drill-BT1-r1" / "phases" / "11" / "scientific"
    assert run_identity(spelt) == "bkh-drill-bt1-r1"


def test_every_reader_names_a_drill_run_by_the_one_identity(tmp_path):
    """The package, the scene's proposals, the hole-value run's reader and the comparison of two
    runs all name the drill run of a nested, capitalised run store by its own recorded id."""

    from mining_pipeline.core.datasets.run_folders import run_folder

    run = tmp_path / "runs" / "branch" / "work" / "Runs" / "a-r1"
    scientific = run / "phases" / "11" / "scientific"
    scientific.mkdir(parents=True)
    (scientific / "Operation_Native_Spec.json").write_text("{}", encoding="utf-8")
    _manifest(run, "a-r1")
    assert run_folder(scientific, "drilling.calculate", "Operation_Native_Spec.json")[1] == "a-r1"
    for module in (
        "core/drilling/package_scene.py",
        "core/drilling/package_models.py",
        "core/interpretation/geophysical_members.py",
        "core/ip/package.py",
        "engine/workflows/deposit_hypotheses.py",
        "products/drill_package_compare.py",
    ):
        import mining_pipeline

        source = (Path(mining_pipeline.__file__).parent / module).read_text(encoding="utf-8")
        # No reader takes a run's id from the first folder named runs in its path.
        assert 'index("runs")' not in source, module


def _stamped(table: pd.DataFrame, name: str) -> list[str]:
    columns = list(table.columns)
    assert columns[columns.index(name) + 1] == FIELD_ID, columns
    return table[FIELD_ID].fillna("").tolist()


def test_a_drill_calculation_s_own_tables_carry_each_design_s_field_id(tmp_path):
    """The originating tables (audit REL-07: no hole of Drill_Programme.csv and no trench of
    Trench_Designs.csv carried one) name each design as every package of the run does."""

    import geopandas as gpd
    from shapely.geometry import LineString, Point

    from mining_pipeline.core.drilling.field_ids import write_field_ids

    designs = tmp_path / "06_designs"
    designs.mkdir()
    pd.DataFrame(
        {"design_id": ["D-1", "D-7"], "drill_hole_id": ["AR-01", "AR-02"], "depth": [1, 2]}
    ).to_csv(designs / "Drill_Programme.csv", index=False)
    pd.DataFrame({"design_id": ["D-1", "D-7", "D-3"], "rank": [1, 2, 3]}).to_csv(
        designs / "Design_Options.csv", index=False
    )
    pd.DataFrame({"drill_hole_id": ["AR-01", "AR-01"], "from_m": [0, 10]}).to_csv(
        designs / "Predicted_Logs.csv", index=False
    )
    pd.DataFrame({"body": ["B1", "B2"], "hole": ["AR-02", None]}).to_csv(
        designs / "Deposit_Body_Holes.csv", index=False
    )
    pd.DataFrame({"step": [1, 2], "hole": ["D-3", "stop"]}).to_csv(
        designs / "Adaptive_Programme.csv", index=False
    )
    trenches = pd.DataFrame(
        {"design_id": ["T-1", "T-2"], "trench_id": ["TR-01", None], "programme": [True, False]}
    )
    trenches.to_csv(designs / "Trench_Designs.csv", index=False)
    lines = [LineString([(0, 0), (10, 0)]), LineString([(0, 5), (10, 5)])]
    gpd.GeoDataFrame(trenches, geometry=lines, crs="EPSG:32647").to_file(  # ty: ignore[no-matching-overload]
        designs / "Trench_Designs.gpkg", layer="trench_designs", driver="GPKG"
    )
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"design_id": ["T-2"], "trench_id": [None], "chainage_m": [5.0]},
        geometry=[Point(5, 5)],
        crs="EPSG:32647",
    ).to_file(designs / "Trench_Designs.gpkg", layer="trench_pits", driver="GPKG")

    written = write_field_ids(designs, "drill-r1")

    def read(name: str) -> pd.DataFrame:
        return pd.read_csv(designs / name)

    assert _stamped(read("Drill_Programme.csv"), "drill_hole_id") == [
        "drill-r1/AR-01",
        "drill-r1/AR-02",
    ]
    # An option is named by its design id, a programme hole by its drill-hole id.
    assert _stamped(read("Design_Options.csv"), "design_id") == [
        "drill-r1/AR-01",
        "drill-r1/AR-02",
        "drill-r1/D-3",
    ]
    assert _stamped(read("Predicted_Logs.csv"), "drill_hole_id") == ["drill-r1/AR-01"] * 2
    assert _stamped(read("Deposit_Body_Holes.csv"), "hole") == ["drill-r1/AR-02", ""]
    # A plan's step that drills nothing names no hole.
    assert _stamped(read("Adaptive_Programme.csv"), "hole") == ["drill-r1/D-3", ""]
    assert _stamped(read("Trench_Designs.csv"), "trench_id") == ["drill-r1/TR-01", "drill-r1/T-2"]
    for layer, expected in (("trench_designs", ["drill-r1/TR-01", "drill-r1/T-2"]),
                            ("trench_pits", ["drill-r1/T-2"])):  # fmt: skip
        assert _stamped(
            gpd.read_file(designs / "Trench_Designs.gpkg", layer=layer), "trench_id"
        ) == (expected)
    assert {path.name for path in written} == {
        "Drill_Programme.csv",
        "Design_Options.csv",
        "Predicted_Logs.csv",
        "Deposit_Body_Holes.csv",
        "Adaptive_Programme.csv",
        "Trench_Designs.csv",
        "Trench_Designs.gpkg",
    }
    # Stamping again (a run trenching an earlier run's designs again) names them by this run.
    write_field_ids(designs, "drill-r2")
    assert _stamped(read("Drill_Programme.csv"), "drill_hole_id")[0] == "drill-r2/AR-01"


def test_the_calculation_s_tables_and_its_packages_give_each_design_one_field_id(
    tmp_path, monkeypatch
):
    """The field ids the run's own tables carry are those its drill package and trench package
    list, a renumbered hole keeping the run's own name."""

    from mining_pipeline.core.drilling.field_ids import write_field_ids
    from mining_pipeline.engine.workflows.drill_package import execute as drill_package
    from mining_pipeline.engine.workflows.trench_package import execute as trench_package
    from tests.test_drill_package import _synthetic_run, _with_trenches
    from tests.test_trench_package import AREA, DATE, _searched

    spec, run = _synthetic_run(tmp_path)
    _with_trenches(run)
    _searched(run)
    _manifest(run.parents[2], RUN)
    write_field_ids(run / "06_designs", RUN)
    programme = pd.read_csv(run / "06_designs" / "Drill_Programme.csv")
    trenches = pd.read_csv(run / "06_designs" / "Trench_Designs.csv")
    drill_package(
        spec, run, tmp_path / "holes", area="Test Area", declination_date=DATE, dpi=30,
        renumber_by="hit",
    )  # fmt: skip
    design = pd.read_csv(tmp_path / "holes" / "package" / "tables" / "Test_Area_Design_Table.csv")
    held = design[design[FIELD_ID].isin(programme[FIELD_ID])]
    assert len(held) == len(programme)
    trench_package(spec, run, tmp_path / "trenches", dpi=30, area=AREA, declination_date=DATE)
    listed = pd.read_csv(
        tmp_path / "trenches" / "package" / "tables" / "Test_Area_Trench_Table.csv"
    )
    assert set(listed[FIELD_ID]) <= set(trenches[FIELD_ID])


def test_the_drill_calculation_operation_names_its_designs_by_its_own_run(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from mining_pipeline.engine.workflows import drill_calculation
    from mining_pipeline.engine.workflows.adapters import drilling_calculate

    output = tmp_path / "staging" / "11" / "scientific"

    def calculate(spec, out, **_):
        (out / "06_designs").mkdir(parents=True)
        pd.DataFrame({"design_id": ["D-1"], "drill_hole_id": ["AR-01"]}).to_csv(
            out / "06_designs" / "Drill_Programme.csv", index=False
        )
        return {}

    monkeypatch.setattr(drill_calculation, "execute", calculate)
    operation = SimpleNamespace(
        source_spec=tmp_path / "spec.json",
        invocation=SimpleNamespace(parameters={}),
        path=lambda key, optional=False: None,
        sealed_run_inputs={},
        operation=SimpleNamespace(id="drilling.calculate"),
    )
    drilling_calculate._run(operation, SimpleNamespace(run_id="bkh-drill-r7"), output)  # ty: ignore[invalid-argument-type]
    table = pd.read_csv(output / "06_designs" / "Drill_Programme.csv")
    assert _stamped(table, "drill_hole_id") == ["bkh-drill-r7/AR-01"]
