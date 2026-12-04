"""Isolating a shell in the 3-D view: it stays as drawn, every other shell becomes a faint ghost it
shows through and that cannot be picked, and Show all or Esc gives back every pixel. A shell is
isolated from its details, by a right-click or by a long press. The page's own WebGL and three.js
(?engine=three) draw the ghosts alike."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene
from tests.test_scene_outlines import _cube

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const finish=()=>{const out=document.createElement('pre');out.id='isolation-result';out.textContent=JSON.stringify(result);document.body.append(out);};
 try {
  showGround=showFloor=false;result.engine=engineName;
  const W=canvas.width,H=canvas.height,context=engineName==='three'?canvas.getContext('webgl2'):gl;
  const pixels=()=>{draw();const data=new Uint8Array(W*H*4);context.readPixels(0,0,W,H,context.RGBA,context.UNSIGNED_BYTE,data);return data;};
  const only=shown=>{shown.forEach((on,i)=>{visible[i]=on;});return pixels();};
  const empty=only([false,false]),a=only([true,false]),b=only([false,true]),both=only([true,true]);
  const drawn=(p,i)=>Math.abs(p[i]-empty[i])+Math.abs(p[i+1]-empty[i+1])+Math.abs(p[i+2]-empty[i+2])>60;
  // A pixel where A shows alone, one where B lies over A, and one where B lies over nothing.
  const find=test=>{for(let i=4*(W*20+20);i<W*H*4-4*W*20;i+=4)if(test(i))return i;return -1;};
  // Each is read away from the shells' edges, whose pixels take the outline and antialiasing of
  // what lies beside them, which isolating a shell changes.
  const inside=test=>i=>[-2,0,2].every(dy=>[-2,0,2].every(dx=>test(i+4*(dy*W+dx))));
  const aOnly=find(inside(i=>drawn(a,i)&&!drawn(b,i))),overlap=find(inside(i=>drawn(a,i)&&drawn(b,i))),bOnly=find(inside(i=>!drawn(a,i)&&drawn(b,i)));
  const rgb=(p,i)=>[p[i],p[i+1],p[i+2]],client=i=>[(i/4)%W+0.5,H-1-Math.floor(i/4/W)+0.5];
  result.found=[aOnly,overlap,bOnly].every(i=>i>=0);
  isolate('body',0);const iso=pixels();
  result.aOnly=[rgb(both,aOnly),rgb(iso,aOnly)];
  result.overlap=[rgb(both,overlap),rgb(a,overlap),rgb(iso,overlap)];
  result.bOnly=[rgb(both,bOnly),rgb(empty,bOnly),rgb(iso,bOnly)];
  result.picked=[inspector.pick(...client(aOnly))?.key??null,inspector.pick(...client(bOnly))?.key??null,pointAt(...client(bOnly))];
  result.banner=document.getElementById('isolation').hidden?null:document.getElementById('isolation').textContent;
  result.ghostEntries=document.querySelectorAll('#legend .entry.ghost').length;
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
  const back=pixels();result.restored=back.every((v,i)=>v===both[i])&&isolated===null&&document.getElementById('isolation').hidden;
  // From its details: Isolate, then Show all in its place.
  inspector.inspect('body:1');const button=()=>document.querySelector('#feature-inspector .actions button');
  result.details=[button().textContent];button().click();result.details.push(isolated&&isolated.index,button().textContent);button().click();result.details.push(isolated);
  // A right-click where it was pressed opens the menu on the shell under it.
  const [ax,ay]=client(aOnly),[bx,by]=client(bOnly),menu=document.getElementById('context-menu');
  const press=(x,y,init)=>{canvas.dispatchEvent(new PointerEvent('pointerdown',{clientX:x,clientY:y,bubbles:true,...init}));};
  const release=(x,y,init)=>{window.dispatchEvent(new PointerEvent('pointerup',{clientX:x,clientY:y,...init}));};
  press(ax,ay,{button:2,buttons:2});release(ax,ay,{button:2});
  result.menu=[menu.hidden,[...menu.querySelectorAll('button')].map(b=>b.textContent)];menu.querySelector('button').click();
  result.menu.push(isolated&&isolated.index);
  // Over a ghost the menu offers only Show all.
  press(bx,by,{button:2,buttons:2});release(bx,by,{button:2});
  result.menu.push([...menu.querySelectorAll('button')].map(b=>b.textContent));menu.querySelector('button').click();result.menu.push(isolated);
  // A long press on B isolates it.
  press(bx,by,{button:0,buttons:1,pointerType:'touch'});
  setTimeout(()=>{try{result.longPress=[menu.hidden,[...menu.querySelectorAll('button')].map(b=>b.textContent)];release(bx,by,{button:0,pointerType:'touch'});
   menu.querySelector('button').click();result.longPress.push(isolated&&isolated.index);result.glError=context.getError();}catch(e){result.error=String(e&&e.stack||e);}finish();},700);
 }catch(e){result.error=String(e&&e.stack||e);finish();}
},300));
"""


