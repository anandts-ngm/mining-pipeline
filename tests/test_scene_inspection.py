"""Scene details preserve missing measurements and select the rendered geometry."""

import base64
import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import compressed_geometry
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import cell_record
from tests.helpers.browser import (
    FIRST_DRAW,
    browser_result,
    require_browser,
    require_node,
    run_node,
    viewer_scripts,
)
from tests.helpers.browser import browser_executable as _browser_executable
from tests.helpers.scenes import _scene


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


def test_the_depth_range_spans_the_scene_and_keeps_its_precision_close_in(tmp_path):
    """The far plane lies just past the scene's farthest corner from the eye, and the near plane
    within a ten thousandth of it or half the eye's distance from the scene's box, never more
    than half the camera's distance: a camera 20 m from a point of a 14 km scene keeps depth
    resolved to centimetres a kilometre away."""

    node = require_node("depth range")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/viewer/scene_camera.js"
    checks = r"""
const assert=require('node:assert/strict');
const corners=[];for(const x of [0,14000])for(const y of [0,7000])for(const z of [-800,500])corners.push([x,y,z]);
const far_corner=Math.hypot(14000-100,7000-100,-800-50);
// Close in: 20 m from the pivot, the eye inside the scene.
let r=SceneCamera.depthRange([100,100,50],corners,20);
assert.ok(Math.abs(r.far-far_corner*1.05)<1e-6);
assert.ok(Math.abs(r.near-r.far*1e-4)<1e-9 && r.near<=10);
// The depth step a 24-bit buffer resolves at a kilometre: decimetres, not metres.
const step=z=>z*z*(r.far-r.near)/(r.far*r.near*2**24);
assert.ok(step(1000)<0.05, String(step(1000)));
// Closer than the near plane's floor, the near plane stays at half the distance.
r=SceneCamera.depthRange([100,100,50],corners,0.2);assert.ok(Math.abs(r.near-0.1)<1e-12);
// Far out the far plane follows the eye and nothing is cut off, and the near plane goes out to
// half the eye's height above the box, the nearest anything drawn can be.
r=SceneCamera.depthRange([7000,3500,90000],corners,90000);
assert.ok(r.far>=Math.hypot(7000,3500,90800)*1.0499 && r.near===(90000-500)/2);
// A box with no finite corner still gives a usable range.
r=SceneCamera.depthRange([0,0,0],[[NaN,0,0]],5);assert.ok(r.far>=10 && r.near>0 && r.near<=2.5);
"""
    run_node(
        node, tmp_path, source.read_text(encoding="utf8") + checks, name="depth.cjs", timeout=20
    )


def test_camera_restores_horizon_stable_orbit_and_legacy_limits(tmp_path):
    node = require_node("camera restores horizon stable orbit and legacy limits")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/viewer/scene_camera.js"
    checks = r"""
const assert=require('node:assert/strict');
const camera=SceneCamera.create(100), initial=camera.view();
const close=(a,b,tolerance=1e-9)=>a.forEach((value,i)=>assert.ok(Math.abs(value-b[i])<tolerance,`${value} != ${b[i]}`));
camera.rotate(2*Math.PI/0.01,0,800);close(camera.view(),initial);
camera.reset();camera.rotate(0,800,800);const upper=camera.view();assert.equal(camera.pitch,1.5707,'the tilt stops at level');
camera.rotate(0,800,800);close(camera.view(),upper);
camera.rotate(0,-1600,800);const lower=camera.view();assert.equal(camera.pitch,0,'the tilt stops at straight down, never past it');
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
camera.reset();camera.zoom(-18000);close([camera.distance],[100*1e-5]);
camera.reset();camera.zoom(18000);close([camera.distance],[100*1e4]);
assert.ok(camera.view().every(Number.isFinite));
camera.reset();close(camera.view(),initial);
"""
    run_node(
        node, tmp_path, source.read_text(encoding="utf8") + checks, name="camera.cjs", timeout=20
    )


def test_zoom_closes_in_on_the_point_under_the_cursor_and_brings_the_pivot_with_it(tmp_path):
    node = require_node("zoom closes in on the point under the cursor")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/viewer/scene_camera.js"
    checks = r"""
const assert=require('node:assert/strict');
const close=(a,b,tolerance=1e-6)=>a.forEach((value,i)=>assert.ok(Math.abs(value-b[i])<tolerance,`${value} != ${b[i]}`));
const camera=SceneCamera.create(100);camera.rotate(40,25);
const transform=(m,p)=>[0,1,2].map(i=>m[i]*p[0]+m[4+i]*p[1]+m[8+i]*p[2]+m[12+i]);
const ndc=(p,aspect=1)=>{const [x,y,z]=transform(camera.view(),p),f=1/Math.tan(camera.fov/2);return [x*f/aspect/-z,y*f/-z];};
const anchor=[30,-20,5],before=ndc(anchor),startDistance=camera.distance;
const eye=()=>{const m=camera.view();return camera.target.map((v,i)=>v+[m[2],m[6],m[10]][i]*camera.distance);};
const gap=()=>Math.hypot(...eye().map((v,i)=>v-anchor[i]));
// Far from the anchor each step closes a share of the gap and keeps the anchor on its pixel.
for(let i=0;i<20;i++){camera.zoom(-100,0,800,anchor);close(ndc(anchor),before);}
const near=camera.distance;assert.ok(near<startDistance*0.2);
for(let i=0;i<20;i++){camera.zoom(100,0,800,anchor);close(ndc(anchor),before);}
close([camera.distance],[startDistance],1e-6*startDistance);
// Close in, a step never moves less than the least step (2e-4 of the span of 100 per 100
// pixels): the wheel does not stall in front of the surface, it carries on through it.
let previous=gap();
for(let i=0;i<200&&gap()>0.05;i++){camera.zoom(-100,0,800,anchor);const now=gap();assert.ok(previous-now>=0.02-1e-9,`${previous-now}`);previous=now;close(ndc(anchor),before,1e-6);}
const flying=camera.distance;
for(let i=0;i<10;i++)camera.zoom(-100,0,800,anchor);
// Past the anchor the camera flies straight on, its distance to the pivot unchanged.
const m=camera.view(),back=[m[2],m[6],m[10]];
assert.ok(anchor.map((v,i)=>v-eye()[i]).reduce((sum,v,i)=>sum-v*back[i],0)<0,'the anchor is behind');
close([camera.distance],[flying],1e-9);
// The pivot plane under the screen centre is the pivot; elsewhere it projects back to its pixel.
camera.reset();camera.rotate(-70,40);
close(camera.pointAt(0,0,1.5),camera.target,1e-9);
close(ndc(camera.pointAt(0.5,-0.25,1.5),1.5),[0.5,-0.25],1e-9);
assert.equal(camera.pointAt(NaN,0,1),null);
// Without an anchor the zoom keeps the pivot, as before.
const pivot=camera.target;camera.zoom(-300);assert.deepEqual(camera.target,pivot);
"""
    run_node(
        node, tmp_path, source.read_text(encoding="utf8") + checks, name="zoom.cjs", timeout=20
    )


