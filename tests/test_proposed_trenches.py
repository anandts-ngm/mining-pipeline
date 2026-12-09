"""The trenches finished drill calculations designed, cut into the ground of the licence's 3-D
view: each run's programme trenches, all in one colour, each a channel at its design's
dimensions under the area holding its first point, and those of a run that designed no hole
too."""

from __future__ import annotations

import re

import numpy as np
import pytest
from shapely.geometry import box

from tests.helpers.proposed import (
    REACH,
    ROUTE_M,
    drill_run,
    empty_drill_run,
    with_surveys,
    with_trenches,
    without_access,
)

EPSG = 32649
E0, N0 = 500_000.0, 4_500_000.0
AREAS = [("West", box(E0 - 500, N0 - 500, E0 + 30, N0 + 500)), ("East", box(E0 + 30, N0 - 500, E0 + 500, N0 + 500))]  # fmt: skip


def terrain(eastings, northings):
    """A tilted plane, so a wall's top follows the ground at the wall."""

    return 1000.0 + 0.05 * (np.asarray(eastings) - E0) + 0.02 * (np.asarray(northings) - N0)


def test_a_runs_programme_trenches_are_cut_into_the_ground_in_one_colour(tmp_path):
    """Every programme trench is one colour, the shared standard's proposed-trench colour, and a
    channel in the drilling list of its drill programme's area, or of the area holding its first
    point where its run names none: each stretch dug as a trench or a stepped trench to the
    design's reach, its floor level and the design's width, its walls upright for the lowest
    1.52 m and sloped 1 to 1 above, each pit a square pit of the design's size, and the stretches
    dug neither way left as ground; its record carries its dug stretches and pits by chainage,
    its details and its dimensions."""

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.proposed_trenches import (
        BENCH_M,
        TRENCH_LAYER,
        proposed_trenches,
        trench_channels,
    )

    drill = with_trenches(
        drill_run(tmp_path / "drill", E0, N0, epsg=EPSG), E0 - 100.0, N0, ("TR-01", "TR-02")
    )
    trenches, runs = proposed_trenches([drill])
    # The programme in its order; the option beside the first is the package's to list.
    assert [trench["id"] for trench in trenches] == ["TR-01", "TR-02"]
    assert runs == [{"run": "drill", "drawn": ["TR-01", "TR-02"]}]
    colour = list(color_ramps.hex_to_rgb(color_ramps.PROPOSED_TRENCH_COLOUR))
    assert [trench["colour"] for trench in trenches] == [colour, colour]
    first = trenches[0]
    assert list(first["geometry"].coords) == [(E0 - 100.0, N0), (E0 - 20.0, N0)]
    assert first["pieces"] == [(0.0, 40.0, "trench"), (50.0, 80.0, "stepped trench")]
    assert first["pits"] == [42.0, 47.0]
    # The run recorded no trench settings: the standard's dimensions, and it says so.
    size = first["dimensions"]
    assert (size["depth_m"], size["floor_width_m"], size["wall_slope_h_per_v"]) == (3.0, 1.0, 1.0)
    assert (size["pit_width_m"], size["pit_depth_m"]) == (1.0, 1.5)
    assert size["top_width_m"] == pytest.approx(3.96)
    assert size["source"].startswith("the standard's trench defaults")

    layers, facts = trench_channels(trenches, terrain, AREAS)
    assert [layer["name"] for layer in layers] == ["TR-01", "TR-02"]
    layer = layers[0]
    # Both start in the west and their run names no area, so the west lists them, each a trench
    # of its own in the drilling list.
    assert {trench["programme_area"] for trench in trenches} == {None}
    assert (layer["category"], layer["area"], layer["group"]) == (
        "drilling", "West", f"{TRENCH_LAYER}: TR-01",
    )  # fmt: skip
    # A trench of a run about the east is listed under the east wherever it starts, as its
    # programme's holes are (F03).
    eastern, _ = trench_channels([{**trenches[0], "programme_area": "East"}], terrain, AREAS)
    assert eastern[0]["area"] == "East"
    assert layer["visible_default"] is True
    assert layer["legend"]["classes"] == [
        {"key": "planned", "label": "Proposed trench: planned, not dug",
         "colour": color_ramps.PROPOSED_TRENCH_COLOUR}
    ]  # fmt: skip
    trench = layer["trench"]
    assert trench["id"] == "TR-01" and trench["outline_rgb"] == colour
    assert trench["start"][:2] == [E0 - 100.0, N0] and trench["line"] == [
        [E0 - 100.0, N0],
        [E0 - 20.0, N0],
    ]
    # The ground is opened over each dug stretch at its width at the ground, and over each pit.
    openings = [(o["line"][0][0] - (E0 - 100.0), o["line"][-1][0] - (E0 - 100.0), round(o["half_width_m"], 6)) for o in trench["openings"]]  # fmt: skip
    assert openings == [(0.0, 40.0, 1.98), (50.0, 80.0, 1.98), (41.5, 42.5, 0.5), (46.5, 47.5, 0.5)]
    # The page draws its dug stretches and pits on its line by chainage, a stepped stretch's
    # benches ticked; the stretches dug neither way are gaps, of which nothing is recorded.
    assert trench["pieces"] == [[0.0, 40.0, "trench"], [50.0, 80.0, "stepped"]]
    assert trench["pits"] == [42.0, 47.0] and trench["bench_m"] == BENCH_M == 5.0
    assert "undug" not in trench
    # Its details are the run's own values, with the channel's dimensions.
    record = trench["proposed"]
    assert (record["id"], record["run"], record["drawn"]) == ("TR-01", "drill", 2)
    assert (record["ground_kind"], record["region_id"], record["programme_rank"]) == (
        "target", "TV01", 1,
    )  # fmt: skip
    assert (record["trench_m"], record["stepped_m"], record["pits"]) == (70.0, 10.0, 2)
    assert record["volume_m3"] == 843.0 and record["samples"] == 62
    assert record["cost_usd"] is None and record["information_gain_nats"] == 0.18
    assert record["strike_source"] == "measured attitudes" and record["families"] == []
    assert (record["depth_m"], record["floor_width_m"], record["vertical_wall_m"]) == (
        3.0,
        1.0,
        1.52,
    )
    assert record["top_width_m"] == 3.96
    # Every corner of a dug stretch lies on the ground at a lip, half the width at the ground from
    # the centre-line, or half the floor's width from it, where the walls are upright: at the
    # floor, level across and 3 m below the ground on the centre-line, or at the knee 1.52 m above
    # it. A pit's corners lie 1.5 m below the ground.
    from mining_pipeline.core.datasets.scientific_scene import decode_display_surface

    points, faces = decode_display_surface(layer)
    ground = terrain(points[:, 0], points[:, 1])
    centre = terrain(points[:, 0], np.full(len(points), N0))
    across = np.abs(points[:, 1] - N0)
    along = points[:, 0] - (E0 - 100.0)
    in_pit = ((along > 41.4) & (along < 42.6)) | ((along > 46.4) & (along < 47.6))
    lips = np.isclose(ground, points[:, 2], atol=2e-3)
    sunk = ~lips & ~in_pit
    assert np.allclose(across[lips & ~in_pit], 1.98, atol=1e-3)
    assert np.allclose(across[sunk], 0.5, atol=1e-3)
    trenched = sunk & (along <= 40.0)
    assert set(np.round(centre[trenched] - points[trenched, 2], 3)) == {3.0, 1.48}
    # The stepped stretch is dug in 5 m benches, each floor level both ways, 3 m below the ground
    # on the centre-line at the bench's middle, the ground rising evenly along it.
    for k in range(6):
        bench = sunk & (along > 50.0 + 5 * k) & (along < 55.0 + 5 * k)
        floor = terrain(E0 - 100.0 + 52.5 + 5 * k, N0) - 3.0
        assert set(np.round(points[bench, 2] - floor, 3)) == {0.0, 1.52}, k
    assert np.allclose((ground - points[:, 2])[in_pit & ~lips], 1.5, atol=0.02)
    assert np.allclose(across[in_pit], 0.5, atol=1e-3)
    assert len(faces) and facts[0]["drawn"] and facts[0]["pits"] == 2 and facts[0]["pieces"] == 2
    assert "undug_drawn_dashed_m" not in facts[0]


