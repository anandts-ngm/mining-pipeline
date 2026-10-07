"""Scene details preserve missing measurements and select the rendered geometry."""

import base64
import copy
import html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.magnetics.bodies import _png_data_uri, render_scene_html


def _browser_executable():
    configured = os.environ.get("CHROME_BIN")
    if configured:
        if Path(configured).is_file():
            return configured
        resolved = shutil.which(configured)
        if resolved and Path(resolved).is_file():
            return resolved
        pytest.fail(f"CHROME_BIN does not name an available browser executable: {configured}")
    return next(
        (
            path
            for path in (
                shutil.which("google-chrome"),
                shutil.which("google-chrome-stable"),
                shutil.which("chromium"),
                shutil.which("chromium-browser"),
                "C:/Program Files/Google/Chrome/Application/chrome.exe",
                "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
                "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
                "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
            )
            if path and Path(path).is_file()
        ),
        None,
    )


def test_browser_selection_prefers_stable_chrome(tmp_path, monkeypatch):
    chrome = tmp_path / "google-chrome"
    chrome.touch()
    chromium = tmp_path / "chromium"
    chromium.touch()
    monkeypatch.delenv("CHROME_BIN", raising=False)
    available = {"google-chrome": str(chrome), "chromium": str(chromium)}
    monkeypatch.setattr(shutil, "which", available.get)
    assert _browser_executable() == str(chrome)


def test_browser_selection_resolves_configured_command(tmp_path, monkeypatch):
    configured = tmp_path / "selected-chrome"
    configured.touch()
    monkeypatch.setenv("CHROME_BIN", "selected-chrome")
    monkeypatch.setattr(
        shutil, "which", lambda command: str(configured) if command == "selected-chrome" else None
    )
    assert _browser_executable() == str(configured)


def test_missing_configured_browser_does_not_fall_back(tmp_path, monkeypatch):
    fallback = tmp_path / "google-chrome"
    fallback.touch()
    monkeypatch.setenv("CHROME_BIN", str(tmp_path / "missing-chrome"))
    monkeypatch.setattr(
        shutil, "which", lambda command: str(fallback) if command == "google-chrome" else None
    )
    with pytest.raises(pytest.fail.Exception, match="CHROME_BIN"):
        _browser_executable()


