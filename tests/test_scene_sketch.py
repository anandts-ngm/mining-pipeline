"""The hole sketch in the 3-D view: a collar placed on the ground, a straight hole turned, tilted
and lengthened, the stretches of it inside the bodies shown read from their cells, and whether
the hole passes or breaks each rule its drill calculation holds a hole to that the view can read
(the rigs it declared and the licence; the collar's slope is the calculation's to read, and the
panel gives its limit), read by the calculation whose proposed holes are aimed at the region the
hole names, and said in one line before the download; the holes downloaded as the list the
drill calculation scores under ``designs.declared``; in English and in Mongolian."""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.drilling.contracts import Rig
from mining_pipeline.engine.workflows.drill_declared import DECLARED_HOLE_KEYS, check_declared
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import cell_mask
from mining_pipeline.products.scene_sites import collar_rules
from tests.helpers.browser import (
    FIRST_DRAW,
    browser_result,
    require_browser,
    require_node,
    run_node,
    viewer_scripts,
)
from tests.helpers.proposed import RIGS, drill_run, with_rigs
from tests.helpers.scenes import _scene

SKETCH = Path(__file__).parents[1] / "src/mining_pipeline/products/viewer/scene_sketch.ts"
EPSG = 32649
#: A rig drilling no steeper than 80 degrees and holding no HQ capacity, which drills no HQ hole.
NO_HQ: dict[str, Any] = {
    "name": "R80", "capacities_m": {"NQ": 500}, "wireline_rope_m": 600,
    "maximum_inclination_deg": 80.0,
}  # fmt: skip
#: A rig its supplier rates from 45 degrees, which the second run declared.
LF90: dict[str, Any] = {"name": "LF90", "capacities_m": {"HQ": 600}, "wireline_rope_m": 1000,
        "minimum_inclination_deg": 45.0}  # fmt: skip


def test_the_sketch_writes_the_keys_the_drill_calculation_reads():
    keys = re.search(
        r"const HOLE_KEYS = \[([^\]]+)\] as const;", SKETCH.read_text(encoding="utf-8")
    )
    assert keys and tuple(json.loads(f"[{keys.group(1)}]")) == DECLARED_HOLE_KEYS


def test_the_sketch_takes_a_rig_for_a_hole_as_rig_accepts_does(tmp_path):
    """The rigs a run declared, as the view carries them, drill exactly the holes ``Rig.accepts``
    lets them drill: the bound of each, flatter, steeper or longer, is the calculation's."""

    node = require_node("the hole sketch's rig rule")
    declared = [*RIGS, NO_HQ]
    run = with_rigs(drill_run(tmp_path / "rigs", 0.0, 0.0, epsg=EPSG), declared)
    (rules,) = collar_rules([run])
    holes = [
        (dip, length)
        for dip in (-45.0, -59.99, -60.0, -75.0, -80.0, -80.01, -90.0)
        for length in (0.1, 800.0, 800.01, 1300.0, 1300.01, 2000.0)
    ]
    script = (
        viewer_scripts("scene_sketch.js")
        + f"const rigs={json.dumps(rules['rigs'])},holes={json.dumps(holes)};"
        + "console.log(JSON.stringify(holes.map(([dip,length])=>SceneSketch.rigsFor(rigs,dip,"
        + "length).map(k=>!k.flatter&&!k.steeper&&!k.longer))));"
    )
    taken = json.loads(run_node(node, tmp_path, script).stdout)
    rigs = [Rig(**item) for item in declared]
    assert taken == [[rig.accepts("HQ", -dip, length) for rig in rigs] for dip, length in holes]
    assert any(any(row) for row in taken) and not all(all(row) for row in taken)


def _licences() -> dict[str, Any]:
    """Licences as the drill calculation reads them, each a shapely geometry whose ``covers`` of
    a trace decides ``inside_boundary`` (planning.declared_design): a square with a square hole,
    two squares apart, and a diamond of slanting sides at a licence's own coordinates."""

    from shapely.geometry import MultiPolygon, Polygon

    def square(x: float, y: float, side: float) -> list[tuple[float, float]]:
        return [(x, y), (x + side, y), (x + side, y + side), (x, y + side)]

    e, n = 350000.0, 5010000.0
    return {
        "holed": Polygon(square(0, 0, 10), [square(4, 4, 2)]),
        "apart": MultiPolygon([Polygon(square(0, 0, 10)), Polygon(square(20, 0, 10))]),
        "diamond": Polygon([(e, n), (e + 70.7, n + 70.7), (e, n + 141.4), (e - 70.7, n + 70.7)]),
    }


