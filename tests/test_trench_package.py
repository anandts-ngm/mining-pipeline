"""drilling.trench-package draws a finished drill calculation's trenches as a package of their
own, apart from the holes its drill package draws."""

from __future__ import annotations

import json
import re

import pandas as pd
import pytest

from mining_pipeline.core.drilling.package_scene import PackageSettings, load_scene
from mining_pipeline.core.drilling.package_trenches import trench_view
from mining_pipeline.engine.workflows.trench_package import execute
from mining_pipeline.products.trench_package import summary_lines
from tests.test_drill_package import _no_hole, _synthetic_run, _with_trenches

AREA, DATE = "Test Area", "2026-10-28"
REACH = (
    "no cell of it lies within the trench's reach of the ground (3 m, or the uppermost ground "
    "cell of its column)"
)


def _searched(run) -> None:
    """The run's records of its search: TV01 searched for holes, with feasible designs, and
    trenched by TR-01, 12 of its cells within reach."""

    designs = run / "06_designs"
    pd.DataFrame(
        [{"region_id": "TV01", "cells": 32, "deep_cells": 32, "status": "searched",
          "reason": "", "feasible_designs": 3}]
    ).to_csv(designs / "Search_Coverage.csv", index=False)  # fmt: skip
    record = {
        "programme": [{"trench_id": "TR-01", "region_id": "TV01", "azimuth_deg": 90.0,
                       "length_m": 120.0, "expected_target_m": 40.0}],
        "regions": [
            {"region_id": "TV01", "cells_in_reach": 12, "persistence_max_in_reach": 0.8,
             "expected_target_cells_in_reach": 9.6, "status": "trenched", "reason": "",
             "programme_trench": "TR-01"}
        ],
        # As a run records them: a price list and its basis left unset, and the evidence
        # families as a group of settings.
        "settings": {"reach_m": 3.0, "options_per_region": 3, "attitude_types": ["vein", "fault"],
                     "shared_evidence": {"soil anomalies": {"sources": ["surface"]}},
                     "costs": {"per_m_usd": None, "per_pit_usd": None}, "costs_basis": ""},
        "method": "Straight surface trenches across each target volume's near-surface footprint.",
    }  # fmt: skip
    (designs / "Designs_Summary.json").write_text(
        json.dumps({"programme_holes": 2, "trenches": record}), encoding="utf-8"
    )


def _facts(out):
    return json.loads(
        (out / "package" / "Test_Area_Trench_Package_Facts.json").read_text(encoding="utf-8")
    )


