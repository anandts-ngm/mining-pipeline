"""Looking around close in, as a 3-D map viewer does: a drag turns the camera about the point drawn
under the cursor where it began, which stays on its pixel; the tilt runs from straight down to
level and never past either; a turn never carries the camera into the ground; and a pan carries
the grabbed point with the cursor."""

from __future__ import annotations

import base64
from pathlib import Path

import numpy as np

from mining_pipeline.products.image_kinds import ImageKind
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import ground_image
from tests.helpers.browser import (
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_node,
)
from tests.test_scene_opening import _licence

CAMERA = Path(__file__).parents[1] / "src/mining_pipeline/products/viewer/scene_camera.js"
HELPERS = r"""
const assert=require('node:assert/strict');
const close=(a,b,tolerance=1e-6)=>a.forEach((value,i)=>assert.ok(Math.abs(value-b[i])<tolerance,`${value} != ${b[i]}`));
const transform=(m,p)=>[0,1,2].map(i=>m[i]*p[0]+m[4+i]*p[1]+m[8+i]*p[2]+m[12+i]);
const ndc=(camera,p)=>{const [x,y,z]=transform(camera.view(),p),f=1/Math.tan(camera.fov/2);return [x*f/-z,y*f/-z];};
const eye=camera=>{const m=camera.view();return camera.target.map((v,i)=>v+[m[2],m[6],m[10]][i]*camera.distance);};
"""


def test_a_turn_goes_round_the_point_under_the_cursor_between_plan_and_level(tmp_path):
    node = require_node("a turn goes round the point under the cursor")
    checks = r"""
const camera=SceneCamera.create(1000);
// Closed in on a point of the ground away from the pivot, as the wheel does: the pivot is drawn
// only part of the way to it, so turning about the pivot swung the point across the screen.
const spot=[-300,200,0];
for(let i=0;i<30;i++)camera.zoom(-100,0,800,spot);
assert.ok(Math.hypot(...camera.target.map((v,i)=>v-spot[i]))>5,'the pivot is not the point closed in on');
const before=ndc(camera,spot);
camera.rotate(150,0,spot);close(ndc(camera,spot),before);
camera.rotate(-60,25,spot);close(ndc(camera,spot),before);
// The pivot now lies on the line of sight at the point's depth, so the camera turns, pans and
// zooms about where the reader is looking.
const m=camera.view(),e=eye(camera),depth=-[0,1,2].reduce((sum,k)=>sum+(spot[k]-e[k])*m[k*4+2],0);
close([camera.distance],[depth]);
// The tilt stops at straight down and at level, the point still on its pixel.
camera.rotate(0,-1000,spot);assert.equal(camera.pitch,0);close(ndc(camera,spot),before);
camera.rotate(0,1000,spot);assert.equal(camera.pitch,1.5707);close(ndc(camera,spot),before);
// Over empty space (no point) a turn goes round the pivot.
const pivot=camera.target;camera.rotate(40,-30,null);close(camera.target,pivot,1e-9);
assert.ok(camera.view().every(Number.isFinite));
"""
    run_node(node, tmp_path, CAMERA.read_text(encoding="utf8") + HELPERS + checks, name="turn.cjs")


def test_a_turn_never_carries_the_camera_into_the_ground(tmp_path):
    node = require_node("a turn never carries the camera into the ground")
    checks = r"""
// A hill rising east of the point turned about, the camera east of it looking west: tilting to
// level would put the eye at the point's height, inside the hill.
const hill=(x,y)=>x>0?0.5*x:0;
const camera=SceneCamera.create(1000,hill);
const spot=[-20,0,0];camera.lookAt(spot);camera.orient(-Math.PI/2,0.6);
for(let i=0;i<25;i++)camera.zoom(-100,0,800,spot);
const before=ndc(camera,spot);
camera.rotate(0,200,spot);
const [x,y,z]=eye(camera),clearance=Math.max(1,0.01*camera.distance);
assert.ok(z>=hill(x,y)+clearance-1e-6,`eye ${z} under the hill ${hill(x,y)}`);
assert.ok(camera.pitch>0.6&&camera.pitch<1.5707,`it tilts as far as the ground allows: ${camera.pitch}`);
close(ndc(camera,spot),before);
// Turning round the point keeps above the hill too.
for(let k=0;k<12;k++){camera.rotate(30,5,spot);const [ex,ey,ez]=eye(camera);assert.ok(ez>=hill(ex,ey)-1e-6,`eye ${ez} under the hill`);}
// A camera already below the ground (the wheel flies on through it) turns freely.
const under=SceneCamera.create(1000,()=>1e9);
under.rotate(0,200,null);assert.equal(under.pitch,1.5707);
"""
    run_node(
        node, tmp_path, CAMERA.read_text(encoding="utf8") + HELPERS + checks, name="ground.cjs"
    )