def test_a_wheel_gesture_finds_the_point_under_the_cursor_once(tmp_path):
    node = require_node("a wheel gesture finds the point under the cursor once")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/viewer/scene_camera.js"
    checks = r"""
const assert=require('node:assert/strict');
global.window=new EventTarget();
const canvas=new EventTarget(),labels=new EventTarget();
canvas.style={};labels.style={};canvas.clientHeight=800;canvas.hasPointerCapture=()=>false;
canvas.getBoundingClientRect=()=>({left:0,top:0,width:1200,height:800});
const camera=SceneCamera.create(100);let asked=0,drawn=[30,-20,5];
SceneCamera.install(camera,canvas,labels,()=>{},(x,y)=>{asked++;return drawn;});
const wheel=(x,y,time,deltaY=-100)=>{const e=new Event('wheel',{cancelable:true});
 Object.assign(e,{deltaY,deltaMode:0,clientX:x,clientY:y});Object.defineProperty(e,'timeStamp',{value:time});
 canvas.dispatchEvent(e);assert.ok(e.defaultPrevented);};
wheel(300,200,1000);wheel(301,201,1050);wheel(300,200,1100);
assert.equal(asked,1,'one gesture, one pick');
wheel(300,200,1700);assert.equal(asked,2,'a pause starts a new gesture');
wheel(500,200,1750);assert.equal(asked,3,'moving the cursor starts a new gesture');
// Over empty space the wheel zooms about the pivot plane under the cursor.
drawn=null;camera.reset();const pivot=camera.target;
wheel(600,400,3000);assert.deepEqual(camera.target,pivot,'the centre pixel keeps the pivot');
wheel(100,100,4000);assert.notDeepEqual(camera.target,pivot,'an off-centre pixel moves it');
assert.ok(camera.view().every(Number.isFinite));
"""
    run_node(
        node, tmp_path, source.read_text(encoding="utf8") + checks, name="wheel.cjs", timeout=20
    )


def test_camera_primary_drag_rotates_and_secondary_drag_pans(tmp_path):
    node = require_node("camera primary drag rotates and secondary drag pans")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/viewer/scene_camera.js"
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
    run_node(
        node,
        tmp_path,
        source.read_text(encoding="utf8") + checks,
        name="camera_controls.cjs",
        timeout=20,
    )


def test_inspection_distinguishes_recorded_values_from_display_assumptions(tmp_path):
    node = require_node("inspection distinguishes recorded values from display assumptions")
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
assert.equal(planned.subtitle,'Proposed · Planned drill hole');
const section=(details,title)=>Object.fromEntries(details.sections.find(s=>s.title===title).rows);
const body=SceneInspection.bodyDetails({name:'IP',quantity:'chargeability',level:12.125,unit:'mV/V',doi_constrained_fraction:0,volume_m3:NaN},32649);
assert.equal(Object.fromEntries(body.rows)['Threshold'],'12.125 mV/V');
assert.equal(section(body,'Model and fit')['DOI coverage'],'0 %');
assert.ok(!Object.hasOwn(Object.fromEntries(body.rows),'Volume'));
assert.equal(section(SceneInspection.bodyDetails({name:'MVI'},32649),'Model and fit')['DOI coverage'],'Unknown');
assert.deepEqual(SceneInspection.vertexBounds(new Float32Array([-10,40,8,20,-8,100])),[-10,-8,8,20,40,100]);
assert.equal(SceneInspection.vertexBounds(new Float32Array([NaN,2,3])),null);
assert.equal(section(SceneInspection.bodyDetails({name:'Model'},32649,[-10,-8,8,20,40,100]),'Location').Elevation,'8–100 m');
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
assert.equal(SceneInspection.value(0),'0');
assert.equal(SceneInspection.value(null),'Unknown');
"""
    run_node(
        node,
        tmp_path,
        viewer_scripts("scene_inspection.js") + checks,
        name="details.cjs",
        timeout=20,
    )


def test_a_proposed_hole_names_its_tier_and_a_proposed_trench_how_it_is_dug(tmp_path):
    node = require_node("a proposed hole names its tier and a proposed trench how it is dug")
    checks = r"""
const assert=require('node:assert/strict');
const proposal=tier=>({drill_run:'run',value_run:null,design_id:'NM01-0003',region_id:'NM01',candidate:'programme',tier,rank:2,drawn:3,rank_basis:'programme',best:false,hole_class:null,hit_fraction:0.2,deviated_hit_fraction:0.18,expected_target_m:4,intervals:[]});
const hole=tier=>SceneInspection.drillDetails({id:'NTDH-NM01',kind:'proposed',e:1,n:2,z:3,depth_m:200,azimuth_deg:40,dip_deg:-60,proposal:proposal(tier)},32647);
const near=hole('near miss'),rows=Object.fromEntries(near.rows);
assert.equal(rows.Tier,'Near-miss hole: not a target');
assert.equal(near.subtitle,'Proposed drill hole: not a target');
assert.equal(Object.fromEntries(near.sections.find(s=>s.title==='Runs').rows)['Ground tested'],'NM01');
const target=hole('target');
assert.equal(Object.fromEntries(target.rows).Tier,'Target hole');
assert.equal(target.subtitle,'Proposed drill hole');
assert.equal(Object.fromEntries(hole(undefined).rows).Tier,'Target hole');
assert.equal(Object.fromEntries(hole('best exploration').rows).Tier,'Best exploration hole: not a target');
assert.equal(SceneInspection.TIER_TAGS['near miss'],'near miss, not a target');
// A hole its hole-value run values gives its class, cost and base rate of record, its rank
// among the candidates and its class and values at each base rate, as Altan Jim's AJDH-DB01:
// not worth drilling at the low base rate, an exploration hole worth USD 16.7 M at the high.
const valued={...proposal('deposit body'),value_run:'values',hole_class:'not worth drilling',hole_value_rank:295,candidates:356,value_of_information_usd:0,
 value_of_information_se_usd:0,hole_cost_usd:25386,net_value_of_information_usd:-25386,base_rate:'low',
 at_base_rates:[{rate:'low',class:'not worth drilling',value_of_information_usd:0,net_value_of_information_usd:-25386},
  {rate:'high',class:'exploration',value_of_information_usd:16691921,net_value_of_information_usd:16666535}]};
