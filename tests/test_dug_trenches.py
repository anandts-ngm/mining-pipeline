"""Dug trenches in the licence's 3-D view: channels cut into the ground at true scale
(``products.dug_trenches``), drawn by ``interpretation.scene``."""

from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
import pytest

from tests.helpers import trench_logs as logs
from tests.helpers.browser import before_first_draw, browser_result, require_browser

EPSG = 32649
#: Inside the licence of ``test_interpretation_scene._spec``.
START = (683_480.0, 5_452_500.0)
CLASSES = {
    "GRN": 0,
    "TUF": 1,
    "unlogged": 2,
    "floor": 3,
    "vein": 4,
    "fault": 5,
    "undifferentiated": 6,
}


def terrain(eastings, northings):
    """A tilted plane, so a wall's top follows the ground at the wall and not at the centre."""

    return (
        1000.0 + 0.1 * (np.asarray(eastings) - START[0]) + 0.05 * (np.asarray(northings) - START[1])
    )


def _trench(tmp_path: Path, writer=logs.cyrillic_log, azimuth: float = 90.0, **kwargs):
    from mining_pipeline.core.geology.trench_logs import TrenchLogSource, read_trench_logs

    path = writer(tmp_path / "log.gpkg", logs.Frame(START, azimuth, 0.5), EPSG, **kwargs)
    source = TrenchLogSource(title="logs", path=str(path), azimuth_reference="grid")
    (trench,) = read_trench_logs([source], tmp_path, EPSG).trenches
    return trench


def _frame(trench, points):
    """Each point's chainage and its distance left of the centre-line."""

    (x0, y0), (x1, y1) = trench.line.coords[0][:2], trench.line.coords[-1][:2]
    along = np.array([x1 - x0, y1 - y0]) / trench.length_m
    left = np.array([-along[1], along[0]])
    offset = points[:, :2] - [x0, y0]
    return offset @ along, offset @ left


def test_the_channel_is_cut_into_the_ground_at_its_depth_and_width(tmp_path):
    """Every wall and floor corner lies at the ground below it or the dug depth under that, the
    walls the trench's width apart and the channel the trench's length, at true scale; every
    face looks into the channel, which the page draws alone."""

    from mining_pipeline.products.dug_trenches import channel_mesh

    trench = _trench(tmp_path, azimuth=40.0)
    points, faces, swatch, used, planes = channel_mesh(
        trench, terrain, depth_m=1.2, width_m=9.0, classes=CLASSES
    )
    assert planes == 3 and set(used["depth"]) == {"default"} and set(used["width"]) == {"recorded"}
    cut = swatch < CLASSES["vein"]
    chainage, across = _frame(trench, points[cut])
    assert chainage.min() == pytest.approx(0.0, abs=1e-9)
    assert chainage.max() == pytest.approx(trench.length_m)
    assert np.abs(across) == pytest.approx(np.full(cut.sum(), 0.25))
    ground = terrain(points[cut, 0], points[cut, 1])
    below = ground - points[cut, 2]
    assert (np.isclose(below, 0.0) | np.isclose(below, 1.2)).all(), (
        "a corner off the ground and the floor"
    )
    assert np.isclose(below, 0.0).any() and np.isclose(below, 1.2).any()
    # The channel's floor is everywhere 1.2 m below the ground at its walls.
    floor = swatch == CLASSES["floor"]
    assert np.isclose(terrain(points[floor, 0], points[floor, 1]) - points[floor, 2], 1.2).sum() > 0
    # Each face of the cut is wound to look into the channel, at mid-depth on its centre-line.
    for triangle in faces[cut[faces].all(axis=1)]:
        a, b, c = points[triangle]
        normal = np.cross(b - a, c - a)
        middle = (a + b + c) / 3
        mid_chainage, _ = _frame(trench, middle[None, :])
        centre = np.r_[
            np.asarray(
                trench.line.interpolate(
                    float(np.clip(mid_chainage[0], 0.1, trench.length_m - 0.1))
                ).coords[0]
            ),
            0.0,
        ]
        centre[2] = terrain(centre[:1], centre[1:2])[0] - 0.6
        assert np.dot(normal, centre - middle) > 0


