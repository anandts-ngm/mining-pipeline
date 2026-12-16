"""drilling.package draws a finished drill calculation as it stands, from the run's own outputs."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.package_models import class_runs
from mining_pipeline.core.drilling.package_scene import (
    PackageScene,
    PackageSettings,
    load_scene,
    renumbered,
)
from mining_pipeline.engine.workflows.drill_package import execute
from mining_pipeline.products import color_ramps
from mining_pipeline.products.drill_package_plan import SOIL_CLASSES
from mining_pipeline.products.drill_package_sections import (
    COMPOSITE_CMAP,
    PANEL_QUANTITIES,
    deepest_admitted_depth,
    design_colour,
    first_exceedance_depth,
)

EPSG = 32649
ORIGIN = (600000.0, 5400000.0, 800.0)
CELL = 25.0
SHAPE = (20, 20, 8)
# The target: a block of cells 4 x 4 x 2 below the middle of the grid.
BLOCK = (slice(8, 12), slice(8, 12), slice(4, 6))


def _terrain(path):
    import rasterio
    from rasterio.transform import from_origin

    x0, y1, step, size = 599500.0, 5401000.0, 10.0, 200
    x = x0 + step * (np.arange(size) + 0.5)
    elevation = np.tile(1000.0 + 0.01 * (x - 600000.0), (size, 1)).astype("float32")
    profile = {
        "driver": "GTiff",
        "width": size,
        "height": size,
        "count": 1,
        "dtype": "float32",
        "crs": f"EPSG:{EPSG}",
        "transform": from_origin(x0, y1, step, step),
        "nodata": -9999.0,
    }
    with rasterio.open(path, "w", **profile) as target:
        target.write(elevation, 1)


def _design(design_id, hole_id, e, n, azimuth, *, rank=1, hit=0.8, **extra):
    row = {
        "design_id": design_id,
        "drill_hole_id": hole_id,
        "region_id": "TV01",
        "easting": e,
        "northing": n,
        "rl_m": 1000.0 + 0.01 * (e - 600000.0),
        "azimuth_deg": azimuth,
        "dip_deg": -60.0,
        "planned_depth_m": 200.0,
        "hit_fraction": hit,
        "deviated_hit_fraction": hit - 0.05,
        "expected_target_m": 30.0,
        "entry_m_p10": 80.0,
        "entry_m_p50": 90.0,
        "entry_m_p90": 100.0,
        "exit_m_p10": 110.0,
        "exit_m_p50": 125.0,
        "exit_m_p90": 140.0,
        "target_m_p10": 10.0,
        "target_m_p50": 30.0,
        "target_m_p90": 45.0,
        "information_gain_nats": 0.5,
        "programme_rank": rank,
        "stage": "INITIAL",
        "rig": "C1300",
        "terrain_slope_deg": 2.0,
    }
    row.update(extra)
    return row


def _log(hole_id):
    return pd.DataFrame(
        {
            "drill_hole_id": hole_id,
            "from_m": np.arange(0.0, 200.0, 10.0),
            "to_m": np.arange(10.0, 210.0, 10.0),
            "target_fraction": [0.0] * 8 + [0.7] * 5 + [0.1] * 7,
            "class_cover": [1.0] * 2 + [0.0] * 18,
            "class_volcanic": [0.0] * 2 + [1.0] * 18,
        }
    )


def _synthetic_run(tmp_path, *, stations=True, grade=True):
    """A finished run of one area: its specification, targets, geology, a drilled hole, soil, a
    programme of two holes, one Pareto-optimal option and two declared holes."""

    import geopandas as gpd
    from shapely.geometry import box

    terrain = tmp_path / "terrain.tif"
    _terrain(terrain)
    spec = {
        "project": "Test licence - Area",
        "epsg": EPSG,
        "seed": 7,
        "terrain": str(terrain),
        "vertical_datum": "test datum",
        "grid": {"extent": {"footprints": []}},
        "targets": {
            "persistence_threshold": 0.5,
            "minimum_cells": 8,
            "sources": {"downhole": {"elements": {"Cu": {"threshold": 0.1}}}},
        },
        "grade_model": {"elements": {"Cu": {"cutoffs": [0.1], "target_cutoff": 0.1}}},
        "surface": {"elements": {"Cu": {"population": "lab", "basis": "synthetic"}}},
        "designs": {
            "search": {
                "core_size": "HQ",
                "deviation_draws": 8,
                "sd_azimuth_deg_per_100m": 2.0,
                "sd_dip_deg_per_100m": 1.0,
                "setout_sd_m": 2.0,
            }
        },
    }
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    run = tmp_path / "runs" / "test-run" / "phases" / "11" / "scientific"
    for folder in ("00_extent", "01_holes", "02_geology", "04_surface", "05_targets", "06_designs"):
        (run / folder).mkdir(parents=True)
    (run / "Operation_Native_Spec.json").write_text(json.dumps(spec), encoding="utf-8")
    extent = gpd.GeoDataFrame(geometry=[box(600000, 5400000, 600500, 5400500)], crs=f"EPSG:{EPSG}")  # ty: ignore[no-matching-overload]
    extent.to_file(run / "00_extent" / "Analysis_Extent.gpkg")

    persistence = np.full(SHAPE, 0.1)
    persistence[BLOCK] = 0.8
    cells = int((persistence >= 0.5).sum())
    np.savez(
        run / "05_targets" / "Target_Model.npz",
        origin=np.array(ORIGIN),
        cell=CELL,
        shape=np.array(SHAPE),
        persistence=persistence.ravel(),
        belief=(persistence * 0.6).ravel(),
    )
    informed = np.zeros(SHAPE)
    informed[BLOCK] = 1.0
    grades = {
        "Cu_informed": informed.ravel(),
        "Cu_mean": (0.2 * informed).ravel(),
        "Cu_p50": (0.2 * informed).ravel(),
        "Cu_p_above_0.1": (0.7 * informed).ravel(),
    }
    if grade:
        np.savez(run / "05_targets" / "Grade_Model.npz", **grades)  # ty: ignore[invalid-argument-type]
    centre = [ORIGIN[a] + CELL * (s.start + s.stop) / 2 for a, s in enumerate(BLOCK)]
    pd.DataFrame(
        [
            {
                "region_id": "TV01",
                "cells": cells,
                "volume_m3": cells * CELL**3,
                "centroid_easting": centre[0],
                "centroid_northing": centre[1],
                "centroid_elevation_m": centre[2],
                "elevation_p10_m": centre[2] - 10,
                "elevation_p50_m": centre[2],
                "elevation_p90_m": centre[2] + 10,
                "persistence_mean": 0.8,
                "persistence_max": 0.8,
                "belief_mean": 0.48,
                "plausibility_mean": 0.9,
                "evidence_geology": "neutral",
                "evidence_surface": "supports",
            }
        ]
    ).to_csv(run / "05_targets" / "Target_Regions.csv", index=False)

    classes = np.zeros((3, int(np.prod(SHAPE))), np.int16)
    classes[:, :] = 1
    np.savez(run / "02_geology" / "Geology_Classes.npz", classes=classes, weights=np.ones(3))
    (run / "02_geology" / "Geology_Summary.json").write_text(
        json.dumps({"class_names": ["cover", "volcanic"], "unit_classes": {"V1": "volcanic"}}),
        encoding="utf-8",
    )

    pd.DataFrame(
        [
            {
                "hole_id": "DH-1",
                "role": "historical",
                "easting": 600320.0,
                "northing": 5400310.0,
                "length_m": 120.0,
                "position_basis": "surveyed",
            }
        ]
    ).to_csv(run / "01_holes" / "Holes.csv", index=False)
    composites = pd.DataFrame(
        {
            "hole_id": "DH-1",
            "element": "Cu",
            "from_m": np.arange(0.0, 120.0, 4.0),
            "to_m": np.arange(4.0, 124.0, 4.0),
            "value": np.linspace(0.01, 0.3, 30),
        }
    )
    composites.to_csv(run / "01_holes" / "Composites.csv", index=False)
    # The analyses declare ppm, so a quoted composite must not read as per cent.
    composites.assign(unit="ppm").to_csv(run / "01_holes" / "Analyses.csv", index=False)
    pd.DataFrame(
        [
            {
                "hole_id": "DH-1",
                "from_m": 0.0,
                "to_m": 20.0,
                "class_name": "cover",
                "text": "Почвенно-растительный слой",
            },
            {
                "hole_id": "DH-1",
                "from_m": 20.0,
                "to_m": 120.0,
                "class_name": "volcanic",
                "text": "Андезит с вкрапленностью пирита и халькопирита, лимонит по пириту",
            },
        ]
    ).to_csv(run / "01_holes" / "Logged_Classes.csv", index=False)

    (run / "04_surface" / "Surface_Summary.json").write_text(
        json.dumps({"elements": {"Cu": {"fence_ppm": 30.0}}}), encoding="utf-8"
    )
    if stations:
        e, n = np.meshgrid(
            np.arange(600050.0, 600500.0, 100.0), np.arange(5400050.0, 5400500.0, 100.0)
        )
        values = np.where(
            (np.abs(e - centre[0]) < 120) & (np.abs(n - centre[1]) < 120), 80.0, 10.0
        ).ravel()
        infill = np.arange(values.size) % 3 == 0
        pd.DataFrame(
            {
                "sample_id": [f"S{k}" for k in range(values.size)],
                "easting": e.ravel(),
                "northing": n.ravel(),
                "population": np.where(infill, "pxrf", "lab"),
                "value_ppm": values,
                "indicator": (values > 30).astype(float),
                "infill": infill,
            }
        ).to_csv(run / "04_surface" / "Surface_Cu_Stations.csv", index=False)

    designs = run / "06_designs"
    pd.DataFrame(
        [
            _design("D-0001", "AR-01", 600150.0, 5400250.0, 90.0, rank=1, hit=0.6),
            _design("D-0002", "AR-02", 600250.0, 5400150.0, 0.0, rank=2, hit=0.9),
        ]
    ).to_csv(designs / "Drill_Programme.csv", index=False)
    pd.DataFrame(
        [
            _design(
                "D-0003",
                "",
                600400.0,
                5400250.0,
                270.0,
                hit=0.7,
                pareto_optimal=True,
                utility_median=1.0,
            )
        ]
    ).to_csv(designs / "Design_Options.csv", index=False)
    pd.concat([_log("AR-01"), _log("AR-02")]).to_csv(designs / "Predicted_Logs.csv", index=False)
    declared = [
        _design("V-1", "V-1", 600150.0, 5400200.0, 60.0, hit=0.7, status="evaluated"),
        _design("V-2", "V-2", 600350.0, 5400250.0, 250.0, hit=0.85, status="evaluated"),
        _design("V-3", "V-3", 600350.0, 5400350.0, 250.0, status="outside the extent"),
    ]
    pd.DataFrame(declared).to_csv(designs / "Declared_Designs.csv", index=False)
    pd.concat([_log("V-1"), _log("V-2")]).to_csv(
        designs / "Declared_Predicted_Logs.csv", index=False
    )
    return spec_path, run


def test_a_programme_is_drawn_from_the_runs_own_tables(tmp_path):
    import sqlite3

    import geopandas as gpd

    from mining_pipeline.products.qgis_project import read_qgz_layers

    spec, run = _synthetic_run(tmp_path)
    out = tmp_path / "package"
    result = execute(
        spec, run, out, area="Test Area", declination_date="2026-10-28", dpi=30, hole_data=True
    )
    assert result["designs"] == ["AR-01", "AR-02"] and result["volumes"] == ["TV01"]
    assert result["package"] == "package/Test_Area_Drill_Design_Package.pdf"
    package = out / "package"
    table = pd.read_csv(package / "tables" / "Test_Area_Design_Table.csv")
    # Programme holes first in the run's order, then the Pareto-optimal option; every entry, exit and
    # hit fraction is the run's.
    assert list(table.design_id) == ["D-0001", "D-0002", "D-0003"]
    assert list(table.hit_fraction) == [0.6, 0.9, 0.7]
    assert list(table.entry_along_m_p50) == [90.0, 90.0, 90.0]
    assert table.entry_vertical_m_p50.iloc[0] == pytest.approx(
        90.0 * np.sin(np.radians(60.0)), abs=0.05
    )
    # A spreadsheet opens the design table's rock-unit names as written.
    assert (package / "tables" / "Test_Area_Design_Table.csv").read_bytes()[:3] == b"\xef\xbb\xbf"
    assert (package / "Test_Area_Drill_Design_Package.pdf").is_file()
    facts = json.loads(
        (package / "Test_Area_Drill_Design_Package_Facts.json").read_text(encoding="utf-8")
    )
    assert [d["best"] for d in facts["designs"]] == [True, False, False]
    first = facts["designs"][0]
    assert first["zone_values"][-1].startswith("persistence up to 0.80")
    # The soil statement counts the stations converted from pXRF.
    assert "pXRF converted to the laboratory scale" in " ".join(first["expect"])
    assert any("galena" in line or "chalcopyrite" in line for line in first["expect"])
    # The report closes with the Methods and Sources sheets, then the terms its pages print.
    assert facts["pages"][-3:] == [
        "Test_Area_Methods.png",
        "Test_Area_Sources.png",
        "Test_Area_Terms_Used.png",
    ]
    layers = set(" ".join(facts["geopackage_layers"]).split())
    assert {"collars", "traces", "survey_10m", "target_footprints", "historical_holes"} <= layers
    assert {"soil_stations", "analysis_extent"} <= layers

    gpkg = package / "Test_Area_Drill_Design_Package.gpkg"
    drilled = gpd.read_file(gpkg, layer="historical_holes")
    assert drilled.best_composites.iloc[0].startswith("Cu 0.3 ppm at")
    # Every table carries the style the sheets draw it in: the first hole green, the option sky
    # blue, the target volumes magenta.
    with sqlite3.connect(gpkg) as connection:
        styles = dict(connection.execute("SELECT f_table_name, styleQML FROM layer_styles"))
    assert set(styles) == {name.split(" ")[0] for name in facts["geopackage_layers"]}
    assert 'attr="design_id"' in styles["collars"] and "0,255,0,255" in styles["collars"]
    assert "0,191,255,255" in styles["traces"]
    assert "255,0,255,64" in styles["target_footprints"]
    assert 'attr="fence_ratio"' in styles["soil_stations"]
    # A drilled hole takes its campaign's colour, as every view and sheet draws it.
    from mining_pipeline.products.qgis_project import qgis_rgba

    for role in set(drilled.role):
        colour = color_ramps.hole_colour(role == "historical")
        assert qgis_rgba(colour) in styles["historical_holes"], role
    # The QGIS project reads the GeoPackage beside it, grouped as the sheets are.
    project = read_qgz_layers(package / "Test_Area_Drill_Design_Package.qgz")
    assert all(
        layer["datasource"].startswith("Test_Area_Drill_Design_Package.gpkg|layername=")
        for layer in project
    )
    assert {"Drill designs", "Target volumes", "Soil", "Outlines"} <= {
        layer["group"] for layer in project
    }
    index = json.loads(
        (package / "Test_Area_Drill_Design_Package_Index.json").read_text(encoding="utf-8")
    )
    roles = {item["file"]: item["role"] for item in index["outputs"]}
    assert roles["Test_Area_Drill_Design_Package.gpkg"] == "layers"
    assert roles["Test_Area_Drill_Design_Package.qgz"] == "project"
    assert roles["Test_Area_Drill_Design_Package_Sources.csv"] == "sources"
    assert roles["Test_Area_Drill_Design_Package_Facts.json"] == "facts"
    assert roles["tables/Test_Area_Design_Along_Hole.csv"] == "table"
    assert roles["Hole_Data/AR-01/AR-01_Values_Along_Hole_2.5m.csv"] == "table"
    assert (package / "Hole_Data" / "AR-01" / "AR-01_Predicted_Logs.csv").is_file()
    # The area's workbook of hole data holds the summary and each hole's two tables, each on a
    # sheet of its own (products.workbooks.write_workbook).
    import openpyxl

    workbook = openpyxl.load_workbook(package / "Hole_Data" / "Test_Area_Hole_Data.xlsx")
    holes = sorted(path.name for path in (package / "Hole_Data").iterdir() if path.is_dir())
    assert workbook.sheetnames == [
        "Summary",
        *(f"{hole} {table}" for hole in holes for table in ("along hole", "intervals")),
    ]
    # Every input is recorded with its fingerprint, and nothing is left at the run's root.
    assert any(item["input"] == "hole specification" and item["sha256"] for item in facts["inputs"])
    assert sorted(path.name for path in out.iterdir()) == ["package"]
    # The methods name the shared standard's palettes, and nothing of the old red-blue scheme.
    flat = " ".join(" ".join(facts["methods"]).split())
    assert "Drawn from drill calculation run test-run" in flat
    for words in (
        "chargeability plasma",
        "resistivity viridis",
        "susceptibility geophysics rainbow",
        "YlOrRd",
    ):
        assert words in flat
    for retired in ("RdYlBu", "Blues", "pale centre", "blue low", "red-blue"):
        assert retired not in flat


def test_every_plan_and_section_takes_its_whole_panel_at_true_scale(tmp_path, monkeypatch):
    from tests.helpers.sheets import a4_landscape, record

    panels = record(monkeypatch)
    spec, run = _synthetic_run(tmp_path)
    execute(spec, run, tmp_path / "package", area="Test", declination_date="2026-10-28", dpi=30)
    # Every page, the plan, the structure map, the tables and the long sections among them, is
    # A4 landscape.
    assert {p.page for p in panels} == {(11.69, 8.27)}
    (pdf,) = (tmp_path / "package" / "package").glob("*.pdf")
    assert a4_landscape(pdf)
    # The two holes reach differently far and deep, the lines run their own lengths: every plan
    # and section still takes its whole panel, each section at one scale along and down.
    assert not [(p.sheet, p.title) for p in panels if p.equal and p.shrunk]
    sections = [p for p in panels if "_Section_" in p.sheet and "_Long_" not in p.sheet]
    sections = [p for p in sections if p.title[:2] in ("a.", "b.", "c.")]
    assert len({p.sheet for p in sections}) >= 2
    assert len({tuple(round(value, 2) for value in p.drawn[2:]) for p in sections}) == 1
    longs = [p for p in panels if "_Long_Section_" in p.sheet and p.title]
    assert longs and len({(p.page, tuple(round(v, 2) for v in p.drawn)) for p in longs}) == 1
    for p in [*sections, *longs]:
        x0, x1, z0, z1 = p.limits
        assert (x1 - x0) / p.drawn[2] == pytest.approx((z1 - z0) / p.drawn[3], rel=1e-3)


def test_a_long_section_is_a_page_per_quantity_across_the_page_at_true_scale(tmp_path, monkeypatch):
    from mining_pipeline.products import sheet_package
    from tests.helpers.sheets import a4_landscape, record

    panels = record(monkeypatch)
    words: dict[str, list[str]] = {}
    keys: dict[str, list[str]] = {}
    axes_names: dict[str, list[str]] = {}
    saving = sheet_package.save_sheet

    def keeping_words(figure, destination, **kwargs):
        words[destination.name] = [text.get_text() for text in figure.texts]
        keys[destination.name] = [
            text.get_text() for legend in figure.legends for text in legend.get_texts()
        ]
        axes_names[destination.name] = [axes.get_xlabel() for axes in figure.axes]
        return saving(figure, destination, **kwargs)

    monkeypatch.setattr(sheet_package, "save_sheet", keeping_words)
    spec, run = _synthetic_run(tmp_path)
    out = tmp_path / "package"
    execute(spec, run, out, area="Test", declination_date="2026-10-28", dpi=30)
    package = out / "package"
    facts = json.loads((package / "Test_Drill_Design_Package_Facts.json").read_text("utf-8"))
    # The one long section, through the target volume, is two pages in a row in the appendix
    # after the holes' sections and the drilled holes' logs, behind a page saying what the
    # appendix holds: chargeability and resistivity, named to sort so. The notes page that says
    # what every section draws stays after the plan, ahead of the hole sections. The synthetic
    # area has no magnetic model, so it gets no susceptibility page (an area with one does:
    # tests/test_drill_package_no_magnetics.py).
    pages = facts["pages"]
    longs = [page for page in pages if "_Long_Section_" in page]
    stem = longs[0].removesuffix("_Chargeability.png")
    assert longs == [f"{stem}_{q}.png" for q in ("Chargeability", "Resistivity")]
    assert longs == sorted(longs)
    first = pages.index(longs[0])
    assert pages[first : first + 2] == longs
    assert pages[first - 1] == "Test_Appendix_Long_Sections.png"
    assert "_Log_" in pages[first - 2]
    notes_at = pages.index("Test_Sections_Notes.png")
    assert pages[notes_at - 1] == "Test_Plan.png" and "_Section_" in pages[notes_at + 1]
    assert max(i for i, page in enumerate(pages) if "_Section_AR" in page) < first
    notes = " ".join(words["Test_Sections_Notes.png"])
    assert "Long sections" in notes and "Hole sections" in notes and "Colours" in notes
    assert stem.removeprefix("Test_Long_Section_") in " ".join(
        words["Test_Appendix_Long_Sections.png"]
    )
    # The PDF and the index hold them too.
    assert facts["pdf_pages"] == len(pages)
    assert a4_landscape(package / facts["pdf"])
    index = json.loads((package / "Test_Drill_Design_Package_Index.json").read_text("utf-8"))
    assert set(longs) <= {item["file"] for item in index["outputs"]}
    # Each page is A4 landscape and names its quantity in its title; its one panel is drawn
    # across the page's whole width at true scale, over the same ground and in the same place
    # on both, its scale under its station axis and its key in a row under that; the page
    # writes nothing beside it but its heading.
    from mining_pipeline.products import package_frame as frame
    from mining_pipeline.products.drill_package_long import long_slots

    ((left, bottom, across, up),) = long_slots(1)
    quantities = ("chargeability", "resistivity")
    shown = set()
    for page, quantity in zip(longs, quantities, strict=True):
        (panel,) = [p for p in panels if p.sheet == page and p.title]
        assert panel.page == (11.69, 8.27)
        assert panel.title.lower().startswith(quantity)
        assert (
            f", {quantity},\nground to at least 350 m below it, no vertical exaggeration"
            in (words[page][0])
        )
        # The section is long for its depth, so it fills its slot's width, and reaches down to
        # the foot of the figure area.
        assert not panel.shrunk
        assert panel.drawn == pytest.approx(
            (left * 11.69, bottom * 8.27, across * 11.69, up * 8.27), abs=0.01
        )
        x0, x1, z0, z1 = panel.limits
        assert (x1 - x0) / panel.drawn[2] == pytest.approx((z1 - z0) / panel.drawn[3], rel=1e-3)
        shown.add(tuple(round(value, 1) for value in panel.limits))
        scale = f"scale 1:{(x1 - x0) / (panel.drawn[2] * 0.0254):,.0f} on A4"
        assert any(scale in name and "EPSG:" in name for name in axes_names[page])
        assert len(words[page]) == 1
    assert len(shown) == 1
    # The panel and its colour bar take the page's width between its margins: the panel itself
    # 84 % of the page's width, where the notes column left it 58 %.
    assert left + across == pytest.approx(frame.RIGHT - frame.x_room(frame.BAR_IN))
    assert across > 0.83
    # Every page keys the depth of investigation, and the target volume the section runs
    # through.
    assert all("depth of investigation" in keys[page] for page in longs)
    assert all("target volume" in keys[page] for page in longs)
    # No model reaches this section, so no page contours a chargeable threshold, draws a model's
    # base or hatches ground that no model reaches, and none keys them (the key follows the
    # panel: see the test below).
    assert not any(
        key.startswith(("model base", "no model", "chargeable threshold"))
        for page in longs
        for key in keys[page]
    )


def test_every_figure_page_keeps_its_parts_apart_in_one_page_frame(tmp_path, monkeypatch):
    """Every figure page draws its figure in the page frame's figure area and its key, notes and
    text in the column beside it, but a section page, which has no column: a long section draws
    its panels across the page's whole width and its key in a row under them, a hole section its
    key and text in the slot below panel b. Nothing a page writes runs into anything else or off
    the page, with a long area name and a long hole label too; a hole section's panels are of one
    size (the owner's requests of 3 and 4 December 2026)."""

    from mining_pipeline.products import package_frame as frame
    from mining_pipeline.products.drill_package_sections import SECTION_KEY, SECTION_PANELS
    from tests.helpers.sheets import collisions, record, record_parts

    sheets = record_parts(monkeypatch)
    panels = record(monkeypatch)
    spec, run = _synthetic_run(tmp_path)
    label = (
        "AR-01 (programme hole 1, the run's AR-07 renumbered by its hit fraction, design D-0001)"
    )
    execute(
        spec, run, tmp_path / "package", area="Test Area of the Northern Prospect Group",
        declination_date="2026-10-28", dpi=30, labels={"AR-01": label},
    )  # fmt: skip
    kinds = {"_Plan.png": [], "_Long_Section_": [], "_Section_AR": [], "_Log_": []}
    for name in sheets:
        for kind, found in kinds.items():
            if kind in name:
                found.append(name)
    assert all(kinds.values()), kinds

    def inside(box, rect) -> bool:
        left, bottom, width, height = rect
        return (
            box[0] >= left - 0.002
            and box[1] >= bottom - 0.002
            and box[2] <= left + width + 0.002
            and box[3] <= bottom + height + 0.002
        )

    key_row = (
        frame.LEFT, frame.BOTTOM, frame.RIGHT - frame.LEFT, frame.y_room(frame.KEY_ROW_IN)
    )  # fmt: skip
    for name in (name for found in kinds.values() for name in found):
        parts = sheets[name]
        assert collisions(parts) == [], name
        if "_Long_Section_" in name:
            right, beside = frame.RIGHT, [key_row]
        elif "_Section_AR" in name:
            # The synthetic area has no IP and no magnetic model: panel a. draws the hole on its
            # ground alone, and the slots of b. and c. each hold a line saying why they are empty.
            right, beside = frame.RIGHT, [SECTION_KEY, SECTION_PANELS[1], SECTION_PANELS[2]]
        else:
            right, beside = frame.FIGURE_RIGHT, [frame.COLUMN]
        for part in parts:
            if part.name == "heading":
                continue
            # A panel lies in the figure area (a section's the page's whole width); a key, a
            # note or the drilled composites' colour bars in the column, the key's row or slot.
            figure = part.name.startswith("axes") and part.box[2] <= right + 0.002
            assert figure or any(inside(part.box, rect) for rect in beside), (name, part)
    for name in kinds["_Section_AR"]:
        drawn = [p for p in panels if p.sheet == name and p.title[:3] in ("a. ", "b. ")]
        assert len(drawn) == 1
        assert drawn[0].title.startswith("a. The hole on its ground: no IP survey covers Test")
        said = [part.name for part in sheets[name] if part.name.startswith("text ")]
        for slot in ("b. Resistivity: no IP survey", "c. Magnetic susceptibility: no magnetic"):
            assert any(words.startswith(f"text '{slot}") for words in said), (slot, said)
        for panel, slot in zip(drawn, SECTION_PANELS, strict=False):
            assert not panel.shrunk
            assert panel.drawn[2:] == pytest.approx((slot[2] * 11.69, slot[3] * 8.27), abs=0.01)


def test_a_hole_quotes_the_runs_toe_spread_alike_on_its_design_page_and_by_its_section(tmp_path):
    """The design page and the text beside the hole's section quote one toe spread, the run's
    (``toe_lateral_spread_p90_m``), by one name: the package draws its own deviation paths
    only for the envelope."""

    from mining_pipeline.products.drill_package import interval_lines
    from mining_pipeline.products.drill_package_hole_section import section_text

    spec, run = _synthetic_run(tmp_path)
    settings = PackageSettings(area="Test Area", declination_date="2026-10-28")
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    d = scene.designs[0]
    assert np.isfinite(d["row"]["deviated_hit_fraction"]) and "toe_spread_p90" not in d
    d["row"]["toe_lateral_spread_p90_m"] = 11.54
    words = "toe spread p90 11.5 m in plan"
    for lines in (section_text(d), interval_lines(d)):
        text = " ".join(" ".join(lines).split())
        assert text.count("toe spread") == 1 and words in text


def test_a_long_section_keys_only_what_its_panels_draw():
    """A long section's key names the dashed line at a model's base, the hatch over ground no
    model reaches, a target volume, the chargeable threshold, a campaign of drilled holes, a
    trench, a design option, a deviation envelope and each programme hole only where its panels
    draw them (``drill_package_sections.PanelDrawn``), whatever the package holds."""

    from mining_pipeline.products.drill_package_long import _key
    from mining_pipeline.products.drill_package_sections import PanelDrawn
    from mining_pipeline.products.ip_section_display import BASE_LINE, NO_MODEL_HATCH

    design = {"azimuth_grid": 90.0, "dip": -60.0, "length": 300.0, "index": 0, "best": True}
    designs = [
        {**design, "name": "PH-01", "shown": "PH-01", "programme": True},
        {**design, "name": "PH-02", "shown": "PH-02", "programme": True, "index": 1},
        {**design, "name": "OPT-1", "shown": "OPT-1", "programme": False},
    ]
    scene = SimpleNamespace(
        holes=[{"role": "historical"}, {"role": "current"}], spec={}, volumes=[{"name": "TV01"}],
        designs=designs, trenches=[{"id": "TR-01"}], composite_length_m=2.0,
    )  # fmt: skip

    def labels(**drawn):
        return {item.get_label(): item for item in _key(scene, PanelDrawn(**drawn))}  # ty: ignore[invalid-argument-type]

    base, hatch = "model base: no model below it", "no model: hatched, drawn in no colour"
    # A page whose panels draw none of them keys the depth of investigation alone.
    assert list(labels()) == ["depth of investigation"]
    assert set(labels(hatched=True)) - set(labels()) == {hatch}
    both = labels(based=True, hatched=True)
    assert both[base].get_color() == BASE_LINE["color"]
    assert both[hatch].get_hatch() == NO_MODEL_HATCH["hatch"] * 2
    assert both[hatch].get_facecolor()[3] == 0.0
    assert set(labels(volumes=True)) - set(labels()) == {"target volume"}
    assert set(labels(contour=True)) - set(labels()) == {"chargeable threshold"}
    assert set(labels(trenches=True)) - set(labels()) == {"trench (logged zones in colour)"}
    assert set(labels(options=True)) - set(labels()) == {"Pareto-optimal design option"}
    assert set(labels(envelopes=True)) - set(labels()) == {"deviation envelope (p5-p95)"}
    # Only the programme hole the page draws, and only the campaign it draws, are keyed.
    holes = [label for label in labels(designs=frozenset({"PH-02"})) if label.startswith("PH-")]
    assert len(holes) == 1 and holes[0].startswith("PH-02: az 90 grid")
    drilled = [label for label in labels(campaigns=frozenset({True})) if "drilled hole" in label]
    assert len(drilled) == 1 and drilled[0].startswith("historical drilled hole")


def test_the_long_sections_notes_name_the_target_volume_only_where_a_section_cuts_one():
    from mining_pipeline.products.drill_package_long import long_notes

    scene = SimpleNamespace(
        holes=[], designs=[], volumes=[{"name": "TV01"}], ip_doi_level=1.0, mag_doi_level=0.2,
        settings=SimpleNamespace(long_window_m=100.0), mag_paths=[],
    )  # fmt: skip
    drawing: Any = SimpleNamespace(scene=scene)

    def section(ranks) -> Any:
        return SimpleNamespace(sec=SimpleNamespace(fields={"region": np.array(ranks, float)}))

    said = "Magenta = target volume"
    assert said not in long_notes(drawing, [section([[0.0, 0.0], [0.0, np.nan]])])
    assert said in long_notes(drawing, [section([[0.0, 0.0]]), section([[0.0, 2.0]])])


def test_a_long_section_deep_for_its_length_runs_on_past_its_ends_across_the_page():
    """Where a long section's depth sets its scale, so that it is shorter than its slots at it,
    its panels still take their slots' whole width (84 % of the page's) at that one scale on
    every page: the section runs on past both its ends alike."""

    from mining_pipeline.products import package_frame as frame
    from mining_pipeline.products.drill_package_long import long_slots, long_views
    from mining_pipeline.products.ip_section_display import line_views

    window = (0.0, 600.0, 1000.0, 1500.0)
    views = long_views(window, 2)
    across = long_slots(2)[0][2]
    x0, x1, _, _ = line_views([window] * 2, long_slots(2), frame.PAGE)[0]
    assert 600.0 / (x1 - x0) * across < across - 0.1  # the section alone would leave a third blank
    metres_per_inch = (x1 - x0) / (across * frame.PAGE[0])
    for (drawn, (x0, x1, z0, z1)), slot in zip(views[2], long_slots(2), strict=True):
        assert drawn == slot and drawn[2] > 0.83
        assert (x1 - x0) / (drawn[2] * frame.PAGE[0]) == pytest.approx(metres_per_inch)
        assert (z1 - z0) / (drawn[3] * frame.PAGE[1]) == pytest.approx(metres_per_inch)
        assert -x0 == pytest.approx(x1 - 600.0) and x0 < 0.0 and z1 == 1500.0


def test_a_station_line_reaching_past_its_ends_carries_its_end_legs_on():
    """A line carried on past its ends lies on its first and last legs continued, and a point
    there is measured along them; along the surveyed stations the line is unchanged."""

    from mining_pipeline.core.drilling.package_models import StationLine

    line = StationLine(
        pd.DataFrame(
            {
                "station_m": [0.0, 100.0, 200.0],
                "easting": [0.0, 100.0, 100.0],
                "northing": [0.0, 0.0, 100.0],
            }
        )
    )
    reaching = line.reaching(-50.0, 260.0)
    assert np.allclose(np.ravel(reaching.xy([-50.0])), [-50.0, 0.0])
    assert np.allclose(np.ravel(reaching.xy([260.0])), [100.0, 160.0])
    assert np.allclose(np.ravel(reaching.xy([150.0])), np.ravel(line.xy([150.0])))
    station, offset = reaching.project(np.array([-30.0, 90.0]), np.array([5.0, 150.0]))
    assert station == pytest.approx([-30.0, 250.0]) and offset == pytest.approx([5.0, 10.0])
    assert line.reaching(0.0, 200.0) is line


@pytest.mark.parametrize("shape", ["jittered", "bent"])
def test_a_straight_hole_stays_straight_on_a_jittered_or_bent_line(shape):
    """A hole is laid onto a line's section along the line's direction where the hole comes
    nearest it (``StationLine.path``), so a straight hole is drawn straight where the surveyed
    line wanders or bends under it; laid by each point's nearest point of the line
    (``project``) it kinks wherever the nearest leg changes. Its distance off the line stays
    each point's own."""

    from mining_pipeline.core.drilling.package_models import StationLine

    stations = np.arange(0.0, 401.0, 25.0)
    if shape == "jittered":
        east = stations.copy()
        north = np.random.default_rng(5).uniform(-2.0, 2.0, len(stations))
        collar, azimuth = (150.0, 15.0), 100.0
    else:
        # East to station 200, then 30 degrees north of east; the hole passes outside the bend.
        past = np.maximum(stations - 200.0, 0.0)
        east = np.minimum(stations, 200.0) + past * np.cos(np.radians(30.0))
        north = past * np.sin(np.radians(30.0))
        collar, azimuth = (180.0, -30.0), 60.0
    line = StationLine(pd.DataFrame({"station_m": stations, "easting": east, "northing": north}))
    reach = np.arange(0.0, 100.1, 2.5)
    e = collar[0] + reach * np.sin(np.radians(azimuth))
    n = collar[1] + reach * np.cos(np.radians(azimuth))
    along, offset = line.path(e, n)
    assert np.allclose(np.diff(along, 2), 0.0, atol=1e-9)
    assert np.array_equal(offset, line.project(e, n)[1])
    nearest, _ = line.project(e, n)
    assert not np.allclose(np.diff(nearest, 2), 0.0, atol=1e-3)


def test_a_dotted_crossing_marks_only_a_line_crossing_the_plane_inside_its_spread():
    """A hole section marks where a 2.5-D line crosses its plane inside the line's electrode
    spread (``line_crossings``): at the crossing, and not for a line running along the plane,
    whose offset wanders about nought, nor for a line ending short of the plane, nor where the
    joint model the marks lie on is not drawn."""

    from mining_pipeline.core.drilling.package_models import StationLine, StraightPlane
    from mining_pipeline.products.drill_package_section_marks import line_crossings

    def line(line_id, east, north, spread):
        east, north = np.broadcast_arrays(np.asarray(east, float), np.asarray(north, float))
        stations = np.hypot(east - east[0], north - north[0])
        return SimpleNamespace(
            line_id=line_id, electrode_from=spread[0], electrode_to=spread[1],
            line=StationLine(
                pd.DataFrame({"station_m": stations, "easting": east, "northing": north})
            ),
        )  # fmt: skip

    wander = 5_400_000.0 + 1e-9 * (-1.0) ** np.arange(9)
    lines = [
        line("CROSS", 600_030.3, np.linspace(5_399_900.0, 5_400_100.0, 9), (0.0, 200.0)),
        line("ALONG", np.linspace(599_900.0, 600_100.0, 9), wander, (0.0, 200.0)),
        line("SHORT", 600_050.0, np.linspace(5_400_020.0, 5_400_100.0, 9), (0.0, 80.0)),
    ]
    D: Any = SimpleNamespace(scene=SimpleNamespace(ip_lines=lines))
    sec: Any = SimpleNamespace(
        plane=StraightPlane(600_000.0, 5_400_000.0, 90.0), fxs=np.arange(-100.0, 100.1, 2.5)
    )
    ((x, line_id),) = line_crossings(D, sec, np.ones(len(sec.fxs), bool))
    assert line_id == "CROSS" and x == pytest.approx(30.3)
    assert line_crossings(D, sec, sec.fxs < 0.0) == []


def test_a_susceptibility_page_lays_its_panels_as_an_ip_page_of_as_many_does():
    """The susceptibility page of a long section draws one panel per magnetic model, the scalar
    model's and the MVI model's, one above the other as an IP page of as many panels lays its
    own, every page of the section at one true scale from the same top: where the IP pages hold
    two panels and the area has an MVI model, the pages lie alike; where the area has none, the
    scalar model takes the page's one slot, reaching deeper; and where the IP pages hold one
    panel, the scale is fitted to the susceptibility page's two, so each reaches the floor."""

    from mining_pipeline.products import package_frame as frame
    from mining_pipeline.products.drill_package_long import long_slots, long_views

    def metres_per_inch(view) -> float:
        rect, (x0, x1, _, _) = view
        return (x1 - x0) / (rect[2] * frame.PAGE[0])

    window = (0.0, 600.0, 1000.0, 1500.0)
    views = long_views(window, 2, magnetic=2)
    assert views["chi"] == views[2]
    assert set(long_views(window, 2)) == {2}

    views = long_views(window, 2, magnetic=1)
    (alone,) = views["chi"]
    assert alone[0] == long_slots(1)[0]
    assert alone[1][:2] == views[2][0][1][:2] and alone[1][3] == views[2][0][1][3] == 1500.0
    assert metres_per_inch(alone) == pytest.approx(metres_per_inch(views[2][0]))
    assert alone[1][2] < views[2][-1][1][2]

    views = long_views(window, 1, magnetic=2)
    (ip,) = views[1]
    assert [rect for rect, _ in views["chi"]] == long_slots(2)
    for view in views["chi"]:
        assert view[1][:2] == ip[1][:2] and view[1][3] == ip[1][3] == 1500.0
        assert metres_per_inch(view) == pytest.approx(metres_per_inch(ip))
        assert view[1][2] <= 1000.0 + 1e-6


def test_the_package_reads_the_scalar_and_mvi_models_its_specification_lists(tmp_path):
    """The package reads the specification's scalar models (``kind`` ``scalar``, the default)
    and its MVI models (``mvi``), each listed as an input; a model of another kind is not
    read."""

    from mining_pipeline.core.drilling.package_scene import _read_magnetics

    scope = tmp_path / "block_MAG"
    scope.mkdir()
    for stem in ("Scalar_Susceptibility", "MVI_Sparse_Spherical", "Other"):
        (scope / f"block_MAG_{stem}_Model_v01.vtu").write_bytes(b"")
    models = [
        {"pattern": str(tmp_path / "*" / "*_Scalar_Susceptibility_Model_v01.vtu")},
        {"pattern": str(tmp_path / "*" / "*_MVI_Sparse_Spherical_Model_v01.vtu"), "kind": "mvi"},
        {"pattern": str(tmp_path / "*" / "*_Other_Model_v01.vtu"), "kind": "pair"},
    ]
    scene: Any = SimpleNamespace(
        spec={"geophysics": {"magnetics": {"models": models}}}, resolve=Path, inputs=[]
    )
    _read_magnetics(scene)
    assert scene.mag_paths == [scope / "block_MAG_Scalar_Susceptibility_Model_v01.vtu"]
    assert scene.mvi_paths == [scope / "block_MAG_MVI_Sparse_Spherical_Model_v01.vtu"]
    assert scene.mag_names == ["MAG"]
    assert [label for label, _, _ in scene.inputs] == [
        "magnetic model (MAG, scalar susceptibility)",
        "magnetic model (MAG, MVI magnetisation amplitude)",
    ]


def test_a_magnetic_panel_names_its_model_files_and_their_run(tmp_path):
    """A susceptibility page's caption names each model file it draws, those of one run
    together and named with the run, so the reader can find the model."""

    from mining_pipeline.products.drill_package_long import model_files

    def model(run: str, scope: str) -> Path:
        folder = tmp_path / "runs" / run / "phases" / "11" / "scientific" / "inversion" / scope
        folder.mkdir(parents=True)
        (tmp_path / "runs" / run / "run_manifest.json").write_text("{}", encoding="utf-8")
        return folder / f"{scope}_MVI_Sparse_Spherical_Model_v01.vtu"

    first, second = model("mag-r1", "block_A"), model("mag-r1", "block_B")
    other = model("mag-r2", "block_C")
    assert model_files([first]) == "block_A_MVI_Sparse_Spherical_Model_v01.vtu of run mag-r1"
    assert model_files([first, second, other]) == (
        "block_A_MVI_Sparse_Spherical_Model_v01.vtu and block_B_MVI_Sparse_Spherical_Model_v01"
        ".vtu of run mag-r1, block_C_MVI_Sparse_Spherical_Model_v01.vtu of run mag-r2"
    )
    assert model_files([tmp_path / "loose.vtu"]) == "loose.vtu"


def test_declared_holes_are_drawn_in_the_order_given_and_the_first_is_the_best(tmp_path):
    spec, run = _synthetic_run(tmp_path)
    out = tmp_path / "package"
    execute(
        spec,
        run,
        out,
        area="Test",
        declination_date="2026-10-28",
        dpi=30,
        declared=["V-2", "V-1"],
        labels={"V-2": "V-2 (the suggested hole)"},
        compare_run=run,
    )
    table = pd.read_csv(out / "package" / "tables" / "Test_Design_Table.csv")
    assert list(table.drill_hole_id) == ["V-2", "V-1"]
    assert list(table.status) == ["compared hole 1", "compared hole 2"]
    facts = json.loads(
        (out / "package" / "Test_Drill_Design_Package_Facts.json").read_text(encoding="utf-8")
    )
    assert [d["best"] for d in facts["designs"]] == [True, False]
    # A run compared with itself changes nothing.
    comparison = pd.read_csv(out / "package" / "tables" / "Test_Run_Comparison.csv")
    this, other = (comparison[c].fillna("").astype(str) for c in ("this_run", "other_run"))
    assert (this == other).all()
    with pytest.raises(ValueError, match="not evaluated"):
        execute(
            spec,
            run,
            tmp_path / "other",
            area="Test",
            declination_date="2026-10-28",
            declared=["V-3"],
        )
    # Renumbering renames the holes, but a label stays with the hole the run calls V-2.
    settings = PackageSettings(
        area="Test",
        declination_date="2026-10-28",
        declared=["V-2", "V-1"],
        labels={"V-2": "V-2 (the suggested hole)"},
        renumber_by="hit",
    )
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    labels = {d["run_hole_id"]: d["label"] for d in scene.designs}
    assert labels["V-2"] == "V-2 (the suggested hole)" and labels["V-1"] != labels["V-2"]
    # A declared hole is scored against its region, not said to be sited on it, and a hole that
    # never meets its target shows dashes, not nan, in its interval table.
    from mining_pipeline.products.drill_package import design_lines

    missed = dict(scene.designs[0], entry=[np.nan] * 3, exit=[np.nan] * 3, target_m=[0.0] * 3)
    text = "\n".join(design_lines(scene, missed))
    assert "Scored against target volume" in text and "Test target volume" not in text
    assert "nan" not in text and "entry, along the hole (m)           -" in text
    with pytest.raises(ValueError, match="labels name no drawn hole"):
        execute(
            spec,
            run,
            tmp_path / "unlabelled",
            area="Test",
            declination_date="2026-10-28",
            declared=["V-2"],
            labels={"V-1": "V-1"},
        )


#: A hole's time on two rigs as a timed drilling.hole-value run gives it
#: (``core.drilling.rig_time.hole_time``): 3.85 days drilling on the Small, 3.23 and a day's move
#: on the Large.
RIG_TIMES = {
    "Small": {
        "rig": "Small", "core_size": "HQ", "capacity_m": 400.0, "drillable": True,
        "beyond_measured_depth": False, "shifts": 7.7, "shifts_low": 5.0, "shifts_high": 13.3,
        "days": 3.85, "days_low": 2.5, "days_high": 6.67, "move_days": 0.0,
        "move_days_low": 0.0, "move_days_high": 0.0, "total_days": 3.85, "total_days_low": 2.5,
        "total_days_high": 6.67, "note": "",
    },
    "Large": {
        "rig": "Large", "core_size": "HQ", "capacity_m": 900.0, "drillable": True,
        "beyond_measured_depth": True, "shifts": 6.45, "shifts_low": 5.0, "shifts_high": 8.0,
        "days": 3.23, "days_low": 2.5, "days_high": 4.0, "move_days": 1.0, "move_days_low": 1.0,
        "move_days_high": 1.0, "total_days": 4.23, "total_days_low": 3.5,
        "total_days_high": 5.0, "note": "deeper than the deepest shift measured on the Large",
    },
}  # fmt: skip


def _hole_values(
    folder, classes: dict[str, str], drill_run: str = "test-run", *, timed: bool = False
):
    """A finished drilling.hole-value run classing the synthetic run's designs; ``timed``, with
    each hole's time on the rigs (``RIG_TIMES``)."""

    from mining_pipeline.products.hole_value import rig_time_words

    folder.mkdir(parents=True)
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.hole-value"}), encoding="utf-8"
    )
    facts: dict[str, Any] = {
        "runs": {"drill_run": drill_run},
        "basis": "realisations",
        "status": "PROVISIONAL: 3 economic inputs await the owner's confirmation",
    }
    if timed:
        facts["rig_time"] = {"statement": "Time on the company's rigs is measured from test."}
    (folder / "Hole_Value_Facts.json").write_text(json.dumps(facts), encoding="utf-8")
    rigs = (
        {"rig_time": rig_time_words(RIG_TIMES), "rig_time_by_rig": json.dumps(RIG_TIMES)}
        if timed
        else {}
    )
    pd.DataFrame(
        [
            {
                "hole_id": design,
                "design_id": design,
                "hole_class": hole_class,
                "target": "Test area",
                "target_value_mean_usd": 2.5e9,
                "target_value_p10_usd": 0.0,
                "target_value_p90_usd": 6.0e9,
                "value_of_information_usd": 1.2e7,
                "information_target": "Test area",
                "information_target_kind": "area",
                "hole_cost_usd": 55_000.0,
                **rigs,
            }
            for design, hole_class in classes.items()
        ]
    ).to_csv(folder / "Hole_Values.csv", index=False)
    return folder


