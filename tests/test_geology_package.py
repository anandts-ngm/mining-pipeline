"""The geology package: a licence's structures analysed and drawn with the standard outputs, and
filed by the licence project."""

from __future__ import annotations

import json
import math
import zipfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import pytest
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point, box

from mining_pipeline.core.geology import orientation_statistics as stats
from tests.helpers.rasters import write_raster

EPSG = 32647
X0, Y0 = 274_000.0, 5_013_000.0
LICENCE = box(X0, Y0, X0 + 3000, Y0 + 3000)
AREA = box(X0 + 200, Y0 + 200, X0 + 1600, Y0 + 1600)


def _frame(geometries, **columns):
    return gpd.GeoDataFrame(columns, geometry=list(geometries), crs=EPSG)  # ty: ignore[no-matching-overload]


def _inputs(folder: Path) -> Path:
    """A licence with one detail area, a geological map, field attitudes on a folded bed, mapped
    faults and veins, a terrain run's lineament draft and a magnetic run's tilt grid."""

    folder.mkdir(parents=True)
    _frame([LICENCE], name=["Lic"]).to_file(folder / "licence.gpkg", layer="licence")
    _frame([AREA], name=["West"]).to_file(folder / "areas.gpkg", layer="areas")
    _frame([box(X0, Y0, X0 + 1500, Y0 + 3000), box(X0 + 1500, Y0, X0 + 3000, Y0 + 3000)],
           unit_code=["D1", "C2"]).to_file(folder / "geology.gpkg", layer="units")  # fmt: skip
    write_raster(
        folder / "dem.tif",
        np.add.outer(np.arange(70.0), np.arange(70.0)).astype("float32") * 2.0 + 1500.0,
        crs=f"EPSG:{EPSG}", transform=from_origin(X0 - 250, Y0 + 3250, 50, 50),
    )  # fmt: skip
    axis = stats.line_vectors(30.0, 15.0)[0]
    helper = np.cross(axis, [0.0, 0.0, 1.0])
    helper /= np.linalg.norm(helper)
    other = np.cross(axis, helper)
    rows: list[dict] = []
    for n, angle in enumerate(np.linspace(-1.0, 1.0, 10)):
        direction, dip = stats.plane_from_pole(math.cos(angle) * other + math.sin(angle) * helper)
        rows.append({"obs_id": f"B{n}", "str_type": "Bedding", "str_dip_dir": f"{direction:.0f}",
                     "str_dip_angle": round(dip), "geometry": Point(X0 + 300 + 100 * n, Y0 + 800)})  # fmt: skip
    rows += [
        {"obs_id": "F1", "str_type": "Fault", "str_dip_dir": "120", "str_dip_angle": 80,
         "geometry": Point(X0 + 2200, Y0 + 2200)},
        {"obs_id": "X1", "str_type": "Bedding", "str_dip_dir": "55", "str_dip_angle": 325,
         "geometry": Point(X0 + 2300, Y0 + 2200)},
        {"obs_id": "H1", "str_type": "--- PLANAR (S) ---", "str_dip_dir": None,
         "str_dip_angle": None, "geometry": Point(X0 + 2400, Y0 + 2200)},
    ]  # fmt: skip
    field = gpd.GeoDataFrame(pd.DataFrame(rows), crs=EPSG)  # ty: ignore[no-matching-overload]
    field.to_file(folder / "field.gpkg", layer="observation")
    faults = [
        LineString([(X0 + 500 + 400 * i, Y0 + 100), (X0 + 500 + 400 * i, Y0 + 2900)])
        for i in range(3)
    ]
    faults.append(
        LineString(
            [
                (X0 + 2500, Y0 + 200),
                (X0 + 2500, Y0 + 1200),
                (X0 + 2900, Y0 + 1900),
                (X0 + 2900, Y0 + 2900),
            ]
        )
    )
    _frame([*faults, LineString([(X0 + 100, Y0 + 2500), (X0 + 900, Y0 + 2700)])],
           kind=["F", "F", "F", "F", "V"]).to_file(folder / "map.gpkg", layer="lines")  # fmt: skip
    (folder / "structures.json").write_text(json.dumps({
        "project": "Lic",
        "measurements": [{
            "title": "Field attitudes", "path": "field.gpkg", "layer": "observation",
            "identifier": "obs_id", "convention": "dip_direction", "azimuth_reference": "grid",
            "dip": "str_dip_angle", "dip_direction": "str_dip_dir",
            "type": {"field": "str_type", "values": {"bedding": ["Bedding"], "fault": ["Fault"]}},
        }],
        "traces": [{"title": "Map traces", "path": "map.gpkg", "layer": "lines",
                    "type": {"field": "kind", "values": {"fault": ["F"], "vein": ["V"]}}}],
    }))  # fmt: skip
    terrain = folder / "terrain-run"
    terrain.mkdir()
    # A geologist accepted two of the draft's lines and has not reviewed the third.
    _frame([LineString([(X0 + 100, Y0 + 1500 + 300 * i), (X0 + 2900, Y0 + 1600 + 300 * i)]) for i in range(3)],
           length_m=[2800.0] * 3, review=["accepted", "accepted", ""],
           ).to_file(terrain / "lineaments.gpkg", layer="lineament_draft")  # fmt: skip
    magnetics = folder / "magnetics-run"
    tilt = np.tile(np.linspace(-60.0, 60.0, 60, dtype="float32"), (60, 1))
    write_raster(
        magnetics / "Lic_Phase11_Ground_Magnetic_tilt_derivative_v01.tif", tilt,
        crs=f"EPSG:{EPSG}", transform=from_origin(X0, Y0 + 3000, 50, 50),
    )  # fmt: skip
    (folder / "package.json").write_text(json.dumps({
        "project": "Lic", "epsg": EPSG, "structures": "structures.json",
        "analysis": {"bootstrap_samples": 100, "density_radius_m": 400.0, "density_cell_m": 100.0},
        "standard_exceptions": {
            "analysis.bootstrap_samples": "a quick test", "analysis.density_radius_m": "a small licence",
            "analysis.density_cell_m": "a small licence",
        },
        "terrain": "dem.tif", "boundary": "licence.gpkg",
        "areas": [{"name": "West", "path": "areas.gpkg"}],
        "geology": [{"title": "Licence map", "path": "geology.gpkg", "unit": "unit_code"}],
    }))  # fmt: skip
    return folder


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    from mining_pipeline.engine.workflows.geology_package import execute

    folder = _inputs(tmp_path_factory.mktemp("geology") / "inputs")
    output = folder.parent / "out"
    result = execute(
        folder / "package.json", output,
        terrain_run=folder / "terrain-run", magnetics_run=folder / "magnetics-run",
    )  # fmt: skip
    return folder, output / "package", result