def test_a_trench_package_draws_the_runs_trenches_apart_from_its_holes(tmp_path, monkeypatch):
    import sqlite3

    import geopandas as gpd

    from mining_pipeline.products.qgis_project import read_qgz_layers
    from tests.helpers.sheets import a4_landscape, record

    panels = record(monkeypatch)
    spec, run = _synthetic_run(tmp_path)
    _with_trenches(run)
    _searched(run)
    out = tmp_path / "trenches"
    result = execute(spec, run, out, dpi=30, area=AREA, declination_date=DATE)
    assert result["trenches"] == ["TR-01"] and result["no_trench"] is None
    assert result["package"] == "package/Test_Area_Trench_Package.pdf"
    package = out / "package"
    facts = _facts(out)
    # The summary, the trench table, the plan, and the programme trench's strip log, plan and
    # sampling sheet, then the closing sheets: no hole's page.
    assert facts["pages"][:6] == [
        "Test_Area_Trench_Summary_1.png",
        "Test_Area_Trench_Table.png",
        "Test_Area_Trench_Plan.png",
        "Test_Area_Trench_TR-01.png",
        "Test_Area_Trench_TR-01_Plan.png",
        "Test_Area_Trench_TR-01_Sheet.png",
    ]
    assert facts["pages"][6] == "Test_Area_Trench_Methods.png"
    assert facts["pages"][-2:] == [
        "Test_Area_Trench_Sources.png",
        "Test_Area_Trench_Terms_Used.png",
    ]
    assert facts["drill_package"] == {
        "package": "Test_Area_Drill_Design_Package",
        "holes": ["AR-01", "AR-02"],
    }
    (first,) = [t for t in facts["trenches"] if t["programme"]]
    assert first["why"].startswith("Why: TV01 reaches the ground: 12 of its cells lie within")
    assert first["summary"][0].startswith("Why here: across target volume")
    assert first["strip_log"]["channel_samples_laid_out"] == 120
    # The channel samples to log, the points every 25 m, each strip log sample by sample and
    # what to look for, beside the trench table and ends.
    tables = {path.name for path in (package / "tables").glob("*.csv")}
    assert {
        "Test_Area_Trench_Samples.csv", "Test_Area_Trench_Chainage.csv",
        "Test_Area_Trench_Strip_Log.csv", "Test_Area_Trench_Look_For.csv",
    } <= tables  # fmt: skip
    samples = pd.read_csv(package / "tables" / "Test_Area_Trench_Samples.csv")
    assert {"sample_id", "from_m", "to_m", "rock", "alteration", "notes"} <= set(samples.columns)
    chainage = pd.read_csv(package / "tables" / "Test_Area_Trench_Chainage.csv")
    assert chainage.chainage_m.tolist() == [0.0, 25.0, 50.0, 75.0, 100.0, 120.0]
    # The trench table and the ends of every trench for the field, with WGS 84 coordinates.
    table = pd.read_csv(package / "tables" / "Test_Area_Trench_Table.csv")
    assert table.trench.tolist() == ["TR-01", "TV01-TR02"]
    ends = pd.read_csv(package / "tables" / "Test_Area_Trench_Ends.csv")
    assert ends.trench.tolist() == ["TR-01", "TR-01", "TV01-TR02", "TV01-TR02"]
    assert ends.end.tolist() == ["start", "end", "start", "end"]
    assert ends.longitude.between(112, 113).all() and ends.latitude.between(48, 49).all()
    # The standard outputs: a GeoPackage of the trenches and the evidence, each table styled, a
    # QGIS project grouping the trenches as the trench designs, and the index of its kind.
    gpkg = package / "Test_Area_Trench_Package.gpkg"
    layers = set(gpd.list_layers(gpkg).name)
    assert {"proposed_trenches", "trench_ends", "target_footprints", "soil_stations"} <= layers
    assert {"trench_chainage", "trench_channel_samples"} <= layers
    assert {"collars", "traces", "survey_10m", "near_miss_columns"}.isdisjoint(layers)
    assert gpd.read_file(gpkg, layer="proposed_trenches").trench.tolist() == ["TR-01", "TV01-TR02"]
    with sqlite3.connect(gpkg) as connection:
        styled = {name for (name,) in connection.execute("SELECT f_table_name FROM layer_styles")}
    assert styled == layers - {"layer_styles"}
    project = read_qgz_layers(package / "Test_Area_Trench_Package.qgz")
    assert {"Trench designs", "Target volumes", "Soil", "Outlines"} <= {
        layer["group"] for layer in project
    }
    index = json.loads((package / "Test_Area_Trench_Package_Index.json").read_text("utf-8"))
    assert index["package"] == "trench design"
    roles = {item["file"]: item["role"] for item in index["outputs"]}
    assert roles["Test_Area_Trench_Package.pdf"] == "report"
    assert roles["Test_Area_Trench_Package_Sources.csv"] == "sources"
    assert roles["tables/Test_Area_Trench_Ends.csv"] == "table"
    methods = " ".join(facts["methods"])
    assert "Trench design, as the run states it: Straight surface trenches" in methods
    assert "reach 3 m" in methods and "The run's holes are drawn in its drill design" in methods
    assert "attitude types vein and fault" in methods
    assert "shared evidence (soil anomalies (sources surface))" in methods
    assert "costs" not in methods.split("Trench search settings")[1].split(".")[0]
    # No page prints a folder of the machine that drew it, nor a value never set.
    from pypdf import PdfReader

    words = " ".join(
        page.extract_text() for page in PdfReader(package / "Test_Area_Trench_Package.pdf").pages
    )
    assert "Drill calculation run" in words and run.name in words
    assert str(run) not in words and str(tmp_path) not in words and ":\\" not in words
    assert not re.search(r"\bnan\b|\bNone\b|\{'", words)
    # Every page is A4 landscape, and the trench's ground profile takes its whole panel at true
    # scale.
    assert a4_landscape(package / "Test_Area_Trench_Package.pdf")
    (profile,) = [p for p in panels if p.sheet == "Test_Area_Trench_TR-01.png" and p.title]
    assert profile.equal and not profile.shrunk
    x0, x1, z0, z1 = profile.limits
    assert (x1 - x0) / profile.drawn[2] == pytest.approx((z1 - z0) / profile.drawn[3], rel=1e-3)