def test_with_the_economics_filter_a_package_draws_only_the_holes_worth_drilling(tmp_path):
    from mining_pipeline.products.drill_package import design_lines

    spec, run = _synthetic_run(tmp_path)
    classes = {"D-0001": "resource", "D-0002": "not worth drilling", "D-0003": "exploration"}
    values = _hole_values(tmp_path / "values", classes)
    out = tmp_path / "package"
    filtered: Any = {"area": "Test", "declination_date": "2026-10-28", "economics_filter": True}
    result = execute(spec, run, out, dpi=30, value_run=values, **filtered)
    # The hole not worth drilling is left out; the others carry their class and value.
    assert result["designs"] == ["AR-01"]
    table = pd.read_csv(out / "package" / "tables" / "Test_Design_Table.csv")
    assert list(table.design_id) == ["D-0001", "D-0003"]
    assert list(table.hole_class) == ["resource", "exploration"]
    assert list(table.value_of_information_usd) == [1.2e7, 1.2e7]
    # Both drawn holes' values are of the test area: each names the other as its alternative,
    # by the name the package draws it with.
    assert list(table.information_target) == ["Test area", "Test area"]
    assert list(table.value_alternatives) == ["D-0003", "AR-01"]
    # Hole values that timed no hole on the rigs add no rig column.
    assert not {"rig_time", "rig_time_by_rig"} & set(table.columns)
    facts = json.loads(
        (out / "package" / "Test_Drill_Design_Package_Facts.json").read_text(encoding="utf-8")
    )
    assert [d["value"]["hole_class"] for d in facts["designs"]] == ["resource", "exploration"]
    assert [d["value"]["value_alternatives"] for d in facts["designs"]] == ["D-0003", "AR-01"]
    assert any(
        "Class and value" in statement and "alternatives, not a sum" in statement
        for statement in facts["methods"]
    )
    assert any("(economics_filter on)" in statement for statement in facts["methods"])
    assert facts["economics"]["economics_filter"] is True
    settings = PackageSettings(**filtered)
    scene = load_scene(
        spec, run, settings, tmp_path / "cache", hole_values=pd.read_csv(values / "Hole_Values.csv")
    )
    text = "\n".join(design_lines(scene, scene.designs[0]))
    assert "CLASS AND VALUE" in text
    words = " ".join(text.split())
    assert (
        "Resource hole: it tests Test area, valued at a mean of USD 2,500.0 M (P10-P90 USD 0.0-6,000.0 M)"
        in words
    )
    assert "the value of what it will show about Test area is USD 12.0 M" in words
    assert (
        "Its value and that of D-0003 are of the same target: they are alternatives, not a sum."
        in words
    )
    # A package names no hole of the run as not worth drilling, nor any limit of its value.
    for words in ("not worth", "no-go", "undecided", "provisional"):
        assert words not in text.lower()
    with pytest.raises(ValueError, match="valued the holes of other-run"):
        execute(
            spec,
            run,
            tmp_path / "other",
            value_run=_hole_values(tmp_path / "other_values", classes, drill_run="other-run"),
            **filtered,
        )
    with pytest.raises(ValueError, match="no programme hole of test-run"):
        execute(
            spec,
            run,
            tmp_path / "none",
            value_run=_hole_values(
                tmp_path / "none_values",
                {"D-0001": "not worth drilling", "D-0002": "not worth drilling"},
            ),
            **filtered,
        )