def test_a_measured_plane_stands_at_its_attitude_on_the_centre_line(tmp_path):
    from mining_pipeline.products.dug_trenches import channel_mesh

    trench = _trench(tmp_path)
    points, faces, swatch, _, _ = channel_mesh(
        trench, terrain, depth_m=1.2, width_m=1.0, classes=CLASSES
    )
    fault = points[swatch == CLASSES["fault"]]
    assert fault.shape == (4, 3)
    centre = fault.mean(axis=0)
    assert centre[:2] == pytest.approx([START[0] + 2.0, START[1]])
    assert centre[2] == pytest.approx(terrain([START[0] + 2.0], [START[1]])[0] - 0.6)
    normal = np.cross(fault[1] - fault[0], fault[2] - fault[0])
    normal /= np.linalg.norm(normal)
    dip_direction, dip = np.radians(310.0), np.radians(45.0)
    pole = [np.sin(dip_direction) * np.sin(dip), np.cos(dip_direction) * np.sin(dip), np.cos(dip)]
    assert abs(float(np.dot(normal, pole))) == pytest.approx(1.0)
    # A side the trench's width (0.5 m), less than its depth, drawn from both sides.
    assert np.linalg.norm(fault[1] - fault[0]) == pytest.approx(0.5)
    plane_faces = faces[(swatch[faces] == CLASSES["fault"]).all(axis=1)]
    assert len(plane_faces) == 4


def test_the_walls_take_the_logged_lithology_and_the_floor_none(tmp_path):
    """Both walls carry the lithology a log names for no wall, each stretch in its own class;
    a wall-panel log paints only its logged wall, and the floor is never painted."""

    from mining_pipeline.products.dug_trenches import channel_mesh

    trench = _trench(tmp_path)
    points, faces, swatch, _, _ = channel_mesh(
        trench, terrain, depth_m=1.0, width_m=1.0, classes=CLASSES
    )
    walls = np.isin(swatch, [CLASSES["GRN"], CLASSES["TUF"], CLASSES["unlogged"]])
    chainage, across = _frame(trench, points)
    for quad in range(0, len(points), 4):
        if not walls[quad]:
            continue
        middle = chainage[quad : quad + 4].mean()
        assert swatch[quad] == (CLASSES["GRN"] if middle < 2.5 else CLASSES["TUF"])
    assert {int(s) for s in swatch[walls]} == {CLASSES["GRN"], CLASSES["TUF"]}
    floor = swatch == CLASSES["floor"]
    assert floor.sum() > 0 and np.isclose(np.abs(across[floor]), 0.25).all()

    from mining_pipeline.core.geology.trench_logs import TrenchLogSource, read_trench_logs

    panels = tmp_path / "panels"
    panels.mkdir()
    logs.wall_panel_return(
        panels / "r.gpkg", logs.Frame(START, 90.0, 1.3), EPSG, panels=range(0, 4), spots={1: "GRN"}
    )
    source = TrenchLogSource(title="panels", path=str(panels / "r.gpkg"), azimuth_reference="grid")
    (logged,) = read_trench_logs([source], panels, EPSG).trenches
    points, _, swatch, used, _ = channel_mesh(
        logged, terrain, depth_m=1.0, width_m=1.0, classes={"GRN": 0, "unlogged": 1, "floor": 2}
    )
    assert set(used["depth"]) == {"recorded"}
    chainage, across = _frame(logged, points)
    painted: dict[tuple[str, int], set[int]] = {}
    for quad in range(0, len(points), 4):
        if swatch[quad] == 2:
            continue
        side = "left" if across[quad : quad + 4].mean() > 0 else "right"
        metre = int(chainage[quad : quad + 4].mean())
        painted.setdefault((side, metre), set()).add(int(swatch[quad]))
    assert painted == {
        ("left", 0): {1}, ("left", 1): {0}, ("left", 2): {1}, ("left", 3): {1},
        ("right", 0): {1}, ("right", 1): {1}, ("right", 2): {1}, ("right", 3): {1},
    }  # fmt: skip
    # The panel log's depth and width, 2.0 m by 1.3 m.
    assert np.abs(across[swatch != 2]).max() == pytest.approx(0.65)
    below = terrain(points[:, 0], points[:, 1]) - points[:, 2]
    assert below.max() == pytest.approx(2.0)