def test_the_package_writes_every_standard_output(built):
    from tests.helpers.sheets import a4_landscape

    folder, package, result = built
    stem = "Lic_Geology"
    for name in (".pdf", ".gpkg", ".qgz", "_Facts.json", "_Sources.csv", "_Index.json"):
        assert (package / f"{stem}{name}").is_file(), name
    pages = sorted(path.name for path in package.glob(f"{stem}_*.png"))
    names = [name.split("_", 3)[3].removesuffix(".png") for name in pages]
    assert names[:3] == ["Summary", "Structure_map", "Crossings_and_bends"]
    assert {"Licence_stereonets", "Licence_roses", "West_map", "West_stereonets", "West_roses",
            "Orientations", "Methods", "Sources"} <= set(names)  # fmt: skip
    assert result["pdf_pages"] == len(pages)
    assert a4_landscape(package / f"{stem}.pdf")
    assert result["measurements"] == {
        "kept": 11,
        "set_aside": 1,
        "by_type": {"bedding": 10, "fault": 1},
    }
    assert set(result["lines_km"]) == {
        "mapped fault",
        "mapped vein",
        "accepted lineament",
        "terrain lineament",
        "magnetic edge",
    }
    assert result["crossings"] > 0
    assert result["fault_bends"]["dextral"] > 0