def test_the_summary_gives_each_trench_its_rank_length_azimuth_target_and_why(tmp_path):
    import matplotlib.pyplot as plt

    from mining_pipeline.products.drill_package_plan import plan_figure
    from mining_pipeline.products.drill_package_sections import prepare_drawing
    from mining_pipeline.products.trench_package import methods

    spec, run = _synthetic_run(tmp_path)
    _with_trenches(run)
    _searched(run)
    settings = PackageSettings(area=AREA, declination_date=DATE)
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    view = trench_view(scene)
    assert view.designs == [] and scene.designs
    words = " ".join(" ".join(summary_lines(view, None, ["AR-01", "AR-02"])).split())
    assert "TRENCH PROGRAMME" in words
    assert "1. TR-01, across target volume TV01: 120 m at azimuth 90 grid" in words
    assert (
        "Why here: across target volume E600250 N5400250 (TV01), which reaches the surface: 12 "
        "of its cells lie within 3 m of the ground. What it tests: dug 120 m long and 3 m deep "
        "across it, it is expected to cross 40 m of target."
    ) in words
    # The run's own measures of why stand on the Methods sheet, not the summary.
    assert "Why: TV01 reaches the ground" not in words
    statements = " ".join(methods(prepare_drawing(view), None))
    assert (
        "TR-01, as the run records why it is proposed. Why: TV01 reaches the ground: 12 of its "
        "cells lie within the trench's reach of 3 m, with persistence up to 0.80 there; it was "
        "searched for holes too, which the drill package draws; of the trenches across it, it is "
        "expected to cross the most target."
    ) in " ".join(statements.split())
    assert "OTHER OPTIONS" in words and "TV01-TR02 across TV01 (120 m at azimuth 0" in words
    assert (
        "The run's holes (AR-01, AR-02) are drawn in its drill design package, "
        "Test_Area_Drill_Design_Package."
    ) in words
    # The plan draws the trenches over the evidence, and none of the holes.
    figure = plan_figure(prepare_drawing(view))
    try:
        labels = [text.get_text() for legend in figure.legends for text in legend.get_texts()]
        assert any(label.startswith("TR-01 (programme trench)") for label in labels)
        assert not any("AR-0" in label for label in labels)
        assert figure.get_suptitle().startswith("Test licence - Area: trench design plan")
    finally:
        plt.close(figure)


def test_the_summary_gives_each_trench_how_it_is_dug_its_volume_samples_and_what_it_settles(
    tmp_path,
):
    from tests.test_drill_package import DUG

    spec, run = _synthetic_run(tmp_path)
    _with_trenches(run, dug=DUG)
    _searched(run)
    settings = PackageSettings(area=AREA, declination_date=DATE)
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    words = " ".join(" ".join(summary_lines(trench_view(scene), None, [])).split())
    assert "ranked by what their channel samples would settle" in words
    assert (
        "dug as trench; 20 m stepped; 2 pits where too steep for a trench; 1,443 m3; 102 channel "
        "samples."
    ) in words
    assert (
        "Worth: the one trench proposed; what its samples would settle about which geological "
        "picture holds is in the trench table. Cost: not costed until trench prices are declared."
    ) in words
    assert "nats" not in words and "The run's statement" not in words
    assert (
        "PROGRAMME TOTALS 1 trenches; 120 m dug as trench (of it 20 m stepped), 2 pits, 0 m too "
        "steep to dig; 1,443 m3 to dig; 102 channel samples; not costed until trench prices are "
        "declared."
    ) in words


def test_the_trench_table_says_what_a_trench_settles_in_whole_words_on_two_lines(tmp_path):
    """Once the trench table said what a trench settles in words, its column broke a word in two
    and took four lines a row, which ran Altan Jim's table onto a third page for one row (the
    documents re-audit of 5 December 2026). Its cell gives the rank, the gain in nats and the
    gain's share of the interpretations' entropy, on two lines."""

    import matplotlib.pyplot as plt

    from mining_pipeline.products import drill_package_trenches
    from mining_pipeline.products.package_pages import table_pages
    from tests.test_drill_package import DUG

    spec, run = _synthetic_run(tmp_path)
    _with_trenches(run, dug=DUG)
    _searched(run)
    scene = trench_view(
        load_scene(spec, run, PackageSettings(area=AREA, declination_date=DATE), tmp_path / "c")
    )
    title, columns, rows, note = drill_package_trenches.trench_table(scene, "Area")
    rows = [row | {"information": "1 of 9; 2.991 nats; 44% of 6.81"} for row in rows]
    (figure,) = table_pages(title, columns, rows, size=6.0, subtitle=note)
    try:
        texts = [text.get_text() for text in figure.texts]
        header = next(text for text in texts if text.startswith("Settles:"))
        assert {"information", "uncertainty"} <= set(header.split())
        cells = [text for text in texts if text.startswith("1 of 9;")]
        assert cells and all(cell.count("\n") == 1 for cell in cells)
        assert {" ".join(cell.split()) for cell in cells} == {"1 of 9; 2.991 nats; 44% of 6.81"}
    finally:
        plt.close(figure)