def test_a_channel_is_drawn_over_the_chainage_its_log_covers(tmp_path):
    """A wall-panel trench whose panels begin at 3 m (its first metres saved under another id)
    is cut from 3 m, not from its line's start."""

    from mining_pipeline.core.geology.trench_logs import TrenchLogSource, read_trench_logs
    from mining_pipeline.products.dug_trenches import channel_mesh

    logs.wall_panel_return(
        tmp_path / "r.gpkg", logs.Frame(START, 90.0, 1.3), EPSG, panels=range(3, 7)
    )
    source = TrenchLogSource(
        title="panels", path=str(tmp_path / "r.gpkg"), azimuth_reference="grid"
    )
    (logged,) = read_trench_logs([source], tmp_path, EPSG).trenches
    points, _, _, used, _ = channel_mesh(
        logged, terrain, depth_m=1.0, width_m=1.0, classes={"unlogged": 0, "floor": 1}
    )
    chainage, _ = _frame(logged, points)
    assert used["drawn_m"] == [3.0, 7.0] and set(used["depth"]) == {"recorded"}
    assert chainage.min() == pytest.approx(3.0) and chainage.max() == pytest.approx(7.0)


def test_a_logged_code_takes_its_map_units_colour_else_the_sequence_past_the_maps(tmp_path):
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.dug_trenches import lithology_colours

    trench = _trench(tmp_path)
    mapped = {"grn ": "#123456", "Q1": "#abcdef"}
    colours = lithology_colours([trench], mapped)
    sequence = list(color_ramps.geology_unit_colours([f"{i:02d}" for i in range(60)]).values())
    assert colours == {"GRN": "#123456", "TUF": sequence[2]}


def _scene_spec(tmp_path: Path, **declared) -> Path:
    from tests.test_interpretation_scene import _spec

    tmp_path.mkdir(parents=True, exist_ok=True)
    spec = _spec(tmp_path)
    document = json.loads(spec.read_text(encoding="utf-8"))
    document.update(declared)
    spec.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return spec


def _payload(page: Path) -> dict:
    found = re.search(
        r'<script id="scene" type="application/json">(.*?)</script>',
        page.read_text(encoding="utf-8"),
        re.S,
    )
    assert found is not None
    return json.loads(found.group(1))


TRENCH_LOGS = [
    {"title": "Channel logs", "path": "logs", "glob": "*.gpkg", "azimuth_reference": "grid"}
]


def _trench_view(tmp_path: Path) -> tuple[dict, Path]:
    from mining_pipeline.engine.workflows.interpretation_scene import execute

    (tmp_path / "logs").mkdir()
    logs.cyrillic_log(tmp_path / "logs" / "a.gpkg", logs.Frame(START, 90.0, 0.5), EPSG)
    spec = _scene_spec(
        tmp_path,
        trench_logs=TRENCH_LOGS,
        translations={
            "mn": {"Channel logs": "Сувгийн бүртгэл", "Test licence": "Туршилт", "Block": "Блок"}
        },
    )
    facts = execute(spec, tmp_path / "out")
    return facts, tmp_path / "out" / facts["html"]


