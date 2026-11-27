"""The trenches finished drill calculations designed, drawn on the ground of the licence's 3-D
view: each run's programme trenches, each in a colour of its own, under the area holding its
first point, and those of a run that designed no hole too."""

from __future__ import annotations

import numpy as np
import pytest
from shapely.geometry import box

from tests.helpers.proposed import drill_run, empty_drill_run, with_surveys, with_trenches

EPSG = 32649
E0, N0 = 500_000.0, 4_500_000.0
AREAS = [("West", box(E0 - 500, N0 - 500, E0 + 30, N0 + 500)), ("East", box(E0 + 30, N0 - 500, E0 + 500, N0 + 500))]  # fmt: skip


def test_a_runs_programme_trenches_lie_on_the_ground_each_in_its_own_colour(tmp_path):
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.proposed_trenches import (
        TRENCH_LAYER,
        proposed_trenches,
        trench_layers,
    )

    drill = with_trenches(
        drill_run(tmp_path / "drill", E0, N0, epsg=EPSG), E0 - 100.0, N0, ("TR-01", "TR-02")
    )
    trenches, runs = proposed_trenches([drill])
    # The programme in its order; the option beside the first is the package's to list.
    assert [trench["id"] for trench in trenches] == ["TR-01", "TR-02"]
    assert runs == [{"run": "drill", "drawn": ["TR-01", "TR-02"]}]
    assert [trench["colour"] for trench in trenches] == [
        list(color_ramps.hex_to_rgb(colour)) for colour in color_ramps.PROPOSED_TRENCH_COLOURS[:2]
    ]
    first = trenches[0]["geometry"]
    assert list(first.coords) == [(E0 - 100.0, N0), (E0 - 20.0, N0)]
    (layer,) = trench_layers(trenches, AREAS)
    # Both start in the west, so the west lists them: one class, one colour and one label each.
    assert (layer["name"], layer["category"], layer["area"]) == (TRENCH_LAYER, "drilling", "West")
    assert layer["visible_default"] is True
    assert [(item["label"], item["count"]) for item in layer["classes"]] == [
        ("TR-01", 1),
        ("TR-02", 1),
    ]
    assert [item["colour"] for item in layer["classes"]] == [t["colour"] for t in trenches]
    ring = layer["rings"][0]
    assert ring["cls"] == layer["classes"][0]["key"] and ring["label"] == "TR-01"
    assert ring["pts"] == [[E0 - 100.0, N0], [E0 - 20.0, N0]]
    # Its details are the run's own values.
    assert ring["attributes"]["drill_run"] == "drill"
    assert ring["attributes"]["expected_target_m"] == pytest.approx(31.2, abs=0.05)
    assert (ring["attributes"]["target_m_p10"], ring["attributes"]["target_m_p90"]) == (0.0, 60.0)
    assert ring["attributes"]["length_m"] == 80.0
    record = ring["proposed_trench"]
    assert (record["id"], record["run"], record["drawn"]) == ("TR-01", "drill", 2)
    assert (record["ground_kind"], record["region_id"], record["programme_rank"]) == (
        "target", "TV01", 1,
    )  # fmt: skip
    assert (record["trench_m"], record["stepped_m"], record["pits"]) == (70.0, 10.0, 2)
    assert record["volume_m3"] == 843.0 and record["samples"] == 62
    assert record["cost_usd"] is None and record["information_gain_nats"] == 0.18
    assert record["strike_source"] == "measured attitudes" and record["families"] == []


def test_a_trench_across_a_shared_anomaly_names_its_kind_and_the_evidence_agreeing(tmp_path):
    from mining_pipeline.products.proposed_trenches import proposed_trenches

    drill = with_trenches(
        empty_drill_run(tmp_path / "drill", epsg=EPSG), E0, N0, ("TR-01", "TR-SA01"),
        ("target", "shared anomaly"),
    )  # fmt: skip
    trenches, _ = proposed_trenches([drill])
    shared = trenches[1]["record"]
    assert (shared["id"], shared["ground_kind"], shared["region_id"]) == (
        "TR-SA01", "shared anomaly", "SA02",
    )  # fmt: skip
    assert shared["families"] == ["IP sections", "soil anomalies"]
    assert shared["persistence_max_in_reach"] == 0.0


def test_a_run_that_designed_no_hole_still_draws_its_trenches_and_says_so(tmp_path):
    from mining_pipeline.engine.workflows.interpretation_scene import _proposal_notes
    from mining_pipeline.products.proposed_holes import proposed_holes
    from mining_pipeline.products.proposed_trenches import PROPOSED_TRENCH_NOTE, proposed_trenches

    trenched = with_trenches(empty_drill_run(tmp_path / "trenched", epsg=EPSG), E0 + 100.0, N0)
    empty = empty_drill_run(tmp_path / "empty", epsg=EPSG)
    holes, proposals = proposed_holes([trenched, empty], epsg=EPSG, areas=AREAS)
    trenches, runs = proposed_trenches([trenched, empty])
    assert holes == [] and [trench["id"] for trench in trenches] == ["TR-01"]
    assert runs == [{"run": "trenched", "drawn": ["TR-01"]}, {"run": "empty", "drawn": []}]
    notes = _proposal_notes(holes, proposals, runs)
    assert notes == [
        PROPOSED_TRENCH_NOTE,
        "trenched designed no hole; no proposed hole of it is drawn, only its programme "
        "trenches (TR-01).",
        "empty designed no hole; no proposed hole of it is drawn.",
    ]
    assert "A planned trench is not a dug one" in PROPOSED_TRENCH_NOTE
    # A run of neither holes nor trenches draws no trench layer and no trench note.
    assert _proposal_notes([], proposals[1:], runs[1:]) == [
        "empty designed no hole; no proposed hole of it is drawn."
    ]