def test_a_run_s_own_trench_settings_set_the_channel(tmp_path):
    """A run that recorded its trench settings is drawn at them: a reach no deeper than 1.52 m
    needs no sloped walls, so the trench is as wide at the ground as at its floor."""

    import json

    from mining_pipeline.products.proposed_trenches import proposed_trenches, trench_channels

    drill = with_trenches(empty_drill_run(tmp_path / "drill", epsg=EPSG), E0, N0)
    settings = {"reach_m": 1.2, "width_m": 2.0, "wall_slope_h_per_v": 1.0, "pit_width_m": 1.2, "pit_depth_m": 1.0}  # fmt: skip
    (drill / "06_designs" / "Designs_Summary.json").write_text(
        json.dumps({"trenches": {"settings": settings}}), encoding="utf-8"
    )
    (trench,), _ = proposed_trenches([drill])
    size = trench["dimensions"]
    assert size["source"] == "the run's trench settings"
    assert (size["depth_m"], size["wall_slope_h_per_v"], size["top_width_m"]) == (1.2, 0.0, 2.0)
    (layer,), _ = trench_channels([trench], terrain, AREAS)
    halves = {opening["half_width_m"] for opening in layer["trench"]["openings"]}
    assert halves == {1.0, 0.6}


def _section(layer, along_m: float, *, start: float = E0 - 100.0):
    """The corners of a channel's cross-section ``along_m`` metres along a trench laid east from
    ``start`` on level ground at 1000 m: each one's distance from the centre-line and depth."""

    from mining_pipeline.core.datasets.scientific_scene import decode_display_surface

    points, _ = decode_display_surface(layer)
    at = points[np.isclose(points[:, 0] - start, along_m, atol=1e-3)]
    return {(round(abs(y - N0), 3), round(1000.0 - z, 3)) for _, y, z in at}