const valuedHole=()=>SceneInspection.drillDetails({id:'AJDH-DB01',kind:'proposed',e:1,n:2,z:3,depth_m:200,azimuth_deg:40,dip_deg:-60,proposal:valued},32648);
const worth=valuedHole(),worthRows=Object.fromEntries(worth.rows);
assert.equal(worthRows.Class,'Not worth drilling');
assert.equal(worthRows.Cost,'USD 25,386');
assert.equal(worthRows['Valued at'],'The low published base rate');
assert.equal(Object.fromEntries(worth.sections.find(s=>s.title==='Runs').rows)['Hole-value rank'],'295 of 356 candidates');
assert.deepEqual(worth.sections.find(s=>s.title==='At each base rate').table.records,[
 {rate:'The low published base rate',kind:'Not worth drilling',value:'USD 0',net:'USD -25,386'},
 {rate:'The high published base rate',kind:'Exploration hole',value:'USD 16,691,921',net:'USD 16,666,535'}]);
// A hole whose run values none of the designs drawn says so, with no rank and no number missing.
const unvalued=SceneInspection.drillDetails({id:'NTDH-NM01',kind:'proposed',e:1,n:2,z:3,depth_m:200,azimuth_deg:40,dip_deg:-60,proposal:{...proposal('near miss'),value_run:'values'}},32647);
assert.equal(Object.fromEntries(unvalued.rows).Class,'Not valued by its hole-value run');
assert.ok(!Object.hasOwn(Object.fromEntries(unvalued.sections.find(s=>s.title==='Runs').rows),'Hole-value rank'));
SceneI18n.set('mn');
for(const record of valuedHole().sections.find(s=>s.title==='At each base rate').table.records)
 for(const text of Object.values(record))assert.ok(!/[A-Za-z]{3,}/.test(text.replace(/USD/g,'')),'left in English: '+text);
for(const label of ['At each base rate','Base rate','Not worth drilling','Not valued by its hole-value run'])assert.notEqual(SceneI18n.t(label),label);
SceneI18n.set('en');
const trench={id:'NTTR-NM01',run:'run',drawn:2,design_id:'NM01-TR01',region_id:'NM01',ground_kind:'near miss',programme_rank:1,
 length_m:96.2,azimuth_deg:44.6,strike_deg:134.4,strike_source:'measured attitudes',angle_to_strike_deg:89.8,trench_m:60,stepped_m:12,pits:3,undug_m:8,shortened_m:5,
 volume_m3:723.4,samples:61,cost_usd:null,information_gain_nats:0.0812,information_gain_se_nats:0.004,expected_target_m:6.1,target_m_p10:0,target_m_p90:25,
 crossing_fraction:0.23,slope_max_deg:33,families:[],persistence_max_in_reach:0.23};