def test_the_geopackage_and_project_carry_the_structures_with_their_styles(built):
    _, package, _ = built
    gpkg = package / "Lic_Geology.gpkg"
    layers = {name for name, _ in pyogrio.list_layers(gpkg)}
    assert {"measurement_symbols", "measurements", "traces", "lineaments", "crossings",
            "fault_bends", "geology_1", "areas", "licence", "layer_styles"} <= layers  # fmt: skip
    symbols = gpd.read_file(gpkg, layer="measurement_symbols")
    assert len(symbols) == 11 and set(symbols.geom_type) == {"MultiLineString"}
    index = json.loads((package / "Lic_Geology_Index.json").read_text(encoding="utf-8"))
    assert index["package"] == "geology"
    drawn = {(layer["group"], layer["title"]) for layer in index["qgis_project"]["layers"]}
    assert ("Crossings and bends", "Crossing density (per km²)") in drawn
    assert ("Structures", "Measured attitudes (strike, tick to dip)") in drawn
    assert ("Geology", "Geology: Licence map") in drawn
    roles = {item["file"]: item["role"] for item in index["outputs"]}
    assert roles["rasters/crossing_density.tif"] == "raster"
    assert roles["tables/orientations.csv"] == "table"
    with zipfile.ZipFile(package / "Lic_Geology.qgz") as archive:
        assert any(name.endswith(".qgs") for name in archive.namelist())


def test_the_tables_hold_the_analysis_and_what_was_set_aside(built):
    _, package, _ = built
    tables = package / "tables"
    folds = pd.read_csv(tables / "fold_axes.csv")
    licence = folds[(folds.area == "Licence") & (folds.fabric == "bedding")].iloc[0]
    assert (licence.trend_deg, licence.plunge_deg) == pytest.approx((30.0, 15.0), abs=2.0)
    # Every bedding pole lies in West, whose own poles girdle about the same axis: one domain.
    assert licence.determined and licence.status == "determined"
    assert set(folds.fabric) == {"bedding"}
    orientations = pd.read_csv(tables / "orientations.csv")
    bedding = orientations[(orientations.area == "Licence") & (orientations.type == "bedding")]
    assert bedding.form.item() == "girdle" and np.isnan(bedding.mean_dip_deg.item())
    assert (tables / "sets.csv").is_file()
    aside = pd.read_csv(tables / "set_aside.csv")
    assert list(aside.identifier) == ["X1"] and "outside 0-90" in aside.reason.item()
    sources = pd.read_csv(tables / "sources.csv")
    field = sources[sources.title == "Field attitudes"].iloc[0]
    # The heading row of a pattern legend holds no attitude: a station, not an untyped reading.
    assert json.loads(field.no_attitude) == {"--- PLANAR (S) ---": 1}
    assert json.loads(field.undeclared_type_values) == {}
    # The terrain draft is not reviewed, so its lines are drawn but not counted as crossing.
    pairs = pd.read_csv(tables / "crossing_pairs.csv")
    assert "terrain lineament" not in set(pairs.source_a) | set(pairs.source_b)
    assert json.loads(field.merge_copies) == [] and json.loads(field.edit_conflicts) == []
    facts = json.loads((package / "Lic_Geology_Facts.json").read_text(encoding="utf-8"))
    assert facts["settings"]["bootstrap_samples"] == 100
    assert facts["areas"] == ["Licence", "West"]


def test_the_licence_project_files_the_geology_package(built, tmp_path):
    from mining_pipeline.products import licence_project

    _, package, _ = built
    read = licence_project.read_package(package)
    assert read.kind == "geology" and read.category == "Geology"
    facts = licence_project.write_licence_project(
        tmp_path / "licence", licence_project.LicenceProjectSpec(
            project="Lic", epsg=EPSG, boundary="licence.gpkg"),
        [read], run_ids=["geology-r1"], boundary=_frame([LICENCE]), areas=[],
        terrain=None, provenance=([], []),
    )  # fmt: skip
    assert facts["packages"][0]["category"] == "Geology"
    assert "Geology" in facts["groups"]