#: Traces in plan, (from, to), on each licence of ``_licences``: through the hole's corners, its
#: inside and its sides, touching one corner, along and across the outer sides, ending on a side
#: or a millimetre either side of it, across the gap between two parts and along slanting sides.
TRACES: dict[str, list[tuple[tuple[float, float], tuple[float, float]]]] = {
    "holed": [
        ((1, 1), (9, 9)), ((0, 0), (10, 10)), ((4, 4), (6, 6)), ((1, 2), (9, 8)), ((5, 1), (5, 9)),
        ((1, 7), (7, 1)), ((4, 1), (4, 9)), ((6, 1), (6, 9)), ((4, 4), (6, 4)), ((1, 1), (3, 1)),
        ((4, 3.999), (6, 3.999)), ((4, 4.001), (6, 4.001)),
        ((0, 2), (0, 5)), ((10, 2), (10, 5)), ((0, 0), (10, 0)), ((10, 2), (10, 12)),
        ((9, 5), (10, 5)), ((9, 5), (10.001, 5)), ((9, 5), (9.999, 5)), ((-0.001, 5), (5, 5)),
        ((1, 1), (1, 1)), ((5, 5), (5, 5)), ((0, 0), (0, 0)), ((10, 5), (10, 5)),
    ],
    "apart": [
        ((5, 5), (25, 5)), ((10, 5), (20, 5)), ((21, 1), (29, 9)), ((10, 0), (10, 10)),
        ((30, 0), (30, 10)), ((0, 10), (30, 10)),
    ],
    "diamond": [
        ((350000.0, 5010000.0), (350070.7, 5010070.7)),
        ((350000.0, 5010000.0), (350000.0, 5010141.4)),
        ((350000.0, 5010000.0), (350035.35, 5010035.35)),
        ((350000.0, 5010010.0), (350070.7, 5010070.7)),
        ((350000.0, 5010010.0), (350071.7, 5010070.7)),
        ((349929.3, 5010070.7), (350070.7, 5010070.7)),
        ((350000.0, 5009999.999), (350000.0, 5010100.0)),
    ],
}  # fmt: skip


def test_the_sketch_holds_a_trace_to_the_licence_as_the_drill_calculation_does(tmp_path):
    """The sketch takes a trace as inside the licence exactly where the drill calculation's
    boundary covers it (shapely's ``covers``: the boundary's sides and corners included, its holes
    not): on the rings the view carries of it (``outline_rings``), for each trace, reflected and
    reversed. A trace through a hole's two corners, or between two parts, leaves the licence; one
    along an outer side or a hole's side, or touching a hole's corner, does not, whichever side."""

    from shapely.affinity import scale
    from shapely.geometry import LineString

    from mining_pipeline.products.scene_compose import outline_rings

    node = require_node("the hole sketch's licence check")
    cases, expected = [], []
    for name, geometry in _licences().items():
        for mirror in (1.0, -1.0):
            shape = scale(geometry, xfact=mirror, yfact=1.0, origin=(0, 0))
            rings = [[[float(x), float(y)] for x, y in ring] for ring in outline_rings(shape)]
            for a, b in TRACES[name]:
                for start, end in ((a, b), (b, a)):
                    start, end = (mirror * start[0], start[1]), (mirror * end[0], end[1])
                    cases.append([rings, start, end])
                    expected.append(bool(shape.covers(LineString([start, end]))))
    script = (
        viewer_scripts("scene_sketch.js")
        + f"const cases={json.dumps(cases)};"
        + "console.log(JSON.stringify(cases.map(([rings,a,b])=>SceneSketch.covers(rings,a,b))));"
    )
    taken = json.loads(run_node(node, tmp_path, script).stdout)
    differ = [
        (case[1:], want)
        for case, want, got in zip(cases, expected, taken, strict=True)
        if want != got
    ]
    assert not differ, differ
    first = {trace: expected[2 * k] for k, trace in enumerate(TRACES["holed"])}
    assert not first[(1, 1), (9, 9)] and not first[(0, 0), (10, 10)]
    assert first[(0, 2), (0, 5)] and first[(10, 2), (10, 5)] and first[(1, 7), (7, 1)]