def test_the_view_draws_each_dug_trench_under_drilling_in_its_area(tmp_path):
    from mining_pipeline.engine.workflows.interpretation_scene import source_paths
    from mining_pipeline.products.dug_trenches import DUG_TRENCH_NOTE

    facts, page = _trench_view(tmp_path)
    assert facts["layers"]["dug_trenches"] == 1
    (drawn,) = facts["dug_trenches"]["trenches"]
    assert drawn["drawn"] and drawn["area"] == "Block" and drawn["planes"] == 3
    assert drawn["depth"] == {"recorded_m": None, "default_m": 1.0, "defaulted_share": 1.0}
    assert drawn["width"]["recorded_m"] == [0.5, 0.5] and drawn["width"]["default_m"] is None
    assert facts["dug_trenches"]["default_basis"]["depth_m"].startswith("Judgement:")
    scene = _payload(page)
    (record,) = [item for item in scene["textured"] if "trench" in item]
    assert record["category"] == "drilling" and record["area"] == "Block"
    assert record["visible_default"]
    trench = record["trench"]
    assert trench["id"] == "NK26-CH901" and trench["georeference"]["status"] == "unverified"
    assert trench["georeference"]["position_sd_m"] == pytest.approx(0.5, abs=0.01)
    assert len(trench["intervals"]) == 9
    assert [c["label"] for c in record["legend"]["classes"]][:2] == ["GRN · Гранит", "TUF · Туф"]
    assert DUG_TRENCH_NOTE in scene["scene_notes"]
    spec = json.loads((tmp_path / "scene.json").read_text(encoding="utf-8"))
    bound = source_paths(spec, tmp_path)
    assert tmp_path / "logs" / "a.gpkg" in bound
    assert any(path.name == "trench_log_layouts.json" for path in bound)


def test_a_trench_logged_at_one_chainage_is_a_square_pit_at_its_panel(tmp_path):
    """A trench whose panels lie at one chainage is drawn as a square pit at them, its width a
    side and its logged depth deep, named and listed as any dug trench, counted apart, its
    details saying it was logged at one chainage."""

    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products.dug_trenches import ONE_CHAINAGE_NOTE

    (tmp_path / "logs").mkdir()
    frame = logs.Frame(START, 90.0, 1.3)
    logs.wall_panel_return(tmp_path / "logs" / "a.gpkg", frame, EPSG, panels=range(0, 4))
    logs.wall_panel_return(
        tmp_path / "logs" / "b.gpkg", frame, EPSG, trench="TR26-T2", panels=range(7, 8)
    )
    source = {**TRENCH_LOGS[0], "georeference": "measured", "title": "Wall panels"}
    facts = execute(_scene_spec(tmp_path, trench_logs=[source]), tmp_path / "out")

    assert facts["layers"]["dug_trenches"] == 1
    assert facts["layers"]["dug_trenches_one_chainage"] == 1
    assert facts["dug_trenches"]["one_chainage"] == ["TR26-T2"]
    pit = next(item for item in facts["dug_trenches"]["trenches"] if item["id"] == "TR26-T2")
    assert pit["drawn"] and pit["one_chainage"] and pit["chainage_m"] == [7.0, 8.0]
    assert pit["length_m"] is None and pit["depth"]["recorded_m"] == [2.0, 2.0]
    scene = _payload(tmp_path / "out" / facts["html"])
    assert ONE_CHAINAGE_NOTE in scene["scene_notes"]
    assert not any("TR26-T2 could not be placed" in note for note in scene["scene_notes"])
    record = next(
        item for item in scene["textured"] if item.get("trench", {}).get("id") == "TR26-T2"
    )
    trench = record["trench"]
    assert trench["one_chainage"] and trench["azimuth_deg"] is None
    x, y = frame.at(7.5)
    assert trench["start"][:2] == pytest.approx([x, y], abs=0.01)
    assert trench["start"][2] == pytest.approx(float(terrain_at(tmp_path, x, y)), abs=0.01)
    west, south, low, east, north, high = record["extent_m"]
    assert (west, south, east, north) == pytest.approx(
        (x - 0.65, y - 0.65, x + 0.65, y + 0.65), abs=0.01
    )
    ground = float(terrain_at(tmp_path, x, y))
    assert high == pytest.approx(ground, abs=0.1) and low == pytest.approx(ground - 2.0, abs=0.1)


