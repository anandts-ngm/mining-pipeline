"""Drill symbols preserve source geometry and support in the browser renderer."""

import html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from mining_pipeline.products.scene_browser import render_scene_html


def test_smooth_drill_symbols_preserve_centreline_and_have_valid_normals(tmp_path):
    node = shutil.which("node")
    if node is None:
        if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
            pytest.fail("CI requires Node to verify drill symbol geometry")
        pytest.skip("Node is needed to execute drill symbol geometry")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/scene_drill_logs.js"
    checks = r"""
const assert=require('node:assert/strict');
const close=(actual,expected,tolerance=1e-8)=>assert.ok(Math.abs(actual-expected)<=tolerance,`${actual} != ${expected}`);
const points=[[685524,5452380.7,1000],[685524,5452380.7,900]],original=JSON.stringify(points);
const tube=SceneDrillLogs.tubeGeometry([points],.5,24);
assert.equal(JSON.stringify(points),original,'rendering must not mutate surveyed or assumed coordinates');
assert.ok(tube.indices.length>0&&tube.indices.length%3===0,'tube is an indexed triangle surface');
assert.equal(tube.positions.length,tube.normals.length);
assert.ok(tube.indices.every(index=>index<tube.positions.length/3&&index>=0));
for(let i=0;i<tube.positions.length;i+=3){
 const [x,y,z]=tube.positions.slice(i,i+3),[nx,ny,nz]=tube.normals.slice(i,i+3);
 assert.ok(Number.isFinite(x)&&Number.isFinite(y)&&Number.isFinite(z));
 close(Math.hypot(nx,ny,nz),1);
 assert.ok(z>=900-1e-8&&z<=1000+1e-8,'display geometry must not extend measured depth');
 if(Math.hypot(nx,ny)>0.1){close(Math.hypot(x-685524,y-5452380.7),.5);close(nz,0);}
}
const bent=[[0,0,0],[0,0,-5],[5,0,-10]],bend=SceneDrillLogs.tubeGeometry([bent],.5,24);
for(let station=0;station<bent.length;station++){
 const ring=bend.positions.slice(station*24*3,(station+1)*24*3);
 for(let axis=0;axis<3;axis++)close(Array.from({length:24},(_,i)=>ring[i*3+axis]).reduce((a,b)=>a+b,0)/24,bent[station][axis]);
 for(let i=0;i<ring.length;i+=3)close(Math.hypot(...ring.slice(i,i+3).map((v,k)=>v-bent[station][k])),.5);
}
const duplicate=SceneDrillLogs.tubeGeometry([[[0,0,0],[0,0,0],[0,0,-5]]],.5,24);
assert.ok(duplicate.positions.every(Number.isFinite)&&duplicate.normals.every(Number.isFinite));
assert.equal(SceneDrillLogs.tubeGeometry([[[0,0,0],[0,0,0]]],.5,24).indices.length,0);
assert.throws(()=>SceneDrillLogs.tubeGeometry([points],0,24));
assert.throws(()=>SceneDrillLogs.tubeGeometry([points],.5,2));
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
const sourceOnly=SceneDrillLogs.create(unsupported,{drillholes:[{id:'UNLOCATED'}]},()=>null,{deleteBuffer:()=>{}},null,{actual_color:[.2,.4,.8],interval_radius_m:1,tube_sides:24});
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
    script = tmp_path / "drill_geometry.cjs"
    script.write_text(source.read_text(encoding="utf8") + checks, encoding="utf8")
    result = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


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


def test_browser_actual_and_planned_tubes_are_consistent_and_pickable(tmp_path):
    browser = os.environ.get("CHROME_BIN") or next(
        (
            path
            for path in (
                "C:/Program Files/Google/Chrome/Application/chrome.exe",
                "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
                "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
            )
            if Path(path).is_file()
        ),
        None,
    )
    if browser is None:
        if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
            pytest.fail("CI requires Chromium for drill tube rendering and picking")
        pytest.skip("A local Chromium browser is required for drill tube rendering and picking")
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
  showGround=showFloor=showDepths=showStrikes=false;draw();
  check(histMesh.mode===gl.TRIANGLES&&propMesh.mode===gl.TRIANGLES,'actual and planned drillholes are smooth capped tubes');
  check(JSON.stringify(histMesh.colour)!==JSON.stringify(propMesh.colour),'planned and actual holes retain distinct status colours');
  const constant={type:'numeric',support:'interval',unit:'ppm',minimum:7,maximum:7};
  check(JSON.stringify(SceneDrillLogs.colour(constant,{status:'value',value:7},drillStyle))===JSON.stringify(drillStyle.actual_color),'constant values have no fabricated expanded colour range');
  const percentage={type:'numeric',support:'interval',unit:'%',minimum:20,maximum:80};
  check(JSON.stringify(SceneDrillLogs.scale(percentage))==='[0,100]','percentage semantics are independent of observed range');
  check(JSON.stringify(SceneDrillLogs.colour(percentage,{status:'value',value:0},drillStyle))===JSON.stringify(drillStyle.numeric_palette[0]),'percentage zero uses the common palette origin');
  check(JSON.stringify(SceneDrillLogs.colour(constant,{status:'qualified',value:null},drillStyle))===JSON.stringify(drillStyle.qualified_color),'censored results never receive an invented numeric colour');
  check(JSON.stringify(SceneDrillLogs.colour({type:'categorical',categories:['A','B']},{status:'value',value:'B'},drillStyle))===JSON.stringify(drillStyle.categorical_palette[1]),'categories use shared declared ordering');
  for(let i=0;i<2;i++){
   const hole=holes[i],position=project(hole.h.e,hole.h.n,-30);
   check(inspector.pick(position.x,position.y)?.key===`hole:${i}`,'tube geometry remains GPU pickable');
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
  const getExtension=gl.getExtension.bind(gl);
  gl.getExtension=name=>name==='OES_element_index_uint'?null:getExtension(name);
  const densePath=Array.from({length:2800},(_,i)=>[24,0,-60*i/2799]),wide=holeMesh([{path:densePath}],drillStyle.actual_color);
  gl.getExtension=getExtension;
  check(wide.ib===null&&wide.mode===gl.TRIANGLES,'large trajectories fall back to unindexed triangles when WebGL1 has no 32-bit indices');
  drillLogs.meshes.push(wide);inspector.setIntervals([{key:'interval:wide',mesh:wide,details:()=>({title:'Dense display path',rows:[]})}]);draw();
  const densePosition=project(24,0,-30);
  check(inspector.pick(densePosition.x,densePosition.y)?.key==='interval:wide','large unindexed tube geometry remains GPU pickable');
  drillLogs.meshes.pop();inspector.setIntervals(drillLogs.picks);
  for(const key of ['vb','nb'])gl.deleteBuffer(wide[key]);
  const position=project(holes[0].h.e,0,-30);showHoles=false;draw();
  check(!inspector.pick(position.x,position.y)?.key.startsWith('hole:'),'hidden holes are not pickable');
  check(gl.getError()===0,'tube render and GPU picking preserve WebGL state');result.passed=true;
 }catch(error){result.error=String(error);}
 const output=document.createElement('pre');output.id='drill-style-result';output.textContent=JSON.stringify(result);document.body.append(output);
},60));
"""
    page = page.replace(
        "window.addEventListener('resize',draw);draw();",
        checks + "window.addEventListener('resize',draw);draw();",
    )
    path = tmp_path / "drill-style.html"
    path.write_text(page, encoding="utf8")
    result = subprocess.run(
        [
            browser,
            "--headless",
            "--no-sandbox",
            "--no-first-run",
            "--enable-unsafe-swiftshader",
            "--use-angle=swiftshader",
            f"--user-data-dir={tmp_path / 'browser'}",
            "--window-size=1200,900",
            "--virtual-time-budget=3000",
            "--dump-dom",
            path.as_uri(),
        ],
        capture_output=True,
        timeout=50,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    match = re.search(
        r'<pre id="drill-style-result">(.*?)</pre>', result.stdout.decode("utf8", errors="replace")
    )
    assert match, result.stderr.decode("utf8", errors="replace")[-2000:]
    report = json.loads(html.unescape(match.group(1)))
    assert report == {"passed": True}, report