def test_the_package_says_what_its_trench_designs_do_not_show_and_each_gain_s_share(tmp_path):
    """A ground reaching the surface in a model of 25 m cells was read as anomalous material
    within a 3 m trench, the trench shapes as if they were an excavation design, and a gain as
    "expected to narrow the interpretations by about 92%" (review of the Nudengiin Khar
    packages, approved 14 December 2026). The package says the first two are not shown, in the
    run's own numbers, and gives each gain in nats with its share of the run's entropy."""

    from mining_pipeline.products import drill_package_trenches
    from mining_pipeline.products.drill_package_sections import prepare_drawing
    from mining_pipeline.products.trench_package import methods, trench_caveats
    from tests.test_drill_package import DUG

    spec, run = _synthetic_run(tmp_path)
    _with_trenches(run, dug=DUG)
    designs = run / "06_designs"
    table = pd.read_csv(designs / "Trench_Designs.csv", dtype={"trench_id": str})
    table["information_gain_nats"] = [2.584, 1.2]
    table.to_csv(designs / "Trench_Designs.csv", index=False)
    _searched(run)
    summary = json.loads((designs / "Designs_Summary.json").read_text(encoding="utf-8"))
    # As Altan Jim's run recorded them (nkh-drill-altan-jim-reviews-20261210-r1).
    summary["trenches"]["settings"] |= {
        "wall_slope_h_per_v": 1.0, "maximum_slope_deg": 20.0, "stepped_slope_deg": 30.0,
        "pit_slope_deg": 34.0, "pit_spacing_m": 10.0, "pit_width_m": 1.0, "pit_depth_m": 1.5,
        "width_m": 1.0, "section_m2": 12.0, "sample_in_ground_m": 1.0,
        "sample_background_m": 2.0,
    }  # fmt: skip
    summary["trenches"]["regions"][0] |= {"ground_id": "TV01", "ground_kind": "target"}
    (designs / "Designs_Summary.json").write_text(json.dumps(summary), encoding="utf-8")
    view = trench_view(
        load_scene(spec, run, PackageSettings(area=AREA, declination_date=DATE), tmp_path / "c")
    )
    view.interpretations = {"entropy": 6.8136, "groups": 1078}
    cell = float(view.grid.cell)
    caveats = trench_caveats(view)
    assert caveats == [
        f"The ground a trench tests reaches the surface in a model of {cell:g} m cells, and each "
        "cell holds one value over its whole height, so it does not show that anomalous "
        "material lies within the trench's 3 m depth; the channel samples are what test that.",
        "The trench volumes are costed on a section of 12 m2 a metre, dug 3 m deep, walls "
        "sloped 1 horizontal to 1 vertical over the whole depth, stepped on ground steeper than "
        "20 degrees, and the 3-D view draws each trench with upright walls for its lowest 1.52 m "
        "(5.19 m2 a metre). Both are planning conventions for the volume estimates and the "
        "picture: neither is an excavation design or rests on an examination of the ground, and "
        "a trench dug needs its own assessment of the ground by a competent person under the "
        "rules that apply where it is dug.",
    ]
    words = " ".join(" ".join(summary_lines(view, None, [])).split())
    assert "WHAT THE TRENCH DESIGNS DO NOT SHOW" in words
    assert all(caveat in words for caveat in caveats)
    statements = " ".join(" ".join(methods(prepare_drawing(view), None)).split())
    assert all(f"Caveats: {caveat}" in statements for caveat in caveats)
    # Each gain in nats and as its share of the run's 6.81 nats, I/H, never as a share narrowed.
    _, _, rows, _ = drill_package_trenches.trench_table(view, "Area")
    assert rows[0]["information"] == "1 of 1; 2.584 nats; 38% of 6.81"
    assert rows[1]["information"] == "1.200 nats; 18% of 6.81"
    assert (
        "Its statement, from the run's records: Tests target volume TV01, which reaches the ground"
    ) in statements
    assert (
        "its channel samples are expected to give 2.584 nats of information about the competing "
        "interpretations, 38% of the 6.81 nats of uncertainty among 1,078 interpretation groups."
    ) in statements
    assert "narrow" not in statements and "about 92%" not in statements
    # TRN-03: no shape is called a bound, safe, or free of a protective system by its depth.
    for claim in ("upper bound", "needs no protective system", "excavation-safety"):
        assert claim not in statements
    # Without a reach recorded the package says nothing it cannot ground in the run's numbers.
    summary["trenches"]["settings"].pop("reach_m")
    (designs / "Designs_Summary.json").write_text(json.dumps(summary), encoding="utf-8")
    bare = trench_view(
        load_scene(spec, run, PackageSettings(area=AREA, declination_date=DATE), tmp_path / "d")
    )
    assert trench_caveats(bare) == []