def terrain_at(tmp_path: Path, x: float, y: float) -> float:
    from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain

    ground = SceneRasterTerrain(tmp_path / "dem.tif", epsg=EPSG, fallback=np.nan, bilinear=True)
    return float(np.asarray(ground(np.array([x]), np.array([y])), float)[0])


def test_a_historical_trench_is_a_channel_as_its_drawing_states_along_its_bends(tmp_path):
    """A historical trench is cut along its centre-line, bends and all, as wide and deep as its
    drawing's header states, its walls in its logged zones' colours; one with no table is cut
    at the view's default dimensions, and the facts say which."""

    import pandas as pd
    from matplotlib.colors import to_hex
    from shapely.geometry import LineString

    from mining_pipeline.products.dug_trenches import NO_ZONE, UNLOGGED_COLOUR, historical_layers

    folder = tmp_path / "tables" / "K-7" / "csv"
    folder.mkdir(parents=True)
    pd.DataFrame(
        [{"HOLE_ID": "K-7", "LENGTH": 40.0, "AZ": 90.0, "WIDTH_HEADER": 1.2, "DEPTH_HEADER": 1.5}]
    ).to_csv(folder / "K-7_COLLAR.csv", index=False)
    pd.DataFrame([{"HOLE_ID": "K-7", "FROM": 10.0, "TO": 18.0, "ZONE": "CRUSH"}]).to_csv(
        folder / "K-7_ZONE.csv", index=False
    )
    x0, y0 = START
    bent = LineString([(x0, y0), (x0 + 20.0, y0), (x0 + 20.0, y0 + 20.0)])
    straight = LineString([(x0, y0 + 50.0), (x0 + 30.0, y0 + 50.0)])
    trenches = [
        {"id": "K-7", "geometry": bent, "status": "PLACED", "source": "spec.json", "sd_m": 5.0},
        {"id": "K-8", "geometry": straight, "source": "endpoints.csv"},
    ]
    layers, facts = historical_layers(
        trenches, [tmp_path / "tables"], terrain, areas=[], depth_m=1.0, width_m=1.0
    )

    assert [(item["id"], item["depth_m"], item["width_m"]) for item in facts] == [
        ("K-7", 1.5, 1.2),
        ("K-8", 1.0, 1.0),
    ]
    assert facts[0]["dimensions_source"] == "K-7_COLLAR.csv: WIDTH_HEADER, DEPTH_HEADER"
    assert facts[1]["dimensions_source"] == "the view's default dimensions"
    assert all(item["channel"] and item["drawn"] for item in facts)
    record = layers[0]["trench"]
    assert record["historical"] and record["length_m"] == 40.0
    assert record["footprint"]["line"] == [[x0, y0], [x0 + 20.0, y0], [x0 + 20.0, y0 + 20.0]]
    assert record["footprint"]["half_width_m"] == 0.6
    assert record["depth"] == {"recorded_m": [1.5, 1.5], "default_m": None, "defaulted_share": 0.0}
    assert record["georeference"]["position_sd_m"] == 5.0
    assert [(row["kind"], row["code"], row["from_m"]) for row in record["intervals"]] == [
        ("zone", "crush zone", 10.0)
    ]
    assert [item["label"] for item in layers[0]["legend"]["classes"]] == [
        "crush zone",
        NO_ZONE,
        "Floor and ends, not logged",
    ]
    assert layers[0]["legend"]["classes"][0]["colour"] == to_hex("dimgray")
    assert layers[1]["legend"]["classes"][0]["colour"] == UNLOGGED_COLOUR
    # Every corner lies within half the width of the bent line, between the ground and the
    # stated depth below it.
    west, south, low, east, north, high = layers[0]["extent_m"]
    assert (west, south) == pytest.approx((x0, y0 - 0.6), abs=1e-6)
    assert (east, north) == pytest.approx((x0 + 20.6, y0 + 20.0), abs=1e-6)
    ground = terrain(np.array([x0, x0 + 20.6]), np.array([y0 - 0.6, y0 + 20.0]))
    assert low == pytest.approx(float(ground.min()) - 1.5, abs=0.01)