def test_a_package_carries_each_drawn_hole_s_time_on_the_rigs_beside_its_cost(tmp_path):
    from mining_pipeline.products.drill_package import design_lines
    from mining_pipeline.products.drill_package_value import class_cell

    spec, run = _synthetic_run(tmp_path)
    classes = {"D-0001": "resource", "D-0002": "exploration", "D-0003": "exploration"}
    values = _hole_values(tmp_path / "values", classes, timed=True)
    out = tmp_path / "package"
    execute(spec, run, out, area="Test", declination_date="2026-10-28", dpi=30, value_run=values)
    table = pd.read_csv(out / "package" / "tables" / "Test_Design_Table.csv")
    words = (
        "Small: 3.9 (2.5-6.7) days drilling, 7.7 shifts, moving within the shift the move began "
        "in; Large: 3.2 (2.5-4.0) days drilling, 6.5 shifts, moving 1.0 (1.0-1.0) days, deeper "
        "than any shift measured on it"
    )
    assert set(table.rig_time) == {words}
    assert json.loads(table.rig_time_by_rig[0]) == RIG_TIMES
    facts = json.loads(
        (out / "package" / "Test_Drill_Design_Package_Facts.json").read_text(encoding="utf-8")
    )
    assert facts["designs"][0]["value"]["rig_time"] == words
    assert any(
        s.startswith("Time on the rigs:") and "measured from test." in s for s in facts["methods"]
    )
    # The design table page's class column gives each rig's days, drilling and moving, after
    # the cost.
    scene = load_scene(
        spec,
        run,
        PackageSettings(area="Test", declination_date="2026-10-28"),
        tmp_path / "cache",
        hole_values=pd.read_csv(values / "Hole_Values.csv"),
    )
    assert class_cell(scene, table.iloc[0].to_dict()).endswith(
        "; cost 0.06; days Small 3.9, Large 4.2"
    )
    text = " ".join(" ".join(design_lines(scene, scene.designs[0])).split())
    assert (
        f"Time on the company's rigs, at their rates measured from the shift reports: {words}."
        in text
    )


def _plan_rows(first: str, then: str, unit: str) -> pd.DataFrame:
    """A contingent plan in the run's table shape: ``first``, then ``then`` or stop."""

    common = {
        "unit": unit,
        "logged_classes": "volcanic 0-200 m",
        "logged_mineralised": "",
        "result_probability": 0.5,
        "target_met_after": 0.5,
        "hole_value": 1.0e6 if unit == "USD" else 1.0,
        "plan_value_given_result": 2.0e6 if unit == "USD" else 2.0,
    }
    return pd.DataFrame(
        [
            {**common, "step": 1, "branch": "1", "hole": first},
            {**common, "step": 2, "branch": "1/R1", "hole": then},
            {**common, "step": 2, "branch": "1/R2", "hole": "stop"},
        ]
    )


def test_without_the_filter_hole_values_inform_and_every_planned_design_is_drawn(tmp_path):
    from mining_pipeline.products.drill_package import design_lines, summary_lines

    spec, run = _synthetic_run(tmp_path)
    designs = run / "06_designs"
    # A searched design off the Pareto front that only the economic plan names.
    options = pd.read_csv(designs / "Design_Options.csv")
    other = _design("D-0004", "", 600300.0, 5400400.0, 180.0, hit=0.5, pareto_optimal=False)
    pd.concat([options, pd.DataFrame([other])]).to_csv(designs / "Design_Options.csv", index=False)
    _plan_rows("D-0001", "D-0003", "utility").to_csv(
        designs / "Adaptive_Programme.csv", index=False
    )
    _plan_rows("D-0004", "D-0002", "USD").to_csv(
        designs / "Adaptive_Programme_Economic.csv", index=False
    )
    economics = {
        "mode": "on",
        "why": "the processing standard's default where a deposit-type link is declared",
        "types_counted_worth_nothing": {"intrusion_related_gold": 0.17},
    }
    (designs / "Designs_Summary.json").write_text(json.dumps({"economics": economics}))
    classes = {
        "D-0001": "resource",
        "D-0002": "not worth drilling",
        "D-0003": "exploration",
        "D-0004": "not worth drilling",
    }
    values = _hole_values(tmp_path / "values", classes)
    out = tmp_path / "package"
    result = execute(
        spec, run, out, area="Test", declination_date="2026-10-28", dpi=30, value_run=values
    )
    # Every programme hole is drawn whatever its value, and so is every design a plan names.
    assert result["designs"] == ["AR-01", "AR-02"]
    table = pd.read_csv(out / "package" / "tables" / "Test_Design_Table.csv")
    assert list(table.design_id) == ["D-0001", "D-0002", "D-0003", "D-0004"]
    # Each carries its value; a hole whose value does not exceed its cost carries no class.
    assert table.hole_class.fillna("").tolist() == ["resource", "", "exploration", ""]
    assert list(table.value_of_information_usd) == [1.2e7] * 4
    facts = json.loads(
        (out / "package" / "Test_Drill_Design_Package_Facts.json").read_text(encoding="utf-8")
    )
    assert facts["economics"] == {
        "drill_run_economics": "on",
        "why": economics["why"],
        "basis": "realisations",
        "status": "PROVISIONAL: 3 economic inputs await the owner's confirmation",
        "economics_filter": False,
        "types_counted_worth_nothing": {"intrusion_related_gold": 0.17},
    }
    mode = next(s for s in facts["methods"] if "(economics_filter off)" in s)
    assert "intrusion_related_gold, 17% of the realisations" in mode and "PROVISIONAL" in mode
    assert any("economic contingent plan values its first hole" in s for s in facts["methods"])
    assert any(s.startswith("Contingent plans: the run draws two") for s in facts["methods"])
    tables = out / "package" / "tables"
    assert (tables / "Test_Contingent_Plan.csv").is_file()
    assert (tables / "Test_Contingent_Plan_Economic.csv").is_file()
    settings = PackageSettings(area="Test", declination_date="2026-10-28")
    scene = load_scene(
        spec,
        run,
        settings,
        tmp_path / "cache",
        hole_values=pd.read_csv(values / "Hole_Values.csv"),
    )
    drawn = {d["design_id"]: d for d in scene.designs}
    assert drawn["D-0004"]["label"] == "D-0004 (a design of the contingent plan)"
    # The package names no hole as not worth drilling: the value is given without a label.
    text = " ".join(" ".join(design_lines(scene, drawn["D-0002"])).split())
    assert "CLASS AND VALUE It tests Test area, valued at a mean of USD 2,500.0 M" in text
    assert "the value of what it will show about Test area is USD 12.0 M" in text
    assert "Hole 2 of the economic contingent plan where" in text
    assert "not worth" not in text.lower()
    text = " ".join(" ".join(design_lines(scene, drawn["D-0004"])).split())
    assert "The first hole of the run's economic contingent plan." in text
    # Both plans are told, the geological first.
    words = " ".join(" ".join(summary_lines(scene)).split())
    geological = words.index("CONTINGENT PLAN, GEOLOGICAL (in the units of the hole search's")
    economic = words.index("CONTINGENT PLAN, ECONOMIC (value of information, USD; the ")
    assert geological < economic
    assert "Test_Contingent_Plan_Economic table" in words
    assert "not worth" not in words.lower()


def test_the_run_s_contingent_plan_is_told_on_the_summary_and_the_design_pages(tmp_path):
    from mining_pipeline.products.drill_package import design_lines, summary_lines

    spec, run = _synthetic_run(tmp_path)
    common = {
        "unit": "USD",
        "logged_classes": "volcanic 0-200 m",
        "target_met_after": 0.9,
        "p_economic_after": 0.31,
        "value_mean_after_usd": 120e6,
        "hole_value": 1.2e6,
        "hole_value_se": 0.3e6,
        "plan_value_given_result": 2.0e6,
        "plan_value_given_result_se": 0.1e6,
    }
    pd.DataFrame(
        [
            {**common, "step": 1, "branch": "1", "hole": "D-0001", "logged_classes": ""},
            {
                **common,
                "step": 2,
                "branch": "1/R1",
                "result_probability": 0.6,
                "logged_mineralised": "80-100 m",
                "hole": "D-0003",
            },
            {
                **common,
                "step": 2,
                "branch": "1/R2",
                "result_probability": 0.4,
                "logged_mineralised": "",
                "target_met_after": 0.1,
                "hole": "stop",
            },
        ]
    ).to_csv(run / "06_designs" / "Adaptive_Programme.csv", index=False)
    values = {
        "fixed_programme": {"mean": 1.5e6, "se": 0.2e6, "holes": ["D-0001", "D-0002"]},
        "adaptive_over_programme": {"mean": 0.5e6, "se": 0.05e6},
    }
    (run / "06_designs" / "Adaptive_Programme.json").write_text(
        json.dumps({"values": values}), encoding="utf-8"
    )
    settings = PackageSettings(area="Test", declination_date="2026-10-28")
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    words = " ".join(" ".join(summary_lines(scene)).split())
    assert "CONTINGENT PLAN (value of information, USD; the Test_Contingent_Plan table)" in words
    # The plan is set against the programme's holes drilled regardless, and every amount
    # carries its standard error, so a small or negative addition reads as no clear gain.
    assert (
        "First hole AR-01 (design D-0001); expected value of the plan USD 2.00 ± 0.10 M, against "
        "USD 1.50 ± 0.20 M for the programme's first 2 holes drilled whatever they log (choosing "
        "the next hole after the result adds USD 0.50 ± 0.05 M)." in words
    )
    assert (
        "If AR-01 (design D-0001) logs volcanic 0-200 m, mineralised at 80-100 m (probability "
        "0.60; its target met in 90 % of the models left, P(economic) 0.31, mean USD 120.0 M): "
        "drill D-0003 next, adding USD 1.20 ± 0.30 M." in words
    )
    assert "logs volcanic 0-200 m, no mineralised interval (probability 0.40;" in words
    assert words.index("CONTINGENT PLAN") < words.index("PAGES")
    first, option = scene.designs[0], next(d for d in scene.designs if d["design_id"] == "D-0003")
    assert "The first hole of the run's contingent plan." in " ".join(design_lines(scene, first))
    text = " ".join(" ".join(design_lines(scene, option)).split())
    assert "CONTINGENT PLAN Hole 2 of the contingent plan where AR-01 (design D-0001)" in text
    for retired in ("no-go", "undecided"):
        assert retired not in words and retired not in text

    from mining_pipeline.products.drill_package_outputs import methods

    # The Methods statements read only these of a drawing besides its scene.
    drawing: Any = SimpleNamespace(
        scene=scene, mag_core_m=25.0, chi_top=0.01, chi_p98=0.01, chi_display_share=0.0
    )
    assert any(statement.startswith("Contingent plan: ") for statement in methods(drawing))
    assert not any("ECED" in statement for statement in methods(drawing))
    # A package of declared holes draws no plan.
    declared = PackageSettings(area="Test", declination_date="2026-10-28", declared=["V-1"])
    assert not load_scene(spec, run, declared, tmp_path / "cache2").plans.drawn()

    # A plan drawn by ECED says so, how many holes its policy drills, and how many of a group's
    # results take the next action the table gives.
    table = pd.read_csv(run / "06_designs" / "Adaptive_Programme.csv")
    table["policy"] = "eced"
    table["holes_drilled_mean"] = [2.4, 2.9, 1.0]
    table["share_taking_this_action"] = [1.0, 0.75, 0.9]
    table.to_csv(run / "06_designs" / "Adaptive_Programme.csv", index=False)
    values = {
        "fixed_programme": {"mean": 1.5e6, "se": 0.2e6, "holes": ["D-0001", "D-0002"]},
        "adaptive_over_programme": {"mean": 0.5e6, "se": 0.05e6},
        "eced_over_programme": {"mean": 0.4e6, "se": 0.06e6},
        "adaptive_plan": {"mean": 2.1e6, "se": 0.1e6},
        "eced_over_lookahead": {"mean": -0.1e6, "se": 0.04e6},
    }
    (run / "06_designs" / "Adaptive_Programme.json").write_text(
        json.dumps({"values": values}), encoding="utf-8"
    )
    scene = load_scene(spec, run, settings, tmp_path / "cache3")
    words = " ".join(" ".join(summary_lines(scene)).split())
    assert "CONTINGENT PLAN (ECED policy; value of information, USD;" in words
    assert (
        "First hole AR-01 (design D-0001); then each next hole is chosen after the result of the "
        "one before (ECED, Chen, Hassani and Krause 2017), 2.4 holes on average; expected value "
        "of the policy USD 2.00 ± 0.10 M, against USD 1.50 ± 0.20 M for the programme's first 2 "
        "holes drilled whatever they log (choosing each next hole after the result adds USD 0.40 "
        "± 0.06 M); the plan looking two or three holes ahead is worth USD 2.10 ± 0.10 M, and the "
        "policy adds USD -0.10 ± 0.04 M to it." in words
    )
    assert "drill D-0003 next (75 % of these results), adding USD 1.20 ± 0.30 M." in words
    assert "stop (90 % of these results)." in words
    by_eced: Any = SimpleNamespace(
        scene=scene, mag_core_m=25.0, chi_top=0.01, chi_p98=0.01, chi_display_share=0.0
    )
    assert any("by ECED" in statement for statement in methods(by_eced))