def test_the_operation_accepts_exactly_the_package_settings(built):
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.workflows.geology_package import source_paths
    from mining_pipeline.products.geology_package import PackageSpec

    folder, _, _ = built
    assert operation_spec("geology.package").native_keys == set(PackageSpec.model_fields)
    document = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    bound = {path.name for path in source_paths(document, folder)}
    assert {"structures.json", "field.gpkg", "map.gpkg", "dem.tif", "licence.gpkg",
            "areas.gpkg", "geology.gpkg"} <= bound  # fmt: skip


def test_a_package_without_bends_or_magnetics_says_only_what_it_draws(tmp_path):
    """Nudengiin Khar's crossings sheet was titled "... and fault bends" with none drawn, and
    Buduunkhad's structure and crossings sheets spoke of magnetic edges where no magnetic survey
    was read (documents audit of 5 December 2026). A sheet's title and notes name only the line
    sets and the bends it draws."""

    from pypdf import PdfReader

    from mining_pipeline.engine.workflows.geology_package import execute

    folder = _inputs(tmp_path / "inputs")
    # Straight faults only, so none bends, and no magnetic run.
    straight = [
        LineString([(X0 + 500 + 400 * i, Y0 + 100), (X0 + 500 + 400 * i, Y0 + 2900)])
        for i in range(3)
    ]
    _frame([*straight, LineString([(X0 + 100, Y0 + 2500), (X0 + 900, Y0 + 2700)])],
           kind=["F", "F", "F", "V"]).to_file(folder / "map.gpkg", layer="lines")  # fmt: skip
    result = execute(folder / "package.json", tmp_path / "out", terrain_run=folder / "terrain-run")
    package = tmp_path / "out" / "package"
    names = [path.name.split("_", 3)[3] for path in sorted(package.glob("Lic_Geology_*.png"))]
    assert names[:3] == ["Summary.png", "Structure_map.png", "Crossings.png"]
    assert sum(result["fault_bends"].values()) == 0
    # The PDF's text runs split words at their kerning ("T errain"), so it is read without spaces.
    pages = [page.extract_text() for page in PdfReader(package / "Lic_Geology.pdf").pages]
    flat = ["".join(text.split()) for text in pages]
    assert "Crossingsoffaultsandlineaments" in flat[2] and "bend" not in flat[2]
    assert "Crossingscountedbetweenmappedfaultsandacceptedlineaments," in flat[2]
    assert "Terrainlineamentsaremachinedrafts" in flat[1]
    assert not any("magneticedge" in text.lower() for text in flat[1:3])
    # Nor do the Methods, which Buduunkhad's still had count magnetic edges among the crossings
    # (documents re-audit of 5 December 2026, N-L4).
    methods = " ".join(text for text in flat if "Methods" in text)
    assert "Crossingsofmappedfaultsandacceptedlineamentsmeeting" in methods
    assert "Onlyacceptedlineamentsarecounted" in methods
    assert "magneticedge" not in methods.lower() and "bend" not in methods