def test_two_runs_trenches_of_one_id_are_told_apart_by_their_runs(tmp_path):
    from mining_pipeline.products.proposed_trenches import proposed_trenches

    first = with_trenches(empty_drill_run(tmp_path / "first", epsg=EPSG), E0, N0)
    second = with_trenches(empty_drill_run(tmp_path / "second", epsg=EPSG), E0, N0 + 200.0)
    trenches, _ = proposed_trenches([first, second])
    assert [trench["label"] for trench in trenches] == ["TR-01 · first", "TR-01 · second"]
    # Each run's colours start again with its own first trench.
    assert trenches[0]["colour"] == trenches[1]["colour"]


def test_the_view_draws_the_programme_trenches_and_no_proposed_survey(tmp_path):
    """A drill run that designed trenches and valued the surveys that would settle its near
    miss: the view draws and records its trenches, and leaves its surveys to its drill package
    (the owner's decision of 24 November 2026: no survey is proposed in the view)."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products.proposed_trenches import PROPOSED_TRENCH_NOTE, TRENCH_LAYER
    from tests.test_interpretation_scene import EPSG as VIEW_EPSG
    from tests.test_interpretation_scene import SOUTH, WEST, _spec

    spec = _spec(tmp_path)
    trenched = with_surveys(
        with_trenches(
            empty_drill_run(tmp_path / "trenched", epsg=VIEW_EPSG),
            WEST + 400.0,
            SOUTH + 400.0,
            ("TR-01", "TR-02"),
        ),
        WEST + 400.0,
        SOUTH + 400.0,
    )
    facts = execute(spec, tmp_path / "out", drill_runs=[trenched])
    assert facts["proposed_trenches"] == [{"run": "trenched", "drawn": ["TR-01", "TR-02"]}]
    assert facts["layers"]["proposed_trenches"] == 2 and facts["layers"]["proposed_holes"] == 0
    assert TRENCH_LAYER in facts["layers"]["overlays"]
    page = read_scene_payload(tmp_path / "out" / facts["html"])
    (layer,) = [overlay for overlay in page["overlays"] if overlay["name"] == TRENCH_LAYER]
    assert layer["area"] == "Block" and layer["category"] == "drilling"
    assert [ring["label"] for ring in layer["rings"]] == ["TR-01", "TR-02"]
    assert PROPOSED_TRENCH_NOTE in page["scene_notes"]
    assert any("only its programme trenches (TR-01, TR-02)" in note for note in page["scene_notes"])
    # No survey: no layer, ring or label of one, no note on them and nothing in the facts.
    assert facts["layers"]["overlays"] == ["Areas", TRENCH_LAYER]
    labels = {ring.get("label") for overlay in page["overlays"] for ring in overlay["rings"]}
    assert not any(str(label).startswith("F01-") for label in labels), labels
    assert not any("survey" in note.casefold() for note in page["scene_notes"])
    assert "proposed_surveys" not in facts and "proposed_surveys" not in facts["layers"]


def test_the_trench_colours_stand_apart_from_every_hole_colour_and_from_one_another():
    """Each trench colour lies far (CIEDE2000) from the current holes' magenta, the historical
    holes' sage, the proposed holes' class colours, the trench brown and the other trench
    colours."""

    from skimage.color import deltaE_ciede2000, rgb2lab

    from mining_pipeline.products import color_ramps

    def lab(colour):
        return rgb2lab(np.asarray(colour, float).reshape(1, 1, 3)).reshape(3)

    trenches = [color_ramps.hex_to_rgb(colour) for colour in color_ramps.PROPOSED_TRENCH_COLOURS]
    holes = [
        color_ramps.hex_to_rgb(colour) for colour in color_ramps.PROPOSED_HOLE_COLOURS.values()
    ]
    drilled = color_ramps.hex_to_rgb(color_ramps.DRILL_TRACE_COLOUR)
    historical = color_ramps.hex_to_rgb(color_ramps.HISTORICAL_HOLE_COLOUR)
    brown = color_ramps.hex_to_rgb(color_ramps.TRENCH_COLOUR)
    for k, colour in enumerate(trenches):
        assert float(deltaE_ciede2000(lab(colour), lab(drilled))) > 30
        assert float(deltaE_ciede2000(lab(colour), lab(historical))) > 25
        assert min(float(deltaE_ciede2000(lab(colour), lab(hole))) for hole in holes) > 15
        assert float(deltaE_ciede2000(lab(colour), lab(brown))) > 25
        others = [other for j, other in enumerate(trenches) if j != k]
        assert min(float(deltaE_ciede2000(lab(colour), lab(other))) for other in others) > 40
