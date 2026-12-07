"""interpretation.line-sheets: one sheet per DC/IP line stacking, on the line's chainage, what the
finished runs hold under it, every section at one true scale."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import pytest
from shapely.geometry import LineString, box

from mining_pipeline.core.drilling.package_models import StationLine
from mining_pipeline.core.interpretation import line_profiles
from tests.helpers import deposit_runs
from tests.helpers.rasters import write_raster
from tests.test_ip_package import DISPLAY, E0, EPSG, GROUND, N0, _ip_run, _volume_run

STEM = "Test_licence_Line_Sheets"
PRIORS = {"cu_au_skarn": 0.3, "polymetallic_vein": 0.2, "barren_lithology": 0.5}


def _station_line(length: float = 500.0) -> StationLine:
    stations = np.arange(0.0, length + 1.0, 50.0)
    return StationLine(
        pd.DataFrame({"station_m": stations, "easting": E0 + stations, "northing": N0})
    )


def test_a_point_takes_the_chainage_and_offset_of_the_nearest_point_of_the_line():
    line = _station_line()
    corridor = line_profiles.corridor(line, 0.0, 500.0, 25.0)
    east = np.array([E0 + 120.0, E0 + 120.0, E0 + 300.0, E0 + 520.0, E0])
    north = np.array([N0 + 10.0, N0 - 20.0, N0 + 40.0, N0, N0])
    placed = line_profiles.inside_corridor(line, corridor, east, north)
    assert placed.chainage_m.to_numpy() == pytest.approx([120.0, 120.0, 300.0, 500.0, 0.0])
    # Offsets are positive to the left of increasing chainage (north of an eastward line).
    assert placed.offset_m.to_numpy()[:3] == pytest.approx([10.0, -20.0, 40.0])
    # The corridor is flat across its ends: a point beyond the last station is not drawn at the
    # end of the line, while a sample on the first station is.
    assert list(placed.inside) == [True, True, False, False, True]


def test_the_units_under_a_line_and_the_traces_crossing_it_are_placed_along_it():
    line = _station_line()
    units = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"unit": ["A", "B", "A"]},
        geometry=[
            box(E0 - 100, N0 - 100, E0 + 200, N0 + 100),
            box(E0 + 200, N0 - 100, E0 + 350, N0 + 100),
            box(E0 + 350, N0 - 100, E0 + 450, N0 + 100),
        ],
        crs=EPSG,
    )
    intervals = line_profiles.unit_intervals(line, units, 0.0, 500.0)
    assert list(intervals.unit) == ["A", "B", "A"]
    assert intervals.from_m.to_numpy() == pytest.approx([0.0, 200.0, 350.0], abs=1.0)
    # Ground under no polygon (beyond 450 m) is left unmapped.
    assert intervals.to_m.to_numpy() == pytest.approx([200.0, 350.0, 450.0], abs=1.0)
    traces = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"source": ["mapped fault", "mapped fault"], "title": ["map", "map"]},
        geometry=[
            LineString([(E0 + 150, N0 - 50), (E0 + 170, N0 + 50)]),
            LineString([(E0 + 150, N0 + 60), (E0 + 170, N0 + 200)]),
        ],
        crs=EPSG,
    )
    crossings = line_profiles.trace_crossings(line, traces, 0.0, 500.0)
    assert list(crossings.chainage_m) == pytest.approx([160.0])
    assert crossings.source.tolist() == ["mapped fault"]
    footprint = box(E0 + 100, N0 - 10, E0 + 180, N0 + 10)
    assert line_profiles.crossed_intervals(line, footprint, 0.0, 500.0) == [
        pytest.approx((100.0, 180.0), abs=1.0)
    ]


def _cell_model(path: Path, origin, cell: float, shape, value: float, doi: float) -> Path:
    import pyvista as pv

    grid = pv.ImageData(dimensions=tuple(n + 1 for n in shape), spacing=(cell,) * 3, origin=origin)
    count = grid.n_cells
    grid.cell_data["susceptibility_si"] = np.full(count, value)
    grid.cell_data["sensitivity_doi_index"] = np.full(count, doi)
    grid.cast_to_unstructured_grid().save(str(path))
    return path


def test_the_finest_cell_gives_a_point_where_magnetic_models_overlap(tmp_path):
    coarse = _cell_model(tmp_path / "coarse.vtu", (0.0, 0.0, 0.0), 50.0, (4, 4, 4), 0.01, 0.1)
    fine = _cell_model(tmp_path / "fine.vtu", (50.0, 50.0, 50.0), 10.0, (5, 5, 5), 0.05, 0.3)
    models = [
        line_profiles.SectionModel("coarse", coarse, "susceptibility_si", "sensitivity_doi_index", 0.2),
        line_profiles.SectionModel("fine", fine, "susceptibility_si", "sensitivity_doi_index", 0.2),
    ]  # fmt: skip
    found = line_profiles.model_section(models, np.array([[25, 25, 25], [75, 75, 75], [500, 0, 0]]))
    assert list(found["model"]) == [0, 1, -1]
    assert found["value"][:2] == pytest.approx([0.01, 0.05])
    # Each cell's DOI index is read against its own model's level: resolved at or below 1.
    assert found["doi"][:2] == pytest.approx([0.5, 1.5])
    assert np.isnan(found["value"][2])
    # The cell holding each point, and each model's cells around the points, come with them
    # where a drawing asks for them.
    placed = line_profiles.model_section(models, np.array([[25, 25, 25], [75, 75, 75]]), cells=True)
    assert (placed["cell"] >= 0).all() and placed["value"] == pytest.approx([0.01, 0.05])
    for index, centre in ((0, [25.0, 25.0, 25.0]), (1, [75.0, 75.0, 75.0])):
        around = placed["around"][index]
        own = around.local(placed["cell"][index : index + 1])[0]
        assert own >= 0 and around.centre[own].tolist() == centre


def test_the_magnetic_panel_is_drawn_between_the_centres_of_the_cells_the_line_cuts(tmp_path):
    """The 3-D magnetic model under a line is drawn interpolated in three dimensions between the
    centres of its cells: the cell's own value at a centre, trilinear between, level with the
    outermost centres past them; its stretch is the cells'."""

    from types import SimpleNamespace

    import pyvista as pv

    from mining_pipeline.products.ip_section_display import DISPLAY_STEP_M
    from mining_pipeline.products.line_sheets import _magnetic_panel

    # 25 m cells along the line's easting, 900-1000 m up, the line through their centres.
    grid = pv.ImageData(
        dimensions=(9, 2, 5), spacing=(25.0,) * 3, origin=(E0 - 50.0, N0 - 12.5, 900.0)
    )
    centres = np.asarray(grid.cell_centers().points)
    grid.cell_data["susceptibility_si"] = 0.001 * (centres[:, 0] - E0) + 0.0001 * centres[:, 2]
    grid.cell_data["sensitivity_doi_index"] = np.full(grid.n_cells, 0.1)
    path = tmp_path / "model.vtu"
    grid.cast_to_unstructured_grid().save(str(path))
    model = line_profiles.SectionModel(
        "mag-r1", path, "susceptibility_si", "sensitivity_doi_index", 0.2
    )
    along = np.arange(0.0, 151.0, 50.0)
    stations = pd.DataFrame({"station_m": along, "easting": E0 + along, "northing": N0})
    sheet = SimpleNamespace(magnetic_models=[model], line=SimpleNamespace(stations=stations))
    x = np.arange(0.0, 150.1, DISPLAY_STEP_M)
    z = np.arange(902.5, 1000.0, DISPLAY_STEP_M)
    s = SimpleNamespace(
        x=x, z=z, ground=np.full(len(x), 1000.0), stations=stations.station_m.to_numpy(float)
    )
    spread = (float(x[0]), float(x[-1]))
    panel, used = _magnetic_panel(sheet, s, spread)  # ty: ignore[invalid-argument-type]
    assert panel is not None and used == ["mag-r1"]

    def chi(along, elevation):
        return 0.001 * along + 0.0001 * elevation

    def at(along, elevation):
        return panel.field[int(np.argmin(abs(z - elevation))), int(np.argmin(abs(x - along)))]

    # At a centre the cell's own value; between the centres the plane through them, here exact.
    assert at(62.5, 937.5) == chi(62.5, 937.5)
    assert at(50.0, 925.0) == pytest.approx(chi(50.0, 925.0))
    assert at(100.0, 960.0) == pytest.approx(chi(100.0, 960.0))
    # Past the top centres (987.5 m) each pixel is drawn level with them.
    assert at(62.5, 997.5) == pytest.approx(chi(62.5, 987.5))
    # The stretch is over the cells, as before.
    assert panel.scale.maximum <= float(np.max(grid.cell_data["susceptibility_si"]))
    # One model gives every pixel, so no outline marks where it is drawn.
    assert panel.models is not None
    assert set(np.unique(panel.models[np.isfinite(panel.models)])) == {0.0}
    # Under a ground 10 m above the model's top (1000 m), each column's uppermost cell is drawn
    # up to the ground, and nothing above it.
    high = np.arange(902.5, 1020.0, DISPLAY_STEP_M)
    raised = SimpleNamespace(**{**vars(s), "z": high, "ground": np.full(len(x), 1010.0)})
    lifted, _ = _magnetic_panel(sheet, raised, spread)  # ty: ignore[invalid-argument-type]
    assert lifted is not None
    gap = (high > 1000.0) & (high <= 1010.0)
    for along in (12.5, 62.5, 137.5):
        column = lifted.field[:, int(np.argmin(abs(x - along)))]
        assert column[gap] == pytest.approx(chi(along // 25.0 * 25.0 + 12.5, 987.5))
        assert np.isnan(column[high > 1010.0]).all() and np.isfinite(column[high <= 1010.0]).all()


def test_where_two_magnetic_models_meet_each_is_outlined_lettered_and_keyed(tmp_path):
    """Where a fine magnetic model lies inside a coarse one under a line, the magnetic section
    draws each pixel from the finest model there, never a blend, and marks where each model is
    drawn: a thin outline round each model's pixels, a letter in each part, and the key row
    naming the models by their letters."""

    from types import SimpleNamespace
    from typing import Any

    from mining_pipeline.products import map_sheets
    from mining_pipeline.products.ip_section_display import DISPLAY_STEP_M
    from mining_pipeline.products.line_sheet_panels import draw_section
    from mining_pipeline.products.line_sheets import _key, _magnetic_panel, _models_drawn

    # 50 m cells from 800 to 1000 m, and 10 m cells from 50 to 100 m along the line above 900 m.
    coarse = _cell_model(tmp_path / "coarse.vtu", (E0 - 50, N0 - 50, 800), 50, (5, 2, 4), 0.01, 0.1)
    fine = _cell_model(tmp_path / "fine.vtu", (E0 + 50, N0 - 20, 900), 10, (5, 4, 10), 0.05, 0.1)
    models = [
        line_profiles.SectionModel(name, path, "susceptibility_si", "sensitivity_doi_index", 0.2)
        for name, path in (("coarse", coarse), ("fine", fine))
    ]
    along = np.arange(0.0, 151.0, 50.0)
    stations = pd.DataFrame({"station_m": along, "easting": E0 + along, "northing": N0})
    sheet: Any = SimpleNamespace(magnetic_models=models, line=SimpleNamespace(stations=stations))
    x = np.arange(0.0, 150.1, DISPLAY_STEP_M)
    z = np.arange(802.5, 1000.0, DISPLAY_STEP_M)
    s: Any = SimpleNamespace(
        x=x, z=z, ground=np.full(len(x), 1000.0), stations=along,
        station_ground=np.full(len(along), 1000.0),
    )  # fmt: skip
    panel, used = _magnetic_panel(sheet, s, (float(x[0]), float(x[-1])))
    assert panel is not None and panel.models is not None and used == ["coarse", "fine"]
    assert panel.title.endswith("3-D magnetic models")

    def at(grid, chainage, elevation):
        return grid[int(np.argmin(abs(z - elevation))), int(np.argmin(abs(x - chainage)))]

    # Each pixel is the finest model's there, at its own cell's value: no blend at the seam.
    # Either side of the seam at 50 m, a pixel's width apart, the models' own values.
    pixels = [(75.0, 950.0, 1, 0.05), (10.0, 850.0, 0, 0.01), (52.5, 950.0, 1, 0.05)]
    pixels.append((47.5, 950.0, 0, 0.01))
    for chainage, elevation, model, value in pixels:
        assert at(panel.models, chainage, elevation) == model
        assert at(panel.field, chainage, elevation) == pytest.approx(value)
    assert np.array_equal(np.isfinite(panel.models), np.isfinite(panel.field))
    figure = map_sheets.new_sheet()
    axes = draw_section(
        figure, (0.1, 0.1, 0.7, 0.8), s, panel, x_limits=(x[0], x[-1]), window=(800.0, 1000.0),
        holes=None, bodies=[], label_holes=False,
    )  # fmt: skip
    letters = sorted(text.get_text() for text in axes.texts)
    assert letters == ["A", "B"]
    # Each model's pixels are outlined: the coarse model's round the fine one's, which it holds.
    assert len(axes.collections) >= 2
    drawing: Any = SimpleNamespace(
        sheet=SimpleNamespace(soils=pd.DataFrame(), populations=(), holes=pd.DataFrame()),
        panels=[panel], bodies=[], magnetic_used=used, section=s,
    )  # fmt: skip
    assert _models_drawn(drawing) == [("A", "coarse"), ("B", "fine")]
    handles, texts = _key(drawing)
    assert "edge of a magnetic model's cells, lettered" in [h.get_label() for h in handles]
    assert texts == ["magnetic models: A coarse, B fine"]
    # A body the line crosses is drawn in the outline every section draws a body in, a black
    # dotted line over a white casing (the owner's decision of 7 December 2026).
    from matplotlib.collections import LineCollection

    from mining_pipeline.products import section_panel

    body = {"from_m": 60.0, "to_m": 90.0, "depth_from_m": 20.0, "depth_to_m": 60.0, "number": 1}
    axes = draw_section(
        figure, (0.1, 0.1, 0.7, 0.8), s, panel, x_limits=(x[0], x[-1]), window=(800.0, 1000.0),
        holes=None, bodies=[body], label_holes=False,
    )  # fmt: skip
    dotted = [
        c
        for c in axes.collections
        if isinstance(c, LineCollection)
        and c.get_linewidth()[0] == section_panel.BODY_LINE_WIDTH
        and c.get_linestyle()[0][1] is not None
    ]
    (ring,) = dotted[0].get_segments()
    assert (ring[:, 0].min(), ring[:, 0].max()) == (60.0, 90.0)
    assert (ring[:, 1].min(), ring[:, 1].max()) == (940.0, 980.0)


def test_a_grid_is_read_cell_by_cell_under_the_line(tmp_path):
    from rasterio.transform import from_origin

    values = np.arange(12, dtype="float32").reshape(3, 4)
    grid = write_raster(
        tmp_path / "grid.tif", values, crs=EPSG, transform=from_origin(E0, N0 + 30, 10.0, 10.0),
        nodata=-9999.0,
    )  # fmt: skip
    found = line_profiles.grid_profile(grid, [E0 + 5, E0 + 35, E0 + 99], [N0 + 25, N0 + 5, N0])
    assert found[:2] == pytest.approx([0.0, 11.0])
    assert np.isnan(found[2])


def _magnetic_run(root: Path) -> Path:
    """A magnetics run holding both a residual-field grid over the line and the scalar model of
    one walking block: 0.04 SI under stations 200-300 above 900 m, 0.001 elsewhere, resolved
    (reference-pair index 0.1) above 900 m."""

    import pyvista as pv
    from rasterio.transform import from_origin

    run = root / "runs" / "mag" / "phases" / "11" / "scientific"
    scope = run / "inversion" / "block_GROUND_B01"
    scope.mkdir(parents=True)
    grid = pv.ImageData(
        dimensions=(41, 9, 15), spacing=(25.0, 25.0, 25.0), origin=(E0 - 250.0, N0 - 100.0, 650.0)
    )
    centres = np.asarray(grid.cell_centers().points)
    body = (centres[:, 0] > E0 + 200) & (centres[:, 0] < E0 + 300) & (centres[:, 2] > 900)
    grid.cell_data["susceptibility_si"] = np.where(body, 0.04, 0.001)
    grid.cell_data["doi_index"] = np.where(centres[:, 2] > 900, 0.1, 0.9)
    grid.cell_data["sensitivity_doi_index"] = grid.cell_data["doi_index"]
    grid.cell_data["depth_below_surface_m"] = GROUND - centres[:, 2]
    grid.cast_to_unstructured_grid().save(
        str(scope / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu")
    )
    (scope / "block_GROUND_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "mesh": {"depth_core_m": 300.0},
                "depth_of_investigation": {
                    "status": "ESTIMATED", "threshold": 0.2, "basis": "reference_pair",
                },
                "model_quality": {"scalar": {"status": "FIT_TARGET_REACHED"}},
            }
        ),
        encoding="utf-8",
    )  # fmt: skip
    (run / "TEST_Phase11_Magnetic_Campaign_Manifest_v01.json").write_text("{}", "utf-8")
    field = 100.0 * np.sin(np.arange(80) / 8.0)[None, :].repeat(40, axis=0)
    write_raster(
        run / "TEST_Phase11_Ground_Magnetic_residual_tmi_v01.tif", field.astype("float32"),
        crs=EPSG, transform=from_origin(E0 - 100.0, N0 + 200.0, 10.0, 10.0), nodata=-9999.0,
    )  # fmt: skip
    (run / "Operation_Facts.json").write_text(
        json.dumps({"operation": "magnetics.process"}), encoding="utf-8"
    )
    return run


def _geology_run(root: Path) -> Path:
    run = root / "geology"
    package = run / "package"
    package.mkdir(parents=True)
    (run / "Operation_Facts.json").write_text(
        json.dumps({"operation": "geology.package"}), encoding="utf-8"
    )
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"source": ["mapped fault", "mapped contact"], "title": ["map", "map"], "line": ["a", "b"]},
        geometry=[
            LineString([(E0 + 140, N0 - 80), (E0 + 160, N0 + 80)]),
            LineString([(E0 + 300, N0 - 80), (E0 + 300, N0 + 80)]),
        ],
        crs=EPSG,
    ).to_file(package / "Test_licence_Geology.gpkg", layer="traces")
    (package / "Test_licence_Geology_Index.json").write_text("{}", encoding="utf-8")
    return run


