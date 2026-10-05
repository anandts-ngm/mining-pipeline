"""Attributable native log display uses source support rather than invented interval grades."""

import csv
import hashlib
import json
from typing import Any

import numpy as np
import pytest


def _strings(mesh, name, values, *, field=False):
    from vtkmodules.vtkCommonCore import vtkStringArray

    array = vtkStringArray()
    array.SetName(name)
    for value in values:
        array.InsertNextValue(str(value))
    (mesh.GetFieldData() if field else mesh.GetCellData()).AddArray(array)


@pytest.fixture
def log_export(tmp_path):
    import pyvista as pv

    hole = "FIELD-A"
    scene = {
        "project": "Analytical native log fixture",
        "coordinate_mode": "local_hole",
        "coordinate_basis": "Local vertical display; collar CRS and deviation are unrecorded",
        "epsg": None,
        "origin": [0, 0, 0],
        "drillholes": [
            {
                "id": hole,
                "kind": "historical",
                "coordinate_mode": "local_hole",
                "path_basis": "Local vertical display assumption; not a deviation survey",
                "core_photos": "Core_Catalogue/index.html",
                "e": 0,
                "n": 0,
                "z": 0,
                "e1": 0,
                "n1": 0,
                "z1": -10,
                "depth_m": 10,
            }
        ],
    }
    html = tmp_path / f"{hole}_3D.html"
    html.write_text('<script id="scene" type="application/json">' + json.dumps(scene) + "</script>")
    html_sha = hashlib.sha256(html.read_bytes()).hexdigest()
    metadata = [
        {"key": "lithology", "label": "Recorded geology", "type": "categorical", "unit": ""},
        {"key": "rqd", "label": "Recorded RQD", "type": "numeric", "unit": "%"},
        {
            "key": "bruker",
            "label": "Instrument result",
            "type": "numeric",
            "unit": "",
            "support": "point",
        },
    ]
    interval_records: list[dict[str, Any]] = [
        {"from_m": 0, "to_m": 4, "value": "Литологи A", "source": "field log"},
        {"from_m": 4, "to_m": 10, "value": "Литологи B", "source": "field log"},
        {"from_m": 0, "to_m": 2, "value": 0, "source": "runs"},
        {"from_m": 2, "to_m": 4, "value": 100, "source": "runs"},
        {"from_m": 4, "to_m": 6, "value": None, "source": "runs"},
    ]
    points, lines = [], []
    for row in interval_records:
        index = len(points)
        points.extend([[0, 0, -row["from_m"]], [0, 0, -row["to_m"]]])
        lines.extend([2, index, index + 1])
    intervals = pv.PolyData(np.asarray(points, float), lines=np.asarray(lines))
    _strings(intervals, "channel", ["lithology", "lithology", "rqd", "rqd", "rqd"])
    _strings(
        intervals,
        "record_json",
        [json.dumps([row], ensure_ascii=False) for row in interval_records],
    )
    _strings(
        intervals,
        "value_text",
        [row["value"] if row["value"] is not None else "" for row in interval_records],
    )
    intervals.cell_data["numeric_value"] = [np.nan, np.nan, 0, 100, np.nan]
    _strings(intervals, "status", ["value", "value", "value", "value", "missing"])
    for key in ("from_m", "to_m"):
        intervals.cell_data[key] = [row[key] for row in interval_records]
    point_records: list[dict[str, Any]] = [
        {
            "depth_m": 2,
            "value": 0,
            "source": "instrument",
            "sample_id": "repeat-zero",
            "notes": "Uncalibrated; unit unknown",
        },
        {"depth_m": 2, "value": 7, "source": "instrument", "sample_id": "repeat-seven"},
        {
            "depth_m": 8,
            "value": None,
            "qualifier": "<LOD",
            "source": "instrument",
            "sample_id": "qualified",
        },
    ]
    observations = pv.PolyData(np.array([[0, 0, -row["depth_m"]] for row in point_records], float))
    _strings(observations, "channel", ["bruker"] * 3)
    _strings(
        observations, "record_json", [json.dumps(row, ensure_ascii=False) for row in point_records]
    )
    _strings(observations, "value_text", ["0", "7", ""])
    _strings(observations, "group_status", ["repeat", "repeat", "qualified"])
    observations.cell_data["numeric_value"] = [0, 7, np.nan]
    observations.cell_data["depth_m"] = [2, 2, 8]
    directory = tmp_path / "Native"
    directory.mkdir()
    paths = [directory / f"{hole}_Intervals.vtp", directory / f"{hole}_Point_Observations.vtp"]
    for mesh, path in zip((intervals, observations), paths, strict=True):
        _strings(mesh, "coordinate_mode", ["local_hole"], field=True)
        _strings(mesh, "coordinate_units", ["metres"], field=True)
        _strings(mesh, "source_html_sha256", [html_sha], field=True)
        _strings(mesh, "channel_metadata_json", [json.dumps(metadata)], field=True)
        _strings(mesh, "hole_id", [hole] * mesh.n_cells)
        mesh.save(path)
    table = tmp_path / f"{hole}_Point_Observations.csv"
    with table.open("w", newline="", encoding="utf8") as stream:
        writer = csv.DictWriter(stream, fieldnames=["channel", "depth_m", "value", "sample_id"])
        writer.writeheader()
        writer.writerow({"channel": "bruker", "depth_m": "", "value": 42, "sample_id": "unlocated"})
    products = {
        str(path.relative_to(tmp_path)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (*paths, table)
    }
    manifest = tmp_path / f"{hole}_Native_Export.json"
    manifest.write_text(
        json.dumps(
            {
                "hole": hole,
                "coordinate_mode": "local_hole",
                "source_html_sha256": html_sha,
                "products": products,
                "unlocated_point_records": 1,
            }
        )
    )
    return manifest, scene, paths, table, html


def test_native_log_tubes_and_point_glyphs_preserve_support_and_source_records(log_export):
    from mining_pipeline.products.drill_log_native import NativeDrillLogView

    manifest, _, paths, _, _ = log_export
    before = [path.read_bytes() for path in paths]
    view = NativeDrillLogView(manifest, off_screen=True)
    try:
        intervals, points = view.rendered
        assert intervals is not None and points is not None
        displayed_intervals, displayed_points = view.displayed
        assert displayed_intervals is not None and displayed_points is not None
        assert intervals.n_cells > displayed_intervals.n_cells
        assert points.n_cells > displayed_points.n_cells
        assert intervals.field_data["geometry_authority"][0] == "display_only"
        assert not intervals.field_data["radius_is_physical"][0]
        assert points.points[:, 2].min() < -8
        assert points.points[:, 2].max() > -2
        assert view.records_at(0, 0)[0]["value"] == "Литологи A"
        repeats = view.records_at(1, 0)
        assert [row["value"] for row in repeats] == [0, 7]
        assert [row["sample_id"] for row in repeats] == ["repeat-zero", "repeat-seven"]
        assert view.unlocated["bruker"][0]["value"] == "42"
        assert displayed_points.n_cells == 3
        np.testing.assert_array_equal(
            displayed_points.cell_data["display_rgb"],
            [[242, 164, 239], [242, 164, 239], [168, 173, 180]],
        )
        assert "unit unknown" in " ".join(
            view.plotter.renderers[1].actors["heading"].GetText(i) or "" for i in range(4)
        )
        view.cycle(0, 1)
        actor = view.data_actors[0]
        assert actor is not None and actor.mapper.scalar_range == (0, 100)
        displayed_intervals = view.displayed[0]
        assert displayed_intervals is not None
        assert np.isnan(displayed_intervals.cell_data["numeric_value"][-1])
        assert [path.read_bytes() for path in paths] == before
    finally:
        view.plotter.close()


def test_native_log_glyph_pick_returns_all_repeats_without_compositing(log_export):
    from mining_pipeline.products.drill_log_native import NativeDrillLogView

    manifest, _, _, _, _ = log_export
    view = NativeDrillLogView(manifest, off_screen=True)
    try:
        glyph = view.rendered[1]
        assert glyph is not None
        cell = next(
            i
            for i in range(glyph.n_cells)
            if glyph.point_data["display_record_id"][glyph.GetCell(i).GetPointId(0)] == 1
        )

        class Picker:
            def GetDataSet(self):
                return glyph

            def GetCellId(self):
                return cell

        view.picked([0, 0, -2], Picker())
        assert [row["value"] for row in view.selected_records] == [0, 7]
        assert [row["sample_id"] for row in view.selected_records] == [
            "repeat-zero",
            "repeat-seven",
        ]
    finally:
        view.plotter.close()


def test_native_log_real_rendered_pixel_picks_preserve_interval_and_repeat_values(
    log_export, tmp_path
):
    from vtkmodules.vtkRenderingCore import vtkCellPicker

    from mining_pipeline.products.drill_log_native import NativeDrillLogView

    manifest, _, _, _, _ = log_export
    view = NativeDrillLogView(manifest, off_screen=True)
    try:
        view.plotter.screenshot(tmp_path / "native-log-pick.png")
        for pane, point, values in ((0, [0, 0, -3], ["Литологи A"]), (1, [0, 0, -2], [0, 7])):
            view.plotter.subplot(0, pane)
            renderer = view.plotter.renderer
            renderer.SetWorldPoint(point[0], point[1], point[2], 1)
            renderer.WorldToDisplay()
            display = renderer.GetDisplayPoint()
            actor = view.data_actors[pane]
            assert actor is not None
            picker = vtkCellPicker()
            picker.SetTolerance(0.003)
            picker.PickFromListOn()
            picker.AddPickList(actor)
            assert picker.Pick(display[0], display[1], 0, renderer)
            view.picked(point, picker)
            assert [row["value"] for row in view.selected_records] == values
    finally:
        view.plotter.close()


@pytest.mark.parametrize("qualified", [False, True])
def test_native_log_constant_or_qualified_points_do_not_invent_a_numeric_scale(
    log_export, qualified
):
    import pyvista as pv

    from mining_pipeline.products.drill_log_native import NativeDrillLogView

    manifest_path, _, paths, _, _ = log_export
    mesh = pv.read(paths[1])
    assert isinstance(mesh, pv.PolyData)
    rows = [json.loads(str(value)) for value in mesh.cell_data["record_json"]]
    for depth, row in zip([2, 4, 8], rows, strict=True):
        row["depth_m"] = depth
        row["value"] = None if qualified else 0
        row["qualifier"] = "<LOD" if qualified else ""
    _strings(mesh, "record_json", [json.dumps(row) for row in rows])
    mesh.cell_data["numeric_value"] = [np.nan if qualified else 0] * 3
    mesh.cell_data["depth_m"] = [2, 4, 8]
    mesh.points = np.array([[0, 0, -2], [0, 0, -4], [0, 0, -8]], float)
    _strings(mesh, "group_status", ["qualified" if qualified else "value"] * 3)
    mesh.save(paths[1])
    manifest = json.loads(manifest_path.read_text())
    relative = str(paths[1].relative_to(manifest_path.parent))
    manifest["products"][relative] = hashlib.sha256(paths[1].read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    view = NativeDrillLogView(manifest_path, off_screen=True)
    try:
        assert not view.plotter.scalar_bars
        text = " ".join(
            view.plotter.renderers[1].actors["heading"].GetText(i) or "" for i in range(4)
        )
        assert "unit unknown" in text
        assert (
            "qualified/missing values are gray" if qualified else "Constant recorded value: 0"
        ) in text
        displayed = view.displayed[1]
        assert displayed is not None
        expected = [168, 173, 180] if qualified else [66, 165, 245]
        np.testing.assert_array_equal(displayed.cell_data["display_rgb"], [expected] * 3)
    finally:
        view.plotter.close()


@pytest.mark.parametrize("asset", ["vtp", "csv", "html"])
def test_native_log_changed_export_or_source_identity_rejects(log_export, asset):
    from mining_pipeline.products.drill_log_native import NativeDrillLogView

    manifest, _, paths, table, html = log_export
    changed = {"vtp": paths[0], "csv": table, "html": html}[asset]
    changed.write_bytes(changed.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="hash|identity|changed"):
        NativeDrillLogView(manifest, off_screen=True)


def test_native_log_export_changed_during_read_rejects(log_export, monkeypatch):
    import pyvista as pv

    from mining_pipeline.products.drill_log_native import NativeDrillLogView

    manifest, _, _, _, _ = log_export
    original = pv.read

    def changed_during_read(path, *args, **kwargs):
        mesh = original(path, *args, **kwargs)
        path.write_bytes(path.read_bytes() + b"\n")
        return mesh

    monkeypatch.setattr(pv, "read", changed_during_read)
    with pytest.raises(ValueError, match="hash|identity|changed"):
        NativeDrillLogView(manifest, off_screen=True)


def test_native_log_external_scene_cannot_change_hash_bound_source_geometry(log_export):
    from mining_pipeline.products.drill_log_native import NativeDrillLogView

    manifest, scene, _, _, _ = log_export
    scene["drillholes"][0]["z1"] = -100
    with pytest.raises(ValueError, match="scene|geometry|source"):
        NativeDrillLogView(manifest, scene=scene, off_screen=True)


def test_native_log_rebased_photo_catalogue_does_not_change_hash_bound_geometry(log_export):
    from mining_pipeline.products.drill_log_native import NativeDrillLogView

    manifest, scene, _, _, _ = log_export
    scene["drillholes"][0]["core_photos"] = "../Core_Catalogue/index.html"
    view = NativeDrillLogView(manifest, scene=scene, off_screen=True)
    try:
        assert view.scene["drillholes"][0]["core_photos"] == "../Core_Catalogue/index.html"
        assert view.records_at(1, 0)[0]["value"] == 0
        view.verify_source_integrity()
    finally:
        view.plotter.close()


def test_native_log_external_scene_cannot_invent_raw_observations(log_export):
    from mining_pipeline.products.drill_log_native import NativeDrillLogView

    manifest, scene, _, _, _ = log_export
    scene["drillholes"][0]["point_logs"] = [
        {"key": "bruker", "points": [{"depth_m": 2, "value": 700}]}
    ]
    with pytest.raises(ValueError, match="scene|geometry|source"):
        NativeDrillLogView(manifest, scene=scene, off_screen=True)


def test_native_log_declared_bounds_match_portable_scale_without_losing_repeat_values(log_export):
    import pyvista as pv

    from mining_pipeline.products.drill_log_native import NativeDrillLogView

    manifest_path, _, paths, _, _ = log_export
    for path in paths:
        mesh = pv.read(path)
        metadata = json.loads(str(mesh.field_data["channel_metadata_json"][0]))
        metadata[-1].update(minimum=0.0, maximum=20.0)
        _strings(mesh, "channel_metadata_json", [json.dumps(metadata)], field=True)
        mesh.save(path)
    manifest = json.loads(manifest_path.read_text())
    for path in paths:
        manifest["products"][str(path.relative_to(manifest_path.parent))] = hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    view = NativeDrillLogView(manifest_path, off_screen=True)
    try:
        actor = view.data_actors[1]
        assert actor is not None and actor.mapper.scalar_range == (0, 20)
        assert [row["value"] for row in view.records_at(1, 0)] == [0, 7]
        displayed = view.displayed[1]
        assert displayed is not None
        np.testing.assert_array_equal(displayed.cell_data["display_rgb"][:2], [[242, 164, 239]] * 2)
    finally:
        view.plotter.close()


@pytest.mark.parametrize("units", [["feet"], ["degrees"], [], ["metres", "feet"], None])
def test_native_log_rejects_undeclared_or_non_metre_coordinate_units(log_export, units):
    import pyvista as pv

    from mining_pipeline.products.drill_log_native import NativeDrillLogView

    manifest_path, _, paths, _, _ = log_export
    manifest = json.loads(manifest_path.read_text())
    for path in paths:
        mesh = pv.read(path)
        if units is None:
            del mesh.field_data["coordinate_units"]
        else:
            _strings(mesh, "coordinate_units", units, field=True)
        mesh.save(path)
        reference = str(path.relative_to(manifest_path.parent))
        manifest["products"][reference] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="metre units"):
        NativeDrillLogView(manifest_path, off_screen=True)


def test_native_point_pick_shows_calculated_screening_basis_without_claiming_vendor_lod(log_export):
    import pyvista as pv
    from vtkmodules.vtkRenderingCore import vtkTextActor

    from mining_pipeline.products.drill_log_native import NativeDrillLogView

    manifest_path, _, paths, _, _ = log_export
    mesh = pv.read(paths[1])
    rows = [json.loads(str(value)) for value in mesh.cell_data["record_json"]]
    notes = "Calculated screening bound = 3 times reported error; vendor LOD was not supplied."
    rows[0].update(lod=9, lod_unit="ppm", reported_error=3, error_unit="ppm", notes=notes)
    _strings(mesh, "record_json", [json.dumps(row) for row in rows])
    mesh.save(paths[1])
    manifest = json.loads(manifest_path.read_text())
    reference = str(paths[1].relative_to(manifest_path.parent))
    manifest["products"][reference] = hashlib.sha256(paths[1].read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    view = NativeDrillLogView(manifest_path, off_screen=True)
    try:
        geometry = view.rendered[1]
        assert geometry is not None
        cell = next(
            i
            for i in range(geometry.n_cells)
            if geometry.point_data["display_record_id"][geometry.GetCell(i).GetPointId(0)] == 0
        )

        class Picker:
            def GetDataSet(self):
                return geometry

            def GetCellId(self):
                return cell

        view.picked([0, 0, -2], Picker())
        actor = view.plotter.actors["selected"]
        assert isinstance(actor, vtkTextActor)
        text = " ".join(actor.GetInput().split())
        assert "LOD / screening bound (see source notes): 9 ppm" in text
        assert notes in text
        assert "Source-reported detection limit" not in text
        assert view.selected_records[0]["lod"] == 9
        assert view.selected_records[0]["reported_error"] == 3
        assert [row["value"] for row in view.selected_records] == [0, 7]
    finally:
        view.plotter.close()