def test_a_hole_kept_without_an_accessible_site_carries_an_asterisk_and_one_footnote(tmp_path):
    """The owner's decision of 8 December 2026: a hole kept though no site met the collar slope
    limit or the vehicle reach is named with an asterisk after its id wherever the package names
    it, the footnote worded from the run's record is stated once on each page that names it,
    and the design table keeps its flag; the files it names keep its plain id."""

    from mining_pipeline.core.drilling.collar_sites import site_footnote
    from mining_pipeline.products.drill_package import design_lines, design_rows, summary_lines

    spec, run = _synthetic_run(tmp_path)
    designs = run / "06_designs"
    programme = pd.read_csv(designs / "Drill_Programme.csv")
    programme["site_flag"] = ["unreachable", None]
    programme.to_csv(designs / "Drill_Programme.csv", index=False)
    reach = {"travel_grade_deg": 15.0, "side_slope_deg": 10.0}
    record = {"maximum_terrain_slope_deg": 15.0, "reachability": reach}
    (designs / "Designs_Summary.json").write_text(
        json.dumps({"collar_sites": record}), encoding="utf-8"
    )
    settings = PackageSettings(area="Test Area", declination_date="2026-10-28")
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    first, second = scene.designs[:2]
    footnote = site_footnote(record)
    assert footnote.startswith("* No site for this hole meets the 15° collar slope")
    assert (first["name"], first["shown"], first["site_note"]) == ("AR-01", "AR-01*", footnote)
    assert (second["shown"], second["site_note"]) == ("AR-02", "")
    assert first["label"].startswith("AR-01* (programme hole 1")
    words = " ".join(" ".join(summary_lines(scene)).split())
    assert words.count(footnote) == 1 and "AR-01*" in words and "AR-02*" not in words
    assert footnote in " ".join(" ".join(design_lines(scene, first)).split())
    assert footnote not in " ".join(" ".join(design_lines(scene, second)).split())
    table, _, _ = design_rows(scene)
    flags = table.set_index("drill_hole_id").site_flag.head(2)
    assert flags["AR-01"] == "unreachable" and pd.isna(flags["AR-02"])
    # Each drawn hole has its standing in the field (the review of 9 December 2026): blocked
    # where its site breaks a limit, a candidate where it meets them all, until the field team
    # approves its pad and access in the package's settings.
    status = table.set_index("drill_hole_id").field_status
    assert status["AR-01"] == "blocked" and status["AR-02"] == "candidate"
    assert "Field status: blocked; its collar breaks a limit (unreachable)" in " ".join(
        " ".join(design_lines(scene, first)).split()
    )
    approved = PackageSettings(
        area="Test Area", declination_date="2026-10-28", field_approved=("AR-01",)
    )
    scene = load_scene(spec, run, approved, tmp_path / "cache")
    table, _, _ = design_rows(scene)
    assert table.set_index("drill_hole_id").field_status["AR-01"] == "approved"
    assert "Field status: approved" in " ".join(design_lines(scene, scene.designs[0]))
    # A name the package draws as no programme hole is refused.
    unknown = PackageSettings(
        area="Test Area", declination_date="2026-10-28", field_approved=("AR-99",)
    )
    with pytest.raises(ValueError, match="AR-99, which the package draws as no programme hole"):
        load_scene(spec, run, unknown, tmp_path / "cache")


def test_a_hole_kept_beyond_the_limits_has_its_own_footnote_beside_the_sites_one(tmp_path):
    """The owner's decisions of 8 December 2026: beside a hole kept without an accessible site,
    a hole kept though it breaks a limit of the hole is starred too; each page states each
    footnote once, and the hole's page names the limits it breaks apart from its site's."""

    from mining_pipeline.core.drilling.collar_sites import site_footnote
    from mining_pipeline.products.drill_package import design_lines, summary_lines

    spec, run = _synthetic_run(tmp_path)
    designs = run / "06_designs"
    programme = pd.read_csv(designs / "Drill_Programme.csv")
    programme["site_flag"] = ["unreachable", "too steep; longer than the 300 m maximum"]
    programme.to_csv(designs / "Drill_Programme.csv", index=False)
    record = {"maximum_terrain_slope_deg": 15.0, "maximum_length_m": 300.0,
              "minimum_separation_m": 50.0}  # fmt: skip
    (designs / "Designs_Summary.json").write_text(
        json.dumps({"collar_sites": record}), encoding="utf-8"
    )
    settings = PackageSettings(area="Test Area", declination_date="2026-10-28")
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    first, second = scene.designs[:2]
    sited, beyond = site_footnote(record), site_footnote(record, beyond=True)
    assert (first["shown"], first["site_note"]) == ("AR-01*", sited)
    assert (second["shown"], second["site_note"]) == ("AR-02*", beyond)
    words = " ".join(" ".join(summary_lines(scene)).split())
    assert words.count(sited) == 1 and words.count(beyond) == 1
    page = " ".join(" ".join(design_lines(scene, second)).split())
    assert (
        "no accessible site (too steep); beyond the search's limits (longer than the 300 m" in page
    )
    assert beyond in page and sited not in page


def test_a_package_refuses_a_specification_the_run_was_not_made_with(tmp_path):
    spec, run = _synthetic_run(tmp_path)
    changed = json.loads(spec.read_text(encoding="utf-8"))
    changed["seed"] = 8
    other = tmp_path / "other.json"
    other.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(ValueError, match="not the specification") as refused:
        execute(other, run, tmp_path / "package", area="Test", declination_date="2026-10-28")
    assert "seed: 7 in the run's specification, 8 in this one" in str(refused.value)


def test_a_run_made_on_another_machine_is_drawn_from_the_same_files_where_they_lie_here(tmp_path):
    """The run read its terrain at the workstation's path, which this machine does not have; a
    specification naming the same bytes where they lie here is the run's, and is read there."""

    from mining_pipeline.core.datasets.fingerprints import sha256_file

    spec, run = _synthetic_run(tmp_path)
    terrain = tmp_path / "terrain.tif"
    workstation = tmp_path / "workstation" / "terrain.tif"
    recorded = {**json.loads(spec.read_text(encoding="utf-8")), "terrain": str(workstation)}
    (run / "Operation_Native_Spec.json").write_text(json.dumps(recorded), encoding="utf-8")
    entry = {
        "source_keys": ["native_source"],
        "configured_path": str(workstation),
        "status": "consumed",
        "sha256": sha256_file(terrain),
        "size_bytes": terrain.stat().st_size,
    }
    (run.parents[2] / "run_manifest.json").write_text(
        json.dumps(
            {
                "run_id": run.parents[2].name,
                "input_snapshots": [{"phase_id": "11", "entries": [entry]}],
            }
        ),
        encoding="utf-8",
    )
    settings = PackageSettings(area="Test", declination_date="2026-10-28")

    scene = load_scene(spec, run, settings, tmp_path / "cache")

    assert scene.terrain_path == terrain
    terrain.write_bytes(terrain.read_bytes() + b"\0")
    with pytest.raises(ValueError, match="terrain: the run read .* holds other bytes"):
        load_scene(spec, run, settings, tmp_path / "cache2")


def test_a_run_without_its_soil_stations_is_drawn_without_soil(tmp_path):
    spec, run = _synthetic_run(tmp_path, stations=False)
    result = execute(
        spec, run, tmp_path / "package", area="Test", declination_date="2026-10-28", dpi=30
    )
    assert any("no soil stations" in note for note in result["notes"])
    facts = json.loads(
        (tmp_path / "package" / "package" / "Test_Drill_Design_Package_Facts.json").read_text(
            encoding="utf-8"
        )
    )
    assert all(d["soil"] == {} for d in facts["designs"])


def test_a_run_whose_grade_model_built_no_grids_is_drawn_without_grades(tmp_path):
    spec, run = _synthetic_run(tmp_path, grade=False)
    result = execute(
        spec, run, tmp_path / "package", area="Test", declination_date="2026-10-28", dpi=30
    )
    assert result["designs"] == ["AR-01", "AR-02"]
    facts = json.loads(
        (tmp_path / "package" / "package" / "Test_Drill_Design_Package_Facts.json").read_text(
            encoding="utf-8"
        )
    )
    assert not any("Grade_Model.npz" in item["path"] for item in facts["inputs"])


def test_the_sources_follow_the_run_back_to_the_archive_and_where_drive_held_it(
    tmp_path, monkeypatch
):
    import csv

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.products import package_outputs

    spec, run = _synthetic_run(tmp_path)
    terrain = tmp_path / "terrain.tif"
    (run.parents[2] / "run_manifest.json").write_text(
        json.dumps(
            {
                "run_id": "test-run",
                "finished_at": "2026-10-28T01:00:00+00:00",
                "workflow": {"id": "drilling.calculate"},
                "input_snapshots": [
                    {
                        "phase_id": "11",
                        "entries": [
                            {
                                "configured_path": str(terrain),
                                "sha256": sha256_file(terrain),
                                "size_bytes": terrain.stat().st_size,
                                "source_keys": ["native_source"],
                                "status": "consumed",
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (run / "Operation_Facts.json").write_text(
        json.dumps({"result": {"qualification": "A screening level, not a grade."}}),
        encoding="utf-8",
    )
    governance = tmp_path / "governance"
    governance.mkdir()
    with (governance / "Inventory.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Source_Tree", "Source_Path", "Current_Path"])
        writer.writerow(["Drive 1AbCdEfGhIjK (Licence)", "Terrain/terrain.tif", "terrain.tif"])
    drawn = {}
    sheets = package_outputs.provenance_sheets

    def provenance_sheets(project, **records):
        drawn.update(records)
        return sheets(project, **records)

    monkeypatch.setattr(package_outputs, "provenance_sheets", provenance_sheets)
    execute(
        spec,
        run,
        tmp_path / "out",
        area="Test",
        declination_date="2026-10-28",
        dpi=30,
        archive_root=str(tmp_path),
        provenance=[{"folder": str(governance), "root": str(tmp_path)}],
    )
    sources = pd.read_csv(
        tmp_path / "out" / "package" / "Test_Drill_Design_Package_Sources.csv",
        dtype=str,
        keep_default_na=False,
    )
    # The terrain the run read is listed once, as the run read it, with its archive path and the
    # Drive folder the governance inventory says it was pulled from.
    row = sources[sources.archive_path == "terrain.tif"]
    assert len(row) == 1 and row.read_by_run.iloc[0] == "test-run"
    assert row.drive_folder_id.iloc[0] == "1AbCdEfGhIjK"
    # The run's own files are followed through its manifest, not listed as the package's.
    assert not sources.path.str.contains("Target_Model").any()
    # The Methods sheet names the run without the statement of limits its facts record.
    assert [record.run_id for record in drawn["runs"]] == ["test-run"]
    assert all(record.qualification == "" for record in drawn["runs"])
    assert any("Drawn from drill calculation run test-run" in s for s in drawn["statements"])


def test_renumbering_by_hit_puts_initial_holes_first_by_their_deviated_hit_fraction():
    S = PackageScene()
    S.settings = PackageSettings(area="A", declination_date="2026-10-28", renumber_by="hit")
    S.spec = {"designs": {"search": {}}}
    programme = pd.DataFrame(
        {
            "drill_hole_id": ["X-01", "X-02", "X-03"],
            "programme_rank": [1, 2, 3],
            "stage": ["INITIAL", "RESERVE", "INITIAL"],
            "hit_fraction": [0.7, 0.99, 0.8],
            "deviated_hit_fraction": [0.6, 0.95, 0.75],
        }
    )
    out = renumbered(S, programme)
    assert list(out.run_hole_id) == ["X-03", "X-01", "X-02"]
    assert list(out.drill_hole_id) == ["X-01", "X-02", "X-03"]


def test_the_first_programme_hole_alone_is_green():
    """A drawn hole's colour is the shared standard's by its programme rank in its run
    (``color_ramps.proposed_hole_colour``), whatever the package names it: the run's first hole
    alone is lime, and a design option is deep sky blue."""

    from mining_pipeline.products import color_ramps

    def hole(i, row):
        return {"programme": True, "index": i, "row": row}

    colours = [design_colour(hole(i, {"run_programme_rank": i + 1})) for i in range(9)]
    assert colours[0] == "#00ff00" and "#00ff00" not in colours[1:]
    assert colours == [color_ramps.proposed_hole_colour(rank) for rank in range(1, 10)]
    assert colours[1:8] == [*color_ramps.PROPOSED_HOLE_COLOURS[1:], "#ffa500"]
    # A package renumbering its holes keeps each hole's run colour.
    assert design_colour(hole(0, {"run_programme_rank": 3, "programme_rank": 1})) == "#ffd700"
    assert design_colour(hole(4, {})) == colours[4]
    option = {"programme": False, "index": 0, "row": {}}
    assert design_colour(option) == color_ramps.PROPOSED_OPTION_COLOUR == "#00bfff"


def test_the_package_colours_come_from_the_shared_standard():
    samples = np.linspace(0.0, 1.0, 257)
    np.testing.assert_allclose(
        COMPOSITE_CMAP(samples)[:, :3], color_ramps.lut("geochemistry", 257) / 255.0
    )
    assert {
        kind: color_ramps.PALETTE_NAMES[color_ramps.palette_of(quantity)]
        for kind, quantity in PANEL_QUANTITIES.items()
    } == {"charge": "plasma", "rho": "viridis", "chi": "geophysics rainbow"}
    # The soil classes on the plan step along the geochemistry palette.
    assert [colour for _, _, colour, _ in SOIL_CLASSES] == [
        "#{:02x}{:02x}{:02x}".format(
            *(round(c * 255) for c in color_ramps.sample("geochemistry", p))
        )
        for p in (0.0, 1 / 3, 2 / 3, 1.0)
    ]


def test_each_ip_panel_of_a_line_takes_its_ip_package_section_s_doi_and_stretch():
    """The drill package draws an IP line's depths of investigation and colour stretches as its
    IP package does, from the one section ``ip_section_display.line_section`` lays the line on:
    chargeability stretched over the cells inside the IP DOI and resistivity over those inside
    the DC DOI, at the level the line's IP run recorded, whatever rule the drill calculation reads
    its evidence by. A cell held at a resistivity bound takes no part in a stretch."""

    from mining_pipeline.core.drilling.package_models import IPLine
    from mining_pipeline.products.drill_package_sections import prepare_ip_lines
    from mining_pipeline.products.ip_section_display import line_section

    along, depth = (
        values.ravel()
        for values in np.meshgrid(np.arange(5.0, 400.0, 10.0), np.arange(5.0, 200.0, 10.0))
    )
    # The IP index resolves the upper 100 m, the DC index the upper 60 m; resistivity rises with
    # depth, so a stretch over the IP DOI's cells would reach far higher than the DC DOI's.
    cells = pd.DataFrame(
        {
            "along_m": along,
            "depth_m": depth,
            "elevation_m": 1000.0 - depth,
            "cell_m": 10.0,
            "chargeability_mv_v": 10.0 + 0.1 * depth,
            "resistivity_ohm_m": 100.0 + 10.0 * depth,
            "doi_index": np.where(depth < 100.0, 0.1, 0.9),
            "doi_ip_index": np.where(depth < 100.0, 0.1, 0.9),
            "doi_dc_index": np.where(depth < 60.0, 0.1, 0.9),
        }
    )
    cells.loc[(along == 195.0) & (depth == 5.0), "resistivity_ohm_m"] = 1.0e5
    line = IPLine(
        line_id="L1", path=Path("L1_Model_v01.parquet"), model=SimpleNamespace(cells=cells),  # ty: ignore[invalid-argument-type]
        line=None, chargeable=15.0, weak=7.5, stations=None, run="ip", electrode_from=0.0,  # ty: ignore[invalid-argument-type]
        electrode_to=400.0, bounds=SimpleNamespace(resistivity_ohm_m=(0.1, 1.0e5)),
        doi_threshold=0.4,
        set_aside=SimpleNamespace(by_rule={"at_resistivity_bound": np.zeros(len(cells), bool)}),
    )  # fmt: skip
    prepare_ip_lines(SimpleNamespace(scene=SimpleNamespace(ip_lines=[line])))  # ty: ignore[invalid-argument-type]
    section = line.display["section"]
    assert section.scales == line_section(line).scales
    assert line.display["charge_scale"] == section.scales["chargeability"]
    assert line.display["rho_scale"] == section.scales["resistivity"]
    # Resistivity reaches no higher than its cells inside the DC DOI, chargeability than its
    # cells inside the IP DOI.
    assert line.display["rho_scale"].maximum <= 100.0 + 10.0 * 55.0
    assert line.display["charge_scale"].maximum == pytest.approx(10.0 + 0.1 * 95.0, abs=0.1)
    # Each panel's DOI line is its own index's: 60 m down for resistivity, 100 m for
    # chargeability.
    below = section.ground - section.doi["resistivity"]
    assert below == pytest.approx(np.full(len(section.x), 60.0))
    assert section.ground - section.doi["chargeability"] == pytest.approx(
        np.full(len(section.x), 100.0)
    )


def test_the_depth_of_investigation_is_read_down_or_up_each_column():
    depths = np.array([0.0, 10.0, 20.0, 30.0, 40.0])
    index = np.array([0.1, 0.3, 0.5, 0.2, 0.6])
    # Read down, the index first passes 0.4 between 10 and 20 m; read up, the deepest depth still at
    # or below it lies between 30 and 40 m.
    assert first_exceedance_depth(depths, index, 0.4) == pytest.approx(15.0)
    assert deepest_admitted_depth(depths, index, 0.4) == pytest.approx(35.0)


def test_values_along_a_hole_fall_into_runs_of_one_class():
    md = np.arange(0.0, 50.0, 10.0)
    runs = class_runs(md, [0.0005, 0.002, 0.003, np.nan, 0.02], (0.001, 0.005, 0.01), 5.0, 50.0)
    assert [(a, b, cls) for a, b, _, _, cls in runs] == [
        (0.0, 5.0, 0),
        (5.0, 25.0, 1),
        (35.0, 45.0, 3),
    ]


def test_compared_volumes_are_paired_by_the_cells_they_share(tmp_path):
    from mining_pipeline.products.drill_package_compare import paired_regions

    shape = (10, 10, 4)
    # This run holds one body; the other run holds the same body and a larger new one, so the
    # body is TV01 here and TV02 there.
    body, new = (slice(1, 3), slice(1, 3), slice(0, 2)), (slice(5, 9), slice(5, 9), slice(0, 2))
    mine = np.zeros(shape, np.int16)
    mine[body] = 1
    persistence = np.zeros(shape)
    persistence[body] = persistence[new] = 0.9
    other = tmp_path / "other"
    (other / "05_targets").mkdir(parents=True)
    (other / "Operation_Native_Spec.json").write_text(
        json.dumps({"targets": {"persistence_threshold": 0.5, "minimum_cells": 4}})
    )
    np.savez(
        other / "05_targets" / "Target_Model.npz",
        shape=np.array(shape),
        origin=np.array(ORIGIN),
        persistence=persistence.ravel(),
    )
    pd.DataFrame({"region_id": ["TV01", "TV02"], "cells": [32, 8]}).to_csv(
        other / "05_targets" / "Target_Regions.csv", index=False
    )
    S = SimpleNamespace(
        region=mine.ravel(),
        grid=SimpleNamespace(shape=shape, origin=np.array(ORIGIN)),
        variant=None,
    )
    assert paired_regions(S, other, other) == [("TV01", "TV02", 8), (None, "TV01", 0)]  # ty: ignore[invalid-argument-type]


def test_a_layer_without_a_crs_is_refused_as_the_calculation_refuses_it(tmp_path):
    import geopandas as gpd
    from shapely.geometry import box

    gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)], crs=None).to_file(tmp_path / "area.shp")  # ty: ignore[no-matching-overload]
    scene = SimpleNamespace(epsg=EPSG, private_copy=lambda path: path)
    with pytest.raises(ValueError, match="declares no CRS"):
        PackageScene.read_vector(scene, tmp_path / "area.shp")  # ty: ignore[invalid-argument-type]


def test_sealed_magnetics_terrain_and_geology_runs_add_a_structure_sheet(tmp_path):
    import geopandas as gpd
    import rasterio
    from rasterio.transform import from_origin
    from shapely.geometry import LineString, Point

    spec, run = _synthetic_run(tmp_path)
    magnetics = tmp_path / "magnetics"
    magnetics.mkdir()
    x = 599700.0 + 10.0 * (np.arange(110) + 0.5)
    tilt = np.tile(np.clip((x - 600250.0) / 2.0, -80, 80), (110, 1)).astype("float32")
    profile = {"driver": "GTiff", "width": 110, "height": 110, "count": 1, "dtype": "float32",
               "crs": f"EPSG:{EPSG}", "transform": from_origin(599700.0, 5400800.0, 10.0, 10.0)}  # fmt: skip
    with rasterio.open(magnetics / "T_Phase11_Magnetic_Merged_tilt_derivative_v01.tif", "w",
                       **profile) as target:  # fmt: skip
        target.write(tilt, 1)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"structural_index": [1.0, 2.0]},
        geometry=[Point(600250, 5400250), Point(600100, 5400100)],
        crs=f"EPSG:{EPSG}",
    ).to_file(magnetics / "T_Phase11_Magnetic_Euler_Solutions_v01.gpkg")
    terrain = tmp_path / "terrain_run" / "glo30"
    terrain.mkdir(parents=True)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[LineString([(600270, 5400000), (600270, 5400500)])], crs=f"EPSG:{EPSG}"
    ).to_file(terrain / "lineaments.gpkg", layer="lineament_draft")
    geology = tmp_path / "geology_run" / "ASTER_20040101"
    geology.mkdir(parents=True)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"STD_CLASS": ["FAULT", "ORE_VEIN", "FAULT"]},
        geometry=[
            LineString([(600000, 5400400), (600500, 5400400)]),
            LineString([(600100, 5400000), (600100, 5400500)]),
            LineString([(650000, 5400000), (650100, 5400000)]),
        ],
        crs=f"EPSG:{EPSG}",
    ).to_file(geology / "Geological_Mapping.gpkg", layer="mapped_geological_trace")
    out = tmp_path / "package"
    execute(
        spec,
        run,
        out,
        area="Test Area",
        declination_date="2026-10-28",
        dpi=30,
        magnetics_run=magnetics,
        terrain_run=tmp_path / "terrain_run",
        geology_run=tmp_path / "geology_run",
    )
    assert (out / "package" / "Test_Area_Structure.png").is_file()
    package = out / "package"
    facts = json.loads(
        (package / "Test_Area_Drill_Design_Package_Facts.json").read_text(encoding="utf-8")
    )
    assert "Test_Area_Structure.png" in json.dumps(facts)
    read = {item["input"] for item in facts["inputs"]}
    for role in ("magnetic tilt derivative", "terrain lineament draft", "ASTER geological mapping"):
        assert f"structure: {role}" in read
    # The GeoPackage holds the structure sheet's lines and points, styled as the sheet draws them.
    import sqlite3

    with sqlite3.connect(package / "Test_Area_Drill_Design_Package.gpkg") as connection:
        styles = dict(connection.execute("SELECT f_table_name, styleQML FROM layer_styles"))
    assert 'attr="source"' in styles["structure_lines"]
    assert 'attr="kind"' in styles["euler_solutions"]
    lines = gpd.read_file(package / "Test_Area_Drill_Design_Package.gpkg", layer="structure_lines")
    assert {"mapped fault", "terrain lineament"} <= set(lines.source)


