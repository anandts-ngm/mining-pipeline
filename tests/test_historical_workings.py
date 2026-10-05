"""Historical drilling and workings: discovered, joined on the hole number, drawn beside the magnetics."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling import historical_workings as hw

EPSG = 32649


def test_scene_assays_preserve_species_methods_blanks_and_exact_hole_identity():
    samples = pd.DataFrame(
        [
            {
                "hole_id": "A-1",
                "sample_id": "S1",
                "from_m": 10,
                "to_m": 12,
                "cu_pct": 0.0,
                "w_pct": 0.28,
                "cu_chem_pct": 0.07,
                "column_order": "Cu | WO3",
                "qa_note": "side annotation; verify",
                "ocr_raw": "WO3=0.28",
            },
            {
                "hole_id": "A-1",
                "sample_id": "S2",
                "from_m": 12,
                "to_m": 14,
                "cu_pct": np.nan,
                "w_pct": 0.1,
                "column_order": "Cu | W",
            },
            {"hole_id": "B-1", "sample_id": "S3", "cu_pct": 99.0},
        ]
    )
    lithology = pd.DataFrame(
        [
            {
                "hole_id": "A-1",
                "from_m": 0,
                "to_m": 14,
                "description": "Logged granodiorite",
                "qa_note": "boundary approximate",
            }
        ]
    )
    support = hw.HistoricalWorkings(
        collars=pd.DataFrame(
            [
                {"hole_id": "A-1", "register_note": "check source"},
                {"hole_id": "B-1"},
                {"hole_id": "C-1"},
            ]
        ),
        traces=None,
        samples=samples,
        lithology=lithology,
    )
    details = hw.scene_hole_records(support)
    json.dumps(details, allow_nan=False)
    first = details["A-1"]
    channels = {c["label"]: c for c in first["assay_channels"]}
    assert channels["Cu (copper)"]["maximum"] == 0.0
    assert channels["Cu (copper)"]["records"] == 1
    assert channels["Cu (copper) | chemical"]["maximum"] == 0.07
    assert channels["WO3 (tungsten trioxide) | source label"]["maximum"] == 0.28
    assert channels["W (tungsten)"]["maximum"] == 0.1
    peak = channels["WO3 (tungsten trioxide) | source label"]["peak"]
    assert peak["sample_id"] == "S1" and peak["from_m"] == 10 and peak["to_m"] == 12
    assert peak["qa_note"] == "side annotation; verify" and peak["ocr_raw"] == "WO3=0.28"
    assert "cu_pct" not in first["samples"][1]
    assert first["lithology"][0]["description"] == "Logged granodiorite"
    assert details["C-1"]["samples"] == [] and details["C-1"]["assay_channels"] == []
    assert details["B-1"]["assay_channels"][0]["maximum"] == 99.0


def _register(path):
    """A converted register workbook with the converter's layout: title row, blank row, headers."""

    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        holes = pd.DataFrame(
            [
                ["F-3694 REGISTER - test", *[None] * 13],
                [None] * 14,
                [
                    "№",
                    "Цооногийн ID",
                    "Участок",
                    "Илрэл",
                    "Профиль (ПР)",
                    "Пикет (ПК)",
                    "Гүн (м)",
                    "Гүний тэмдэглэл",
                    "Шинжилгээний төрөл",
                    "OCR төлөв",
                    "Солбицлын төлөв",
                    "Эх файл",
                    "Drive холбоос",
                    "Тэмдэглэл",
                ],
                [
                    1,
                    "DH-3694-1",
                    "Хэсэг Уул",
                    "Уртын Гол",
                    "ПР 51",
                    "ПК 260",
                    305.9,
                    "",
                    "спектральный",
                    "OCR_OK",
                    "СОЛБИЦОЛГҮЙ",
                    "Цооног-1.jpg",
                    "",
                    "note one",
                ],
                [
                    2,
                    "DH-3694-7",
                    "Сант уул",
                    None,
                    "ПР 2-3",
                    "ПК 34",
                    57.6,
                    "",
                    "",
                    "OCR_OK",
                    "СОЛБИЦОЛГҮЙ",
                    "",
                    "",
                    "",
                ],
                [
                    3,
                    "DH-3694-9",
                    "Хэсэг уул",
                    None,
                    "ПР 53",
                    "ПК 261",
                    100.6,
                    "",
                    "",
                    "OCR_OK",
                    "СОЛБИЦОЛГҮЙ",
                    "",
                    "",
                    "",
                ],
            ]
        )
        holes.to_excel(writer, sheet_name="Цооног", header=False, index=False)
        lithology = pd.DataFrame(
            [
                ["ЛИТОЛОГИЙН ИНТЕРВАЛ", *[None] * 7],
                [None] * 8,
                [
                    "Цооногийн ID",
                    "Дэс",
                    "Аас (м)",
                    "Хүртэл (м)",
                    "Зузаан (м)",
                    "Чулуулгийн тодорхойлолт (орос эх)",
                    "QA тэмдэглэл",
                    "Гараар тулгасан",
                ],
                ["DH-3694-1", 1, 0, 2, 2, "Песчано-дресвянистые отложения", None, None],
                ["DH-3694-1", 2, 2, 12, 10, "Выветрелые гранодиориты", None, None],
                ["DH-3694-7", 1, 0, 57.6, 57.6, "Риодацит", None, None],
            ]
        )
        lithology.to_excel(writer, sheet_name="Литологи", header=False, index=False)
        samples = pd.DataFrame(
            [
                ["СОРЬЦЫН ИНТЕРВАЛ", *[None] * 18],
                [None] * 19,
                [
                    "Цооногийн ID",
                    "Сорьцын дугаар",
                    "Сорьцлолтын интервал, м",
                    None,
                    "Урт, м",
                    "Ашигт бүрдвэрийн агуулга",
                    *[None] * 8,
                    "Шинжилгээний төрөл",
                    "OCR түүхий утга",
                    "Паспортын баганын дараалал",
                    "QA тэмдэглэл",
                    "Гараар шалгасан",
                ],
                [
                    None,
                    None,
                    "аас",
                    "хүртэл",
                    None,
                    "Cu, %",
                    "Mo, %",
                    "Pb, %",
                    "Zn, %",
                    "W, %",
                    "Au, г/т",
                    "Ag, г/т",
                    "Mo(хими), %",
                    "Cu(хими), %",
                    None,
                    None,
                    None,
                    None,
                    None,
                ],
                [
                    "DH-3694-1",
                    "C-1935",
                    12,
                    13.5,
                    1.5,
                    0.007,
                    None,
                    0.0005,
                    None,
                    None,
                    None,
                    2e-05,
                    None,
                    None,
                    "спектральный",
                    "raw",
                    "order",
                    None,
                    "checked",
                ],
                [
                    "DH-3694-1",
                    "C-1936",
                    13.5,
                    15,
                    1.5,
                    0.12,
                    0.05,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    "спектральный",
                    "raw",
                    "order",
                    None,
                    "checked",
                ],
                [
                    "DH-3694-7",
                    "C-2000",
                    0,
                    1.5,
                    1.5,
                    0.08,
                    None,
                    0.07,
                    0.08,
                    0.2,
                    None,
                    None,
                    None,
                    None,
                    "спектральный",
                    "raw",
                    "order",
                    None,
                    None,
                ],
            ]
        )
        samples.to_excel(writer, sheet_name="Сорьц", header=False, index=False)


