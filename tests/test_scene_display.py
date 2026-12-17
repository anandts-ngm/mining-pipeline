"""How the 3-D view looks, apart from what it shows, and its Display group (scene_lines.ts,
scene_page.ts): every line keeps one width on the screen at any zoom, by weight in the stated
order, and a snapshot draws it as many times wider as its picture is larger; an IP line is ticked
at each of its stations and numbered along its chainage; a body is written as its cells, one bit
each; Display holds the view's aids with the licence boundary and the sub-areas, and none of the
switches the owner had removed on 9 December 2026; see-through layers are mixed by their opacity
alone; and every word Display shows reads in Mongolian."""

from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString, box

from mining_pipeline.products import color_ramps, licence_scene
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import cell_record, mask_cells
from tests.helpers.browser import (
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_node,
    viewer_scripts,
)
from tests.test_scene_opening import _licence, _terrain

#: The IP line's stations: every 50 m along y = 200 from x = -400 to 400.
STATIONS = np.arange(0.0, 801.0, 50.0)


def _ip_line():
    stations = pd.DataFrame({"easting": STATIONS - 400.0, "northing": 200.0, "station_m": STATIONS})
    return SimpleNamespace(stations=stations, line_id="L1", run_id="run-1")


def _scene():
    """The licence on its grey relief, with its boundary, an IP line and a track."""

    scene = _licence()
    _terrain(scene)
    # The boundary inside the ground, so a line across it has the ground on both sides.
    scene["boundary"] = [[[-900, -300], [900, -300], [900, 300], [-900, 300], [-900, -300]]]
    ip = licence_scene.line_overlay([_ip_line()])
    track = licence_scene.outline_overlay(
        "Tracks", [("T1", LineString([(-400, -200), (400, -200)]))], "#20a0ff"
    )
    assert ip is not None and track is not None
    # A layer of tracks or routes carries no label role (an area outline's would weigh it as one).
    track.pop("label_role", None)
    scene["overlays"] = [{**ip, "category": "ip"}, {**track, "category": "context"}]
    return scene


def test_the_ip_lines_carry_their_stations_in_their_one_colour():
    overlay = licence_scene.line_overlay([_ip_line()])
    assert overlay is not None
    assert overlay["rings"][0]["stations"] == STATIONS.tolist()
    assert overlay["classes"][0]["colour"] == list(
        color_ramps.hex_to_rgb(color_ramps.IP_LINE_COLOUR)
    )


