"""The resolution the 3-D view is drawn at (the owner's decision of 3 December 2026 that nothing
be drawn at a lower resolution): the screen's own pixels, on a screen scaled to 200 % twice the
page's CSS pixels across and up, at rest and while the view is dragged, with a body still picked
where it is drawn; the page offers no lower resolution."""

from __future__ import annotations

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_frame_and_ground import _cells
from tests.test_scene_opening import _licence

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const wait=()=>{draw();if(three.pending()!==0){setTimeout(wait,20);return;}run();};
 const run=()=>{try {
  result.density=window.devicePixelRatio;result.css=[canvas.clientWidth,canvas.clientHeight];
  const size=()=>[canvas.width,canvas.height];result.rest=size();
  result.switch=!!document.getElementById('lowres');result.module=typeof SceneResolution;
  canvas.dispatchEvent(new PointerEvent('pointerdown',{pointerId:7,button:0,buttons:1,clientX:300,clientY:300,bubbles:true}));
  result.dragging=[];
  for(let k=1;k<=4;k++){window.dispatchEvent(new PointerEvent('pointermove',{pointerId:7,buttons:1,clientX:300+8*k,clientY:300}));result.dragging.push(size());}
  window.dispatchEvent(new PointerEvent('pointerup',{pointerId:7}));
  document.getElementById('view-reset').click();draw();
  const top=project(-300,0,10);result.picked=inspector.pick(top.x,top.y)?.key||null;
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='density-result';out.textContent=JSON.stringify(result);document.body.append(out);};
 wait();
},300));
"""


def test_the_view_is_drawn_at_the_screens_own_pixels_moving_or_still(tmp_path):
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
        flags=("--force-device-scale-factor=2",),
    )
    assert "error" not in result and result["glError"] == 0, result
    assert result["density"] == 2
    full = [2 * value for value in result["css"]]
    assert result["rest"] == full and result["dragging"] == [full] * 4, result
    assert result["switch"] is False and result["module"] == "undefined"
    # Picking reads the canvas's own pixels, so a body is found where the reader points at it.
    assert result["picked"] == "body:0", result