def _sources(tmp_path):
    import geopandas as gpd
    import rasterio
    from rasterio.transform import from_origin
    from shapely.geometry import LineString, Point, Polygon

    from mining_pipeline.core.spatial import vector_io

    source = tmp_path / "geophysics"
    previous = tmp_path / "raw" / "07_Previous_Exploration" / "02_Historical_Drilling"
    source.mkdir()
    previous.mkdir(parents=True)
    _register(previous / "Register_v2" / "F3694_tsoonog_burtgel.xlsx") if (
        previous / "Register_v2"
    ).mkdir() is None else None
    package = source / "3694_report.gpkg"
    wells = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "SAMPLE_ID": ["C01", "C7", "C9", "C-31"],
            "Depth": ["310.0", "74.0", None, None],
            "Year": [1982, 1982, 1982, 0],
            "report": [3694, 3694, 3694, 0],
            "Area": ["Хэсэг-Уул", "Cант", "Хэсэг-Уул", "Харгант"],
        },
        geometry=[
            Point(685_000.0, 5_453_200.0),
            Point(671_800.0, 5_446_280.0),
            Point(684_500.0, 5_453_220.0),
            Point(677_000.0, 5_443_000.0),
        ],
        crs=f"EPSG:{EPSG}",
    )
    vector_io.write_layer(wells, package, "3694_wells")
    trench = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"TR_ID": ["K-21"], "LONG_m": ["606"], "REPORT": [3594]},
        geometry=[
            Polygon(
                [
                    (684_900, 5_453_260),
                    (685_200, 5_453_265),
                    (685_200, 5_453_275),
                    (684_900, 5_453_270),
                ]
            )
        ],
        crs=f"EPSG:{EPSG}",
    )
    vector_io.write_layer(trench, package, "all_trench")
    pits = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"SAMPLE_ID": ["Ш-75", "Ш-76"], "Area": ["Хэсэг-Уул"] * 2},
        geometry=[Point(684_370.0, 5_453_236.0), Point(684_417.0, 5_453_218.0)],
        crs=f"EPSG:{EPSG}",
    )
    vector_io.write_layer(pits, package, "3694_shurf")
    section = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"Id": [0]},
        geometry=[LineString([(683_586.0, 5_453_231.0), (686_835.0, 5_453_225.0)])],
        crs=f"EPSG:{EPSG}",
    )
    vector_io.write_layer(section, package, "3694_section_line")
    waypoint_dir = previous / "Locations"
    waypoint_dir.mkdir()
    waypoints = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "Name": ["C-7"],
            "REPORT": [3694],
            "Descript": ["57.6"],
            "Comment": ["casing found"],
            "Elevation": [1058.6],
            "Year": [2026],
        },
        geometry=[Point(671_780.0, 5_446_300.0, 1058.6)],
        crs=f"EPSG:{EPSG}",
    )
    waypoints.to_file(waypoint_dir / "Old_well.shp")
    # A small georeferenced map in another CRS, so the derivation has to warp it.
    map_dir = source / "Kheseg_Uul_fact_map_1982"
    map_dir.mkdir()
    # Pulkovo GK origin chosen so the sheet covers the synthetic workings in UTM 49N.
    transform = from_origin(684_000.0, 5_456_200.0, 25.0, 25.0)
    rgb = np.random.default_rng(1).integers(40, 220, size=(3, 40, 40), dtype=np.uint8)
    with rasterio.open(
        map_dir / "171.tif",
        "w",
        driver="GTiff",
        width=40,
        height=40,
        count=3,
        dtype="uint8",
        crs="EPSG:2613",
        transform=transform,
    ) as dataset:
        dataset.write(rgb)
    return source, tmp_path / "raw" / "07_Previous_Exploration"