def test_the_structure_sheet_compares_sources_and_keeps_the_euler_dykes_and_contacts(tmp_path):
    import geopandas as gpd
    from shapely.geometry import LineString, Point

    from mining_pipeline.core.drilling.package_scene import load_scene

    spec, run = _synthetic_run(tmp_path)
    magnetics = tmp_path / "magnetics"
    magnetics.mkdir()
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"structural_index": [1.0, 0.0, 2.0]},
        geometry=[Point(600250, 5400250), Point(600300, 5400300), Point(600100, 5400100)],
        crs=f"EPSG:{EPSG}",
    ).to_file(magnetics / "T_Phase11_Magnetic_Euler_Solutions_v01.gpkg")
    terrain = tmp_path / "terrain_run" / "glo30"
    terrain.mkdir(parents=True)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[LineString([(600270, 5400000), (600270, 5400500)])], crs=f"EPSG:{EPSG}"
    ).to_file(terrain / "lineaments.gpkg", layer="lineament_draft")
    geology = tmp_path / "geology_run" / "ASTER_20040101"
    geology.mkdir(parents=True)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"STD_CLASS": ["FAULT"]},
        geometry=[LineString([(600250, 5400000), (600250, 5400500)])],
        crs=f"EPSG:{EPSG}",
    ).to_file(geology / "Geological_Mapping.gpkg", layer="mapped_geological_trace")
    settings = PackageSettings(area="Test Area", declination_date="2026-10-28")
    S = load_scene(
        spec, run, settings, tmp_path / "cache",
        magnetics_run=magnetics, terrain_run=tmp_path / "terrain_run",
        geology_run=tmp_path / "geology_run",
    )  # fmt: skip
    M = S.structure
    assert sorted(M.euler.structural_index) == [0.0, 1.0]
    assert set(M.lines.source) == {"terrain lineament", "mapped fault"}
    # The mapped fault and the terrain lineament run 20 m apart in one strike, and each pair is
    # set against the share of its length chance alone puts beside the other.
    assert (M.pieces.corroborated_by != "").all()
    pairs = M.chance.set_index(["source", "beside"])
    assert pairs.loc[("mapped fault", "terrain lineament"), "share"] == pytest.approx(1.0)
    assert pairs["chance"].between(0.0, 1.0).all()


def test_every_note_on_the_plan_stays_on_the_page(tmp_path):
    import matplotlib.pyplot as plt

    from mining_pipeline.core.drilling.package_scene import load_scene
    from mining_pipeline.products.drill_package_plan import plan_figure
    from mining_pipeline.products.drill_package_sections import prepare_drawing

    spec, run = _synthetic_run(tmp_path)
    settings = PackageSettings(area="Test Area", declination_date="2026-10-28")
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    # A run id as long as a real one lengthens the note that names it.
    scene.run_id = "nkh-drill-tsagaan-del-20261106-r1"
    fig = plan_figure(prepare_drawing(scene))
    try:
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        page = fig.bbox
        for text in fig.texts:
            box = text.get_window_extent(renderer)
            assert page.x0 <= box.x0 and box.x1 <= page.x1, text.get_text()[:60]
    finally:
        plt.close(fig)


def test_a_long_sections_hole_labels_stay_apart_within_their_panel():
    """Holes whose collars lie close together on a long section take rows of labels above the
    ground. The rows stop at the panel's top, set smaller where more are needed than fit, and
    a label by the panel's end stays within it (Altan Jim's AJ-1-L4: the fourth row of four
    labels stood on the panel's top edge)."""

    from types import SimpleNamespace

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from mining_pipeline.products import package_frame as frame
    from mining_pipeline.products.drill_package_section_marks import (
        SectionLabel,
        place_long_labels,
    )

    fig = plt.figure(figsize=frame.PAGE)
    try:
        ax = fig.add_axes((0.1, 0.1, 0.6, 0.4))
        # One true scale: the panel's height in metres at the metres per inch across it.
        across = 0.6 * frame.PAGE[0]
        high = 0.4 * frame.PAGE[1] * 1100.0 / across
        ax.set_xlim(0.0, 1100.0)
        ax.set_ylim(1819.0 - high, 1819.0)
        texts = [f"AJDH-DB0{k} (0-99 m off)" for k in range(1, 5)]
        labels = [
            SectionLabel(100.0 + 5 * k, 1745.0, text, "black", 5.8) for k, text in enumerate(texts)
        ]
        labels.append(SectionLabel(1095.0, 1745.0, "AJDH-EX03 (41-49 m off)", "black", 5.8))
        sec = SimpleNamespace(labels=labels, ground=np.full(10, 1750.0))
        place_long_labels(ax, sec)  # ty: ignore[invalid-argument-type]
        assert sec.labels == []
        fig.canvas.draw()
        inside = ax.get_window_extent()
        drawn = [t for t in ax.texts if t.get_text().startswith("AJDH")]
        assert len(drawn) == 5
        sizes = {float(t.get_fontsize()) for t in drawn}
        assert len(sizes) == 1 and sizes.pop() < 5.8
        boxes = [t.get_window_extent() for t in drawn]
        for i, found in enumerate(boxes):
            assert inside.x0 <= found.x0 and found.x1 <= inside.x1
            assert found.y1 <= inside.y1
            assert not any(found.overlaps(other) for other in boxes[i + 1 :])
    finally:
        plt.close(fig)


def test_side_by_side_ip_lines_are_named_apart_within_the_map():
    """Lines a survey ran side by side start close together, so their names are placed as the
    plan's other labels are, clear of each other and within the map, rather than each at one
    offset from its start, where Altan Jim's AJ-2-L1 to AJ-2-L4, 100 m apart, ran together."""

    from types import SimpleNamespace

    import matplotlib

    matplotlib.use("Agg")
    import geopandas as gpd
    import matplotlib.pyplot as plt
    from shapely.geometry import box

    from mining_pipeline.products import sheet_labels
    from mining_pipeline.products.drill_package_plan import draw_polygons, ip_line_layer
    from mining_pipeline.products.drill_package_section_marks import place_labels

    class NorthLine:
        def __init__(self, easting):
            self.easting = easting

        def xy(self, stations):
            stations = np.asarray(stations, dtype=float)
            return self.easting + 0.0 * stations, 5000.0 + stations

    lines = [
        SimpleNamespace(
            line_id=f"AJ-2-L{k + 1}",
            line=NorthLine(1000.0 + 100.0 * k),
            electrode_from=0.0,
            electrode_to=900.0,
        )
        for k in range(4)
    ]
    fig, ax = plt.subplots(figsize=(8, 6))
    try:
        ax.set_xlim(0, 2400)
        ax.set_ylim(4800, 6600)
        ax.set_aspect("equal")
        view = box(0, 4800, 2400, 6600)
        stations: list = []
        names = ip_line_layer(ax, SimpleNamespace(ip_lines=lines), view, False, stations)
        assert [name for _, _, name, _ in names] == [line.line_id for line in lines]
        assert [label.text for label in stations] == ["0", "500"] * len(lines)
        # The lines and the outlines of ground are written over, as background: kept off as
        # well, Altan Jim's nine IP lines sent its holes' names out on long leaders.
        ground = box(100, 4900, 600, 5400)
        outline = gpd.GeoDataFrame(geometry=[ground])  # ty: ignore[no-matching-overload]
        draw_polygons(ax, outline, color="k")
        assert {line.get_gid() for line in ax.lines} == {sheet_labels.WRITTEN_OVER}
        place_labels(ax, names)
        fig.canvas.draw()
        drawn = [t for t in ax.texts if t.get_text().startswith("AJ-2")]
        assert len(drawn) == len(lines)
        boxes = [t.get_window_extent() for t in drawn]
        inside = ax.get_window_extent()
        for i, found in enumerate(boxes):
            assert inside.x0 <= found.x0 and found.x1 <= inside.x1
            assert inside.y0 <= found.y0 and found.y1 <= inside.y1
            # Apart by a space, not merely not overlapping: names side by side read as one.
            assert not any(found.expanded(1.08, 1.0).overlaps(other) for other in boxes[i + 1 :])
    finally:
        plt.close(fig)


def test_an_ip_station_number_is_placed_clear_of_a_body_outline_crossing_its_tick():
    """BT-1's trench plan wrote station 400 on its body's outline, at a fixed distance from the
    tick (the documents re-audit of 5 December 2026): the numbers are placed with the plan's
    other names, by their ticks and clear of the lines drawn."""

    import matplotlib.pyplot as plt
    import shapely
    from shapely.geometry import box

    from mining_pipeline.products import sheet_labels
    from mining_pipeline.products.drill_package_plan import ip_line_layer
    from mining_pipeline.products.drill_package_section_marks import place_labels

    class NorthLine:
        def xy(self, stations):
            stations = np.asarray(stations, dtype=float)
            return 1000.0 + 0.0 * stations, 5000.0 + stations

    line = SimpleNamespace(line_id="L1", line=NorthLine(), electrode_from=0.0, electrode_to=200.0)
    fig, ax = plt.subplots(figsize=(6, 6))
    try:
        ax.set_xlim(900, 1100)
        ax.set_ylim(4950, 5250)
        ax.set_aspect("equal")
        stations: list = []
        ip_line_layer(
            ax, SimpleNamespace(ip_lines=[line]), box(900, 4950, 1100, 5250), True, stations
        )
        # A body's outline, drawn thick, running along where station 100's number was written.
        ax.plot([940, 1060, 1060, 940, 940], [5103, 5103, 5160, 5160, 5103], color="k", lw=1.8)
        place_labels(ax, stations)
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()  # ty: ignore[unresolved-attribute]
        (number,) = [text for text in ax.texts if text.get_text() == "100"]
        seen = number.get_window_extent(renderer)
        outline = sheet_labels.drawn_marks(ax)
        assert not any(
            shapely.box(seen.x0, seen.y0, seen.x1, seen.y1).intersects(o) for o in outline
        )
    finally:
        plt.close(fig)


def test_an_ip_station_number_among_soil_stations_stays_beside_its_tick():
    """Tsagaan Del's drill plan: kept off the soil stations, the numbers in the sampled grid
    went out on leaders among the survey's lines, where they read as a neighbour's. A number
    covers a soil station rather than leave its tick."""

    import matplotlib.pyplot as plt
    from matplotlib.text import Annotation
    from shapely.geometry import box

    from mining_pipeline.products.drill_package_plan import ip_line_layer
    from mining_pipeline.products.drill_package_section_marks import place_labels

    class NorthLine:
        def xy(self, stations):
            stations = np.asarray(stations, dtype=float)
            return 1000.0 + 0.0 * stations, 5000.0 + stations

    line = SimpleNamespace(line_id="L1", line=NorthLine(), electrode_from=0.0, electrode_to=400.0)
    fig, ax = plt.subplots(figsize=(6, 6))
    try:
        ax.set_xlim(800, 1200)
        ax.set_ylim(4950, 5450)
        ax.set_aspect("equal")
        stations: list = []
        ip_line_layer(
            ax, SimpleNamespace(ip_lines=[line]), box(800, 4950, 1200, 5450), True, stations
        )
        east, north = np.meshgrid(np.arange(810.0, 1200.0, 12.0), np.arange(4960.0, 5450.0, 12.0))
        ax.scatter(east.ravel(), north.ravel(), s=9, color="orange", zorder=3)
        place_labels(ax, stations)
        fig.canvas.draw()
        numbers = [
            text
            for text in ax.texts
            if isinstance(text, Annotation) and text.get_text() in {"0", "100", "200", "300", "400"}
        ]
        assert len(numbers) == 5
        assert all(number.arrow_patch is None for number in numbers)
    finally:
        plt.close(fig)


def test_the_key_names_drilled_holes_only_where_the_run_has_them():
    from types import SimpleNamespace

    from mining_pipeline.products.drill_package_sections import _drilled_key

    drilled = SimpleNamespace(
        holes=[{"hole_id": "DH-1", "role": "historical"}],
        spec={"holes": {"historical": {"analyses": {"composite_length_m": 4.0}}}},
    )
    (entry,) = _drilled_key(drilled, "with its {composites}")  # ty: ignore[invalid-argument-type]
    assert entry.get_label() == "historical drilled hole, with its 4 m composites"
    assert entry.get_color() == color_ramps.HISTORICAL_HOLE_COLOUR
    undrilled = SimpleNamespace(holes=[], spec={})
    assert _drilled_key(undrilled, "vertical") == []  # ty: ignore[invalid-argument-type]


#: A trench's dug plan as a run made since trenches are dug as the terrain allows records it.
DUG = {
    "ground_kind": "target", "slope_handling": "trench; 20 m stepped; 2 pits where too steep for a trench",
    "trench_m": 120.0, "stepped_m": 20.0, "pits": 2, "undug_m": 0.0, "shortened_m": 0.0,
    "pieces": json.dumps([[0.0, 50.0, "trench"], [70.0, 120.0, "stepped trench"]]),
    "pit_chainages_m": json.dumps([55.0, 65.0]), "volume_m3": 1443.0, "trench_volume_m3": 1440.0,
    "pit_volume_m3": 3.0, "samples": 102, "trench_samples": 100, "pit_samples": 2,
    "cost_usd": None, "cost_basis": "no cost: designs.trenches.costs declares no price",
    "information_gain_nats": 0.21, "information_gain_se_nats": 0.01, "belief_m": 30.0,
    "strike_deg": 0.0, "strike_source": "measured attitudes",
    "purpose": "Tests target volume TV01, which reaches the ground.",
}  # fmt: skip


def _trench(trench_id, design_id, start, end, *, programme, rank=None, option=1, expected=30.0,
            dug=None):  # fmt: skip
    """A row of a run's Trench_Designs.csv across TV01; without ``dug`` (a dug plan) as a run made
    before trenches were dug as the terrain allows wrote it."""

    from mining_pipeline.core.drilling.trench_design import TRENCH_COLUMNS

    (x0, y0), (x1, y1) = start, end
    length = float(np.hypot(x1 - x0, y1 - y0))
    row = {
        "design_id": design_id, "trench_id": trench_id, "programme": programme,
        "programme_rank": rank, "region_id": "TV01", "option_rank": option,
        "orientation": "swept", "azimuth_deg": float(np.degrees(np.arctan2(x1 - x0, y1 - y0)) % 180),
        "angle_to_strike_deg": np.nan, "length_m": length, "ground_length_m": length,
        "start_easting": x0, "start_northing": y0, "start_rl_m": 1000.0 + 0.01 * (x0 - 600000.0),
        "end_easting": x1, "end_northing": y1, "end_rl_m": 1000.0 + 0.01 * (x1 - 600000.0),
        "expected_target_m": expected, "target_m_p10": 0.0, "target_m_p50": expected,
        "target_m_p90": 2 * expected, "crossing_fraction": 0.8,
        "expected_target_m_per_m": expected / length, "footprint_m": 100.0,
        "persistence_max": 0.8, "regions_crossed": "TV01",
        "target_m_by_region": json.dumps({"TV01": expected}), "slope_max_deg": 0.6,
        "slope_mean_deg": 0.6, "reach_m": 3.0, "background_margin_m": 10.0,
        **(dug or {}),
    }  # fmt: skip
    return {key: row.get(key) for key in TRENCH_COLUMNS}


def _with_trenches(run, dug=None) -> None:
    """The run's trench designs across TV01: the programme trench TR-01 and one more option."""

    pd.DataFrame(
        [
            _trench(
                "TR-01",
                "TV01-TR01",
                (600190.0, 5400250.0),
                (600310.0, 5400250.0),
                programme=True,
                rank=1,
                expected=40.0,
                dug=dug,
            ),
            _trench(
                "",
                "TV01-TR02",
                (600250.0, 5400190.0),
                (600250.0, 5400310.0),
                programme=False,
                option=2,
                expected=35.0,
            ),
        ]  # fmt: skip
    ).to_csv(run / "06_designs" / "Trench_Designs.csv", index=False)


def _no_hole(run) -> None:
    """The synthetic run as a run that designed no hole: TV01 lay too near the surface for a
    hole, its trenches were designed, and an undecided volume lay beside it."""

    from mining_pipeline.core.interpretation.target_model import persistence_rule

    designs = run / "06_designs"
    for name in ("Drill_Programme.csv", "Design_Options.csv", "Predicted_Logs.csv"):
        (designs / name).unlink()
    _with_trenches(run)
    pd.DataFrame(
        [{"region_id": "TV01", "cells": 32, "deep_cells": 4, "expected_target_cells": 3.2,
          "priority_rank": None, "status": "trench_target",
          "reason": "fewer than 8 cells deeper than 30 m"}]
    ).to_csv(designs / "Search_Coverage.csv", index=False)  # fmt: skip
    (designs / "Designs_Summary.json").write_text(
        json.dumps(
            {
                "designs": 0,
                "minimum_target_depth_m": 30.0,
                "trench_targets": ["TV01"],
                "trenches": {
                    "programme": [
                        {
                            "trench_id": "TR-01",
                            "region_id": "TV01",
                            "length_m": 120.0,
                            "azimuth_deg": 90.0,
                            "expected_target_m": 40.0,
                        }
                    ],
                    "regions": [
                        {"region_id": "TV01", "status": "trenched", "programme_trench": "TR-01"}
                    ],
                },
            }  # fmt: skip
        ),
        encoding="utf-8",
    )
    # A second group of cells east of TV01 whose persistence could reach the bar but is not
    # decided to: an undecided volume.
    model = dict(np.load(run / "05_targets" / "Target_Model.npz"))
    persistence = np.asarray(model["persistence"]).reshape(SHAPE)
    persistence[14:16, 8:10, 4:6] = 0.48
    lower, upper = persistence_rule().bounds(persistence.ravel(), 2100)
    lower = np.where(persistence.ravel() >= 0.8, 0.79, lower)
    np.savez(
        run / "05_targets" / "Target_Model.npz",
        **{**model, "persistence": persistence.ravel()},
        persistence_lower=lower,
        persistence_upper=upper,
    )
    pd.DataFrame(
        [{"region_id": "UV01", "status": "undecided", "cells": 8, "decided_cells": 0,
          "persistence_max": 0.48}]
    ).to_csv(run / "05_targets" / "Undecided_Regions.csv", index=False)  # fmt: skip
    (run / "05_targets" / "Target_Summary.json").write_text(
        json.dumps({"realisations": 2100, "persistence_decision": {"confidence": 0.95}}),
        encoding="utf-8",
    )


def test_a_run_that_designed_no_hole_is_drawn_with_why_and_names_its_trench_package(tmp_path):
    import geopandas as gpd

    spec, run = _synthetic_run(tmp_path)
    _no_hole(run)
    out = tmp_path / "package"
    result = execute(spec, run, out, area="Test Area", declination_date="2026-10-28", dpi=30)
    assert result["designs"] == [] and result["volumes"] == ["TV01"]
    assert result["trench_package"] == {
        "package": "Test_Area_Trench_Package",
        "trenches": ["TR-01"],
    }
    package = out / "package"
    facts = json.loads(
        (package / "Test_Area_Drill_Design_Package_Facts.json").read_text(encoding="utf-8")
    )
    pages = facts["pages"]
    # The summary, which says why no hole was designed, the plan, then the long sections and the
    # closing sheets; the trenches are the trench package's. No page of its own repeats the
    # summary's reasons (the owner's decision of 3 December 2026).
    assert pages[:2] == ["Test_Area_Summary_1.png", "Test_Area_Plan.png"]
    assert not any("No_Hole" in page for page in pages)
    assert any("_Long_Section_" in page for page in pages)
    assert not any(page.startswith(("Test_Area_Design_", "Test_Area_Trench")) for page in pages)
    assert not list((package / "tables").glob("*Trench*"))
    statement = facts["no_hole"]["statement"]
    assert statement.startswith("No hole was designed because every target volume (TV01) lies")
    reasons = " ".join(facts["no_hole"]["reasons"])
    assert "4 of its cells lie deeper than the minimum target depth of 30 m" in reasons
    assert "trench TR-01 crosses it" in reasons and "UV01, 8 cells" in reasons
    from mining_pipeline.core.drilling.package_trenches import drill_view
    from mining_pipeline.products.drill_package import summary_lines

    settings = PackageSettings(area="Test Area", declination_date="2026-10-28")
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    lines = [" ".join(line.split()) for line in summary_lines(drill_view(scene))]
    why = lines.index("WHY NO HOLE WAS DESIGNED")
    words = " ".join(lines[why:])
    assert words.index(statement) < words.index("4 of its cells lie deeper than the minimum")
    assert "UV01, 8 cells" in words and words.count(statement) == 1
    assert not any(line.startswith("Why no hole was designed") for line in lines)
    assert any(statement in line for line in facts["methods"])
    assert not any(line.startswith("Trenches: the drill") for line in facts["methods"])
    gpkg = package / "Test_Area_Drill_Design_Package.gpkg"
    assert len(gpd.read_file(gpkg, layer="undecided_volumes")) >= 1
    near = gpd.read_file(gpkg, layer="near_miss_columns")
    assert (near.persistence_max >= 0.1).all() and near.persistence_max.max() == pytest.approx(0.8)
    listed = set(gpd.list_layers(gpkg).name)
    assert {"collars", "traces", "proposed_trenches", "trench_ends"}.isdisjoint(listed)


def test_a_package_of_no_hole_says_the_best_exploration_holes_were_switched_off(tmp_path):
    """Where the run's specification switched the best exploration holes off and the run
    proposes no hole, the package says so under WHY NO HOLE WAS DESIGNED and in its Methods,
    quoting the specification's basis, from the run's own statement (``no_hole``)."""

    from mining_pipeline.core.drilling.hole_tiers import HoleTiers
    from mining_pipeline.core.drilling.package_trenches import drill_view
    from mining_pipeline.products.drill_package import summary_lines
    from mining_pipeline.products.drill_package_outputs import no_hole_methods

    spec, run = _synthetic_run(tmp_path)
    _no_hole(run)
    summary_path = run / "06_designs" / "Designs_Summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    basis = "The owner's decision of 14 December 2026: no exploration holes in this area."
    tiers = HoleTiers.declared({"exploration_holes": 0, "basis": basis})
    summary["hole_tiers"] = {"settings": tiers.record(), "declared_basis": tiers.basis}
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    settings = PackageSettings(area="Test Area", declination_date="2026-10-28")
    scene = drill_view(load_scene(spec, run, settings, tmp_path / "cache"))
    said = (
        "Best exploration holes are switched off in the area's specification "
        "(designs.tiers.exploration_holes is 0), on the basis it states: \"The owner's decision "
        'of 14 December 2026: no exploration holes in this area".'
    )
    assert scene.no_hole["statement"].endswith(" " + said)
    lines = [" ".join(line.split()) for line in summary_lines(scene)]
    why = lines.index("WHY NO HOLE WAS DESIGNED")
    words = " ".join(lines[why:])
    assert words.count(said) == 1 and "could be designed" not in words
    assert any(said in line for line in no_hole_methods(scene))