def test_the_sketch_reads_the_licence_on_the_hole_as_its_download_writes_it(tmp_path):
    """The licence row reads the hole as the download writes it (positions to the centimetre),
    as the drill calculation will: a collar a few millimetres inside a side that the download
    moves onto it or past it is read where it is written, and a collar on a side is inside."""

    from shapely.geometry import LineString, Point, Polygon

    from mining_pipeline.core.drilling.trajectories import directions

    node = require_node("the hole sketch's licence check")
    e, n = 350000.0, 5010000.0
    licences = {
        "whole": Polygon([(e, n), (e + 100, n), (e + 100, n + 100), (e, n + 100)]),
        "inset": Polygon([(e + 0.003, n), (e + 100, n), (e + 100, n + 100), (e + 0.003, n + 100)]),
    }
    holes = [
        ("inset", e + 0.004, 90.0, -60.0, 100.0),
        ("inset", e + 0.006, 90.0, -60.0, 100.0),
        ("whole", e - 0.004, 0.0, -60.0, 60.0),
        ("whole", e - 0.006, 0.0, -60.0, 60.0),
        ("whole", e + 100.004, 180.0, -60.0, 60.0),
        ("whole", e + 99.996, 0.0, -60.0, 300.0),
        ("whole", e + 50.0, 0.0, -90.0, 100.0),
    ]
    cases = [
        [
            [[list(map(float, xy)) for xy in licences[name].exterior.coords]],
            {"hole_id": "SK-01", "easting": east, "northing": n + 50.0, "azimuth_deg": azimuth,
             "dip_deg": dip, "length_m": length, "region_id": "TV01", "basis": ""},
        ]
        for name, east, azimuth, dip, length in holes
    ]  # fmt: skip
    script = (
        viewer_scripts("scene_sketch.js")
        + f"const cases={json.dumps(cases)};"
        + "console.log(JSON.stringify(cases.map(([rings,hole])=>[SceneSketch.declared([hole])[0],"
        + "SceneSketch.licence(rings,hole)])));"
    )
    taken = json.loads(run_node(node, tmp_path, script).stdout)
    verdicts = []
    for (name, *_), (written, verdict) in zip(holes, taken, strict=True):
        collar = np.array([written["easting"], written["northing"]])
        vector = directions(written["azimuth_deg"], -written["dip_deg"])[:2]
        end = collar + vector * written["length_m"]
        boundary = licences[name]
        want = (
            "collar"
            if not boundary.covers(Point(collar))
            else "inside"
            if boundary.covers(LineString([collar, end]))
            else "trace"
        )
        assert verdict == want, (name, written, verdict, want)
        verdicts.append(verdict)
    assert verdicts == ["collar", "inside", "inside", "collar", "inside", "trace", "inside"]


