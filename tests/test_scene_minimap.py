"""The 3-D view's overview map: a plan of the licence at one scale east and north with the camera
on it; a click moves the point the view looks at there, Hide panels hides it, it opens folded and
its button unfolds and folds it, and its words follow the page's language."""

from __future__ import annotations

from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try {
  const host=document.getElementById('minimap'),canvas2d=host.querySelector('canvas');
  const painted=()=>{const data=canvas2d.getContext('2d').getImageData(0,0,canvas2d.width,canvas2d.height).data;let n=0;for(let i=3;i<data.length;i+=4)if(data[i])n++;return n;};
  const lift=()=>parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--minimap'))||0;
  // The map opens folded, as every panel does: its header alone, the plan undrawn.
  result.opened=[host.hidden,canvas2d.hidden,minimap.folded,painted(),canvas2d.style.width];
  result.legendLift=[lift()];
  host.querySelector('button').click();
  result.unfolded=[canvas2d.hidden,minimap.folded,painted()>50];
  // A click on the plan where easting 50, northing -30 lies: the view now looks at that place,
  // on the ground there, from where it was.
  const before=camera.distance,[x,y]=minimap.toCanvas(50,-30),box=canvas2d.getBoundingClientRect();
  canvas2d.dispatchEvent(new MouseEvent('click',{clientX:box.left+x,clientY:box.top+y,bubbles:true}));
  result.target=camera.target;result.kept=camera.distance===before;
  // The point it looks at is marked, a pale yellow cross, where the click was.
  const ratio=canvas2d.width/box.width,reach=Math.ceil(3*ratio),near=canvas2d.getContext('2d').getImageData(Math.round(x*ratio)-reach,Math.round(y*ratio)-reach,2*reach+1,2*reach+1).data;
  result.marked=false;for(let i=0;i<near.length;i+=4)if(near[i+3]>200&&near[i]>230&&near[i+1]>200&&near[i+2]<170)result.marked=true;
  result.legendLift.push(lift());
  host.querySelector('button').click();result.folded=[canvas2d.hidden,minimap.folded];result.legendLift.push(lift());
  host.querySelector('button').click();result.folded.push(canvas2d.hidden);
  document.getElementById('toggle').click();result.hiddenWithPanels=[host.hidden,lift()];
  document.getElementById('toggle').click();result.hiddenWithPanels.push(host.hidden);
  document.querySelector('[data-language="mn"]').click();
  result.mongolian=[host.querySelector('.minimap-header span').textContent,host.querySelector('button').title,canvas2d.title];
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='minimap-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


def test_the_overview_map_moves_the_camera_and_hides_with_the_panels(tmp_path):
    from mining_pipeline.products.scene_browser import render_scene_html

    browser = require_browser("the overview map")
    scene = _scene()
    scene["boundary"] = [
        [[-100.0, -100.0], [100.0, -100.0], [100.0, 100.0], [-100.0, 100.0], [-100.0, -100.0]]
    ]
    scene["overlays"] = [
        {
            "name": "IP lines",
            "category": "context",
            "classes": [
                {"key": "line", "colour": [0.95, 0.6, 0.2], "label": "IP line", "count": 1}
            ],
            "rings": [{"pts": [[-80.0, 0.0], [80.0, 0.0]], "cls": "line", "label": "L1"}],
        }
    ]
    page = render_scene_html(scene).replace(FIRST_DRAW, CHECKS + FIRST_DRAW)
    result = browser_result(browser, tmp_path, page, "minimap-result")
    assert "error" not in result, result
    assert result["opened"] == [False, True, True, 0, "200px"], result
    assert result["unfolded"] == [False, False, True], result
    # The plan takes 188 of its 200 pixels across 206 m, a pixel about 1.1 m: the view looks
    # within two of them of the place clicked, on the ground there.
    east, north, up = result["target"]
    assert abs(east - 50) < 2.5 and abs(north + 30) < 2.5 and up == 100, result
    assert result["kept"] is True and result["marked"] is True, result
    # Folded, the map gives the legend back the room it took; unfolded, it takes it again.
    folded, unfolded, refolded = result["legendLift"]
    assert result["folded"] == [True, True, False]
    assert unfolded > folded == refolded > 0
    assert result["hiddenWithPanels"] == [True, 0, False], result
    assert result["mongolian"] == [
        "Тойм зураг",
        "Тойм зургийг хураах",
        "Газар дээр дарж тийш харах",
    ]