def test_a_pan_carries_the_grabbed_point_with_the_cursor(tmp_path):
    node = require_node("a pan carries the grabbed point with the cursor")
    checks = r"""
const camera=SceneCamera.create(1000);
const spot=[-300,200,0];
for(let i=0;i<30;i++)camera.zoom(-100,0,800,spot);
// Ground nearer than the pivot: a pan by the pivot's distance moved it faster than the cursor.
const before=ndc(camera,spot),orientation=camera.view().slice(0,12);
camera.pan(40,-20,800,spot);
// 800 pixels high and as wide: 2/800 of normalised device coordinates a pixel, y up.
close(ndc(camera,spot),[before[0]+40*2/800,before[1]+20*2/800]);
close(camera.view().slice(0,12),orientation,1e-12);
// Without a viewport height there is no pan.
const still=camera.view();camera.pan(40,-20);assert.deepEqual(camera.view(),still);
"""
    run_node(node, tmp_path, CAMERA.read_text(encoding="utf8") + HELPERS + checks, name="pan.cjs")


def test_a_drag_finds_the_point_under_the_cursor_once_where_it_began(tmp_path):
    node = require_node("a drag finds the point under the cursor once")
    checks = r"""
global.window=new EventTarget();
const canvas=new EventTarget(),labels=new EventTarget();
canvas.style={};labels.style={};canvas.clientHeight=800;canvas.hasPointerCapture=()=>false;
canvas.getBoundingClientRect=()=>({left:0,top:0,width:800,height:800});
const camera=SceneCamera.create(1000),spot=[-300,200,0];
for(let i=0;i<30;i++)camera.zoom(-100,0,800,spot);
let asked=[];SceneCamera.install(camera,canvas,labels,()=>{},(x,y)=>{asked.push([x,y]);return spot.slice();});
const fire=(target,type,values={})=>{const e=new Event(type,{cancelable:true});Object.assign(e,{pointerId:1,button:0,clientX:100,clientY:100,...values});target.dispatchEvent(e);};
const drag=(button,steps)=>{fire(canvas,'pointerdown',{button});for(const [x,y] of steps)fire(window,'pointermove',{button,clientX:x,clientY:y});fire(window,'pointerup',{button});};
const before=ndc(camera,spot);
drag(0,[[130,110],[170,90],[220,140]]);
assert.deepEqual(asked,[[100,100]],'one pick, where the drag began');
close(ndc(camera,spot),before);
// A right drag pans: the point follows the cursor, 120 pixels right and 40 down.
asked=[];const turned=ndc(camera,spot);drag(2,[[150,120],[220,140]]);
assert.deepEqual(asked,[[100,100]]);
close(ndc(camera,spot),[turned[0]+120*2/800,turned[1]-40*2/800]);
"""
    run_node(node, tmp_path, CAMERA.read_text(encoding="utf8") + HELPERS + checks, name="drag.cjs")


def _hilly(scene, cells=81):
    """Terrain over the licence and 200 m beyond, a hill of 80 m east of the middle."""

    x, y = np.meshgrid(np.linspace(-1200, 1200, cells), np.linspace(-700, 700, cells))
    z = 80 * np.exp(-((x - 400) ** 2 + y**2) / (2 * 250**2))
    scene["terrain"] = {
        "nx": cells,
        "ny": cells,
        "extent": [-1200, -700, 1200, 700],
        "z": base64.b64encode(z.astype("<f4").tobytes()).decode(),
        "observed_valid": [True] * (cells * cells),
        "derived_interpolated": [False] * (cells * cells),
        "min": float(z.min()),
        "max": float(z.max()),
    }