#: Run before the first frame: the widths of the boundary (y = -300), the IP line (y = 200) and
#: the track (y = -200) across x = 125, between the IP line's stations, each as the pixels that
#: differ from the grey ground 20 pixels beside it, at two zooms; the IP line's ticks along a row
#: 3 pixels above its middle and the stations' places; and its numbers close up and far off.
LINES = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try{
  const ready=()=>{return three.pending()===0&&overlayVisible.every((on,i)=>!on||overlayRings[i]);};
  for(let k=0;k<400&&!ready();k++){draw();await new Promise(r=>setTimeout(r,20));}
  showFloor=false;camera.orient(0,0);camera.frame([0-O[0],0-O[1],(GZ(0,0)-O[2])*vexag],1400);
  const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);canvas.getContext('webgl2').readPixels(0,0,canvas.width,canvas.height,WebGL2RenderingContext.RGBA,WebGL2RenderingContext.UNSIGNED_BYTE,data);return data;};
  const at=(data,x,y)=>{const i=4*((canvas.height-1-y)*canvas.width+x);return [data[i],data[i+1],data[i+2]];};
  const onScreen=(e,n)=>{const p=project(e,n,GZ(e,n));return [Math.round(p.x),Math.round(p.y)];};
  const across=(data,e,n)=>{const [x,y]=onScreen(e,n),ground=at(data,x,y-20);let width=0;
   for(let dy=-12;dy<=12;dy++){const p=at(data,x,y+dy);if(Math.abs(p[0]-ground[0])+Math.abs(p[1]-ground[1])+Math.abs(p[2]-ground[2])>60)width++;}return width;};
  const widths=()=>{const data=pixels();return {boundary:across(data,125,-300),ip:across(data,125,200),track:across(data,125,-200)};};
  result.far=widths();camera.zoom(-700);result.near=widths();
  result.span=[project(-400,200,GZ(-400,200)).x,project(400,200,GZ(400,200)).x];
  // The ticks: runs of the line's colour 3 pixels above its middle, which only a tick reaches.
  const data=pixels(),ip=[195,150,210],row=Math.round(project(0,200,GZ(0,200)).y)-3,runs=[];let start=-1;
  const x0=Math.floor(project(-400,200,GZ(-400,200)).x)-4,x1=Math.ceil(project(400,200,GZ(400,200)).x)+4;
  for(let x=x0;x<=x1;x++){const p=at(data,x,row),hit=Math.abs(p[0]-ip[0])+Math.abs(p[1]-ip[1])+Math.abs(p[2]-ip[2])<90;
   if(hit&&start<0)start=x;if(!hit&&start>=0){runs.push((start+x-1)/2);start=-1;}}
  result.ticks=runs;
  result.stationsAt=[...Array(17).keys()].map(k=>project(-400+50*k,200,GZ(-400+50*k,200)).x);
  drawLabels();result.numbers=[...document.querySelectorAll('#labels .station')].map(e=>e.textContent);
  camera.zoom(4000);draw();drawLabels();result.farNumbers=[...document.querySelectorAll('#labels .station')].map(e=>e.textContent);
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='lines';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


@pytest.fixture(scope="module")
def lines(tmp_path_factory):
    browser = require_browser("the view's lines")
    tmp_path = tmp_path_factory.mktemp("lines")
    page = before_first_draw(render_scene_html(_scene()), LINES)
    path = tmp_path / "lines.html"
    result = browser_result(
        browser,
        tmp_path,
        page,
        "lines",
        path=path,
        url=path.as_uri(),
        window="1200,800",
        budget_ms=20000,
        timeout=180,
    )
    assert "error" not in result and result["glError"] == 0, result
    return result


def test_a_line_keeps_its_width_on_the_screen_as_the_camera_zooms(lines):
    far, near = lines["far"], lines["near"]
    for name in ("boundary", "ip", "track"):
        assert far[name] > 0 and abs(far[name] - near[name]) <= 1, lines


def test_the_lines_weights_follow_their_order(lines):
    # A survey line, then a track: 4.25 and 3.25 pixels with their casings, which whole pixels do
    # not always tell apart; the licence boundary a thin line of 1.5 pixels without a casing (the
    # owner's request of 9 December 2026), narrower than either (the weights' own order is
    # checked exactly in test_the_lines_weights_and_the_display_words).
    for view in (lines["far"], lines["near"]):
        assert view["ip"] >= view["track"] > view["boundary"] > 0, lines