const details=SceneInspection.featureDetails({name:'Proposed trenches'},{pts:[[0,0],[1,1]],proposed_trench:trench},32647);
const own=Object.fromEntries(details.rows);
assert.equal(details.title,'NTTR-NM01');
assert.equal(details.subtitle,'Proposed trench: not a target');
assert.equal(own.Tests,'Near miss NM01: not a target');
assert.equal(own.Rank,'1 of 2, by what it would settle');
assert.equal(own.Strike,'134° (the measured attitudes)');
assert.equal(own['Dug as'],'48 m trench; 12 m stepped trench; 3 pits; 8 m too steep to dig; shortened 5 m at its ends');
assert.equal(own['Volume to dig'],'723 m³');
assert.equal(own['Channel samples'],'61');
assert.equal(own.Cost,'No cost declared');
assert.equal(own.Information,'0.081 ± 0.004 nats about the competing interpretations');
assert.equal(own['Expected target'],'6.1 m, P10–P90 0–25 m');
const shared=SceneInspection.featureDetails({name:'Proposed trenches'},{proposed_trench:{...trench,ground_kind:'shared anomaly',region_id:'SA01',families:['IP sections','soil anomalies'],cost_usd:4120}},32647);
assert.equal(Object.fromEntries(shared.rows).Tests,'Shared surface anomaly SA01: not a target');
assert.equal(Object.fromEntries(shared.rows)['Evidence agreeing'],'IP sections; Soil anomalies');
assert.equal(Object.fromEntries(shared.rows).Cost,'USD 4,120');
const old=SceneInspection.featureDetails({name:'Proposed trenches'},{proposed_trench:{...trench,ground_kind:'target',trench_m:null,strike_deg:null}},32647);
assert.equal(old.subtitle,'Proposed trench');
assert.ok(!Object.hasOwn(Object.fromEntries(old.rows),'Dug as'));
// A trench the view cuts into the ground: planned, not dug, at its design's dimensions; a page
// written before its dimensions were recorded says only that it is planned.
assert.equal(Object.fromEntries(old.rows).Status,'Planned, not dug');
assert.ok(!Object.hasOwn(Object.fromEntries(old.rows),'Pits'));
const cut=Object.fromEntries(SceneInspection.proposedTrenchDetails({...trench,depth_m:3,floor_width_m:1,top_width_m:7,wall_slope_h_per_v:1,pit_width_m:1,pit_depth_m:1.5,source:'the run\'s trench settings'}).rows);
assert.equal(cut.Status,'Planned, not dug');
assert.equal(cut['Trench and stepped trench'],'3 m deep, 1 m wide at the floor and 7 m at the ground');
assert.equal(cut.Pits,'1 m square, 1.5 m deep');
assert.equal(cut['Dimensions from'],'the run\'s trench settings');
// A body's label: its rank, its leading model's short name, and that model's weighted support ratio against
// barren ground as the packages print it with its band of evidence, whatever its run ranks first
// (the consistency audit of 7 December 2026, F02); a page from before 30 November 2026 records
// barren ground first as a band, which the label does not name. The weights and barren ground
// first are in its details and on its hover.
const lead={rank:1,model:'porphyry_mo',label:'Porphyry Mo',barren:false,support_ratio_vs_barren:1.27,factor_text:'1.3',relative_weight:0.31};
const body={run:'r',target:'r IP3D-04',body:'IP3D-04',area:'Altan Jim',rank:3,ranked:9,method:'electrical',model:'m',level:1,unit:'mV/V',level_basis:'P90',cells:1,cell_m:25,volume_m3:1,depth_from_m:0,depth_to_m:1,leading:lead,top:lead,barren_weight:0.68,models:[lead]};
assert.equal(SceneInspection.depositLabel({...body,rank:1,barren_weight:0.2,leading:{...lead,support_ratio_vs_barren:2.04,factor_text:'2'},evidence:'weak',glow:'weak',barren_first:false}),'#1 Porphyry Mo · SR 2 (weak)');
assert.equal(SceneInspection.depositLabel({...body,rank:1,barren_weight:0.2,leading:{...lead,support_ratio_vs_barren:4.7,factor_text:'4.7'},evidence:'positive',glow:'positive',barren_first:false}),'#1 Porphyry Mo · SR 4.7 (positive)');
assert.equal(SceneInspection.depositLabel({...body,leading:{...lead,support_ratio_vs_barren:1234.5,factor_text:'1,234'},evidence:'very strong',glow:'very strong',barren_first:false}),'#3 Porphyry Mo · SR 1,234 (very strong)');
// The short name its scene carries (model_names.short_label) names the model.
assert.equal(SceneInspection.depositLabel({...body,leading:{...lead,model:'polymetallic_vein',label:'Polymetallic Ag-Pb-Zn(-Cu) vein or replacement',short_label:'Ag-Pb-Zn vein'},glow:'weak',barren_first:false}),'#3 Ag-Pb-Zn vein · SR 1.3 (weak)');
assert.equal(SceneInspection.depositLabel({...body,evidence:'barren',glow:'weak',barren_first:true}),'#3 Porphyry Mo · SR 1.3 (weak)');
assert.equal(SceneInspection.depositLabel({...body,leading:{...lead,support_ratio_vs_barren:47,factor_text:'47'},evidence:'strong',glow:'strong',barren_first:true}),'#3 Porphyry Mo · SR 47 (strong)');
assert.equal(SceneInspection.depositLabel({...body,evidence:'barren'}),'#3 Porphyry Mo · SR 1.3');
assert.equal(SceneInspection.depositLabel({...body,leading:{...lead,factor_text:''},glow:'weak'}),'#3 Porphyry Mo · SR 1.3 (weak)');
assert.equal(SceneInspection.depositLabel({...body,leading:null,top:null,models:[],glow:'weak'}),'#3 no deposit model ranked');
assert.equal(SceneInspection.shellName({name:'b',deposit:{...body,evidence:'barren',barren_first:true}}),'#3 IP3D-04 · Porphyry Mo · weight 0.31 · barren ground first, weight 0.68');
// A magnetic body is called by its number in its model and the model's scope in words
// (target_table.magnetic_body_words), on its hover, its details' title and its search entry; its
// details keep its id. A page written before its name was recorded calls it by its id.
const magnetic={...body,body:'GAltan_Jim-SCALAR-09',name:'magnetic body 09 of the Altan Jim ground survey',method:'magnetic'};
assert.equal(SceneInspection.bodyName(magnetic),'magnetic body 09 of the Altan Jim ground survey');
assert.equal(SceneInspection.bodyName({...magnetic,name:undefined}),'GAltan_Jim-SCALAR-09');
assert.equal(SceneInspection.shellName({name:'b',deposit:{...magnetic,barren_first:false}}),'#3 magnetic body 09 of the Altan Jim ground survey · Porphyry Mo · weight 0.31');
const card=SceneInspection.bodyDetails({name:'b',deposit:magnetic},32647);
assert.equal(card.title,'magnetic body 09 of the Altan Jim ground survey · Porphyry Mo');
assert.equal(card.id,'GAltan_Jim-SCALAR-09');
assert.equal(Object.fromEntries(card.sections.find(s=>s.title==='Drawn from').rows).Body,'GAltan_Jim-SCALAR-09');
// Bodies of equal evidence share a rank: where two labels would read the same, each carries its
// body's name after its rank, as the layer tree and the details name it; a label no other body's
// repeats stays short.
const tied=[{...magnetic,rank:12,glow:'weak'},{...magnetic,body:'GShar_Aarag-SCALAR-03',name:'magnetic body 03 of the Shar Aarag ground survey',rank:12,glow:'weak'},undefined,{...body,rank:12,glow:'positive'},{...magnetic,rank:13,glow:'weak'}];
const named=SceneInspection.namedDeposits(tied);
assert.deepEqual([...named].sort(),[0,1]);
assert.equal(SceneInspection.depositLabel(tied[0],named.has(0)),'#12 magnetic body 09 of the Altan Jim ground survey · Porphyry Mo · SR 1.3 (weak)');
assert.equal(SceneInspection.depositLabel(tied[1],named.has(1)),'#12 magnetic body 03 of the Shar Aarag ground survey · Porphyry Mo · SR 1.3 (weak)');
assert.equal(SceneInspection.depositLabel(tied[4],named.has(4)),'#13 Porphyry Mo · SR 1.3 (weak)');
assert.equal(SceneInspection.depositLabel({...tied[3],leading:null,top:null,models:[]},true),'#12 IP3D-04 · no deposit model ranked');
// A body outside every detail area is ranked among those bodies alone, so its label says so after
// its rank; an area's body of the same rank and evidence then reads otherwise, and is not named.
const outside={...body,area:null,glow:'weak'};
assert.equal(SceneInspection.depositLabel(outside),'#3 outside the areas · Porphyry Mo · SR 1.3 (weak)');
assert.equal(SceneInspection.depositLabel({...outside,leading:null,top:null,models:[]}),'#3 outside the areas · no deposit model ranked');
assert.equal(SceneInspection.depositLabel({...outside,...magnetic,area:null},true),'#3 outside the areas · magnetic body 09 of the Altan Jim ground survey · Porphyry Mo · SR 1.3 (weak)');
assert.deepEqual([...SceneInspection.namedDeposits([outside,{...body,glow:'weak'}])],[]);
SceneI18n.set('mn');
assert.equal(SceneInspection.depositLabel(outside),'#3 талбайнуудаас гадна · Порфирын Mo · SR 1.3 (сул)');
assert.equal(SceneInspection.depositLabel({...body,leading:{...lead,model:'polymetallic_vein',support_ratio_vs_barren:2.04,factor_text:'2'},rank:20,glow:'weak'}),'#20 Олон металлын судал · SR 2 (сул)');
SceneI18n.configure({translations:{mn:{'Altan Jim':'Алтан Жим'}}});
assert.equal(SceneInspection.bodyName(magnetic),'Алтан Жим явган зураглалын соронзон биет 09');
SceneI18n.configure({});
assert.equal(SceneInspection.bodyName({...magnetic,name:'magnetic body 02 of the flown block B02'}),'агаарын зураглалын B02 блокийн соронзон биет 02');
SceneI18n.set('en');
"""
    run_node(
        node, tmp_path, viewer_scripts("scene_inspection.js") + checks, name="tiers.cjs", timeout=20
    )


def test_a_deposit_body_trench_names_its_body_tier_and_class_in_both_languages(tmp_path):
    """A trench laid across a glowing deposit-hypothesis body says it is not a target, names the
    body as a deposit-body hole's details do, and gives the class and value a hole-value run
    gave it, or that none classed it; switched to Mongolian, every word it shows but its data
    is translated, and the note on proposed trenches has its entry."""

    from mining_pipeline.products.proposed_trenches import PROPOSED_TRENCH_NOTE

    node = require_node("a deposit-body trench names its body, tier and class")
    checks = r"""
