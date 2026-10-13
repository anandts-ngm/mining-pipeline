"""Native drill display keeps source geometry distinct from visual tube thickness."""

import copy
import math

import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import ScientificScene
from mining_pipeline.products.drill_style import drillhole_style
from mining_pipeline.products.scene_native import NativeScene


def _tube(adapter, node_id):
    line = adapter.drill_centerline(node_id)
    if line is None:
        return None
    return adapter._drill_tube(line, drillhole_style(adapter.scene.payload))


def _scene(*holes):
    return NativeScene(
        ScientificScene.from_portable(
            {"epsg": 32649, "origin": [500000, 5400000, 900], "drillholes": list(holes)}
        )
    )


def _hole(identifier="ACTUAL-01", kind="historical", **changes):
    return {
        "id": identifier,
        "kind": kind,
        "e": 500000.0,
        "n": 5400000.0,
        "z": 900.0,
        "depth_m": 100.0,
        "e1": 500000.0,
        "n1": 5400000.0,
        "z1": 800.0,
        "path_basis": "Straight display between surveyed collar and toe; no deviation survey",
        "source_id": "field-register-1",
        "uncertainty": {"trajectory": "unmeasured"},
        **changes,
    }


def test_actual_and_planned_native_tubes_preserve_source_endpoints_and_identity():
    adapter = _scene(_hole(), _hole("PLAN-01", "proposed", e1=500060.0, z1=820.0))
    before = copy.deepcopy(adapter.scene.payload)
    for node_id, endpoints in (
        ("drillholes:0", [[500000, 5400000, 900], [500000, 5400000, 800]]),
        ("drillholes:1", [[500000, 5400000, 900], [500060, 5400000, 820]]),
    ):
        centerline = adapter.drill_centerline(node_id)
        np.testing.assert_array_equal(centerline.points[[0, -1]], endpoints)
        np.testing.assert_array_equal(centerline.point_data["measured_depth_m"][[0, -1]], [0, 100])
        tube = _tube(adapter, node_id)
        assert tube.n_cells > 0 and tube.n_points > centerline.n_points
        assert tube.field_data["geometry_authority"][0] == "display_only"
        assert not tube.field_data["radius_is_physical"][0]
        assert tube.field_data["display_radius_m"][0] > 0
    assert adapter.scene.payload == before
    assert adapter.nodes["drillholes:0"]["role"] == "observation"
    assert adapter.nodes["drillholes:1"]["role"] == "design_assumption"


def test_native_vertical_tube_radius_is_visual_and_never_changes_downhole_extent():
    adapter = _scene(_hole())
    tube = _tube(adapter, "drillholes:0")
    radius = float(tube.field_data["display_radius_m"][0])
    radial = np.linalg.norm(tube.points[:, :2] - [500000, 5400000], axis=1)
    np.testing.assert_allclose(radial, radius, rtol=0, atol=1e-8)
    assert tube.points[:, 2].min() == 800
    assert tube.points[:, 2].max() == 900
    assert np.asarray(tube.point_data["measured_depth_m"]).min() == 0
    assert np.asarray(tube.point_data["measured_depth_m"]).max() == 100


def test_native_survey_tube_follows_analytical_quarter_circle_and_records_last_tangent():
    radius = 100.0
    length = math.pi * radius / 2
    adapter = _scene(
        _hole(
            depth_m=length + 10,
            path_basis="Surveyed grid-north directions; extrapolate final tangent for display",
            azimuth_reference="grid",
            surveys=[
                {"depth_m": 0, "azimuth_deg": 0, "dip_deg_below_horizontal": 0},
                {"depth_m": length, "azimuth_deg": 0, "dip_deg_below_horizontal": 90},
            ],
        )
    )
    centerline = adapter.drill_centerline("drillholes:0")
    np.testing.assert_allclose(centerline.points[-1], [500000, 5400100, 790], atol=1e-8)
    station_index = np.flatnonzero(centerline.point_data["measured_depth_m"] == length)
    assert len(station_index) == 1
    np.testing.assert_allclose(
        centerline.points[station_index[0]], [500000, 5400100, 800], atol=1e-8
    )
    assert "final survey" in str(centerline.field_data["path_basis"][0]).casefold()