def test_sources_are_joined_on_the_declared_report_and_hole_identity(tmp_path):
    import geopandas as gpd

    source, previous = _sources(tmp_path)
    found = hw.discover_sources([source, previous])
    assert [layer for _p, layer in found["wells"]] == ["3694_wells"]
    assert [layer for _p, layer in found["trenches"]] == ["all_trench"]
    assert [layer for _p, layer in found["pits"]] == ["3694_shurf"]
    assert [layer for _p, layer in found["sections"]] == ["3694_section_line"]
    assert [p.name for p, _l in found["waypoints"]] == ["Old_well.shp"]
    assert [p.name for p in found["registers"]] == ["F3694_tsoonog_burtgel.xlsx"]
    assert [p.name for p in found["maps"]] == ["171.tif"]
    assert hw.is_workings_package(source / "3694_report.gpkg")
    assert not hw.is_workings_package(tmp_path / "nowhere.gpkg")

    out = tmp_path / "deliverables"
    support = hw.build_historical_workings(
        [source, previous],
        out,
        data_prefix="XV_Test",
        target_epsg=EPSG,
        terrain_of=lambda e, n: np.full(len(np.asarray(e)), 1_000.0),
    )
    assert support is not None and support.title == "Historical workings (report 3694)"
    collars = support.collars.set_index("label")
    # The waypoint explicitly declares report 3694, proving it identifies the mapped C7.
    assert sorted(collars.index) == ["C-31", "C-7", "C01", "C9"]
    assert collars.loc["C-7", "position_basis"].startswith("2026 GPS waypoint")
    assert len(json.loads(collars.loc["C-7", "position_records"])) == 2
    assert collars.loc["C-7", "elevation_m"] == pytest.approx(1058.6)
    assert collars.loc["C-7", "hole_id"] == "DH-3694-7" and collars.loc["C-7", "depth_m"] == 57.6
    assert (
        collars.loc["C01", "hole_id"] == "DH-3694-1"
        and collars.loc["C01", "register_status"] == "REGISTERED"
    )
    assert (
        collars.loc["C01", "depth_m"] == 305.9 and collars.loc["C01", "depth_basis"] == "register"
    )
    assert collars.loc["C01", "lithology_intervals"] == 2 and collars.loc["C01", "samples"] == 2
    assert collars.loc["C01", "grade_summary"] == "Cu 0.12 %, Mo 0.05 %, Pb 0.0005 %, Ag 2e-05 g/t"
    assert (
        collars.loc["C01", "elevation_m"] == 1_000.0
        and collars.loc["C01", "elevation_basis"] == "DEM at the collar"
    )
    assert collars.loc["C9", "depth_m"] == 100.6 and collars.loc["C9", "profile"] == "ПР 53"
    assert collars.loc["C-31", "register_status"] == "NOT IN REGISTER" and np.isnan(
        collars.loc["C-31", "depth_m"]
    )
    assert any(
        "DH-3694-1: register depth 305.9 m, map label 310.0 m" in note for note in support.notes
    )
    assert any("superseded by GPS waypoint C-7" in note for note in support.notes)
    assert len(support.traces) == 3  # C-31 has no depth, so no trace
    trace = support.traces.set_index("label").loc["C01", "geometry"]
    assert trace.has_z and [round(c[2]) for c in trace.coords] == [1000, 694]
    assert len(support.trenches) == 1 and support.trenches.iloc[0]["trench_id"] == "K-21"
    assert support.trenches.iloc[0]["length_m"] == 606.0
    assert len(support.pits) == 2 and len(support.section_lines) == 1
    assert len(support.lithology) == 3 and len(support.samples) == 3
    assert [title for title, _p in support.maps] == ["Kheseg Uul fact map 1982"]
    derived = support.maps[0][1]
    assert derived.name == "XV_Test_Phase11_Historical_Map_Kheseg_Uul_fact_map_1982_v01.tif"
    import rasterio

    with rasterio.open(derived) as dataset:
        assert dataset.crs.to_epsg() == EPSG and dataset.count == 4 and dataset.dtypes[0] == "uint8"
    assert {p.name for p in support.outputs} == {
        "XV_Test_Phase11_Historical_Workings_v01.gpkg",
        "XV_Test_Phase11_Historical_Workings_v01.json",
        derived.name,
    }
    assert support.manifest is not None
    manifest = json.loads(support.manifest.read_text(encoding="utf-8"))
    assert manifest["summary"]["collars"] == 4 and manifest["summary"]["collars_in_register"] == 3
    assert manifest["report"] == "3694" and "reinterpreted" in manifest["caveat"]

    loaded = hw.load_historical_workings(out, "XV_Test")
    assert loaded is not None and len(loaded.collars) == 4 and len(loaded.samples) == 3
    assert loaded.title == support.title and loaded.maps == support.maps
    assert hw.load_historical_workings(out, "nobody") is None
    assert (
        hw.build_historical_workings([tmp_path / "empty"], out, data_prefix="x", target_epsg=EPSG)
        is None
    )

    bounds = (682_900.0, 5_449_900.0, 687_400.0, 5_454_500.0)
    holes = hw.scene_drillholes(loaded, bounds)
    assert [h["label"] for h in holes] == ["C01 306 m", "C9 101 m"]
    assert holes[0]["z"] == 1_000.0 and holes[0]["depth_m"] == 305.9
    assert len(holes[0]["historical"]["samples"]) == 2
    assert holes[0]["historical"]["assay_channels"][0]["maximum"] == pytest.approx(0.12)
    assert (
        "2 lithology intervals, 2 samples" in holes[0]["title"]
        and "Cu (copper) 0.12 %" in holes[0]["title"]
    )
    overlays = hw.scene_overlays(loaded, bounds)
    assert len(overlays) == 1 and overlays[0]["title"] == support.title
    assert {(c["key"], c["count"]) for c in overlays[0]["classes"]} == {
        ("trench", 1),
        ("pit", 2),
        ("section", 1),
    }
    assert hw.scene_overlays(None, bounds) == [] and hw.scene_drillholes(None, bounds) == []
    near = hw.nearest_holes(loaded, [685_050.0, 600_000.0], [5_453_150.0, 5_000_000.0])
    assert (
        near[0][0] == "C01" and near[0][1] == pytest.approx(70.7, abs=0.1) and near[0][2] == 305.9
    )
    assert near[1] is None
    assert (
        hw.hole_number("DH-3694-24") == 24
        and hw.hole_number("C-46") == 46
        and hw.hole_number("x") is None
    )

    from mining_pipeline.core.interpretation import delivered_vectors

    # The wells package belongs to this module, not to the anonymous delivered outlines.
    assert delivered_vectors.discover_delivered_vectors(source) == ()
    gpd.read_file(support.geopackage, layer=hw.COLLAR_LAYER)  # readable as a plain layer