const assert=require('node:assert/strict');
const trench={id:'BT1TR-DB03',run:'run',drawn:3,design_id:'DB03-TR01',region_id:'DB03',ground_kind:'deposit body',programme_rank:3,
 length_m:61,azimuth_deg:120,strike_deg:null,strike_source:null,angle_to_strike_deg:null,trench_m:61,stepped_m:0,pits:0,undug_m:0,shortened_m:0,
 volume_m3:732,samples:41,cost_usd:3050,information_gain_nats:0,information_gain_se_nats:0,expected_target_m:0,target_m_p10:0,target_m_p90:0,
 crossing_fraction:0,slope_max_deg:9,families:[],persistence_max_in_reach:0,
 body_id:'IP3D-04',body_target:'bkh-ip-3d-bt-1a-r1 IP3D-04',body_model_label:'Greisen Sn-W',body_support_ratio:22.503,body_band:'strong',
 body_area_rank:1,body_area_ranked:20,body_m:25,body_hole:null,
 trench_class:'exploration trench',value_of_information_usd:41250.4,net_value_of_information_usd:38200.4,value_run:'values',base_rate:'low'};
const details=SceneInspection.proposedTrenchDetails(trench),rows=Object.fromEntries(details.rows);
assert.equal(details.subtitle,'Proposed trench: deposit body, not a target');
assert.equal(rows.Tests,'Deposit body IP3D-04: not a target');
assert.equal(rows.Class,'Exploration trench');
assert.equal(rows['Value of information'],'USD 41,250');
assert.equal(rows['Net value'],'USD 38,200');
assert.equal(rows['Valued at'],'The low published base rate');
const body=Object.fromEntries(details.sections.find(s=>s.title==='Deposit body tested').rows);
assert.equal(body.Body,'IP3D-04');
assert.equal(body['Leading deposit model'],'Greisen Sn-W');
assert.equal(body['Weighted support ratio against barren ground'],'22.5');
assert.equal(body.Rank,"1 of 20 in its area, by its leading deposit model's weighted support ratio against barren ground");
assert.equal(body['Across the body'],'25 m dug or pitted across its own cells');
assert.ok(!Object.hasOwn(body,'Deposit-body hole through it'));
assert.equal(Object.fromEntries(details.sections.find(s=>s.title==='Runs').rows)['Hole-value run'],'values');
// Its class and values at each base rate, as its hole-value run gives them: Altan Jim's
// AJTR-DB01 would change no choice at the low base rate, so is not worth digging at any price,
// and is worth USD 16.7 M at the high, not costed as no trench price is declared.
const AT_RATES=[{rate:'low',class:'not worth digging',value_of_information_usd:0,net_value_of_information_usd:null},
 {rate:'high',class:'not costed',value_of_information_usd:16691921,net_value_of_information_usd:null}];
const rated=SceneInspection.proposedTrenchDetails({...trench,trench_class:'not worth digging',value_of_information_usd:0,net_value_of_information_usd:null,at_base_rates:AT_RATES});
assert.deepEqual(rated.sections.find(s=>s.title==='At each base rate').table.records,[
 {rate:'The low published base rate',kind:'Not worth digging',value:'USD 0',net:'No cost declared'},
 {rate:'The high published base rate',kind:'Not costed: no trench price declared',value:'USD 16,691,921',net:'No cost declared'}]);
assert.ok(!details.sections.some(s=>s.title==='At each base rate'),'a run made before the two base rates gives none');
// Unvalued, it says no hole-value run classed it; drilled too, it names the hole.
const plain=SceneInspection.proposedTrenchDetails({...trench,trench_class:null,value_run:null,body_hole:'BT1DH-DB01'});
assert.equal(Object.fromEntries(plain.rows).Class,'Not classed: no hole-value run');
assert.ok(!Object.hasOwn(Object.fromEntries(plain.rows),'Value of information'));
assert.equal(Object.fromEntries(plain.sections[0].rows)['Deposit-body hole through it'],'BT1DH-DB01');
assert.equal(SceneInspection.TRENCH_CLASSES['not costed'],'Not costed: no trench price declared');
// A trench of any other ground keeps its details as before.
assert.equal(SceneInspection.proposedTrenchDetails({...trench,ground_kind:'near miss',region_id:'NM01'}).sections.length,1);
// In Mongolian only the data stay as recorded.
SceneI18n.set('mn');
const data=new Set(['BT1TR-DB03','DB03-TR01','run','values','IP3D-04','BT1DH-DB01','bkh-ip-3d-bt-1a-r1 IP3D-04','Greisen Sn-W']);
const english=/[A-Za-z]{3,}/;
// The inspector says a details' title, subtitle, section titles and row labels as it draws them;
// the values come already said.
const said=rows=>rows.flatMap(([label,text])=>[SceneI18n.t(label),text]);
const shown=d=>[d.title,SceneI18n.t(d.subtitle),...said(d.rows),...d.sections.flatMap(s=>[SceneI18n.t(s.title),...said(s.rows||[]),
 ...(s.table?[...s.table.columns.map(([,label])=>SceneI18n.t(label)),...s.table.records.flatMap(record=>Object.values(record))]:[])])];