def test_the_sketch_says_which_part_of_a_crossing_lies_beyond_the_depth_of_investigation(
    tmp_path,
):
    """A vertical hole through a column of three held cells whose middle one lies beyond its
    shell's depth of investigation crosses the shell once, over the column's 30 m, in three
    labelled parts adding to it; a hole ending in the middle cell in two. A shell all within
    says so in one word. A deposit-hypothesis body, whose cells its own run admitted and the
    view carries no depth of investigation of, says it was judged by that run, and a body the
    view judges nowhere says it was not judged; in English and in Mongolian."""

    from mining_pipeline.products.scene_compose import cell_record
    from tests.test_scene_cell_bodies import cell_scripts

    node = require_node("the hole sketch's crossings")
    column = np.ones((3, 1, 1), bool)
    middle = np.zeros_like(column)
    middle[1] = True
    masks = [
        cell_mask(column, (0.0, 0.0, 0.0), 10.0, beyond=middle),
        cell_mask(column, (0.0, 0.0, 0.0), 10.0),
        cell_record([[5.0, 5.0, 5.0], [5.0, 5.0, 15.0], [5.0, 5.0, 25.0]], 10.0),
        cell_mask(column, (0.0, 0.0, 0.0), 10.0),
    ]
    basis = {"inside_doi_basis": "sensitivity_doi_ip_index at most 0.4"}
    bodies = [basis, basis, {"deposit": {"target": "DB01"}}, {}]
    checks = f"""
const masks={json.dumps(masks)},bodies={json.dumps(bodies)},out={{}};
(async()=>{{const hits=[];for(const [i,mask] of masks.entries()){{const cells=await SceneCellBodies.read(mask);
 hits.push({{key:`body:${{i}}`,body:i,stretches:SceneCellBodies.crossings(cells,[5,5,30],[0,0,-1])}});}}
 for(const length of [100,15]){{const rows=SceneSketch.stretches(hits,bodies,length,-90,key=>key);
  out[length]=rows.map(r=>[r.key,r.from_m,r.to_m,r.vertical_from_m,r.vertical_to_m,r.parts.map(p=>[p.from_m,p.to_m,p.support])]);
  out['en'+length]=rows.map(SceneSketch.support);SceneI18n.set('mn');out['mn'+length]=rows.map(SceneSketch.support);SceneI18n.set('en');}}
 require('node:fs').writeFileSync({json.dumps(str(tmp_path / "rows.json"))},JSON.stringify(out));}})()
 .catch(error=>{{console.error(error);process.exitCode=1;}});
"""
    run_node(node, tmp_path, cell_scripts("scene_cell_bodies.js", "scene_sketch.js") + checks)
    out = json.loads((tmp_path / "rows.json").read_text(encoding="utf8"))
    whole = [[0, 10, "within"], [10, 20, "beyond"], [20, 30, "within"]]
    assert out["100"] == [
        ["body:0", 0, 30, 0, 30, whole],
        ["body:1", 0, 30, 0, 30, [[0, 30, "within"]]],
        ["body:2", 0, 30, 0, 30, [[0, 30, "upstream"]]],
        ["body:3", 0, 30, 0, 30, [[0, 30, "unjudged"]]],
    ]
    for row in out["100"]:
        assert sum(to - start for start, to, _ in row[5]) == row[2] - row[1]
    assert out["15"][0] == ["body:0", 0, 15, 0, 15, [[0, 10, "within"], [10, 15, "beyond"]]]
    within, beyond = "within the depth of investigation", "beyond the depth of investigation"
    assert out["en100"] == [
        f"{within}: 0.0–10.0; {beyond}: 10.0–20.0; {within}: 20.0–30.0",
        within,
        "judged by the run that formed the body",
        "not judged in this view",
    ]
    assert out["en15"][0] == f"{within}: 0.0–10.0; {beyond}: 10.0–15.0"
    assert out["mn100"][0] == (
        "судалгааны гүнд: 0.0–10.0; судалгааны гүнээс цааш: 10.0–20.0; судалгааны гүнд: 20.0–30.0"
    )
    assert all(re.search("[Ѐ-ӿ]", text) for text in out["mn100"]), out["mn100"]


def _proposed(hole_id: str, run: str, region: str, tier: str) -> dict:
    """A proposed vertical hole outside the licence, of drill run ``run`` aimed at ``region``."""

    proposal = {
        "drill_run": run, "value_run": None, "design_id": f"{region}-0001", "region_id": region,
        "candidate": "programme", "tier": tier, "deposit_body": None, "rank": 1, "drawn": 1,
        "rank_basis": "programme", "best": True, "hole_class": None, "hit_fraction": 0.0,
        "deviated_hit_fraction": 0.0, "expected_target_m": 0.0, "intervals": [],
    }  # fmt: skip
    return {
        "id": hole_id, "label": hole_id, "title": hole_id, "e": -150, "n": 150, "z": 0,
        "e1": -150, "n1": 150, "z1": -100, "depth_m": 100, "azimuth_deg": 0, "dip_deg": -90,
        "kind": "proposed", "proposal": proposal,
    }  # fmt: skip


def _runs(tmp_path: Path) -> tuple[Path, Path]:
    """Two drill runs: ``drill-a`` with the rigs of ``RIGS``, ``drill-b`` with a rig rated from
    45 degrees."""

    a = drill_run(tmp_path / "drill-a", 0.0, 0.0, epsg=EPSG)
    b = drill_run(tmp_path / "drill-b", 200.0, 0.0, epsg=EPSG)
    return with_rigs(a), with_rigs(b, [LF90])