def _database_run(root: Path) -> Path:
    """Two vertical holes: H1 at station 300, 10 m north of the line; H2 200 m north of it."""

    run = root / "database"
    (run / "csv").mkdir(parents=True)
    pd.DataFrame(
        {
            "hole_id": ["H1", "H2"],
            "easting": [E0 + 300.0, E0 + 300.0],
            "northing": [N0 + 10.0, N0 + 200.0],
            "elevation_m": [GROUND, GROUND],
            "azimuth_deg": [0.0, 0.0],
            "dip_deg": [90.0, 90.0],
            "length_m": [80.0, 80.0],
        }
    ).to_csv(run / "csv" / "Collars.csv", index=False)
    (run / "Drillhole_Database.json").write_text("{}", encoding="utf-8")
    (run / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.database"}), encoding="utf-8"
    )
    return run


def _runs(tmp_path: Path) -> dict[str, Path]:
    from mining_pipeline.engine.workflows.assay_process import execute as assays
    from tests.helpers.assays import laboratory

    licence = deposit_runs.licence(tmp_path, PRIORS)
    targets = [
        ("area", "Area A", "Area A", box(E0 - 100, N0 - 50, E0 + 600, N0 + 50), 0.0, 200.0,
         {"ip": ["chargeable_conductive"]}),
        ("body", "ip-3d IP3D-01", "Area A", box(E0 + 100, N0 - 20, E0 + 180, N0 + 20), 20.0,
         60.0, {"ip": ["chargeable_conductive"]}),
        ("body", "far", "Area A", box(E0 + 100, N0 + 300, E0 + 180, N0 + 340), 20.0, 60.0,
         {"ip": ["chargeable_conductive"]}),
    ]  # fmt: skip
    assays(laboratory(tmp_path / "lab"), tmp_path / "assay_run")
    return {
        "licence": licence,
        "ip_run": _ip_run(tmp_path, "L1"),
        "volume_run": _volume_run(tmp_path),
        "magnetic_run": _magnetic_run(tmp_path),
        "assay_run": tmp_path / "assay_run",
        "geology_run": _geology_run(tmp_path),
        "database_run": _database_run(tmp_path),
        "hypotheses_run": deposit_runs.hypotheses_run(tmp_path / "hypotheses", licence, targets),
    }