def test_a_trench_deeper_than_1_52_m_is_upright_below_and_sloped_above_it(tmp_path):
    """The owner's request of 8 December 2026: a proposed trench is drawn as a channel with a
    wall on each side and a flat floor, at true scale. At the 3 m reach its floor is 1 m wide,
    3 m down and level across, its walls upright for the lowest 1.52 m and sloped 1 to 1 above to
    the ground, 3.96 m apart there: 5.19 m2 of section, less than the 12 m2 the design's volume is
    taken at. A 1.5 m reach needs no slope: the section is a rectangle."""

    import json

    from mining_pipeline.core.drilling.trench_settings import TrenchSearch
    from mining_pipeline.products.proposed_trenches import proposed_trenches, trench_channels

    def level(eastings, northings):
        return np.full(np.shape(eastings), 1000.0)

    drill = with_trenches(empty_drill_run(tmp_path / "drill", epsg=EPSG), E0 - 100.0, N0)
    (trench,), _ = proposed_trenches([drill])
    size = trench["dimensions"]
    assert (size["vertical_wall_m"], size["wall_slope_h_per_v"]) == (1.52, 1.0)
    assert size["top_width_m"] == pytest.approx(3.96)
    (layer,), _ = trench_channels([trench], level, AREAS)
    section = _section(layer, 20.0)
    assert section == {(1.98, 0.0), (0.5, 1.48), (0.5, 3.0)}
    # Left lip, knee, foot, then the right's in turn: the section's area by the shoelace rule.
    corners = np.array([(1.98, 0.0), (0.5, -1.48), (0.5, -3.0), (-0.5, -3.0), (-0.5, -1.48), (-1.98, 0.0)])  # fmt: skip
    x, z = corners.T
    area = 0.5 * abs(np.dot(x, np.roll(z, -1)) - np.dot(z, np.roll(x, -1)))
    assert area == pytest.approx(5.19, abs=0.01) and TrenchSearch().section_m2() == 12.0

    settings = {"reach_m": 1.5, "width_m": 1.0, "wall_slope_h_per_v": 1.0, "pit_width_m": 1.0, "pit_depth_m": 1.5}  # fmt: skip
    (drill / "06_designs" / "Designs_Summary.json").write_text(
        json.dumps({"trenches": {"settings": settings}}), encoding="utf-8"
    )
    (shallow,), _ = proposed_trenches([drill])
    size = shallow["dimensions"]
    assert (size["vertical_wall_m"], size["wall_slope_h_per_v"], size["top_width_m"]) == (1.5, 0.0, 1.0)  # fmt: skip
    (layer,), _ = trench_channels([shallow], level, AREAS)
    assert _section(layer, 20.0) == {(0.5, 0.0), (0.5, 1.5)}
    assert _section(layer, 60.0) == {(0.5, 0.0), (0.5, 1.5)}