def _along_strike(run) -> None:
    """The run's TV01 with a second programme trench along its strike, TR-01-2, laid parallel to
    TR-01 50 m north of it and named after it, as the drill calculation lays and names them (the
    owner's decision of 8 December 2026)."""

    from tests.test_drill_package import _trench

    designs = run / "06_designs"
    table = pd.read_csv(designs / "Trench_Designs.csv", dtype={"trench_id": str})
    first = table.trench_id == "TR-01"
    measures = [
        "ground_trench",
        "along_strike_m",
        "information_gain_nats",
        "added_information_nats",
    ]
    table.loc[first, measures] = [1, 0.0, 0.5, 0.5]
    further = _trench(
        "TR-01-2", "TV01-TR03", (600190.0, 5400300.0), (600310.0, 5400300.0), programme=True,
        rank=2, option=None, expected=30.0,
    ) | {
        "ground_trench": 2, "along_strike_m": 50.0, "information_gain_nats": 0.3,
        "added_information_nats": 0.12, "added_information_se_nats": 0.01,
    }  # fmt: skip
    pd.concat([table, pd.DataFrame([further])], ignore_index=True).to_csv(
        designs / "Trench_Designs.csv", index=False
    )
    summary = json.loads((designs / "Designs_Summary.json").read_text(encoding="utf-8"))
    summary["trenches"]["regions"][0]["programme_trenches"] = "TR-01; TR-01-2"
    (designs / "Designs_Summary.json").write_text(json.dumps(summary), encoding="utf-8")


def test_a_ground_s_trenches_along_its_strike_are_each_drawn_and_say_their_place(tmp_path):
    import matplotlib.pyplot as plt

    from mining_pipeline.products import drill_package_trenches
    from mining_pipeline.products.drill_package_plan import plan_figure
    from mining_pipeline.products.drill_package_sections import prepare_drawing
    from mining_pipeline.products.trench_package import methods

    spec, run = _synthetic_run(tmp_path)
    _with_trenches(run)
    _searched(run)
    _along_strike(run)
    scene = load_scene(spec, run, PackageSettings(area=AREA, declination_date=DATE), tmp_path / "c")
    view = trench_view(scene)
    assert [t["name"] for t in view.trench_designs if t["programme"]] == ["TR-01", "TR-01-2"]
    words = " ".join(" ".join(summary_lines(view, None, [])).split())
    assert "1. TR-01, across target volume TV01" in words
    assert "2. TR-01-2, across target volume TV01" in words
    assert (
        "It is one of 2 trenches laid parallel along the strike of TV01 (TR-01, TR-01-2), which "
        "together show whether it continues along strike; it lies 50 m along strike from TR-01."
    ) in words
    assert (
        "its samples would settle the 2nd most, given the trenches chosen before it on its "
        "ground, about which geological picture holds"
    ) in words
    statements = " ".join(" ".join(methods(prepare_drawing(view), None)).split())
    assert (
        "It is trench 2 of the 2 across TV01 along its strike, laid parallel to TR-01 +50 m along "
        "the strike from it, to test the ground's continuity"
    ) in statements
    assert "A ground with a strike adds trenches along it" in statements
    # The trench table ranks the further trench by what it adds to the first.
    _, _, rows, note = drill_package_trenches.trench_table(view, "Area")
    cells = {row["trench"]: row["information"] for row in rows}
    assert cells["TR-01-2"] == "2 of 2; adds 0.120 nats"
    assert "named after its first (-2, -3, ... along the strike)" in note
    # The drill package's line names both, and the plan draws both as programme trenches.
    lines = " ".join(drill_package_trenches.trench_package_line(view, lambda text, *_: [text]))
    assert "TR-01: target volume TV01." in lines and "TR-01-2: target volume TV01." in lines
    figure = plan_figure(prepare_drawing(view))
    try:
        labels = [text.get_text() for legend in figure.legends for text in legend.get_texts()]
        assert any(label.startswith("TR-01 (programme trench)") for label in labels)
        assert any(label.startswith("TR-01-2 (programme trench)") for label in labels)
    finally:
        plt.close(figure)


