"""The surveys finished drill calculations valued, drawn on the ground of the licence's 3-D
view: the best of each kind over each ground that came close to a target, in its kind's colour,
under the area holding its first point, a run that designed no hole included."""

from __future__ import annotations

from shapely.geometry import box

from tests.helpers.proposed import empty_drill_run, with_surveys

EPSG = 32649
E0, N0 = 500_000.0, 4_500_000.0
AREAS = [("West", box(E0 - 500, N0 - 500, E0 + 30, N0 + 500)), ("East", box(E0 + 30, N0 - 500, E0 + 500, N0 + 500))]  # fmt: skip


def test_a_runs_best_surveys_lie_on_the_ground_in_their_kinds_colours(tmp_path):
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.proposed_surveys import (
        SURVEY_LAYER,
        proposed_surveys,
        survey_layers,
    )

    drill = with_surveys(empty_drill_run(tmp_path / "drill", epsg=EPSG), E0 - 250.0, N0)
    surveys, runs = proposed_surveys([drill])
    # The best of each kind over F01; the second IP line is the package's to list.
    assert [survey["id"] for survey in surveys] == ["F01-IP01", "F01-MAG01", "F01-SOIL01"]
    assert runs == [{"run": "drill", "drawn": ["F01-IP01", "F01-MAG01", "F01-SOIL01"]}]
    assert [survey["colour"] for survey in surveys] == [
        list(color_ramps.hex_to_rgb(color_ramps.PROPOSED_SURVEY_COLOURS[kind]))
        for kind in ("ip", "magnetics", "soil")
    ]
    # An IP line is its line, infill its new lines, soil infill its block's outline.
    assert [len(survey["lines"]) for survey in surveys] == [1, 2, 1]
    assert list(surveys[0]["lines"][0].coords) == [(E0 - 450.0, N0), (E0 - 50.0, N0)]
    assert surveys[2]["lines"][0].is_ring
    (layer,) = survey_layers(surveys, AREAS)
    assert (layer["name"], layer["category"], layer["area"]) == (SURVEY_LAYER, "drilling", "West")
    assert [item["label"] for item in layer["classes"]] == ["F01-IP01", "F01-MAG01", "F01-SOIL01"]
    # Each survey is named once, on its middle line, and its details are the run's values.
    assert [ring.get("label") for ring in layer["rings"]] == [
        "F01-IP01",
        None,
        "F01-MAG01",
        "F01-SOIL01",
    ]
    details = layer["rings"][0]["attributes"]
    assert details["drill_run"] == "drill" and details["p_focus_changes"] == 0.31
    assert details["focus_status"] == "near miss" and details["focus_id"] == "F01"


def test_the_view_draws_the_surveys_of_a_run_that_designed_no_hole(tmp_path):
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products.proposed_surveys import PROPOSED_SURVEY_NOTE, SURVEY_LAYER
    from tests.test_interpretation_scene import EPSG as VIEW_EPSG
    from tests.test_interpretation_scene import SOUTH, WEST, _spec

    spec = _spec(tmp_path)
    surveyed = with_surveys(
        empty_drill_run(tmp_path / "surveyed", epsg=VIEW_EPSG), WEST + 400.0, SOUTH + 400.0
    )
    facts = execute(spec, tmp_path / "out", drill_runs=[surveyed])
    assert facts["proposed_surveys"] == [
        {"run": "surveyed", "drawn": ["F01-IP01", "F01-MAG01", "F01-SOIL01"]}
    ]
    assert facts["layers"]["proposed_surveys"] == 3 and facts["layers"]["proposed_holes"] == 0
    assert SURVEY_LAYER in facts["layers"]["overlays"]
    page = read_scene_payload(tmp_path / "out" / facts["html"])
    (layer,) = [overlay for overlay in page["overlays"] if overlay["name"] == SURVEY_LAYER]
    assert layer["category"] == "drilling"
    assert [ring.get("label") for ring in layer["rings"] if ring.get("label")] == [
        "F01-IP01",
        "F01-MAG01",
        "F01-SOIL01",
    ]
    assert PROPOSED_SURVEY_NOTE in page["scene_notes"]


def test_a_run_without_surveys_draws_none(tmp_path):
    from mining_pipeline.products.proposed_surveys import proposed_surveys

    surveys, runs = proposed_surveys([empty_drill_run(tmp_path / "none", epsg=EPSG)])
    assert surveys == [] and runs == [{"run": "none", "drawn": []}]


def test_surveys_of_different_areas_keep_their_short_ids_and_one_areas_twins_name_their_run(
    tmp_path,
):
    """Every drill run numbers its grounds from F01, so the same id comes up in every area: the
    view names a survey by its id alone, adding its run only where two surveys of one area's
    layer share an id."""

    from mining_pipeline.products.proposed_surveys import proposed_surveys, survey_layers

    west = with_surveys(empty_drill_run(tmp_path / "west", epsg=EPSG), E0 - 250.0, N0)
    east = with_surveys(empty_drill_run(tmp_path / "east", epsg=EPSG), E0 + 250.0, N0)
    surveys, _ = proposed_surveys([west, east])
    layers = {layer["area"]: layer for layer in survey_layers(surveys, AREAS)}
    for area in ("West", "East"):
        labels = [item["label"] for item in layers[area]["classes"]]
        assert labels == ["F01-IP01", "F01-MAG01", "F01-SOIL01"], (area, labels)
    # Surveys no area holds share the licence-wide layer, told apart by their runs' places.
    surveys, _ = proposed_surveys([west, east])
    for survey, place in zip(surveys, ["West ground"] * 3 + ["East ground"] * 3, strict=True):
        survey["place"] = place
    (licence_wide,) = survey_layers(surveys, [])
    assert {item["label"] for item in licence_wide["classes"]} == {
        f"{survey} ({place})"
        for survey in ("F01-IP01", "F01-MAG01", "F01-SOIL01")
        for place in ("West ground", "East ground")
    }
    # Two runs of one place keep their run ids.
    again = with_surveys(empty_drill_run(tmp_path / "again", epsg=EPSG), E0 - 250.0, N0)
    surveys, _ = proposed_surveys([west, again])
    (layer,) = survey_layers(surveys, AREAS)
    assert {item["label"] for item in layer["classes"]} == {
        f"{survey} ({run})"
        for survey in ("F01-IP01", "F01-MAG01", "F01-SOIL01")
        for run in ("west", "again")
    }