#: Run before the first frame, as the snapshot's own test takes its pictures
#: (test_scene_snapshot.py): snapshots at once and twice the screen, and the width of the
#: boundary's black line across x = 125 in each.
SNAPSHOT = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try{
  showGround=showFloor=false;camera.place({target:[0,0,0],yaw:0,pitch:0,distance:1400,shift:[0,0]});draw();
  // Waited for in message ticks, not timers: the browser's virtual time runs on to its budget
  // while the page waits idle for a picture to be compressed, read back and decoded.
  const tick=()=>new Promise(r=>{const channel=new MessageChannel();channel.port1.onmessage=()=>r();channel.port2.postMessage(0);});
  const held=async promise=>{let settled=false;promise.finally(()=>{settled=true;});while(!settled)await tick();return promise;};
  const shots=[];
  HTMLAnchorElement.prototype.click=function(){held(fetch(this.href).then(r=>r.arrayBuffer())).then(buffer=>shots.push(buffer));};
  const wait=async n=>{for(let k=0;k<5e6&&shots.length<n;k++)await tick();};
  const more=document.getElementById('tool-snapshot-size'),menu=document.getElementById('snapshot-menu');
  more.click();document.getElementById('tool-snapshot').click();await wait(1);
  menu.querySelector('[data-scale="2"]').click();await wait(2);
  const decode=async buffer=>{const bitmap=await held(createImageBitmap(new Blob([buffer],{type:'image/png'})));const c=document.createElement('canvas');c.width=bitmap.width;c.height=bitmap.height;
   const x=c.getContext('2d');x.drawImage(bitmap,0,0);return {width:c.width,height:c.height,data:x.getImageData(0,0,c.width,c.height).data};};
  const [one,two]=await Promise.all(shots.map(decode));
  const off=p=>p[0]<70&&p[1]<70&&p[2]<70;
  const p=project(125,-300,GZ(125,-300)),H=canvas.height;
  result.shots=[[one,1],[two,2]].map(([image,scale])=>{const top=image.height-scale*H,x=Math.round(p.x*scale),y=top+Math.round((H-1-p.y)*scale);
   let width=0;for(let dy=-12*scale;dy<=12*scale;dy++){const i=4*((y+dy)*image.width+x);if(off([image.data[i],image.data[i+1],image.data[i+2]]))width++;}return width;});
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='snapshot-lines';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


def test_a_snapshot_draws_its_lines_as_many_times_wider_as_it_is_larger(tmp_path):
    browser = require_browser("the snapshot's lines")
    scene = _licence()
    scene["boundary"] = [[[-900, -300], [900, -300], [900, 300], [-900, 300], [-900, -300]]]
    page = before_first_draw(render_scene_html(scene), SNAPSHOT)
    path = tmp_path / "snapshot.html"
    result = browser_result(
        browser,
        tmp_path,
        page,
        "snapshot-lines",
        path=path,
        url=path.as_uri(),
        window="1200,900",
        budget_ms=8000,
        timeout=120,
    )
    assert "error" not in result and result["glError"] == 0, result
    one, two = result["shots"]
    assert one > 0 and abs(two - 2 * one) <= 1, result


def test_an_ip_line_is_ticked_at_each_of_its_stations_and_numbered_along_it(lines):
    ticks, stations = lines["ticks"], lines["stationsAt"]
    # Each station has its tick within two pixels, and no tick stands where no station is but
    # the arrow at the line's end, beside its last tick.
    assert all(min(abs(t - s) for t in ticks) <= 2 for s in stations), lines
    assert all(min(abs(t - s) for s in stations) <= 6 for t in ticks), lines
    assert len(STATIONS) <= len(ticks) <= len(STATIONS) + 1, lines
    # Numbered every 100 m close up, every 200 m or more far off.
    numbers = [int(n) for n in lines["numbers"]]
    assert len(numbers) >= 5 and all(n % 100 == 0 for n in numbers), lines
    far = [int(n) for n in lines["farNumbers"]]
    assert all(n % 200 == 0 for n in far) and len(far) < len(numbers), lines


def test_a_cell_record_holds_the_cells_it_was_given():
    """A body's cells are written one bit each, x fastest, then y, then z, in the box of the
    cells it holds, deflated, and read back as written."""

    import base64
    import zlib

    centres = np.array([[12.5, 12.5, 12.5], [37.5, 12.5, 12.5], [37.5, 37.5, 62.5]]) + [
        1000,
        2000,
        300,
    ]
    record = cell_record(centres, 25.0)
    assert record["encoding"] == "deflate_bits" and "beyond" not in record
    assert record["origin"] == [1000.0, 2000.0, 300.0] and record["shape"] == [2, 2, 3]
    bits = np.unpackbits(
        np.frombuffer(zlib.decompress(base64.b64decode(record["held"])), np.uint8),
        bitorder="little",
    )
    held = bits[: 2 * 2 * 3].reshape(3, 2, 2)
    assert sorted(map(tuple, np.argwhere(held))) == [(0, 0, 0), (0, 0, 1), (2, 1, 1)]
    read, beyond, origin, cell = mask_cells(record)
    assert np.array_equal(read, held.astype(bool)) and not beyond.any()
    assert origin.tolist() == [1000.0, 2000.0, 300.0] and cell == 25.0


def test_the_lines_weights_and_the_display_words(tmp_path):
    node = require_node("the lines' weights and the Display words")
    checks = r"""
const fail=m=>{throw Error(m);};
const W=SceneLines.WEIGHTS,order=SceneLines.ORDER.map(k=>W[k]);
for(let k=1;k<order.length;k++)if(!(order[k-1].width+2*order[k-1].casing>order[k].width+2*order[k].casing))fail('weights out of order at '+SceneLines.ORDER[k]);
// The licence boundary and the sub-areas: thin lines without a casing, beside the order.
for(const k of ['boundary','area'])if(W[k].casing!==0||W[k].width>1.5||SceneLines.ORDER.includes(k))fail('not thin and uncased: '+k);
if(SceneLines.weightOf({label_role:'area'})!==W.area||SceneLines.weightOf({label_role:'line'})!==W.survey||SceneLines.weightOf({})!==W.track)fail('weightOf');
const numbered=SceneLines.stationNumbers([0,50,100,150,200,250,300],1);if(numbered.step!==100||numbered.indices.join()!=='0,2,4,6')fail(JSON.stringify(numbered));
const words=['Focus','Leave focus','Display','Opacity of bodies and shells','Licence boundary','Sub-areas','Animate camera moves',
 'On: the camera glides to a body it focuses on and back. Off, as when the computer asks for reduced motion: it moves there at once.'];
SceneI18n.set('mn');const missing=words.filter(w=>SceneI18n.t(w)===w);if(missing.length)fail('no Mongolian: '+missing.join(' | '));
if(SceneI18n.t('Sub-areas')!=='Участик')fail('Sub-areas reads '+SceneI18n.t('Sub-areas'));
"""
    run_node(
        node,
        tmp_path,
        viewer_scripts("scene_lines.js", language="en") + checks,
    )


#: The Display group's rows and the groups of the tree; the licence boundary's and the sub-areas'
#: ticks, which show and hide them. Then focus on the body from its details and leave it by Esc, the camera gliding there and back: the
#: page's clock and its frames are the test's, so each glide is run to its end at once.
DISPLAY = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const pose=()=>[camera.distance,camera.yaw,camera.pitch,...camera.target].map(v=>Math.round(v*100)/100);
 try{
  showGround=showFloor=false;draw();
  const display=document.getElementById('layers-display');
  result.rows=[...display.querySelectorAll('.row')].map(r=>r.textContent.trim().replace(/\s+/g,' '));
  result.groupTick=!!display.querySelector('summary input[data-group-switch]');
  result.groups=[...document.querySelectorAll('details.layer-group')].map(d=>d.id);
  result.ip=[...document.querySelectorAll('#layers-ip input[data-ov]')].map(t=>S.overlays[+t.dataset.ov].name);
  result.opacity=document.getElementById('body-alpha').value;
  result.removed=__REMOVED__.filter(id=>document.getElementById(id));result.fog=typeof showFog;
  const boundary=document.getElementById('bnd');boundary.click();result.boundary=[showBoundary];boundary.click();result.boundary.push(showBoundary);
  const area=display.querySelector('input[data-ov]'),index=+area.dataset.ov;result.area=[S.overlays[index].name,overlayVisible[index]];
  area.click();result.area.push(overlayVisible[index]);area.click();result.area.push(overlayVisible[index]);
  result.bodiesSelect=!!document.getElementById('look-bodies');
  result.glError=canvas.getContext('webgl2').getError();
  let clock=performance.now();const frames=[];performance.now=()=>clock;window.requestAnimationFrame=f=>frames.push(f);
  const pass=ms=>{clock+=ms;frames.splice(0).forEach(f=>f(clock));};
  result.before=pose();inspector.inspect('body:0');
  const actions=()=>[...document.querySelectorAll('#feature-inspector .actions button')].map(b=>b.textContent);
  result.offered=actions();[...document.querySelectorAll('#feature-inspector .actions button')].find(b=>b.textContent==='Focus').click();
  result.focused=[!!focused,isolated&&isolated.index,openFeature(),actions()];
  pass(130);result.halfway=pose();pass(200);result.there=pose();
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));result.left=[focused,isolated];pass(300);result.back=pose();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='display';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""
#: The ids of the switches Display held before the owner had them removed on 9 December 2026
#: (shade drapes by terrain, the outlines, hiding small pieces, the look's eight switches and the
#: choice of how bodies are drawn from their cells), and the depth fog's, taken out on 3 December
#: 2026.
REMOVED = ["shd", "outl", "pieces", "fog", "look-soft", "look-ao", "look-rim", "look-oit"]
REMOVED += ["look-haze", "look-ground-light", "look-hidden-lines", "look-tubes", "look-bodies"]
DISPLAY = DISPLAY.replace("__REMOVED__", json.dumps(REMOVED))