def test_a_stepped_stretch_is_dug_in_level_benches_with_upright_risers_between(tmp_path):
    """On ground rising 2 m in 5 m along the trench, its stepped stretch (50 to 80 m) is dug in
    5 m benches: each floor level both ways, 3 m below the ground on the centre-line at the
    bench's middle, and between two benches an upright riser across the channel from the lower
    floor up to the ground, facing the lower bench. Every face of the trench winds to face into
    the channel, which the page draws alone."""

    from mining_pipeline.core.datasets.scientific_scene import decode_display_surface
    from mining_pipeline.products.proposed_trenches import proposed_trenches, trench_channels

    start = E0 - 100.0

    def rising(eastings, northings):
        return 1000.0 + 0.4 * (np.asarray(eastings, float) - start) + 0.0 * np.asarray(northings)

    drill = with_trenches(empty_drill_run(tmp_path / "drill", epsg=EPSG), start, N0)
    trenches, _ = proposed_trenches([drill])
    (layer,), _ = trench_channels(trenches, rising, AREAS)
    points, faces = decode_display_surface(layer)
    corners = points[faces]
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    middles = corners.mean(axis=1)
    along = middles[:, 0] - start
    stepped = (along > 49.99) & (along < 80.01)

    def bench_floor(k):
        return 1000.0 + 0.4 * (52.5 + 5.0 * k) - 3.0

    # A bench's floor is level both ways: every horizontal face of the stepped stretch lies at
    # its bench's floor, and the six benches have one each.
    level = stepped & (np.abs(normals[:, 2]) > 0.999)
    benches = np.clip((along[level] - 50.0) // 5.0, 0, 5).astype(int)
    assert set(benches) == set(range(6))
    assert np.allclose(corners[level][:, :, 2], bench_floor(benches)[:, None], atol=2e-3)
    assert (normals[level, 2] > 0).all()
    # The faces across the channel: an upright end wall at each end of each dug stretch facing
    # into it, and at each bench's end a riser facing back down to the lower bench, from its
    # floor to the ground.
    across = np.abs(normals[:, 0]) > 0.999
    for edge, facing in ((0, 1), (40, -1), (50, 1), (55, -1), (60, -1), (65, -1), (70, -1), (75, -1), (80, -1)):  # fmt: skip
        at = across & np.isclose(along, edge, atol=1e-3)
        assert at.any() and (np.sign(normals[at, 0]) == facing).all(), edge
        assert np.allclose(corners[at][:, :, 0] - start, edge, atol=1e-3), edge
        if 50 < edge < 80:
            z = corners[at][:, :, 2]
            k = (edge - 55) // 5
            assert z.min() == pytest.approx(bench_floor(k), abs=2e-3), edge
            assert z.max() == pytest.approx(1000.0 + 0.4 * edge, abs=2e-3), edge
    # Every other face of the trench and its benches faces in toward its centre-line and up
    # toward the ground over it.
    dug = (along < 40.01) | stepped
    other = dug & ~across
    inward = np.c_[np.zeros(len(middles)), N0 - middles[:, 1], rising(middles[:, 0], N0) - middles[:, 2]]  # fmt: skip
    assert (np.einsum("ij,ij->i", normals[other], inward[other]) > 0).all()


def test_a_trench_off_the_view_s_terrain_is_recorded_not_drawn(tmp_path):
    from mining_pipeline.products.proposed_trenches import proposed_trenches, trench_channels

    drill = with_trenches(empty_drill_run(tmp_path / "drill", epsg=EPSG), E0, N0)
    trenches, _ = proposed_trenches([drill])

    def nowhere(eastings, northings):
        return np.full(np.shape(eastings), np.nan)

    layers, facts = trench_channels(trenches, nowhere, AREAS)
    assert layers == [] and facts[0]["drawn"] is False and "terrain" in facts[0]["reason"]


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


def along_strike(drill):
    """``drill`` (from ``with_trenches`` with ids TR-01 and TR-01-2) with its second programme
    trench a further trench along the strike of the first's ground, TV01, 60 m north of it and
    named after it, as the drill calculation lays and names them (the owner's decision of 8
    December 2026)."""

    import pandas as pd

    from mining_pipeline.core.drilling.trench_design import GROUND_COLUMNS

    designs = drill / "06_designs"
    table = pd.read_csv(designs / "Trench_Designs.csv", dtype={"trench_id": str})
    first, further = table.trench_id == "TR-01", table.trench_id == "TR-01-2"
    table.loc[first, ["ground_trench", "along_strike_m", "added_information_nats"]] = [1, 0.0, 0.18]
    table.loc[further, ["region_id", "design_id", "option_rank", "ground_trench"]] = [
        "TV01", "TV01-TR03", None, 2,
    ]  # fmt: skip
    table.loc[further, ["along_strike_m", "added_information_nats", "added_information_se_nats"]] = [
        60.0, 0.12, 0.01,
    ]  # fmt: skip
    table.to_csv(designs / "Trench_Designs.csv", index=False)
    ground = dict.fromkeys(GROUND_COLUMNS) | {
        "ground_id": "TV01", "ground_kind": "target", "status": "trenched",
        "programme_trench": "TR-01", "programme_trenches": "TR-01; TR-01-2",
    }  # fmt: skip
    pd.DataFrame([ground], columns=list(GROUND_COLUMNS)).to_csv(
        designs / "Trench_Grounds.csv", index=False
    )
    return drill


def test_a_ground_s_trenches_along_its_strike_are_each_cut_and_name_their_place(tmp_path):
    """A ground with a strike may have several programme trenches along it: the view cuts each,
    and each one's details carry its place among its ground's trenches, how far along the strike
    it lies from the first and what it adds to those chosen before it."""

    from mining_pipeline.products.proposed_trenches import proposed_trenches, trench_channels

    drill = with_trenches(
        empty_drill_run(tmp_path / "drill", epsg=EPSG), E0, N0, ("TR-01", "TR-01-2")
    )
    trenches, runs = proposed_trenches([along_strike(drill)])
    assert runs == [{"run": "drill", "drawn": ["TR-01", "TR-01-2"]}]
    first, further = (trench["record"] for trench in trenches)
    assert first["region_id"] == further["region_id"] == "TV01"
    assert (first["ground_trench"], further["ground_trench"]) == (1, 2)
    assert (further["along_strike_m"], further["added_information_nats"]) == (60.0, 0.12)
    assert first["ground_trenches"] == further["ground_trenches"] == ["TR-01", "TR-01-2"]
    assert further["first_trench"] == "TR-01" and further["design_id"] == "TV01-TR03"
    layers, _ = trench_channels(trenches, terrain, AREAS)
    assert [layer["name"] for layer in layers] == ["TR-01", "TR-01-2"]
    assert [layer["trench"]["proposed"]["ground_trench"] for layer in layers] == [1, 2]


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
    # Every trench is the one colour.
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
    assert [item["id"] for item in facts["proposed_trench_channels"] if item["drawn"]] == [
        "TR-01", "TR-02",
    ]  # fmt: skip
    page = read_scene_payload(tmp_path / "out" / facts["html"])
    channels = [item for item in page["textured"] if (item.get("trench") or {}).get("proposed")]
    assert [item["trench"]["id"] for item in channels] == ["TR-01", "TR-02"]
    assert {(item["area"], item["category"]) for item in channels} == {("Block", "drilling")}
    assert TRENCH_LAYER not in facts["layers"]["overlays"]
    assert PROPOSED_TRENCH_NOTE in page["scene_notes"]
    assert any("only its programme trenches (TR-01, TR-02)" in note for note in page["scene_notes"])
    # No survey: no layer, ring or label of one, no note on them and nothing in the facts.
    assert facts["layers"]["overlays"] == ["Sub-areas"]
    labels = {ring.get("label") for overlay in page["overlays"] for ring in overlay["rings"]}
    assert not any(str(label).startswith("F01-") for label in labels), labels
    # A hole's path is desurveyed; no note speaks of a survey.
    assert not any(re.search(r"survey", note.casefold()) for note in page["scene_notes"])
    assert "proposed_surveys" not in facts and "proposed_surveys" not in facts["layers"]


def test_the_trench_colour_stands_apart_from_everything_a_view_or_sheet_draws():
    """The one proposed-trench colour lies far (CIEDE2000) from the hole colours, the dug trench's
    brown rim and dark walls, the deposit colours, the barren grey and the white glow, the
    coincidence blue, the surveys, the boundary and areas, and no nearer than 16 to any palette
    data or shells are drawn in; the distances its comment states."""

    import matplotlib
    from skimage.color import deltaE_ciede2000, rgb2lab

    from mining_pipeline.products import color_ramps, dug_trenches, map_sheets
    from mining_pipeline.products.drill_package_sections import REGION_COLOUR
    from mining_pipeline.products.scene_compose import shell_colour

    def lab(colours):
        return rgb2lab(np.asarray(colours, float).reshape(-1, 1, 3)).reshape(-1, 3)

    trench = lab([color_ramps.hex_to_rgb(color_ramps.PROPOSED_TRENCH_COLOUR)])

    def nearest(colours) -> float:
        colours = [
            color_ramps.hex_to_rgb(c) if isinstance(c, str) and c.startswith("#")
            else matplotlib.colors.to_rgb(c) if isinstance(c, str) else c
            for c in colours
        ]  # fmt: skip
        other = lab(colours)
        return float(deltaE_ciede2000(np.repeat(trench, len(other), 0), other).min())

    def ramp(key):
        return [color_ramps.sample(key, t) for t in np.linspace(0, 1, 129)]

    shells = [
        shell_colour(quantity, level)
        for quantity, scale in color_ramps.SHELL_SCALES.items()
        for level in np.geomspace(scale.minimum, scale.maximum, 129)
    ] + [shell_colour(quantity) for quantity in color_ramps.SHELL_CLASS_POSITIONS]
    geology = [
        matplotlib.colormaps[name](i)[:3]
        for name in color_ramps.GEOLOGY_PALETTES
        for i in range(matplotlib.colormaps[name].N)
    ]
    terrain_ramp = [
        matplotlib.colormaps["terrain"](0.25 + 0.75 * t)[:3] for t in np.linspace(0, 1, 129)
    ]
    expected = {
        "current holes": ([color_ramps.DRILL_TRACE_COLOUR], 56.2),
        "historical holes": ([color_ramps.HISTORICAL_HOLE_COLOUR], 45.0),
        "proposed holes": ([color_ramps.PROPOSED_HOLE_COLOUR], 71.6),
        "trench brown": ([color_ramps.TRENCH_COLOUR], 24.1),
        "dug walls": ([dug_trenches.FLOOR_COLOUR, dug_trenches.UNLOGGED_COLOUR], 17.0),
        "deposit models": (list(color_ramps.DEPOSIT_MODEL_COLOURS.values()), 27.2),
        "barren grey": ([color_ramps.DEPOSIT_BARREN_COLOUR], 30.4),
        "white glow": ([color_ramps.DEPOSIT_GLOW_COLOUR], 62.0),
        "coincidence": ([color_ramps.COINCIDENCE_COLOUR], 65.2),
        "surveys": (list(color_ramps.PROPOSED_SURVEY_COLOURS.values()), 21.3),
        "boundary": ([map_sheets.BOUNDARY_COLOUR], 18.5),
        "areas": ([map_sheets.AREA_COLOUR], 39.1),
        "package holes": (
            [
                *color_ramps.PROPOSED_HOLE_COLOURS,
                color_ramps.PROPOSED_OPTION_COLOUR,
                REGION_COLOUR,
            ],
            24.5,
        ),
        "YlOrRd": (ramp("geochemistry"), 21.0),
        "viridis": (ramp("resistivity"), 40.5),
        "plasma": (ramp("chargeability"), 32.0),
        "rainbow": (ramp("magnetic_field"), 23.3),
        "RdBu_r": (ramp("signed_geophysics"), 20.1),
        "cividis": (ramp("magnitude"), 28.9),
        "greys": (ramp("hillshade"), 23.5),
        "terrain": (terrain_ramp, 18.3),
        "geology": (geology, 16.4),
        "shells": (shells, 25.1),
    }
    for name, (colours, distance) in expected.items():
        assert nearest(colours) == pytest.approx(distance, abs=0.06), name


#: Run in the page before its first frame: the tree, the label, the legend and the details of a
#: proposed trench, the ground cut open over it close up, given back when it is hidden, and its
#: rim far off.
CHANNEL_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try {
  const context=canvas.getContext('webgl2');
  // scene_three reads the trenches' pictures itself: drawn once nothing is in flight.
  for(let k=0;k<100;k++){draw();if(three.pending()===0)break;await new Promise(r=>setTimeout(r,50));}
  const index=(S.textured||[]).findIndex(t=>t.trench&&t.trench.proposed),t=S.textured[index].trench,m=textured.find(x=>x.index===index);
  result.headings=[...document.querySelectorAll('#layers-drilling .grp')].map(g=>g.textContent);
  result.buttons=[...document.querySelectorAll('#layers-drilling button[data-inspect]')].map(b=>b.textContent);
  draw();result.label=[...document.querySelectorAll('#labels [data-inspect]')].filter(l=>l.dataset.inspect==='trench:'+index).map(l=>l.textContent);
  updateLegend();result.legend=document.getElementById('legend').textContent;
  inspector.inspect('trench:'+index);const panel=document.getElementById('feature-inspector');
  result.title=panel.querySelector('h2').textContent;result.details=panel.textContent;
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
  // Two trenches, each opened at two dug stretches and two pits, each rimmed, and each trench's
  // line along its dug stretches, its stepped one ticked at its benches and its pits squared.
  result.lines=trenchCutOf(textured.filter(x=>isTrench(x)&&texturedVisible[x.toggle]).map(x=>x.index),4096).lines.map(l=>({weight:l.weight,paths:l.paths.length,marks:(l.marks||[]).map(m=>m.kind),far:l.far||null,dashed:!!l.dashed}));
  // A trench recorded as outlined dashed and not cut: its rims dashed, the ground left whole and
  // its line kept at every distance, as no channel shows in its place.
  const plan=S.textured[index].trench;plan.outline_style='dashed';plan.cut=false;
  const uncut=trenchCutOf([index],4096);delete plan.outline_style;delete plan.cut;
  result.uncut={ground:uncut.textures===null,dashed:uncut.lines.filter(l=>l.weight==='track').map(l=>!!l.dashed),far:uncut.lines.filter(l=>l.far).length};
  const pixel=(e,n,z)=>{const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   const p=project(e,n,z),x=Math.round(p.x),y=canvas.height-1-Math.round(p.y),i=4*(y*canvas.width+x);return [data[i],data[i+1],data[i+2]];};
  // Close up, looking straight down into its first dug stretch with the ground opaque: its floor
  // in the trench's colour, the ground 6 m beside it, beyond its lip.
  showGround=showFloor=false;camera.orient(0,0);
  const o=t.openings[0],a=o.line[0],b=o.line[o.line.length-1],e=(a[0]+b[0])/2,n=(a[1]+b[1])/2,z=terrainZ(e,n);
  camera.frame([e-O[0],n-O[1],(z-3-O[2])*vexag],14);draw();
  result.opacity=groundOpacity;result.floor=pixel(e,n,z-3);result.beside=pixel(e,n+6,terrainZ(e,n+6));
  // Hidden, the trench gives the ground back.
  texturedVisible[m.toggle]=false;draw();result.hidden=pixel(e,n,z-3);texturedVisible[m.toggle]=true;
  // Far off its rim keeps a few pixels' width in the trench's colour, and not once it is hidden.
  camera.frame([e-O[0],n-O[1],(z-O[2])*vexag],3000);
  const rimmed=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   const p=project(e,n,z),cx=Math.round(p.x),cy=canvas.height-1-Math.round(p.y),rim=t.outline_rgb.map(v=>Math.round(v*255));let found=0;
   for(let y=cy-8;y<=cy+8;y++)for(let x=cx-8;x<=cx+8;x++){const i=4*(y*canvas.width+x);if(Math.abs(data[i]-rim[0])+Math.abs(data[i+1]-rim[1])+Math.abs(data[i+2]-rim[2])<60)found++;}return found;};
  S.textured.forEach((r,k)=>{if(k!==index&&r.trench){const other=textured.find(x=>x.index===k);if(other)texturedVisible[other.toggle]=false;}});
  result.rim=rimmed();texturedVisible[m.toggle]=false;result.rimHidden=rimmed();texturedVisible[m.toggle]=true;result.glError=context.getError();
 }catch(err){result.error=String(err&&err.stack||err);}
 const out=document.createElement('pre');out.id='channel-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""


