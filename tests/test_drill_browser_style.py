"""Drill symbols preserve source geometry and support in the browser renderer: a hole is a line
of one width on the screen, a point log's marker a smooth sphere, and no geometry is made up
where a record has no position."""

import json
import re

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import (
    FIRST_DRAW,
    browser_result,
    require_browser,
    require_node,
    run_node,
    viewer_scripts,
)


def test_a_point_marker_is_a_smooth_sphere_and_no_interval_geometry_is_made_up(tmp_path):
    node = require_node("drill symbols keep their sources' geometry")
    checks = r"""
const assert=require('node:assert/strict');
const close=(actual,expected,tolerance=1e-8)=>assert.ok(Math.abs(actual-expected)<=tolerance,`${actual} != ${expected}`);
const sphere=SceneDrillLogs.pointGeometry([2,3,4],.75,16,12);
assert.ok(sphere.indices.length>24&&sphere.indices.length%3===0,'point is a smooth sphere');
for(let i=0;i<sphere.positions.length;i+=3){
 const p=sphere.positions.slice(i,i+3),n=sphere.normals.slice(i,i+3);
 close(Math.hypot(...p.map((v,k)=>v-[2,3,4][k])),.75);
 close(Math.hypot(...n),1);
 p.forEach((value,k)=>close((value-[2,3,4][k])/.75,n[k]));
}
assert.ok(sphere.indices.every(index=>index<sphere.positions.length/3&&index>=0));
const row={from_m:2,to_m:5,value:7,source:'Literal.xlsx',source_sha256:'a'.repeat(64),source_locator:'Log!G3',notes:'Native value; position unavailable'};
const unsupported={channels:[{key:'cu',label:'Copper',unit:'ppm',type:'numeric',minimum:7,maximum:7}],tracks:[{hole_index:0,channel:'cu',spans:[{...row,points:null,status:'value',records:[row]},{...row,points:[],status:'value',records:[row]}]}],point_tracks:[]};
const before=JSON.stringify(unsupported);
const sourceOnly=SceneDrillLogs.create(unsupported,{drillholes:[{id:'UNLOCATED'}]},()=>null,null,{actual_color:[.2,.4,.8],numeric_palette:[[0,0,0],[1,1,1]],interval_radius_m:1,tube_sides:24});
assert.equal(sourceOnly.meshes.length,0,'unsupported interval geometry is never fabricated');
assert.equal(sourceOnly.picks.length,2,'every source interval remains inspectable');
for(const pick of sourceOnly.picks){
 assert.equal(pick.mesh,null);
 const details=pick.details(),record=details.sections[0].table.records[0];
 assert.equal(record.source_locator,'Log!G3');assert.equal(record.source_sha256,'a'.repeat(64));assert.equal(record.value,7);
 assert.ok(details.rows.some(([label,value])=>label==='Spatial support'&&value.includes('Unlocated')));
}
assert.equal(JSON.stringify(unsupported),before,'missing positions do not modify original depths, values or provenance');
"""
    run_node(
        node,
        tmp_path,
        viewer_scripts("scene_inspection.js", "scene_drill_logs.js") + checks,
        name="drill_geometry.cjs",
        timeout=20,
    )


def _local_scene() -> dict:
    return {
        "coordinate_mode": "local_hole",
        "coordinate_basis": "Illustrative local metre axes; collar CRS and north reference unknown",
        "project": "Drill rendering invariant",
        "method": "drill_log",
        "epsg": None,
        "origin": [0, 0, -30],
        "bounds": {"emin": -30, "emax": 30, "nmin": -20, "nmax": 20, "zmin": -70, "zmax": 5},
        "view_span_m": 100,
        "surface_elevation_m": 0,
        "bodies": [],
        "geology": [],
        "surfaces": [],
        "overlays": [],
        "boundary": [],
        "terrain": None,
        "run_id": "local-invariant",
        "status": "ILLUSTRATIVE",
        "drillholes": [
            {
                "id": hole_id,
                "kind": kind,
                "coordinate_mode": "local_hole",
                "e": e,
                "n": 0,
                "z": 0,
                "e1": e,
                "n1": 0,
                "z1": -60,
                "depth_m": 60,
                "path_basis": "Illustrative vertical geometry; not surveyed",
                "logs": [],
            }
            for hole_id, kind, e in [("ACTUAL", "current", -12), ("PLAN", "proposed", 12)]
        ],
    }