def test_camera_restores_horizon_stable_orbit_and_legacy_limits(tmp_path):
    node = shutil.which("node")
    if node is None:
        if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
            pytest.fail("CI requires Node for camera tests")
        pytest.skip("Node is needed to execute camera mathematics")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/scene_camera.js"
    checks = r"""
const assert=require('node:assert/strict');
const camera=SceneCamera.create(100), initial=camera.view();
const close=(a,b,tolerance=1e-9)=>a.forEach((value,i)=>assert.ok(Math.abs(value-b[i])<tolerance,`${value} != ${b[i]}`));
camera.rotate(2*Math.PI/0.01,0,800);close(camera.view(),initial);
camera.reset();camera.rotate(0,800,800);const upper=camera.view();
camera.rotate(0,800,800);close(camera.view(),upper);
camera.rotate(0,-1600,800);const lower=camera.view();
camera.rotate(0,-800,800);close(camera.view(),lower);
assert.notDeepEqual(upper,lower);
camera.reset();camera.rotate(30,20,800);
const yaw=.9,pitch=1.1,c=Math.cos(yaw),s=Math.sin(yaw),cp=Math.cos(pitch),sp=Math.sin(pitch);
close(camera.view(),[c,cp*s,-sp*s,0,-s,cp*c,-sp*c,0,0,sp,cp,0,0,0,-160,1]);
camera.reset();
const transform=(m,p)=>[0,1,2].map(i=>m[i]*p[0]+m[4+i]*p[1]+m[8+i]*p[2]+m[12+i]);
const screen=(m,p)=>{const [x,y,z]=transform(m,p),f=1/Math.tan(camera.fov/2);return [-x*f/z*400+600,y*f/z*400+400];};
const before=screen(initial,[0,0,0]);
camera.pan(120,-30,800);
const after=screen(camera.view(),[0,0,0]);
assert.ok(after[0]>before[0]&&after[1]<before[1]);
close(camera.view().slice(0,12),initial.slice(0,12));
// The world point at the viewport centre remains the orbit pivot after panning,
// including at a distance tiny relative to the original scene extent.
const panned=camera.view(), translation=[panned[12],panned[13],panned[14]+camera.distance];
const pivot=[0,1,2].map(i=>-[0,1,2].reduce((sum,j)=>sum+panned[i*4+j]*translation[j],0));
close(transform(panned,pivot),[0,0,-camera.distance]);
camera.zoom(-7000);
camera.rotate(130,30,800);
close(transform(camera.view(),pivot),[0,0,-camera.distance]);
camera.reset();camera.zoom(3,1,800);const lineDistance=camera.distance;
camera.reset();camera.zoom(48,0,800);close([camera.distance],[lineDistance]);
camera.reset();camera.zoom(1,2,800);const pageDistance=camera.distance;
camera.reset();camera.zoom(800,0,800);close([camera.distance],[pageDistance]);
camera.reset();camera.zoom(-18000);close([camera.distance],[100*1e-4]);
camera.reset();camera.zoom(18000);close([camera.distance],[100*1e4]);
assert.ok(camera.view().every(Number.isFinite));
camera.reset();close(camera.view(),initial);
"""
    script = tmp_path / "camera.cjs"
    script.write_text(source.read_text(encoding="utf8") + checks, encoding="utf8")
    result = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_camera_primary_drag_rotates_and_secondary_drag_pans(tmp_path):
    node = shutil.which("node")
    if node is None:
        if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
            pytest.fail("CI requires Node for camera tests")
        pytest.skip("Node is needed to execute camera controls")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/scene_camera.js"
    checks = r"""
const assert=require('node:assert/strict');
global.window=new EventTarget();
const canvas=new EventTarget(),labels=new EventTarget();
canvas.style={};labels.style={};canvas.clientHeight=800;
canvas.hasPointerCapture=()=>false;
const camera=SceneCamera.create(100),initial=camera.view();
let draws=0;SceneCamera.install(camera,canvas,labels,()=>draws++);
const fire=(target,type,values={})=>{const e=new Event(type,{cancelable:true});Object.assign(e,{pointerId:1,button:0,clientX:100,clientY:100,...values});target.dispatchEvent(e);};
const orientation=m=>m.slice(0,12);
const drag=(button,modifiers={})=>{
 fire(canvas,'pointerdown',{button,...modifiers});
 fire(window,'pointermove',{button,clientX:220,clientY:160,...modifiers});
 fire(window,'pointerup',{button,...modifiers});
};
drag(0);
assert.notDeepEqual(orientation(camera.view()),orientation(initial),'left drag must rotate');
assert.deepEqual(camera.view().slice(12,15),initial.slice(12,15),'left drag must not translate');
const stopped=camera.view();fire(window,'pointermove',{clientX:330,clientY:240});
assert.deepEqual(camera.view(),stopped,'release must stop motion');
camera.reset();drag(2);
assert.deepEqual(orientation(camera.view()),orientation(initial),'right drag must preserve orientation');
assert.notDeepEqual(camera.view().slice(12,15),initial.slice(12,15),'right drag must pan');
camera.reset();drag(0,{shiftKey:true});
assert.deepEqual(orientation(camera.view()),orientation(initial),'shift-left must pan');
assert.notDeepEqual(camera.view().slice(12,15),initial.slice(12,15),'shift-left must translate');
camera.reset();drag(1);
assert.deepEqual(orientation(camera.view()),orientation(initial),'middle drag must pan');
camera.reset();drag(0,{altKey:true});
assert.equal(camera.view()[8],0,'orbit must not roll the horizon');
camera.reset();const beforeClick=draws;
fire(labels,'pointerdown');fire(window,'pointermove',{clientX:102,clientY:101});fire(window,'pointerup');
assert.deepEqual(camera.view(),initial,'click jitter must not move the view');
assert.equal(draws,beforeClick);
"""
    script = tmp_path / "camera_controls.cjs"
    script.write_text(source.read_text(encoding="utf8") + checks, encoding="utf8")
    result = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_inspection_distinguishes_recorded_values_from_display_assumptions(tmp_path):
    node = shutil.which("node")
    if node is None:
        if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
            pytest.fail("CI requires Node for scene detail tests")
        pytest.skip("Node is needed to execute scene detail formatting")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/scene_inspection.js"
    checks = r"""
const assert=require('node:assert/strict');
const old=SceneInspection.drillDetails({id:'C24',kind:'historical',e:686271.55,n:5453218.58,z:880,depth_m:294.7,z1:585.3},32649);
const oldRows=Object.fromEntries(old.rows);
const collar=Object.fromEntries(old.sections.find(s=>s.title==='Collar details').rows);
assert.equal(collar.Azimuth,'Unknown');
assert.equal(collar.Dip,'Unknown');
assert.equal(oldRows.Depth,'294.7 m');
assert.ok(!old.notes);
const planned=SceneInspection.drillDetails({id:'DDH-01',kind:'proposed',e:686320,n:5453191,z:880,depth_m:210,azimuth_deg:0,dip_deg:-60,z1:698.1},32649);
const rows=Object.fromEntries(planned.rows);
assert.equal(rows.Azimuth,'0 °');
assert.equal(rows.Dip,'-60 °');
assert.equal(Object.fromEntries(planned.sections[0].rows)['Vertical depth'],'181.9 m');
const committed=SceneInspection.drillDetails({id:'DDH-01',kind:'proposed',stage:'COMMITTED',depth_m:200,reported_depth_m:40,target_intercept_from_m:100,target_intercept_to_m:160,model_intervals:[{model:'IP_3D',quantity:'chargeability',from_m:80,to_m:120}]},32649);
assert.equal(Object.fromEntries(committed.rows)['Reported drilled length'],'40 m');
assert.ok(!Object.fromEntries(committed.rows)['Target interval'],'old design interval must not be presented as the updated forecast');
assert.equal(committed.sections.find(s=>s.title==='Updated model intervals').table.records[0].interval,'80–120 m');
assert.ok(committed.subtitle.includes('Committed design'));
const empty=SceneInspection.drillDetails({kind:'proposed',model_intervals:[],target_intercept_from_m:100,target_intercept_to_m:160},32649);
assert.ok(!Object.fromEntries(empty.rows)['Target interval'],'an empty updated model must not fall back to the old interval');
const body=SceneInspection.bodyDetails({name:'IP',quantity:'chargeability',level:12.125,unit:'mV/V',doi_constrained_fraction:0,parts:[{part:1,volume_m3:NaN,closed:false}]},32649);
assert.equal(Object.fromEntries(body.rows)['Threshold'],'12.125 mV/V');
assert.equal(Object.fromEntries(body.sections[0].rows)['DOI coverage'],'0 %');
assert.ok(!body.sections[1].rows.some(r=>r[0]==='Volume'));
assert.equal(Object.fromEntries(SceneInspection.bodyDetails({name:'MVI'},32649).sections[0].rows)['DOI coverage'],'Unknown');
assert.equal(SceneInspection.decodeId(new Uint8Array([255,1,2,255])),131583);
assert.deepEqual(SceneInspection.vertexBounds(new Float32Array([-10,40,8,20,-8,100])),[-10,-8,8,20,40,100]);
assert.equal(SceneInspection.vertexBounds(new Float32Array([NaN,2,3])),null);
assert.equal(Object.fromEntries(SceneInspection.bodyDetails({name:'Model'},32649,null,[-10,-8,8,20,40,100]).sections[0].rows).Elevation,'8–100 m');
const feature=SceneInspection.featureDetails({name:'Assays'},{attributes:{cu_pct:0,description:'<img src=x onerror=alert(1)>',qa_note:'duplicate source note'}},32649);
assert.equal(Object.fromEntries(feature.rows)['cu pct'],'0');
assert.equal(Object.fromEntries(feature.rows).description,'<img src=x onerror=alert(1)>');
assert.ok(!Object.fromEntries(feature.rows)['qa note']);
const assays=SceneInspection.historicalDetails({register:{year:1983},samples:[{sample_id:'A',cu_pct:0}],lithology:[{from_m:0,to_m:2,description:'granodiorite'}],assay_channels:[{label:'Cu (copper)',field:'cu_pct',unit:'%',records:1,minimum:0,maximum:0,peak_ties:1,peak:{sample_id:'A',from_m:0,to_m:2,qa_note:'verify'}}]});
assert.equal(assays.sections[0].table.records[0].peak,'0 %');
assert.equal(assays.sections[0].table.records[0].interval,'0–2 m');
assert.equal(assays.sections[1].table.records[0].description,'granodiorite');
assert.equal(assays.sections[2].table.records[0].cu_pct,0);
assert.ok(SceneInspection.historicalDetails(null).rows[0][1].includes('No records'));
SceneInspection.setTranslations({'Гранодиорит':'Granodiorite'});
assert.equal(SceneInspection.translate('Гранодиорит'),'Granodiorite');
assert.equal(SceneInspection.translate(0),'0');
"""
    script = tmp_path / "details.cjs"
    script.write_text(source.read_text(encoding="utf8") + checks, encoding="utf8")
    result = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_feature_details_preserve_nondetects_and_detected_zero(tmp_path):
    node = shutil.which("node")
    if node is None:
        if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
            pytest.fail("CI requires Node for scene detail tests")
        pytest.skip("Node is needed to execute scene detail formatting")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/scene_inspection.js"
    checks = r"""
const assert=require('node:assert/strict');
const details=SceneInspection.featureDetails({name:'pXRF'}, {attributes:{
    sample_id:'A', Mo_ppm:354, Mo_raw:'<LOD', Sn_ppm:0, Sn_raw:'< LOD',
    W_ppm:null, W_raw:' <0.2', Cu_ppm:24, Cu_raw:'24',
    Zn_ppm:0, Zn_raw:'0', Pb_ppm:null, Pb_raw:null,
    description:'Soil', unpaired_raw:'Source text'
}},32649);
const rows=Object.fromEntries([...details.rows,...details.sections.flatMap(s=>s.rows || [])]);
for(const element of ['Mo','Sn','W'])assert.equal(rows[element+' ppm'],'Below detection');
assert.equal(rows['Cu ppm'],'24');assert.equal(rows['Zn ppm'],'0');
assert.ok(!Object.hasOwn(rows,'Pb ppm'));
for(const element of ['Mo','Sn','W','Cu','Zn','Pb'])assert.ok(!Object.hasOwn(rows,element+' raw'));
assert.equal(rows['unpaired raw'],'Source text');
assert.ok(!JSON.stringify(details).includes('354'));
"""
    script = tmp_path / "nondetects.cjs"
    script.write_text(source.read_text(encoding="utf8") + checks, encoding="utf8")
    result = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def _scene():
    vertices = np.array(
        [[-100, -100, 0], [100, -100, 0], [100, 100, 0], [-100, 100, 0]], dtype="<f4"
    )
    faces = np.array([[0, 1, 2], [0, 2, 3]], dtype="<u4")
    return {
        "project": "Inspection test",
        "run_id": "fixture",
        "status": "TEST",
        "method": "integrated",
        "epsg": 32649,
        "origin": [0, 0, 0],
        "bounds": {"emin": -100, "emax": 100, "nmin": -100, "nmax": 100, "zmin": -100, "zmax": 100},
        "view_span_m": 350,
        "surface_elevation_m": 0,
        "min_strike_elongation": 2,
        "surfaces": [],
        "terrain": None,
        "boundary": [],
        "overlays": [],
        "scene_notes": [],
        "display_translations": {"Гранодиорит": "Granodiorite"},
        "geology": [
            {
                "name": "Гранодиорит",
                "colour": [0.5, 0.5, 0.5],
                "visible_default": False,
                "vertices": base64.b64encode(vertices.tobytes()).decode(),
                "faces": base64.b64encode(faces.tobytes()).decode(),
            }
        ],
        "blocks": [],
        "bodies": [
            {
                "name": "Test IP body",
                "quantity": "chargeability",
                "level": 12.5,
                "unit": "mV/V",
                "colour": [0.6, 0.3, 0.9],
                "parts": [],
                "vertices": base64.b64encode(vertices.tobytes()).decode(),
                "faces": base64.b64encode(faces.tobytes()).decode(),
            }
        ],
        "drillholes": [
            {
                "id": "DDH-01",
                "label": "DDH-01",
                "title": "<img src=x onerror=alert(1)>",
                "e": 0,
                "n": 0,
                "z": 100,
                "e1": 0,
                "n1": 0,
                "z1": -100,
                "depth_m": 200,
                "azimuth_deg": 0,
                "dip_deg": -90,
                "kind": "proposed",
            }
        ],
    }