def test_the_page_cuts_a_proposed_trench_into_the_ground_and_gives_it_back_when_hidden(tmp_path):
    """In the page a proposed trench is a row under Drilling, Proposed trenches, labelled with its
    id, one legend entry for every trench, planned and not dug; its details say so and give its
    dimensions. Looking down into it with the ground opaque its floor shows in its colour, the
    ground beside its lip; hiding it gives the ground back; far off its rim keeps a few pixels'
    width."""

    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products import color_ramps
    from tests.helpers.browser import before_first_draw, browser_result, require_browser
    from tests.test_interpretation_scene import EPSG as VIEW_EPSG
    from tests.test_interpretation_scene import SOUTH, WEST, _spec

    browser = require_browser("a proposed trench cut into the ground")
    spec = _spec(tmp_path)
    trenched = with_trenches(
        empty_drill_run(tmp_path / "trenched", epsg=VIEW_EPSG),
        WEST + 400.0,
        SOUTH + 400.0,
        ("TR-01", "TR-02"),
    )
    facts = execute(spec, tmp_path / "out", drill_runs=[trenched])
    page = (tmp_path / "out" / facts["html"]).read_text(encoding="utf-8")
    path = tmp_path / "out" / "channel.html"
    result = browser_result(
        browser, tmp_path, before_first_draw(page, CHANNEL_CHECKS), "channel-result",
        window="900,700", budget_ms=6000, timeout=90, path=path,
        url=path.as_uri(),
    )  # fmt: skip
    assert "error" not in result, result
    assert result["glError"] == 0
    assert "Proposed trenches" in result["headings"]
    assert result["buttons"][:2] == ["TR-01", "TR-02"]
    assert result["label"] == ["TR-01"]
    for words in (
        "Proposed trenches (2)",
        "Proposed trench: planned, not dug",
        "ticked at each bench",
    ):
        assert words in result["legend"], (words, result["legend"])
    assert result["title"] == "TR-01"
    for words in (
        "Planned, not dug",
        "3 m deep, 1 m wide at the floor and 3.96 m at the ground",
        "1 m square, 1.5 m deep",
        "the standard's trench defaults",
    ):
        assert words in result["details"], (words, result["details"])
    rim = {"weight": "track", "paths": 1, "marks": [], "far": None, "dashed": False}
    line = {
        "weight": "survey",
        "paths": 2,
        "marks": ["tick"] * 5 + ["square"] * 2,
        "far": {"metres": pytest.approx(1.98), "px": pytest.approx(2.125)},
        "dashed": False,
    }
    assert result["lines"] == 2 * ([rim] * 4 + [line]), result["lines"]
    assert result["uncut"] == {"ground": True, "dashed": [True] * 4, "far": 0}
    colour = np.array(
        [round(255 * c) for c in color_ramps.hex_to_rgb(color_ramps.PROPOSED_TRENCH_COLOUR)]
    )
    floor = np.array(result["floor"])
    # Lit from above, the floor is the trench's brown a little changed: red over green over blue.
    assert floor[0] > floor[1] > floor[2], result
    assert np.abs(floor - colour).max() < 60, result
    assert np.abs(np.array(result["beside"]) - floor).max() > 40, result
    assert np.abs(np.array(result["hidden"]) - floor).max() > 40, result
    assert result["opacity"] == 1
    assert result["rim"] >= 4 and result["rimHidden"] == 0, result