def test_a_package_of_holes_leaves_its_trenches_to_the_trench_package(tmp_path):
    import geopandas as gpd

    from mining_pipeline.core.drilling.package_scene import load_scene
    from mining_pipeline.core.drilling.package_trenches import drill_view
    from mining_pipeline.products.drill_package import summary_lines
    from mining_pipeline.products.drill_package_plan import plan_figure
    from mining_pipeline.products.drill_package_sections import prepare_drawing
    from mining_pipeline.products.drill_package_trenches import trench_package_line

    spec, run = _synthetic_run(tmp_path)
    _with_trenches(run)
    out = tmp_path / "package"
    result = execute(spec, run, out, area="Test Area", declination_date="2026-10-28", dpi=30)
    assert result["designs"] == ["AR-01", "AR-02"]
    assert result["trench_package"] == {
        "package": "Test_Area_Trench_Package",
        "trenches": ["TR-01"],
    }
    package = out / "package"
    facts = json.loads(
        (package / "Test_Area_Drill_Design_Package_Facts.json").read_text(encoding="utf-8")
    )
    assert facts["no_hole"] is None
    # No trench page, table or layer: the drill package draws the holes alone.
    assert not any(page.startswith("Test_Area_Trench") for page in facts["pages"])
    assert not list((package / "tables").glob("*Trench*"))
    layers = set(gpd.list_layers(package / "Test_Area_Drill_Design_Package.gpkg").name)
    assert {"proposed_trenches", "trench_ends", "near_miss_columns"}.isdisjoint(layers)
    # Its summary names the trench package in one line, and its plan draws and keys no trench.
    settings = PackageSettings(area="Test Area", declination_date="2026-10-28")
    scene = load_scene(spec, run, settings, tmp_path / "cache")

    def wrap(text: str, indent: str = "  ") -> list[str]:
        return [indent + text]

    # A heading says once what the trenches share, then each trench is one line.
    lines = trench_package_line(scene, wrap)
    assert [line for line in lines if line] == [
        "TRENCHES (in the area's trench package, Test_Area_Trench_Package)",
        "  TR-01: target volume TV01.",
    ]
    words = " ".join(" ".join(summary_lines(drill_view(scene), lines)).split())
    assert words.count("Test_Area_Trench_Package") == 1 and "PROPOSED TRENCHES" not in words
    figure = plan_figure(prepare_drawing(drill_view(scene)))
    try:
        labels = [text.get_text() for legend in figure.legends for text in legend.get_texts()]
        assert not any("trench" in label for label in labels)
    finally:
        import matplotlib.pyplot as plt

        plt.close(figure)


def test_a_package_reads_the_empty_valuation_of_a_run_of_no_hole(tmp_path):
    from mining_pipeline.products.hole_value import HOLE_COLUMNS

    spec, run = _synthetic_run(tmp_path)
    _no_hole(run)
    values = tmp_path / "values"
    values.mkdir()
    (values / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.hole-value"}), encoding="utf-8"
    )
    facts = {"runs": {"drill_run": "test-run"}, "basis": "no hole", "status": "PROVISIONAL"}
    (values / "Hole_Value_Facts.json").write_text(json.dumps(facts), encoding="utf-8")
    pd.DataFrame(columns=list(HOLE_COLUMNS)).to_csv(values / "Hole_Values.csv", index=False)
    result = execute(
        spec, run, tmp_path / "package", value_run=values, area="Test Area",
        declination_date="2026-10-28", dpi=30,
    )  # fmt: skip
    assert result["designs"] == [] and result["trench_package"]["trenches"] == ["TR-01"]


def test_map_traces_without_their_class_are_refused_by_name(tmp_path):
    import geopandas as gpd
    from shapely.geometry import LineString

    from mining_pipeline.core.drilling.package_scene import load_scene

    spec, run = _synthetic_run(tmp_path)
    geology = tmp_path / "geology_run" / "ASTER_20040101"
    geology.mkdir(parents=True)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"legend_name_en": ["Fault"]},
        geometry=[LineString([(600250, 5400000), (600250, 5400500)])],
        crs=f"EPSG:{EPSG}",
    ).to_file(geology / "Geological_Mapping.gpkg", layer="mapped_geological_trace")
    settings = PackageSettings(area="Test Area", declination_date="2026-10-28")
    with pytest.raises(ValueError, match="carries no STD_CLASS.*std_class declared"):
        load_scene(spec, run, settings, tmp_path / "cache", geology_run=tmp_path / "geology_run")


def test_a_trench_attitude_is_drawn_as_its_pole_on_a_lower_hemisphere_equal_area_net():
    from mining_pipeline.products.drill_package_structure import pole_positions

    x, y = pole_positions([90.0, 90.0, 0.0, 225.0], [0.0, 90.0, 90.0, 60.0])
    # A flat bed's pole is the centre; a vertical one dipping east has its pole on the rim to the
    # west; one dipping north, on the rim to the south.
    assert (x[0], y[0]) == pytest.approx((0.0, 0.0))
    assert (x[1], y[1]) == pytest.approx((-1.0, 0.0))
    assert (x[2], y[2]) == pytest.approx((0.0, -1.0))
    # Dipping 60 south-west: the pole plunges 30 north-east, sqrt(2) sin 30 from the centre.
    assert np.hypot(x[3], y[3]) == pytest.approx(np.sqrt(2.0) * 0.5)
    assert x[3] > 0 and y[3] > 0


def _two_by_two_line():
    """An IP line along easting 0-200 m from (600000, 5400000) whose model is four 10 m cells,
    two columns (90-100 and 100-110 m along) by two rows (990-1000 and 980-990 m), under a model
    surface at 1000 m; the package's ground stands 5 m higher."""

    from mining_pipeline.core.drilling.package_models import StationLine
    from mining_pipeline.products.ip_section_display import section_cells

    cells = pd.DataFrame(
        {
            "along_m": [95.0, 105.0, 95.0, 105.0],
            "elevation_m": [995.0, 995.0, 985.0, 985.0],
            "depth_m": [5.0, 5.0, 15.0, 15.0],
            "cell_m": 10.0,
            "chargeability_mv_v": [2.0, 30.0, 7.0, 11.0],
            "resistivity_ohm_m": [100.0, 10.0, 1000.0, 50.0],
            "doi_ip_index": [0.1, 0.2, 0.3, 0.4],
            "doi_dc_index": [0.15, 0.25, 0.35, 0.45],
        }
    )
    line = StationLine(
        pd.DataFrame(
            {"station_m": [0.0, 200.0], "easting": [600000.0, 600200.0], "northing": 5400000.0}
        )
    )

    def ground(e, n):
        return np.full(np.shape(e), 1005.0)

    model = SimpleNamespace(cells=cells, shift=lambda s: ground(*line.xy(s)) - 1000.0)
    ip = SimpleNamespace(
        line=line,
        model=model,
        line_id="L1",
        electrode_from=0.0,
        electrode_to=200.0,
        chargeable=10.0,
        display={
            "cells": section_cells(cells),
            # Its section's depths of investigation (``line_section``): the IP index's 50 m below
            # its model's surface, the DC index's 30 m.
            "section": SimpleNamespace(
                x=np.array([0.0, 200.0]),
                ground=np.full(2, 1000.0),
                doi={"chargeability": np.full(2, 950.0), "resistivity": np.full(2, 970.0)},
                stations=np.array([0.0, 200.0]),
                stretched_in_doi={"chargeability": True, "resistivity": True},
            ),
        },
    )
    scene = SimpleNamespace(ip_lines=[ip], lateral=50.0, ground=ground, settings=SimpleNamespace())
    return SimpleNamespace(scene=scene), cells


def test_the_ip_panels_read_each_pixel_s_cell_on_the_package_ground():
    """A section pixel's cell is the model cell holding it, read at the model's own elevation
    less the line's datum shift, as the drill calculation reads it: pixels either side of a cell
    edge take one cell or the other, never a blend. The stretches and the DOI read these."""

    from mining_pipeline.products.drill_package_sections import ip_section_cells

    drawing, cells = _two_by_two_line()
    along = np.array([92.5, 99.9, 100.1, 107.5])
    # Elevations on the package's ground, 5 m above the model's: 996 and 994 m straddle the
    # model's 990 m edge between its two rows.
    z = np.array([1003.0, 996.0, 994.0, 985.5])[:, None] * np.ones(len(along))
    fields, drawn = ip_section_cells(drawing, 600000.0 + along, np.full(len(along), 5400000.0), z)
    assert drawn.tolist() == [0, 0, 0, 0]
    charge = fields["chargeability_mv_v"]
    assert charge[:2].tolist() == [[2.0, 2.0, 30.0, 30.0]] * 2
    assert charge[2:].tolist() == [[7.0, 7.0, 11.0, 11.0]] * 2
    assert fields["resistivity_ohm_m"][1].tolist() == [100.0, 100.0, 10.0, 10.0]
    assert fields["doi_dc_index"][3].tolist() == [0.35, 0.35, 0.45, 0.45]
    for name in ("chargeability_mv_v", "resistivity_ohm_m", "doi_ip_index", "doi_dc_index"):
        assert set(np.unique(fields[name])) <= set(cells[name])


def test_a_section_along_an_ip_line_draws_that_line_alone():
    """Given the line it runs along, a section draws that line's model and no other: columns
    another line would take hold no model, so a crossing line is never drawn inside the hatched
    ground past the line's ends."""

    from mining_pipeline.products.drill_package_sections import ip_section_cells

    drawing, _ = _two_by_two_line()
    along = np.array([92.5, 107.5])
    z = np.array([1003.0, 996.0])[:, None] * np.ones(len(along))
    e, n = 600000.0 + along, np.full(len(along), 5400000.0)
    fields, drawn = ip_section_cells(drawing, e, n, z, only=0)
    assert drawn.tolist() == [0, 0] and np.isfinite(fields["chargeability_mv_v"]).all()
    fields, drawn = ip_section_cells(drawing, e, n, z, only=1)
    assert drawn.tolist() == [-1, -1] and np.isnan(fields["chargeability_mv_v"]).all()


def test_the_ip_panels_draw_through_each_cell_centre_linear_between_on_the_package_ground():
    """The IP panels are drawn interpolated between the line's cell centres in its station and
    elevation, on the package's ground: at a centre the drawn value is the cell's as recorded,
    between centres it is bilinear (resistivity in log10), and beyond the outermost centres the
    edge cells' own tents carry it on."""

    from mining_pipeline.products.drill_package_sections import ip_section_cells

    drawing, cells = _two_by_two_line()
    along = np.array([92.5, 95.0, 100.0, 105.0])
    # The model's centres at 995 and 985 m stand at 1000 and 990 m on the package's ground; 1003
    # m is above the model's top centres.
    z = np.array([1003.0, 1000.0, 995.0, 990.0])[:, None] * np.ones(len(along))
    fields, _ = ip_section_cells(drawing, 600000.0 + along, np.full(len(along), 5400000.0), z)
    charge, rho = fields["chargeability_mv_v_display"], fields["resistivity_ohm_m_display"]
    # At the centres exactly the cells' values.
    assert [charge[1, 1], charge[1, 3], charge[3, 1], charge[3, 3]] == [2.0, 30.0, 7.0, 11.0]
    assert [rho[1, 1], rho[1, 3], rho[3, 1], rho[3, 3]] == [100.0, 10.0, 1000.0, 50.0]
    # Each panel's depth of investigation is its line section's own, at the same depth below the
    # package's ground (1005 m): chargeability's by the IP index, resistivity's by the DC index.
    assert fields["line:doi_ip_index"] == pytest.approx(np.full(len(along), 955.0))
    assert fields["line:doi_dc_index"] == pytest.approx(np.full(len(along), 975.0))
    assert charge[1, 2] == pytest.approx(16.0) and charge[3, 2] == pytest.approx(9.0)
    assert charge[2, 1] == pytest.approx(4.5)
    assert rho[1, 2] == pytest.approx(np.sqrt(100.0 * 10.0))
    assert rho[2, 1] == pytest.approx(np.sqrt(100.0 * 1000.0))
    # The square's middle is bilinear: the mean of its four corners, on no diagonal of its own.
    assert charge[2, 2] == pytest.approx((2.0 + 30.0 + 7.0 + 11.0) / 4)
    # Half a cell beyond the first centre each pixel is drawn under its own cells' tents alone
    # (at 995 m halfway between its 2 and 7), and above the top centres likewise (at 100 m
    # halfway between 2 and 30): nothing beyond the range of the cells around it.
    assert charge[:, 0] == pytest.approx([2.0, 2.0, 4.5, 7.0])
    assert charge[0] == pytest.approx([2.0, 2.0, 16.0, 30.0])


def test_the_ip_panels_draw_each_column_s_uppermost_cell_up_to_the_package_ground():
    """Where the package's ground stands above the model's top cells, as the terrain does
    between a mesh's steps, each column's uppermost cell is drawn up to the ground and nothing
    above it; the cells under the pixels between stay as inverted, none."""

    from mining_pipeline.products.drill_package_sections import ip_section_cells

    drawing, _cells = _two_by_two_line()
    (line,) = drawing.scene.ip_lines
    # The model's top stands at 1005 m on the package's ground, which is 1010 m.
    line.model = SimpleNamespace(cells=line.model.cells, shift=lambda s: np.full(np.shape(s), 5.0))
    drawing.scene.ground = lambda e, n: np.full(np.shape(e), 1010.0)
    along = np.array([92.5, 107.5])
    z = np.array([1012.0, 1009.0, 1006.0, 1004.0])[:, None] * np.ones(len(along))
    fields, _ = ip_section_cells(drawing, 600000.0 + along, np.full(len(along), 5400000.0), z)
    charge, rho = fields["chargeability_mv_v_display"], fields["resistivity_ohm_m_display"]
    assert np.isnan(charge[0]).all() and np.isnan(rho[0]).all()
    assert charge[1:3].tolist() == [[2.0, 30.0]] * 2 and rho[1:3].tolist() == [[100.0, 10.0]] * 2
    assert charge[3].tolist() == [2.0, 30.0]
    assert np.isnan(fields["chargeability_mv_v"][:3]).all()


def test_the_panels_draw_the_interpolated_fields_unsmoothed_ip_and_susceptibility_alike(
    monkeypatch,
):
    """Every geophysical panel hands the image its field interpolated between cell centres as it
    is: chargeability within its line's columns and susceptibility alike, never smoothed. Past
    the line's end electrodes the panel holds no model: it is drawn in no colour and hatched."""

    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    from mining_pipeline.products import drill_package_sections as sections
    from mining_pipeline.products import section_panel
    from mining_pipeline.products.section_panel import scale_between

    drawn: list[np.ndarray] = []
    render = section_panel.draw

    def recorded(axes, panel, **kwargs):
        drawn.append(np.asarray(panel.field))
        return render(axes, panel, **kwargs)

    monkeypatch.setattr(section_panel, "draw", recorded)
    # They draw nothing, as on a section no volume, hole or trench reaches.
    for name, none in (
        ("draw_regions", False),
        ("draw_historical", set()),
        ("draw_trenches", False),
    ):
        monkeypatch.setattr(sections, name, lambda *args, none=none, **kwargs: none)
    drawing, _ = _two_by_two_line()
    (line,) = drawing.scene.ip_lines
    line.display.update(
        charge_scale=scale_between("chargeability", "mV/V", 0.0, 30.0),
        rho_scale=scale_between("resistivity", "ohm m", 1.0, 1000.0),
    )
    drawing.scene.designs = []
    drawing.norms = {"chi": scale_between("susceptibility", "SI", 0.0, 0.05)}
    drawing.chi_top = 0.05
    rng = np.random.default_rng(2)
    shown = rng.uniform(0.001, 0.05, size=(12, 16))
    charge = rng.uniform(2.0, 30.0, size=(12, 16))
    # No IP cell lies past the line's end electrodes, beyond the twelfth column.
    charge[:, 12:] = np.nan
    pick = np.r_[np.zeros(12, int), np.full(4, -1)]
    # The cells under each pixel go to the stretches, never to the image.
    sec = SimpleNamespace(
        fine={
            "chi": np.zeros((12, 16)),
            "chi_display": shown,
            "chargeability_mv_v": np.zeros((12, 16)),
            "chargeability_mv_v_display": charge,
        },
        fine_pick=pick,
        ip_sources=[line],
        fxs=np.arange(16.0),
        fzs=np.arange(12.0),
        limits=(0.0, 16.0, 0.0, 12.0),
        xs=np.arange(16.0),
        ground=np.full(16, 12.0),
        fground=np.full(16, 12.0),
        labels=[],
    )
    # A figure of its own, drawn by no window backend.
    # Drawn on Agg, as the packages draw: a threshold's words are set where they clear what
    # the panel has drawn, measured by the canvas's renderer.
    figure = Figure()
    FigureCanvasAgg(figure)
    axes = figure.add_subplot()
    chi_past = sections.draw_panel(axes, drawing, sec, "chi")  # ty: ignore[invalid-argument-type]
    charge_past = sections.draw_panel(axes, drawing, sec, "charge")  # ty: ignore[invalid-argument-type]
    chi, line_charge = drawn
    assert np.array_equal(chi, shown)
    assert np.array_equal(line_charge[:, :12], charge[:, :12])
    # Past the line's end electrodes the panel draws no colour; it hatches exactly those pixels,
    # and the susceptibility, which its model fills, is not hatched.
    assert np.isnan(line_charge[:, 12:]).all()
    (hatch,) = axes.patches
    centres = np.array([[x, z] for z in sec.fzs for x in sec.fxs])
    inside = hatch.get_path().contains_points(centres).reshape(charge.shape)
    assert np.array_equal(inside, np.isnan(charge))
    # Neither model ends above the panel's foot, so neither draws a base; only the chargeability
    # hatches, which its page's key then names.
    assert (chi_past.based, chi_past.hatched) == (False, False)
    assert (charge_past.based, charge_past.hatched) == (False, True)
    # The line's threshold (10 mV/V) lies among its values, so only the chargeability panel
    # contours it.
    assert charge_past.contour and not chi_past.contour
    # The chargeable contour shows only below the ground line, at 12 m.
    from matplotlib.transforms import TransformedPath

    (clip,) = [item.get_clip_path() for item in axes.collections if item.get_clip_path()]
    assert isinstance(clip, TransformedPath)
    outline = clip.get_fully_transformed_path()

    def below_ground(along: float, elevation: float) -> bool:
        x, y = axes.transData.transform((along, elevation))
        return bool(outline.contains_point((float(x), float(y))))

    assert below_ground(8.0, 11.9) and not below_ground(8.0, 12.1)
    # The hatch is cut at the same ground line.
    hatch_clip = hatch.get_clip_path()
    assert isinstance(hatch_clip, TransformedPath)
    hatch_outline = hatch_clip.get_fully_transformed_path()
    for elevation, inside_ground in ((11.9, True), (12.1, False)):
        x, y = axes.transData.transform((14.0, elevation))
        assert hatch_outline.contains_point((float(x), float(y))) == inside_ground


def test_a_chargeability_panel_names_only_the_threshold_marks_it_draws():
    """A drill section's chargeability bar names its line's chargeable threshold as the panel
    shows it: a dashed contour and mark where the line's values cross it inside the bar's range,
    and where it lies above every value drawn, that it does, with no contour or mark; on a
    section of two lines, the note beside the key says which line's threshold no value reaches,
    each threshold once in plain words."""

    from mining_pipeline.products.drill_package_sections import (
        chargeable_marks,
        threshold_note,
    )
    from mining_pipeline.products.ip_section_display import threshold_bar_words
    from mining_pipeline.products.section_panel import scale_between

    values = np.tile(np.linspace(2.0, 30.0, 16), (12, 1))

    def section(*thresholds):
        sources = [
            SimpleNamespace(
                line_id=f"L{index + 1}", chargeable=threshold,
                display={"charge_scale": scale_between("chargeability", "mV/V", 0.0, 30.0)},
            )
            for index, threshold in enumerate(thresholds)
        ]  # fmt: skip
        pick = np.arange(16) * len(thresholds) // 16
        return SimpleNamespace(
            fine={"chargeability_mv_v_display": values}, fine_pick=pick, ip_sources=sources,
            fxs=np.arange(16.0), fzs=np.arange(12.0), fground=np.full(16, 12.0),
            limits=(0.0, 16.0, 0.0, 12.0),
        )  # fmt: skip

    def words(sec):
        marks = {k: chargeable_marks(sec, k) for k in range(len(sec.ip_sources))}
        if len(marks) == 1:
            return marks, threshold_bar_words(sec.ip_sources[0].chargeable, marks[0])
        return marks, threshold_note(sec, marks)

    marks, said = words(section(10.0))
    assert marks[0].contour and marks[0].mark
    assert said == "dashed: chargeable threshold, 10.0"
    marks, said = words(section(40.0))
    assert not marks[0].contour and not marks[0].mark and marks[0].above
    assert said == "chargeable threshold 40.0, above every value drawn"
    # Each threshold is named once, with the lines it is drawn or not drawn on.
    marks, said = words(section(8.0, 40.0))
    assert marks[0].contour and not marks[1].contour
    assert said == (
        "Chargeable thresholds, each line's own in mV/V: dashed contour on L1 (8.0); above "
        "every value drawn on L2 (40.0); each one inside the colour bar's range is marked on it "
        "with a dash."
    )
    # L1 draws 2 to 15 mV/V and L2 17 to 30, so one threshold of 10 crosses L1's values alone.
    marks, said = words(section(10.0, 10.0))
    assert said == (
        "Chargeable thresholds, each line's own in mV/V: dashed contour on L1 (10.0); below "
        "every value drawn on L2 (10.0); each one inside the colour bar's range is marked on it "
        "with a dash."
    )