LOOK_AROUND = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const done=()=>{const out=document.createElement('pre');out.id='look-around';out.textContent=JSON.stringify(result);document.body.append(out);};
 const wait=()=>{try{const ground=surfaces[surfaceIndex];if(!ground||ground.status!=='ready'){draw();setTimeout(wait,20);return;}
  draw();const rect=canvas.getBoundingClientRect();
  const eyeOf=()=>{const v=camera.view(),t=[v[12],v[13],v[14]];return [0,1,2].map(j=>-(v[j*4]*t[0]+v[j*4+1]*t[1]+v[j*4+2]*t[2]));};
  const state=()=>{draw();const e=eyeOf(),q=project(...spot);return {spot:[q.x,q.y],pitch:camera.pitch,clear:e[2]/vexag+O[2]-GZ(e[0]+O[0],e[1]+O[1])};};
  // A point of the ground in the licence's west, far from the opening pivot.
  const spot=[-600,-200,GZ(-600,-200)];
  let p=project(...spot);const x=rect.left+p.x,y=rect.top+p.y;
  for(let i=0;i<40;i++)canvas.dispatchEvent(new WheelEvent('wheel',{deltaY:-100,deltaMode:0,clientX:x,clientY:y,cancelable:true,bubbles:true}));
  const pointer=(type,id,button,cx,cy,target=window)=>target.dispatchEvent(new PointerEvent(type,{pointerId:id,button,buttons:button===2?2:1,clientX:cx,clientY:cy,bubbles:true}));
  const drag=(button,dx,dy)=>{const s=state().spot,sx=rect.left+s[0],sy=rect.top+s[1];pointer('pointerdown',1,button,sx,sy,canvas);
   for(let k=1;k<=10;k++)pointer('pointermove',1,button,sx+dx*k/10,sy+dy*k/10);pointer('pointerup',1,button,sx+dx,sy+dy);};
  result.zoomed=state();
  drag(0,-150,0);result.turned=state();
  drag(0,0,200);result.level=state();
  drag(0,0,-400);result.plan=state();
  drag(2,100,-60);result.panned=state();
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 done();};
 wait();
},300));
"""


def test_close_in_the_view_turns_about_the_place_looked_at_and_stays_above_the_ground(tmp_path):
    """The owner's report of 24 November 2026: zoomed in and looking around, the camera felt
    wrong. In the page, close in with the wheel on a point far from the opening pivot, then turn,
    tilt to level, tilt past the plan view and pan, each by dragging from the point: it stays on
    its pixel through every turn, the camera stays above the terrain and between plan and level,
    and the pan carries the point with the cursor."""

    browser = require_browser("looking around close in")
    scene = _licence()
    _hilly(scene)
    rgba = np.zeros((10, 20, 4), np.uint8)
    rgba[...] = (200, 170, 120, 255)
    scene["surfaces"] = [{"name": "Natural colour", "extent": [-1000, -500, 1000, 500], **ground_image(rgba, (-1000, -500, 1000, 500), kind=ImageKind.PICTURE)}]  # fmt: skip
    scene["ground_opacity_over_solids"] = 0.3
    page = before_first_draw(render_scene_html(scene), LOOK_AROUND)
    result = browser_result(
        browser, tmp_path, page, "look-around", window="1200,800", budget_ms=8000
    )
    assert "error" not in result and result["glError"] == 0, result
    zoomed = np.array(result["zoomed"]["spot"])
    for step in ("turned", "level", "plan"):
        assert np.abs(np.array(result[step]["spot"]) - zoomed).max() <= 2, (step, result)
        assert result[step]["clear"] > 0, (step, result)
    assert result["level"]["pitch"] > result["zoomed"]["pitch"]
    assert result["plan"]["pitch"] == 0, result
    moved = np.array(result["panned"]["spot"]) - np.array(result["plan"]["spot"])
    assert np.abs(moved - [100, -60]).max() <= 2, result
