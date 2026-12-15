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

import math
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
