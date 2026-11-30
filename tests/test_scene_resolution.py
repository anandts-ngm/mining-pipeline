"""The resolution the 3-D view is drawn at while it moves (``viewer/scene_resolution.ts``): full
unless the reader switches the lower resolution on, never below three quarters, and full again as
soon as the camera stops, so the view at rest is the same picture either way."""

from __future__ import annotations

import json
import math

from tests.helpers.browser import (
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_product_script,
)

RULES = r"""
let clock=0,redrawn=0;const timers=[];
const r=SceneResolution.create(()=>{redrawn++;},()=>clock,(task,ms)=>{const t={task,at:clock+ms,done:false};timers.push(t);return t;},t=>{t.done=true;});
const due=()=>{for(const t of timers)if(!t.done&&t.at<=clock){t.done=true;t.task();}};
const move=ms=>{clock+=ms;r.moved();return r.scale;};
const out={};
for(let k=0;k<5;k++)move(50);out.off=r.scale;
r.enabled=true;
for(let k=0;k<10;k++)move(17);out.inBudget=r.scale;
out.oneLate=move(40);move(17);out.lateThenOnTime=move(40);out.twoLate=move(40);
for(let k=0;k<10;k++)move(100);out.floor=r.scale;
let before=redrawn;clock+=SceneResolution.REST_MS;due();out.rested=[r.scale,redrawn-before];
move(40);move(40);move(40);out.dropped=r.scale;before=redrawn;r.rest();out.letGo=[r.scale,redrawn-before];
before=redrawn;r.rest();out.restAgain=redrawn-before;
move(40);move(40);move(40);before=redrawn;r.enabled=false;out.switchedOff=[r.scale,redrawn-before];
for(let k=0;k<5;k++)move(50);out.offAgain=r.scale;
console.log(JSON.stringify(out));
"""


def test_the_resolution_drops_only_after_late_frames_and_returns_when_the_camera_stops(tmp_path):
    node = require_node("the resolution while the view moves")
    result = run_product_script(node, tmp_path, "viewer/scene_resolution.js", RULES)
    out = json.loads(result.stdout.strip().splitlines()[-1])
    # Off, as the page opens, no frame lowers it, however late.
    assert out["off"] == 1 and out["offAgain"] == 1
    # On, frames on time keep the full resolution, and so does a late frame alone.
    assert out["inBudget"] == 1 and out["oneLate"] == 1 and out["lateThenOnTime"] == 1
    # Two late frames in a row lower it to three quarters across and up, and never further.
    assert out["twoLate"] == 0.75 and out["floor"] == 0.75 and out["dropped"] == 0.75
    # Once the camera stops (no motion for REST_MS, or the reader lets go) or the setting is
    # switched off, the view is drawn again at full resolution, once.
    assert out["rested"] == [1, 1] and out["letGo"] == [1, 1] and out["switchedOff"] == [1, 1]
    # At full resolution already, stopping draws nothing more.
    assert out["restAgain"] == 0


PAGE_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try {
  const tick=document.getElementById('lowres');result.tick=!!tick;result.onByDefault=!!(tick&&tick.checked);
  let clock=performance.now();performance.now=()=>clock;
  const size=()=>[canvas.width,canvas.height];result.css=[canvas.clientWidth,canvas.clientHeight];
  const picture=()=>{draw();const d=new Uint8Array(canvas.width*canvas.height*4);gl.readPixels(0,0,canvas.width,canvas.height,gl.RGBA,gl.UNSIGNED_BYTE,d);
   let h=2166136261;for(let i=0;i<d.length;i++){h^=d[i];h=Math.imul(h,16777619)>>>0;}return h;};
  const opening=()=>{document.getElementById('view-reset').click();return picture();};
  const point=[S.origin[0],S.origin[1],S.origin[2]];
  // A drag of the view with each frame ``ms`` after the one before, the canvas's size after each.
  const drag=(ms,steps)=>{const sizes=[];canvas.dispatchEvent(new PointerEvent('pointerdown',{pointerId:7,button:0,buttons:1,clientX:300,clientY:300,bubbles:true}));
   for(let k=1;k<=steps;k++){clock+=ms;window.dispatchEvent(new PointerEvent('pointermove',{pointerId:7,buttons:1,clientX:300+8*k,clientY:300}));sizes.push(size());}
   return sizes;};
  const letGo=()=>{window.dispatchEvent(new PointerEvent('pointerup',{pointerId:7}));return size();};
  result.rest=opening();
  result.offLate=drag(40,5);result.offLetGo=letGo();result.offRest=opening();
  tick.checked=true;tick.dispatchEvent(new Event('change'));
  result.onTime=drag(16,5);letGo();
  result.onLate=drag(40,5);
  const low=project(...point);resolution.rest();const full=project(...point);result.projected=[low,full];
  result.onLetGo=letGo();result.onRest=opening();
  // A turn of the wheel has no end: the camera counts as stopped REST_MS after its last step.
  for(let k=0;k<4;k++){clock+=40;canvas.dispatchEvent(new WheelEvent('wheel',{deltaY:-60,clientX:300,clientY:300,bubbles:true,cancelable:true}));}
  result.wheeling=size();
  setTimeout(()=>{result.wheelStopped=size();result.glError=gl.getError();finish();},SceneResolution.REST_MS+60);
  return;
 }catch(e){result.error=String(e&&e.stack||e);}
 finish();
 function finish(){const out=document.createElement('pre');out.id='resolution-result';out.textContent=JSON.stringify(result);document.body.append(out);}
},100));
"""


def test_the_page_lowers_its_resolution_while_moving_only_when_asked_and_rests_unchanged(tmp_path):
    """With the setting off, as the page opens, a drag of late frames keeps every frame at full
    resolution; switched on, frames on time stay full, late ones drop to three quarters with the
    labels' places unchanged, and letting go, or the wheel stopping, draws the view in full at
    once. The view at rest is the same picture, to the byte, before any motion, after motion
    with the setting off and after motion with it on."""

    from tests.test_dug_trenches import _trench_view

    _, page = _trench_view(tmp_path)
    browser = require_browser("the resolution while the view moves")
    result = browser_result(
        browser,
        tmp_path,
        before_first_draw(page.read_text(encoding="utf-8"), PAGE_CHECKS),
        "resolution-result",
        window="900,700",
    )
    assert "error" not in result, result
    assert result["tick"] and not result["onByDefault"]
    full = result["css"]
    # Rounded half up, as the page's Math.round does.
    low = [math.floor(value * 0.75 + 0.5) for value in full]
    assert result["offLate"] == [full] * 5 and result["offLetGo"] == full
    assert result["onTime"] == [full] * 5
    # The first frame has no frame before it, the second is the first late one.
    assert result["onLate"] == [full, full, low, low, low], result["onLate"]
    lowered, restored = result["projected"]
    assert abs(lowered["x"] - restored["x"]) < 1e-6 and abs(lowered["y"] - restored["y"]) < 1e-6
    assert result["onLetGo"] == full
    assert result["wheeling"] == low and result["wheelStopped"] == full
    assert result["rest"] == result["offRest"] == result["onRest"]
    assert result["glError"] == 0