def _view(runs: tuple[Path, Path]) -> dict:
    """Flat ground at RL 0 west of easting 100 rising at one in two east of it, over a shell of
    10 m cells 100 m square in plan from 20 m to 80 m deep, those below 60 m beyond its depth of
    investigation, in a licence 200 m square; with a
    target hole of the first drill run and a deposit-body hole of the second, and each run's
    rules. The view's ground is not either run's terrain."""

    scene = _scene()
    nx, ny, extent = 51, 41, [-200, -200, 300, 200]
    east = np.linspace(-200, 300, nx)
    ground = np.maximum(0.0, 0.5 * (east - 100.0))
    scene["terrain"] = {
        "nx": nx,
        "ny": ny,
        "extent": extent,
        "z": base64.b64encode(np.tile(ground, ny).astype("<f4").tobytes()).decode(),
        "observed_valid": [True] * (nx * ny),
        "derived_interpolated": [False] * (nx * ny),
        "min": 0.0,
        "max": float(ground.max()),
    }
    scene["collar_rules"] = collar_rules(list(runs))
    scene["bounds"] = {
        "emin": -200,
        "emax": 300,
        "nmin": -200,
        "nmax": 200,
        "zmin": -100,
        "zmax": 100,
    }
    scene["boundary"] = [[[-100, -100], [100, -100], [100, 100], [-100, 100], [-100, -100]]]
    body = scene["bodies"][0]
    for key in ("vertices", "faces"):
        body.pop(key)
    held = np.ones((6, 10, 10), bool)
    beyond = np.zeros_like(held)
    beyond[:2] = True
    body["cell_mask"] = cell_mask(held, (-50.0, -50.0, -80.0), 10.0, beyond=beyond)
    body["inside_doi_basis"] = "sensitivity_doi_ip_index at most 0.4"
    scene["drillholes"] = [
        _proposed("AR-01", "drill-a", "TV01", "target"),
        _proposed("AR-DB01", "drill-b", "DB01", "deposit body"),
    ]
    return scene


def _rigs(run: Path, dip: float, length: float) -> list[str]:
    """The rigs the drill calculation of ``run`` drills an HQ hole of ``dip`` and ``length`` with
    (``Rig.accepts``)."""

    equipment = json.loads((run.parents[4] / "config/equipment/rigs.json").read_text("utf-8"))
    rigs = [Rig(**item) for item in equipment["rigs"]]
    return [rig.name for rig in rigs if rig.accepts("HQ", round(-dip, 6), length)]