def test_reuse_existing_scene_escapes_payload_and_embeds_inspector():
    scene = _scene()
    scene["drillholes"][0]["title"] = "</script><script>bad()</script>"
    page = render_scene_html(scene)
    assert "<script src=" not in page and "__INSPECTION_JS__" not in page
    match = re.search(r'<script id="scene" type="application/json">(.*?)</script>', page, re.S)
    assert match is not None
    assert json.loads(match.group(1)) == scene
    assert "</script><script>bad()" not in page
    assert "SceneInspection.install" in page


@pytest.mark.parametrize("opaque_fallback", [False, True])
def test_transparent_shells_are_order_independent_and_preserve_opaque_depth(
    tmp_path, opaque_fallback
):
    browser = _browser_executable()
    if browser is None:
        if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
            pytest.fail("CI requires Chromium for surface compositing tests")
        pytest.skip("Chromium is required for rendered pixel checks")
    scene = _scene()
    scene["drillholes"] = []
    scene["geology"] = []
    first = scene["bodies"][0]
    first["colour"] = [1, 0, 0]
    second = copy.deepcopy(first)
    second["colour"] = [0, 0, 1]
    vertices = np.frombuffer(base64.b64decode(first["vertices"]), dtype="<f4").reshape(-1, 3).copy()
    vertices[:, 2] += 5
    second["vertices"] = base64.b64encode(vertices.tobytes()).decode()
    scene["bodies"].append(second)
    page = render_scene_html(scene)
    if opaque_fallback:
        page = page.replace(
            "const transparency=SceneTransparency.create(gl)",
            "gl.getExtension=(name)=>name==='OES_texture_half_float'?null:WebGLRenderingContext.prototype.getExtension.call(gl,name);const transparency=SceneTransparency.create(gl)",
        )
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try {
  showGround=showFloor=showDepths=showStrikes=false;
  const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);gl.readPixels(0,0,canvas.width,canvas.height,gl.RGBA,gl.UNSIGNED_BYTE,data);return data;};
  const first=pixels();meshes.reverse();const reversed=pixels();
  let difference=0,painted=0;
  for(let i=0;i<first.length;i+=4){if(first[i]>40||first[i+2]>60)painted++;for(let k=0;k<3;k++)difference=Math.max(difference,Math.abs(first[i+k]-reversed[i+k]));}
  if(painted<100)throw Error('Blank render');
  if(difference>2)throw Error('Shell order changes pixel colour by '+difference);
  if(typeof transparency!=='undefined'&&transparency.supported!==EXPECTED_SUPPORTED)throw Error('Unexpected transparency capability');
  if(typeof bodyAlpha!=='undefined'){
   bodyAlpha=1;const a=pixels();meshes.reverse();const b=pixels();
   if(a.some((v,i)=>Math.abs(v-b[i])>2))throw Error('Opaque depth changes with draw order');
   if(!a.some((v,i)=>Math.abs(v-first[i])>20)&&transparency.supported)throw Error('Opacity control did not change the result');
   bodyAlpha=.4;canvas.style.width='640px';canvas.style.height='480px';pixels();
  }
  if(gl.getError()!==0)throw Error('WebGL error');
  result.passed=true;
 }catch(e){result.error=String(e);}
 const out=document.createElement('pre');out.id='compositing-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""
    page = page.replace(
        "window.addEventListener('resize',draw);draw();",
        checks.replace("EXPECTED_SUPPORTED", str(not opaque_fallback).lower())
        + "window.addEventListener('resize',draw);draw();",
    )
    path = tmp_path / "compositing.html"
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
            "--window-size=900,700",
            "--virtual-time-budget=3000",
            "--dump-dom",
            path.as_uri(),
        ],
        capture_output=True,
        timeout=50,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    match = re.search(
        r'<pre id="compositing-result">(.*?)</pre>', result.stdout.decode("utf8", errors="replace")
    )
    assert match, result.stderr.decode("utf8", errors="replace")[-2000:]
    report = json.loads(html.unescape(match.group(1)))
    assert report == {"passed": True}, report