def test_the_structure_map_draws_its_machine_drafted_lines_as_background_to_write_over():
    """Nudengiin Khar's structure map sent every area's name out on a leader line: its terrain
    lineaments and magnetic edges cross every place beside the outlines (documents audit, 5
    December 2026). Those two line sets are drawn as background, which the names are written
    over; the mapped traces are kept off."""

    import matplotlib.pyplot as plt

    from mining_pipeline.products import geology_sheets, map_sheets, sheet_labels

    sources = ["mapped fault", "mapped vein", "terrain lineament", "magnetic edge"]
    lines = _frame(
        [LineString([(X0 + 100 * n, Y0), (X0 + 100 * n, Y0 + 900)]) for n in range(4)],
        source=sources,
    )
    frame = (X0 - 100.0, X0 + 1000.0, Y0 - 100.0, Y0 + 1000.0)
    figure = map_sheets.new_sheet()
    try:
        axes = figure.add_axes((0.05, 0.05, 0.6, 0.85))
        geology_sheets._draw_lines(axes, lines, frame)
        drawn = {round(line.get_xdata()[0] - X0): line.get_gid() for line in axes.lines}
        kept_off = len(sheet_labels.drawn_marks(axes))
    finally:
        plt.close(figure)
    assert drawn == {0: None, 100: None, 200: sheet_labels.WRITTEN_OVER,
                     300: sheet_labels.WRITTEN_OVER}  # fmt: skip
    assert kept_off == 2


def test_the_licence_map_leaves_the_dips_of_an_area_with_its_own_map_to_that_map():
    """Nudengiin Khar's structure map fanned the eighty dips of Altan Jim, a cluster a few
    millimetres across at the licence's scale, out on leader lines centimetres long (documents
    audit, 5 December 2026): those dips are written on the area's own map, beside their
    symbols, and the licence map writes the others."""

    import matplotlib.pyplot as plt

    from mining_pipeline.products import geology_sheets, map_sheets

    points = [(X0 + 300 + 20 * n, Y0 + 800) for n in range(30)] + [(X0 + 2200, Y0 + 2200)]
    measurements = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"easting": [x for x, _ in points], "northing": [y for _, y in points],
         "type": ["bedding"] * len(points), "strike_deg": 30.0, "dip_direction_deg": 120.0,
         "dip_deg": [40.0 + n for n in range(len(points))]},
        geometry=[Point(point) for point in points], crs=EPSG,
    )  # fmt: skip
    frame = (X0, X0 + 3000.0, Y0, Y0 + 3000.0)
    west = (X0 + 200.0, X0 + 1600.0, Y0 + 200.0, Y0 + 1600.0)
    written = {}
    for name, elsewhere in (("licence", [west]), ("alone", [])):
        figure = map_sheets.new_sheet()
        try:
            axes = figure.add_axes((0.05, 0.05, 0.6, 0.85))
            axes.set_xlim(*frame[:2])
            axes.set_ylim(*frame[2:])
            axes.set_aspect("equal")
            _, dips, deferred = geology_sheets._draw_attitudes(axes, measurements, frame, elsewhere)
            written[name] = (deferred, sorted(label.text for label in dips))
        finally:
            plt.close(figure)
    assert written["licence"] == (30, ["70"])
    assert written["alone"][0] == 0 and len(written["alone"][1]) == len(points)
    empty = (X0 + 5000.0, X0 + 6000.0, Y0, Y0 + 1000.0)
    assert geology_sheets._draw_attitudes(None, measurements, empty, [west]) == ([], [], 0)


def test_the_methods_write_counts_with_thousands_separated():
    """Nergui Undur's geology Methods read "3823 of 3823 rows kept" and "1000 resamplings"
    (documents audit of 5 December 2026, N-L12): counts are written with their thousands
    separated, as the sheets' other numbers are."""

    from types import SimpleNamespace

    from mining_pipeline.core.geology.structural_analysis import AnalysisSettings
    from mining_pipeline.products import geology_package

    analysis = SimpleNamespace(settings=AnalysisSettings(), density=None)
    sources = [
        {"title": "terrain lineament", "kept": 3823, "rows": 3823},
        {"title": "QField field attitudes", "kept": 1, "rows": 1795, "set_aside": 1789},
    ]
    text = " ".join(geology_package.methods(analysis, sources, (), []))
    assert "terrain lineament: 3,823 of 3,823 rows kept" in text
    assert "QField field attitudes: 1 of 1,795 rows kept, 1,789 set aside" in text
    assert "1,000 resamplings of the poles" in text