def _display_scene() -> dict:
    """The licence view with one body of four cells, its sub-areas and an IP line."""
    scene = _licence()
    body = scene["bodies"][0]
    centres = np.array([[x, y, z] for x in (12.5, 37.5) for y in (12.5,) for z in (-37.5, -12.5)])
    scene["bodies"] = [{**body, "cell_mask": cell_record(centres, 25.0)}]
    areas = licence_scene.area_overlay([("North", box(-900, 0, 900, 450))])
    ip = licence_scene.line_overlay([_ip_line()])
    assert areas is not None and ip is not None
    scene["overlays"] = [{**areas, "category": "context"}, {**ip, "category": "ip"}]
    return scene


def test_display_holds_the_aids_the_boundary_and_the_sub_areas(tmp_path):
    """Display holds the view's aids in their order, the licence boundary and the sub-areas among
    them (the owner's request of 9 December 2026, where they were a group of their own, Areas and
    lines, with the IP lines), and takes no group tick, as its sliders and switches are not
    layers; the IP lines are under Geophysics, IP. None of the switches the owner had removed is
    left (the choice of how bodies are drawn from their cells among them: every body is its
    cells), nor the depth fog (as at the scale of a licence it faded the far side by a few percent
    and moved colours off their legends), and the opacity of bodies and shells opens at 100 %."""

    browser = require_browser("the Display group")
    page = before_first_draw(render_scene_html(_display_scene()), DISPLAY)
    result = browser_result(browser, tmp_path, page, "display")
    assert "error" not in result and result["glError"] == 0, result
    rows = result["rows"]
    assert rows[:2] == ["Vertical exaggeration", "Opacity of bodies and shells"], rows
    assert rows[2:] == [
        "Licence boundary",
        "Sub-areas",
        "Ground grid and coordinates",
        "Floor: RL -60",
        "Depth-to-top droppers",
        "Animate camera moves",
    ], rows
    assert result["groupTick"] is False, result
    assert "layers-context" not in result["groups"] and "layers-ip" in result["groups"], result
    assert result["ip"] == ["IP lines"], result
    assert float(result["opacity"]) == 1.0, result
    assert result["removed"] == [] and result["fog"] == "undefined", result
    assert result["boundary"] == [False, True], result
    assert result["area"] == ["Sub-areas", True, False, True], result
    assert result["bodiesSelect"] is False, result
    # Focus, offered after Isolate in the body's details, isolates the body, keeps its details
    # open and glides the camera to it; Esc leaves, shows all and glides back.
    assert result["offered"] == ["Isolate", "Focus"], result
    assert result["focused"] == [True, 0, "body:0", ["Show all", "Leave focus"]], result
    before, halfway, there = (np.array(result[k]) for k in ("before", "halfway", "there"))
    assert there[0] < halfway[0] < before[0], result
    assert result["left"] == [None, None] and result["back"] == result["before"], result