@pytest.mark.parametrize("north", [None, "magnetic", "true"])
def test_native_survey_rejects_unknown_or_unconverted_azimuth_reference(north):
    adapter = _scene(
        _hole(
            azimuth_reference=north,
            surveys=[{"depth_m": 0, "azimuth_deg": 0, "dip_deg_below_horizontal": 90}],
        )
    )
    with pytest.raises(ValueError, match="grid north"):
        _tube(adapter, "drillholes:0")


@pytest.mark.parametrize(
    "changes", [{"z": None}, {"depth_m": None}, {"depth_m": 0}, {"e": math.nan}]
)
def test_native_unlocated_holes_never_get_synthetic_collar_or_twenty_metre_depth(changes):
    adapter = _scene(_hole(**changes))
    assert adapter.drill_centerline("drillholes:0") is None
    assert _tube(adapter, "drillholes:0") is None
    assert adapter.pick("drillholes:0", [500000, 5400000, 850]) is None


def test_legacy_recorded_endpoints_have_explicit_display_assumption_without_source_edits():
    hole = _hole()
    del hole["path_basis"]
    adapter = _scene(hole)
    before = copy.deepcopy(adapter.scene.payload)
    centerline = adapter.drill_centerline("drillholes:0")
    assert "display" in str(centerline.field_data["path_basis"][0]).casefold()
    assert "deviation" in str(centerline.field_data["path_basis"][0]).casefold()
    assert adapter.scene.payload == before
    incomplete = dict(hole)
    del incomplete["z1"]
    assert _tube(_scene(incomplete), "drillholes:0") is None


def test_native_drill_pick_retains_hole_record_and_separates_shell_from_centerline():
    adapter = _scene(_hole(), _hole("PLAN-01", "proposed"))
    radius = float(_tube(adapter, "drillholes:0").field_data["display_radius_m"][0])
    xyz = [500000 + radius / 2, 5400000, 850]
    for node_id, identifier, role in (
        ("drillholes:0", "ACTUAL-01", "observation"),
        ("drillholes:1", "PLAN-01", "design_assumption"),
    ):
        record = adapter.pick(node_id, xyz)
        assert record["hole"]["id"] == identifier
        assert record["hole"]["source_id"] == "field-register-1"
        assert record["hole"]["uncertainty"] == {"trajectory": "unmeasured"}
        assert record["measured_depth_m"] == pytest.approx(50)
        assert record["role"] == role
        assert record["geometry_authority"] == "display_only"
        assert record["radius_is_physical"] is False
        np.testing.assert_array_equal(record["world_xyz_m"], xyz)
        np.testing.assert_allclose(record["centerline_world_xyz_m"], [500000, 5400000, 850])
    assert adapter.pick("drillholes:0", [500010, 5400000, 850]) is None


def test_native_plotter_shows_actual_and_planned_tubes_with_shared_style_and_pick_identity(
    tmp_path, monkeypatch
):
    import pyvista as pv

    adapter = _scene(_hole(), _hole("PLAN-01", "proposed", e=500005.0, e1=500005.0))
    registered = {}

    def register(_plotter, **kwargs):
        registered.update(kwargs)

    monkeypatch.setattr(pv.Plotter, "enable_surface_point_picking", register)
    picks = []
    plotter = adapter.plotter(off_screen=True, window_size=(320, 240), on_pick=picks.append)
    try:
        actual = plotter.actors["drillholes:0"]
        planned = plotter.actors["drillholes:1"]
        assert actual.prop.color != planned.prop.color
        assert actual.mapper.dataset.n_cells > 0
        assert planned.mapper.dataset.n_cells > 0
        assert "drillholes:0:collar" in plotter.actors
        assert "drillholes:1:collar" in plotter.actors
        plotter.show(screenshot=str(tmp_path / "native-drills.png"), auto_close=False)
        assert (tmp_path / "native-drills.png").is_file()

        class Picker:
            def GetViewProp(self):
                return planned

        registered["callback"]([5, 0, -50], Picker())
        assert len(picks) == 1
        assert picks[0]["hole"]["id"] == "PLAN-01"
        assert picks[0]["measured_depth_m"] == pytest.approx(50)
    finally:
        plotter.close()