for(const item of [SceneInspection.proposedTrenchDetails(trench),SceneInspection.proposedTrenchDetails({...trench,trench_class:'not worth digging',base_rate:'high'}),
 SceneInspection.proposedTrenchDetails({...trench,at_base_rates:AT_RATES}),
 SceneInspection.proposedTrenchDetails({...trench,trench_class:'not costed'}),SceneInspection.proposedTrenchDetails({...trench,trench_class:null,value_run:null,body_hole:'BT1DH-DB01'})])
 for(const text of shown(item)){const rest=String(text).split(/(BT1TR-DB03|DB03-TR01|bkh-ip-3d-bt-1a-r1 IP3D-04|IP3D-04|BT1DH-DB01|Greisen Sn-W|USD)/).filter(part=>!data.has(part)&&part!=='USD').join(' ');
  assert.ok(!english.test(rest),`left in English: ${text}`);}
assert.notEqual(SceneI18n.t(NOTE),NOTE,'the note on proposed trenches has no Mongolian');
"""
    note = f"const NOTE={json.dumps(PROPOSED_TRENCH_NOTE)};\n"
    run_node(
        node,
        tmp_path,
        viewer_scripts("scene_inspection.js") + note + checks,
        name="body_trench.cjs",
        timeout=20,
    )


def test_a_trench_along_a_ground_s_strike_says_its_place_and_what_it_adds(tmp_path):
    """A ground with a strike may have several trenches along it (the owner's decision of 8
    December 2026): the first names them all in their order along the strike, a further one its
    place, how far along the strike it lies from the first, its rank by what it adds and that
    added information; a further trench along a body's strike is a continuity trench. In
    Mongolian only the data stay as recorded."""

    node = require_node("a trench along a ground's strike says its place")
    checks = r"""
const assert=require('node:assert/strict');
const base={id:'TR-01',run:'run',drawn:3,design_id:'TV01-TR01',region_id:'TV01',ground_kind:'target',programme_rank:1,
 length_m:80,azimuth_deg:90,strike_deg:0,strike_source:'measured attitudes',angle_to_strike_deg:90,trench_m:70,stepped_m:10,pits:2,undug_m:0,shortened_m:0,
 volume_m3:843,samples:62,cost_usd:null,information_gain_nats:0.18,information_gain_se_nats:0.01,expected_target_m:31.25,target_m_p10:0,target_m_p90:60,
 crossing_fraction:0.5,slope_max_deg:6.5,families:[],persistence_max_in_reach:0.6,
 ground_trench:1,along_strike_m:0,added_information_nats:0.18,added_information_se_nats:0.01,ground_trenches:['TR-01-2','TR-01','TR-01-3'],first_trench:'TR-01'};
const further={...base,id:'TR-01-3',design_id:'TV01-TR04',programme_rank:3,ground_trench:3,along_strike_m:50,information_gain_nats:0.15,added_information_nats:0.0921,added_information_se_nats:0.004};
const first=Object.fromEntries(SceneInspection.proposedTrenchDetails(base).rows);
assert.equal(first['Along strike'],'The first of 3 trenches along the strike of TV01: TR-01-2, TR-01, TR-01-3');
assert.equal(first.Rank,'1 of 3, by what it would settle');
assert.ok(!Object.hasOwn(first,'Added information'));
const next=Object.fromEntries(SceneInspection.proposedTrenchDetails(further).rows);
assert.equal(next['Along strike'],'Trench 3 of 3 along the strike of TV01, 50 m from TR-01');
assert.equal(next.Rank,"3 of 3, by what it adds to its ground's trenches chosen before it");
assert.equal(next['Added information'],"0.092 ± 0.004 nats beyond its ground's trenches chosen before it");
// A ground with one trench, or a page written before 8 December 2026, says nothing of a strike's trenches.
const single=Object.fromEntries(SceneInspection.proposedTrenchDetails({...base,ground_trenches:['TR-01']}).rows);
assert.ok(!Object.hasOwn(single,'Along strike'));
const old=Object.fromEntries(SceneInspection.proposedTrenchDetails({...base,ground_trench:undefined,ground_trenches:undefined}).rows);
assert.ok(!Object.hasOwn(old,'Along strike'));
const body={...further,ground_kind:'deposit body',body_id:'IP3D-04',trench_class:'continuity trench',value_run:'values',value_of_information_usd:0,net_value_of_information_usd:-3050};
assert.equal(Object.fromEntries(SceneInspection.proposedTrenchDetails(body).rows).Class,'Continuity trench: its body is valued with its first trench');
SceneI18n.set('mn');
const data=new Set(['TR-01','TR-01-2','TR-01-3','TV01','TV01-TR01','TV01-TR04','run','values','IP3D-04']);
const english=/[A-Za-z]{3,}/;
const said=rows=>rows.flatMap(([label,text])=>[SceneI18n.t(label),text]);
for(const item of [base,further,body]){const d=SceneInspection.proposedTrenchDetails(item);
 for(const text of [SceneI18n.t(d.subtitle),...said(d.rows)]){
  const rest=String(text).split(/(TR-01-2|TR-01-3|TR-01|TV01-TR01|TV01-TR04|TV01|IP3D-04|USD)/).filter(part=>!data.has(part)&&part!=='USD').join(' ');
  assert.ok(!english.test(rest),`left in English: ${text}`);}}
"""
    run_node(
        node, tmp_path, viewer_scripts("scene_inspection.js") + checks, name="along.cjs", timeout=20
    )


def test_feature_details_preserve_nondetects_and_detected_zero(tmp_path):
    node = require_node("feature details preserve nondetects and detected zero")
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
    run_node(
        node,
        tmp_path,
        viewer_scripts("scene_inspection.js") + checks,
        name="nondetects.cjs",
        timeout=20,
    )


def test_inspector_keeps_original_record_locator_hash_and_qualification(tmp_path):
    node = require_node("inspector keeps original record locator hash and qualification")
    checks = r"""
