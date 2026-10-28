import copy
import json

import numpy as np
import pytest

from mining_pipeline.core.drilling.interval_logs import build_scene_logs
from mining_pipeline.products import color_ramps
from mining_pipeline.products.drill_style import drillhole_path, drillhole_style


def test_numeric_intervals_and_points_use_the_shared_geochemistry_colours():
    style = drillhole_style({})
    for key in ("numeric_palette", "point_palette"):
        np.testing.assert_allclose(
            np.asarray(style[key]) * 255, color_ramps.lut("geochemistry"), atol=1e-9
        )


def test_logged_classes_use_tab10_and_tab20_only_beyond_ten_classes():
    style = drillhole_style({})
    narrow, wide = (
        np.asarray(style[key]) for key in ("categorical_palette", "categorical_palette_wide")
    )
    assert narrow.shape == (10, 3) and wide.shape == (20, 3)
    np.testing.assert_allclose(narrow[0], [0x1F / 255, 0x77 / 255, 0xB4 / 255])
    np.testing.assert_allclose(wide[1], [0xAE / 255, 0xC7 / 255, 0xE8 / 255])


def test_display_path_and_size_preserve_literal_coordinates_and_source():
    hole = {
        "id": "actual",
        "e": 685524,
        "n": 5452380.7,
        "z": 1500,
        "e1": 685524,
        "n1": 5452380.7,
        "z1": 1390,
        "depth_m": 110,
    }
    scene = {"drillholes": [hole]}
    before = copy.deepcopy(scene)
    path = drillhole_path(hole)
    assert path is not None
    assert path["points"] == [[685524, 5452380.7, 1500], [685524, 5452380.7, 1390]]
    assert path["depths_m"] == [0, 110]
    assert "display" in path["path_basis"].lower()
    style = drillhole_style(scene)
    assert style["radius_m"] == pytest.approx(1)
    assert not style["radius_is_physical"]
    assert style["geometry_authority"] == "display_only"
    assert scene == before
    json.dumps(style, allow_nan=False)


@pytest.mark.parametrize("key", ["e", "n", "z", "e1", "n1", "z1", "depth_m"])
def test_display_path_abstains_on_unlocated_or_nonfinite_coordinates(key):
    hole = {
        "e": 0,
        "n": 0,
        "z": 0,
        "e1": 0,
        "n1": 0,
        "z1": -20,
        "depth_m": 20,
        "path_basis": "Straight design",
    }
    hole.pop(key)
    assert drillhole_path(hole) is None
    hole[key] = float("nan")
    assert drillhole_path(hole) is None


def test_style_depends_on_drill_support_not_unrelated_terrain_extent():
    scene: dict = {
        "drillholes": [{"e": 0, "n": 0, "z": 0, "e1": 30, "n1": 40, "z1": 0, "depth_m": 50}]
    }
    large = copy.deepcopy(scene)
    large.update(view_span_m=1e7, bounds={"emin": -1e7, "emax": 1e7})
    assert drillhole_style(scene) == drillhole_style(large)
    colours = np.asarray(drillhole_style(scene)["categorical_palette_wide"])
    assert colours.shape == (20, 3)
    assert np.all((colours >= 0) & (colours <= 1))


@pytest.mark.parametrize("value", [True, False, "20"])
@pytest.mark.parametrize("key", ["e", "n", "z", "e1", "n1", "z1", "depth_m"])
def test_path_does_not_coerce_invalid_coordinate_types_into_measurements(key, value):
    hole = {"e": 0, "n": 0, "z": 0, "e1": 0, "n1": 0, "z1": -20, "depth_m": 20}
    hole[key] = value
    assert drillhole_path(hole) is None


def test_unlocated_path_cannot_place_a_log_on_an_invented_vertical_toe():
    hole = {
        "id": "unknown-toe",
        "e": 0,
        "n": 0,
        "z": 100,
        "depth_m": 20,
        "path_basis": "Unsurveyed straight display",
    }
    hole["point_logs"] = [
        {
            "key": "Cu",
            "label": "Cu",
            "unit": "ppm",
            "type": "numeric",
            "points": [{"depth_m": 10, "value": 12, "source": "Reading.csv"}],
        }
    ]
    data = build_scene_logs({"drillholes": [hole]})
    assert data["point_tracks"][0]["points"][0]["point"] is None
    assert data["point_tracks"][0]["points"][0]["records"][0]["value"] == 12
    assert any(issue["reason"] == "unlocated_point" for issue in data["issues"])