def test_a_view_without_trench_logs_is_unchanged(tmp_path):
    """Without trench logs the view draws no channel, notes none and records none, and a view
    declaring none is the same page."""

    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products.dug_trenches import DUG_TRENCH_NOTE

    plain = execute(_scene_spec(tmp_path / "a"), tmp_path / "a" / "out")
    empty = execute(_scene_spec(tmp_path / "b", trench_logs=[]), tmp_path / "b" / "out")
    assert plain["dug_trenches"] is None and plain["layers"]["dug_trenches"] == 0
    scenes = [
        _payload(tmp_path / name / "out" / facts["html"])
        for name, facts in (("a", plain), ("b", empty))
    ]
    assert not any("trench" in item for item in scenes[0]["textured"])
    assert DUG_TRENCH_NOTE not in scenes[0]["scene_notes"]
    for scene in scenes:
        scene.pop("run_id")
        for key in ("terrain", "frame", "nodes"):
            scene.pop(key, None)
    assert scenes[0] == scenes[1]


def test_the_page_lists_labels_details_and_cuts_the_trench(tmp_path):
    """In the page a dug trench is a row under Drilling with its tick and its details, labelled
    at its start, its legend listing its classes, and drawn from inside: looking straight down,
    the floor shows between the walls, clear of the planes."""

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.dug_trenches import FLOOR_COLOUR

    facts, page = _trench_view(tmp_path)
    browser = require_browser("a dug trench in the 3-D view")
    middle = [START[0] + 2.8, START[1], float(terrain([START[0] + 2.8], [START[1]])[0])]
    checks = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 try {
  const index=(S.textured||[]).findIndex(t=>t.trench),key='trench:'+index;
  result.row=[...document.querySelectorAll('#layers-drilling button[data-inspect]')].map(b=>b.textContent);
  result.tick=!!document.querySelector('#layers-drilling input[data-tx]');
  draw();result.label=[...document.querySelectorAll('#labels [data-inspect]')].map(l=>l.dataset.inspect).filter(k=>k===key).length;
  result.legend=document.getElementById('legend').textContent;
  inspector.inspect(key);const panel=document.getElementById('feature-inspector');
  result.title=panel.querySelector('h2').textContent;result.rows=panel.querySelectorAll('tbody tr').length;
  // No ground drawn (None would draw the grey relief), so the floor is read as drawn.
  groundOpacity=0;showGround=showFloor=false;camera.orient(0,0);
  const t=S.textured[index].trench,z=terrainZ(t.start[0]+2.8,t.start[1]),context=canvas.getContext('webgl2');
  camera.frame([t.start[0]+2.8-O[0],t.start[1]-O[1],(z-1-O[2])*vexag],12);
  // scene_three reads the trench's picture itself: drawn once nothing is in flight.
  for(let k=0;k<100;k++){draw();if(three.pending()===0)break;await new Promise(r=>setTimeout(r,50));}
  const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
  const p=project(t.start[0]+2.8,t.start[1],z-1),x=Math.round(p.x),y=canvas.height-1-Math.round(p.y),i=4*(y*canvas.width+x);
  result.floor=[data[i],data[i+1],data[i+2]];result.glError=context.getError();
  // Its legend is listed while it is on the screen and leaves once the camera settles turned
  // away from it, a note saying so.
  const groups=()=>[...document.querySelectorAll('#legend-layers>[data-legend^="group:"]')].map(e=>e.dataset.legend);
  await sleep(700);result.near=groups();
  camera.frame([t.start[0]+5000-O[0],t.start[1]+5000-O[1],(z-O[2])*vexag],50);draw();await sleep(700);
  const note=document.getElementById('legend-away');result.away=[groups(),note&&!note.hidden?note.textContent:null];
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='trench-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""
    result = browser_result(
        browser,
        tmp_path,
        before_first_draw(page.read_text(encoding="utf-8"), checks),
        "trench-result",
        window="900,700",
    )
    assert "error" not in result, result
    assert result["row"] == ["NK26-CH901"] and result["tick"] and result["label"] == 1
    assert "GRN · Гранит" in result["legend"] and "Floor and ends, not logged" in result["legend"]
    assert result["title"] == "NK26-CH901" and result["rows"] == 9
    floor = [round(255 * c) for c in color_ramps.hex_to_rgb(FLOOR_COLOUR)]
    assert np.abs(np.array(result["floor"]) - floor).max() <= 2, (result["floor"], middle)
    assert result["glError"] == 0
    assert len(result["near"]) == 1
    assert result["away"] == [[], "One layer shown lies outside the view and is not listed."]


CUT_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try {
  const context=canvas.getContext('webgl2');
  // scene_three reads the trench's picture itself: drawn once nothing is in flight.
  for(let k=0;k<100;k++){draw();if(three.pending()===0)break;await new Promise(r=>setTimeout(r,50));}
  const index=(S.textured||[]).findIndex(t=>t.trench),t=S.textured[index].trench,m=textured.find(x=>x.index===index);
  const pixel=(e,n,z)=>{const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   const p=project(e,n,z),x=Math.round(p.x),y=canvas.height-1-Math.round(p.y),i=4*(y*canvas.width+x);return [data[i],data[i+1],data[i+2]];};
  // Close up, looking straight down with the ground opaque: the floor shows inside the trench,
  // the ground 2 m beside it.
  showGround=showFloor=false;camera.orient(0,0);
  const e=t.start[0]+2.8,n=t.start[1],z=terrainZ(e,n);
  camera.frame([e-O[0],n-O[1],(z-1-O[2])*vexag],12);draw();
  result.opacity=groundOpacity;result.floor=pixel(e,n,z-1);result.beside=pixel(e,n+2,terrainZ(e,n+2));
  // Hidden, the trench gives the ground back.
  texturedVisible[m.toggle]=false;draw();result.hidden=pixel(e,n,z-1);texturedVisible[m.toggle]=true;
  // Far off, where the trench is far under a pixel, its rim and line still show around it, and
  // not once the trench is hidden: the pixels' worth of its orange, each pixel's share of it read
  // from how much less blue it is than the ground's warm grey would be at its red. The sun only
  // scales the ground's colour, so a ground pixel counts nothing however lit, nor does the lines'
  // neutral grey casing.
  camera.frame([e-O[0],n-O[1],(z-O[2])*vexag],3000);
  const rimmed=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   const p=project(e,n,z),cx=Math.round(p.x),cy=canvas.height-1-Math.round(p.y),rim=t.footprint.outline_rgb.map(v=>Math.round(v*255));let found=0;
   const excess=(red,blue)=>red*__BLUE_PER_RED__-blue;
   for(let y=cy-8;y<=cy+8;y++)for(let x=cx-8;x<=cx+8;x++){const i=4*(y*canvas.width+x);found+=Math.max(0,Math.min(1,excess(data[i],data[i+2])/excess(rim[0],rim[2])));}return Math.round(found*100)/100;};
  result.rim=rimmed();texturedVisible[m.toggle]=false;result.rimHidden=rimmed();texturedVisible[m.toggle]=true;result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='cut-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""


def test_the_ground_is_cut_away_over_a_trench_and_its_rim_shows_far_off(tmp_path):
    """With the ground opaque, looking down into a dug trench shows its floor, not the ground,
    while the ground 2 m beside it is drawn; hiding the trench gives the ground back; and far
    off, where the trench is far under a pixel, its rim and line keep a few pixels' worth."""

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.dug_trenches import FLOOR_COLOUR

    _, page = _trench_view(tmp_path)
    browser = require_browser("the ground cut over a dug trench")
    path = page.with_name("cut.html")
    red, _, blue = color_ramps.hex_to_rgb(color_ramps.RELIEF_COLOUR)
    checks = CUT_CHECKS.replace("__BLUE_PER_RED__", f"{blue / red:.6f}")
    result = browser_result(
        browser,
        tmp_path,
        before_first_draw(page.read_text(encoding="utf-8"), checks),
        "cut-result",
        window="900,700",
        budget_ms=6000,
        path=path,
        url=path.as_uri(),
    )
    assert "error" not in result, result
    assert result["opacity"] == 1
    floor = np.array([round(255 * c) for c in color_ramps.hex_to_rgb(FLOOR_COLOUR)])
    assert np.abs(np.array(result["floor"]) - floor).max() <= 2, result
    assert np.abs(np.array(result["beside"]) - floor).max() > 20, result
    assert np.abs(np.array(result["hidden"]) - floor).max() > 20, result
    assert result["rim"] >= 4 and result["rimHidden"] == 0, result
    assert result["glError"] == 0


def test_a_dug_trench_in_mongolian_keeps_only_its_data_names(tmp_path):
    from tests.test_scene_language import _mongolian

    facts, page = _trench_view(tmp_path)
    scene = _payload(page)
    (trench,) = [item["trench"] for item in scene["textured"] if "trench" in item]
    data = {scene["run_id"], trench["id"], "Qz", "FR", "XX", "GRN", "TUF", "SIL", "SUL"}
    result = _mongolian(tmp_path, page, data)
    assert "error" not in result, result
    assert result["leftovers"] == [], json.dumps(result["leftovers"], ensure_ascii=False, indent=1)


def test_a_wall_log_trench_says_in_mongolian_where_each_check_lies(tmp_path):
    """A georeferenced wall log's checks lie at its end and at a sample's chainage; the details
    say which, in Mongolian too, keeping only the log's own data names."""

    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from tests.test_scene_language import _mongolian

    (tmp_path / "logs").mkdir()
    name = "NK26-CH905_WALL_GEOREF_UTM47N_PROVISIONAL_R3.gpkg"
    logs.wall_georef_log(tmp_path / "logs" / name, logs.Frame(START, 90.0, 0.4), EPSG)
    spec = _scene_spec(
        tmp_path,
        trench_logs=[
            {"title": "Wall logs", "path": "logs", "glob": "*.gpkg", "azimuth_reference": "grid"}
        ],
        translations={
            "mn": {"Wall logs": "Хананы бүртгэл", "Test licence": "Туршилт", "Block": "Блок"}
        },
    )
    facts = execute(spec, tmp_path / "out")
    page = tmp_path / "out" / facts["html"]
    scene = _payload(page)
    (trench,) = [item["trench"] for item in scene["textured"] if "trench" in item]
    checks = trench["georeference"]["checks"]
    assert [(check["stands_for"], check["chainage_m"]) for check in checks] == [
        ("end", 4.0),
        (None, 1.0),
    ]
    data = {scene["run_id"], trench["id"], "GRN", "TUF", "Qz", "FLT", "Granite", "Tuff"}
    data |= {"Quartz vein", "Fault", "Granite 0.0-2.5", "Tuff 2.5-4.0", "Quartz vein 1.0-1.0"}
    data |= {"END_WRITTEN", "NK26-CH905-02"}
    result = _mongolian(tmp_path, page, data)
    assert "error" not in result, result
    assert result["leftovers"] == [], json.dumps(result["leftovers"], ensure_ascii=False, indent=1)