const assert=require('node:assert/strict');
const result=SceneInspection.featureDetails({name:'Geochemistry',role:'observation',scientific_metadata:{decision_use:'diagnostic_only',unit:'ppm'}},{attributes:{cu_ppm:0,source_locator:'sheet:17',source_sha256:'a'.repeat(64),qa_note:'screening only'}},32649);
const section=result.sections.find(item=>item.title==='Source and qualification');
const rows=Object.fromEntries(section.rows);
assert.equal(rows['source locator'],'sheet:17');assert.equal(rows['source sha256'],'a'.repeat(64));assert.equal(rows['qa note'],'screening only');
assert.ok(rows['Source and scientific metadata'].includes('diagnostic_only'));
const body=SceneInspection.bodyDetails({name:'MVI',scientific_metadata:{vertical_datum:'unknown'}},32649);
assert.ok(body.sections.find(item=>item.title==='Source and qualification').rows[0][1].includes('unknown'));
"""
    run_node(
        node,
        tmp_path,
        viewer_scripts("scene_inspection.js") + "\n" + checks,
        name="inspection.js",
        timeout=20,
    )


def test_reuse_existing_scene_escapes_payload_and_embeds_inspector():
    scene = _scene()
    scene["drillholes"][0]["title"] = "</script><script>bad()</script>"
    page = render_scene_html(scene)
    assert "<script src=" not in page and "__INSPECTION_JS__" not in page
    match = re.search(r'<script id="scene" type="application/json">(.*?)</script>', page, re.S)
    assert match is not None
    assert json.loads(match.group(1)) == compressed_geometry(scene)
    assert "</script><script>bad()" not in page
    assert "SceneInspection.install" in page


def test_browser_checks_honor_configured_executable(tmp_path, monkeypatch):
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
        test_browser_picks_holes_and_bodies_and_respects_hidden_layers_and_drags(tmp_path)
    assert commands[0][0] == str(configured)


def _slab(shift=(0.0, 0.0, 0.0)) -> dict:
    """The base scene's body as the cells it is drawn from: 10 m cells over its 200 m square,
    their tops at its height, moved by ``shift``."""

    steps = np.arange(-95.0, 100.0, 10.0)
    centres = np.array([(x, y, -5.0) for x in steps for y in steps]) + np.asarray(shift)
    return cell_record(centres, 10.0)


def _cell_bodies(scene: dict, shift=(0.0, 0.0, 0.0)) -> None:
    for body in scene["bodies"]:
        for key in ("vertices", "faces"):
            body.pop(key, None)
        body["cell_mask"] = _slab(shift)


def test_browser_picks_holes_and_bodies_and_respects_hidden_layers_and_drags(tmp_path):
    browser = require_browser("browser picks holes and bodies and respects hidden layers and drags")
    scene = _scene()
    _cell_bodies(scene)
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
    page = render_scene_html(scene)
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const check=(condition,message)=>{if(!condition)throw Error(message);};
 const fire=(name,x,y,kind='PointerEvent')=>canvas.dispatchEvent(new window[kind](name,{bubbles:true,button:0,clientX:x,clientY:y,pointerId:1}));
 // Virtual time can expire before a compositor frame under parallel test load.
 const frames=[];window.requestAnimationFrame=callback=>frames.push(callback);
 const advanceFrame=()=>frames.splice(0).forEach(callback=>callback(performance.now()));
 // The body's cells are inflated before it is drawn or picked.
 const wait=()=>{draw();if(three.pending()!==0){setTimeout(wait,20);return;}run();};
 const run=()=>{try{
  const symbols=three.holeSymbols();
  check(symbols.length&&symbols.every(s=>s.pieces[0].stretches>0&&s.pieces[0].width>=drillStyle.trace_minimum_px),'drill renders a line whose width is a display symbol');
  check(drillLogs.meshes.every(m=>m&&m.paths),'coloured depth intervals use the same tube renderer');
  check(!document.body.dataset.injected && !document.querySelector('#hud img'), 'source labels must be text, never executable HTML');
  check(document.querySelector('#toolbar-title').textContent.includes('<img'), 'source labels remain readable');
  check(document.querySelector('#about').textContent.includes('Conditional trajectories:'), 'scene qualifications are kept behind About');
  inspector.inspect('hole:'+S.drillholes.findIndex(h=>h.id==='H2'));
  check(panel.textContent.includes('Logged collar; assumed projected CRS'), 'drill picks retain collar authority');
  check(panel.textContent.includes('DEM collar; surveyed RL and datum unknown'), 'drill picks retain vertical authority');
  check(panel.textContent.includes('No downhole survey; logged orientation read as grid north'), 'drill picks retain north and deviation authority');
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
  const point=project(0,0,50),p=project(65,55,0);
  check(inspector.pick(point.x,point.y)?.key==='hole:0','hole GPU selection');
  check(inspector.pick(p.x,p.y)?.key==='body:0','body GPU selection');
  const label=document.querySelector('#labels [data-inspect="hole:0"]');
  label.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,clientX:point.x,clientY:point.y}));
  advanceFrame();
  const details=document.querySelector('#feature-inspector');
  const sidebar=document.querySelector('#panel'),overview=document.querySelector('#scene-overview');
  check(document.querySelector('#hud').textContent.includes('Granodiorite'),'geology layer controls');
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
  // Closing the details returned to the layer tree, and the labels took their places again
  // beside it, so the hole's label is found afresh.
  check(panels.open==='layers','Escape returns to the panel open before the details');
  document.querySelector('#labels [data-inspect="hole:0"]').dispatchEvent(new MouseEvent('click',{bubbles:true}));check(!details.hidden,'label click opens details');
  details.querySelector('.inspection-header>button').click();check(details.hidden&&!overview.hidden,'Back restores overview');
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
  draw();check(canvas.getContext('webgl2').getError()===0,'GL state restored after picking');
  geoVisible[0]=true;draw();inspector.inspect('geology:0');
  check(details.querySelector('h2').textContent==='Granodiorite','geology details');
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
  showHoles=true;draw();check(canvas.getContext('webgl2').getError()===0,'interval rendering preserves GL state');
  result.passed=true;
 }catch(error){result.error=String(error);}
 const output=document.createElement('pre');output.id='inspection-result';output.textContent=JSON.stringify(result);document.body.append(output);};
 wait();
},100));
"""
    page = page.replace(
        FIRST_DRAW,
        checks + FIRST_DRAW,
    )
    path = tmp_path / "inspection.html"
    path.write_text(page, encoding="utf8")
    report = browser_result(
        browser,
        tmp_path,
        path.read_text(encoding="utf8"),
        "inspection-result",
        path=path,
        window="1200,900",
        budget_ms=3000,
        timeout=50,
    )
    assert report == {"passed": True}, report