#: Run once the first frame is drawn and the body's cells read: the sketch opened, a collar
#: placed and moved to the west of the body, the hole set by its fields and read before it is
#: aimed at a region, then aimed and read for an inclined and a vertical hole with each rule its
#: drill calculation holds it to, a second hole east of the licence read by the run whose region
#: it is aimed at, and the download caught.
CHECKS = r"""
decoderReady.then(() => new Promise(next => {const wait=()=>{draw();if(three.pending()!==0){setTimeout(wait,20);return;}next();};wait();})).then(async () => {
 const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
 const panel=document.getElementById('sketch-panel'),text=()=>panel.textContent;
 const click=q=>{canvas.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,clientX:q.x,clientY:q.y}));canvas.dispatchEvent(new MouseEvent('click',{bubbles:true,clientX:q.x,clientY:q.y}));};
 const set=(id,value,event='change')=>{const input=document.getElementById(id);input.value=String(value);input.dispatchEvent(new Event(event));draw();};
 const rows=()=>[...panel.querySelectorAll('#sketch-preview tbody tr')].map(row=>[...row.cells].map(cell=>cell.textContent));
 const facts=()=>Object.fromEntries([...panel.querySelectorAll('#sketch-preview dt')].map(dt=>[dt.textContent,dt.nextElementSibling.textContent]));
 // The layers' cells are read the first time a collar stands on them: the preview waits.
 const settled=async()=>{for(let k=0;k<200&&/Reading…|Уншиж байна…/.test(text());k++){await new Promise(next=>setTimeout(next,10));draw();}
  const verdict=document.getElementById('sketch-verdict');return {facts:facts(),verdict:verdict?verdict.textContent:null};};
 try{
  SceneI18n.set('en');draw();
  check(!document.getElementById('tool-sketch').hidden,'a view in a licence grid offers the sketch');
  document.getElementById('tool-measure').click();
  document.getElementById('tool-sketch').click();
  check(!panel.hidden&&document.getElementById('measure-panel').hidden,'opening the sketch closes the tape');
  check(text().includes('Click the ground to place the collar.'),'the sketch asks for a collar: '+text());
  document.querySelector('[data-view="plan"]').click();draw();
  click(project(-60,0,0));
  check(document.getElementById('feature-inspector').hidden,'the click that places a collar opens no details');
  check(sketch.declared().length===1&&sketch.declared()[0].hole_id==='SK-01','a hole is placed: '+JSON.stringify(sketch.declared()));
  check(text().includes('Click a point to aim the hole at it'),'the sketch asks where to aim');
  // Aiming at a point on the ground level with the collar is refused: a hole goes down.
  click(project(40,0,0));
  check(text().includes('Aim at a point below the collar.'),'aiming level is refused: '+text());
  set('sketch-east',-60);set('sketch-north',0);
  set('sketch-azimuth-value',90,'input');set('sketch-dip-value',-45,'input');set('sketch-length-value',200,'input');
  result.first=await settled();
  const inclined=rows();
  check(inclined.length===1&&inclined[0][0]==='Chargeability ≥ 12.5 mV/V','the inclined hole crosses the body: '+JSON.stringify(inclined));
  result.inclined=inclined[0].slice(1);
  result.beyondNote=text().includes('A stretch beyond the depth of investigation lies in cells the readings constrain too weakly to draw as a body, which the view draws faint.');
  set('sketch-length-value',300,'input');
  check(facts()['Licence boundary']==='Collar inside; the trace leaves the licence in plan','a longer hole leaves the licence');
  const drawn=sketch.drawings();
  check(drawn.length===1&&drawn[0].current&&drawn[0].sleeves.length===1&&drawn[0].dashes.length===15,'the hole is drawn with its sleeve and dashes: '+JSON.stringify(drawn.map(d=>[d.sleeves.length,d.dashes.length])));
  set('sketch-length-value',200,'input');
  // The download waits for the region, which the reader picks from the regions of every
  // tier the view's proposed holes are aimed at.
  check(document.getElementById('sketch-download').disabled,'no download without a region');
  const offered=[...document.querySelectorAll('#sketch-regions option')].map(o=>[o.value,o.textContent]);
  check(JSON.stringify(offered)===JSON.stringify([['TV01','drill-a'],['DB01','drill-b']]),'every tier is offered: '+JSON.stringify(offered));
  set('sketch-region','TV01','input');set('sketch-region','TV01');
  result.aimed=await settled();
  check(!document.getElementById('sketch-download').disabled,'a hole with its region can be downloaded');
  // Steeper, the hole is one both rigs drill; longer, one rig, then none.
  set('sketch-dip-value',-70,'input');
  result.steep=await settled();
  set('sketch-length-value',1000,'input');result.long=await settled();
  set('sketch-length-value',1500,'input');result.longer=await settled();
  set('sketch-east',10);set('sketch-dip-value',-90,'input');set('sketch-length-value',100,'input');
  const vertical=rows();
  check(vertical.length===1,'the vertical hole crosses the body once: '+JSON.stringify(vertical));
  result.vertical=vertical[0].slice(1);
  // Shorter than the body's top, the hole crosses nothing.
  set('sketch-length-value',15,'input');
  check(!rows().length&&text().includes('Crosses none of the shells and bodies shown.'),'a short hole crosses nothing');
  set('sketch-east',-60);set('sketch-dip-value',-45,'input');set('sketch-length-value',200,'input');
  // A second hole on the steep ground east of the licence takes the first one's angles and
  // region, and is read by the first run.
  document.getElementById('sketch-new').click();
  click(project(200,0,50));
  set('sketch-east',200);set('sketch-north',0);
  result.beyond=await settled();
  check(result.beyond.facts['Collar RL']==='50.0 m on the view\'s ground','the second collar on the slope: '+JSON.stringify(result.beyond));
  // Aimed at the deposit body, it is read by the run that proposed it.
  set('sketch-region','DB01','input');set('sketch-region','DB01');
  result.body=await settled();
  check(document.getElementById('sketch-hole').options.length===2,'both holes are listed');
  // Mongolian: the panel's words change; the ids, the region and the numbers do not.
  document.querySelector('[data-language="mn"]').click();draw();
  check(panel.querySelector('.head b').textContent==='Цооногийн ноорог','the panel in Mongolian: '+panel.querySelector('.head b').textContent);
  result.mongolian=await settled();
  set('sketch-hole',0);result.mongolianRows=rows();
  document.querySelector('[data-language="en"]').click();draw();
  let caught=null;
  HTMLAnchorElement.prototype.click=function(){caught=[this.download,this.href];};
  document.getElementById('sketch-download').click();
  check(caught,'the download is offered');
  result.name=caught[0];result.file=await (await fetch(caught[1])).text();
  // Closing the sketch draws no hole; opening the tape closes it.
  document.getElementById('tool-sketch').click();
  check(!sketch.drawings().length&&!sketch.labels().length,'a closed sketch draws no hole');
  document.getElementById('tool-sketch').click();
  check(sketch.drawings().length===2,'the holes are kept for when the sketch opens again');
  document.getElementById('tool-measure').click();
  check(panel.hidden,'opening the tape closes the sketch');
  check(canvas.getContext('webgl2').getError()===0,'no WebGL error');
  result.passed=true;
 }catch(error){result.error=String(error&&error.stack||error);}
 const output=document.createElement('pre');output.id='sketch-result';output.textContent=JSON.stringify(result);document.body.append(output);
});
"""