#: Focus and leave it with Animate camera moves on, stop a glide with a press, then the same with
#: it off; and a turn across due south. The page's clock and frames are the test's. Every pose is
#: read whole, unrounded, as the camera holds it.
MOTION = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const exact=()=>[camera.distance,camera.yaw,camera.pitch,...camera.target,...camera.shift];
 try{
  let clock=performance.now();const frames=[];performance.now=()=>clock;window.requestAnimationFrame=f=>frames.push(f);
  const pass=ms=>{clock+=ms;frames.splice(0).forEach(f=>f(clock));};
  const box=document.getElementById('motion');
  result.opened=[box.checked,cameraMotion];result.start=exact();
  focusOn('body:0');result.moved=exact();pass(130);result.halfway=exact();pass(200);result.there=exact();
  leaveFocus();pass(400);result.back=exact();
  focusOn('body:0');pass(100);const stopped=exact();window.dispatchEvent(new PointerEvent('pointerdown'));
  pass(100);pass(400);result.stopped=[stopped,exact()];leaveFocus();pass(400);
  box.click();result.off=cameraMotion;
  focusOn('body:0');result.atOnce=exact();leaveFocus();result.backAtOnce=exact();
  box.click();
  const across={...poseNow(),yaw:Math.PI-0.1};camera.place(across);glideTo({...across,yaw:-Math.PI+0.1});
  pass(130);result.turning=camera.yaw;pass(200);result.turned=camera.yaw;
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='motion-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""

#: Before the page's scripts: a computer that asks for reduced motion.
REDUCED = """<script>window.matchMedia=query=>({matches:/prefers-reduced-motion: *reduce/.test(query),media:query,
addEventListener(){},removeEventListener(){}});</script>"""

#: The same computer: the page opens with the camera moving at once, and the reader may still
#: switch the glide on.
REDUCED_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const exact=()=>[camera.distance,camera.yaw,camera.pitch,...camera.target,...camera.shift];
 try{
  let clock=performance.now();const frames=[];performance.now=()=>clock;window.requestAnimationFrame=f=>frames.push(f);
  const pass=ms=>{clock+=ms;frames.splice(0).forEach(f=>f(clock));};
  const box=document.getElementById('motion');result.opened=[box.checked,cameraMotion];
  const start=exact();focusOn('body:0');result.atOnce=exact();leaveFocus();result.back=exact();
  box.click();focusOn('body:0');result.chosen=[cameraMotion,JSON.stringify(exact())===JSON.stringify(start)];
  pass(400);result.there=exact();result.start=start;
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='motion-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


def test_the_camera_glides_only_while_motion_is_wanted_ends_where_it_was_sent_and_stops_at_a_press(
    tmp_path,
):
    """Focus glides the camera over 260 ms to the pose it frames and Esc back to the pose it left,
    each ending on that pose exactly; a press stops a glide where it is; with Animate camera moves
    off (Display), or on a computer that asks for reduced motion, the camera moves there at once,
    to the same pose; and a glide turns the shorter way round."""

    browser = require_browser("the camera's glide")
    page = render_scene_html(_display_scene())
    result = browser_result(
        browser,
        tmp_path,
        before_first_draw(page, MOTION),
        "motion-result",
        path=tmp_path / "motion.html",
    )
    assert "error" not in result and result["glError"] == 0, result
    assert result["opened"] == [True, True], result
    start, there = np.array(result["start"]), np.array(result["there"])
    assert result["moved"] == result["start"], result
    halfway = np.array(result["halfway"])
    assert not np.array_equal(halfway, start) and not np.array_equal(halfway, there), result
    assert result["back"] == result["start"], result
    stopped, later = result["stopped"]
    assert stopped == later and stopped not in (result["start"], result["there"]), result
    assert result["off"] is False, result
    assert result["atOnce"] == result["there"] and result["backAtOnce"] == result["start"], result
    # From 10 degrees short of due south to 10 degrees past it: through south, not round north.
    assert abs(result["turning"]) > np.pi - 0.1 and result["turned"] == -np.pi + 0.1, result

    reduced = before_first_draw(page.replace("<head>", "<head>" + REDUCED, 1), REDUCED_CHECKS)
    result = browser_result(
        browser, tmp_path, reduced, "motion-result", path=tmp_path / "reduced.html"
    )
    assert "error" not in result, result
    assert result["opened"] == [False, False], result
    assert result["atOnce"] == there.tolist() and result["back"] == result["start"], result
    assert result["chosen"] == [True, True] and result["there"] == there.tolist(), result


#: The overlap of a red sheet over a blue one 300 m below it, both see-through, seen from straight
#: above, with each alone, and, the sheets hidden, a blue section hung below the see-through red
#: ground, seen through it.
SEE_THROUGH = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try{
  showFloor=false;bodyAlpha=0.45;
  const read=point=>{draw();const data=new Uint8Array(4);const p=project(...point);
   const gl=canvas.getContext('webgl2');gl.readPixels(Math.round(p.x),canvas.height-1-Math.round(p.y),1,1,gl.RGBA,gl.UNSIGNED_BYTE,data);return [...data.slice(0,3)];};
  const look=(target,yaw,pitch,extent)=>{camera.orient(yaw,pitch);camera.frame([target[0]-O[0],target[1]-O[1],(target[2]-O[2])*vexag],extent);};
  look([0,0,0],0,0,250);result.sheets=read([0,0,150]);
  visible[1]=false;result.near=read([0,0,150]);visible[1]=true;
  visible[0]=false;result.far=read([0,0,150]);visible[0]=true;
  visible[0]=visible[1]=false;look([0,-150,-50],0,1.0,500);result.section=read([0,-150,-50]);
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='see-through';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


def test_see_through_layers_mix_by_their_opacity_and_show_a_section_through_the_ground(tmp_path):
    """Two see-through shells far apart are mixed by their opacity alone, whichever is nearer, so
    where they overlap each keeps a share of its colour; an IP section hung below the see-through
    ground is seen through it in its own colour (the order by nearness, a switch the owner had
    removed on 9 December 2026, is not drawn)."""

    from mining_pipeline.products.scene_compose import textured_mesh

    browser = require_browser("the see-through layers")
    scene = _licence()
    _terrain(scene)
    scene["ground_opacity_over_solids"] = 0.3

    def layer(name, colour, elevation):
        centres = [[x, y, elevation] for x in range(-55, 60, 10) for y in range(-55, 60, 10)]
        return {
            "name": name,
            "quantity": "chargeability",
            "level": 5.0,
            "unit": "mV/V",
            "level_kind": "absolute",
            "scope": "ip: IP_3D",
            "colour": colour,
            "cell_mask": cell_record(centres, 10.0),
        }

    scene["bodies"] = [
        layer("near", [0.9, 0.1, 0.1], 150.0),
        layer("far", [0.1, 0.1, 0.9], -150.0),
    ]
    faces = np.array([[0, 1, 2], [0, 2, 3]])
    section = np.array(
        [[-80, -150, -90], [80, -150, -90], [80, -150, -10], [-80, -150, -10]], float
    )
    blue = np.zeros((4, 4, 4), np.uint8)
    blue[...] = (40, 60, 230, 255)
    scene["textured"] = [
        textured_mesh(
            "L1 chargeability",
            "IP sections: chargeability",
            section,
            faces,
            np.array([[0, 1], [1, 1], [1, 0], [0, 0]], float),
            blue,
            legend={},
            visible=True,
        )
    ]
    page = before_first_draw(render_scene_html(scene), SEE_THROUGH)
    result = browser_result(browser, tmp_path, page, "see-through", window="900,700")
    assert "error" not in result and result["glError"] == 0, result
    both, near, far = (np.array(result[k], float) for k in ("sheets", "near", "far"))
    # Where they overlap, the red comes from the nearer sheet and the blue from the farther.
    assert both[0] > far[0] + 20 and both[2] > near[2] + 20, result
    section = np.array(result["section"], float)
    assert section[2] > 1.5 * section[0], result