@pytest.mark.parametrize("check", ["compositing", "picking"])
def test_browser_checks_honor_configured_executable(tmp_path, monkeypatch, check):
    configured = tmp_path / "configured-chrome"
    configured.touch()
    default = tmp_path / "default-chromium"
    default.touch()
    monkeypatch.setenv("CHROME_BIN", str(configured))
    monkeypatch.setattr(shutil, "which", lambda _: str(default))
    commands = []

    class BrowserSelected(Exception):
        pass

    def capture(command, **kwargs):
        commands.append(command)
        raise BrowserSelected

    monkeypatch.setattr(subprocess, "run", capture)
    with pytest.raises(BrowserSelected):
        if check == "compositing":
            test_transparent_shells_are_order_independent_and_preserve_opaque_depth(tmp_path, False)
        else:
            test_browser_picks_holes_and_bodies_and_respects_hidden_layers_and_drags(tmp_path)
    assert commands[0][0] == str(configured)


def test_browser_picks_holes_and_bodies_and_respects_hidden_layers_and_drags(tmp_path):
    browser = _browser_executable()
    if browser is None:
        if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
            pytest.fail("CI requires Chromium or Edge for WebGL picking tests")
        pytest.skip("A local Chromium browser is needed for WebGL picking")
    scene = _scene()
    attack = '<img src=x onerror="document.body.dataset.injected=1">'
    scene["drillholes"].append(
        {
            "id": "H2",
            "label": "H2",
            "e": -60,
            "n": 0,
            "z": 100,
            "e1": -60,
            "n1": 0,
            "z1": -100,
            "depth_m": 200,
            "kind": "historical",
            "path_basis": "Vertical display assumption",
            "position_basis": "Logged collar; assumed projected CRS",
            "elevation_basis": "DEM collar; surveyed RL and datum unknown",
            "survey_record": "No downhole survey; logged orientation read as grid north",
            "logs": [
                {
                    "key": "cu",
                    "label": "Copper",
                    "unit": "%",
                    "type": "numeric",
                    "intervals": [
                        {"from_m": 10, "to_m": 50, "value": 1, "sample_id": "A"},
                        {"from_m": 50, "to_m": 90, "value": 2, "sample_id": "B"},
                    ],
                }
            ],
        }
    )
    scene["project"] = attack
    scene["scene_notes"] = ["Conditional trajectories: " + attack]
    scene["run_id"] = attack
    scene["bodies"][0]["name"] = attack
    scene["blocks"] = [{"scope": "unused", "title": attack, "facts": attack, "note": attack}]
    scene["surfaces"] = [
        {
            "name": "Observed TMI",
            "extent": [-100, -100, 100, 100],
            "image": _png_data_uri(np.zeros((2, 2, 4), dtype="uint8")),
            "legend": {
                "minimum": -100,
                "maximum": 200,
                "units": "nT",
                "colours": ["#0000ff", "#ff0000"],
                "note": attack,
            },
        }
    ]
    page = render_scene_html(scene)
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const check=(condition,message)=>{if(!condition)throw Error(message);};
 const fire=(name,x,y,kind='PointerEvent')=>canvas.dispatchEvent(new window[kind](name,{bubbles:true,button:0,clientX:x,clientY:y,pointerId:1}));
 // Virtual time can expire before a compositor frame under parallel test load.
 const frames=[];window.requestAnimationFrame=callback=>frames.push(callback);
 const advanceFrame=()=>frames.splice(0).forEach(callback=>callback(performance.now()));
 try{
  check(propMesh.mode===gl.TRIANGLES,'drill renders a smooth tube whose width is a display symbol');
  check(drillLogs.meshes.every(m=>m.mode===gl.TRIANGLES),'coloured depth intervals use the same tube renderer');
  check(!document.body.dataset.injected && !document.querySelector('#hud img'), 'source labels must be text, never executable HTML');
  check(document.querySelector('#hud h1').textContent.includes('<img'), 'source labels remain readable');
  check(document.querySelector('#hud').textContent.includes('Conditional trajectories:'), 'scene qualifications are visible');
  inspector.inspect('hole:'+S.drillholes.findIndex(h=>h.id==='H2'));
  check(panel.textContent.includes('Logged collar; assumed projected CRS'), 'drill picks retain collar authority');
  check(panel.textContent.includes('DEM collar; surveyed RL and datum unknown'), 'drill picks retain vertical authority');
  check(panel.textContent.includes('No downhole survey; logged orientation read as grid north'), 'drill picks retain north and deviation authority');
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
  const legend=document.querySelector('#surface-legend');
  check(legend.textContent.includes('-100 to 200 nT')&&legend.textContent.includes('<img'),'raster legend shows units and safe note');
  const selector=document.querySelector('#drape');selector.value='-1';selector.dispatchEvent(new Event('change'));
  check(!legend.textContent,'hiding a drape clears its colour scale');
  selector.value='0';selector.dispatchEvent(new Event('change'));
  check(legend.textContent.includes('nT'),'switching restores its colour scale');
  const point=project(0,0,50),p=project(65,55,0);
  check(inspector.pick(point.x,point.y)?.key==='hole:0','hole GPU selection');
  check(inspector.pick(p.x,p.y)?.key==='body:0','body GPU selection');
  const label=document.querySelector('#labels [data-inspect="hole:0"]');
  label.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,clientX:point.x,clientY:point.y}));
  advanceFrame();
  const details=document.querySelector('#feature-inspector');
  const sidebar=document.querySelector('#panel'),overview=document.querySelector('#scene-overview');
  check(document.querySelector('#hud').textContent.includes('Granodiorite')&&!document.querySelector('#hud').textContent.includes('Гранодиорит'),'English layer controls');
  check(details.parentElement===sidebar,'reuse existing sidebar');
  check(document.querySelectorAll('#feature-inspector').length===1,'one detail view');
  check(details.hidden,'hovering a label must not show details');
  check(!label.hasAttribute('title'),'no native hover tooltip on a feature');
  fire('pointermove',point.x,point.y);advanceFrame();check(details.hidden,'hovering geometry must not show details');
  fire('pointerdown',point.x,point.y);fire('pointerup',point.x,point.y);fire('click',point.x,point.y,'MouseEvent');
  check(details.dataset.pinned==='true'&&details.textContent.includes('200 m'),'pin drill details');
  check(overview.hidden&&!sidebar.hidden,'details replace overview in sidebar');
  check(!details.querySelector('img'),'attribute text is not executable HTML');
  fire('pointermove',p.x,p.y);advanceFrame();
  check(details.dataset.feature==='hole:0','hover must preserve pinned selection');
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));check(details.hidden&&!overview.hidden,'Escape restores overview');
  label.dispatchEvent(new MouseEvent('click',{bubbles:true}));check(!details.hidden,'label click opens details');
  details.querySelector('button').click();check(details.hidden&&!overview.hidden,'Back restores overview');
  fire('pointerdown',point.x,point.y);fire('pointermove',point.x+25,point.y);fire('pointerup',point.x+25,point.y);fire('click',point.x+25,point.y,'MouseEvent');
  check(details.hidden,'drag does not become a click');
  camera.reset();draw();
  fire('pointerdown',p.x,p.y);fire('pointerup',p.x,p.y);fire('click',p.x,p.y,'MouseEvent');
  check(details.dataset.feature==='body:0'&&details.textContent.includes('12.5 mV/V'),'body click and units');
  visible[0]=false;draw();check(details.hidden,'hidden selection clears');
  check(inspector.pick(p.x,p.y)===null,'hidden body is not pickable');
  showHoles=false;draw();check(inspector.pick(point.x,point.y)===null,'hidden hole is not pickable');
  visible[0]=true;showHoles=true;vexag=3;camera.zoom(-200);camera.rotate(20,0,canvas.clientHeight);draw();
  const changed=project(0,0,10);check(inspector.pick(changed.x,changed.y)?.key==='hole:0','camera and exaggeration refresh picking');
  draw();check(gl.getError()===0,'GL state restored after picking');
  geoVisible[0]=true;draw();inspector.inspect('geology:0');
  check(details.querySelector('h2').textContent==='Granodiorite','English geology details');
  vexag=1;window.dispatchEvent(new KeyboardEvent('keydown',{key:'r'}));
  const dragView=(dx,dy,button=0)=>{
   const event=(name,x,y,kind)=>canvas.dispatchEvent(new window[kind](name,{bubbles:true,button,buttons:button===2?2:1,clientX:x,clientY:y,pointerId:1}));
   event('pointerdown',500,400,'PointerEvent');event('mousedown',500,400,'MouseEvent');
   event('pointermove',500+dx,400+dy,'PointerEvent');event('mousemove',500+dx,400+dy,'MouseEvent');
   event('pointerup',500+dx,400+dy,'PointerEvent');event('mouseup',500+dx,400+dy,'MouseEvent');
  };
  dragView(0,200);const firstTilt=project(0,0,100);
  dragView(0,200);const secondTilt=project(0,0,100);
  check(Math.hypot(firstTilt.x-secondTilt.x,firstTilt.y-secondTilt.y)<.001,'orbit tilt stop must keep the horizon stable');
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'r'}));
  const panBefore=project(0,0,0);dragView(120,-30,2);const panAfter=project(0,0,0);
  check(panAfter.x>panBefore.x&&panAfter.y<panBefore.y,'right-drag pans in the pointer direction');
  const stopped=project(0,0,0);fire('pointermove',700,500);const afterRelease=project(0,0,0);
  check(Math.hypot(stopped.x-afterRelease.x,stopped.y-afterRelease.y)<.001,'releasing a drag must stop navigation');
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'r'}));
  const reset=project(0,0,0);check(Math.hypot(reset.x-panBefore.x,reset.y-panBefore.y)<.001,'reset restores the original view');
  fire('pointerdown',500,400);canvas.dispatchEvent(new PointerEvent('pointercancel',{bubbles:true,pointerId:1}));
  fire('pointermove',700,500);const cancelled=project(0,0,0);
  check(Math.hypot(reset.x-cancelled.x,reset.y-cancelled.y)<.001,'cancelled drags must stop navigation');
  const logControl=document.querySelector('#drill-log-channel'),logLegend=document.querySelector('#drill-log-legend');
  check(logControl.value==='cu'&&logLegend.textContent.includes('0 to 100 %'),'percentage interval scale and units');
  const intervalPoint=project(-60,0,25),gapPoint=project(-60,0,-30);
  check(inspector.pick(intervalPoint.x,intervalPoint.y)?.key==='interval:1','pick actual lower assay interval: '+inspector.pick(intervalPoint.x,intervalPoint.y)?.key+' point '+JSON.stringify(intervalPoint));
  inspector.inspect('interval:1');check(details.textContent.includes('50–90 m')&&details.textContent.includes('2 %'),'interval result in sidebar');
  check(inspector.pick(gapPoint.x,gapPoint.y)?.key==='hole:1','unsampled gap remains base hole');
  logControl.value='';logControl.dispatchEvent(new Event('change'));
  check(details.hidden&&inspector.pick(intervalPoint.x,intervalPoint.y)?.key==='hole:1','changing channel clears stale interval selection');
  logControl.value='cu';logControl.dispatchEvent(new Event('change'));
  check(inspector.pick(intervalPoint.x,intervalPoint.y)?.key==='interval:1','reselect restores picking');
  showHoles=false;draw();check(!inspector.pick(intervalPoint.x,intervalPoint.y)?.key.startsWith('interval:'),'hidden intervals cannot be selected');
  showHoles=true;draw();check(gl.getError()===0,'interval rendering preserves GL state');
  result.passed=true;
 }catch(error){result.error=String(error);}
 const output=document.createElement('pre');output.id='inspection-result';output.textContent=JSON.stringify(result);document.body.append(output);
},100));
"""
    page = page.replace(
        "window.addEventListener('resize',draw);draw();",
        checks + "window.addEventListener('resize',draw);draw();",
    )
    path = tmp_path / "inspection.html"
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
        r'<pre id="inspection-result">(.*?)</pre>', result.stdout.decode("utf8", errors="replace")
    )
    assert match, result.stderr.decode("utf8", errors="replace")[-2000:]
    report = json.loads(html.unescape(match.group(1)))
    assert report == {"passed": True}, report


def test_browser_world_origin_preserves_local_gpu_positions_and_picking(tmp_path):
    from mining_pipeline.products.scientific_scene import encode_display_surface

    browser = _browser_executable()
    if browser is None:
        if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
            pytest.fail("CI requires Chromium for scene coordinate precision checks")
        pytest.skip("Chromium is required for scene coordinate precision checks")
    scene = _scene()
    shift = np.array([450000.12, 5100000.24, 100.12])
    scene["origin"] = shift.tolist()
    for key in scene["bounds"]:
        scene["bounds"][key] += shift[0 if key[0] == "e" else 1 if key[0] == "n" else 2]
    scene["surface_elevation_m"] += shift[2]
    for record in scene["bodies"] + scene["geology"]:
        points = np.frombuffer(base64.b64decode(record["vertices"]), dtype="<f4").reshape(-1, 3)
        faces = np.frombuffer(base64.b64decode(record["faces"]), dtype="<u4").reshape(-1, 3)
        record.update(encode_display_surface(points + shift, faces))
    for hole in scene["drillholes"]:
        for key, axis in (("e", 0), ("n", 1), ("z", 2), ("e1", 0), ("n1", 1), ("z1", 2)):
            hole[key] += shift[axis]
    page = render_scene_html(scene)
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};try{
  const precise=localPositions([O[0]+.01,O[1]+.02,O[2]+.03]);
  if(Math.max(...Array.from(precise,(x,i)=>Math.abs(x-[.01,.02,.03][i])))>1e-7)throw Error('World coordinates rounded before subtracting origin');
  draw();if(Array.from(gl.getUniform(prog,U.org)).some(x=>x!==0))throw Error('GPU origin must be local zero');
  const p=project(O[0]+65,O[1]+55,O[2]);
  if(inspector.pick(p.x,p.y)?.key!=='body:0')throw Error('Large-world body picking failed');
  const h=project(O[0],O[1],O[2]+50);
  if(inspector.pick(h.x,h.y)?.key!=='hole:0')throw Error('Large-world hole picking failed');
  if(gl.getError()!==0)throw Error('WebGL error');result.passed=true;
 }catch(error){result.error=String(error);}
 const out=document.createElement('pre');out.id='precision-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""
    page = page.replace(
        "window.addEventListener('resize',draw);draw();",
        checks + "window.addEventListener('resize',draw);draw();",
    )
    path = tmp_path / "precision.html"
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
            "--window-size=900,700",
            "--virtual-time-budget=3000",
            "--dump-dom",
            path.as_uri(),
        ],
        capture_output=True,
        timeout=50,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    match = re.search(
        r'<pre id="precision-result">(.*?)</pre>', result.stdout.decode("utf8", errors="replace")
    )
    assert match, result.stderr.decode("utf8", errors="replace")[-2000:]
    assert json.loads(html.unescape(match.group(1))) == {"passed": True}


@pytest.mark.parametrize("drape_extent", [[0, 0, 383, 383], [0.2, 0.4, 382.7, 382.8]])
def test_browser_drape_triangles_do_not_span_unsupported_terrain(tmp_path, drape_extent):
    node = shutil.which("node")
    if node is None:
        if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
            pytest.fail("CI requires Node for terrain geometry tests")
        pytest.skip("Node is required to execute the browser terrain mesh")
    scene = _scene()
    count = 384
    unsupported = np.zeros((count, count), dtype=bool)
    unsupported[6, 6] = True
    scene["terrain"] = {
        "nx": count,
        "ny": count,
        "extent": [0, 0, 383, 383],
        "z": base64.b64encode(np.full(count * count, 100, dtype="<f4").tobytes()).decode(),
        "display_fallback": unsupported.ravel().tolist(),
        "observed_valid": (~unsupported).ravel().tolist(),
        "derived_interpolated": [False] * (count * count),
        "min": 100,
        "max": 100,
    }
    scene["surfaces"] = [{"name": "terrain test", "extent": drape_extent, "image": "test"}]
    page = render_scene_html(scene)
    start, end = page.index("const TER="), page.index("let surfaceIndex=")
    checks = r"""