@pytest.mark.parametrize("engine", ["webgl", "three"])
def test_an_isolated_shell_stays_as_drawn_and_the_others_become_ghosts(tmp_path, engine):
    browser = require_browser("isolating a shell")
    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    base = scene["bodies"][0]
    # B lies between the camera (its opening view looks from the south-west, from above) and A.
    a, b = np.array([-40.0, 20.0, 0.0]), np.array([-110.0, -95.0, 95.0])
    scene["bodies"] = [
        {
            **base,
            "name": "A",
            "colour": [0.85, 0.13, 0.13],
            **encode_display_surface(*_cube(a, 40.0)),
        },
        {
            **base,
            "name": "B",
            "colour": [0.13, 0.25, 0.85],
            **encode_display_surface(*_cube(b, 30.0)),
        },
    ]
    page = render_scene_html(scene).replace(FIRST_DRAW, CHECKS + FIRST_DRAW)
    path = tmp_path / "isolation.html"
    url = path.as_uri() + ("?engine=three" if engine == "three" else "")
    result = browser_result(
        browser, tmp_path, page, "isolation-result", budget_ms=5000, path=path, url=url
    )
    assert "error" not in result and result["found"] is True and result["glError"] == 0, result
    assert result["engine"] == engine, result
    # A, isolated, is drawn exactly as before.
    before, isolated = result["aOnly"]
    assert np.abs(np.subtract(before, isolated)).max() <= 1, result
    # Where B lay in front of A, A now shows through B's ghost. Each of B's surfaces is 12 %
    # opaque and writes no depth, so its near and far sides both lie over A: 1 - 0.88^2, about
    # 23 %, of B's colour.
    in_front, a_alone, ghosted = (np.array(value, float) for value in result["overlap"])
    assert np.abs(ghosted - a_alone).max() < np.abs(in_front - a_alone).max() / 3, result
    assert ghosted[2] > a_alone[2] + 5, result
    # Where B lay over nothing, it is a faint ghost: still there, at a quarter of its contrast.
    shown, background, faint = (np.array(value, float) for value in result["bOnly"])
    assert (
        0.1 * (shown - background)[2] < (faint - background)[2] < 0.3 * (shown - background)[2]
    ), result
    # A ghost is never picked, by a click or under the cursor.
    assert result["picked"] == ["body:0", None, None], result
    # The banner names the shell as the legend does, by its quantity and level.
    assert result["banner"] == "Isolated: Chargeability ≥ 12.5 mV/VShow all", result
    assert result["ghostEntries"] == 1, result
    assert result["restored"] is True, result
    assert result["details"] == ["Isolate", 1, "Show all", None], result
    assert result["menu"] == [False, ["Isolate"], 0, ["Show all"], None], result
    assert result["longPress"] == [False, ["Isolate"], 1], result