def test_the_packages_draw_every_programme_trench_in_the_one_colour():
    """However many programme trenches a run designed, the trench package draws each in the one
    proposed-trench colour, an option of a programme trench's region dashed in it, an option of a
    region without one grey."""

    from types import SimpleNamespace

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.drill_package_trenches import OTHER_OPTION_COLOUR, trench_colour

    designs = [{"programme": True, "rank": k, "region_id": f"TV0{k}"} for k in (1, 2, 3, 4)]
    designs += [
        {"programme": False, "region_id": "TV01"},
        {"programme": False, "region_id": "TV09"},
    ]
    scene = SimpleNamespace(trench_designs=designs)
    colours = [trench_colour(scene, t) for t in designs]  # ty: ignore[invalid-argument-type]
    assert colours == [color_ramps.PROPOSED_TRENCH_COLOUR] * 5 + [OTHER_OPTION_COLOUR]


def test_a_trench_no_vehicle_reaches_carries_its_asterisk_flag_and_footnote_in_the_view(tmp_path):
    from mining_pipeline.core.drilling.collar_sites import site_footnote
    from mining_pipeline.products.proposed_trenches import proposed_trenches

    drill = with_trenches(
        drill_run(tmp_path / "drill", E0, N0, epsg=EPSG), E0 - 100.0, N0, ("TR-01", "TR-02")
    )
    trenches, _ = proposed_trenches([without_access(drill)])
    first, second = trenches
    assert (first["id"], first["label"]) == ("TR-01", "TR-01*")
    assert first["record"]["site_flag"] == "unreachable"
    assert first["record"]["site_note"] == site_footnote({"reachability": REACH}, trench=True)
    assert (second["label"], second["record"]["site_flag"], second["record"]["site_note"]) == (
        "TR-02",
        None,
        None,
    )
    assert [trench["record"]["route_length_m"] for trench in trenches] == [None, ROUTE_M]