def test_the_package_reads_susceptibility_from_the_finest_containing_cell(tmp_path):
    """The susceptibility and its DOI index each pixel reads are the containing cells' own
    values, as the drill calculation reads them, and the finest cell read sets the magnetic
    DOI's median."""

    import pyvista as pv

    from mining_pipeline.products.drill_package_sections import section_magnetics

    grid = pv.ImageData(dimensions=(3, 2, 2), spacing=(10.0, 10.0, 10.0), origin=(0, 0, 900))
    grid.cell_data["susceptibility_si"] = [0.01, 0.05]
    grid.cell_data["sensitivity_doi_index"] = [0.1, 0.3]
    path = tmp_path / "model.vtu"
    grid.cast_to_unstructured_grid().save(path)
    drawing = SimpleNamespace(scene=SimpleNamespace(mag_paths=[path]), mag_core_m=np.inf)
    points = np.array([[9.9, 5.0, 905.0], [10.1, 5.0, 905.0], [50.0, 5.0, 905.0]])
    out = section_magnetics(drawing, {"section": points})  # ty: ignore[invalid-argument-type]
    chi, doi = out["section"]["chi"], out["section"]["doi"]
    assert chi[:2].tolist() == [0.01, 0.05] and np.isnan(chi[2])
    assert doi[:2].tolist() == [0.1, 0.3]
    assert drawing.mag_core_m == pytest.approx(10.0)


def test_the_susceptibility_is_drawn_through_each_cut_cell_s_centre_and_linear_between(tmp_path):
    """A section through a 3-D magnetic model draws the susceptibility interpolated in three
    dimensions between the centres of the model's cells: at a cell's centre the cell's own
    value, between centres trilinear, past the outermost centres carried on by the edge cells'
    tents. The cells under each pixel, which the stretch and DOI read, and the drill
    calculation's own reading of the model are unchanged."""

    import pyvista as pv

    from mining_pipeline.core.drilling.package_models import sample_magnetics
    from mining_pipeline.products.drill_package_sections import (
        DISPLAY_STEP_M,
        Section,
        section_magnetics,
    )

    # Four 25 m cells along easting by three up, from 900 to 975 m; the section runs along
    # easting through the cells' centres at northing 12.5 m.
    grid = pv.ImageData(dimensions=(5, 2, 4), spacing=(25.0,) * 3, origin=(0.0, 0.0, 900.0))
    centres = np.asarray(grid.cell_centers().points)
    grid.cell_data["susceptibility_si"] = 0.001 * centres[:, 0] + 0.0001 * (centres[:, 2] - 900)
    grid.cell_data["sensitivity_doi_index"] = np.full(grid.n_cells, 0.1)
    path = tmp_path / "model.vtu"
    grid.cast_to_unstructured_grid().save(path)
    fxs = np.arange(1.25, 100.0, DISPLAY_STEP_M)
    fzs = np.arange(901.25, 975.0, DISPLAY_STEP_M)
    FX, FZ = np.meshgrid(fxs, fzs)
    fair = np.zeros(FX.shape, bool)
    points = np.c_[FX.ravel(), np.full(FX.size, 12.5), FZ.ravel()]
    settings = SimpleNamespace(doi_surface="deepest")
    drawing = SimpleNamespace(
        scene=SimpleNamespace(mag_paths=[path], mag_doi_level=0.4, settings=settings),
        mag_core_m=np.inf,
    )
    sampled = section_magnetics(drawing, {"s": points})["s"]  # ty: ignore[invalid-argument-type]
    sec = SimpleNamespace(
        D=drawing, fxs=fxs, fzs=fzs, fair=fair, fground=np.full(len(fxs), 975.0), fine={},
        mag_points=points,
    )  # fmt: skip
    Section.take_magnetics(sec, {"chi": sampled})  # ty: ignore[invalid-argument-type]
    shown, cells = sec.fine["chi_display"], sec.fine["chi"]

    def chi(x, z):
        return 0.001 * x + 0.0001 * (z - 900.0)

    def at(frame, x, z):
        return frame[int(np.argmin(abs(fzs - z))), int(np.argmin(abs(fxs - x)))]

    # The pixels nearest the cut cells' centres (12.5 m along, 912.5 m and so on) lie 1.25 m
    # off them; between centres the drawing is the plane through them, here exact.
    for x in (13.75, 36.25, 61.25):
        for z in (913.75, 936.25, 961.25):
            assert at(shown, x, z) == pytest.approx(chi(x, z))
    # Past the first and last centres along (12.5 and 87.5 m), and above the top centres (962.5
    # m), only the edge cells' tents stand, so each pixel is drawn as the field is at the edge
    # centres beside it: carried on to the model's edge, not a block of the cell's value.
    assert at(shown, 1.25, 936.25) == pytest.approx(chi(12.5, 936.25))
    assert at(shown, 98.75, 913.75) == pytest.approx(chi(87.5, 913.75))
    assert at(shown, 36.25, 973.75) == pytest.approx(chi(36.25, 962.5))
    assert np.nanmin(shown) >= np.nanmin(cells) and np.nanmax(shown) <= np.nanmax(cells)
    # The cells under each pixel are the containing cells', as the calculation reads them.
    assert set(np.round(np.unique(cells), 9)) == set(
        np.round(grid.cell_data["susceptibility_si"], 9)
    )
    calculation = sample_magnetics([path], {"s": points})["s"]
    assert set(calculation) == {"chi", "doi", "size", "model", "per_model"}
    assert np.array_equal(calculation["chi"], sampled["chi"])
    assert np.array_equal(calculation["doi"], sampled["doi"])


def test_the_susceptibility_is_drawn_up_to_the_ground_over_the_model_s_top(tmp_path):
    """Where the package's ground stands above a magnetic model's top cells, each column's
    drawing at its top is carried up to the ground, and nothing is drawn above it."""

    import pyvista as pv

    from mining_pipeline.products.drill_package_sections import (
        DISPLAY_STEP_M,
        Section,
        section_magnetics,
    )

    # Four 25 m cells along easting by three up, from 900 to 975 m, under ground at 985 m.
    grid = pv.ImageData(dimensions=(5, 2, 4), spacing=(25.0,) * 3, origin=(0.0, 0.0, 900.0))
    centres = np.asarray(grid.cell_centers().points)
    grid.cell_data["susceptibility_si"] = 0.001 * centres[:, 0] + 0.0001 * (centres[:, 2] - 900)
    grid.cell_data["sensitivity_doi_index"] = np.full(grid.n_cells, 0.1)
    path = tmp_path / "model.vtu"
    grid.cast_to_unstructured_grid().save(path)
    fxs = np.arange(1.25, 100.0, DISPLAY_STEP_M)
    fzs = np.arange(901.25, 995.0, DISPLAY_STEP_M)
    FX, FZ = np.meshgrid(fxs, fzs)
    fground = np.full(len(fxs), 985.0)
    fair = fground[None, :] < FZ
    points = np.c_[FX[~fair], np.full(int((~fair).sum()), 12.5), FZ[~fair]]
    settings = SimpleNamespace(doi_surface="deepest")
    drawing = SimpleNamespace(
        scene=SimpleNamespace(mag_paths=[path], mag_doi_level=0.4, settings=settings),
        mag_core_m=np.inf,
    )
    sampled = section_magnetics(drawing, {"s": points})["s"]  # ty: ignore[invalid-argument-type]
    sec = SimpleNamespace(
        D=drawing, fxs=fxs, fzs=fzs, fair=fair, fground=fground, fine={}, mag_points=points,
    )  # fmt: skip
    Section.take_magnetics(sec, {"chi": sampled})  # ty: ignore[invalid-argument-type]
    shown = sec.fine["chi_display"]
    gap = (fzs > 975.0) & (fzs <= 985.0)
    assert gap.any()
    for column, x in enumerate(fxs):
        # Level with the top cells' centres (962.5 m), linear between them along.
        top = 0.001 * np.clip(x, 12.5, 87.5) + 0.0001 * 62.5
        assert shown[gap, column] == pytest.approx(np.full(gap.sum(), top))
        assert np.isnan(shown[fzs > 985.0, column]).all()
        assert np.isfinite(shown[fzs <= 985.0, column]).all()
    assert np.isnan(sec.fine["chi"][gap]).all()


def test_the_package_settings_hold_no_display_smoothing():
    """The geophysics is drawn cell for cell: a specification still asking for display
    smoothing is refused by name."""

    from pydantic import ValidationError

    base = {"area": "Area", "declination_date": "2026-11-17"}
    PackageSettings(**base)  # ty: ignore[invalid-argument-type]
    for setting in ("mag_smooth_m", "ip_smooth_m"):
        with pytest.raises(ValidationError, match=setting):
            PackageSettings(**base, **{setting: 12.5})  # ty: ignore[invalid-argument-type]
    # Nor does it fade below the depth of investigation: every panel is drawn in full colour
    # with its DOI as a line, as the IP package draws its sections.
    for setting in ("doi_fade_floor", "doi_fade_band"):
        with pytest.raises(ValidationError, match=setting):
            PackageSettings(**base, **{setting: 0.5})  # ty: ignore[invalid-argument-type]


def test_a_plan_amount_in_the_search_s_units_carries_its_standard_error():
    from mining_pipeline.products.drill_package_contingent import _plan_amount

    assert _plan_amount(-0.194, "utility", 0.127) == "-0.19 ± 0.13"
    assert _plan_amount(1.696, "utility") == "1.70"
    assert _plan_amount(float("nan"), "utility", 0.1) == "-"


def test_a_hole_the_contingent_plan_names_is_drawn_whatever_its_hole_value(tmp_path):
    spec, run = _synthetic_run(tmp_path)
    classes = {"D-0001": "resource", "D-0002": "not worth drilling", "D-0003": "exploration"}
    values = _hole_values(tmp_path / "values", classes)
    common = {
        "unit": "utility",
        "logged_classes": "volcanic 0-200 m",
        "logged_mineralised": "",
        "result_probability": 0.5,
        "target_met_after": 0.5,
        "hole_value": 1.0,
        "plan_value_given_result": 2.0,
    }
    pd.DataFrame(
        [
            {**common, "step": 1, "branch": "1", "hole": "D-0001"},
            {**common, "step": 2, "branch": "1/R1", "hole": "D-0002"},
            {**common, "step": 2, "branch": "1/R2", "hole": "stop"},
        ]
    ).to_csv(run / "06_designs" / "Adaptive_Programme.csv", index=False)
    settings = PackageSettings(area="Test", declination_date="2026-10-28", economics_filter=True)
    scene = load_scene(
        spec, run, settings, tmp_path / "cache", hole_values=pd.read_csv(values / "Hole_Values.csv")
    )
    drawn = {d["design_id"]: d for d in scene.designs}
    # With the economics filter, D-0002 is not worth drilling by its value, but the plan may
    # drill it, so it is drawn, in the run's order, with no class or value.
    assert list(drawn) == ["D-0001", "D-0002", "D-0003"]
    assert isinstance(drawn["D-0001"]["row"].get("value"), dict)
    assert not isinstance(drawn["D-0002"]["row"].get("value"), dict)
    # The whole package draws it, its design-table class saying only that the plan names it.
    out = tmp_path / "package"
    execute(
        spec,
        run,
        out,
        area="Test",
        declination_date="2026-10-28",
        dpi=30,
        value_run=values,
        economics_filter=True,
    )
    table = pd.read_csv(out / "package" / "tables" / "Test_Design_Table.csv")
    assert list(table.design_id) == ["D-0001", "D-0002", "D-0003"]
    assert table.hole_class.isna().tolist() == [False, True, False]
    # The option no plan names is a row of the table but has no section page of its own.
    facts = json.loads(
        (out / "package" / "Test_Drill_Design_Package_Facts.json").read_text(encoding="utf-8")
    )
    sections = [page for page in facts["pages"] if "_Section_" in page and "_Long_" not in page]
    assert sections and not [page for page in sections if "D-0003" in page]
    assert len(sections) == 2


def test_long_sections_are_drawn_only_along_lines_a_drawn_hole_lies_by(monkeypatch):
    from mining_pipeline.core.drilling.package_models import StraightPlane
    from mining_pipeline.products import drill_package_long as sections

    monkeypatch.setattr(
        sections,
        "Section",
        lambda D, name, plane, xs, zs, limits, ip_only=None: SimpleNamespace(
            name=name, ip_only=ip_only
        ),
    )

    def line(easting: float) -> StraightPlane:
        plane = StraightPlane(easting, 0.0, 0.0)
        plane.s = np.array([0.0, 1000.0])  # ty: ignore[unresolved-attribute]
        return plane

    hole = {"e": np.full(5, 540.0), "n": np.linspace(400.0, 450.0, 5)}
    scene = SimpleNamespace(
        ip_lines=[
            SimpleNamespace(line=line(500.0), line_id="L-near"),
            SimpleNamespace(line=line(2000.0), line_id="L-far"),
        ],
        volumes=[],
        settings=SimpleNamespace(long_window_m=100.0),
        designs=[hole],
        ground=lambda e, n: np.full(np.shape(e), 1000.0),
        joint_models=[],
        mag_paths=[],
    )
    # The hole passes 40 m off the near line: only that line's long section is drawn.
    drawn = sections.long_sections(SimpleNamespace(scene=scene))  # ty: ignore[invalid-argument-type]
    assert [item.name for item in drawn] == ["L-near"]
    # A hole no line comes within the window of still has the IP evidence nearest it drawn.
    hole["e"] = np.full(5, 900.0)
    drawn = sections.long_sections(SimpleNamespace(scene=scene))  # ty: ignore[invalid-argument-type]
    assert [item.name for item in drawn] == ["L-near"]
    # An evidence package, of no hole, draws every line.
    scene.designs = []
    drawn = sections.long_sections(SimpleNamespace(scene=scene))  # ty: ignore[invalid-argument-type]
    assert [item.name for item in drawn] == ["L-near", "L-far"]
    # Each line's long section draws that line's model alone, never a crossing line's inside
    # its hatched ground past its ends.
    assert [item.sec.ip_only for item in drawn] == [0, 1]  # ty: ignore[unresolved-attribute]


def test_a_design_table_counts_more_than_three_alternatives_rather_than_naming_them():
    from mining_pipeline.products.drill_package_value import class_cell

    row = {
        "design_id": "D-0001",
        "hole_class": "exploration",
        "target_tested": "",
        "value_of_information_usd": 1.2e7,
        "hole_cost_usd": 5.5e4,
        "value_alternatives": "; ".join(f"D-{k:04d}" for k in range(2, 8)),
    }
    cell = class_cell(SimpleNamespace(), row)  # ty: ignore[invalid-argument-type]
    assert "alternatives: 6 other drawn holes of the same target" in cell
    assert "D-0002" not in cell
    row["value_alternatives"] = "D-0002; D-0003"
    assert "alternatives D-0002, D-0003" in class_cell(SimpleNamespace(), row)  # ty: ignore[invalid-argument-type]


def _exploration_holes(run) -> None:
    """The synthetic run as one that found no target a hole can reach and no near miss, so it
    proposes its best exploration hole and two options behind it, with the surveys it valued
    (which the package does not present)."""

    from tests.helpers.proposed import with_surveys

    _no_hole(run)
    designs = run / "06_designs"
    extra = {"tier": "best exploration", "region_id": "EX01", "hit_fraction": 0.0,
             "deviated_hit_fraction": 0.0, "expected_target_m": 0.0, "aim_measure": "mean belief",
             "path_aim_peak": 0.28, "aim_m": 9.0, "ground_from_m": 60.0,
             "ground_to_m": 150.0}  # fmt: skip
    for key in ("entry", "exit", "target"):
        extra.update({f"{key}_m_p{q}": np.nan for q in (10, 50, 90)})
    rows = [
        _design("EX01-0004", "AR-EX01", 600150.0, 5400250.0, 90.0, rank=1, **extra, stage="BEST"),
        _design(
            "EX01-0009", "AR-EX02", 600250.0, 5400150.0, 0.0, rank=2, **extra, stage="ALTERNATIVE"
        ),
        _design(
            "EX01-0002", "AR-EX03", 600350.0, 5400350.0, 180.0, rank=3, **extra,
            stage="ALTERNATIVE",
        ),
    ]  # fmt: skip
    pd.DataFrame(rows).to_csv(designs / "Drill_Programme.csv", index=False)
    pd.DataFrame(rows).assign(pareto_optimal=True, utility_median=np.nan).to_csv(
        designs / "Design_Options.csv", index=False
    )
    pd.concat([_log(f"AR-EX0{k}").assign(target_fraction=0.0) for k in (1, 2, 3)]).to_csv(
        designs / "Predicted_Logs.csv", index=False
    )
    pd.DataFrame(
        [{"region_id": "EX01", "tier": "best exploration", "ground_status": "closest to a target",
          "cells": 12, "deep_cells": 12, "aim_measure": "mean belief", "aim_peak": 0.28,
          "aim_floor": 0.19, "persistence_max": 0.0, "centroid_easting": 600250.0,
          "centroid_northing": 5400250.0, "centroid_elevation_m": 900.0, "depth_top_m": 60.0,
          "depth_bottom_m": 140.0, "status": "searched", "holes": "AR-EX01; AR-EX02; AR-EX03"},
         {"region_id": "NM01", "tier": "near miss", "ground_status": "near miss", "cells": 2,
          "deep_cells": 0, "persistence_max": 0.23, "status": "too shallow",
          "reason": "0 of its 2 cells lie at or below the minimum target depth of 30 m"}]
    ).to_csv(designs / "Hole_Tier_Grounds.csv", index=False)  # fmt: skip
    summary = json.loads((designs / "Designs_Summary.json").read_text(encoding="utf-8"))
    summary["hole_tiers"] = {
        "tier": "best exploration",
        "holes": ["AR-EX01", "AR-EX02", "AR-EX03"],
        "aim": {"aim_measure": "mean belief", "background": 0.1},
        "method": "Where the target volumes give no hole, the run proposes holes in the next tier.",
    }
    (designs / "Designs_Summary.json").write_text(json.dumps(summary), encoding="utf-8")
    with_surveys(run, 600250.0, 5400250.0)


def test_a_best_exploration_hole_is_drawn_as_no_target_and_no_survey_is_presented(tmp_path):
    import geopandas as gpd

    from mining_pipeline.products.drill_package import design_lines, summary_lines

    spec, run = _synthetic_run(tmp_path)
    _exploration_holes(run)
    out = tmp_path / "package"
    result = execute(spec, run, out, area="Test Area", declination_date="2026-10-28", dpi=30)
    assert result["designs"] == ["AR-EX01", "AR-EX02", "AR-EX03"]
    package = out / "package"
    facts = json.loads(
        (package / "Test_Area_Drill_Design_Package_Facts.json").read_text(encoding="utf-8")
    )
    # Every drawn hole carries its tier; the package says why no target hole was designed.
    assert {d["tier"] for d in facts["designs"]} == {"best exploration"}
    assert facts["hole_tiers"]["tier"] == "best exploration"
    assert facts["no_hole"]["statement"].startswith("No target hole was designed because")
    assert facts["no_hole"]["designed"] is False
    assert facts["no_hole"]["proposed"] == ["AR-EX01", "AR-EX02", "AR-EX03"]
    pages = facts["pages"]
    # The summary says why no target hole was designed; each hole's design is one page, and how
    # the values along every hole are read is said once, in the Methods.
    assert pages[:4] == [
        "Test_Area_Summary_1.png",
        "Test_Area_Design_AR-EX01.png",
        "Test_Area_Design_AR-EX02.png",
        "Test_Area_Design_AR-EX03.png",
    ]
    assert (
        sum(
            "sampled every 2.5 m (the Test_Area_Design_Along_Hole.csv table): chargeability and "
            "resistivity from the nearest IP section within" in statement
            for statement in facts["methods"]
        )
        == 1
    )
    table = pd.read_csv(package / "tables" / "Test_Area_Design_Table.csv")
    programme = table[table.drill_hole_id.notna()]
    assert list(programme.status) == [
        "best exploration hole (NOT A TARGET)",
        "exploration option 2 (NOT A TARGET)",
        "exploration option 3 (NOT A TARGET)",
    ]
    assert set(table.tier) == {"best exploration"}
    assert list(programme.ground_from_m) == [60.0] * 3
    # No survey is presented: no page, table or fact, though the run valued them (the planned
    # holes' 10 m downhole survey stays).
    assert not any("Survey" in page for page in pages)
    assert not list((package / "tables").glob("*Survey_Options*")) and "surveys" not in facts
    collars = gpd.read_file(package / "Test_Area_Drill_Design_Package.gpkg", layer="collars")
    assert set(collars.tier) == {"best exploration"}
    scene = load_scene(
        spec, run, PackageSettings(area="Test Area", declination_date="2026-10-28"),
        tmp_path / "cache",
    )  # fmt: skip
    lines = [" ".join(line.split()) for line in summary_lines(scene)]
    assert "BEST EXPLORATION HOLE AND THE OPTIONS BEHIND IT - NOT TARGETS" in lines
    assert "WHY NO TARGET HOLE WAS DESIGNED" in lines
    assert any(
        line.startswith("Near misses that gave no hole: NM01 (near miss, persistence up to 0.23)")
        for line in lines
    )
    assert "PROGRAMME HOLES: BEST EXPLORATION HOLES - NOT TARGETS" in lines
    assert not any("SURVEY" in line for line in lines)
    # Each programme hole is one line of the summary: what it is aimed at and its chance; its
    # collar and path are its design page's.
    programme = lines.index("PROGRAMME HOLES: BEST EXPLORATION HOLES - NOT TARGETS")
    assert lines[programme + 1 : programme + 4] == [
        "AR-EX01 (best exploration hole): aimed at EX01, the ground closest to being a target; "
        "chance of meeting target 0.00.",
        "AR-EX02 (best exploration option 2): aimed at EX01, the ground closest to being a "
        "target; chance of meeting target 0.00.",
        "AR-EX03 (best exploration option 3): aimed at EX01, the ground closest to being a "
        "target; chance of meeting target 0.00.",
    ]
    assert not any("collar E" in line for line in lines)
    first = scene.designs[0]
    assert first["label"] == "AR-EX01 (best exploration hole, NOT A TARGET)"
    assert first["purpose"].startswith(
        "No target volume, near miss or deposit-hypothesis body gave a hole, so it is"
    )
    assert first["intervals"][0]["kind"] == "aimed ground"
    assert first["intervals"][0]["statement"] == "the ground it is aimed at, EX01"
    # The design page says once that the hole is no target, in its label, and in place of an
    # interval table of dashes it says in one line that no model makes a target along it.
    page = [first["label"], *design_lines(scene, first)]
    text = " ".join(" ".join(page).split())
    assert text.upper().count("NOT A TARGET") == 1
    assert not any(line.startswith(("TIER", "  entry, along the hole")) for line in page)
    (interval,) = [line for line in page if line.startswith("PREDICTED TARGET INTERVAL")]
    assert interval.startswith(
        "PREDICTED TARGET INTERVAL: none - no plausible model makes a target along the hole "
        "(chance of meeting target 0.00); "
    )
    # What logging it would tell is said in plain words, its number beside them.
    import re

    assert re.search(
        r"0\.00\); expected to (tell nothing about the competing interpretations "
        r"\(information gain [0-9.]+ nats\)|give [0-9.]+ nats of information about the "
        r"competing interpretations)",
        text,
    )
    assert "Values along the hole" not in text and "Design_Along_Hole" not in text
    assert "from 60 to 150 m along the hole" not in text and "60.0- 150.0 m" in text
    # So does the text beside its section, which no longer runs off its block.
    from mining_pipeline.products.drill_package_hole_section import section_text

    beside = section_text(first)
    assert (
        "PREDICTED TARGET INTERVAL: none - no plausible model makes a target along the hole"
        in " ".join(" ".join(beside).split())
    )
    assert not any(line.lstrip().startswith(("entry along", "hit fraction")) for line in beside)
    assert max(len(line) for line in beside) <= 70
    from mining_pipeline.core.drilling.package_trenches import drill_view
    from mining_pipeline.products.drill_package_plan import plan_figure
    from mining_pipeline.products.drill_package_sections import prepare_drawing

    figure = plan_figure(prepare_drawing(drill_view(scene)))
    try:
        keys = [text.get_text() for legend in figure.legends for text in legend.get_texts()]
        assert any(key.startswith("AR-EX01 (best exploration, NOT A TARGET)") for key in keys)
        assert not any("(programme)" in key for key in keys)
    finally:
        import matplotlib.pyplot as plt

        plt.close(figure)


