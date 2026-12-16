"""The resolution the 3-D view is drawn at: the screen's own pixels while the camera rests, on a
screen scaled to 200 % twice the page's CSS pixels across and up, and one pixel of the canvas a
pixel of the page while the view is dragged (the owner's approval of 14 December 2026, which
changed the decision of 3 December 2026 that nothing be drawn at a lower resolution), back to
the screen's own once the camera has rested; a snapshot taken at once after a move is drawn at
the screen's own pixels; a body is picked where it is drawn; and the page offers no switch."""

from __future__ import annotations

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_frame_and_ground import _cells
from tests.test_scene_opening import _licence

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const sleep=ms=>new Promise(next=>setTimeout(next,ms));
 const wait=()=>{draw();if(three.pending()!==0){setTimeout(wait,20);return;}run();};
 const run=async()=>{try {
  await sleep(300);
  result.density=window.devicePixelRatio;result.css=[canvas.clientWidth,canvas.clientHeight];
  const size=()=>[canvas.width,canvas.height];result.rest=size();
  result.switch=!!document.getElementById('lowres');result.module=typeof SceneResolution;
  canvas.dispatchEvent(new PointerEvent('pointerdown',{pointerId:7,button:0,buttons:1,clientX:300,clientY:300,bubbles:true}));
  result.dragging=[];
  // Each move is drawn at the next frame (requestDraw), well within the rest a move starts.
  for(let k=1;k<=4;k++){window.dispatchEvent(new PointerEvent('pointermove',{pointerId:7,buttons:1,clientX:300+8*k,clientY:300}));await sleep(60);result.dragging.push(size());}
  window.dispatchEvent(new PointerEvent('pointerup',{pointerId:7}));
  await sleep(400);result.rested=size();
  // A snapshot at once after a move reads the canvas at the screen's own pixels.
  camera.rotate(5,0);draw();result.moved=size();
  let saved=null;HTMLAnchorElement.prototype.click=function(){saved=this.download;};
  document.getElementById('tool-snapshot').click();for(let k=0;k<200&&!saved;k++)await sleep(20);
  result.snapshot=[!!saved,size()];
  document.getElementById('view-reset').click();draw();
  const top=project(-300,0,10);result.picked=inspector.pick(top.x,top.y)?.key||null;
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='density-result';out.textContent=JSON.stringify(result);document.body.append(out);};
 wait();
},300));
"""


def test_the_view_is_drawn_at_the_screens_own_pixels_at_rest_and_fewer_while_it_moves(tmp_path):
    scene = _licence()
    body = {
        key: value for key, value in scene["bodies"][0].items() if key not in ("vertices", "faces")
    }
    scene["bodies"] = [{**body, "cell_mask": _cells((-300.0, 0.0, -40.0), 50.0, 10.0)}]
    page = before_first_draw(render_scene_html(scene), CHECKS)
    browser = require_browser("the resolution the view is drawn at")
    result = browser_result(
        browser,
        tmp_path,
        page,
        "density-result",
        window="1000,700",
        budget_ms=8000,
        timeout=120,
        flags=("--force-device-scale-factor=2",),
    )
    assert "error" not in result and result["glError"] == 0, result
    assert result["density"] == 2
    full = [2 * value for value in result["css"]]
    assert result["rest"] == full and result["rested"] == full, result
    assert result["dragging"] == [result["css"]] * 4 and result["moved"] == result["css"], result
    assert result["snapshot"] == [True, full], result
    assert result["switch"] is False and result["module"] == "undefined"
    # Picking reads the canvas's own pixels, so a body is found where the reader points at it.
    assert result["picked"] == "body:0", result