def _specification(tmp_path: Path, **changes) -> Path:
    area = tmp_path / "area.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["A"]}, geometry=[box(E0 - 100, N0 - 50, E0 + 600, N0 + 50)], crs=EPSG
    ).to_file(area)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"code": ["D1ul", "Q"]},
        geometry=[
            box(E0 - 200, N0 - 200, E0 + 250, N0 + 200),
            box(E0 + 250, N0 - 200, E0 + 700, N0 + 200),
        ],
        crs=EPSG,
    ).to_file(tmp_path / "geology.gpkg")
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]}, geometry=[box(E0 - 300, N0 - 300, E0 + 800, N0 + 400)], crs=EPSG
    ).to_file(tmp_path / "licence.gpkg")
    spec = {
        "project": "Test licence",
        "epsg": EPSG,
        "boundary": "licence.gpkg",
        "detail_areas": [{"name": "Area A", "path": area.name, "lines": ["L1"]}],
        "corridor": {"half_width_m": 25.0, "basis": "half the 50 m sample spacing"},
        "hypotheses": "test_deposit_priors.json",
        "soils": {"populations": ["assay/soil"], "models": 1, "basis": "the laboratory soils"},
        "geology": [{"title": "Licence map", "path": "geology.gpkg", "unit": "code"}],
        **changes,
    }
    path = tmp_path / "line_sheets.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def _record_notes(monkeypatch) -> list[str]:
    """Every note set on a sheet from now on, the sheets' own and the Methods sheet's."""

    from mining_pipeline.products import map_sheets

    notes: list[str] = []
    original = map_sheets.wrapped

    def wrapped(figure, lines, **kwargs):
        notes.extend(str(line) for line in lines)
        return original(figure, lines, **kwargs)

    monkeypatch.setattr(map_sheets, "wrapped", wrapped)
    return notes


def _said(notes: list[str], start: str, end: str) -> str:
    """What the notes say from the first ``start`` to the end of the first ``end`` after it."""

    text = " ".join(note.strip() for note in notes)
    begin = text.index(start)
    return text[begin : text.index(end, begin) + len(end)]