def test_a_trench_no_vehicle_reaches_carries_an_asterisk_and_one_footnote(tmp_path):
    """A trench kept at its best line though no vehicle reaches any line across its ground (the
    owner's decision of 8 December 2026 for holes, which the trenches follow) is named with an
    asterisk after its id in the summary and the trench table, each stating the footnote worded
    from the run's record once; its files keep its plain id."""

    from mining_pipeline.core.drilling.collar_sites import site_footnote
    from mining_pipeline.products import drill_package_trenches

    spec, run = _synthetic_run(tmp_path)
    _with_trenches(run)
    _searched(run)
    designs = run / "06_designs"
    table = pd.read_csv(designs / "Trench_Designs.csv")
    table["site_flag"] = ["unreachable", None]
    table["status"] = ["proposed, no accessible site", "option"]
    table.to_csv(designs / "Trench_Designs.csv", index=False)
    summary = json.loads((designs / "Designs_Summary.json").read_text(encoding="utf-8"))
    reach = {"travel_grade_deg": 15.0, "side_slope_deg": 10.0}
    summary["trenches"]["reachability"] = reach
    (designs / "Designs_Summary.json").write_text(json.dumps(summary), encoding="utf-8")
    scene = load_scene(spec, run, PackageSettings(area=AREA, declination_date=DATE), tmp_path / "c")
    view = trench_view(scene)
    first, option = view.trench_designs
    footnote = site_footnote({"reachability": reach}, trench=True)
    assert (first["name"], first["shown"], first["site_note"]) == ("TR-01", "TR-01*", footnote)
    assert (option["shown"], option["site_note"]) == ("TV01-TR02", "")
    words = " ".join(" ".join(summary_lines(view, None, ["AR-01", "AR-02"])).split())
    assert "1. TR-01*, across target volume TV01" in words and words.count(footnote) == 1
    _, _, rows, note = drill_package_trenches.trench_table(view, "Area")
    assert [row["trench"] for row in rows] == ["TR-01*", "TV01-TR02 (option)"]
    assert note.endswith(footnote)


def test_a_geology_run_adds_the_structure_around_the_proposed_trenches(tmp_path):
    import geopandas as gpd
    import matplotlib.pyplot as plt
    from shapely.geometry import LineString

    from mining_pipeline.products.drill_package_sections import prepare_drawing
    from mining_pipeline.products.drill_package_structure import structure_bounds, structure_figure

    spec, run = _synthetic_run(tmp_path)
    _with_trenches(run)
    geology = tmp_path / "geology_run" / "ASTER_20040101"
    geology.mkdir(parents=True)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"STD_CLASS": ["FAULT"]},
        geometry=[LineString([(600000, 5400400), (600500, 5400400)])],
        crs="EPSG:32649",
    ).to_file(geology / "Geological_Mapping.gpkg", layer="mapped_geological_trace")
    out = tmp_path / "trenches"
    execute(
        spec, run, out, dpi=30, area=AREA, declination_date=DATE,
        geology_run=tmp_path / "geology_run",
    )  # fmt: skip
    assert "Test_Area_Trench_Structure.png" in _facts(out)["pages"]
    settings = PackageSettings(area=AREA, declination_date=DATE)
    scene = load_scene(
        spec, run, settings, tmp_path / "cache", geology_run=tmp_path / "geology_run"
    )
    drawing = prepare_drawing(trench_view(scene))
    # Centred on the programme trench, 300 m around it, with no hole to centre on.
    x0, x1, y0, y1 = structure_bounds(drawing)
    assert x0 <= 600190.0 - 300.0 and x1 >= 600310.0 + 300.0
    assert (x0 + x1) / 2 == pytest.approx(600250.0) and (y0 + y1) / 2 == pytest.approx(5400250.0)
    figure = structure_figure(drawing)
    try:
        assert figure.get_suptitle().endswith(
            f"structure around the proposed trenches (run {scene.run_id})"
        )
        labels = [text.get_text() for legend in figure.legends for text in legend.get_texts()]
        assert any(label.startswith("TR-01 (programme trench)") for label in labels)
    finally:
        plt.close(figure)


def test_a_run_of_no_hole_has_its_trenches_drawn_with_why_trenching_tests_them(tmp_path):
    spec, run = _synthetic_run(tmp_path)
    _no_hole(run)
    out = tmp_path / "trenches"
    result = execute(spec, run, out, dpi=30, area=AREA, declination_date=DATE)
    assert result["trenches"] == ["TR-01"] and result["no_trench"] is None
    assert "Test_Area_Trench_TR-01.png" in _facts(out)["pages"]
    settings = PackageSettings(area=AREA, declination_date=DATE)
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    words = " ".join(" ".join(summary_lines(trench_view(scene), None, [])).split())
    (first,) = [t for t in _facts(out)["trenches"] if t["programme"]]
    assert (
        "it lies too near the surface for a hole: 4 of its cells lie deeper than the minimum "
        "target depth of 30 m, fewer than the 8 a hole needs"
    ) in first["why"]
    assert (
        "The run designed no hole; its drill package, Test_Area_Drill_Design_Package, says why."
    ) in words