def test_the_summary_wraps_a_long_source_name_and_separates_kilometres():
    """Nergui Undur's geology summary cut its magnetic source to "..._tilt_derivati..." and read
    "3207.3 km" for the terrain lineaments (documents audit of 5 December 2026, NU-L8 and
    N-L12): a source's name is wrapped whole and lengths keep their thousands separated."""

    from types import SimpleNamespace

    import matplotlib.pyplot as plt

    from mining_pipeline.core.geology.structural_analysis import LICENCE as WHOLE
    from mining_pipeline.products import geology_sheets

    # Longer than the column holds, so the name must wrap rather than be cut.
    title = ("magnetic edge: XV023099_Nergui_Undur_Phase11_Magnetic_Merged_Flown_and_Walked_"
             "Blocks_tilt_derivative_v01.tif")  # fmt: skip
    rose = {"area": WHOLE, "set": "terrain lineament", "kind": "lines", "count": 0,
            "length_km": 3207.3, "axial_mean_strike_deg": 146.0, "mean_resultant_length": 0.14,
            "strongest_bins": "0-10 (8%)"}  # fmt: skip
    analysis = SimpleNamespace(
        orientations=pd.DataFrame(columns=["area"]), fold_axes=pd.DataFrame(columns=["area"]),
        rose_summary=pd.DataFrame([rose]), notes=[],
    )  # fmt: skip
    source = {"title": title, "kind": "lineaments", "files": 1, "rows": 463, "kept": 463}
    drawing = SimpleNamespace(analysis=analysis, project="Lic", sources=[source],
                              set_aside=pd.DataFrame(columns=["check"]))  # fmt: skip
    figure = geology_sheets._summary(drawing)  # ty: ignore[invalid-argument-type]
    texts = [text.get_text() for text in figure.texts]
    plt.close(figure)
    named = [text for text in texts if "XV023099" in text]
    assert len(named) == 1 and "\n" in named[0] and named[0].endswith("_v01.tif")
    assert "3,207.3 km" in texts


def test_an_area_draws_a_stereonet_and_rose_only_for_types_measured_often_enough():
    """Buduunkhad's geology grew from 10 to 26 pages, a stereonet and a rose for each of BT-1
    to BT-5 whatever they held: BT-2's of two joints and two veins, BT-3's of four faults
    (documents re-audit of 5 December 2026). A type measured fewer times than the Kamb minimum,
    below which the counting cone covers half the net, is shown on the area's map alone, which
    says so; an area left with no net or rose draws neither page."""

    from types import SimpleNamespace

    from mining_pipeline.core.geology.structural_analysis import AnalysisSettings
    from mining_pipeline.products import geology_sheets

    def counts(area, **by_type):
        return [{"area": area, "type": kind, "count": n} for kind, n in by_type.items()]

    def roses(area, **by_type):
        return [{"area": area, "set": f"measured {kind}", "kind": "measurements", "count": n,
                 "length_km": float("nan")} for kind, n in by_type.items()]  # fmt: skip

    analysis = SimpleNamespace(
        settings=AnalysisSettings(),
        orientations=pd.DataFrame(counts("BT-2", joint=2, vein=2) + counts("BT-1", fault=12, joint=3)),
        rose_summary=pd.DataFrame(
            roses("BT-2", joint=2, vein=2) + roses("BT-1", fault=12, joint=3)
            + [{"area": "BT-1", "set": "terrain lineament", "kind": "lines", "count": 4,
                "length_km": 0.4}]
        ),
    )  # fmt: skip
    drawing = SimpleNamespace(analysis=analysis)
    assert geology_sheets.net_minimum(drawing) == 10  # ty: ignore[invalid-argument-type]
    assert geology_sheets._area_sheets(drawing, "BT-2") == []  # ty: ignore[invalid-argument-type]
    names = [sheet.name for sheet in geology_sheets._area_sheets(drawing, "BT-1")]  # ty: ignore[invalid-argument-type]
    assert names == ["BT-1_stereonets", "BT-1_roses"]
    assert geology_sheets._types_in(drawing, "BT-1") == ["fault"]  # ty: ignore[invalid-argument-type]
    assert geology_sheets._rose_sets(drawing, "BT-1") == ["measured fault"]  # ty: ignore[invalid-argument-type]
    assert geology_sheets._map_only(drawing, "BT-2") == ["joint (2)", "vein (2)"]  # ty: ignore[invalid-argument-type]
    assert geology_sheets._map_only(drawing, "BT-1") == ["joint (3)", "terrain lineament (0.4 km)"]  # ty: ignore[invalid-argument-type]