def test_a_hole_and_a_trench_no_vehicle_reaches_read_in_mongolian(tmp_path):
    """The details of a hole and a trench kept without an accessible site, their flag and the
    footnote their asterisk refers to, and their collar slope and route read in Mongolian; only
    the data names stay as recorded. The programme's vehicle reach and collar slope are not laid
    on the ground, which carries no image (the owner's decision of 9 December 2026)."""

    from rasterio.transform import from_origin

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from tests.helpers.proposed import with_collar_ground
    from tests.helpers.rasters import write_raster
    from tests.test_interpretation_scene import EPSG as VIEW_EPSG
    from tests.test_interpretation_scene import SOUTH, WEST, _spec
    from tests.test_scene_language import _mongolian

    spec = _spec(tmp_path)
    drill = drill_run(tmp_path / "unsited", WEST + 400.0, SOUTH + 300.0, epsg=VIEW_EPSG)
    drill = without_access(with_trenches(drill, WEST + 400.0, SOUTH + 400.0, ("TR-01",)))
    # The run's terrain is level, then rises one in five and then one in two eastwards, so its
    # collar slope falls in each of its three classes.
    east = WEST - 97.5 + 5.0 * np.arange(260)
    rise = 0.2 * np.clip(east - WEST - 400.0, 0.0, 200.0) + 0.5 * np.maximum(
        0.0, east - WEST - 600.0
    )
    slopes = write_raster(
        tmp_path / "collar_dem.tif",
        np.tile(1000.0 + rise, (260, 1)).astype("float32"),
        crs=f"EPSG:{VIEW_EPSG}",
        transform=from_origin(WEST - 100.0, SOUTH + 1100.0, 5.0, 5.0),
        units="metre",
    )
    drill = with_collar_ground(
        drill,
        slopes,
        np.tile(np.arange(40) % 5 + 1, (40, 1)).astype("uint8"),
        west=WEST,
        north=SOUTH + 1000.0,
        bounds=(WEST + 200.0, SOUTH + 200.0, WEST + 800.0, SOUTH + 800.0),
    )
    facts = execute(spec, tmp_path / "out", drill_runs=[drill])
    page = tmp_path / "out" / facts["html"]
    scene = read_scene_payload(page)
    data = {scene["run_id"], scene["project"], "unsited", "TR-01", "TR-01*", "TV01", "Block"}
    data |= {"TV01-TR01", "TV01-TR02", *(hole["id"] for hole in scene["drillholes"])}
    data |= {"TH-01*", "TV01-0001", "TV01-0002", "TV01-0003", "TV01-0004"}
    assert [hole["label"] for hole in scene["drillholes"]][:2] == ["TH-01* · #1", "TH-02 · #2"]
    assert "surfaces" not in scene
    result = _mongolian(tmp_path, page, data)
    assert "error" not in result, result
    assert result["leftovers"] == [], result["leftovers"]