@pytest.fixture
def drawn(tmp_path, monkeypatch):
    from mining_pipeline.engine.workflows.line_sheets import execute

    runs = _runs(tmp_path)
    out = tmp_path / "out"
    notes = _record_notes(monkeypatch)
    result = execute(
        _specification(tmp_path),
        out,
        ip_runs=[runs["ip_run"]],
        ip_volume_runs=[runs["volume_run"]],
        magnetic_runs=[runs["magnetic_run"]],
        assay_runs=[runs["assay_run"]],
        geology_run=runs["geology_run"],
        database_run=runs["database_run"],
        hypotheses_run=runs["hypotheses_run"],
    )
    facts = json.loads((out / "package" / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    return result, facts, out / "package", runs, notes


def test_each_line_stacks_what_every_run_holds_under_it(drawn):
    result, facts, package, runs, notes = drawn
    assert result["lines"] == ["L1"] and result["areas"] == {"L1": "Area A"}
    (line,) = facts["lines"]
    # From the top: the magnetic model, then the 2.5-D chargeability and resistivity. The joint
    # 3-D model is named, not drawn: the IP 3-D package draws it beside the 2.5-D model, so its
    # files are not among the inputs drawn.
    assert [panel["panel"] for panel in line["panels"]] == [
        "magnetic", "chargeability_2d", "resistivity_2d",
    ]  # fmt: skip
    assert line["joint_3d_model"] == "ip-3d"
    assert not any("IP_3D_Chargeability_Model" in item["path"] for item in facts["inputs"])
    # The notes stand on their own sheets ahead of the line's, drawn for the package's PDF and
    # again for its area's: what every sheet draws, then each line's record opening with its name.
    assert facts["pages"][0].endswith("_Notes.png") and line["sheet"].endswith("Line_L1.png")
    assert {"What each sheet draws", "Each line"} <= set(notes)
    assert _said(notes, "L1 (Area A): ", "elevation").startswith("L1 (Area A): Sections ")
    joint = _said(notes, "Joint 3-D model of L1, run ip-3d", "chargeability.")
    assert joint.endswith(
        "in the IP 3-D package, not here; its bodies are outlined on the 2.5-D chargeability."
    )
    assert not any("3-D panels" in note for note in notes)
    # The line's 2.5-D model names how its chargeable threshold is shown.
    assert "mV/V, the run's chargeable threshold" in _said(notes, "2.5-D model, run", "threshold")
    assert line["magnetic_models"] == ["mag GROUND_B01 SCALAR"]
    assert set(line["magnetic_grids"]) == {"residual_tmi"}
    # The units under the line from the declared map and the fault crossing it; the contact is
    # the strip's own unit boundary.
    (geology,) = line["geology"]
    assert [item["unit"] for item in geology["intervals"]] == ["D1ul", "Q"]
    assert [round(item["chainage_m"]) for item in line["structures"]] == [150]
    # The joint 3-D model's body the line crosses is numbered and outlined on the 2.5-D
    # chargeability, its one panel; the far one is not drawn.
    (body,) = line["bodies"]
    assert body["target"] == "ip-3d IP3D-01" and body["number"] == 1
    assert body["panel"] == "chargeability_2d"
    assert (body["from_m"], body["to_m"]) == (
        pytest.approx(100.0, abs=1),
        pytest.approx(180.0, abs=1),
    )
    # It is keyed by its two leading deposit models (barren ground is the reference), each with
    # its rank and its Bayes factor against barren ground, as the run reports them.
    assert body["leading_label"] and body["next_label"]
    assert body["leading_rank"] < body["next_rank"] and body["leading_bayes_factor"] > 0
    assert "Barren" not in body["leading_label"] + body["next_label"]
    assert [item["rank"] for item in line["ranking"]] == [1, 2, 3]
    # Only the hole in the corridor is placed on the section, at its station and offset.
    assert line["holes"] == ["H1"]
    holes = pd.read_csv(package / "tables" / "holes.csv")
    assert (holes.chainage_m.iloc[0], holes.offset_m.iloc[0]) == (
        pytest.approx(300.0),
        pytest.approx(10.0),
    )
    assert facts["runs"]["hypotheses"] == "hypotheses" and facts["runs"]["database"] == "database"
    assert facts["corridor"] == {"half_width_m": 25.0, "basis": "half the 50 m sample spacing"}
    assert str(runs["ip_run"] / "inversion" / "IP_2D" / "IP_Collection.json") in {
        item["path"] for item in facts["inputs"]
    }


def test_a_line_the_joint_model_fitted_for_resistivity_only_is_named_so(tmp_path, monkeypatch):
    from mining_pipeline.engine.workflows.line_sheets import execute

    notes = _record_notes(monkeypatch)
    spec = _specification(tmp_path, soils=None, hypotheses=None, geology=[])
    out = tmp_path / "out"
    volume = _volume_run(tmp_path, ("L1", "L2"), resistivity_only=("L1",))
    execute(spec, out, ip_runs=[_ip_run(tmp_path, "L1")], ip_volume_runs=[volume])
    facts = json.loads((out / "package" / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    (line,) = facts["lines"]
    assert line["joint_3d_model"] == "ip-3d"
    joint = _said(notes, "Joint 3-D model of L1, L2, run ip-3d", "not here")
    assert "it fitted L1's readings for resistivity only. It is drawn beside" in joint
    assert "chargeable threshold" not in joint
    assert _said(notes, "It is drawn beside", "here.").endswith("IP 3-D package, not here.")


def test_the_soils_are_the_corridors_results_of_the_areas_leading_models_suites(drawn):
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.products.deposit_hypotheses import read_results

    _result, facts, package, runs, _notes = drawn
    (line,) = facts["lines"]
    rankings = read_results(runs["hypotheses_run"]).rankings
    leading = rankings[(rankings.kind == "area") & (rankings["rank"] == 1)].model.iloc[0]
    suite = load_licence(runs["licence"]).suites[leading]
    measured = ("Cu", "Mo", "Zn", "Au")
    assert line["soils"]["elements"] == [element for element in suite if element in measured]
    assert "pathfinder suites" in line["soils"]["element_basis"]
    # The first row of stations lies on the line; the next, 50 m north, beyond the 25 m corridor.
    assert line["soils"]["samples"] == 10
    results = pd.read_csv(package / "tables" / "soil_results.csv")
    assert results.offset_m.abs().max() <= 25.0
    assert set(results.population) == {"assay/soil"}
    assert {"fence_ppm", "fence_rule", "chainage_m"} <= set(results.columns)


def test_every_section_of_a_sheet_is_at_one_true_scale_over_one_elevation_window(drawn):
    from mining_pipeline.products.ip_section_display import line_views
    from mining_pipeline.products.line_sheet_panels import (
        AXIS_IN,
        FOOTER_IN,
        GAP_IN,
        RIGHT_IN,
        layout,
    )
    from mining_pipeline.products.section_frame import LEFT, RIGHT

    _result, facts, _package, _runs, _notes = drawn
    (line,) = facts["lines"]
    low, high = line["elevation_m"]
    # The window reaches a tenth of itself below the deepest DOI of the 2.5-D sections: the
    # chargeability's, the base of the 25 m cells its index admits, 75 m below the flat ground.
    assert low == pytest.approx(GROUND - 75.0 - 0.1 * 75.0) and high > GROUND
    # A 500 m line over a window of about 100 m fits the page's width: some 1:2,000.
    assert 1_000 < line["scale_denominator"] < 5_000
    size = (11.69, 8.27)
    place = layout(size, profiles=[("strip", 0.3), ("field", 0.8)], sections=3)
    # Every slot spans the panels' full width, and the sections share the height left.
    assert {rect[2] for rect in [*place.rects.values(), *place.sections]} == {place.sections[0][2]}
    assert {rect[3] for rect in place.sections} == {place.sections[0][3]}
    # No column stands beside the panels: they reach the room for their names and colour bars
    # at the page's right margin. A key row lies across the page under the chainage axis, its
    # height taken from the sections.
    assert sum(place.sections[0][::2]) == pytest.approx(RIGHT - RIGHT_IN / size[0])
    keyed = layout(size, profiles=[("strip", 0.3), ("field", 0.8)], sections=3, key_in=0.4)
    assert keyed.key == pytest.approx((LEFT, FOOTER_IN / size[1], RIGHT - LEFT, 0.4 / size[1]))
    assert keyed.sections[-1][1] == pytest.approx((FOOTER_IN + 0.4 + AXIS_IN + GAP_IN) / size[1])
    assert keyed.sections[0][3] == pytest.approx(place.sections[0][3] - 0.4 / 3 / size[1])
    width, height = place.sections[0][2] * size[0], place.sections[0][3] * size[1]
    # A short deep section and a long shallow one take the same whole slot, each at its own
    # true scale: the short one running on past both its line's ends alike, the long one
    # spanning its line and showing more below its window.
    for x_span, z_span in ((300.0, 400.0), (5000.0, 100.0)):
        window = (-10.0, x_span - 10.0, 1000.0 - z_span, 1000.0)
        ((x0, x1, z0, z1),) = line_views([window], [place.sections[0]], size)
        assert z1 == 1000.0 and x0 <= -10.0 and x1 >= x_span - 10.0
        assert -10.0 - x0 == pytest.approx(x1 - (x_span - 10.0))
        assert (x1 - x0) / width == pytest.approx((z1 - z0) / height)
        assert z1 - z0 >= z_span - 1e-9
        assert (x1 - x0 > x_span + 1.0) == (x_span == 300.0)
        assert (z1 - z0 > z_span + 1.0) == (x_span == 5000.0)


@pytest.mark.parametrize("deep", [False, True])
def test_every_panel_takes_the_page_s_width_however_long_and_deep_the_line(
    tmp_path, monkeypatch, deep
):
    from mining_pipeline.engine.workflows.line_sheets import execute
    from mining_pipeline.products import sheet_package
    from mining_pipeline.products.line_sheet_panels import LEFT_IN, RIGHT_IN, SOILS_MIN_IN
    from mining_pipeline.products.section_frame import RIGHT
    from tests.helpers.sheets import a4_landscape, record

    panels = record(monkeypatch)
    labels: dict[str, list[str]] = {}
    texts: dict[str, list[str]] = {}
    saving = sheet_package.save_sheet

    def keeping_labels(figure, destination, **kwargs):
        labels[destination.name] = [axes.get_xlabel() for axes in figure.axes]
        texts[destination.name] = [text.get_text() for text in figure.texts]
        return saving(figure, destination, **kwargs)

    monkeypatch.setattr(sheet_package, "save_sheet", keeping_labels)
    window = {"depth_m": 400.0} if deep else {}
    spec = _specification(tmp_path, soils=None, hypotheses=None, geology=[], **window)
    out = tmp_path / "out"
    volumes = [_volume_run(tmp_path)] if deep else []
    execute(spec, out, ip_runs=[_ip_run(tmp_path, "L1")], ip_volume_runs=volumes)
    facts = json.loads((out / "package" / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    (line,) = facts["lines"]
    assert all(a4_landscape(pdf) for pdf in (out / "package").glob("*.pdf"))
    stack = [p for p in panels if "Line_L1" in p.sheet and abs(p.slot[0] - LEFT_IN) < 0.01]
    sections = stack[3:]
    # A joint 3-D model adds no section: the IP 3-D package draws it.
    assert len(sections) == 2
    # The soils, one row here, take only the height their colour bar and key need.
    assert stack[1].drawn[3] == pytest.approx(SOILS_MIN_IN)
    # Every panel of a sheet is as wide as its sections, at most as wide as the page allows,
    # every section is one size and none is shrunk to its content.
    across = 11.69 * RIGHT - LEFT_IN - RIGHT_IN
    assert len({round(p.drawn[2], 2) for p in stack}) == 1 and stack[0].drawn[2] <= across + 0.01
    assert len({round(p.drawn[3], 2) for p in sections}) == 1
    assert not any(p.shrunk for p in stack)
    (x0, x1, z0, z1), (_, _, width, height) = sections[0].limits, sections[0].drawn
    assert (x1 - x0) / width == pytest.approx((z1 - z0) / height)
    start, end = line["chainage_m"]
    low, _high = line["elevation_m"]
    # Every panel shows the same stretch of the line, the line's electrode spread and, where
    # the window sets the scale, as much again past both its ends alike.
    assert {(round(p.limits[0], 2), round(p.limits[1], 2)) for p in stack} == {
        (round(x0, 2), round(x1, 2))
    }
    first, last = start - DISPLAY / 2, end + DISPLAY / 2
    assert x0 <= first + 1e-6 and x1 >= last - 1e-6
    assert first - x0 == pytest.approx(x1 - last, abs=1e-6)
    # The chainage axis states the sheet's true scale, coordinate system and datum, and no
    # paragraph of notes stands on the sheet: they are on the notes sheets ahead of it.
    page = next(name for name in labels if name.endswith("Line_L1.png"))
    (stated,) = [label for label in labels[page] if "true scale" in label]
    assert stated.startswith("chainage along L1 (m); true scale 1:")
    assert f"EPSG:{EPSG}, elevations above EGM2008" in stated
    assert f"1:{line['scale_denominator']:,.0f}," in stated
    assert not any(len(text) > 200 for text in texts[page])
    # Whatever the line's window, its panels take the page's whole width.
    assert width == pytest.approx(across, abs=0.01)
    if not deep:
        # Two sections over a window some 100 m deep: the line fills the page's width, and the
        # panel shows more below the window, under its DOI line.
        assert x1 - x0 == pytest.approx(end - start + DISPLAY) and z0 < low
    else:
        # Two sections over a window to the model's foot: the window sets the scale, and the
        # panels run on past both the line's ends, hatched there as holding no model.
        assert z0 == pytest.approx(low, abs=0.1) and x1 - x0 > end - start + DISPLAY + 10.0


def test_a_line_sheet_section_is_drawn_in_full_colour_below_its_doi_line():
    from types import SimpleNamespace

    from mining_pipeline.products import color_ramps, map_sheets
    from mining_pipeline.products.line_sheet_panels import draw_section

    x, z = np.arange(0.0, 100.0, 2.5), np.arange(700.0, 800.0, 2.5)
    field = np.tile(np.linspace(1.0, 10.0, len(z))[:, None], (1, len(x)))
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("chargeability", unit="mV/V"), field
    )
    s = SimpleNamespace(
        x=x, z=z, ground=np.full(len(x), 797.5), stations=x[::4],
        station_ground=np.full(len(x[::4]), 797.5),
    )  # fmt: skip
    # The threshold's contour is drawn only above the DOI, where 8 mV/V lies.
    panel = SimpleNamespace(
        field=field, scale=scale, doi=np.full(len(x), 760.0), threshold=8.0, title="L1",
        models=None, base=None, unmodelled=None,
    )  # fmt: skip
    figure = map_sheets.new_sheet()
    axes = draw_section(
        figure, (0.1, 0.1, 0.7, 0.8), s, panel, x_limits=(0.0, 100.0),
        window=(700.0, 800.0), holes=None, bodies=[], label_holes=False,
    )  # fmt: skip
    image = np.asarray(axes.images[0].get_array())
    assert (image[..., 3] == 255).all()
    assert np.array_equal(image, color_ramps.colourize(field, scale))
    # The section and its threshold contour show only below the ground line, at 797.5 m.
    assert axes.collections
    for artist in (axes.images[0], *axes.collections[:1]):
        clip = artist.get_clip_path().get_fully_transformed_path()
        for elevation, inside in ((797.4, True), (797.6, False)):
            assert clip.contains_point(axes.transData.transform((50.0, elevation))) == inside


def test_the_package_is_filed_by_the_licence_project_under_targeting(drawn):
    from pypdf import PdfReader

    from mining_pipeline.products import licence_project

    _result, facts, package, _runs, _notes = drawn
    assert len(PdfReader(package / facts["pdf"]).pages) >= 3
    assert facts["area_pdfs"] == {"Area A": f"{STEM}_Area_A.pdf"}
    page = PdfReader(package / facts["pdf"]).pages[0]
    width, height = float(page.mediabox.width), float(page.mediabox.height)
    assert (round(width * 25.4 / 72), round(height * 25.4 / 72)) == (297, 210)
    filed = licence_project.read_package(package)
    assert (filed.kind, filed.category) == ("line sheets", "Targeting")
    layers = {name for name, _ in pyogrio.list_layers(package / f"{STEM}.gpkg")}
    assert {"lines", "corridors", "body_crossings", "soil_samples", "licence"} <= layers
    for name in ("lines", "colour_scales", "units", "structures", "bodies", "holes"):
        assert (package / "tables" / f"{name}.csv").is_file(), name
    assert any(item["path"].endswith(".vtu") for item in facts["inputs"])


def test_a_line_without_soils_magnetics_or_3d_model_draws_what_it_has(tmp_path):
    from mining_pipeline.engine.workflows.line_sheets import execute

    spec = _specification(tmp_path, soils=None, hypotheses=None, geology=[])
    out = tmp_path / "out"
    execute(spec, out, ip_runs=[_ip_run(tmp_path, "L1")])
    facts = json.loads((out / "package" / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    (line,) = facts["lines"]
    assert [panel["panel"] for panel in line["panels"]] == ["chargeability_2d", "resistivity_2d"]
    assert line["soils"]["elements"] == [] and line["bodies"] == [] and line["holes"] == []


def test_a_north_south_lines_plan_stands_beside_the_panels_at_a_readable_scale():
    """Nudengiin Khar's north-south lines drew their plan as a thumbnail in the band of the
    titles, a square the band's height at about 1:60,000, its title off the page and its scale
    bar's numbers over each other (documents audit of 5 December 2026). Such a line's plan
    reaches down beside the panels' names and colour bars, the panels leaving it room; an
    east-west line keeps its plan in the band, the panels the page's width."""

    from mining_pipeline.products import line_sheet_panels as panels
    from mining_pipeline.products import map_sheets, section_frame

    def corridor(line):
        return line.buffer(50.0, cap_style="flat")

    north = LineString([(E0, N0), (E0, N0 + 1_600.0)])
    east = LineString([(E0, N0), (E0 + 1_600.0, N0)])
    least = panels.PLAN_LEAST_IN
    tall = panels.plan_size(north, corridor(north), panels.PLAN_IN, least)
    wide = panels.plan_size(east, corridor(east), panels.PLAN_IN, least)
    assert tall.beside and not wide.beside
    assert wide.height == section_frame.band_height_in() and tall.height <= panels.PLAN_TALL_IN
    assert tall.width >= least

    def inches_per_metre(stretch, size) -> float:
        west, east_, south, north_ = panels.plan_frame(stretch, corridor(stretch))
        return min(size.width / (east_ - west), size.height / (north_ - south))

    # The band alone would draw the north-south line's plan at the band's height.
    west, east_, south, north_ = panels.plan_frame(north, corridor(north))
    band = section_frame.band_height_in() / (north_ - south)
    assert inches_per_metre(north, tall) > 3.0 * band
    # The panels leave the plan its width and a gap only where it stands beside them.
    assert panels.plan_room_in(east, corridor(east), least) == 0.0
    assert panels.plan_room_in(north, corridor(north), least) == pytest.approx(
        least + panels.PLAN_GAP_IN
    )
    # Both stand at the top right of the page, their tops on the top of the page's title.
    width_in, height_in = map_sheets.SHEET_SIZE_IN
    for size in (tall, wide):
        left, bottom, width, height = panels.plan_rect(size)
        assert left + width == pytest.approx(section_frame.RIGHT)
        assert (1.0 - bottom - height) * height_in == pytest.approx(map_sheets.TITLE_TOP_IN)
        assert bottom > section_frame.FOOTER_IN / height_in


def test_a_band_plan_takes_the_height_of_its_corridor_not_of_its_length():
    """Zuun's 3.8 km lines drew their plans in the band of the titles, each over a frame with a
    margin of 6 % of the line's length above and below its 500 m corridor: some 950 m of ground
    in the band's height. A plan's frame keeps a margin either way of 6 % of its ground's own
    extent that way."""

    from mining_pipeline.products import line_sheet_panels as panels
    from mining_pipeline.products import section_frame

    stretch = LineString([(E0, N0), (E0 + 3_750.0, N0 + 100.0)])
    corridor = stretch.buffer(200.0, cap_style="flat")
    west, south, east, north = corridor.union(stretch).bounds
    frame = panels.plan_frame(stretch, corridor)
    assert frame[3] - frame[2] == pytest.approx((north - south) * 1.12)
    assert frame[1] - frame[0] == pytest.approx((east - west) * 1.12)
    size = panels.plan_size(stretch, corridor, 0.0)
    assert not size.beside and size.height == section_frame.band_height_in()
    scale = min(size.width / (frame[1] - frame[0]), size.height / (frame[3] - frame[2]))
    # At 1:55,000 or larger: with the old margin a band this high drew it at about 1:80,000.
    assert 39.37 / scale < 55_000


def test_a_north_south_line_whose_panels_fill_their_width_keeps_its_plan_beside_them(
    monkeypatch,
):
    """Drawn alone, TD-IP-03's panels filled the width left beside its plan, and the room the
    plan was then given, measured back from the panels' width as a share of the page, came out
    a hair under the plan's least width, so the plan fell back into the band of the titles as a
    thumbnail. The plan has at least the room the panels left it."""

    from types import SimpleNamespace
    from typing import Any, cast

    from mining_pipeline.products import line_sheet_panels as panels
    from mining_pipeline.products import line_sheets, map_sheets

    stretch = LineString([(E0, N0), (E0 + 500.0, N0 + 1_600.0)])
    corridor = stretch.buffer(50.0, cap_style="flat")
    least = panels.PLAN_LEAST_IN
    need = panels.plan_room_in(stretch, corridor, least)
    assert need > 0.0
    drawn = []
    monkeypatch.setattr(line_sheets, "_plan_path", lambda d: stretch)
    monkeypatch.setattr(panels, "draw_plan", lambda figure, rect, **kwargs: drawn.append(rect))
    for across in np.linspace(0.55, 0.8, 26):
        context = SimpleNamespace(
            layout=SimpleNamespace(sections=[(0.06, 0.1, across, 0.2)]), epsg=EPSG, traces={},
            areas=[], geology=[],
        )  # fmt: skip
        drawing = SimpleNamespace(
            sheet=SimpleNamespace(
                corridor=corridor, soils=pd.DataFrame(), holes=pd.DataFrame(), area=None,
                line=SimpleNamespace(line_id="L1"),
            ),
            section=SimpleNamespace(x=np.array([0.0, 1_670.0])), along=(0.0, 1_670.0),
            width=across - need / map_sheets.SHEET_SIZE_IN[0], bodies=[],
        )  # fmt: skip
        line_sheets._plan(cast(Any, context), cast(Any, drawing), None)
    tall = panels.plan_rect(panels.plan_size(stretch, corridor, least, least))
    assert drawn and all(rect == pytest.approx(tall) for rect in drawn)


def test_a_plans_title_and_scale_bar_stand_left_of_it_and_its_chainages_inside_it():
    """TD-IP-03's plan wrote its title over it, 2 mm from the page's top edge, and its start's
    chainage, -250, under the scale bar in its lower left corner (documents audit of 5 December
    2026), and a plan in the band of the titles is filled by its corridor from top to bottom.
    The plan's title and its scale bar stand left of it, the bar a round distance at the plan's
    own scale; each end's chainage is written inside the plan."""

    from matplotlib import pyplot
    from matplotlib.text import Text

    from mining_pipeline.products import line_sheet_panels as panels
    from mining_pipeline.products import map_sheets

    empty = pd.DataFrame({"easting": [], "northing": []})
    width_in, height_in = map_sheets.SHEET_SIZE_IN
    for stretch in (
        LineString([(E0, N0), (E0 + 500.0, N0 + 1_600.0)]),
        LineString([(E0, N0), (E0 + 3_750.0, N0 + 100.0)]),
    ):
        corridor = stretch.buffer(50.0, cap_style="flat")
        size = panels.plan_size(stretch, corridor, panels.PLAN_IN)
        rect = panels.plan_rect(size)
        frame = panels.plan_frame(stretch, corridor, rect[2] * width_in / (rect[3] * height_in))
        figure = map_sheets.new_sheet()
        start, end = stretch.coords[0], stretch.coords[-1]
        panels.draw_plan(
            figure, rect, frame=frame, epsg=EPSG, stretch=stretch, corridor=corridor,
            others=[], areas=[], layers=[], area=None, samples=empty, collars=empty, bodies=[],
            ends=[(start, "-250"), (end, "1400")],
        )  # fmt: skip
        (axes,) = figure.axes
        figure.canvas.draw()
        renderer = figure.canvas.get_renderer()
        plan = axes.get_window_extent(renderer)
        title, *numbers = figure.texts
        assert title.get_text() == panels.plan_title(EPSG)
        written = [text.get_window_extent(renderer) for text in figure.texts]
        bar = [shape.get_window_extent(renderer) for shape in figure.artists]
        assert len(numbers) == 2 and len(bar) == 4
        assert all(box.x1 < plan.x0 and not box.overlaps(plan) for box in [*written, *bar])
        # The title's top is the plan's, the scale bar under it.
        assert written[0].y1 == pytest.approx(plan.y1, abs=1.0)
        assert all(box.y1 <= written[0].y0 for box in [*written[1:], *bar])
        # The bar is as long as its distance at the plan's scale.
        metres = float(numbers[0].get_text().split()[0]) * (
            1000.0 if numbers[0].get_text().endswith("km") else 1.0
        )
        length = (bar[-1].x1 - bar[0].x0) / figure.dpi
        assert length == pytest.approx(metres * rect[2] * width_in / (frame[1] - frame[0]), 0.02)
        chainages = [
            Text.get_window_extent(text, renderer)
            for text in axes.findobj(Text)
            if text.get_text() in ("-250", "1400")
        ]
        assert len(chainages) == 2
        assert all(plan.contains(box.x0, box.y0) and plan.contains(box.x1, box.y1)
                   for box in chainages)  # fmt: skip
        pyplot.close(figure)


def test_every_part_of_a_line_sheet_keeps_inside_the_pages_margins(tmp_path, monkeypatch):
    """TD-IP-03's sheet wrote its plan's title 2 mm from the page's top edge, the plan's frame
    above the page's title, and its geology rows' names from 1.5 mm in from the page's left
    edge, where most printers print nothing (documents audit of 5 December 2026). Every part of
    a line sheet keeps inside the margins its titles and footer keep: of an east-west line,
    whose plan stands in the band of the titles, and of a north-south line, whose plan stands
    beside the panels, with a long geology map's name beside the strip."""

    from mining_pipeline.engine.workflows.line_sheets import execute
    from mining_pipeline.products import map_sheets, section_frame
    from tests.helpers.sheets import record, record_margins

    margins = record_margins(monkeypatch, "Line sheets |")
    panels = record(monkeypatch)
    title = "Nudengiin Khar 1:30,000 geological map of the licence, the contractor's compilation"
    spec = _specification(
        tmp_path, soils=None, hypotheses=None,
        geology=[{"title": title, "path": "geology.gpkg", "unit": "code"}],
    )  # fmt: skip
    runs = [_ip_run(tmp_path, "L1"), _ip_run(tmp_path, "L2", north=True)]
    execute(spec, tmp_path / "out", ip_runs=runs)
    pages = {name: found for name, found in margins.items() if "_Line_L" in name}
    assert len(pages) == 2
    assert pages == {name: [] for name in pages}
    # Each plan's top is on the top of the page's title: the band's height for the east-west
    # line, taller beside the panels for the north-south one.
    width_in, height_in = map_sheets.SHEET_SIZE_IN
    plans = {
        p.sheet: p
        for p in panels
        if p.sheet in pages and p.equal
        and p.drawn[0] + p.drawn[2] == pytest.approx(section_frame.RIGHT * width_in, abs=0.01)
    }  # fmt: skip
    assert len(plans) == 2
    for sheet, plan in plans.items():
        assert height_in - plan.drawn[1] - plan.drawn[3] == pytest.approx(
            map_sheets.TITLE_TOP_IN, abs=0.01
        )
        band = plan.drawn[3] == pytest.approx(section_frame.band_height_in(), abs=0.01)
        assert band == sheet.endswith("Line_L1.png")


def test_an_areas_document_carries_the_notes_of_its_own_lines_alone(tmp_path):
    """Altan Jim's line sheets carried the notes of all 30 of the licence's lines, not in line
    order (documents audit of 5 December 2026). An area's document carries the notes of its
    own lines alone, in their order; the package's document carries every line's."""

    from pypdf import PdfReader

    from mining_pipeline.engine.workflows.line_sheets import execute

    second = tmp_path / "area_b.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["B"]}, geometry=[box(E0 - 100, N0 + 250, E0 + 600, N0 + 350)], crs=EPSG
    ).to_file(second)
    spec = _specification(tmp_path, soils=None, hypotheses=None, geology=[])
    declared = json.loads(spec.read_text(encoding="utf-8"))
    declared["detail_areas"].append({"name": "Area B", "path": second.name, "lines": ["L2"]})
    spec.write_text(json.dumps(declared), encoding="utf-8")
    out = tmp_path / "out"
    runs = [_ip_run(tmp_path, "L1"), _ip_run(tmp_path, "L2", northing=N0 + 300.0)]
    execute(spec, out, ip_runs=runs)
    facts = json.loads((out / "package" / f"{STEM}_Facts.json").read_text(encoding="utf-8"))

    def notes(pdf: str) -> str:
        """The notes sheets' words in ``pdf``, without their spaces, as the PDF's text runs."""

        texts = [page.extract_text().replace(" ", "") for page in PdfReader(out / pdf).pages]
        return "".join(text for text in texts if "Notestothe" in text)

    out = out / "package"
    every = notes(facts["pdf"])
    assert "L1(AreaA)" in every and "L2(AreaB)" in every
    assert every.index("L1(AreaA)") < every.index("L2(AreaB)")
    for area, own, other in (("Area A", "L1", "L2"), ("Area B", "L2", "L1")):
        said = notes(facts["area_pdfs"][area])
        assert f"Notestothelinesheetsof{area.replace(' ', '')}" in said
        assert f"{own}({area.replace(' ', '')})" in said and f"{other}(" not in said


def test_a_magnetic_body_and_model_are_named_in_words_not_codes():
    """The line sheets named magnetic bodies "GTsagaan_Del-SCALAR-06" and models by their run,
    scope and tag (documents audit of 5 December 2026). A magnetic body is named by its number
    and its model's survey, a model by its survey, quantity and run; an IP body keeps the id the
    drill packages give it."""

    from types import SimpleNamespace
    from typing import Any, cast

    from mining_pipeline.products.line_sheets import body_name, model_words

    sheet = cast(
        Any,
        SimpleNamespace(
            magnetic_models=[
                SimpleNamespace(label="mag-td GROUND_Tsagaan_Del SCALAR"),
                SimpleNamespace(label="mag-r2 MAG_B02 MVI"),
            ]
        ),
    )
    named = {
        "mag-td GTsagaan_Del-SCALAR-06": "magnetic body 06 of the Tsagaan Del ground survey",
        "mag-r2 B02-MVI-11": "magnetic body 11 of the flown block B02",
    }
    for target, words in named.items():
        assert body_name(sheet, {"target": target, "method": "magnetic"}) == words
    assert body_name(sheet, {"target": "ip-3d IP3D2-08", "method": "ip"}) == "IP3D2-08"
    assert model_words("mag-td GROUND_Tsagaan_Del SCALAR") == (
        "Tsagaan Del ground survey susceptibility model (run mag-td)"
    )
    assert model_words("mag-r2 MAG_B02 MVI", "decision use eligible") == (
        "flown block B02 magnetisation (MVI) model (run mag-r2; decision use eligible)"
    )


def test_the_specification_is_checked_before_any_run_is_read(tmp_path):
    from mining_pipeline.engine.workflows.line_sheets import LineSheetsSpec, execute

    with pytest.raises(ValueError, match="hypotheses file"):
        LineSheetsSpec.model_validate(
            json.loads(_specification(tmp_path, hypotheses=None).read_text(encoding="utf-8"))
        )
    line = _ip_run(tmp_path, "L1")
    spec = _specification(tmp_path, lines=["L9"], soils=None, hypotheses=None)
    with pytest.raises(ValueError, match="names lines no run inverted"):
        execute(spec, tmp_path / "out", ip_runs=[line])
    # A deposit-hypotheses run is reported against barren ground, which the licence names.
    licence = deposit_runs.licence(tmp_path, PRIORS)
    targets = [
        ("area", "A", "A", box(E0, N0 - 50, E0 + 500, N0 + 50), 0.0, 100.0, {}),
        ("body", "B", "A", box(E0, N0 - 5, E0 + 50, N0 + 5), 0.0, 10.0, {}),
    ]
    hypotheses = deposit_runs.hypotheses_run(tmp_path / "hypotheses", licence, targets)
    spec = _specification(tmp_path, soils=None, hypotheses=None)
    with pytest.raises(ValueError, match="barren ground"):
        execute(spec, tmp_path / "out", ip_runs=[line], hypotheses_run=hypotheses)


def test_the_operation_declares_its_specification_and_binds_its_runs(project, tmp_path):
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.workflows.line_sheets import LineSheetsSpec
    from mining_pipeline.engine.workflows.operations import resolve_operation

    operation = operation_spec("interpretation.line-sheets")
    assert operation.native_keys == set(LineSheetsSpec.model_fields)
    assert set(operation.run_folder_inputs) == set(operation.input_keys)
    cfg, register, work = project
    runs = _runs(tmp_path)
    spec = _specification(tmp_path)
    invocation = work / "operation.json"
    invocation.write_text(
        json.dumps(
            {
                "source_spec": str(spec),
                "inputs": {
                    "ip_runs": [str(runs["ip_run"])],
                    "assay_runs": [str(runs["assay_run"])],
                    "hypotheses_run": str(runs["hypotheses_run"]),
                },
            }
        ),
        encoding="utf-8",
    )
    resolved = resolve_operation("interpretation.line-sheets", invocation)
    resolved.bind_context(cfg, register)
    bound = {Path(item.path).resolve() for item in resolved.input_candidates() if item.path}
    assert runs["licence"].resolve() in bound
    assert deposit_runs.CATALOGUE.resolve() in bound
    assert (tmp_path / "geology.gpkg").resolve() in bound
    assert (tmp_path / "area.gpkg").resolve() in bound


def _population(key: str, name: str, method: str):
    from mining_pipeline.products.geochemistry_package import Population

    empty = pd.DataFrame()
    return Population(
        key=key, name=name, method=method, run_id="run", values=empty, fences=empty,
        controls=empty, duplicates=empty,
    )  # fmt: skip


def test_a_pxrf_population_is_named_by_its_method_and_drawn_with_a_marker_of_its_own(
    monkeypatch,
):
    """Nergui Undur's UT-LN2 named its two soil populations "Urtiin Gol soil (SGS ...)" and
    "Urtiin Gol" and drew both as one grey circle: the pXRF run names a population by its area
    alone, and the seventh of seven populations took the first one's marker (documents audit of
    5 December 2026). A pXRF population is named by its run's name with the medium the
    specification declares and the method where that name does not say them, and every
    declared population has a marker of its own, in the order the specification declares
    them."""

    from mining_pipeline.core.interpretation import deposit_sources
    from mining_pipeline.engine.workflows import line_sheets
    from mining_pipeline.products import geochemistry_package, line_sheet_panels, map_sheets
    from mining_pipeline.products import line_sheets as sheets

    laboratory = [
        _population("assay/sant", "Sant soil (SGS IC40A)", "laboratory (IC40A)"),
        _population("assay/urtiin_gol", "Urtiin Gol soil (SGS IC40A)", "laboratory (IC40A)"),
    ]
    areas = ["Zuun", "Kheseg Uul", "Sant (Bruker GeoMining)", "Sant (Bruker GeoExploration)"]
    pxrf = [_population(f"pxrf/{index}", area, "pXRF (Bruker)") for index, area in enumerate(areas)]
    pxrf.append(_population("pxrf/urtiin_gol", "Urtiin Gol", "pXRF (Bruker)"))
    # Nudengiin Khar's pXRF run names its population with its medium and instrument.
    pxrf.append(_population("pxrf/soil", "Soil (Olympus Vanta, Geochem 3-beam)", "pXRF (Vanta)"))
    monkeypatch.setattr(geochemistry_package, "read_assay_run", lambda _run: laboratory)
    monkeypatch.setattr(geochemistry_package, "read_pxrf_run", lambda _run: pxrf)
    monkeypatch.setattr(deposit_sources, "judged_samples", lambda *_args: pd.DataFrame())
    declared = ("pxrf/urtiin_gol", "assay/urtiin_gol", "pxrf/0", "pxrf/1", "pxrf/2", "pxrf/3")
    soils = line_sheets.Soils(populations=(*declared, "assay/sant", "pxrf/soil"), basis="test")
    _judged, populations = line_sheets._soils(
        ["assays"], ["pxrf"], soils, SimpleNamespace(kind_cuts=lambda _kind: None)
    )
    assert populations == (
        ("pxrf/urtiin_gol", "Urtiin Gol soil, pXRF"),
        ("assay/urtiin_gol", "Urtiin Gol soil (SGS IC40A)"),
        ("pxrf/0", "Zuun soil, pXRF"),
        ("pxrf/1", "Kheseg Uul soil, pXRF"),
        ("pxrf/2", "Sant (Bruker GeoMining) soil, pXRF"),
        ("pxrf/3", "Sant (Bruker GeoExploration) soil, pXRF"),
        ("assay/sant", "Sant soil (SGS IC40A)"),
        ("pxrf/soil", "Soil (Olympus Vanta, Geochem 3-beam), pXRF"),
    )
    keys = [key for key, _name in populations]
    handles = line_sheet_panels.population_handles(populations, set(keys))
    assert [handle.get_label() for handle in handles] == [name for _key, name in populations]
    assert len({handle.get_marker() for handle in handles}) == len(populations)
    # The laboratory and the pXRF results of one station are drawn each with its own marker.
    station = pd.DataFrame(
        {
            "population": ["pxrf/urtiin_gol", "assay/urtiin_gol", "assay/sant"],
            "element": "Mo", "chainage_m": 100.0, "value_ppm": 4.0, "fence_ppm": 2.0,
            "censored": False, "anomalous": True,
        }
    )  # fmt: skip
    figure = map_sheets.new_sheet()
    axes = line_sheet_panels.draw_soils(
        figure, (0.1, 0.2, 0.7, 0.6), station, ("Mo",), populations,
        line_sheet_panels.ratio_scale(), x_limits=(0.0, 200.0), empty="none",
    )  # fmt: skip
    drawn = [c for c in axes.collections if len(c.get_offsets())]
    shapes = {c.get_paths()[0].vertices.round(3).tobytes() for c in drawn}
    assert len(drawn) == len(shapes) == 3
    # The line's notes count each population's samples, the names apart by semicolons since a
    # name may hold a comma.
    sheet = SimpleNamespace(
        soils=station.assign(sample_id=["S1", "S1", "S2"]), populations=populations,
        elements=("Mo",), element_basis="declared",
    )  # fmt: skip
    note = sheets._soil_note(SimpleNamespace(corridor=(25.0,)), sheet)  # ty: ignore[invalid-argument-type]
    assert note.startswith(
        "Soil samples within 25 m: Urtiin Gol soil, pXRF 1; Urtiin Gol soil (SGS IC40A) 1; "
        "Sant soil (SGS IC40A) 1. Elements Mo"
    )
    with pytest.raises(ValueError, match="a marker of its own"):
        line_sheets.Soils(
            populations=tuple(f"pxrf/{n}" for n in range(11)), basis="too many to tell apart"
        )


def test_a_geology_rows_name_is_its_maps_title_without_the_details_in_brackets():
    """The strip's rows were named "Nergui Undur 1:50,000..." and "Heseg Uul geology...", cut
    mid-phrase (documents audit of 5 December 2026). A row is named by its map's place, scale
    and kind, its title without the details in brackets that the notes give in full, whole in
    the room left of the strip."""

    from mining_pipeline.products import package_frame
    from mining_pipeline.products.line_sheet_panels import ROW_NAME_IN, ROW_NAME_SIZE, row_name

    titles = {
        "Nergui Undur 1:50,000 geology (F-3694 digitisation, register input 13)": (
            "Nergui Undur\n1:50,000 geology"
        ),
        "Heseg Uul geology master v3 (F-3694 1:10,000 digitisation)": (
            "Heseg Uul geology\nmaster v3"
        ),
        "Sant 1:10,000 geology (1984 map, integrated 2026-08-11)": "Sant 1:10,000\ngeology",
        "Nudengiin Khar 1:30,000 map (2026 digitisation)": "Nudengiin Khar\n1:30,000 map",
    }
    for title, name in titles.items():
        assert row_name(title) == name
        for line in name.split("\n"):
            assert package_frame.text_width_in(line, ROW_NAME_SIZE) <= ROW_NAME_IN
    # A title too long even without its brackets is still cut after a whole word.
    assert row_name("Nudengiin Khar 1:30,000 geological map of the licence").endswith("...")