def test_a_run_that_designed_no_trench_gets_a_short_package_saying_why(tmp_path):
    import geopandas as gpd

    from mining_pipeline.core.drilling.trench_design import TRENCH_COLUMNS

    spec, run = _synthetic_run(tmp_path)
    designs = run / "06_designs"
    pd.DataFrame(columns=list(TRENCH_COLUMNS)).to_csv(designs / "Trench_Designs.csv", index=False)
    record = {"programme": [], "regions": [
        {"region_id": "TV01", "cells_in_reach": 0, "status": "not reached", "reason": REACH,
         "programme_trench": ""}
    ]}  # fmt: skip
    (designs / "Designs_Summary.json").write_text(
        json.dumps({"trenches": record}), encoding="utf-8"
    )
    out = tmp_path / "trenches"
    result = execute(spec, run, out, dpi=30, area=AREA, declination_date=DATE)
    assert result["trenches"] == []
    why = result["no_trench"]
    assert why["statement"] == (
        "No trench was designed: no ground (TV01) has a trench that can be dug across it within "
        "the search's limits."
    )
    assert why["reasons"] == [f"TV01: not reached, {REACH}."]
    package = out / "package"
    facts = _facts(out)
    assert facts["no_trench"] == why
    assert facts["pages"] == [
        "Test_Area_Trench_Summary_1.png",
        "Test_Area_No_Trench.png",
        "Test_Area_Trench_Methods.png",
        "Test_Area_Trench_Sources.png",
        "Test_Area_Trench_Terms_Used.png",
    ]
    assert any(line.startswith(f"No trench: {why['statement']}") for line in facts["methods"])
    assert not (package / "tables").exists() or not list((package / "tables").glob("*"))
    layers = set(gpd.list_layers(package / "Test_Area_Trench_Package.gpkg").name)
    assert "target_footprints" in layers and "proposed_trenches" not in layers
    index = json.loads((package / "Test_Area_Trench_Package_Index.json").read_text("utf-8"))
    assert index["package"] == "trench design"


def test_a_run_that_records_no_trench_search_says_so(tmp_path):
    spec, run = _synthetic_run(tmp_path)
    result = execute(spec, run, tmp_path / "trenches", dpi=30, area=AREA, declination_date=DATE)
    assert result["trenches"] == []
    assert result["no_trench"] == {
        "statement": "No trench was designed: the run records no trench search (its designs "
        "stage wrote no Trench_Designs.csv).",
        "reasons": [],
    }


def test_a_run_of_no_target_volume_says_the_evidence_outlines_none(tmp_path):
    from types import SimpleNamespace

    from mining_pipeline.core.drilling.package_trenches import why_no_trench

    (tmp_path / "06_designs").mkdir()
    (tmp_path / "06_designs" / "Trench_Designs.csv").write_text("design_id\n", encoding="utf-8")
    no_hole = {
        "persistence_threshold": 0.5, "minimum_cells": 8, "realisations": 2100,
        "confidence": 0.95, "persistence_max": 0.31, "persistence_lower_max": 0.27,
        "decided_cells": 0, "regions": [],
        "undecided": [{"region_id": "UV01", "cells": 9, "persistence_max": 0.48}],
    }  # fmt: skip
    scene = SimpleNamespace(
        trench_designs=[], design_root=tmp_path, trench_record={"regions": []}, no_hole=no_hole
    )
    why = why_no_trench(scene)  # ty: ignore[invalid-argument-type]
    assert why is not None
    assert why["statement"] == (
        "No trench was designed because the evidence outlines no ground to trench: no group "
        "of 8 or more cells reached the persistence bar of 0.5, no near miss reaches the ground "
        "and no shared surface anomaly was found."
    )
    first, second = why["reasons"]
    assert "The most persistent cell of the area reached 0.31 (0.27 at the" in first
    assert second.endswith(
        "no target trench is designed for it, and it is tested as a near miss where a near-miss "
        "trench can reach it."
    )


def test_the_trench_package_is_an_operation_beside_the_drill_package():
    from mining_pipeline.core.datasets.code_identity import static_dependency_records
    from mining_pipeline.engine.phase_registry import OPERATION_IDS, operation_spec

    drill, trench = operation_spec("drilling.package"), operation_spec("drilling.trench-package")
    assert OPERATION_IDS.index(trench.id) == OPERATION_IDS.index(drill.id) + 1
    # One invocation serves both packages, less the run only holes read; the hole-value run gives
    # the deposit-body trenches their value and class.
    assert set(trench.input_keys) == set(drill.input_keys) - {"compare_run"}
    assert trench.native_keys == drill.native_keys
    seeds = ["mining_pipeline.engine.workflows.operations", trench.module]
    covered = {record.module for record in static_dependency_records(seeds)}
    assert {
        "mining_pipeline.products.trench_package",
        "mining_pipeline.products.drill_package_structure",
    } <= covered