def test_browser_world_origin_preserves_local_gpu_positions_and_picking(tmp_path):
    from mining_pipeline.core.datasets.scientific_scene import encode_display_surface

    browser = require_browser("browser world origin preserves local gpu positions and picking")
    scene = _scene()
    shift = np.array([450000.12, 5100000.24, 100.12])
    scene["origin"] = shift.tolist()
    for key in scene["bounds"]:
        scene["bounds"][key] += shift[0 if key[0] == "e" else 1 if key[0] == "n" else 2]
    scene["surface_elevation_m"] += shift[2]
    _cell_bodies(scene, shift)
    for record in scene["geology"]:
        points = np.frombuffer(base64.b64decode(record["vertices"]), dtype="<f4").reshape(-1, 3)
        faces = np.frombuffer(base64.b64decode(record["faces"]), dtype="<u4").reshape(-1, 3)
        record.update(encode_display_surface(points + shift, faces))
    for hole in scene["drillholes"]:
        for key, axis in (("e", 0), ("n", 1), ("z", 2), ("e1", 0), ("n1", 1), ("z1", 2)):
            hole[key] += shift[axis]
    page = render_scene_html(scene)
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const wait=()=>{draw();if(three.pending()!==0){setTimeout(wait,20);return;}run();};
 const run=()=>{try{
  const p=project(O[0]+65,O[1]+55,O[2]);
  if(inspector.pick(p.x,p.y)?.key!=='body:0')throw Error('Large-world body picking failed');
  const h=project(O[0],O[1],O[2]+50);
  if(inspector.pick(h.x,h.y)?.key!=='hole:0')throw Error('Large-world hole picking failed');
  if(canvas.getContext('webgl2').getError()!==0)throw Error('WebGL error');result.passed=true;
 }catch(error){result.error=String(error);}
 const out=document.createElement('pre');out.id='precision-result';out.textContent=JSON.stringify(result);document.body.append(out);};
 wait();
},100));
"""
    page = page.replace(
        FIRST_DRAW,
        checks + FIRST_DRAW,
    )
    path = tmp_path / "precision.html"
    path.write_text(page, encoding="utf8")
    _browser_report = browser_result(
        browser,
        tmp_path,
        path.read_text(encoding="utf8"),
        "precision-result",
        path=path,
        window="900,700",
        budget_ms=3000,
        timeout=50,
    )
    assert _browser_report == {"passed": True}


def test_the_ground_draws_no_cell_over_unsupported_terrain(tmp_path):
    """A cell of the ground mesh is drawn only where the terrain covers all four of its nodes,
    so no triangle spans a node the terrain leaves unsupported."""

    node = require_node("the ground draws no cell over unsupported terrain")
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
    page = render_scene_html(scene)
    start, end = page.index("const TER = "), page.index("function groundNodes(")
    checks = r"""
const assert=require('node:assert/strict');
const omitted=[];
for(let j=0;j<GRID.ny-1;j++)for(let i=0;i<GRID.nx-1;i++)if(!GRID.supported[j*(GRID.nx-1)+i])omitted.push([i,j]);
assert.deepEqual(omitted,[[5,5],[6,5],[5,6],[6,6]],'only the cells round the unsupported node are left undrawn');
"""
    prefix = (
        "const S="
        + json.dumps(scene)
        + ";function b64f(s){const b=Buffer.from(s,'base64');return new Float32Array(b.buffer,b.byteOffset,b.length/4);}"
    )
    run_node(node, tmp_path, prefix + page[start:end] + checks, name="terrain.js", timeout=20)


def test_a_collar_shows_how_far_its_recorded_elevation_stands_from_the_drawn_ground(tmp_path):
    """DEM-04: on a sloping DEM, a collar placed at the height of the cell holding it stands off
    the ground the view draws through the cell's corners. Its details give the drawn ground, the
    recorded elevation less it and how the terrain there was read, and nothing of the hole
    moves; where the terrain does not cover the cell, the ground is said not to be drawn there
    rather than read from the display fill."""

    node = require_node("a collar shows its separation from the drawn ground")
    scene = _scene()
    count = 11
    x, y = np.meshgrid(np.arange(count) * 10.0, np.arange(count) * 10.0)
    plane = 1000.0 + 0.1 * x + 0.05 * y
    filled = np.zeros((count, count), dtype=bool)
    filled[10, 10] = True
    between = np.ones((count, count), dtype=bool)
    scene["terrain"] = {
        "nx": count,
        "ny": count,
        "extent": [0, 0, 100, 100],
        "z": base64.b64encode(plane.astype("<f4").tobytes()).decode(),
        "display_fallback": filled.ravel().tolist(),
        "observed_valid": (~filled).ravel().tolist(),
        "derived_interpolated": between.ravel().tolist(),
        "min": float(plane.min()),
        "max": float(plane.max()),
    }
    page = render_scene_html(scene)
    start, end = page.index("const TER = "), page.index("function groundNodes(")
    checks = r"""
const assert=require('node:assert/strict');
const hole={id:'P-1',kind:'proposed',e:43,n:27,z:1000+0.1*45+0.05*25,azimuth_deg:90,dip_deg:-60,depth_m:100};
const before=JSON.stringify(hole);
const rows=Object.fromEntries(SceneInspection.drillDetails(hole,32649,drawnGroundAt).sections.find(s=>s.title==='Collar details').rows);
assert.equal(rows['Elevation'],'1,005.75 m');
assert.equal(rows['Drawn ground'],'1,005.65 m','the plane through the cell corners at the collar');
assert.equal(rows['Recorded elevation less the drawn ground'],'+0.1 m');
assert.equal(rows['Terrain at the collar'],'Read between DEM cells (bilinear)');
assert.equal(JSON.stringify(hole),before,'the collar is not moved');
const corner=Object.fromEntries(SceneInspection.drillDetails({...hole,e:97,n:98},32649,drawnGroundAt).sections.find(s=>s.title==='Collar details').rows);
assert.equal(corner['Drawn ground'],'Not drawn here: the terrain does not cover this cell');
assert.ok(!('Recorded elevation less the drawn ground' in corner));
const beyond=Object.fromEntries(SceneInspection.drillDetails({...hole,e:300},32649,drawnGroundAt).sections.find(s=>s.title==='Collar details').rows);
assert.equal(beyond['Drawn ground'],'None: the collar lies beyond the terrain grid');
"""
    prefix = (
        viewer_scripts("scene_three.js", "scene_inspection.js")
        + ";const S="
        + json.dumps(scene)
        + ";function b64f(s){const b=Buffer.from(s,'base64');return new Float32Array(b.buffer,b.byteOffset,b.length/4);}"
    )
    run_node(node, tmp_path, prefix + page[start:end] + checks, name="collar.js", timeout=20)


def test_browser_pending_calibration_reports_raw_threshold_and_intended_physical_unit(tmp_path):
    node = require_node(
        "browser pending calibration reports raw threshold and intended physical unit"
    )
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
    run_node(
        node,
        tmp_path,
        viewer_scripts("scene_inspection.js") + checks,
        name="calibration.js",
        timeout=20,
    )
