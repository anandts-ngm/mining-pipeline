"""Scene details preserve missing measurements and select the rendered geometry."""

import base64
import html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.magnetics.bodies import render_scene_html


def test_inspection_distinguishes_recorded_values_from_display_assumptions(tmp_path):
    node = shutil.which("node")
    if node is None:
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


def test_browser_picks_holes_and_bodies_and_respects_hidden_layers_and_drags(tmp_path):
    browser = next(
        (
            path
            for path in [
                shutil.which("chromium"),
                shutil.which("google-chrome"),
                "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
            ]
            if path and Path(path).is_file()
        ),
        None,
    )
    if browser is None:
        pytest.skip("A local Chromium browser is needed for WebGL picking")
    page = render_scene_html(_scene())
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const check=(condition,message)=>{if(!condition)throw Error(message);};
 const fire=(name,x,y,kind='PointerEvent')=>canvas.dispatchEvent(new window[kind](name,{bubbles:true,button:0,clientX:x,clientY:y,pointerId:1}));
 // Virtual time can expire before a compositor frame under parallel test load.
 const frames=[];window.requestAnimationFrame=callback=>frames.push(callback);
 const advanceFrame=()=>frames.splice(0).forEach(callback=>callback(performance.now()));
 try{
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
  fire('pointerdown',p.x,p.y);fire('pointerup',p.x,p.y);fire('click',p.x,p.y,'MouseEvent');
  check(details.dataset.feature==='body:0'&&details.textContent.includes('12.5 mV/V'),'body click and units');
  visible[0]=false;draw();check(details.hidden,'hidden selection clears');
  check(inspector.pick(p.x,p.y)===null,'hidden body is not pickable');
  showHoles=false;draw();check(inspector.pick(point.x,point.y)===null,'hidden hole is not pickable');
  visible[0]=true;showHoles=true;vexag=3;zoom=.95;yaw=.9;draw();
  const changed=project(0,0,10);check(inspector.pick(changed.x,changed.y)?.key==='hole:0','camera and exaggeration refresh picking');
  draw();check(gl.getError()===0,'GL state restored after picking');
  geoVisible[0]=true;draw();inspector.inspect('geology:0');
  check(details.querySelector('h2').textContent==='Granodiorite','English geology details');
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