def test_a_ground_whose_trench_would_settle_nothing_is_listed_and_not_drawn(tmp_path):
    from types import SimpleNamespace

    from mining_pipeline.core.drilling.package_trenches import why_no_trench
    from mining_pipeline.core.drilling.trench_design import CONSIDERED
    from mining_pipeline.products.trench_package import unproposed_lines
    from tests.test_drill_package import _trench

    reason = (
        "its best trench (SA01-TR01, 60 m at azimuth 90) would settle nothing in the models: its "
        "channel samples are expected to tell 0.0000 nats about the competing interpretations "
        "(standard error 0.0000), below the 0.0001 nats a proposed trench must tell, and it "
        "crosses target in 0.00 of the plausible models"
    )
    spec, run = _synthetic_run(tmp_path)
    _with_trenches(run)
    _searched(run)
    designs = run / "06_designs"
    table = pd.read_csv(designs / "Trench_Designs.csv")
    row = _trench(
        "", "SA01-TR01", (600400.0, 5400250.0), (600460.0, 5400250.0), programme=False,
        expected=0.0,
    )  # fmt: skip
    row.update(region_id="SA01", status=CONSIDERED, purpose=f"Considered, not proposed: {reason}.")
    pd.concat([table, pd.DataFrame([row])]).to_csv(designs / "Trench_Designs.csv", index=False)
    summary = json.loads((designs / "Designs_Summary.json").read_text(encoding="utf-8"))
    summary["trenches"]["regions"].append(
        {"region_id": "SA01", "ground_kind": "shared anomaly", "status": CONSIDERED,
         "reason": reason, "programme_trench": ""}
    )  # fmt: skip
    (designs / "Designs_Summary.json").write_text(json.dumps(summary), encoding="utf-8")
    settings = PackageSettings(area=AREA, declination_date=DATE)
    view = trench_view(load_scene(spec, run, settings, tmp_path / "cache"))
    # Its line is not drawn, as an option or otherwise; the summary lists its ground and why.
    assert [t["design_id"] for t in view.trench_designs] == ["TV01-TR01", "TV01-TR02"]
    words = " ".join(" ".join(summary_lines(view, None, [])).split())
    assert "CONSIDERED, NOT PROPOSED (their channel samples would settle nothing)" in words
    assert f"SA01: {reason}." in words
    assert "SA01-TR01 across" not in words
    # A run whose every ground was considered and not proposed says why none is proposed.
    scene = SimpleNamespace(
        trench_designs=[], design_root=run, no_hole=view.no_hole,
        trench_record={"regions": [{"region_id": "SA01", "status": CONSIDERED, "reason": reason}]},
    )  # fmt: skip
    why = why_no_trench(scene)  # ty: ignore[invalid-argument-type]
    assert why is not None
    assert why["statement"] == (
        "No trench is proposed: the trenches across SA01 would settle nothing in the models, so "
        "they are considered and not proposed."
    )
    assert why["reasons"] == [f"SA01: {CONSIDERED}, {reason}."]
    lines = unproposed_lines(scene)  # ty: ignore[invalid-argument-type]
    assert lines[1].startswith("CONSIDERED, NOT PROPOSED")


def test_trench_settings_never_call_a_depth_or_wall_angle_a_safety_finding():
    """TRN-03: the excavation references the trench settings cite qualify themselves. The US
    rule's shallow exception needs a competent person's examination of the ground, a wall angle
    says nothing of working on the slope, and the costed section bounds nothing."""

    from mining_pipeline.core.drilling.trench_settings import TRENCH_BASES, TrenchSearch
    from mining_pipeline.products.proposed_trenches import dimensions, drawn_section_m2

    words = " ".join(TRENCH_BASES.values())
    for claim in ("upper bound", "needs no protective system", "at which a protective system"):
        assert claim not in words
    assert "competent person" in TRENCH_BASES["pit_depth_m"]
    assert "not about whether people can travel or work" in TRENCH_BASES["pit_slope_deg"]
    assert "neither a bound nor a design" in TRENCH_BASES["wall_slope_h_per_v"]
    # The two sections the package states: the costed one and the one the view draws.
    search = TrenchSearch()
    keys = ("reach_m", "width_m", "wall_slope_h_per_v", "pit_width_m", "pit_depth_m")
    drawn = dimensions({}, {key: float(getattr(search, key)) for key in keys}, "defaults")
    assert search.section_m2() == pytest.approx(12.0)
    assert drawn_section_m2(drawn) == pytest.approx(3.0 + 1.48**2)
    shallow = dimensions({"reach_m": 1.2}, {key: float(getattr(search, key)) for key in keys}, "")
    assert drawn_section_m2(shallow) == pytest.approx(1.2)