def test_an_area_with_only_machine_drawn_lines_has_no_pages_of_its_own():
    """Nudengiin Khar's Shar Aarag, Khar Aarag and Ulaan Del had a structure map and roses of
    nothing but terrain lineaments and magnetic edges, which cross every area: an area has pages
    of its own only where it holds a measured attitude or a mapped structure."""

    from types import SimpleNamespace

    from mining_pipeline.products import geology_sheets

    def rose(area, name):
        return {"area": area, "set": name, "kind": "lines", "count": 30, "length_km": 3.0}

    analysis = SimpleNamespace(
        orientations=pd.DataFrame([{"area": "Altan Jim", "type": "joint", "count": 16}]),
        rose_summary=pd.DataFrame([
            rose("Shar Aarag", "terrain lineament"), rose("Shar Aarag", "magnetic edge"),
            rose("Nogoon Tolgoi", "mapped fault"), rose("Altan Jim", "terrain lineament"),
        ]),
    )  # fmt: skip
    drawing = SimpleNamespace(analysis=analysis)
    has = {area: geology_sheets._has_data(drawing, area)  # ty: ignore[invalid-argument-type]
           for area in ("Shar Aarag", "Nogoon Tolgoi", "Altan Jim")}  # fmt: skip
    assert has == {"Shar Aarag": False, "Nogoon Tolgoi": True, "Altan Jim": True}


def test_attitudes_on_an_unverified_trench_georeference_are_hollow_and_counted_within_the_area():
    """Nudengiin Khar's Altan Jim map counted every symbol its window showed, past the area's
    outline, and drew the trench-log attitudes, placed from drawings no surveyed point checks,
    as solid as the surveyed ones. The legend now says how many lie within the area, and those
    attitudes are drawn hollow with their recorded uncertainty in the note."""

    import matplotlib.pyplot as plt

    from mining_pipeline.products import geology_sheets, map_sheets

    points = [(X0 + 300, Y0 + 300), (X0 + 400, Y0 + 300), (X0 + 1800, Y0 + 300)]
    measurements = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"easting": [x for x, _ in points], "northing": [y for _, y in points],
         "type": ["joint"] * 3, "strike_deg": 30.0, "dip_direction_deg": 120.0, "dip_deg": 60.0,
         "georeference": ["recorded", "unverified", "unverified"],
         "position_sd_m": [float("nan"), 0.5, 1.5]},
        geometry=[Point(point) for point in points], crs=EPSG,
    )  # fmt: skip
    frame = (X0, X0 + 2000.0, Y0, Y0 + 2000.0)
    figure = map_sheets.new_sheet()
    try:
        axes = figure.add_axes((0.05, 0.05, 0.6, 0.85))
        handles, _, _ = geology_sheets._draw_attitudes(axes, measurements, frame, (), AREA)
        widths = sorted(float(drawn.get_linewidths()[0]) for drawn in axes.collections)
    finally:
        plt.close(figure)
    labels = [handle.get_label() for handle in handles]
    assert labels == [
        "joint: strike, tick to the dip (3 drawn, 2 within the area)",
        "hollow: placed by an unverified trench georeference",
    ]
    # The solid symbols, and the hollow ones' white core drawn over their coloured stroke.
    assert widths == [0.7, 0.9]
    words = geology_sheets._unverified_words(measurements)
    assert words.startswith("The 2 attitudes drawn hollow come from trench logs")
    assert "within about 1.0 m (standard deviation; up to 1.5 m)" in words