def test_browser_actual_and_planned_holes_are_consistent_and_pickable(tmp_path):
    browser = require_browser("drill line rendering and picking")
    scene = _local_scene()
    unlocated: dict = dict(scene["drillholes"][0], id="UNLOCATED", z=None, z1=None)
    unlocated["logs"] = [
        {
            "key": "unlocated",
            "label": "Original copper screening",
            "unit": "ppm",
            "type": "numeric",
            "intervals": [{"from_m": 2, "to_m": 5, "value": 10, "source": "Literal.xlsx"}],
        }
    ]
    scene["drillholes"].append(unlocated)
    page = render_scene_html(scene)
    source_payload = re.search(
        r'<script id="scene" type="application/json">(.*?)</script>', page, re.S
    )
    assert source_payload is not None and json.loads(source_payload.group(1)) == scene
    log_payload = re.search(
        r'<script id="drill-log-data" type="application/json">(.*?)</script>', page, re.S
    )
    assert log_payload is not None
    metadata_only = json.loads(log_payload.group(1))
    metadata_only["channels"][0].update(minimum=10, maximum=10)
    row = unlocated["logs"][0]["intervals"][0]
    metadata_only["tracks"].append(
        {
            "hole_index": 2,
            "channel": "unlocated",
            "spans": [row | {"points": None, "status": "value", "records": [row]}],
        }
    )
    page = page[: log_payload.start(1)] + json.dumps(metadata_only) + page[log_payload.end(1) :]
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
 try {
  showGround=showFloor=showDepths=false;draw();
  const traces=three.holeSymbols().map(s=>({proposed:holes[s.hole].kind==='proposed',...s.pieces[0]}));
  const drilled=traces.filter(t=>!t.proposed),planned=traces.filter(t=>t.proposed);
  check(drilled.length&&planned.length&&traces.every(t=>t.stretches===1&&t.width>=drillStyle.trace_minimum_px),'actual and planned drillholes are lines along their one stretch');
  check(planned.every(p=>drilled.every(d=>JSON.stringify(d.colour)!==JSON.stringify(p.colour))),'planned and actual holes retain distinct status colours');
  const constant={type:'numeric',support:'interval',unit:'ppm',minimum:7,maximum:7};
  check(JSON.stringify(SceneDrillLogs.colour(constant,{status:'value',value:7},drillStyle))===JSON.stringify(drillStyle.numeric_palette[drillStyle.numeric_palette.length>>1])&&JSON.stringify(SceneDrillLogs.colour(constant,{status:'value',value:7},drillStyle))!==JSON.stringify(drillStyle.actual_color),'constant values have no fabricated expanded colour range and never take the trace colour');
  const percentage={type:'numeric',support:'interval',unit:'%',minimum:20,maximum:80};
  check(JSON.stringify(SceneDrillLogs.scale(percentage))==='[0,100]','percentage semantics are independent of observed range');
  check(JSON.stringify(SceneDrillLogs.colour(percentage,{status:'value',value:0},drillStyle))===JSON.stringify(drillStyle.numeric_palette[0]),'percentage zero uses the common palette origin');
  check(JSON.stringify(SceneDrillLogs.colour(constant,{status:'qualified',value:null},drillStyle))===JSON.stringify(drillStyle.qualified_color),'censored results never receive an invented numeric colour');
  check(JSON.stringify(SceneDrillLogs.colour({type:'categorical',categories:['A','B']},{status:'value',value:'B'},drillStyle))===JSON.stringify(drillStyle.categorical_palette[1]),'categories use shared declared ordering');
  check(JSON.stringify(SceneDrillLogs.colour({type:'categorical',categories:[...'ABCDEFGHIJK']},{status:'value',value:'B'},drillStyle))===JSON.stringify(drillStyle.categorical_palette_wide[1]),'more than ten categories use the wide palette');
  for(let i=0;i<2;i++){
   const hole=holes[i],position=project(hole.h.e,hole.h.n,-30);
   check(inspector.pick(position.x,position.y)?.key===`hole:${i}`,'the line of a hole remains GPU pickable');
   inspector.inspect(`hole:${i}`);
   check(document.querySelector('#feature-inspector').textContent.includes(hole.h.id),'picked identity preserved');
  }
  check(holes[2].path===null,'missing elevation is never replaced by ground or vertical trajectory');
  document.querySelector('#hud [data-inspect="hole:2"]').click();
  check(document.querySelector('#feature-inspector').textContent.includes('Not displayed')&&document.querySelector('#feature-inspector').textContent.includes('Literal.xlsx'),'unlocated source records remain accessible without invented geometry');
  const sourceButton=document.querySelector('#drill-log-legend [data-inspect="interval:0"]');
  check(sourceButton&&drillLogs.meshes.length===0&&drillLogs.picks[0].mesh===null,'metadata-only interval remains inspectable and has no fabricated geometry');
  sourceButton.click();
  check(document.querySelector('#feature-inspector').textContent.includes('Unlocated')&&document.querySelector('#feature-inspector').textContent.includes('Literal.xlsx')&&document.querySelector('#feature-inspector').textContent.includes('10 ppm'),'metadata-only interval inspector preserves source values and location qualification');
  const position=project(holes[0].h.e,0,-30);showHoles=false;draw();
  check(!inspector.pick(position.x,position.y)?.key.startsWith('hole:'),'hidden holes are not pickable');
  check(canvas.getContext('webgl2').getError()===0,'line render and GPU picking preserve WebGL state');result.passed=true;
 }catch(error){result.error=String(error);}
 const output=document.createElement('pre');output.id='drill-style-result';output.textContent=JSON.stringify(result);document.body.append(output);
},60));
"""
    page = page.replace(
        FIRST_DRAW,
        checks + FIRST_DRAW,
    )
    path = tmp_path / "drill-style.html"
    path.write_text(page, encoding="utf8")
    report = browser_result(
        browser,
        tmp_path,
        path.read_text(encoding="utf8"),
        "drill-style-result",
        path=path,
        window="1200,900",
        budget_ms=3000,
        timeout=50,
    )
    assert report == {"passed": True}, report