def test_a_design_page_holds_every_line_on_one_page():
    """A hole's design stands on one page (the owner's decision of 3 December 2026): lines beyond
    what a page holds at the design font are drawn smaller rather than run on to another page."""

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from mining_pipeline.products.package_pages import fitted_text_page

    short = fitted_text_page("T", ["x"] * 40, size=6.8)
    long = fitted_text_page("T", ["x"] * 116, size=6.8)
    try:
        assert short.texts[1].get_fontsize() == 6.8
        assert long.texts[1].get_fontsize() == pytest.approx(3.4)
        assert long.texts[1].get_text().count("\n") == 115
    finally:
        plt.close(short)
        plt.close(long)


def test_a_near_miss_hole_is_labelled_with_its_tier_and_a_target_hole_with_none(tmp_path):
    from mining_pipeline.products.drill_package import design_lines

    spec, run = _synthetic_run(tmp_path)
    settings = PackageSettings(area="Test Area", declination_date="2026-10-28")
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    # A run made before the tiers designed target holes only, and says nothing more of them.
    assert {d["tier"] for d in scene.designs} == {"target"}
    target = scene.designs[0]
    assert "NOT A TARGET" not in " ".join([target["label"], *design_lines(scene, target)])
    designs = run / "06_designs"
    programme = pd.read_csv(designs / "Drill_Programme.csv").head(1)
    programme.assign(
        tier="near miss", drill_hole_id="AR-NM01", region_id="NM01", stage="NEAR MISS",
        hit_fraction=0.18, deviated_hit_fraction=0.15, ground_from_m=80.0, ground_to_m=130.0,
    ).to_csv(designs / "Drill_Programme.csv", index=False)  # fmt: skip
    _log("AR-NM01").to_csv(designs / "Predicted_Logs.csv", index=False)
    scene = load_scene(spec, run, settings, tmp_path / "cache_near")
    near = scene.designs[0]
    assert near["tier"] == "near miss"
    assert near["label"] == "AR-NM01 (near-miss hole 1, NOT A TARGET)"
    assert near["purpose"].startswith("Tests near miss NM01, ground whose persistence came near")
    # A hole some plausible models make a target along keeps its interval table.
    text = "\n".join(design_lines(scene, near))
    assert "PREDICTED TARGET INTERVAL           p10      p50      p90" in text
    assert "with drilling deviation: hit fraction 0.150" in text
    assert "NOT A TARGET" not in text


def test_near_miss_holes_beside_target_holes_are_named_after_them_as_no_target(tmp_path):
    """A run of target holes with a near-miss hole beside them (the owner's decision of 24
    November 2026): the summary heads its programme as both, says what the near-miss hole is
    and its chance of meeting target, and asks no reader why no target hole was designed."""

    from mining_pipeline.core.drilling.package_tiers import BESIDE_PROGRAMME, chance
    from mining_pipeline.products.drill_package import design_rows, summary_lines

    spec, run = _synthetic_run(tmp_path)
    designs = run / "06_designs"
    programme = pd.read_csv(designs / "Drill_Programme.csv").assign(tier="target")
    near = _design("NM01-0004", "AR-NM01", 600350.0, 5400350.0, 180.0, rank=3, hit=0.18)
    near.update(tier="near miss", region_id="NM01", stage="NEAR MISS",
                deviated_hit_fraction=0.15, ground_from_m=80.0, ground_to_m=130.0)  # fmt: skip
    pd.concat([programme, pd.DataFrame([near])], ignore_index=True).to_csv(
        designs / "Drill_Programme.csv", index=False
    )
    logs = pd.read_csv(designs / "Predicted_Logs.csv")
    pd.concat([logs, _log("AR-NM01")]).to_csv(designs / "Predicted_Logs.csv", index=False)
    settings = PackageSettings(area="Test Area", declination_date="2026-10-28")
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    tiers = {d["name"]: d["tier"] for d in scene.designs if d["programme"]}
    assert tiers == {"AR-01": "target", "AR-02": "target", "AR-NM01": "near miss"}
    lines = [" ".join(line.split()) for line in summary_lines(scene)]
    assert BESIDE_PROGRAMME in lines
    assert "NEAR-MISS HOLES BESIDE THE TARGET HOLES - NOT TARGETS" in lines
    assert "WHY NO TARGET HOLE WAS DESIGNED" not in lines
    # Every programme hole is one line: the target holes with their target volume and where
    # they meet it, the near-miss hole with its near miss, each with its chance.
    programme = lines.index(BESIDE_PROGRAMME)
    held = " ".join(lines[programme + 1 : lines.index("", programme)])
    first = scene.designs[0]
    assert held.startswith(
        "AR-01 (programme hole 1): aimed at target volume "
        f"{first['volume']['name']} ({first['region_id']}), p50 entry {first['entry'][1]:.0f} m"
    )
    assert f"chance of meeting target {chance(first['row']):.2f}. AR-02 (" in held
    assert held.endswith(
        "AR-NM01 (near-miss hole 1): aimed at near miss NM01; chance of meeting target 0.15."
    )
    assert "collar E" not in held
    # It is numbered within its tier, though two target holes are drilled before it; its place
    # in the whole programme is its row in the design table, which lists the programme in
    # drilling order.
    beside = next(d for d in scene.designs if d["name"] == "AR-NM01")
    assert beside["label"].startswith("AR-NM01 (near-miss hole 1, NOT A TARGET")
    table, _, _ = design_rows(scene)
    assert list(table.drill_hole_id[table.drill_hole_id != ""]) == ["AR-01", "AR-02", "AR-NM01"]
    row = table.set_index("drill_hole_id").loc["AR-NM01"]
    assert row["status"] == "near-miss hole 1 (NOT A TARGET)"


#: The deposit-body tier's record as the run writes it into ``Designs_Summary.json``.
BODY_RECORD = {
    "hypotheses_run": "nkh-deposit-hypotheses-test",
    "area": "Altan Jim",
    "rule": "Through each deposit-hypothesis body that glows, one hole.",
    "holes": ["AR-DB01"],
    "tested_by_other_holes": {"nkh-ip-3d-test IP3D-03": "AR-DB01"},
    "not_drilled": {"nkh-ip-3d-test IP3D-04": "no feasible collar: no collar and path fits"},
}


def _body_hole(rank: int) -> dict:
    """A deposit-body hole through IP3D-01, the brightest body of Altan Jim, as the run writes it."""

    hole = _design("DB01-0001", "AR-DB01", 600350.0, 5400350.0, 180.0, rank=rank, hit=0.0)
    hole.update(
        tier="deposit body", region_id="DB01", stage="DEPOSIT BODY", deviated_hit_fraction=0.0,
        ground_from_m=40.0, ground_to_m=160.0, body_target="nkh-ip-3d-test IP3D-01",
        body_id="IP3D-01", body_area="Altan Jim", body_rank=1, body_ranked=5,
        body_model="polymetallic_vein", body_model_label="Polymetallic Ag-Pb-Zn(-Cu) vein",
        body_support_ratio=47.0, body_band="strong", body_m=120.0, body_from_m=40.0,
        body_to_m=160.0, body_crossing_share=0.95, extension_depth_m=320.0,
        bodies_crossed=json.dumps([{"target": "nkh-ip-3d-test IP3D-03", "body": "IP3D-03",
                                    "model": "Cu skarn", "band": "positive", "from_m": 170.0,
                                    "to_m": 190.0}]),
    )  # fmt: skip
    for key in ("entry", "exit", "target"):
        hole.update({f"{key}_m_p{q}": np.nan for q in (10, 50, 90)})
    return hole


def _with_body_hole(run, rank: int) -> None:
    designs = run / "06_designs"
    programme = pd.read_csv(designs / "Drill_Programme.csv")
    pd.concat([programme, pd.DataFrame([_body_hole(rank)])], ignore_index=True).to_csv(
        designs / "Drill_Programme.csv", index=False
    )
    logs = pd.read_csv(designs / "Predicted_Logs.csv")
    pd.concat([logs, _log("AR-DB01").assign(target_fraction=0.0)]).to_csv(
        designs / "Predicted_Logs.csv", index=False
    )
    summary = json.loads((designs / "Designs_Summary.json").read_text(encoding="utf-8"))
    summary["hole_tiers"] = {**summary.get("hole_tiers", {}), "deposit_bodies": BODY_RECORD}
    (designs / "Designs_Summary.json").write_text(json.dumps(summary), encoding="utf-8")


def test_a_deposit_body_hole_is_named_by_its_body_s_evidence(tmp_path):
    """A deposit-body hole beside the target holes (the owner's request of 30 November 2026):
    named wherever it is named by its body's own evidence, the body, its leading deposit model,
    that model's support ratio and band, never by a nought chance of meeting a target it is not
    aimed at (the owner's decision of 7 December 2026); its purpose gives the body's rank in its
    area and where the hole runs through it, and the summary heads the programme as both."""

    from mining_pipeline.products.drill_package import design_lines, design_rows, summary_lines

    spec, run = _synthetic_run(tmp_path)
    designs = run / "06_designs"
    pd.read_csv(designs / "Drill_Programme.csv").assign(tier="target").to_csv(
        designs / "Drill_Programme.csv", index=False
    )
    if not (designs / "Designs_Summary.json").is_file():
        (designs / "Designs_Summary.json").write_text("{}", encoding="utf-8")
    _with_body_hole(run, 3)
    settings = PackageSettings(area="Test Area", declination_date="2026-10-28")
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    body = next(d for d in scene.designs if d["name"] == "AR-DB01")
    assert body["tier"] == "deposit body"
    evidence = "IP3D-01 (Polymetallic Ag-Pb-Zn(-Cu) vein, support ratio 47, strong)"
    assert body["label"] == f"AR-DB01, deposit-body hole through {evidence}"
    assert body["purpose"].startswith(
        "Tests the deposit-hypothesis body IP3D-01, rank 1 of 5 in Altan Jim by its leading "
        "deposit model's weighted support ratio against barren ground, which glows in the 3-D view"
    )
    assert "runs 120 m through the body's own cells, entering at 40 m" in body["purpose"]
    assert "it also crosses IP3D-03 (Cu skarn, positive) 170-190 m" in body["purpose"]
    assert "0.95 of its plausible deviated paths" in body["purpose"]
    assert body["intervals"][0]["kind"] == "deposit body"
    assert body["intervals"][0]["statement"] == "the body it is aimed at, IP3D-01 (DB01)"
    assert body["intervals"][0]["values"] == "support ratio 47 against barren ground"
    # Its design page names the body's evidence once, in its label, and its rank once, in its
    # purpose (the owner's decision of 3 December 2026), and never heads it as no target.
    page = " ".join(" ".join([body["label"], *design_lines(scene, body)]).split())
    assert "NOT A TARGET" not in page.upper()
    assert page.count("rank 1 of 5") == 1 and page.count("Polymetallic") == 1
    assert "PREDICTED TARGET INTERVAL: none - no plausible model makes a target" in page
    # With no realisation's target on its path, its log tells apart the rock classes it crosses
    # (the review of 9 December 2026).
    assert "what its log tells apart is the rock classes it would cross" in page
    # What it should cut opens with what the body's deposit model expects inside the body, from
    # the deposit catalogue, and the minerals the table gives are the model's.
    expected = body["expect"][0]
    assert expected.startswith(
        "In the body (40-160 m along the hole, 35-139 m vertical), its deposit model expects "
        "silver in galena and sulphosalts (Ag), galena (Pb), sphalerite (Zn), chalcopyrite (Cu)"
    )
    assert "IP response the model expects:" in expected and "Polymetallic" not in expected
    assert body["minerals_short"].startswith("silver in galena and sulphosalts (Ag), galena (Pb)")
    # With no declared plane of the mineralisation, no attitude constrains its azimuth.
    assert "No measured attitude of the mineralisation constrains its azimuth" in body["purpose"]
    # Its collar meets every limit and the field team has not approved it: a candidate.
    assert "Field status: candidate" in page
    # It stops short of the ground's bounding sphere, so the rest is offered as a contingent
    # extension with the rule for drilling on (the review of 9 December 2026).
    assert (
        "Contingent extension: on to 320 m (+120 m), past the whole ground around the body, "
        "where the core at the planned end is still mineralised or altered; the planned length "
        "stops 30 m past the body's exit" in page
    )
    lines = [" ".join(line.split()) for line in summary_lines(scene)]
    assert (
        "PROGRAMME HOLES: TARGET HOLES, THEN DEPOSIT-BODY HOLES BESIDE THEM - EACH DEPOSIT-BODY "
        "HOLE TESTS A DEPOSIT-HYPOTHESIS BODY" in lines
    )
    assert "DEPOSIT-BODY HOLES - EACH TESTS A DEPOSIT-HYPOTHESIS BODY" in lines
    # The summary names the body by its evidence in the hole's one line, with how far the hole
    # runs through it and no chance of meeting target; the design page describes it.
    text = " ".join(lines)
    line = (
        f"AR-DB01, deposit-body hole through {evidence}: its planned path runs 120 m through the "
        "body's own cells."
    )
    assert line in text
    assert "rank 1 of 5" not in text
    assert "IP3D-03 (tested by AR-DB01); IP3D-04 (no feasible collar" in text
    assert "WHY NO TARGET HOLE WAS DESIGNED" not in lines
    table, _, _ = design_rows(scene)
    row = table.set_index("drill_hole_id").loc["AR-DB01"]
    assert row["status"] == f"deposit-body hole 1 through {evidence}"
    assert row["body_id"] == "IP3D-01"
    # Its chance of meeting target stays in the table's column; its chance of crossing what it
    # is aimed at is its share of deviated paths through the body, not that nought.
    assert row["hit_fraction"] == 0.0
    assert row["crossing_chance"] == 0.95 and row["extension_depth_m"] == 320.0
    assert row["field_status"] == "candidate"


def test_a_hole_declared_at_a_body_or_a_near_miss_is_drawn_as_one_compared_not_proposed(tmp_path):
    """A hole declared at a deposit-hypothesis body or a near miss, which the drill calculation
    scores as that ground's own designs (``drill_declared``), is drawn as a hole of its kind; the
    summary compares it and never says the run proposed it. A declared hole no rig drills (the
    near-miss hole here, as Altan Jim's sketched AJ-SK01 at -50 degrees) says so on its page."""

    from mining_pipeline.products.drill_package import design_lines, summary_lines

    spec, run = _synthetic_run(tmp_path)
    designs = run / "06_designs"
    body = _body_hole(1) | {"design_id": "SK-DB", "drill_hole_id": "SK-DB", "status": "evaluated"}
    best = _body_hole(1) | {
        "status": "best searched design of its region",
        "compared_with": "SK-DB",
    }
    near = _design("SK-NM", "SK-NM", 600200.0, 5400300.0, 120.0, hit=0.1, status="evaluated",
                   tier="near miss", region_id="NM01", aim_measure="persistence", aim_m=24.0,
                   path_aim_peak=0.42, ground_from_m=60.0, ground_to_m=84.0, rig="")  # fmt: skip
    declared = pd.read_csv(designs / "Declared_Designs.csv").assign(tier="target")
    pd.concat([declared, pd.DataFrame([body, best, near])]).to_csv(
        designs / "Declared_Designs.csv", index=False
    )
    logs = pd.read_csv(designs / "Declared_Predicted_Logs.csv")
    pd.concat([logs, *(_log(h).assign(target_fraction=0.0) for h in ("SK-DB", "SK-NM"))]).to_csv(
        designs / "Declared_Predicted_Logs.csv", index=False
    )
    pd.DataFrame(
        [{"region_id": "NM01", "tier": "near miss", "ground_status": "near miss", "cells": 14,
          "deep_cells": 14, "persistence_max": 0.42, "centroid_easting": 600250.0,
          "centroid_northing": 5400250.0, "centroid_elevation_m": 900.0, "depth_top_m": 60.0,
          "depth_bottom_m": 140.0, "status": "searched", "holes": "AR-NM01"}]
    ).to_csv(designs / "Hole_Tier_Grounds.csv", index=False)  # fmt: skip
    holes = ["SK-DB", "SK-NM", "V-2"]
    out = tmp_path / "package"
    result = execute(
        spec, run, out, area="Test", declination_date="2026-10-28", dpi=30, declared=holes
    )
    assert result["designs"] == holes
    table = pd.read_csv(out / "package" / "tables" / "Test_Design_Table.csv")
    assert list(table.tier) == ["deposit body", "near miss", "target"]
    assert table.body_id.iloc[0] == "IP3D-01" and table.ground_from_m.iloc[1] == 60.0
    settings = PackageSettings(area="Test", declination_date="2026-10-28", declared=holes)
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    text = " ".join(" ".join(summary_lines(scene)).split())
    assert "proposes" not in text and "each scored on the ground it names" in text
    assert "SK-DB, deposit-body hole through IP3D-01" in text
    assert "SK-NM (near-miss hole 1): scored against near miss NM01" in text
    page = " ".join(design_lines(scene, scene.designs[1]))
    assert "rig none of the declared rigs" in page and "nan" not in page


def test_deposit_body_holes_where_no_target_is_head_the_programme_before_exploration(tmp_path):
    """A run made before 7 December 2026 proposed best exploration holes beside its deposit-body
    holes; its package still names both."""

    from mining_pipeline.core.drilling.package_tiers import programme_heading, tier_target
    from mining_pipeline.products.drill_package import summary_lines

    spec, run = _synthetic_run(tmp_path)
    _exploration_holes(run)
    designs = run / "06_designs"
    programme = pd.read_csv(designs / "Drill_Programme.csv")
    programme["programme_rank"] += 1
    programme.to_csv(designs / "Drill_Programme.csv", index=False)
    _with_body_hole(run, 1)
    settings = PackageSettings(area="Test Area", declination_date="2026-10-28")
    scene = load_scene(spec, run, settings, tmp_path / "cache")
    assert [d["name"] for d in scene.designs if d["programme"]][0] == "AR-DB01"
    assert programme_heading(scene) == (
        "PROGRAMME HOLES: DEPOSIT-BODY HOLES, THEN BEST EXPLORATION HOLES - EACH DEPOSIT-BODY "
        "HOLE TESTS A DEPOSIT-HYPOTHESIS BODY; THE BEST EXPLORATION HOLES ARE NOT TARGETS"
    )
    lines = [" ".join(line.split()) for line in summary_lines(scene)]
    assert "DEPOSIT-BODY HOLES - EACH TESTS A DEPOSIT-HYPOTHESIS BODY" in lines
    assert "WHY NO TARGET HOLE WAS DESIGNED" in lines
    # Its best exploration holes say only what is so of the run: no target volume or near miss
    # gave a hole, while a deposit-hypothesis body did.
    (best,) = [d for d in scene.designs if d["programme"] and d["name"] == "AR-EX01"]
    assert best["purpose"].startswith("No target volume or near miss gave a hole, so it is")
    assert tier_target(
        {"tier": "deposit body", "body_id": "IP3D-01", "region_id": "DB01",
         "ground_from_m": 40.0, "ground_to_m": 160.0}
    ) == "none: deposit body IP3D-01 (DB01), 40-160 m along"  # fmt: skip