def test_products_draw_the_workings(tmp_path):
    from mining_pipeline.products import magnetic_atlas, pdf_map
    from mining_pipeline.products import magnetics as magnetic_products

    source, previous = _sources(tmp_path)
    out = tmp_path / "deliverables"
    support = hw.build_historical_workings(
        [source, previous],
        out,
        data_prefix="XV_Test",
        target_epsg=EPSG,
        terrain_of=lambda e, n: np.full(len(np.asarray(e)), 1_000.0),
    )
    extent = (683_000.0, 5_452_000.0, 686_000.0, 5_454_000.0)
    overlays = magnetic_atlas.historical_overlay_vectors(support, extent)
    assert [o.name for o in overlays] == [
        "Historical drill holes",
        "Historical trenches",
        "Historical pits",
    ]
    assert (
        overlays[0].marker == "square"
        and overlays[0].legend_label == "Historical drill hole (report 3694)"
    )
    assert (
        len(overlays[0].frame) == 2
    )  # C01 and C9 lie on the sheet; the Sant and Khargant holes do not
    frame = pdf_map.map_frame(extent)
    commands = "\n".join(magnetic_atlas._vector_commands(frame, overlays))
    assert (
        " re f" in commands and "(C01)" in commands and " h f" in commands
    )  # squares, labels, pit triangles
    legend = "\n".join(magnetic_atlas._legend(400.0, [], overlays))
    # PDF text escapes parentheses.
    assert r"Historical drill hole \(report 3694\)" in legend
    assert r"Historical pit \(report 3694\)" in legend
    assert magnetic_atlas.historical_overlay_vectors(None, extent) == []
    import rasterio

    assert support is not None
    with rasterio.open(support.maps[0][1]) as dataset:
        map_extent = tuple(float(v) for v in dataset.bounds)
    drapes = magnetic_atlas.historical_map_drapes(support, map_extent, epsg=EPSG)
    assert (
        len(drapes) == 1
        and drapes[0][0] == "Kheseg Uul fact map 1982"
        and drapes[0][1].shape[2] == 4
    )

    project = out / "XV_Test_Phase11_Magnetic_Interpretation.qgz"
    layers = magnetic_products._historical_qgis_layers(project, out, "XV_Test")
    names = [layer.name for layer in layers]
    assert "Historical drill hole (collar)" in names and "Historical trench" in names
    assert "Kheseg Uul fact map 1982" in names
    assert {layer.group for layer in layers} == {"Historical workings (report 3694)"}
    collar_layer = next(layer for layer in layers if layer.name == "Historical drill hole (collar)")
    assert '"grade_summary"' in collar_layer.map_tip and collar_layer.read_only
    raster_layer = next(layer for layer in layers if layer.name == "Kheseg Uul fact map 1982")
    assert raster_layer.visible is False and raster_layer.provider == "gdal"
    assert magnetic_products._historical_qgis_layers(project, tmp_path / "none", "x") == ()


