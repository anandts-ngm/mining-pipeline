"""The 3-D view's overview map: a plan of the licence at one scale east and north with the camera
on it, drawn in Blueprint's colours; a click moves the point the view looks at there; it is a
panel of the action bar, drawn only while that panel is open, and its words follow the page's
language."""

from __future__ import annotations

from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try {
  const host=document.getElementById('minimap'),canvas2d=host.querySelector('canvas');
  const painted=()=>{const data=canvas2d.getContext('2d').getImageData(0,0,canvas2d.width,canvas2d.height).data;let n=0;for(let i=3;i<data.length;i+=4)if(data[i])n++;return n;};
  // The map waits behind its button in the action bar, undrawn.
  result.opened=[host.hidden,painted(),canvas2d.style.width];
  document.querySelector('[data-panel=map]').click();
  result.shown=[host.hidden,painted()>50,document.getElementById('dock-title').textContent];
  // A click on the plan where easting 50, northing -30 lies: the view now looks at that place,
  // on the ground there, from where it was.
  const before=camera.distance,[x,y]=minimap.toCanvas(50,-30),box=canvas2d.getBoundingClientRect();
  canvas2d.dispatchEvent(new MouseEvent('click',{clientX:box.left+x,clientY:box.top+y,bubbles:true}));
  result.target=camera.target;result.kept=camera.distance===before;
  // The point it looks at is marked by a cross in Blueprint's gold 5 where the click was, and
  // the camera's sight and footprint are drawn in its blue 5, the old light blue nowhere.
  const ratio=canvas2d.width/box.width,context=canvas2d.getContext('2d');
  const near=(cx,cy,reach)=>context.getImageData(Math.round(cx*ratio)-reach,Math.round(cy*ratio)-reach,2*reach+1,2*reach+1).data;
  const has=(data,test,alpha=200)=>{for(let i=0;i<data.length;i+=4)if(data[i+3]>alpha&&test(data[i],data[i+1],data[i+2]))return true;return false;};
  const like=([R,G,B])=>(r,g,b)=>Math.abs(r-R)<6&&Math.abs(g-G)<6&&Math.abs(b-B)<6;
  result.marked=has(near(x,y,Math.ceil(3*ratio)),like([251,208,101]));
  const all=context.getImageData(0,0,canvas2d.width,canvas2d.height).data;
  result.camera=[has(all,like([138,187,255]),100),has(all,like([141,216,255]),100)];
  // The licence boundary, black, is drawn over a band of light ground the map's dark ground
  // would otherwise hide it on: across its western side, the darkest and the lightest pixel,
  // each under the camera's faint footprint.
  const [bx,by]=minimap.toCanvas(-100,0),across=[...Array(9).keys()].map(k=>{const p=context.getImageData(Math.round((bx+k-4)*ratio),Math.round(by*ratio),1,1).data;return (p[0]+p[1]+p[2])/3;});
  result.boundary=[Math.min(...across),Math.max(...across)];
  // Another panel takes its place, and the map is not drawn while it is shut.
  document.querySelector('[data-panel=legend]').click();result.closed=host.hidden;
  document.querySelector('[data-language="mn"]').click();document.querySelector('[data-panel=map]').click();
  result.mongolian=[document.getElementById('dock-title').textContent,host.querySelector('.note').textContent,canvas2d.title];
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='minimap-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


def test_the_overview_map_moves_the_camera_and_opens_from_the_action_bar(tmp_path):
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
    assert result["opened"] == [True, 0, "200px"], result
    assert result["shown"] == [False, True, "Overview map"], result
    # The plan takes 188 of its 200 pixels across 206 m, a pixel about 1.1 m: the view looks
    # within two of them of the place clicked, on the ground there.
    east, north, up = result["target"]
    assert abs(east - 50) < 2.5 and abs(north + 30) < 2.5 and up == 100, result
    assert result["kept"] is True and result["marked"] is True, result
    assert result["camera"] == [True, False], result
    darkest, lightest = result["boundary"]
    assert darkest < 50 and lightest > 180, result
    assert result["closed"] is True
    assert result["mongolian"] == [
        "Тойм зураг",
        "Газар дээр дарж тийш харах",
        "Газар дээр дарж тийш харах",
    ]