def test_a_hole_sketched_in_the_view_reads_its_drill_calculations_rules_and_downloads(tmp_path):
    browser = require_browser("the hole sketch in the 3-D view")
    a, b = _runs(tmp_path)
    page = render_scene_html(_view((a, b)))
    assert page.count(FIRST_DRAW) == 1
    path = tmp_path / "sketch.html"
    path.write_text(page.replace(FIRST_DRAW, FIRST_DRAW + CHECKS), encoding="utf8")
    result = browser_result(
        browser,
        tmp_path,
        path.read_text(encoding="utf8"),
        "sketch-result",
        path=path,
        window="1200,900",
        budget_ms=8000,
        timeout=90,
    )
    assert result.get("passed"), result
    # From (-60, 0) east at 45 degrees down, the hole meets the body's top 20 m deep, 28.3 m
    # along it, passes beyond its depth of investigation 60 m deep, 84.9 m along, and leaves
    # through its base 80 m deep, 113.1 m along; a vertical hole crosses from 20 m to 80 m both
    # along it and below the collar. The crossing keeps its whole stretch, and the row says
    # which part of it lies beyond the depth of investigation, as the view draws it faint.
    within, beyond = "within the depth of investigation", "beyond the depth of investigation"
    assert result["inclined"] == [
        "28.3–113.1",
        "20.0–80.0",
        f"{within}: 28.3–84.9; {beyond}: 84.9–113.1",
    ]
    assert result["vertical"] == [
        "20.0–80.0",
        "20.0–80.0",
        f"{within}: 20.0–60.0; {beyond}: 60.0–80.0",
    ]
    assert result["beyondNote"]
    assert result["mongolianRows"][0][1:] == [
        "28.3–113.1",
        "20.0–80.0",
        "судалгааны гүнд: 28.3–84.9; судалгааны гүнээс цааш: 84.9–113.1",
    ]

    # Aimed at no region yet, the hole is read by no drill calculation: its rules are not read,
    # though the licence is.
    unread = (
        "No drill calculation's proposed holes in this view are aimed at the region the hole names"
    )
    assert result["first"]["facts"] == {
        "Drill calculation": unread,
        "Collar RL": "0.0 m on the view's ground",
        "Collar slope": unread,
        "Rigs": "The view holds no record of the run's rigs",
        "Licence boundary": "Collar inside; the whole trace inside in plan",
    }
    assert result["first"]["verdict"] == (
        "As sketched: collar slope not read, rigs not read, inside the licence."
    )
    # Aimed at the first run's target, it is read by that run: the collar's slope is the
    # calculation's to read, at its 15-degree limit; no rig of the run drills a hole as flat as
    # -45 degrees.
    limit = "Read by the drill calculation, which holds a collar to at most 15°"
    assert _rigs(a, -45.0, 200.0) == []
    assert result["aimed"]["facts"] == {
        "Drill calculation": "drill-a, whose region the hole is aimed at",
        "Collar RL": "0.0 m on the view's ground",
        "Collar slope": limit,
        "Rigs": "None at HQ: C1300 flatter than -60°; C1800G flatter than -60°",
        "Licence boundary": "Collar inside; the whole trace inside in plan",
    }
    assert result["aimed"]["verdict"] == (
        "As sketched: collar slope not read, no rig can drill -45° (flatter than -60°), "
        "inside the licence."
    )
    # At -70 degrees both rigs drill it; 1000 m long, only the one drilling 1300 m of HQ; 1500 m
    # long, neither: each as Rig.accepts finds it.
    for read, length, rigs, said in (
        (result["steep"], 200.0, "C1300, C1800G drill it at HQ", "drilled by C1300, C1800G"),
        (result["long"], 1000.0, "C1800G drill it at HQ", "drilled by C1800G"),
        (
            result["longer"],
            1500.0,
            "None at HQ: C1300 longer than its 800 m; C1800G longer than its 1300 m",
            "no rig can drill 1500 m of HQ (at most 1300 m)",
        ),
    ):
        assert read["facts"]["Rigs"] == rigs
        assert ", ".join(_rigs(a, -70.0, length)) in rigs
        assert f", {said}, " in read["verdict"]
    # The second hole, east of the licence on the view's ground at RL 50, is read by the first
    # run, whose region it is aimed at.
    beyond = result["beyond"]
    assert beyond["facts"]["Drill calculation"] == "drill-a, whose region the hole is aimed at"
    assert beyond["facts"]["Collar slope"] == limit
    assert beyond["verdict"] == (
        "As sketched: collar slope not read, no rig can drill -45° (flatter than -60°), "
        "collar outside the licence."
    )
    # Aimed at the second run's deposit body, it is read by that run and its rig rated from 45
    # degrees.
    assert _rigs(b, -45.0, 200.0) == ["LF90"]
    assert result["body"]["facts"] == {
        "Drill calculation": "drill-b, whose region the hole is aimed at",
        "Collar RL": "50.0 m on the view's ground",
        "Collar slope": limit,
        "Rigs": "LF90 drill it at HQ",
        "Licence boundary": "Collar outside the licence",
    }
    assert result["body"]["verdict"] == (
        "As sketched: collar slope not read, drilled by LF90, collar outside the licence."
    )
    # In Mongolian the rows and the line are the dictionary's; the run, rig and core size are
    # data and stay as recorded.
    mongolian = result["mongolian"]
    assert list(mongolian["facts"]) == [
        "Өрөмдлөгийн тооцоо",
        "Амсрын өндөр",
        "Амсрын налуу",
        "Өрмийн машинууд",
        "Тусгай зөвшөөрлийн хил",
    ]
    assert mongolian["facts"]["Өрмийн машинууд"] == "LF90 үүнийг HQ хэмжээгээр өрөмдөнө"
    assert re.search("[\u0400-\u04ff]", mongolian["facts"]["Амсрын налуу"]), mongolian
    assert mongolian["verdict"].startswith("Ноорог ёсоор: амсрын налуу уншигдаагүй")
    assert re.fullmatch(
        r"Inspection_test_Sketched_Holes_EPSG32649_\d{4}-\d{2}-\d{2}\.json", result["name"]
    )
    holes = json.loads(result["file"])
    check_declared(holes)
    assert [list(hole) for hole in holes] == [[*DECLARED_HOLE_KEYS, "region_id", "basis"]] * 2
    first_hole, second_hole = holes
    assert {key: first_hole[key] for key in DECLARED_HOLE_KEYS} == {
        "hole_id": "SK-01",
        "easting": -60,
        "northing": 0,
        "azimuth_deg": 90,
        "dip_deg": -45,
        "length_m": 200,
    }
    assert (first_hole["region_id"], second_hole["region_id"]) == ("TV01", "DB01")
    assert second_hole["hole_id"] == "SK-02"
    assert (second_hole["easting"], second_hole["northing"]) == (200, 0)
    assert (second_hole["azimuth_deg"], second_hole["dip_deg"], second_hole["length_m"]) == (
        90,
        -45,
        200,
    )
    assert first_hole["basis"].startswith(
        "Sketched in the 3-D view of Inspection test (run fixture) on "
    )