def test_scene_drillholes_tolerates_unregistered_collars():
    """A collar the register never listed carries NaN year and station cells, not blanks.

    Under a licence-wide extent most collars fall outside the one report that has a register, so
    the caption has to read those cells as missing. NaN is truthy, so a plain ``if record[...]``
    guard let it through to ``int()``, which is what stopped the run before the rasters.
    """

    import geopandas as gpd
    from shapely.geometry import Point

    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "hole_id": ["S-01"],
            "label": ["S-01"],
            "easting": [685_000.0],
            "northing": [5_453_000.0],
            "elevation_m": [np.nan],
            "depth_m": [np.nan],
            "depth_basis": [""],
            "year": [np.nan],
            "profile": [np.nan],
            "picket": [np.nan],
            "lithology_intervals": [np.nan],
            "samples": [np.nan],
            "grade_summary": [""],
            "position_basis": [np.nan],
            "geometry": [Point(685_000.0, 5_453_000.0)],
        },
        crs=f"EPSG:{EPSG}",
    )
    support = hw.HistoricalWorkings(collars=collars, traces=None, lithology=None, samples=None)

    holes = hw.scene_drillholes(support, (684_000.0, 5_452_000.0, 686_000.0, 5_454_000.0))

    assert len(holes) == 1
    assert holes[0]["label"] == "S-01 depth n/a" and holes[0]["z"] is None
    assert holes[0]["depth_m"] is None
    assert "nan" not in holes[0]["title"]
    assert holes[0]["title"] == "S-01 | depth not recorded"