def test_a_proposed_trench_reads_in_mongolian(tmp_path):
    """Every word the page shows of the proposed trenches, its tree, legend, About and details,
    has its Mongolian; only the data names stay as recorded."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from tests.test_interpretation_scene import EPSG as VIEW_EPSG
    from tests.test_interpretation_scene import SOUTH, WEST, _spec
    from tests.test_scene_language import _mongolian

    trenched = with_trenches(
        empty_drill_run(tmp_path / "trenched", epsg=VIEW_EPSG),
        WEST + 400.0,
        SOUTH + 400.0,
        ("TR-01", "TR-02"),
    )
    facts = execute(_spec(tmp_path), tmp_path / "out", drill_runs=[trenched])
    page = tmp_path / "out" / facts["html"]
    scene = read_scene_payload(page)
    data = {scene["run_id"], scene["project"], "trenched", "TR-01", "TR-02", "TV01", "TV02"}
    data |= {"TV01-TR01", "TV02-TR01", "Block"}
    result = _mongolian(tmp_path, page, data)
    assert "error" not in result, result
    assert result["leftovers"] == [], result["leftovers"]


def test_a_ground_s_trenches_along_its_strike_read_in_mongolian(tmp_path):
    """The details of a ground's trenches along its strike, and the note on proposed trenches
    that says how they are laid and named, read in Mongolian; only the data names stay as
    recorded."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from tests.test_interpretation_scene import EPSG as VIEW_EPSG
    from tests.test_interpretation_scene import SOUTH, WEST, _spec
    from tests.test_scene_language import _mongolian

    trenched = along_strike(
        with_trenches(
            empty_drill_run(tmp_path / "trenched", epsg=VIEW_EPSG),
            WEST + 400.0,
            SOUTH + 400.0,
            ("TR-01", "TR-01-2"),
        )
    )
    facts = execute(_spec(tmp_path), tmp_path / "out", drill_runs=[trenched])
    page = tmp_path / "out" / facts["html"]
    scene = read_scene_payload(page)
    channels = [item["trench"]["proposed"] for item in scene["textured"] if item.get("trench")]
    assert [(item["id"], item["ground_trench"]) for item in channels] == [
        ("TR-01", 1), ("TR-01-2", 2),
    ]  # fmt: skip
    data = {scene["run_id"], scene["project"], "trenched", "TR-01", "TR-01-2", "TV01"}
    data |= {"TV01-TR01", "TV01-TR03", "Block"}
    result = _mongolian(tmp_path, page, data)
    assert "error" not in result, result
    assert result["leftovers"] == [], result["leftovers"]