const assert=require('node:assert/strict');
const mesh=surfaces[0];assert.ok(mesh.ib.length>0,'All terrain geometry was removed');
const crosses=(a,b,p)=>(b[0]-a[0])*(p[1]-a[1])-(b[1]-a[1])*(p[0]-a[0]);
for(let i=0;i<mesh.ib.length;i+=3){
 const vertices=Array.from(mesh.ib.slice(i,i+3),k=>Array.from(mesh.vb.slice(3*k,3*k+2)));
 const signs=vertices.map((v,k)=>crosses(v,vertices[(k+1)%3],[6,6]));
 assert.ok(!(signs.every(x=>x>=0)||signs.every(x=>x<=0)),
  `Rendered triangle crosses unsupported terrain at 6,6: ${JSON.stringify(vertices)}`);
}
"""
    prefix = (
        "const S="
        + json.dumps(scene)
        + ";const SZ=0;const gl={ELEMENT_ARRAY_BUFFER:1,createTexture:()=>({})};"
        "class Image{};const buf=x=>x,positionBuffer=x=>x;"
        "function b64f(s){const b=Buffer.from(s,'base64');return new Float32Array(b.buffer,b.byteOffset,b.length/4);}"
    )
    script = tmp_path / "terrain.js"
    script.write_text(prefix + page[start:end] + checks, encoding="utf8")
    result = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_browser_pending_calibration_reports_raw_threshold_and_intended_physical_unit(tmp_path):
    node = shutil.which("node")
    if node is None:
        if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
            pytest.fail("CI requires Node for scene quantity details")
        pytest.skip("Node is required for scene quantity details")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/scene_inspection.js"
    checks = r"""
const assert=require('node:assert/strict');
for(const sourceUnit of ['raw_code',null]){
 const details=SceneInspection.bodyDetails({quantity:'susceptibility',level:107,unit:'SI',
  calibration_state:'pending',quantity_calibration:{unit:'SI',source_unit:sourceUnit,
   calibration_scale:.5,calibration_offset:100,calibration_applied:false}},32646);
 const rows=Object.fromEntries(details.rows);
 assert.equal(rows.Threshold,`107 ${sourceUnit||'unit unknown'}`);
 assert.equal(rows['Intended physical unit'],'SI');
 assert.ok(rows.Calibration.toLowerCase().includes('pending'));
 assert.ok(rows.Calibration.includes('0.5')&&rows.Calibration.includes('100'));
}
"""
    script = tmp_path / "calibration.js"
    script.write_text(source.read_text(encoding="utf8") + checks, encoding="utf8")
    result = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
